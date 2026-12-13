"""Print a candidate for one container. No file writes, image pulls or cluster access."""

import argparse
import re
import sys

import yaml
from review import KINDS, LABEL, review


def resources(kind, name, namespace, image, schedule=None):
    """Use the image entry point and the fleet's stateless workload profiles."""
    if kind not in KINDS:
        raise ValueError("Unknown container profile")
    if (kind == "cronjob") != (schedule is not None):
        raise ValueError("A cronjob requires --schedule. Other profiles omit it.")
    if name in (namespace, "default") or len(f"{namespace}-{name}") > 63:
        raise ValueError("Choose a workload name compatible with fleet placement")
    if not re.fullmatch(
        r"(?:ghcr[.]io/platform-factory|[a-z0-9-]+-docker[.]pkg[.]dev/[a-z0-9-]+/[a-z0-9-]+)"
        r"/[a-z0-9-]+@sha256:[a-f0-9]{64}",
        image,
    ):
        raise ValueError("Use a fleet-supported registry and a full SHA-256 digest")

    def document(api, resource, spec):
        return {
            "apiVersion": api,
            "kind": resource,
            "metadata": {"name": name, "namespace": namespace},
            "spec": spec,
        }

    c = {
        "name": "main",
        "image": image,
        "securityContext": {
            "readOnlyRootFilesystem": True,
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
        },
        "resources": {
            "requests": {"cpu": "50m", "memory": "96Mi"},
            "limits": {"cpu": "250m", "memory": "256Mi"},
        },
    }
    pod = {
        "containers": [c],
        "serviceAccountName": name,
        "automountServiceAccountToken": False,
        "securityContext": {
            "runAsNonRoot": True,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
    }
    template = {"metadata": {"labels": {LABEL: name}}, "spec": pod}
    if kind in ("http", "worker"):
        docs = [
            document(
                "apps/v1",
                "Deployment",
                {
                    "replicas": 1,
                    "template": template,
                    "selector": {"matchLabels": {LABEL: name}},
                },
            )
        ]
        if kind == "http":
            c["ports"] = [{"name": "http", "containerPort": 8080}]
            c["readinessProbe"] = {"httpGet": {"path": "/healthz", "port": "http"}}
            docs.append(
                document(
                    "v1",
                    "Service",
                    {
                        "type": "ClusterIP",
                        "selector": {LABEL: name},
                        "ports": [{"name": "http", "port": 80, "targetPort": "http"}],
                    },
                )
            )
    else:
        pod["restartPolicy"] = "Never"
        job = {"template": template, "backoffLimit": 1, "activeDeadlineSeconds": 300}
        docs = [document("batch/v1", "Job", job)]
        if kind == "cronjob":
            docs = [
                document(
                    "batch/v1",
                    "CronJob",
                    {
                        "schedule": schedule,
                        "concurrencyPolicy": "Forbid",
                        "jobTemplate": {"spec": job},
                    },
                )
            ]
    return docs


def render(kind, name, namespace, image, schedule=None):
    docs = resources(kind, name, namespace, image, schedule)
    data = yaml.safe_dump_all(docs, sort_keys=False).encode()
    review(data, kind, namespace, name, image)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=KINDS, required=True, help="registered workload type")
    parser.add_argument("--namespace", required=True, help="registered domain")
    parser.add_argument("--name", required=True, help="workload name and service account")
    parser.add_argument("--image", required=True, help="repository@sha256 digest from the build")
    parser.add_argument("--schedule", help="five fields for a scheduled workload")
    args = parser.parse_args()
    try:
        sys.stdout.buffer.write(render(**vars(args)))
    except ValueError as exc:
        parser.exit(1, f"Cannot prepare workload: {exc}\n")


if __name__ == "__main__":
    main()
