"""Reconcile a single advisory and deployment against authenticated build and runtime observations."""

from hashlib import sha256

from evaluator.records import digest, instant, loads
from release.approval import checked, recent
from release.snapshot import public

from eligibility import deploy
from gate import require


def subject(raw):
    return "sha256:" + sha256(raw).hexdigest()


def runtime_matches(observation, request, index, manifest):
    """An OCI index is acceptable only when it names the exact single manifest."""
    expected = request["digest"]
    if subject(manifest) != expected:
        return False
    image = request["image"] + "@" + expected
    runtime = observation["runtimeImageId"].split("@")[-1]
    if runtime != expected and (
        runtime != subject(index)
        or [m["digest"] for m in loads(index)["manifests"]] != [expected]
    ):
        return False
    return (
        observation["ready"] is True
        and bool(observation["podUid"])
        and observation["configDigest"] == loads(manifest)["config"]["digest"]
        and observation["image"] == observation["nodeRepoDigest"] == image
        and image in observation["crictlRepoDigests"]
        and all(
            observation[k] == request[k]
            for k in ("source", "overlay", "repositoryId", "digest")
        )
    )


def assess(
    job,
    affected,
    *,
    due,
    exception,
    packet,
    trust,
    at,
    observer_key,
    runtime,
    index,
    manifest,
    emit,
):
    """No deployment mutation. The caller persists receipts and rechecks after any drift."""
    require(affected in job["deployments"])
    scope = affected["target"]
    base = {
        "ownerGroup": job["owner"],
        "finding": affected["finding"],
        "priorDigest": affected["priorDigest"],
        "target": scope,
        "job": job["id"],
        "due": due,
        "exception": exception,
        "at": at,
    }

    def outcome(status, **fields):
        result = dict(base, status=status, **fields)
        result["overdue"] = instant(due) <= instant(at) and status != "verified"
        if result["overdue"] or status in ("failed", "drift"):
            emit(
                {
                    "action": "escalate",
                    "id": digest([job["id"], scope, affected["finding"], status, due]),
                    "ownerGroup": job["owner"],
                    "target": scope,
                    "createdAt": at,
                }
            )
        return result

    if job["status"] not in ("tested", "proposal"):
        return outcome("failed" if job["status"] == "failed" else "awaiting_repair")
    result = deploy(packet, trust, at, emit, repair=job)
    if result["decision"] != "allow":
        if result["reasons"] == ["repair_review_required"]:
            return outcome("awaiting_review", reasons=result["reasons"])
        return outcome("blocked", reasons=result["reasons"])
    request = result["request"]
    require(
        scope == "/".join(request[k] for k in ("environment", "domain", "workload"))
        and request["digest"] != affected["priorDigest"]
    )
    refs = {
        "evaluationId": result["evaluationId"],
        "digest": request["digest"],
        "policyDigest": result["policyDigest"],
    }
    if job["requiresReview"]:
        refs["repairReviews"] = [
            digest(row)
            for row in packet["reviews"]
            if row["body"]["group"] == job["owner"]
        ]
    scan = packet["observation"]["body"]["evidence"]["scan"]
    if any(f["id"] == affected["finding"] for f in scan["findings"]):
        return outcome("finding_open", **refs)
    if runtime is None:
        return outcome("awaiting_rollout", **refs)
    observer = public(observer_key)
    require(
        observer.public_bytes_raw()
        not in {
            public(key).public_bytes_raw()
            for key in (
                trust["buildKey"],
                trust["readerKey"],
                trust["packageKey"],
                *([trust["scannerKey"]] if "scannerKey" in trust else []),
                *trust["directory"].values(),
            )
        }
    )
    body = checked(runtime, observer, "runtime-observation")
    recent(body, at, 300)
    observations = body["replicas"]
    if (
        body["target"] != scope
        or type(body["desired"]) is not int
        or body["desired"] != len(observations)
        or not observations
        or len({o["podUid"] for o in observations}) != len(observations)
        or any(
            o["target"] != scope
            or o["scanDigest"] != scan["scanDigest"]
            or instant(o["at"]) < instant(scan["at"])
            or instant(o["at"]) > instant(body["at"])
            or (instant(at) - instant(o["at"])).total_seconds() > 300
            or not runtime_matches(o, request, index, manifest)
            for o in observations
        )
    ):
        return outcome("drift", **refs)
    return outcome(
        "verified", scanDigest=scan["scanDigest"], running=digest(runtime), **refs
    )
