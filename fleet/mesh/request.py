"""Sent over stdin to the isolated test container. Require a connected socket."""

from http.client import HTTPConnection, RemoteDisconnected
import sys
import time


def once(caller):
    connection = HTTPConnection("hello-world.pf-mesh-test.svc.cluster.local", 80, timeout=4)
    # A DNS error, refused TCP connection or timeout cannot prove strict mTLS.
    connection.connect()
    try:
        connection.request("GET", "/")
        response = connection.getresponse()
        body = response.read(128)
        if caller == "allowed":
            return response.status == 200 and body == b"Hello, World!"
        if caller == "denied":
            return response.status == 403 and b"RBAC: access denied" in body
        return False
    except (ConnectionResetError, RemoteDisconnected, BrokenPipeError):
        return caller == "plaintext"
    finally:
        connection.close()


def verify(caller):
    for _ in range(12):
        try:
            if once(caller):
                print(
                    {
                        "allowed": "PASS allowed service account received Hello, World! (200)",
                        "denied": "PASS other sidecar identity received Envoy RBAC denial (403)",
                        "plaintext": "PASS plaintext socket connected and was closed before an HTTP response",
                    }[caller]
                )
                return
        except OSError:
            pass
        time.sleep(2)
    raise SystemExit("Unexpected mesh response for " + caller)


if __name__ == "__main__":
    verify(sys.argv[1])
