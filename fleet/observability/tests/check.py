"""Render offline. Set COLLECTOR_DOCKER=1 to validate and smoke-test the pinned image."""

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import smoke
import yaml

ROOT = Path(__file__).resolve().parents[1]
EXPORT = {
    "host": "ingest.example.net",
    "addresses": ["192.0.2.23"],
    "authorizationSecret": {"name": "collector-auth", "key": "authorization"},
}


def render(namespace="observability", reject=False, **values):
    result = subprocess.run(
        [
            os.getenv("HELM", "helm"),
            "template",
            "otel",
            str(ROOT),
            "-n",
            namespace,
            "-f",
            "-",
        ],
        check=False,
        input=json.dumps(values),
        capture_output=True,
        text=True,
    )
    if reject:
        if not result.returncode or not (
            "schema" in result.stderr or "install in the observability" in result.stderr
        ):
            raise AssertionError(
                f"Expected validation error for {values}: {result.stderr}"
            )
        return
    if result.returncode:
        raise AssertionError(result.stderr)
    return {
        (doc["kind"], doc["metadata"]["namespace"]): doc
        for doc in yaml.safe_load_all(result.stdout)
        if doc
    }


def collector(docs):
    config = docs["ConfigMap", "observability"]["data"]["collector.yaml"]
    pod = docs["Deployment", "observability"]["spec"]["template"]["spec"]
    return config, pod["containers"][0]


class Chart(unittest.TestCase):
    def test_disabled(self):
        self.assertEqual(render(), {})
        self.assertEqual(render(allowHelloWorld=True, export=EXPORT), {})

    def test_diagnostic_only(self):
        docs = render(enabled=True)
        self.assertEqual(
            set(docs),
            {
                (kind, "observability")
                for kind in (
                    "ServiceAccount",
                    "ConfigMap",
                    "NetworkPolicy",
                    "Service",
                    "Deployment",
                )
            },
        )
        policy = docs["NetworkPolicy", "observability"]["spec"]
        self.assertEqual(policy["policyTypes"], ["Ingress", "Egress"])
        self.assertNotIn("ingress", policy)
        self.assertNotIn("egress", policy)
        svc = docs["Service", "observability"]["spec"]
        self.assertEqual(svc["type"], "ClusterIP")
        self.assertEqual({port["port"] for port in svc["ports"]}, {4317, 4318})
        pod = docs["Deployment", "observability"]["spec"]["template"]["spec"]
        self.assertFalse(pod["automountServiceAccountToken"])
        raw, container = collector(docs)
        self.assertRegex(container["image"], r"@sha256:[0-9a-f]{64}$")
        self.assertEqual([e["name"] for e in container["env"]], ["GOMEMLIMIT"])
        self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
        cfg = yaml.safe_load(raw)
        self.assertEqual(cfg["exporters"], {"debug": {"verbosity": "basic"}})
        pipes = cfg["service"]["pipelines"]
        self.assertEqual(set(pipes), {"logs", "metrics", "traces"})
        for pipe in pipes.values():
            self.assertEqual(pipe["receivers"], ["otlp"])
            self.assertEqual(pipe["processors"], ["memory_limiter"])
            self.assertEqual(pipe["exporters"], ["debug"])

    def test_sender_rules_are_paired(self):
        docs = render(enabled=True, allowHelloWorld=True)
        for src, direction, peer, dest, app in (
            ("observability", "ingress", "from", "orders", "hello-world"),
            ("orders", "egress", "to", "observability", "otel-collector"),
        ):
            policy = docs["NetworkPolicy", src]["spec"]
            (rule,) = policy[direction]
            self.assertEqual({p["port"] for p in rule["ports"]}, {4317, 4318})
            (target,) = rule[peer]
            self.assertEqual(
                target["namespaceSelector"]["matchLabels"][
                    "kubernetes.io/metadata.name"
                ],
                dest,
            )
            self.assertEqual(
                target["podSelector"]["matchLabels"]["app.kubernetes.io/name"], app
            )

    def test_export_by_reference(self):
        docs = render(enabled=True, export=EXPORT)
        self.assertNotIn(("Secret", "observability"), docs)
        raw, container = collector(docs)
        self.assertEqual(
            container["env"][1],
            {
                "name": "OTLP_AUTHORIZATION",
                "valueFrom": {"secretKeyRef": EXPORT["authorizationSecret"]},
            },
        )
        cfg = yaml.safe_load(raw)
        self.assertEqual(set(cfg["exporters"]), {"otlp_http"})
        for pipe in cfg["service"]["pipelines"].values():
            self.assertEqual(pipe["exporters"], ["otlp_http"])
        upstream = cfg["exporters"]["otlp_http"]
        self.assertEqual(upstream["endpoint"], "https://ingest.example.net")
        self.assertEqual(
            upstream["headers"], {"Authorization": "${env:OTLP_AUTHORIZATION}"}
        )
        dns, export = docs["NetworkPolicy", "observability"]["spec"]["egress"]
        self.assertEqual({p["port"] for p in dns["ports"]}, {53})
        self.assertEqual(
            export,
            {
                "to": [{"ipBlock": {"cidr": "192.0.2.23/32"}}],
                "ports": [{"protocol": "TCP", "port": 443}],
            },
        )

    def test_rejections(self):
        for override in (
            {"namespace": "orders"},
            {"service": {"type": "LoadBalancer"}},
            {"export": {"host": "ingest.example.net"}},
            {"export": dict(EXPORT, authorization="unapproved")},
            {"export": dict(EXPORT, host="http://example.net")},
            {"export": dict(EXPORT, host="name@host.example.net")},
            {"export": dict(EXPORT, addresses=["0.0.0.0/0"])},
            {"export": dict(EXPORT, authorizationSecret={"name": "auth"})},
        ):
            with self.subTest(override=override):
                render(enabled=True, reject=True, **override)


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=120).strip()


