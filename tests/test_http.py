"""取得元を並列に取っても、同じホストへは間隔をあけて 1 本ずつ送ること。"""

import threading
import time
import urllib.error
import urllib.request

import pytest

from builder import browser, http


def test_same_host_is_serialized_and_other_hosts_run_in_parallel(monkeypatch):
    monkeypatch.setattr(http, "MIN_INTERVAL", 0.2)
    monkeypatch.setattr(http, "_last_request", {})
    calls: list[tuple[str, float, float]] = []

    def fake_open(req):
        start = time.monotonic()
        time.sleep(0.05)
        calls.append((req.full_url.split("/")[2], start, time.monotonic()))
        return b"ok"

    monkeypatch.setattr(http, "_open", fake_open)
    urls = [f"https://a.example/{i}" for i in range(3)] + [
        f"https://b.example/{i}" for i in range(3)
    ]
    threads = [threading.Thread(target=http.get, args=(u,)) for u in urls]
    begin = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    for host in ("a.example", "b.example"):
        spans = sorted((s, e) for h, s, e in calls if h == host)
        assert len(spans) == 3
        # 前のリクエストが終わってから MIN_INTERVAL 以上あけて次を送る
        assert all(nxt[0] - prev[1] >= 0.19 for prev, nxt in zip(spans, spans[1:], strict=False))
    # 2 つのホストは並行して進むので、1 本ずつ順に送るより短い（6 本 × 0.25 秒 ≒ 1.5 秒）
    assert time.monotonic() - begin < 1.0


def test_non_ascii_path_is_percent_encoded(monkeypatch):
    """山添村: 日本語のパスはエンコードして送る。エンコード済みの % は二重にしない。"""
    monkeypatch.setattr(http, "MIN_INTERVAL", 0)
    sent = []

    def fake_open(req):
        sent.append(req.full_url)
        return b"ok"

    monkeypatch.setattr(http, "_open", fake_open)
    http.get("https://example.jp/life/手帳?q=a&b=%E6")
    assert sent == ["https://example.jp/life/%E6%89%8B%E5%B8%B3?q=a&b=%E6"]


def test_bundled_intermediates_are_loadable():
    assert http._context().cert_store_stats()["x509"] >= 1


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:11435/api/generate",  # fill 中の Ollama
        "http://192.168.2.1/",
        "http://[::1]/",
        "http://localhost/",
        "ftp://example.jp/a.pdf",
        "file:///etc/passwd",
    ],
)
def test_destinations_outside_the_internet_are_blocked(url):
    with pytest.raises(http.Blocked):
        http.check_destination(url)


def test_redirect_to_local_network_is_blocked():
    """改ざんされた自治体サイトが 302 で LAN の機器へ向けても、そこへは取りに行かない。"""
    req = http.urllib.request.Request("https://example.jp/")
    with pytest.raises(http.Blocked):
        http._Redirect().redirect_request(req, None, 302, "Found", {}, "http://192.168.2.143/")


def test_response_larger_than_limit_is_rejected(monkeypatch):
    class Res:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            return b"x" * n

    monkeypatch.setattr(http, "check_destination", lambda url: None)
    monkeypatch.setattr(
        http, "_opener", lambda: type("O", (), {"open": lambda s, r, timeout: Res()})()
    )
    monkeypatch.setattr(http, "MAX_BYTES", 10)
    with pytest.raises(http.Blocked):
        http._open(http.urllib.request.Request("https://example.jp/"))


def test_truncated_chunked_response_is_retried(monkeypatch):
    """chunked の応答が途中で切れた（IncompleteRead）ときも取り直す。"""
    monkeypatch.setattr(http, "MIN_INTERVAL", 0)
    monkeypatch.setattr(http, "_last_request", {})
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    calls = []

    def fake_open(req):
        calls.append(req.full_url)
        if len(calls) == 1:
            raise http.http.client.IncompleteRead(b"partial")
        return b"ok"

    monkeypatch.setattr(http, "_open", fake_open)
    assert http.get("https://example.jp/a.html") == b"ok"
    assert len(calls) == 2


