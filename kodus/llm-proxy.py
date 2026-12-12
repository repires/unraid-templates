#!/usr/bin/env python3
"""Kodus LLM shim: force non-streaming chat completions upstream.

Kodus calls its OpenAI-compatible provider with generateText, which omits
the `stream` field. Some gateways (9Router's Kiro handler) default to SSE
when `stream` is absent, and the AI SDK then fails with
"Invalid JSON response". This shim injects stream=false when the client
did not specify it, and passes everything else through unchanged.

Env: UPSTREAM_BASE (default http://100.96.174.46:20128), PORT (default 20129).
"""
import json
import os
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = os.environ.get("UPSTREAM_BASE", "http://100.96.174.46:20128").rstrip("/")
PORT = int(os.environ.get("PORT", "20129"))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # method/path/status only, no bodies
        print(f"{self.command} {self.path} {fmt % args}", flush=True)

    def _send(self, status, body, ctype):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/health", "/v1/health"):
            return self._send(200, b'{"ok":true}', "application/json")
        self._proxy(b"")

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        if self.path.rstrip("/").endswith("/chat/completions") and body:
            try:
                data = json.loads(body)
                if isinstance(data, dict) and "stream" not in data:
                    data["stream"] = False
                    body = json.dumps(data).encode()
            except Exception:
                pass  # not JSON: pass through untouched
        self._proxy(body)

    def _proxy(self, body):
        url = UPSTREAM + self.path
        headers = {"Content-Type": self.headers.get("Content-Type", "application/json")}
        if self.headers.get("Authorization"):
            headers["Authorization"] = self.headers["Authorization"]
        req = urllib.request.Request(url, data=body or None, headers=headers,
                                       method=self.command)
        try:
            with urllib.request.urlopen(req, timeout=7200) as resp:
                self.send_response(resp.status)
                self.send_header("Content-Type",
                                   resp.headers.get("Content-Type", "application/json"))
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                self.wfile.write(b"0\r\n\r\n")
        except urllib.error.HTTPError as e:
            data = e.read()
            self._send(e.code, data, e.headers.get("Content-Type", "application/json"))
        except Exception as e:
            self._send(502, json.dumps({"error": str(e)}).encode(), "application/json")


if __name__ == "__main__":
    print(f"kodus-llm-proxy on :{PORT} -> {UPSTREAM}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
