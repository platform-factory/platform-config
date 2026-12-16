"""Run a private OTLP integration using the rendered Collector, mTLS and .NET fixture."""

import gzip
import json
import os
import secrets
import ssl
import subprocess
import sys
import tempfile
from http.client import HTTPConnection, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import sleep, time_ns

PYTHON = (
    "python@sha256:b47659d21a60135f52f162f9a9234784dcef99bdbaf6cd57c8486bfd0eddb29d"
)
SERVICE = "otel-hello-world.observability.svc.cluster.local"
BACKENDS = ["logs", "metrics", "traces", "new-traces"]
MARKER = "forbidden-fixture-value"


class Receiver(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        signal = self.path.split("/")[-1]
        host = self.headers["Host"].split(".")[0]
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        if (
            signal not in {"metrics", "logs", "traces"}
            or host not in BACKENDS
            or host.removeprefix("new-") != signal
            or self.headers.get("Authorization") != "fixture-" + signal
            or any(
                field.encode() not in body
                for field in (
                    "hello-world",
                    "orders-engineering",
                    "development",
                    "k8s.namespace.name",
                )
            )
            or MARKER.encode() in body
            or (signal == "logs" and b"[redacted]" not in body)
        ):
            print("rejected", signal, host, flush=True)
            self.send_error(403)
            return
        print("accepted", signal, host, flush=True)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-protobuf")
        self.send_header("Content-Length", "0")
        self.end_headers()


def receive():
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain("/certs/tls.crt", "/certs/tls.key")
    server = ThreadingHTTPServer(("", 443), Receiver)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


def probe():
    tls = ssl.create_default_context(cafile="/certs/ca.crt")
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    for cert in (None, "untrusted", "tls"):
        if cert:
            tls.load_cert_chain("/certs/" + cert + ".crt", "/certs/" + cert + ".key")
        conn = HTTPSConnection(SERVICE, 4318, context=tls, timeout=3)
        request = {
            "resourceLogs": [
                {
                    "resource": {
                        "attributes": [
                            {"key": "pf.owner.group", "value": {"stringValue": MARKER}}
                        ]
                    },
                    "scopeLogs": [
                        {
                            "logRecords": [
                                {
                                    "timeUnixNano": str(time_ns()),
                                    "body": {"stringValue": MARKER},
                                }
                            ]
                        }
                    ],
                }
            ]
        }
        try:
            conn.request(
                "POST",
                "/v1/logs",
                json.dumps(request),
                {"Content-Type": "application/json"},
            )
            status = conn.getresponse().status
        except (ssl.SSLError, ConnectionResetError):
            if cert == "tls":
                raise
            continue
        finally:
            conn.close()
        if cert != "tls" or status != 200:
            raise RuntimeError("unexpected sender acceptance")
    app = HTTPConnection("application", 8080, timeout=5)
    app.request("GET", "/")
    if app.getresponse().read() != b"Hello, World!":
        raise RuntimeError("greeting failed")
    app.close()


def certificates(root):
    def openssl(*args):
        subprocess.run(["openssl", *args], cwd=root, check=True, capture_output=True)

    for peer in ("collector", "receiver", "sender"):
        (root / peer).mkdir()
    for authority in ("receiver", "sender", "collector"):
        openssl(
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=" + authority,
            "-keyout",
            authority + ".key",
            "-out",
            authority + ".crt",
            "-addext",
            "basicConstraints=critical,CA:TRUE",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
            "-addext",
            "subjectKeyIdentifier=hash",
        )
    hosts = ",".join("DNS:" + name + ".example.invalid" for name in BACKENDS)
    for peer, authority, usage, sans in (
        ("collector/tls", "collector", "serverAuth", "DNS:" + SERVICE),
        ("receiver/tls", "receiver", "serverAuth", hosts),
        ("sender/tls", "sender", "clientAuth", "DNS:hello-world"),
        ("sender/untrusted", "collector", "clientAuth", "DNS:hello-world"),
    ):
        openssl(
            "req",
            "-new",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-subj",
            "/CN=fixture",
            "-keyout",
            peer + ".key",
            "-out",
            "req",
        )
        (root / "ext").write_text(
            f"subjectAltName={sans}\nextendedKeyUsage={usage}\nauthorityKeyIdentifier=keyid:always\n"
        )
        openssl(
            "x509",
            "-req",
            "-in",
            "req",
            "-CA",
            authority + ".crt",
            "-CAkey",
            authority + ".key",
            "-CAcreateserial",
            "-days",
            "1",
            "-extfile",
            "ext",
            "-out",
            peer + ".crt",
        )
    for path, authority in (
        ("sender/ca", "collector"),
        ("collector/client-ca", "sender"),
        ("collector/export-ca", "receiver"),
    ):
        (root / (path + ".crt")).write_bytes((root / (authority + ".crt")).read_bytes())
    for path in root.glob("*/*"):
        path.chmod(0o644)
    for path in (root / "sender").glob("untrusted.*"):
        path.rename(root / path.name)


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=120).strip()


