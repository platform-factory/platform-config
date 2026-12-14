"""Offline image comparison for a bounded, separately reviewed platform inventory.

The protected consumer supplies its own approved reference, outside the proposed tree.
The adjacent example is a synthetic review fixture. This check conveys no application
release authority and no proof of chart signatures, image origin or live installation.
"""

import hashlib
import re

DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
GAPS = (
    "Argo CD installer archive declaration only; archive bytes and transitive images unverified",
    "Management jobs, Config Connector, admission verifier and provider add-ons outside this sample",
    "Additional environments, image signatures, registry access and live Pod inventory unverified",
)


def verify_archive(archive, expected):
    """Check bytes before rendering any external chart."""
    digest = "sha256:" + hashlib.sha256(archive).hexdigest()
    if digest != expected:
        raise ValueError("controller chart archive differs from the approved pin")
    return digest


def inspect_components(reference, charts, objects):
    """Compare trusted chart observations and a complete platform-only render for this scope."""
    if (
        reference.get("scope") != "development-controller-render/v1"
        or set(charts)
        != {"pilotControllerRevision", "collector", "sealing", "childArgo"}
        or charts != reference.get("charts")
        or not re.fullmatch("[a-f0-9]{40}", charts["pilotControllerRevision"])
        or any(
            not DIGEST.fullmatch(charts[k].get("digest", ""))
            for k in ("sealing", "childArgo")
        )
    ):
        raise ValueError("controller chart identity or revision mismatch")
    observed = {}
    for obj in objects:
        if obj["kind"] in {
            "Service",
            "ServiceAccount",
            "ConfigMap",
            "NetworkPolicy",
            "Role",
            "RoleBinding",
            "ClusterRole",
            "ClusterRoleBinding",
            "CustomResourceDefinition",
        }:
            continue
        if (obj["kind"], obj["apiVersion"]) != ("Deployment", "apps/v1"):
            raise ValueError("unrecognized platform object")
        meta = obj["metadata"]
        pod = obj["spec"]["template"]["spec"]
        if (
            pod.get("initContainers")
            or pod.get("ephemeralContainers")
            or len(pod.get("containers", [])) != 1
        ):
            raise ValueError("unexpected platform container set")
        container = pod["containers"][0]
        key = "/".join((meta["namespace"], meta["name"], container["name"]))
        image = container.get("image", "")
        if (
            key in observed
            or image.count("@") != 1
            or not DIGEST.fullmatch(image.partition("@")[2])
        ):
            raise ValueError("duplicate or unpinned platform container")
        observed[key] = image
    if not observed or observed != reference.get("images"):
        raise ValueError("missing, changed or additional platform image")
    return {
        "scope": reference["scope"],
        "charts": charts,
        "images": observed,
        "gaps": GAPS,
    }
