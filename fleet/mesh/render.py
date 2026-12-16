"""Render one temporary revision without any admission or gateway controller."""

import argparse
from copy import deepcopy
import os
from pathlib import Path
import re
import subprocess
import tempfile

import yaml


HERE = Path(__file__).resolve().parent
CONTROL = "pf-mesh-control"
TEST = "pf-mesh-test"
REV = "pfmesh"
MARK = "mesh-proof.platform-factory.dev/owner"
PILOT = "docker.io/istio/pilot:1.31.5@sha256:003dcc55825e30df4a77160a6398eee3abfb435ecb30ea13b10210f966d12094"
PROXY = (
    "docker.io/istio/proxyv2:1.31.5@sha256:3a859d99ee5716a74a858769ea458c8324fa4f4b284ed34dacb4ea57393edeef"
)
CLIENT = "docker.io/library/python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3"


def check(condition, message):
    if not condition:
        raise ValueError(message)


def release():
    values = yaml.safe_load((HERE.parent / "tests/fixtures/pilot-development.yaml").read_text())
    (entry,) = [
        row for row in values["releases"] if row["domain"] == "orders" and row["name"] == "hello-world"
    ]
    check(
        values.get("environment") == "development"
        and entry.get("approved") is True
        and entry.get("environment", "development") == "development"
        and re.fullmatch(
            r"us-central1-docker\.pkg\.dev/[a-z0-9-]+/workloads/hello-world@sha256:[0-9a-f]{64}",
            entry["image"],
        ),
        "Need a digest-approved development Hello World release",
    )
    return entry["image"]


def resource(kind, name, namespace=None, api="v1", **extra):
    metadata = {"name": name}
    if namespace:
        metadata["namespace"] = namespace
    return {"apiVersion": api, "kind": kind, "metadata": metadata, **extra}


def subject(name, account):
    server = name == "hello-world"
    container = {
        "name": "test",
        "image": release() if server else CLIENT,
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "runAsNonRoot": True,
            "runAsUser": 65532,
            "capabilities": {"drop": ["ALL"]},
        },
        "resources": {
            "requests": {"cpu": "20m", "memory": "96Mi" if server else "32Mi"},
            "limits": {"cpu": "250m", "memory": "192Mi" if server else "64Mi"},
        },
    }
    if server:
        container["ports"] = [{"name": "http", "containerPort": 8080}]
        container["readinessProbe"] = {"httpGet": {"port": 8080, "path": "/healthz"}, "periodSeconds": 3}
    else:
        container["command"] = ["python3", "-IB", "-c", "import time; time.sleep(3600)"]
    obj = resource(
        "Pod",
        name,
        TEST,
        spec={
            "serviceAccountName": account,
            "automountServiceAccountToken": False,
            "activeDeadlineSeconds": 3600,
            "restartPolicy": "Never",
            "securityContext": {"seccompProfile": {"type": "RuntimeDefault"}},
            "containers": [container],
        },
    )
    obj["metadata"]["labels"] = {"app": name}
    return obj


def local(*cmd, body=None):
    result = subprocess.check_output(cmd, input=body, text=True, env={**os.environ, "KUBECONFIG": os.devnull})
    return [o for o in yaml.safe_load_all(result) if o]


def narrowed_rbac(control):
    # Namespaced watches are explicitly restricted by ISTIO_WATCH_NAMESPACE.
    # The cluster binding only needs discovery of cluster-scoped types and token checks.
    (role,) = [o for o in control if o["kind"] == "ClusterRole"]
    read = ["get", "list", "watch"]
    role["rules"] = [
        {"apiGroups": [group], "resources": resources, "verbs": read}
        for group, resources in (
            ("", ["namespaces", "nodes"]),
            ("apiextensions.k8s.io", ["customresourcedefinitions"]),
            (
                "admissionregistration.k8s.io",
                ["mutatingwebhookconfigurations", "validatingwebhookconfigurations"],
            ),
            ("networking.k8s.io", ["ingressclasses"]),
        )
    ] + [
        {"apiGroups": ["authentication.k8s.io"], "resources": ["tokenreviews"], "verbs": ["create"]},
        {"apiGroups": ["authorization.k8s.io"], "resources": ["subjectaccessreviews"], "verbs": ["create"]},
    ]
    reader = [
        {"apiGroups": [""], "resources": ["pods", "services", "secrets", "endpoints"], "verbs": read},
        {"apiGroups": [""], "resources": ["configmaps"], "verbs": read + ["create", "update", "patch"]},
        {"apiGroups": ["discovery.k8s.io"], "resources": ["endpointslices"], "verbs": read},
        {"apiGroups": ["networking.k8s.io"], "resources": ["ingresses"], "verbs": read},
        {
            "apiGroups": [
                f"{group}.istio.io" for group in ("security", "networking", "telemetry", "extensions")
            ],
            "resources": ["*"],
            "verbs": read,
        },
    ]
    (own,) = [o for o in control if o["kind"] == "Role"]
    own["rules"] = [r for r in own["rules"] if r["resources"] in (["secrets"], ["leases"])] + deepcopy(reader)
    # Istiod still starts a Gateway informer when the API is installed.
    # Give it read access in the test namespace only.
    reader.append({"apiGroups": ["gateway.networking.k8s.io"], "resources": ["gateways"], "verbs": read})
    (binding,) = [o for o in control if o["kind"] == "RoleBinding"]
    other = deepcopy(binding)
    other["metadata"]["namespace"] = TEST
    control.extend(
        [resource("Role", own["metadata"]["name"], TEST, "rbac.authorization.k8s.io/v1", rules=reader), other]
    )