@unittest.skipUnless(os.getenv("COLLECTOR_DOCKER") == "1", "set COLLECTOR_DOCKER=1")
class Runtime(unittest.TestCase):
    def test_pinned_collector(self):
        # Keep the mount on the same filesystem as the checkout for Docker VMs.
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            config = Path(tmp) / "collector.yaml"
            common = [
                "run",
                "--rm",
                "--read-only",
                "--cap-drop=ALL",
                "--user",
                "10001:10001",
                "--security-opt",
                "no-new-privileges",
                "--memory",
                "192m",
                "--cpus",
                "0.25",
                "-v",
                f"{config}:/config/collector.yaml:ro",
                "-e",
                "GOMEMLIMIT=112MiB",
            ]
            for backend in (EXPORT, {}):
                raw, c = collector(render(enabled=True, export=backend))
                config.write_text(raw)
                config.chmod(0o644)
                docker(
                    *common,
                    "--network",
                    "none",
                    "-e",
                    "OTLP_AUTHORIZATION=synthetic",
                    c["image"],
                    "validate",
                    *c["args"],
                )
            cid = docker(
                *common,
                "-d",
                "-p",
                "127.0.0.1::4318",
                "-p",
                "127.0.0.1::13133",
                c["image"],
                *c["args"],
            )
            try:
                health, http = (
                    int(docker("port", cid, port).rsplit(":", 1)[1])
                    for port in ("13133/tcp", "4318/tcp")
                )
                for _ in range(50):
                    try:
                        conn = smoke.HTTPConnection("127.0.0.1", health, timeout=2)
                        conn.request("GET", "/")
                        if conn.getresponse().status == 200:
                            break
                    except OSError:
                        pass
                    finally:
                        conn.close()
                    time.sleep(0.2)
                else:
                    self.fail("No health response")
                smoke.send(http)
                for _ in range(30):
                    logs = subprocess.check_output(
                        ["docker", "logs", cid], text=True, stderr=subprocess.STDOUT
                    )
                    if all(
                        f'"{key}": 1' in logs
                        for key in ("data points", "log records", "spans")
                    ):
                        break
                    time.sleep(0.2)
                else:
                    self.fail(logs)
                self.assertNotIn(smoke.MARKER, logs)
            finally:
                docker("rm", "--force", cid)


if __name__ == "__main__":
    unittest.main()