def _gate(url: str, code: int = 403, incapsula: bool = True):
    from email.message import Message

    headers = Message()
    if incapsula:
        headers["X-Iinfo"] = "1-2-3 0NNN"
    return urllib.error.HTTPError(url, code, "Forbidden", headers, None)


def _serve(monkeypatch, gate_until_cookie: str | None):
    """Cookie が gate_until_cookie でない間は関門の 403 を返す。送った Cookie を記録する。"""
    monkeypatch.setattr(http, "MIN_INTERVAL", 0)
    monkeypatch.setattr(http, "_cookies", {})
    monkeypatch.setattr(http, "_gate_failed", set())
    monkeypatch.setattr(http.time, "sleep", lambda _: None)
    sent = []

    def fake_open(req):
        sent.append(req.get_header("Cookie"))
        if req.get_header("Cookie") != gate_until_cookie:
            raise _gate(req.full_url)
        return b"ok"

    monkeypatch.setattr(http, "_open", fake_open)
    return sent


@pytest.mark.parametrize("retries", [1, 3])
def test_incapsula_gate_is_passed_with_browser_cookie(monkeypatch, retries):
    """愛知県: 関門の 403 ならブラウザで Cookie をもらって取り直す。

    最後の試行で当たっても取り直す。
    """
    sent = _serve(monkeypatch, "incap_ses=1")
    monkeypatch.setenv("SEIDO_BROWSER", "1")
    opened = []
    monkeypatch.setattr(
        http.browser, "cookies", lambda url, ua, stop: opened.append((url, ua)) or "incap_ses=1"
    )
    assert http.get("https://www.pref.example.jp/a.html", retries=retries) == b"ok"
    assert opened == [("https://www.pref.example.jp/a.html", http.USER_AGENT)]
    # 2 本目からは同じホストの Cookie を使い回し、ブラウザを開かない
    assert http.get("https://www.pref.example.jp/b.html") == b"ok"
    assert len(opened) == 1
    assert sent == [None, "incap_ses=1", "incap_ses=1"]


def test_browser_is_opened_once_per_fetch(monkeypatch):
    """もらった Cookie でも通らなければ、ブラウザを開き直さずに 403 を返す。"""
    _serve(monkeypatch, "never")
    monkeypatch.setenv("SEIDO_BROWSER", "1")
    opened = []
    monkeypatch.setattr(http.browser, "cookies", lambda url, ua, stop: opened.append(url) or "x=1")
    with pytest.raises(urllib.error.HTTPError):
        http.get("https://www.pref.example.jp/a.html")
    assert len(opened) == 1
    # 通れなかったホストは、この実行ではブラウザを開き直さない
    with pytest.raises(urllib.error.HTTPError):
        http.get("https://www.pref.example.jp/b.html")
    assert len(opened) == 1


def test_cookie_stays_with_its_host(monkeypatch):
    sent = _serve(monkeypatch, "never")
    monkeypatch.setattr(http, "_cookies", {"a.example.jp": "incap_ses=1"})
    with pytest.raises(urllib.error.HTTPError):
        http.get("https://b.example.jp/", retries=1)
    assert sent == [None]


def test_http_link_to_cleared_host_is_fetched_over_https(monkeypatch):
    """日進市: 一覧の中の http のリンクは、関門を通ったホストなら https で Cookie を付けて取る。"""
    _serve(monkeypatch, "incap_ses=1")
    monkeypatch.setattr(http, "_cookies", {"a.example.jp": "incap_ses=1"})
    urls = []
    serve = http._open
    monkeypatch.setattr(http, "_open", lambda req: urls.append(req.full_url) or serve(req))
    assert http.get("http://a.example.jp/14939.html") == b"ok"
    # 関門を通っていないホストの http は、そのまま http で Cookie を付けずに取る
    with pytest.raises(urllib.error.HTTPError):
        http.get("http://b.example.jp/", retries=1)
    assert urls == ["https://a.example.jp/14939.html", "http://b.example.jp/"]


