"""Plain HTTP -> HTTPS reverse proxy for gnokey (-remote http://127.0.0.1:18888).
Forwards requests to https://rpc.latest.testnets.gno.land:443 so gnokey works over ssh -R
without relying on HTTPS_PROXY support.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.request
import urllib.error

TARGET = "https://rpc.latest.testnets.gno.land:443"
BIND_HOST = "127.0.0.1"
BIND_PORT = 18888


class ProxyHandler(BaseHTTPRequestHandler):
    def _forward(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length > 0 else None
        url = TARGET + self.path
        headers = {}
        if "Content-Type" in self.headers:
            headers["Content-Type"] = self.headers["Content-Type"]
        req = urllib.request.Request(url, data=body, headers=headers, method=self.command)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
                self.send_response(resp.status)
                self.send_header("Content-Type", resp.headers.get("Content-Type", "application/json"))
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        except urllib.error.HTTPError as e:
            data = e.read()
            self.send_response(e.code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except Exception as e:
            msg = str(e).encode("utf-8")
            self.send_response(502)
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)

    def do_GET(self) -> None:
        self._forward()

    def do_POST(self) -> None:
        self._forward()


if __name__ == "__main__":
    srv = ThreadingHTTPServer((BIND_HOST, BIND_PORT), ProxyHandler)
    print(f"Onyx RPC reverse proxy listening on http://{BIND_HOST}:{BIND_PORT} -> {TARGET}", flush=True)
    srv.serve_forever()
