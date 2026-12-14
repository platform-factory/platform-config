"""Generate one fail-closed registration per isolated, registered namespace."""

import re
from base64 import b64encode


def registration(namespace, ca, *, service="release-verifier", test_url=None):
    if (
        not re.fullmatch("[a-z][a-z0-9-]{0,62}", namespace)
        or b"BEGIN CERTIFICATE" not in ca
    ):
        raise ValueError("Invalid admission target")
    endpoint = {
        "service": {
            "name": service,
            "namespace": "platform-security",
            "path": "/admit",
            "port": 443,
        }
    }
    if test_url is not None:
        if not re.fullmatch(r"https://[0-9.]+:8443/admit", test_url):
            raise ValueError("Expected isolated test receiver")
        endpoint = {"url": test_url}

    def rule(group, resources):
        return {
            "operations": ["CREATE", "UPDATE"],
            "apiGroups": [group],
            "apiVersions": ["v1"],
            "scope": "Namespaced",
            "resources": resources,
        }

    name = "releases." + namespace + ".platform.thecloudgeek.io"
    return {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingWebhookConfiguration",
        "metadata": {"name": name},
        "webhooks": [
            {
                "name": name,
                "sideEffects": "None",
                "admissionReviewVersions": ["v1"],
                "failurePolicy": "Fail",
                "timeoutSeconds": 5,
                "matchPolicy": "Equivalent",
                "namespaceSelector": {
                    "matchLabels": {"kubernetes.io/metadata.name": namespace}
                },
                "clientConfig": dict(endpoint, caBundle=b64encode(ca).decode()),
                "rules": [
                    rule("", ["pods", "pods/ephemeralcontainers", "services"]),
                    rule("apps", ["deployments", "replicasets"]),
                    rule("batch", ["jobs", "cronjobs"]),
                ],
            }
        ],
    }
