"""Check a pinned, trusted Hello World checkout against registry and admission inputs.

Use 'uv run --with PyYAML --with cel-python ...' or install those in a local
virtual environment. Helm downloads the workload chart that the checkout names.
Nothing is deployed. CEL evaluation supplements a later server-side admission
test on the actual workload cluster.
"""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from copy import deepcopy
from pathlib import Path

import yaml
from celpy import Environment, celtypes, json_to_cel
from check import CHART, render, select


def require(condition, message):
    if not condition:
        raise ValueError(message)


def permitted(policy, obj, username="reviewer"):
    env = Environment()
    scope = {
        "object": json_to_cel(obj),
        "variables": celtypes.MapType({}),
        "request": json_to_cel({"userInfo": {"username": username}}),
    }

    def evaluate(expression):
        return env.program(env.compile(expression)).evaluate(scope)

    for variable in policy.get("variables", []):
        scope["variables"][variable["name"]] = evaluate(variable["expression"])
    return all(evaluate(v["expression"]) for v in policy["validations"])


def check_resources(rendered, workload):
    require(len(workload) == 2, "Expect exactly one Deployment and one Service")
    (deployment,) = select(workload, "Deployment")
    (service,) = select(workload, "Service")
    (app,) = [
        app
        for app in select(rendered, "Application")
        if app["metadata"]["name"] == "orders-hello-world"
    ]
    domain = app["spec"]["destination"]["namespace"]
    for resource in workload:
        name = resource["metadata"]["name"]
        require(
            resource["metadata"]["namespace"] == domain and name == "hello-world",
            "Unapproved workload target",
        )
    require(
        deployment["spec"]["replicas"] == 1, "Use one replica for the private trial"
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
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    pod_changes = (
        {"serviceAccountName": "other"},
        {"volumes": [{"name": "data", "secret": {"secretName": "other"}}]},
        {"automountServiceAccountToken": True},
        {"containers": [dict(container, envFrom=[{"secretRef": {"name": "other"}}])]},
        {
            "containers": [
                dict(
                    container,
                    env=[
                        {
                            "name": "TOKEN",
                            "valueFrom": {
                                "secretKeyRef": {"name": "other", "key": "token"}
                            },
                        }
                    ],
                )
            ]
        },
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


def render_workload(folder, name, namespace):
    """Render one environment folder with the chart version it names."""
    require(
        (folder / "Chart.yaml").is_file(), f"{folder} has no Chart.yaml to render"
    )
    require(
        not (folder / "kustomization.yaml").exists(),
        "Argo CD would use kustomization.yaml and ignore Chart.yaml. Remove it",
    )
    helm = os.getenv("HELM", "helm")
    # Helm downloads the chart into the folder, so work on a copy of the checkout.
    with tempfile.TemporaryDirectory() as temporary:
        copy = shutil.copytree(folder, Path(temporary) / "workload")
        subprocess.check_output([helm, "dependency", "update", str(copy)])
        manifests = subprocess.check_output(
            [helm, "template", name, str(copy), "--namespace", namespace]
        )
    return list(filter(None, yaml.safe_load_all(manifests)))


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
        help="file containing the proposed releases list",
    )
    parser.add_argument(
        "--promoted-from",
        type=Path,
        help="frozen source release file for the same artifact",
    )
    args = parser.parse_args()
    child = yaml.safe_load(args.child.read_text())
    require(
        set(child) == {"gitOwner", "platformProjectId", "environment", "approvedDomains"},
        "Supply only the four management handoff fields",
    )
    environment = child["environment"]
    require(
        environment in ("development", "staging", "production"), "Unknown environment"
    )
    default_file = (
        "values.yaml" if environment == "development" else f"values-{environment}.yaml"
    )
    candidate = args.release or CHART / default_file
    rendered = render(child, value_file=candidate)

    def fixture(path):
        entries = yaml.safe_load(path.read_text())["releases"]
        matched = [
            r for r in entries if r["name"] == "hello-world" and r["domain"] == "orders"
        ]
        require(
            len(matched) == 1 and matched[0]["approved"] is True,
            "Expected approved Hello World",
        )
        return matched[0]

    release = fixture(candidate)
    if args.promoted_from:
        source = fixture(args.promoted_from)
        require(
            source.get("environment", "development")
            == {"staging": "development", "production": "staging"}.get(environment),
            "Unexpected promotion source environment",
        )
        require(
            source["image"] == release["image"]
            and source["repositoryId"] == release["repositoryId"],
            "Promotion must reuse the verified repository and full image digest",
        )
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
    folder = {"development": "dev", "staging": "staging", "production": "prod"}[
        environment
    ]
    workload = render_workload(
        args.checkout / "k8s" / folder, release["name"], release["domain"]
    )
    check_resources(rendered, workload)
    print(
        json.dumps(
            {
                "environment": environment,
                "revision": revision,
                "image": release["image"],
                "status": "offline checks passed",
            }
        )
    )


if __name__ == "__main__":
    main()
