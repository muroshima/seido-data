"""runner から Mac の Ollama への中継。取り出しに使う /api/chat と /api/version だけを通す。

モデルの取得・削除などほかの API は、ジョブから呼べないようにする（#202）。
"""

import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = f"http://{sys.argv[1]}"
ALLOWED = {("GET", "/api/version"), ("POST", "/api/chat")}
MAX_BODY = 1 << 20


class Relay(BaseHTTPRequestHandler):
    def relay(self, method: str) -> None:
        if (method, self.path) not in ALLOWED:
            self.send_error(403)
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            self.send_error(413)
            return
        body = self.rfile.read(length) if length else None
        req = urllib.request.Request(
            UPSTREAM + self.path,
            data=body,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=900) as res:
                status, data = res.status, res.read()
        except urllib.error.HTTPError as e:
            status, data = e.code, e.read()
        except OSError:
            self.send_error(502)
            return
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        self.relay("GET")

    def do_POST(self) -> None:  # noqa: N802
        self.relay("POST")


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 11435), Relay).serve_forever()
