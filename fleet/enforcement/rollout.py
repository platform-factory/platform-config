"""Review-only progressive rollout. No provider adapter, branch mutation or Argo write."""

from copy import deepcopy

from evaluator.records import digest, instant
from release.approval import checked, recent
from release.snapshot import public

from gate import admit, authorize, require

REQUIRED = {"render and refuse", "trusted release policy"}


def image_probe(controller):
    """A known bad digest on the same object must trigger the expected image policy."""
    altered = deepcopy(controller)
    spec = altered["spec"]
    if altered["kind"] == "CronJob":
        spec = spec["jobTemplate"]["spec"]
    container = spec["template"]["spec"]["containers"][0]
    image = container["image"]
    container["image"] = image[:-1] + ("0" if image[-1] != "0" else "1")
    message = (
        "Request the registered workload identity and approved image digest."
        if altered["kind"] == "Deployment"
        else "Use the approved image, one completion, at most three retries and a one-hour deadline."
    )
    return digest([controller, altered]), message


def inspect_receipt(
    receipt, *, env, revision, target, at, expected_policy, expected_probe
):
    item = dict(receipt)
    checksum = item.pop("evidenceDigest")
    require(
        checksum == digest(item)
        and item["environment"] == env
        and item["revision"] == revision
        and item["policy"] == expected_policy
        and item["target"] == target
        and (item["pairDigest"], item["message"]) == expected_probe
        and item["allowed"] is True
        and item["denied"] is True
        and item["attempts"] >= 2
    )
    recent({"at": item["sampledAt"]}, at, 120)


def eligible(state, environment, inputs, attestation, reader_key, *, at, issuers):
    """Require fresh readback from an independent integration on a closed test installation."""
    require(environment in ("development", "staging") and state["mode"] == "trial")
    if environment == "staging":
        require(state["children"]["development"].get("phase") == "observed")
    observation = checked(attestation, public(reader_key), "readiness")
    recent(observation, at, 120)
    require(
        observation["environment"] == environment
        and observation["prior"] == digest(state)
    )
    require(
        observation["differences"] == []
        and observation["bypasses"] == []
        and observation["independentOwnerReview"] is True
        and observation["strict"] is True
    )
    require(
        set(issuers) == REQUIRED
        and all(type(n) is int and n > 0 for n in issuers.values())
    )
    require(observation["checks"] == issuers)
    require(
        observation["acknowledgement"]
        and observation["fallback"]
        and observation["auditReceipt"]
    )
    require(set(inputs) == {"current", "rollback"})
    results = {}
    for role, (packet, trust) in inputs.items():
        require(trust["test"] is True)
        result = authorize(packet, trust, at)
        require(result["decision"] == "allow")
        request = result["request"]
        require(
            request["environment"] == environment
            and result["target"] == observation["targets"][role]
        )
        require(result["policyDigest"] == observation["policyDigest"])
        results[role] = result
        # Prove both sides using the exact same object and current trust.
        required = packet["observation"]["body"]["manifests"]
        for obj in required:
            review = {
                "kind": "AdmissionReview",
                "apiVersion": "admission.k8s.io/v1",
                "request": {
                    "uid": digest([role, obj]),
                    "operation": "CREATE",
                    "kind": {"kind": obj["kind"]},
                    "namespace": request["domain"],
                    "userInfo": {"username": "isolated-validator"},
                    "object": obj,
                },
            }
            receipts = []
            require(
                admit(review, packet, trust, at, receipts.append)["response"]["allowed"]
            )
            require(
                not admit(review, dict(packet, build=None), trust, at, receipts.append)[
                    "response"
                ]["allowed"]
            )
            require([r["allowed"] for r in receipts] == [True, False])
    current, rollback = [results[k]["request"] for k in ("current", "rollback")]
    require(
        all(
            current[k] == rollback[k]
            for k in ("workload", "domain", "profile", "repositoryId", "repository")
        )
        and current["digest"] != rollback["digest"]
        and current["overlay"] != rollback["overlay"]
    )
    obj = inputs["current"][0]["observation"]["body"]["manifests"][0]
    inspect_receipt(
        observation["probe"],
        env=environment,
        revision=current["change"],
        target="/".join(
            [obj["apiVersion"], obj["kind"], current["domain"], current["workload"]]
        ),
        at=at,
        expected_probe=image_probe(obj),
        expected_policy=obj["kind"].lower()
        + "s."
        + current["domain"]
        + ".platform.thecloudgeek.io",
    )
    require(observation["merged"] == current["change"])
    return results


def activate(state, environment, inputs, attestation, reader_key, *, at, issuers):
    """A new local trial plan, guarded by the old state hash. Never mutates state."""
    results = eligible(
        state, environment, inputs, attestation, reader_key, at=at, issuers=issuers
    )
    plan = deepcopy(state)
    plan["children"][environment] = {
        "phase": "verifying",
        "at": at,
        "policyDigest": results["current"]["policyDigest"],
        "revision": results["current"]["request"]["change"],
        "review": digest(attestation),
        "targets": {role: r["target"] for role, r in results.items()},
        "subjects": {role: r["request"]["digest"] for role, r in results.items()},
    }
    return plan


def observe(state, environment, receipt, reader_key, *, at):
    """Staging depends on acknowledged release, refusal, replacement and rollback evidence."""
    require(state["mode"] == "trial" and environment in ("development", "staging"))
    row = state["children"][environment]
    require(row["phase"] == "verifying")
    body = checked(receipt, public(reader_key), "rollout-observation")
    recent(body, at, 120)
    require(
        body["state"] == digest(state)
        and body["environment"] == environment
        and instant(body["at"]) >= instant(row["at"])
        and body["acknowledgement"]
        and body["auditReceipt"]
    )
    require(
        body["running"]
        == [row["subjects"][r] for r in ("current", "current", "rollback")]
    )
    require(body["denied"] == "signature_required" and body["healthy"] is True)
    updated = deepcopy(state)
    updated["children"][environment].update(phase="observed", receipt=digest(receipt))
    return updated
