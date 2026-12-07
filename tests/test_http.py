"""取得元を並列に取っても、同じホストへは間隔をあけて 1 本ずつ送ること。"""

import threading
import time

import pytest

from builder import http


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
