#!/usr/bin/env python3
"""A tiny local stand-in for the Proctorio launch endpoints, used by tests/run_tests.py.

It answers on 127.0.0.1 only and never talks to the real API. The first path segment picks the
scenario, so a launcher is pointed at it with --base-url http://127.0.0.1:PORT/<scenario>:

    /ok           200  "https://exam.example/launch/abc123"   (a JSON string, as documented)
    /plain        200  https://exam.example/launch/abc123      (not JSON-quoted)
    /weird        200  {"unexpected": true}
    /bad400       400  a list of {memberNames, errorMessage}
    /unauth2155   401  body mentions code 2155
    /unauth       401  body with no documented code
    /echokey      401  body that repeats the api_key header (a launcher must not print it)
    /rate         429 (Retry-After: 0) twice, then 200
    /rate-forever 429 (Retry-After: 0) every time
    /redirect     302 to /elsewhere/... (a launcher must not follow it)
    /err500       500

Every request is appended to a JSON-lines log (--log) with its path, headers and body.
Standard library only.
"""
import argparse
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

URL = "https://exam.example/launch/abc123"
BAD400 = [
    {"memberNames": ["exam_settings.full_screen"], "errorMessage": "close_tabs is required when full_screen is on."},
    {"memberNames": ["user_id"], "errorMessage": "user_id has an invalid character."},
]


class Handler(BaseHTTPRequestHandler):
    server_version = "mock-proctorio"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep test output quiet
        pass

    def _reply(self, status, body=b"", ctype="application/json", extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        entry = {"method": self.command, "path": self.path,
                 "headers": {k.lower(): v for k, v in self.headers.items()},
                 "body": raw.decode("utf-8", errors="replace")}
        with self.server.lock:
            with open(self.server.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")
            if self.path == "/_reset":
                self.server.counts.clear()
                open(self.server.log_path, "w").close()
                return self._reply(200, b"{}")
            scenario = self.path.lstrip("/").split("/", 1)[0]
            n = self.server.counts[scenario] = self.server.counts.get(scenario, 0) + 1
        key = self.headers.get("api_key", "")
        if scenario == "ok":
            return self._reply(200, json.dumps(URL).encode())
        if scenario == "plain":
            return self._reply(200, URL.encode(), "text/plain")
        if scenario == "weird":
            return self._reply(200, b'{"unexpected": true}')
        if scenario == "bad400":
            return self._reply(400, json.dumps(BAD400).encode())
        if scenario == "unauth2155":
            return self._reply(401, b'{"code": 2155, "message": "incorrect region"}')
        if scenario == "unauth":
            return self._reply(401, b'{"message": "denied"}')
        if scenario == "echokey":
            return self._reply(401, json.dumps({"message": "bad key " + key}).encode())
        if scenario == "rate":
            if n <= 2:
                return self._reply(429, b"{}", extra={"Retry-After": "0"})
            return self._reply(200, json.dumps(URL).encode())
        if scenario == "rate-forever":
            return self._reply(429, b"{}", extra={"Retry-After": "0"})
        if scenario == "redirect":
            return self._reply(302, b"", extra={"Location": "/elsewhere" + self.path[len("/redirect"):]})
        if scenario == "err500":
            return self._reply(500, b'{"message": "boom"}')
        return self._reply(404, b'{"message": "no such scenario"}')

    do_POST = do_GET = _handle


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--log", default="mock-requests.jsonl")
    args = ap.parse_args()
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    srv.lock = threading.Lock()
    srv.counts = {}
    srv.log_path = args.log
    open(args.log, "w").close()
    print("mock listening on http://%s:%d" % (args.host, args.port), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
