import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import config, view

PAGE = Path(__file__).with_name("index.html")


def make(store, host, port):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/":
                self.reply(200, "text/html; charset=utf-8", PAGE.read_bytes())
            elif path == "/api/state":
                try:
                    body = json.dumps(view.build(store, config.load()), ensure_ascii=False).encode()
                    self.reply(200, "application/json; charset=utf-8", body)
                except Exception as e:
                    self.reply(500, "application/json", json.dumps({"error": type(e).__name__}).encode())
            else:
                self.reply(404, "text/plain", b"not found")

        def reply(self, code, ctype, body):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    return ThreadingHTTPServer((host, port), H)
