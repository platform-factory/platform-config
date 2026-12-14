"""Check a loopback LGTM test backend against one instrumented Hello World request."""

import argparse
from http.client import HTTPConnection
import json
from pathlib import Path
import re
import secrets
import time
from urllib.parse import urlencode


def request(port, path, headers=None):
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        client.request("GET", path, headers=headers or {})
        response = client.getresponse()
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status} on {path.split('?')[0]}")
        return response.read()
    finally:
        client.close()


def verify(args, trace, start):
    def query(source, path, **params):
        url = "/api/datasources/proxy/uid/" + source + path
        return json.loads(request(args.grafana, url + "?" + urlencode(params)))

    expected = {"service.name": "hello-world", "service.version": args.version,
                "k8s.namespace.name": "orders", "deployment.environment.name": "development"}
    spans = json.loads(request(args.tempo, "/api/traces/" + trace))
    for batch in spans["batches"]:
        attrs = {a["key"]: a["value"].get("stringValue") for a in batch["resource"]["attributes"]}
        if expected.items() <= attrs.items() and attrs.get("service.instance.id"):
            break
    else:
        return False
    labels = {k.replace(".", "_"): v for k, v in expected.items()}
    labels["service_instance_id"] = attrs["service.instance.id"]
    logs = query("loki", "/loki/api/v1/query_range", start=start, end=time.time_ns(),
                 query='{service_name="hello-world"} |= "Serving the greeting"')
    if not any(row["stream"].get("trace_id") == trace and labels.items() <= row["stream"].items()
               for row in logs["data"]["result"]):
        return False
    result = query("prometheus", "/api/v1/query_range", start=start / 1e9,
                   end=time.time(), step=3, query='http_server_request_duration_seconds_count'
                   '{service_name="hello-world",http_route="/",http_response_status_code="200"}')
    return any(labels.items() <= row["metric"].items() and any(float(v) > 0 for _, v in row["values"])
               for row in result["data"]["result"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--grafana", required=True, type=int)
    parser.add_argument("--tempo", required=True, type=int)
    parser.add_argument("--version", required=True)
    parser.add_argument("--receipt", required=True, type=Path)
    parser.add_argument("--http", type=int, help="omit for read-only replay")
    args = parser.parse_args()
    if args.http:
        trace = secrets.token_hex(16)
        start = time.time_ns() - 2_000_000_000
        with args.receipt.open("x") as receipt:
            value = request(args.http, "/", {"traceparent": f"00-{trace}-{secrets.token_hex(8)}-01"})
            if value != b"Hello, World!":
                raise RuntimeError("Unexpected response")
            json.dump(dict(trace=trace, start=start), receipt)
    else:
        data = json.loads(args.receipt.read_text())
        trace, start = data["trace"], data["start"]
        if not re.fullmatch("[0-9a-f]{32}", trace) or type(start) is not int:
            raise ValueError("Malformed receipt")
    end = time.monotonic() + 90
    while True:
        try:
            if verify(args, trace, start):
                print("Trace and log match. HTTP metric matches the instance and release.",
                      "Read-only replay." if not args.http else "Initial request.")
                return
        except (RuntimeError, OSError, KeyError, ValueError) as exc:
            if time.monotonic() >= end:
                raise RuntimeError("Telemetry query failed") from exc
        if time.monotonic() >= end:
            raise RuntimeError("Timed out waiting for correlated telemetry")
        time.sleep(3)


if __name__ == "__main__":
    main()
