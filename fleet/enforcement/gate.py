"""Promotion and child-local AdmissionReview checks. No network, Git or clock lookup."""

import re
from copy import deepcopy

from evaluator.decision import evaluate
from evaluator.records import digest
from jsonschema import ValidationError
from release.snapshot import public, snapshot
from secret_refs import check_pod
from trusted_build.provenance import verify

PROFILES = {
    "http": ("Deployment", "Service"),
    "worker": ("Deployment",),
    "job": ("Job",),
    "cronjob": ("CronJob",),
}
VERSIONS = {
    "Deployment": "apps/v1",
    "Service": "v1",
    "Job": "batch/v1",
    "CronJob": "batch/v1",
    "ReplicaSet": "apps/v1",
    "Pod": "v1",
}
INVALID = (
    ValueError,
    KeyError,
    IndexError,
    TypeError,
    AttributeError,
    OverflowError,
    ValidationError,
)


def require(condition):
    if not condition:
        raise ValueError("Binding mismatch")


def spec_of(controller):
    spec = controller["spec"]
    return spec["jobTemplate"]["spec"] if controller["kind"] == "CronJob" else spec


def rendered(body):
    request, docs = body["request"], body["manifests"]
    require(request["rendered"] == digest({"child": body["child"], "objects": docs}))
    require(tuple(sorted(doc["kind"] for doc in docs)) == PROFILES[request["profile"]])
    for obj in docs:
        require(
            obj["metadata"]["namespace"] == request["domain"]
            and obj["metadata"]["name"] == request["workload"]
            and obj["apiVersion"] == VERSIONS[obj["kind"]]
        )
    (controller,) = [doc for doc in docs if doc["kind"] != "Service"]
    pod = spec_of(controller)["template"]["spec"]
    check_pod(pod, request["domain"], request["workload"], body["secretNames"])
    require(pod["containers"][0]["image"] == request["image"] + "@" + request["digest"])
    return controller


def _verify(packet, trust, at, consumer):
    try:
        body, args = snapshot(packet, trust, at, consumer=consumer)
    except (OSError, TimeoutError):
        return None, {"decision": "hold", "reasons": ["verifier_unavailable"]}
    except INVALID:
        return None, {"decision": "deny", "reasons": ["invalid_snapshot"]}
    try:
        rendered(body)
    except INVALID:
        return None, {"decision": "deny", "reasons": ["render_mismatch"]}
    if not packet.get("build"):
        return None, {"decision": "deny", "reasons": ["signature_required"]}
    evidence = args["evidence"]
    try:
        proof = verify(
            packet["build"],
            public(trust["buildKey"]),
            body["expected"],
            test=trust.get("test") is True,
        )
        require(proof["registryRevision"] == evidence["registration"]["revision"])
        evidence["provenance"] = {
            k: proof[k]
            for k in (
                "builder",
                "recipe",
                "repository",
                "repositoryId",
                "image",
                "digest",
                "source",
                "inventoryDigest",
                "scanDigest",
            )
        }
        evidence["provenance"].update(signed=True, ref=digest(packet["build"])[7:])
    except INVALID:
        return None, {"decision": "deny", "reasons": ["invalid_build_receipt"]}
    return body, evaluate(**args)


def authorize(packet, trust, at):
    """Re-run at promotion and after merge. A saved decision is never an input."""
    return _verify(packet, trust, at, "comparison/v1")[1]


def _owner(review, kind, name):
    obj = review["object"]
    (owner,) = obj["metadata"]["ownerReferences"]
    expected = {
        "ReplicaSet": ("Deployment", "deployment-controller"),
        "Job": ("CronJob", "cronjob-controller"),
        "Pod": (
            kind,
            "replicaset-controller" if kind == "ReplicaSet" else "job-controller",
        ),
    }
    parent, account = expected[obj["kind"]]
    require(
        owner["controller"] is True
        and owner["kind"] == parent
        and owner["apiVersion"] == VERSIONS[parent]
    )
    require(
        owner["uid"]
        and owner["name"] == name
        and obj["metadata"]["name"].startswith(name + "-")
    )
    require(
        review["userInfo"]["username"] == "system:serviceaccount:kube-system:" + account
    )