def test_failed_browser_falls_back_to_normal_retries(monkeypatch):
    """ブラウザが使えなければ（None）、いつもどおりの回数だけ取り直して 403 を返す。"""
    sent = _serve(monkeypatch, "never")
    monkeypatch.setenv("SEIDO_BROWSER", "1")
    opened = []
    monkeypatch.setattr(http.browser, "cookies", lambda url, ua, stop: opened.append(url))
    with pytest.raises(urllib.error.HTTPError):
        http.get("https://www.pref.example.jp/a.html", retries=3)
    assert sent == [None, None, None]
    assert len(opened) == 1


def test_cookie_is_dropped_on_redirect_to_another_host():
    req = urllib.request.Request("https://a.example.jp/x", headers={"Cookie": "incap_ses=1"})
    handler = http._Redirect()
    same = handler.redirect_request(req, None, 302, "", {}, "https://a.example.jp/y")
    assert same.get_header("Cookie") == "incap_ses=1"
    for target in ("https://www.example.com/y", "http://a.example.jp/y"):
        moved = handler.redirect_request(req, None, 302, "", {}, target)
        assert moved.get_header("Cookie") is None


def test_browser_failure_returns_none(monkeypatch, capsys):
    """画面が無い・時間切れなど、ブラウザの例外はこの取得の失敗にとどめる。"""
    monkeypatch.setenv("SEIDO_BROWSER", "1")

    def broken(*args):
        raise RuntimeError("Missing X server")

    monkeypatch.setattr(browser, "_open", broken)
    assert browser.cookies("https://www.pref.example.jp/a.pdf", http.USER_AGENT) is None
    assert "https://www.pref.example.jp/" in capsys.readouterr().err


def test_browser_is_not_opened_after_stop(monkeypatch):
    monkeypatch.setenv("SEIDO_BROWSER", "1")
    monkeypatch.setattr(browser, "_open", lambda *a: pytest.fail("開いてはいけない"))
    stop = threading.Event()
    stop.set()
    assert browser.cookies("https://www.pref.example.jp/", http.USER_AGENT, stop) is None


def test_gate_is_left_as_is_without_browser(monkeypatch):
    """SEIDO_BROWSER が無ければ、関門の 403 はそのまま返す。"""
    _serve(monkeypatch, "never")
    monkeypatch.delenv("SEIDO_BROWSER", raising=False)
    with pytest.raises(urllib.error.HTTPError):
        http.get("https://www.pref.example.jp/a.html")


def test_only_incapsula_403_is_a_gate():
    assert browser.challenged(_gate("https://x.example/"))
    assert not browser.challenged(_gate("https://x.example/", incapsula=False))
    assert not browser.challenged(_gate("https://x.example/", code=404))
    # 関門が 302 で戻し続け、urllib がリダイレクトの循環で止めたとき
    assert browser.challenged(_gate("https://x.example/", code=302))


def test_http_url_hitting_gate_first_is_retried_over_https(monkeypatch):
    """Cookie を持つ前に http の URL で関門に当たっても、もらった Cookie で https で取り直す。"""
    _serve(monkeypatch, "incap_ses=1")
    monkeypatch.setenv("SEIDO_BROWSER", "1")
    monkeypatch.setattr(http.browser, "cookies", lambda url, ua, stop: "incap_ses=1")
    urls = []
    serve = http._open
    monkeypatch.setattr(http, "_open", lambda req: urls.append(req.full_url) or serve(req))
    assert http.get("http://a.example.jp/14939.html") == b"ok"
    assert urls == ["http://a.example.jp/14939.html", "https://a.example.jp/14939.html"]
