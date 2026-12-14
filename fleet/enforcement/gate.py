"""Promotion and child-local AdmissionReview checks. No network, Git or clock lookup."""

import re
from copy import deepcopy

from evaluator.decision import evaluate, rescan_subject
from evaluator.records import digest
from jsonschema import ValidationError
from release.approval import checked, distinct_keys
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
    # The protected configuration indicates whether a new scan supersedes the
    # builder's original report. Never accept a missing or older receipt in its place.
    if "rescan" in packet or "scanPin" in trust:
        try:
            if "scanPin" in trust and not packet.get("rescan"):
                return None, {"decision": "hold", "reasons": ["scan_unavailable"]}
            scanner = public(trust["scannerKey"])
            distinct_keys(
                [
                    scanner,
                    public(trust["packageKey"]),
                    public(trust["readerKey"]),
                    public(trust["buildKey"]),
                    *map(public, trust["directory"].values()),
                ]
            )
            receipt = checked(packet["rescan"], scanner, "deployment-scan")
            scan = evidence["scan"]
            require(
                receipt == rescan_subject(trust["target"], evidence["provenance"], scan)
                and digest(receipt) == trust["scanPin"]
                and scan["at"] <= body["at"]
            )
            args["rescan_pin"] = trust["scanPin"]
        except INVALID:
            return None, {"decision": "deny", "reasons": ["invalid_rescan"]}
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


def _metadata(meta, reference, generated_labels=None, generated_annotations=None):
    for field, allowed in (
        ("labels", generated_labels),
        ("annotations", generated_annotations),
    ):
        actual = dict(meta.get(field, {}))
        expected = reference.get(field, {})
        for key, value in (allowed or {}).items():
            if key in actual and key not in expected:
                require(actual.pop(key) == value)
        require(actual == expected)
    require(meta.get("finalizers", []) == reference.get("finalizers", []))


def _replicaset(obj, controller, suffix):
    spec, meta = obj["spec"], obj["metadata"]
    template = deepcopy(controller["spec"]["template"])
    template["metadata"]["labels"]["pod-template-hash"] = suffix
    selector = deepcopy(controller["spec"]["selector"])
    selector["matchLabels"]["pod-template-hash"] = suffix
    require(
        digest(spec["template"]) == digest(template) and spec["selector"] == selector
    )
    require(set(spec) <= {"replicas", "selector", "template", "minReadySeconds"})
    replicas = spec.get("replicas", 1)
    require(type(replicas) is int and 0 <= replicas <= controller["spec"]["replicas"])
    require(
        spec.get("minReadySeconds", 0) == controller["spec"].get("minReadySeconds", 0)
    )
    annotations = {}
    for k in ("desired-replicas", "max-replicas", "revision"):
        key = "deployment.kubernetes.io/" + k
        if key in meta.get("annotations", {}):
            value = meta["annotations"][key]
            require(re.fullmatch("[0-9]{1,18}", value))
            annotations[key] = value
    _metadata(
        meta,
        {
            "labels": template["metadata"]["labels"],
            "annotations": controller["metadata"].get("annotations", {}),
        },
        generated_annotations=annotations,
    )


def _job_labels(name, uid):
    return {
        prefix + key: value
        for prefix in ("", "batch.kubernetes.io/")
        for key, value in (("job-name", name), ("controller-uid", uid))
    }


def _scheduled_job(obj, controller):
    meta = obj["metadata"]
    cron = controller["spec"]["jobTemplate"]
    key = "batch.kubernetes.io/cronjob-scheduled-timestamp"
    generated = {}
    if key in meta.get("annotations", {}):
        value = meta["annotations"][key]
        require(
            re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value
            )
        )
        generated[key] = value
    _metadata(
        meta,
        cron.get("metadata", {}),
        _job_labels(meta["name"], meta.get("uid"))
        | cron["spec"]["template"]["metadata"]["labels"],
        generated_annotations=generated,
    )
    # The API defaults Job fields at child creation, after the CronJob was reviewed.
    defaults = {
        "completionMode": "NonIndexed",
        "completions": 1,
        "manualSelector": False,
        "parallelism": 1,
        "podReplacementPolicy": "TerminatingOrFailed",
        "suspend": False,
    }
    expected = {k: v for k, v in defaults.items() if k in obj["spec"]} | cron["spec"]
    _job_spec(obj, expected)


def _job_spec(obj, template):
    meta = obj["metadata"]
    expected = deepcopy(template)
    if "selector" in obj["spec"] and "selector" not in expected:
        uid = meta["uid"]
        require(uid)
        expected["selector"] = {
            "matchLabels": {"batch.kubernetes.io/controller-uid": uid}
        }
        expected["template"]["metadata"]["labels"].update(
            _job_labels(meta["name"], uid)
        )
    require(digest(obj["spec"]) == digest(expected))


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
    require(digest(observed) == digest(template))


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
        require(meta["name"] == name)
        if kind == "Job":
            _job_spec(obj, doc["spec"])
            _metadata(
                meta,
                doc["metadata"],
                _job_labels(name, meta.get("uid")) | pod_template["metadata"]["labels"],
            )
            require(
                meta.get("ownerReferences") == doc["metadata"].get("ownerReferences")
            )
            return
        require(digest(spec) == digest(doc["spec"]))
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
        require(meta["name"][len(name) + 1 :].isdigit())
        _scheduled_job(obj, controller)
        return
    if kind == "ReplicaSet" and controller["kind"] == "Deployment":
        _owner(review, "Deployment", name)
        suffix = meta["name"][len(name) + 1 :]
        require(suffix.isalnum())
        _replicaset(obj, controller, suffix)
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
    if kind == "ReplicaSet":
        generated = {"pod-template-hash": parent[len(name) + 1 :]}
        require(meta["labels"]["pod-template-hash"] == generated["pod-template-hash"])
    else:
        generated = _job_labels(parent, meta["ownerReferences"][0]["uid"])
    template_meta = pod_template["metadata"]
    if kind == "Job" and meta.get("finalizers") == ["batch.kubernetes.io/job-tracking"]:
        template_meta = dict(template_meta, finalizers=meta["finalizers"])
    _metadata(meta, template_meta, generated)
    _pod_spec(spec, pod_template["spec"])
    check_pod(spec, domain, name, body["secretNames"])


def admit(review, packet, trust, at, emit):
    """No outcome from promotion is consumed. Emit a redacted receipt before returning."""
    req = review.get("request") if isinstance(review, dict) else None
    if not isinstance(req, dict):
        req = {}
    uid = req.get("uid")
    actor, kind = "unknown", "unknown"
    result = {}
    try:
        actor, kind = req["userInfo"]["username"], req["kind"]["kind"]
        require(
            all(
                isinstance(value, str) and 0 < len(value) <= 255
                for value in (uid, actor, kind)
            )
        )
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
        "actor": actor,
        "target": trust.get("target", "unknown"),
        "kind": kind,
    }
    try:
        if result.get("evaluationId"):
            event["decisionId"] = result["evaluationId"]
            event["imageDigest"] = result["request"]["digest"]
            event["revision"] = result["request"]["change"]
        if emit(event) is False:
            raise OSError("Missing audit receipt")
    except (OSError, ValueError, RuntimeError):
        allowed, reason = False, "audit_unavailable"
    return {
        "apiVersion": "admission.k8s.io/v1",
        "kind": "AdmissionReview",
        "response": {"uid": uid, "allowed": allowed, "status": {"message": reason}},
    }
