"""Post one synthetic point, log and span through a local OTLP/HTTP port-forward."""

import argparse
import json
import secrets
from http.client import HTTPConnection
from time import time_ns

MARKER = "pf.synthetic.record"


def records():
    now = time_ns()
    return {
        "metrics": {
            "name": MARKER,
            "gauge": {"dataPoints": [{"timeUnixNano": str(now), "asDouble": 1.0}]},
        },
        "logs": {"timeUnixNano": str(now), "body": {"stringValue": MARKER}},
        "spans": {
            "traceId": secrets.token_hex(16),
            "spanId": secrets.token_hex(8),
            "name": MARKER,
            "startTimeUnixNano": str(now - 1_000_000),
            "endTimeUnixNano": str(now),
        },
    }


def send(port):
    for kind, record in records().items():
        signal = "traces" if kind == "spans" else kind
        key = "logRecords" if kind == "logs" else kind
        suffix = kind.capitalize()
        body = {"resource" + suffix: [{"scope" + suffix: [{key: [record]}]}]}
        client = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            client.request(
                "POST",
                "/v1/" + signal,
                json.dumps(body),
                {"Content-Type": "application/json"},
            )
            result = client.getresponse()
            if result.status != 200 or json.loads(result.read()).get("partialSuccess"):
                raise RuntimeError(f"Collector rejected some or all {signal} data")
            print(f"{signal} accepted")
        finally:
            client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=14318)
    send(parser.parse_args().port)