def inject(distribution, configs):
    docs = [subject("hello-world", "server"), subject("allowed", "allowed"), subject("denied", "denied")]
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        for name in ("mesh", "config", "values"):
            (root / name).write_text(configs[name])
        pods = local(
            distribution / "bin/istioctl",
            "kube-inject",
            "--revision",
            REV,
            "--injectConfigFile",
            root / "config",
            "--meshConfigFile",
            root / "mesh",
            "--valuesFile",
            root / "values",
            "-f",
            "-",
            body=yaml.safe_dump_all(docs),
        )
    check(len(pods) == 3, "Unexpected injection count")
    for obj in pods:
        spec = obj["spec"]
        (proxy,) = [c for c in spec["containers"] if c["name"] == "istio-proxy"]
        (init,) = spec["initContainers"]
        for c in (proxy, init):
            check(c["image"] == PROXY.split("@")[0], "Unexpected proxy release")
            c["image"] = PROXY
        check(
            init["name"] == "istio-init" and not init["securityContext"]["privileged"],
            "Unexpected init container",
        )
        obj.pop("status", None)
    return pods + [subject("plaintext", "allowed")]


def render(distribution):
    helm = os.environ.get("HELM", "helm")
    charts = distribution / "manifests/charts"
    flags = ["--namespace", CONTROL, "--kube-version", "1.36.6"]
    base = local(
        helm,
        "template",
        "pf-base",
        charts / "base",
        *flags,
        "--set",
        f"global.istioNamespace={CONTROL},global.enableReaderRBAC=false,defaultRevision={REV}",
    )
    crds = [o for o in base if o["kind"] == "CustomResourceDefinition"]
    check(len(crds) == 15 and all(o["spec"]["group"].endswith(".istio.io") for o in crds), "Wrong CRD set")
    control = local(
        helm,
        "template",
        "pfmesh",
        charts / "istio-control/istio-discovery",
        *flags,
        "-f",
        HERE / "values.yaml",
    )
    configs = {}
    for obj in control:
        kind = obj["kind"]
        check(
            kind
            in (
                "Deployment",
                "ServiceAccount",
                "Service",
                "ConfigMap",
                "Role",
                "RoleBinding",
                "ClusterRole",
                "ClusterRoleBinding",
            ),
            f"Unexpected control resource {kind}",
        )
        check(obj["metadata"].get("namespace", CONTROL) == CONTROL, "Wrong control namespace")
        if kind == "ConfigMap":
            configs.update(obj["data"])
        if kind == "Deployment":
            (pilot,) = obj["spec"]["template"]["spec"]["containers"]
            check(pilot["image"] == PILOT.split("@")[0], "Unexpected controller release")
            pilot["image"] = PILOT
    narrowed_rbac(control)
    fixture = list(yaml.safe_load_all((HERE / "fixture.yaml").read_text()))
    fixture += [
        resource("ServiceAccount", name, TEST, automountServiceAccountToken=False)
        for name in ("server", "allowed", "denied")
    ]
    stages = {
        "namespaces": [resource("Namespace", ns) for ns in (CONTROL, TEST)],
        "crds": crds,
        "policy": fixture,
        "control": control,
        "pods": inject(distribution, configs),
    }
    for items in stages.values():
        for obj in items:
            obj["metadata"].setdefault("labels", {})[MARK] = REV
            if obj["kind"] == "Service":
                check(obj["spec"].get("type", "ClusterIP") == "ClusterIP", "Unexpected listener")
    return stages


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("distribution", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = render(args.distribution.resolve())
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for stage, objects in result.items():
        (args.output / (stage + ".yaml")).write_text(yaml.safe_dump_all(objects, sort_keys=False))
    print("Rendered private mesh stages in", args.output)
