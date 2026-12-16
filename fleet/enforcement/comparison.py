"""Read-only comparison of trusted renderer output and independent release facts.

Install this code from a protected base checkout. Never import a PR working tree.
"""

import re
from copy import deepcopy

from evaluator.decision import evaluate, target_id
from evaluator.records import digest, validate


def registration(binding):
    if binding is None:
        return None
    return {
        "domain": binding["domain"],
        "workload": binding["name"],
        "profile": binding["profile"],
        "repository": binding["repository"],
        "repositoryId": binding["repositoryId"],
        "ownerGroup": binding["ownerGroup"],
        "environments": binding["environments"],
        "revision": binding["registryRevision"],
    }


def pod_access(docs):
    """Conservatively compare Pod identities, credentials, privileges and networking."""
    access, exposure = [], []
    for doc in docs:
        kind = doc["kind"]
        if kind not in {"Deployment", "Job", "CronJob", "Pod"}:
            continue
        if kind == "Pod":
            template = doc
        else:
            spec = doc["spec"]
            if kind == "CronJob":
                spec = spec["jobTemplate"]["spec"]
            template = spec["template"]
        pod = deepcopy(template["spec"])
        identity = [kind, doc["metadata"]["namespace"], doc["metadata"]["name"]]
        ports = []
        for container in pod["containers"]:
            # The reviewed application image and resource sizing may change routinely.
            container.pop("image", None)
            container.pop("resources", None)
            ports.extend(container.get("ports", []))
        access.append(digest([identity, template.get("metadata"), pod]))
        exposure.append(digest([identity, pod.get("hostNetwork", False), ports]))
    return sorted(access), sorted(exposure)


def classify(paths, before, after):
    """Conservative classification from a protected diff and both rendered object sets."""
    if not all(isinstance(value, list) for value in (paths, before, after)):
        return None
    risks = set()
    for path in paths:
        if path.startswith(
            ("fleet/dev/templates/", "fleet/dev/Chart.", "fleet/dev/values.schema")
        ):
            risks.add("sharedChartChanged")
        elif path.startswith(("edge/", "fleet/edge/")):
            risks.add("publicExposureIncreased")
        elif path.startswith(
            (".github/", "fleet/enforcement/", "fleet/secrets/", "fleet/tests/")
        ):
            risks.add("privilegedAccessExpanded")
        elif not re.fullmatch(r"fleet/dev/values(-staging|-production)?[.]yaml", path):
            return None

    def resources(docs, kinds):
        return sorted(digest(doc) for doc in docs if doc["kind"] in kinds)

    def admin_sources(docs):
        return sorted(
            digest(x)
            for x in docs
            if x["kind"] == "Application" and x["spec"].get("project") == "default"
        )

    if admin_sources(before) != admin_sources(after):
        risks.add("privilegedAccessExpanded")
    old_access, old_network = pod_access(before)
    new_access, new_network = pod_access(after)
    if old_access != new_access:
        risks.add("privilegedAccessExpanded")
    if old_network != new_network:
        risks.add("publicExposureIncreased")
    recognized = {"Application", "Deployment", "Job", "CronJob", "Pod"}
    for kinds, risk in [
        (
            {"Gateway", "HTTPRoute", "Ingress", "Service", "NetworkPolicy"},
            "publicExposureIncreased",
        ),
        (
            {
                "Role",
                "RoleBinding",
                "ServiceAccount",
                "Namespace",
                "ResourceQuota",
                "Secret",
                "SealedSecret",
                "ClusterRole",
                "ClusterRoleBinding",
                "AppProject",
                "ValidatingAdmissionPolicy",
                "ValidatingAdmissionPolicyBinding",
            },
            "privilegedAccessExpanded",
        ),
    ]:
        recognized.update(kinds)
        if resources(before, kinds) != resources(after, kinds):
            risks.add(risk)
    unknown = {doc["kind"] for doc in before + after} - recognized
    if resources(before, unknown) != resources(after, unknown):
        return None
    return sorted(risks)


def normalize(selection, child, manifests, *, change, source, environment, repository):
    """Check chart output and exact GitOps destination before constructing intent."""
    domain, name = selection["domain"], selection["name"]
    (app,) = [
        x
        for x in child
        if x["kind"] == "Application" and x["metadata"]["name"] == domain + "-" + name
    ]
    meta, spec = app["metadata"], app["spec"]
    src = spec["source"]
    image, subject = selection["image"].split("@")
    overlay = {"development": "dev", "staging": "staging", "production": "prod"}[
        environment
    ]
    if (
        spec["destination"]
        != {"namespace": domain, "server": "https://kubernetes.default.svc"}
        or spec["project"] != domain + "-" + name
        or meta["namespace"] != "argocd"
        or app["apiVersion"] != "argoproj.io/v1alpha1"
        or "sources" in spec
        or set(src) != {"repoURL", "targetRevision", "path"}
        or src["repoURL"].removesuffix(".git") != "https://github.com/" + repository
        or src["targetRevision"] != selection["revision"]
        or src["path"] != "k8s/" + overlay
        or selection.get("environment", "development") != environment
        or meta["annotations"]["platform.thecloudgeek.io/repository-id"]
        != selection["repositoryId"]
        or meta["annotations"]["platform.thecloudgeek.io/image"] != selection["image"]
    ):
        raise ValueError("Rendered target mismatch")
    kinds = {
        "http": ["Deployment", "Service"],
        "worker": ["Deployment"],
        "job": ["Job"],
        "cronjob": ["CronJob"],
    }
    if sorted(doc["kind"] for doc in manifests) != kinds.get(
        selection.get("profile", "http")
    ):
        raise ValueError("Profile has different resources")
    (controller,) = [doc for doc in manifests if doc["kind"] != "Service"]
    pod = controller["spec"]
    if controller["kind"] == "CronJob":
        pod = pod["jobTemplate"]["spec"]
    (container,) = pod["template"]["spec"]["containers"]
    versions = {
        "Deployment": "apps/v1",
        "Job": "batch/v1",
        "CronJob": "batch/v1",
        "Service": "v1",
    }
    if container["image"] != selection["image"] or any(
        x["metadata"]["name"] != name
        or x["metadata"]["namespace"] != domain
        or x["apiVersion"] != versions[x["kind"]]
        for x in manifests
    ):
        raise ValueError("Overlay mismatch")
    return validate(
        "request",
        {
            "apiVersion": "platform-factory/v1",
            "kind": "ReleaseRequest",
            "environment": environment,
            "domain": domain,
            "workload": name,
            "profile": selection.get("profile", "http"),
            "repositoryId": selection["repositoryId"],
            "repository": repository,
            "image": image,
            "digest": subject,
            "change": change,
            "source": source,
            "overlay": selection["revision"],
            "rendered": digest({"child": child, "objects": manifests}),
        },
    )


def compare(request, binding, facts, policy, pin, at, *, risks, exception=None):
    # facts are supplied by the trusted reader, never derived from selection.approved.
    evidence = dict(facts, registration=registration(binding), risks=risks)
    return evaluate(policy, request, evidence, pin=pin, at=at, exception=exception)


def unknown(request, policy, at):
    # A redacted observation cannot assert who authored or approved a release.
    return {
        "apiVersion": "platform-factory/v1",
        "kind": "ReleaseEvidence",
        "actor": "unverified",
        "authors": ["unverified"],
        "target": target_id(request, policy),
        "checks": [],
        "reviews": [],
        "observedAt": at,
        "validUntil": at,
        "provenance": None,
        "scan": None,
        "previousDigest": None,
        "revoked": [],
        "ref": "historical-selection",
    }