def _replica_template(actual, expected, suffix):
    observed = deepcopy(actual)
    labels = observed["metadata"]["labels"]
    require(labels.pop("pod-template-hash", suffix) == suffix)
    require(observed == expected)


def _pod_spec(spec, template):
    """Allow only API-generated defaults, never image, command, env or volume changes."""
    observed = deepcopy(spec)
    defaults = {
        "priority": 0,
        "preemptionPolicy": "PreemptLowerPriority",
        "enableServiceLinks": True,
        "serviceAccount": template["serviceAccountName"],
    }
    for key, default in defaults.items():
        if key not in template:
            require(observed.pop(key, default) == default)
    if "tolerations" not in template:
        for row in observed.pop("tolerations", []):
            require(
                row
                in [
                    {
                        "key": "node.kubernetes.io/" + key,
                        "operator": "Exists",
                        "effect": "NoExecute",
                        "tolerationSeconds": 300,
                    }
                    for key in ("not-ready", "unreachable")
                ]
            )
    require(observed == template)


def match(review, body):
    """Compare the defaulted object against the independently reviewed template."""
    require(
        review["operation"] in {"CREATE", "UPDATE"} and not review.get("subResource")
    )
    request = body["request"]
    domain, name = request["domain"], request["workload"]
    obj = review["object"]
    meta, spec, kind = obj["metadata"], obj["spec"], obj["kind"]
    require(
        meta["namespace"] == review["namespace"] == domain
        and kind == review["kind"]["kind"]
    )
    require(obj["apiVersion"] == VERSIONS[kind])
    controller = rendered(body)
    pod_template = spec_of(controller)["template"]
    if kind in PROFILES[request["profile"]]:
        (doc,) = [d for d in body["manifests"] if d["kind"] == kind]
        require(meta["name"] == name and spec == doc["spec"])
        for k in ("labels", "annotations", "ownerReferences", "finalizers"):
            actual = meta.get(k)
            if k == "annotations" and kind == "Deployment" and actual:
                actual = dict(actual)
                revision = actual.pop("deployment.kubernetes.io/revision", None)
                require(revision is None or re.fullmatch("[1-9][0-9]*", revision))
                actual = actual or None
            require(actual == doc["metadata"].get(k))
        return
    if kind == "Job" and request["profile"] == "cronjob":
        _owner(review, "CronJob", name)
        require(spec == spec_of(controller))
        return
    if kind == "ReplicaSet" and controller["kind"] == "Deployment":
        _owner(review, "Deployment", name)
        suffix = meta["name"][len(name) + 1 :]
        require(suffix.isalnum())
        _replica_template(spec["template"], pod_template, suffix)
        require(spec.get("replicas", 1) <= controller["spec"]["replicas"])
        return
    require(kind == "Pod")
    kind = "ReplicaSet" if controller["kind"] == "Deployment" else "Job"
    parent = meta["ownerReferences"][0]["name"]
    if request["profile"] == "job":
        require(parent == name)
    else:
        require(parent.startswith(name + "-") and parent[len(name) + 1 :].isalnum())
    _owner(review, kind, parent)
    require(meta["labels"]["app.kubernetes.io/name"] == name)
    _pod_spec(spec, pod_template["spec"])
    check_pod(spec, domain, name, body["secretNames"])


def admit(review, packet, trust, at, emit):
    """No outcome from promotion is consumed. Emit a redacted receipt before returning."""
    req = review["request"]
    uid = req["uid"]
    try:
        require(
            review["apiVersion"] == "admission.k8s.io/v1"
            and review["kind"] == "AdmissionReview"
        )
        body, result = _verify(packet, trust, at, "admission/v1")
        if result["decision"] == "allow":
            match(req, body)
        allowed = result["decision"] == "allow"
        reason = result["reasons"][0]
    except INVALID:
        allowed, reason = False, "admission_mismatch"
    event = {
        "requestId": uid,
        "at": at,
        "allowed": allowed,
        "reason": reason,
        "actor": req["userInfo"]["username"],
        "target": trust["target"],
        "kind": req["kind"]["kind"],
    }
    try:
        emit(event)
    except (OSError, ValueError, RuntimeError):
        allowed, reason = False, "audit_unavailable"
    return {
        "apiVersion": "admission.k8s.io/v1",
        "kind": "AdmissionReview",
        "response": {"uid": uid, "allowed": allowed, "status": {"message": reason}},
    }
