"""Verify the selected upstream chart archive and render the opt-in Application locally."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import yaml

SHA256 = "1ed23bb224652aa6c8477979d4bddccd207205b27b12b120f62f360890c80606"
HOME = "platform-sealed-secrets"
NAME = "dev-sealed-secrets"


def check(condition, message):
    if not condition:
        raise ValueError(message)


def main(chart):
    ns, project, app = yaml.safe_load_all(
        Path(__file__).with_name("install.yaml").read_text()
    )
    spec = app["spec"]
    source = spec["source"]
    check(
        hashlib.sha256(chart.read_bytes()).hexdigest() == SHA256, "unexpected archive"
    )
    check(ns["metadata"]["name"] == HOME, "namespace")
    check(spec["project"] == project["metadata"]["name"] == NAME, "project")
    check(
        spec["destination"]
        == {"server": "https://kubernetes.default.svc", "namespace": HOME},
        "local destination",
    )
    check(
        source["targetRevision"] == "2.22.0" and source["chart"] == "sealed-secrets",
        "chart",
    )
    check(source["repoURL"] == "https://bitnami.github.io/sealed-secrets", "source")
    check(not spec["syncPolicy"]["automated"]["prune"], "automatic pruning")
    rendered = subprocess.run(
        [
            os.environ.get("HELM", "helm"),
            "template",
            app["metadata"]["name"],
            str(chart),
            "--namespace",
            HOME,
            "--include-crds",
            "--values",
            "-",
        ],
        input=json.dumps(source["helm"]["valuesObject"]),
        check=True,
        text=True,
        capture_output=True,
    ).stdout
    objects = [obj for obj in yaml.safe_load_all(rendered) if obj]
    for obj in objects:
        kind = obj["kind"]
        namespace = obj["metadata"].get("namespace")
        key = "namespaceResourceWhitelist" if namespace else "clusterResourceWhitelist"
        group = obj["apiVersion"].rpartition("/")[0]
        check({"kind": kind, "group": group} in project["spec"][key], kind)
        if namespace:
            check(namespace in {HOME, "orders"}, "unexpected namespace")
        if namespace == "orders":
            check(kind in {"Role", "RoleBinding"}, "tenant resource")
        if kind == "Service":
            check(obj["spec"]["type"] == "ClusterIP", "external service")
        if kind.endswith("RoleBinding"):
            check(len(obj["subjects"]) == 1, "unexpected subject")
            subject = obj["subjects"][0]
            check(
                (subject["kind"], subject["name"], subject["namespace"])
                == ("ServiceAccount", NAME, HOME),
                "controller binding",
            )
    (probe,) = [o for o in objects if o["kind"] == "ClusterRole"]
    check(
        probe["rules"]
        == [
            {
                "apiGroups": [""],
                "resources": ["namespaces"],
                "resourceNames": ["orders"],
                "verbs": ["get"],
            }
        ],
        "cluster-wide privileges",
    )
    check(
        {
            o["metadata"]["namespace"]
            for o in objects
            if o["kind"] == "RoleBinding" and o["roleRef"]["name"] == NAME + "-unsealer"
        }
        == {HOME, "orders"},
        "unsealer scope",
    )
    (crd,) = [o for o in objects if o["kind"] == "CustomResourceDefinition"]
    check(crd["metadata"]["name"] == "sealedsecrets.bitnami.com", "CRD")
    (deployment,) = [o for o in objects if o["kind"] == "Deployment"]
    (container,) = deployment["spec"]["template"]["spec"]["containers"]
    check(
        container["args"][container["args"].index("--additional-namespaces") + 1]
        == HOME + ",orders",
        "namespace watch",
    )
    check(
        container["image"].startswith(
            "docker.io/bitnami/sealed-secrets-controller:0.41.2@sha256:"
        )
        and len(container["image"].split(":")[-1]) == 64,
        "image pin",
    )
    print(f"Verified chart digest and {len(objects)} local manifests.")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
