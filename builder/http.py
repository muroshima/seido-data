"""取得元に負荷をかけないための HTTP ヘルパー。

同じホストへのリクエストは MIN_INTERVAL 秒以上あける。取得元は並列に取るので、
ホストごとのロックで同じホストへのリクエストを 1 本ずつに絞る。

- URL の日本語（山添村の `/life/身体障害者手帳`）はパーセントエンコードしてから送る
- 中間証明書を送らないサーバ（多可町）のために、certs/intermediates.pem の中間証明書を足して
  検証する。足すのは中間証明書だけで、ルートまでの検証は今までどおり OS の証明書で行う
- 取りに行く先（リダイレクト先を含む）は、インターネット上の http/https に限る。改ざんされた
  サイトや取り直されたドメインから、巡回する機械の LAN やローカルのサービスへ向けられないように
- 応答は MAX_BYTES までしか読まない
- Imperva（Incapsula）の関門に当たったら、ブラウザで開いて Cookie をもらい、取り直す（browser.py）
  関門を通ったホストへの http のリンクは https で取る（Cookie は https でしか送らない）
"""

import http.client
import ipaddress
import json
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from functools import cache
from pathlib import Path

from builder import browser

USER_AGENT = "seido-builder/0.1 (+https://github.com/muroshima/seido-data)"
MIN_INTERVAL = 1.0
TIMEOUT = 120
# 1 つの応答の上限。制度の PDF でも数十 MB に届かない
MAX_BYTES = 64 * 1024 * 1024

_last_request: dict[str, float] = {}
_host_locks: dict[str, threading.Lock] = {}
# 関門を通ったホストの Cookie。次の関門に当たるまで使い回す。https のときだけ送る
_cookies: dict[str, str] = {}
# ブラウザでもらった Cookie でも関門だったホスト。この実行ではブラウザを開き直さない
_gate_failed: set[str] = set()
_guard = threading.Lock()
# 時間切れで取り込みを打ち切るときに立てる。立っていたら次のリクエストを送らない
STOP = threading.Event()


# URL に使える ASCII の文字（と、エンコード済みの %）はそのまま残す
URL_SAFE = ":/?#[]@!$&'()*+,;=%~"
INTERMEDIATES = Path(__file__).parent / "certs" / "intermediates.pem"


@cache
def _context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.load_verify_locations(cafile=INTERMEDIATES)
    # 中間証明書を信頼の起点にしない（ルートまで辿れたときだけ通す）
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
    return ctx


class Blocked(ValueError):
    """取りに行かない先（インターネットの外、http/https 以外、大きすぎる応答）。"""


def check_destination(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise Blocked(f"http/https 以外へは取りに行かない: {url}")
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return  # 名前が引けなければ、接続のときに失敗する
    for info in infos:
        address = ipaddress.ip_address(info[4][0].split("%")[0])
        if not address.is_global:
            raise Blocked(f"インターネットの外のアドレスへは取りに行かない: {url} → {address}")


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_destination(newurl)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        # 関門の Cookie は、もらったホストへ https で送るときだけ付ける
        old_parts, new_parts = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if new is not None and (
            new_parts.netloc != old_parts.netloc or new_parts.scheme != "https"
        ):
            new.remove_header("Cookie")
        return new


@cache
def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=_context()), _Redirect())


def _open(req: urllib.request.Request) -> bytes:
    check_destination(req.full_url)
    with _opener().open(req, timeout=TIMEOUT) as res:
        body = res.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise Blocked(f"応答が {MAX_BYTES} バイトを超える: {req.full_url}")
    return body


def _lock(host: str) -> threading.Lock:
    with _guard:
        return _host_locks.setdefault(host, threading.Lock())


def get(url: str, params: dict[str, str] | None = None, retries: int = 3) -> bytes:
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    url = urllib.parse.quote(url, safe=URL_SAFE)
    host = urllib.parse.urlsplit(url).netloc
    # 関門を https で通ったホストへの http のリンク（日進市の一覧に 1 件ある）は https で取る。
    # Cookie は http では送らないので、http のままだと関門で落ちる
    if url.startswith("http://") and host in _cookies:
        url = "https://" + url.removeprefix("http://")
    cleared = False  # 1 回の取得でブラウザを開くのは 1 度まで。開いた分は試行に数えない
    attempt = -1
    with _lock(host):
        while attempt < retries - 1:
            attempt += 1
            if STOP.is_set():
                raise TimeoutError("時間切れで取り込みを打ち切った")
            wait = _last_request.get(host, 0) + MIN_INTERVAL - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            headers = {"User-Agent": USER_AGENT}
            if host in _cookies and url.startswith("https://"):
                headers["Cookie"] = _cookies[host]
            req = urllib.request.Request(url, headers=headers)
            try:
                return _open(req)
            except urllib.error.HTTPError as e:
                if browser.challenged(e):
                    if cleared:
                        _gate_failed.add(host)
                        raise
                    if browser.enabled() and host not in _gate_failed:
                        cookie = browser.cookies(url, USER_AGENT, STOP)
                        if cookie:
                            cleared = True
                            _cookies[host] = cookie
                            # Cookie は https でしか送らないので、https で取り直す
                            if url.startswith("http://"):
                                url = "https://" + url.removeprefix("http://")
                            attempt -= 1
                            continue
                        _gate_failed.add(host)  # ブラウザが失敗した。開き直さない
                if attempt == retries - 1:
                    raise
                time.sleep(5 * (attempt + 1))
            except (OSError, http.client.HTTPException):
                # HTTPException: chunked の応答が途中で切れた（IncompleteRead）など
                if attempt == retries - 1:
                    raise
                time.sleep(5 * (attempt + 1))
            finally:
                _last_request[host] = time.monotonic()
    raise AssertionError("unreachable")


def get_json(url: str, params: dict[str, str] | None = None):
    return json.loads(get(url, params))
