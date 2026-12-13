"""Check a pinned, trusted Hello World checkout against registry and admission inputs.

Use 'uv run --with PyYAML --with cel-python ...' or install those in a local
virtual environment. Nothing is deployed. CEL evaluation supplements a later
server-side admission test on the actual workload cluster.
"""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import subprocess

from celpy import Environment, celtypes, json_to_cel
import yaml

from check import CHART, render, select


def require(condition, message):
    if not condition:
        raise ValueError(message)


def permitted(policy, obj):
    env = Environment()
    scope = {"object": json_to_cel(obj)}

    def evaluate(expression):
        return env.program(env.compile(expression)).evaluate(scope)

    scope["variables"] = celtypes.MapType(
        {v["name"]: evaluate(v["expression"]) for v in policy.get("variables", [])}
    )
    return all(evaluate(v["expression"]) for v in policy["validations"])


def check_resources(rendered, workload):
    require(len(workload) == 2, "Expect exactly one Deployment and one Service")
    (deployment,) = select(workload, "Deployment")
    (service,) = select(workload, "Service")
    (app,) = [app for app in select(rendered, "Application")
              if app["metadata"]["name"] == "orders-hello-world"]
    domain = app["spec"]["destination"]["namespace"]
    for resource in workload:
        name = resource["metadata"]["name"]
        require(
            resource["metadata"]["namespace"] == domain and name == "hello-world",
            "Unapproved workload target",
        )
    require(
        deployment["spec"]["replicas"] == 1, "Use one replica for the development trial"
    )
    require(
        service["spec"]["selector"].items()
        <= deployment["spec"]["template"]["metadata"]["labels"].items(),
        "Service does not target the deployment",
    )
    policies = {
        p["metadata"]["name"].split(".")[0]: p["spec"]
        for p in select(rendered, "ValidatingAdmissionPolicy")
        if p["metadata"]["name"].endswith(f".{domain}.platform.thecloudgeek.io")
    }
    for kind, obj in (("deployments", deployment), ("services", service)):
        require(permitted(policies[kind], obj), f"Admission check rejected {kind}")
    pod_changes = (
        {"serviceAccountName": "other"},
        {"volumes": [{"name": "data", "secret": {"secretName": "other"}}]},
        {"automountServiceAccountToken": True},
        {"containers": [{"name": "api", "image": "example.invalid/mutable:latest"}]},
    )
    for change in pod_changes:
        copy = deepcopy(deployment)
        copy["spec"]["template"]["spec"].update(change)
        require(
            not permitted(policies["deployments"], copy),
            f"Unexpectedly permitted {change}",
        )
    for change in (
        {"type": "LoadBalancer"},
        {"type": "NodePort"},
        {"externalIPs": ["192.0.2.3"]},
    ):
        copy = deepcopy(service)
        copy["spec"].update(change)
        require(
            not permitted(policies["services"], copy),
            f"Unexpectedly permitted {change}",
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "checkout", type=Path, help="clean Hello World Git checkout at the release SHA"
    )
    parser.add_argument(
        "child",
        type=Path,
        help="JSON/YAML values supplied to the child root by management",
    )
    parser.add_argument(
        "--repository-id", required=True, help="trusted GitHub repository ID"
    )
    parser.add_argument(
        "--release",
        type=Path,
        default=CHART / "values.yaml",
        help="file containing the proposed releases list",
    )
    args = parser.parse_args()
    child = yaml.safe_load(args.child.read_text())
    require(
        "releases" not in child, "Management must leave release selection to the child"
    )
    releases = yaml.safe_load(args.release.read_text())["releases"]
    require(len(releases) == 1, "Expect one approved release")
    rendered = render(dict(child, releases=releases))
    release = releases[0]
    require(
        release["repositoryId"] == args.repository_id, "Repository identity mismatch"
    )
    git = ["git", "-C", str(args.checkout)]
    revision = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    require(release["revision"] == revision, "Workload revision mismatch")
    require(
        not subprocess.check_output(
            [*git, "status", "--porcelain", "--ignored", "--", "k8s"]
        ),
        "Unexpected files under k8s",
    )
    manifests = subprocess.check_output(
        ["kubectl", "kustomize", str(args.checkout / "k8s/dev")]
    )
    check_resources(rendered, list(yaml.safe_load_all(manifests)))
    print(
        json.dumps(
            {
                "revision": revision,
                "image": release["image"],
                "status": "offline checks passed",
            }
        )
    )


if __name__ == "__main__":
    main()
