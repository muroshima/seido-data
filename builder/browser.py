"""Imperva（Incapsula）の関門を、画面ありのブラウザで通る（#238）。

愛知県庁と県内の市町村のサイトは、Cookie を持たない取得に 403 を返す。画面ありの Chromium で
一度開くと関門のスクリプトが動いて Cookie が渡され、その Cookie を付ければ urllib でも続けて
取れる。画面なし（headless）では通らない。

- ブラウザも urllib と同じ User-Agent（seido-builder）を名乗る。偽装はしない
- 使うのは SEIDO_BROWSER=1 のときだけ（巡回の runner）。ほかでは関門の 403 をそのまま返す
- 開くのはサイトのトップ（scheme://host/）。制度ページの PDF を開いてダウンロードにならないように
- ブラウザは 1 度に 1 つだけ開き、Cookie をもらったら閉じる。サンドボックスを効かせる
- ブラウザが読みに行くのは同じホストだけ。ほかのホスト（解析タグ・地図など）と画像・フォント・
  動画は読まない。改ざんされたページから LAN や別のサイトへ向けられないように
- 画面は DISPLAY のものを使う。ウィンドウは最小化して画面の外に置く（WSLg は位置の指定を
  聞かずにデスクトップへ出すので、最小化しないと巡回のたびに自宅 PC の作業の邪魔になる）
- ブラウザが失敗したら（画面が無い・時間切れなど）、理由を標準エラーに出して None を返す
"""

import os
import sys
import threading
import urllib.error
import urllib.parse

# ブラウザで関門を通るのを、1 回にこの秒数まで待つ
TIMEOUT_MS = 60_000
# 関門のスクリプトが Cookie を書き終えるのを待つ
SETTLE_MS = 3_000
SKIPPED_RESOURCES = {"image", "font", "media"}

_lock = threading.Lock()


def enabled() -> bool:
    return os.environ.get("SEIDO_BROWSER") == "1"


def challenged(err: urllib.error.HTTPError) -> bool:
    """Incapsula の関門の応答か。関門の応答には X-Iinfo が付く。

    関門は 403 を返すか、Cookie を渡して同じ URL へ 302 で戻す。Cookie を持たない urllib は
    302 を繰り返し、リダイレクトの循環として最後の 302 の応答で失敗する（愛知県庁・あま市）。
    """
    return err.code in (302, 403) and err.headers is not None and "X-Iinfo" in err.headers


def cookies(url: str, user_agent: str, stop: threading.Event | None = None) -> str | None:
    """url のサイトをブラウザで開き、そのホストの Cookie を Cookie ヘッダの形で返す。

    使えないとき・失敗したとき・stop が立っていたときは None。
    """
    if not enabled():
        return None
    parts = urllib.parse.urlsplit(url)
    top = f"{parts.scheme}://{parts.netloc}/"
    with _lock:
        if stop is not None and stop.is_set():
            return None
        try:
            jar = _open(top, parts.hostname, user_agent)
        except Exception as e:  # Playwright の例外は OSError ではない。この取得の失敗で止める
            print(f"ブラウザで関門を通れなかった: {top}: {e}", file=sys.stderr)
            return None
    return "; ".join(f"{c['name']}={c['value']}" for c in jar) or None


def _open(top: str, host: str | None, user_agent: str) -> list[dict]:
    from playwright.sync_api import sync_playwright

    def only_same_host(route):
        request = route.request
        if (
            urllib.parse.urlsplit(request.url).hostname != host
            or request.resource_type in SKIPPED_RESOURCES
        ):
            route.abort()
        else:
            route.continue_()

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=False,
            chromium_sandbox=True,
            args=["--start-minimized", "--window-position=-3000,-3000", "--window-size=800,600"],
        )
        try:
            context = browser.new_context(user_agent=user_agent)
            context.route("**/*", only_same_host)
            page = context.new_page()
            page.goto(top, wait_until="load", timeout=TIMEOUT_MS)
            page.wait_for_timeout(SETTLE_MS)
            return context.cookies(top)
        finally:
            browser.close()
