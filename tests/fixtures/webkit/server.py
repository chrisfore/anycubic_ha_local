"""A stand-in Home Assistant for scripts/webkit_check.sh: the real printer page with canned
answers, a video that never ends and a camera address that changes every 1.5 s.

python3 server.py <port> ok|hang      (hang: a button's request gets no answer)
"""
import importlib.util
import json
import os
import struct
import sys
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "device_page", Path(__file__).resolve().parents[3] / "custom_components/anycubic/device_page.py")
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
PORT, HANG = int(sys.argv[1]), sys.argv[2] == "hang"
BASE = "/api/anycubic/octoprint"
CSP = _module.policy("n0")
ORCA = ("if (window.fetch) { const originalFetch = window.fetch;"
        " window.fetch = function(input, init = {}) { init.headers = init.headers || {};"
        " init.headers['X-API-Key'] = 'k'; return originalFetch(input, init); }; }")


def quicker(text: str, name: str, value: int) -> str:
    before, found, after = text.partition(f"var {name} = ")
    assert found, name
    return before + found + str(value) + after[after.index(";"):]


PAGE = quicker(quicker(_module.page("n0"), "CAMERA_MS", 1500), "SEND_MS", 4000)
PAGE = PAGE.replace("<head>", f'<head><script nonce="n0">{ORCA}</script>', 1).encode()


def picture(size: int = 160) -> bytes:
    """Noise: a stream with some weight."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\0" + os.urandom(size * 3) for _ in range(size))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


FRAME = picture()
PART = b"--f\r\nContent-Type: image/png\r\nContent-Length: %d\r\n\r\n" % len(FRAME) + FRAME + b"\r\n"
lock = threading.Lock()
streams: set = set()
seen = {"addresses": 0, "streams": 0, "peak": 0, "posts": [], "speed": "standard"}
JOB = {"job": {"file": {"display": "part.gcode"}}, "progress": {"completion": 42}, "state": "Printing",
       "anycubic": {"name": "Printer", "layer": 1, "layers": 9, "elapsed_minutes": 5, "left_minutes": 7}}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:
        pass

    def reply(self, body, kind: str = "application/json", status: int = 200) -> None:
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        if kind == "text/html":
            self.send_header("Content-Security-Policy", CSP)
        self.end_headers()
        self.wfile.write(body)

    def stream(self) -> None:
        with lock:
            streams.add(self)
            seen["streams"] += 1
            seen["peak"] = max(seen["peak"], len(streams))
        try:
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace;boundary=f")
            self.send_header("Connection", "close")
            self.end_headers()
            while True:
                self.wfile.write(PART)
                time.sleep(0.05)
        except OSError:
            pass
        with lock:
            streams.discard(self)
        self.close_connection = True

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        seen["posts"].append(body)
        if HANG:
            time.sleep(60)
            return
        seen["speed"] = body.get("mode", seen["speed"])
        self.send_response(204)
        self.end_headers()

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        if path.startswith("/api/camera_proxy_stream/"):
            self.stream()
        elif path == BASE:
            self.reply(PAGE, "text/html")
        elif path == BASE + "/api/job":
            self.reply(JOB)
        elif path == BASE + "/api/printer":
            self.reply({"temperature": {"tool0": {"actual": 210, "target": 210}}})
        elif path == BASE + "/api/anycubic/camera":
            seen["addresses"] += 1
            self.reply({"url": f"/api/camera_proxy_stream/camera.p?token=t{seen['addresses']}",
                        "source": "Printer camera"})
        elif path == BASE + "/api/anycubic/status":
            self.reply({"look": "mountain", "light": {"available": True, "on": True}, "ace": [],
                        "speed": {"mode": seen["speed"], "available": True, "percent": None}})
        elif path == "/seen":
            self.reply(seen)
        else:
            self.reply(b"", "text/plain", 404)


ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
