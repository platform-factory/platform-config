"""Compare the staged objects to a fresh offline render and test policy boundaries."""

import argparse
from http.client import RemoteDisconnected
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

import yaml

from render import CONTROL, TEST, MARK, REV, PROXY, PILOT, check, render, release
from request import once


def check_requests():
    for caller, status, body, expected in (
        ("allowed", 200, b"Hello, World!", True),
        ("allowed", 200, b"wrong", False),
        ("denied", 403, b"RBAC: access denied", True),
        ("denied", 403, b"unrelated", False),
        ("plaintext", 403, b"RBAC: access denied", False),
        ("plaintext", 200, b"Hello, World!", False),
    ):
        with patch("request.HTTPConnection") as client:
            response = client.return_value.getresponse.return_value
            response.status = status
            response.read.return_value = body
            check(once(caller) is expected, f"Incorrect result for {caller} HTTP {status}")
    for caller in ("plaintext", "denied", "allowed"):
        with patch("request.HTTPConnection") as client:
            client.return_value.getresponse.side_effect = RemoteDisconnected()
            check(once(caller) is (caller == "plaintext"), "Incorrect connection handling")
    with patch("request.HTTPConnection") as client:
        client.return_value.connect.side_effect = ConnectionRefusedError()
        try:
            once("plaintext")
        except ConnectionRefusedError:
            return
        raise ValueError("Pre-connect refusal must not prove mTLS")


def validate(stages):
    namespaces = {o["metadata"]["name"] for o in stages["namespaces"]}
    check(namespaces == {CONTROL, TEST}, "Wrong namespace scope")
    for docs in stages.values():
        for doc in docs:
            name, kind = doc["metadata"]["name"], doc["kind"]
            metadata = doc["metadata"]
            check(metadata["labels"][MARK] == REV, "Missing ownership")
            if kind == "Namespace":
                check(set(metadata["labels"]) == {MARK}, "Unwanted namespace labels")
            elif kind in ("ClusterRole", "ClusterRoleBinding"):
                check(name == "istiod-clusterrole-pfmesh-pf-mesh-control", "Unexpected cluster authority")
                if kind == "ClusterRole":
                    for rule in doc["rules"]:
                        writes = set(rule["verbs"]) - {"get", "list", "watch"}
                        check(
                            not writes
                            or (
                                writes == {"create"}
                                and rule["resources"] in (["tokenreviews"], ["subjectaccessreviews"])
                            ),
                            "Unexpected cluster write",
                        )
                        check(
                            not {"*", "secrets", "configmaps"} & set(rule["resources"]),
                            "Excessive cluster access",
                        )
            elif kind == "CustomResourceDefinition":
                check(doc["spec"]["group"].endswith(".istio.io"), "Foreign CRD")
            else:
                check(metadata.get("namespace") in namespaces, "Unexpected namespace")
            check(
                kind
                not in {
                    "Gateway",
                    "GatewayClass",
                    "Ingress",
                    "DaemonSet",
                    "MutatingWebhookConfiguration",
                    "ValidatingWebhookConfiguration",
                },
                f"Unexpected integration {kind}",
            )
            if kind == "Service":
                check(doc["spec"].get("type", "ClusterIP") == "ClusterIP", "Service must be private")
    gateway_rules = [
        (doc["metadata"].get("namespace"), rule)
        for doc in stages["control"]
        if doc["kind"] in ("Role", "ClusterRole")
        for rule in doc["rules"]
        if any(group == "gateway.networking.k8s.io" for group in rule["apiGroups"])
    ]
    check(
        gateway_rules
        == [
            (
                TEST,
                {
                    "apiGroups": ["gateway.networking.k8s.io"],
                    "resources": ["gateways"],
                    "verbs": ["get", "list", "watch"],
                },
            )
        ],
        "Only the test namespace may grant Gateway discovery",
    )
    (pilot,) = [o for o in stages["control"] if o["kind"] == "Deployment"]
    (pilot_container,) = pilot["spec"]["template"]["spec"]["containers"]
    check(pilot_container["image"] == PILOT, "Unexpected pilot image")
    env = {e["name"]: e.get("value") for e in pilot_container["env"]}
    check(env["ISTIO_WATCH_NAMESPACE"] == TEST, "Wrong Istio informer scope")
    for suffix in ("", "_STATUS", "_DEPLOYMENT_CONTROLLER", "_GATEWAYCLASS_CONTROLLER"):
        check(env["PILOT_ENABLE_GATEWAY_API" + suffix] == "false", "Unexpected Gateway API access")
    (strict,) = [o for o in stages["policy"] if o["kind"] == "PeerAuthentication"]
    check(strict["spec"] == {"mtls": {"mode": "STRICT"}}, "Require strict mTLS")
    (policy,) = [o["spec"] for o in stages["policy"] if o["kind"] == "AuthorizationPolicy"]
    check(
        policy["action"] == "ALLOW" and policy["selector"]["matchLabels"] == {"app": "hello-world"},
        "Wrong server",
    )
    (rule,) = policy["rules"]
    check(
        rule["from"] == [{"source": {"principals": ["cluster.local/ns/pf-mesh-test/sa/allowed"]}}],
        "Unexpected principal",
    )
    check(
        rule["to"] == [{"operation": {"ports": ["8080"], "methods": ["GET"], "paths": ["/"]}}],
        "Unexpected operation",
    )
    accounts = {"hello-world": "server", "allowed": "allowed", "denied": "denied", "plaintext": "allowed"}
    for pod in stages["pods"]:
        spec = pod["spec"]
        name = pod["metadata"]["name"]
        check(spec["serviceAccountName"] == accounts.pop(name), "Unexpected service account")
        check(spec["automountServiceAccountToken"] is False, "Unexpected default token")
        containers = {c["name"]: c for c in spec["containers"]}
        if name == "hello-world":
            check(containers["test"]["image"] == release(), "Unapproved server image")
        if name == "plaintext":
            check(set(containers) == {"test"} and not spec.get("initContainers"), "Unexpected injection")
        else:
            check(containers["istio-proxy"]["image"] == PROXY, "Wrong proxy image")
            (init,) = spec["initContainers"]
            check(init["image"] == PROXY and not init["securityContext"]["privileged"], "Unexpected init")
            check(
                set(init["securityContext"]["capabilities"]["add"]) == {"NET_ADMIN", "NET_RAW"},
                "Unexpected capabilities",
            )
    check(not accounts, "Missing workloads")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("distribution", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    rendered = render(args.distribution.resolve())
    paths = []
    for stage, docs in rendered.items():
        path = args.output / (stage + ".yaml")
        check(path.read_text() == yaml.safe_dump_all(docs, sort_keys=False), f"Unexpected content in {path}")
        paths.append(path)
    validate(rendered)
    check_requests()
    subprocess.run(
        [args.distribution / "bin/istioctl", "analyze", "--use-kube=false", "--all-namespaces", *paths],
        env={**os.environ, "KUBECONFIG": os.devnull},
        check=True,
    )
    print("Verified offline scope, images, injection, policy and positive and negative probes")
