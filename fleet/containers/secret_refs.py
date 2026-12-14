"""Secret volume contract shared by offline review and the independent Pod verifier."""

import re


def reserved(namespace):
    return namespace.startswith(
        ("platform-", "kube-", "gke-", "cnrm-", "istio-", "kgateway-")
    ) or namespace in {
        "argocd",
        "environments",
        "observability",
        "default",
        "monitoring",
        "cert-manager",
        "edge",
        "gateways",
        "configconnector-operator-system",
        "kyverno",
    }


def references(namespace, workload, declarations):
    if (
        not re.fullmatch("[a-z][a-z0-9-]{0,39}", namespace)
        or not re.fullmatch("[a-z][a-z0-9-]{0,39}", workload)
        or reserved(namespace)
        or not isinstance(declarations, (list, tuple))
        or len(set(declarations)) != len(declarations)
        or not set(declarations) <= {workload + "-app", workload + "-otlp"}
    ):
        raise ValueError("invalid secret assignment")
    volumes = []
    mounts = []
    for name in sorted(declarations):
        volumes.append(
            {"name": name, "secret": {"secretName": name, "defaultMode": 292}}
        )
        mounts.append(
            {
                "name": name,
                "mountPath": "/var/run/pf-" + name.rsplit("-", 1)[1],
                "readOnly": True,
            }
        )
    return volumes, mounts


def check_pod(pod, namespace, workload, declarations=()):
    """The caller verifies namespace, workload, controller, image and registration first."""
    volumes, mounts = references(namespace, workload, declarations)
    containers = pod.get("containers", [])
    if (
        pod.get("serviceAccountName") != workload
        or pod.get("automountServiceAccountToken") is not False
        or len(containers) != 1
        or pod.get("initContainers")
        or pod.get("ephemeralContainers")
        or pod.get("imagePullSecrets")
        or pod.get("volumes", []) != volumes
    ):
        raise ValueError("unexpected pod credential access")
    container = containers[0]
    if (
        container.get("volumeMounts", []) != mounts
        or container.get("envFrom")
        or any("valueFrom" in row for row in container.get("env", []))
    ):
        raise ValueError("unexpected secret source or mount")
    if (namespace, workload) == ("orders", "hello-world"):
        protected = workload + "-otlp" in declarations
        mode = "mtls" if protected else "enabled"
        if (protected or "env" in container) and container.get("env") != [
            {"name": "PF_TELEMETRY", "value": mode}
        ]:
            raise ValueError("Hello World telemetry must match its approved credential")
