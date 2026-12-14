"""Post-cutover simulation. The operational publisher still runs its stricter scan check."""

from evaluator.records import digest, validate, validator
from release.approval import checked, recent
from release.snapshot import public

from gate import admit, authorize, require


def candidate(
    scan,
    inventory_digest,
    authorization,
    issuer,
    *,
    at,
    candidate,
    destination,
    required_environments,
    test=False,
):
    """Rehearse a restricted upload after an independent activation readback.

    No upload, registry token or override of the preview publisher is exposed.
    """
    require(test is True)
    body = checked(authorization, public(issuer), "restricted-publication")
    recent(body, at, 120)
    require(
        body["mode"] == "trial"
        and body["admission"] == "enforced"
        and body["promotion"] == "enforced"
        and body["approval"]
        and body["candidate"] == candidate
        and body["destination"] == destination
        and body["registry"] == "restricted"
        and body["findings"] == digest(scan)
        and body["inventory"] == inventory_digest
        and required_environments
        and set(body["activeEnvironments"]) == set(required_environments)
        and all(
            item["phase"] == "observed" and item["receipt"]
            for item in body["activeEnvironments"].values()
        )
    )
    require(
        validator("evidence")
        .evolve(schema=validator("evidence").schema["properties"]["scan"])
        .is_valid(scan)
        and scan
        and scan["digest"] == candidate
        and scan["status"] == "complete"
        and scan["scanDigest"]
    )
    return {
        "candidate": candidate,
        "destination": destination,
        "scan": scan["scanDigest"],
        "simulation": True,
        "deployable": False,
    }


def repair_check(job, packet, release):
    """Check the protected queue event against a freshly authorized exact release."""
    request = release["request"]
    fields = (
        "repository",
        "repositoryId",
        "source",
        "owner",
        "kind",
        "affected",
        "replacement",
        "requiresReview",
    )
    receipt = packet["build"]["record"]
    if not (
        job["id"] == digest({k: job[k] for k in fields})
        and job["status"] in ("tested", "proposal")
        and type(job["requiresReview"]) is bool
        and job["requiresReview"] == (job["status"] == "proposal")
        and job["kind"] in ("dependency", "platform")
        and (job["kind"] == "platform" or job["requiresReview"])
        and job["owner"] == release["ownerGroup"]
        and all(job[k] == request[k] for k in ("repository", "repositoryId"))
        and job["artifact"] == request["digest"]
        and job.get("testedSource") == request["source"]
        and (job["source"] != request["source"]) == (job["kind"] == "dependency")
        and job.get("receiptDigest") == digest(packet["build"])
        and job.get("scanDigest") == receipt["scanDigest"]
        and job.get("inventoryDigest") == receipt["inventoryDigest"]
    ):
        return "repair_mismatch"
    if job["kind"] == "platform":
        bases = {base.split("@")[1] for base in receipt["bases"]}
        if job["replacement"] not in bases or job["affected"] in bases | {
            "runtime:" + receipt["runtime"]
        }:
            return "repair_mismatch"
    if job["requiresReview"]:
        # authorize() already authenticated each review against the current
        # directory, policy, target and final head. A proposal also needs a
        # non-author team peer in environments otherwise set to auto-promote.
        facts = packet["observation"]["body"]["evidence"]
        authors = {facts["actor"], *facts["authors"]}
        if not any(
            row["body"]["group"] == job["owner"] and row["body"]["actor"] not in authors
            for row in packet["reviews"]
        ):
            return "repair_review_required"
    return None


def deploy(packet, trust, at, emit, *, repair=None):
    """Report the exact decision again at deployment. No reusable allow flag."""
    release = authorize(packet, trust, at)
    if release["decision"] != "allow":
        return release
    if repair is not None:
        reason = repair_check(repair, packet, release)
        if reason:
            return {"decision": "hold", "reasons": [reason]}
    docs = packet["observation"]["body"]["manifests"]
    for obj in docs:
        review = {
            "apiVersion": "admission.k8s.io/v1",
            "kind": "AdmissionReview",
            "request": {
                "uid": digest([release["evaluationId"], obj]),
                "operation": "CREATE",
                "kind": {"kind": obj["kind"]},
                "object": obj,
                "userInfo": {"username": "deployment-check"},
                "namespace": obj["metadata"]["namespace"],
            },
        }
        response = admit(review, packet, trust, at, emit)["response"]
        if not response["allowed"]:
            return {"decision": "deny", "reasons": [response["status"]["message"]]}
    return validate("result", release)
