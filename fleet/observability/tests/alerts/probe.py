"""Run only in the disposable probe container on the internal Docker network."""

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import threading
import time
import urllib.request

events = []


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        for alert in body["alerts"]:
            events.append((self.path, body["receiver"], alert["labels"], alert["status"]))
        self.send_response(200)
        self.end_headers()


def send(alerts):
    endpoint = "http://router:9093/api/v2/alerts"
    request = urllib.request.Request(endpoint, json.dumps(alerts).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=4) as response:
        if response.status != 200:
            raise RuntimeError("Unexpected Alertmanager response")


def wait(expected):
    for _ in range(120):
        if all(event in events for event in expected):
            return
        time.sleep(0.25)
    raise RuntimeError(f"Missing webhook. Received {events!r}")


with HTTPServer(("0.0.0.0", 8080), Receiver) as server:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    now = datetime.now(timezone.utc)
    labels = dict(alertname="OrdersGreetingErrors", namespace="orders", service="hello-world",
                  owner="orders-engineering", environment="development", severity="warning")
    others = [dict(labels, environment="staging"), dict(labels, namespace="other"),
              dict(labels, owner="other")]
    records = [dict(labels=item, startsAt=(now - timedelta(minutes=3)).isoformat(),
                    endsAt=(now + timedelta(minutes=5)).isoformat()) for item in [labels, *others]]
    send(records)
    expected = [("/orders", "orders-engineering", labels, "firing")]
    expected.extend(("/unmatched", "unmatched", item, "firing") for item in others)
    wait(expected)
    for item in records:
        item["endsAt"] = datetime.now(timezone.utc).isoformat()
    send(records)
    expected += [(path, dest, item, "resolved") for path, dest, item, _ in expected]
    wait(expected)
    if any(event not in expected for event in events):
        raise RuntimeError("Unexpected destination or status")
    server.shutdown()
    print("Verified firing and resolved notifications. Other owners, namespaces and staging stayed separate.")