def exercise():
    import yaml
    from check import ROOT, collector, render

    if not docker(
        "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"
    ).startswith("unix://"):
        raise RuntimeError("local Docker required")
    if os.environ.get("DOCKER_HOST", "unix://").startswith("unix://") is False:
        raise RuntimeError("local Docker required")
    values = yaml.safe_load((ROOT / "examples/secure.yaml").read_text())
    app = docker("build", "--quiet", str(ROOT.parents[2] / "hello-world"))
    with tempfile.TemporaryDirectory(dir=ROOT) as directory:
        tmp = Path(directory)
        certificates(tmp)
        probes = tmp / "probe"
        probes.mkdir()
        for path in (tmp / "sender").iterdir():
            (probes / path.name).write_bytes(path.read_bytes())
        for path in tmp.glob("untrusted.*"):
            path.rename(probes / path.name)
        common = [
            "--read-only",
            "--security-opt",
            "no-new-privileges",
            "--cap-drop",
            "ALL",
        ]
        network = docker(
            "network", "create", "--internal", "otlp-" + secrets.token_hex(8)
        )
        active = []

        def start(*args):
            cid = docker("run", "-d", "--network", network, *common, *args)
            active.append(cid)
            return cid

        def mount(peer, dest="/certs"):
            return ["-v", f"{tmp / peer}:{dest}:ro"]

        try:
            script = ["-v", f"{Path(__file__).resolve()}:/test.py:ro"]
            aliases = [
                item
                for host in BACKENDS
                for item in ("--network-alias", host + ".example.invalid")
            ]
            backend = start(
                *mount("receiver"),
                *aliases,
                *script,
                PYTHON,
                "python3",
                "/test.py",
                "receive",
            )
            sender = None
            for phase, destination in enumerate(("traces", "new-traces")):
                traces = values["secure"]["destinations"]["traces"]
                traces["host"] = destination + ".example.invalid"
                traces["addresses"] = ["192.0.2." + str(12 + phase)]
                raw, container = collector(render(**values))
                config = tmp / "collector.yaml"
                config.write_text(raw)
                exports = [
                    item
                    for key in ("metrics", "traces", "logs")
                    for item in ("-e", f"OTLP_{key.upper()}_AUTH=fixture-{key}")
                ]
                args = [
                    *mount("collector"),
                    *mount("collector.yaml", "/config/collector.yaml"),
                    *exports,
                ]
                docker(
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    *common,
                    *args,
                    container["image"],
                    "validate",
                    *container["args"],
                )
                cid = start(
                    *args,
                    "--network-alias",
                    SERVICE,
                    container["image"],
                    *container["args"],
                )
                if sender is None:
                    sender = start(
                        *mount("sender", "/var/run/pf-otlp"),
                        "--network-alias",
                        "application",
                        "-e",
                        "PF_TELEMETRY=mtls",
                        "-e",
                        "OTEL_METRIC_EXPORT_INTERVAL=1000",
                        "-e",
                        "OTEL_BSP_SCHEDULE_DELAY=500",
                        "-e",
                        "OTEL_BLRP_SCHEDULE_DELAY=500",
                        app,
                    )
                sleep(2)
                previous = docker("logs", backend).splitlines()
                docker(
                    "run",
                    "--rm",
                    "--network",
                    network,
                    *common,
                    *mount("probe"),
                    *script,
                    PYTHON,
                    "python3",
                    "/test.py",
                    "probe",
                )
                expected = {
                    "accepted metrics metrics",
                    "accepted logs logs",
                    "accepted traces " + destination,
                }
                for _ in range(60):
                    current = docker("logs", backend).splitlines()[len(previous) :]
                    if any(line.startswith("rejected") for line in current):
                        raise RuntimeError("untrusted metadata or destination")
                    if (
                        set(current) == expected
                        and current.count("accepted logs logs") >= 2
                    ):
                        break
                    sleep(0.25)
                else:
                    raise RuntimeError(f"missing deliveries: {expected - set(current)}")
                print(
                    "Collector",
                    phase + 1,
                    "verified",
                    sorted(expected),
                    "unsigned and wrong client refused, redaction verified",
                )
                docker("rm", "-f", cid)
                active.remove(cid)
            if docker("inspect", "--format", "{{.State.Running}}", sender) != "true":
                raise RuntimeError("unexpected sender restart")
            print("same running sender through trace-only destination change")
        except Exception:
            for cid in active:
                subprocess.run(["docker", "logs", "--tail", "12", cid], check=False)
            raise
        finally:
            if active:
                docker("rm", "-f", *active)
            docker("network", "rm", network)


if __name__ == "__main__":
    {"exercise": exercise, "probe": probe, "receive": receive}[
        sys.argv[1] if len(sys.argv) > 1 else "exercise"
    ]()
