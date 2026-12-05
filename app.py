"""Crosscurrent, local preview: runs each fetcher live when the page asks for it.

Run:  python3 app.py        then open http://localhost:8765
Needs Python 3.9 or later. No packages to install.
"""
import json
import os
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import sources

HERE = os.path.dirname(os.path.abspath(__file__))


def load_config():
    with open(os.path.join(HERE, "config.json"), encoding="utf-8") as fh:
        cfg = json.load(fh)
    # environment variables win, so keys need not live in the file
    for k in ("contact_email", "eia_api_key", "firms_map_key", "tiingo_api_key"):
        cfg[k] = os.environ.get("CROSSCURRENT_" + k.upper(), cfg.get(k, ""))
    return cfg


FETCHERS = dict(sources.ALL)


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, ctype):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as fh:
                return self.send(200, fh.read(), "text/html; charset=utf-8")
        if path.startswith("/data/prices/"):
            fp = os.path.join(HERE, "site", path.lstrip("/"))
            if os.path.isfile(fp) and ".." not in path:
                with open(fp, "rb") as fh:
                    return self.send(200, fh.read(), "application/json")
            return self.send(404, "[]", "application/json")
        if path == "/data/manifest.json":
            m = {"built": "live (local)", "signals": [k for k, _ in sources.ALL]}
            return self.send(200, json.dumps(m), "application/json")
        if path.startswith("/data/") and path.endswith(".json"):
            name = path[6:-5]
            fn = FETCHERS.get(name)
            if not fn:
                return self.send(404, '{"error":"unknown signal"}', "application/json")
            sources.CFG = load_config()
            return self.send(200, json.dumps(sources.run(name, fn)), "application/json")
        self.send(404, "not found", "text/plain")

    def log_message(self, fmt, *args):
        sys.stderr.write("  " + (fmt % args) + "\n")


def main():
    cfg = load_config()
    sources.CFG = cfg
    sources.OUT_DIR = os.path.join(HERE, "site", "data")
    port = int(cfg.get("port", 8765))
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://localhost:{port}"
    print(f"Crosscurrent running at {url}  (Ctrl+C to stop)")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
