"""Post-cutover simulation. The operational publisher still runs its stricter scan check."""

from evaluator.records import digest, validate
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
        and body["activeEnvironments"]
        and all(
            item["phase"] == "observed" and item["receipt"]
            for item in body["activeEnvironments"].values()
        )
    )
    require(
        scan["digest"] == candidate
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


def deploy(packet, trust, at, emit):
    """Report the exact decision again at deployment. No reusable allow flag."""
    release = authorize(packet, trust, at)
    if release["decision"] != "allow":
        return release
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
