"""Isolated TLS AdmissionReview listener. Reads a protected per-child snapshot on every call."""

import os
import re
import ssl
import sys
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path[:0] = [str(BASE), str(BASE / "policies"), str(BASE / "workflows")]
from evaluator.records import canonical, loads, utc

from gate import admit


def read_review(headers, stream):
    limit = 1048576
    lengths = headers.get_all("Content-Length") or []
    transfer = headers.get_all("Transfer-Encoding") or []
    if not transfer and len(lengths) == 1 and 0 < int(lengths[0]) <= limit:
        size = int(lengths[0])
        raw = stream.read(size)
        if len(raw) != size:
            raise ValueError("Incomplete body")
        return loads(raw)
    if lengths or transfer != ["chunked"]:
        raise ValueError("Unsupported framing")
    raw = bytearray()
    for _ in range(1024):
        line = stream.readline(32)
        if not re.fullmatch(rb"[0-9a-fA-F]{1,8}\r\n", line):
            raise ValueError("Invalid chunk")
        size = int(line, 16)
        if size + len(raw) > limit:
            raise ValueError("Body too large")
        part = stream.read(size)
        if len(part) != size or stream.read(2) != b"\r\n":
            raise ValueError("Incomplete chunk")
        if not size:
            return loads(bytes(raw))
        raw.extend(part)
    raise ValueError("Too many chunks")


def choose(inventory, review):
    """One security-owned catalog per child. No request-derived file paths."""
    if "targets" not in inventory:
        return inventory
    obj = review["request"]["object"]
    kind = obj["kind"]
    if kind == "Service":
        name = obj["metadata"]["name"]
    elif kind == "Pod":
        name = obj["spec"]["serviceAccountName"]
    else:
        from gate import spec_of

        name = spec_of(obj)["template"]["spec"]["serviceAccountName"]
    return inventory["targets"][obj["metadata"]["namespace"] + "/" + name]


class Listener(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            self.connection.settimeout(3)
            if (
                self.path.partition("?")[0] != "/admit"
                or self.headers.get_content_type() != "application/json"
            ):
                raise ValueError("Invalid request")
            review = read_review(self.headers, self.rfile)
            # AdmissionReview contains no keys, trust selector, receipts or reference time.
            state = choose(loads((BASE / "installed.json").read_bytes()), review)
            at = utc(datetime.now(UTC).replace(microsecond=0))

            def write_event(event):
                with (BASE / "receipts").open("ab", buffering=0) as log:
                    line = canonical(event) + b"\n"
                    if log.write(line) != len(line):
                        raise OSError
                    os.fsync(log.fileno())

            reply = admit(review, state["packet"], state["trust"], at, write_event)
            data = canonical(reply)
        except Exception as exc:
            import traceback

            (BASE / "error.log").write_text(
                type(exc).__name__
                + " "
                + str(
                    [
                        (Path(x.filename).name, x.lineno)
                        for x in traceback.extract_tb(exc.__traceback__)
                    ]
                )
            )
            self.send_error(503, "Verification unavailable")
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def serve():
    server = ThreadingHTTPServer(("", 8443), Listener)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(BASE / "tls.crt", BASE / "tls.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    (BASE / "ready").touch()
    server.serve_forever()


if __name__ == "__main__":
    serve()
