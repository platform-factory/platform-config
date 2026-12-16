"""Synthetic inputs for the promotion and AdmissionReview exercises."""

import os
from base64 import b64decode
from copy import deepcopy
from pathlib import Path

from comparison import registration
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from evaluator.records import loads
from fixtures.trial import package_inputs, unsigned_template
from prepare import resources
from trusted_build.examples import fixture


def trial(
    *,
    profile="http",
    environment="production",
    case=1,
    pair=None,
    binding=None,
    objects=None,
    at=None,
    policy_changes=None,
    controls=None,
    build_overrides=None,
    package_key=None,
    child=None,
):
    name = binding["name"] if binding else "hello-world"
    domain = binding["domain"] if binding else "orders"
    args = unsigned_template(
        profile=profile,
        environment=environment,
        case=case,
        domain=domain,
        workload=name,
    )
    p, r, e = args["policy"], args["request"], args["evidence"]
    if pair:
        build = pair["envelope"]
        key = Ed25519PublicKey.from_public_bytes(
            b64decode(pair["publicKey"], validate=True)
        )
        expected = pair["expected"]
        e["registration"] = registration(binding)
        e["scan"] = deepcopy(pair["scan"])
        args["at"] = pair["scan"]["at"]
        r.update(
            {
                k: expected[k]
                for k in ("image", "digest", "repository", "repositoryId", "source")
            }
        )
        r["overlay"] = pair["overlay"]
        p["builders"] = [
            "platform-factory/platform-workflows/.github/workflows/publish.yml@"
            + "b" * 40
        ]
        p["recipes"] = [
            "sha256:7eb23dfe3d8c089f506b52b9101efbb6c7e856ba6f324534c2ece3cf7b076fea"
        ]
    else:
        override = {"image": "ghcr.io/platform-factory/" + name, "digest": r["digest"]}
        if binding:
            override["repository"] = "example/" + name
            e["registration"]["repository"] = override["repository"]
        r.update(override)
        if build_overrides:
            override.update(build_overrides)
        build, key, expected = fixture(**override)
    if at:
        args["at"] = at
        if not pair:
            e["scan"]["at"] = at
    if policy_changes:
        p["environments"][environment].update(policy_changes)
    if controls:
        controls(args)
    if objects is None:
        objects = resources(
            profile,
            name,
            domain,
            "ghcr.io/platform-factory/" + name + "@" + r["digest"],
            "0 2 * * *" if profile == "cronjob" else None,
        )
        spec = objects[0]["spec"]
        if profile == "cronjob":
            spec = spec["jobTemplate"]["spec"]
        spec["template"]["spec"]["containers"][0]["image"] = (
            r["image"] + "@" + r["digest"]
        )
    packet, trust = package_inputs(
        args,
        public_build_key=key,
        expected=expected,
        manifests=objects,
        package_key=package_key,
        child=child,
    )
    packet["build"] = build
    return packet, trust, args["at"]


def recorded():
    root = (
        Path(
            os.getenv(
                "PF_TRIAL_EVIDENCE", Path(__file__).resolve().parents[3] / "evidence"
            )
        )
        / "build"
    )
    return (
        loads((root / "B04-pairs.json").read_bytes()),
        loads((root / "B04-bindings.json").read_bytes()),
    )


def admission(obj, actor="gitops", uid="review-1"):
    return {
        "apiVersion": "admission.k8s.io/v1",
        "kind": "AdmissionReview",
        "request": {
            "uid": uid,
            "operation": "CREATE",
            "namespace": obj["metadata"]["namespace"],
            "kind": {"kind": obj["kind"]},
            "userInfo": {"username": actor},
            "object": obj,
        },
    }


def with_rescan(packet, trust, key):
    """Sign the normalized reader scan with a separate disposable scanner identity."""
    from base64 import b64encode

    from evaluator.decision import rescan_subject
    from evaluator.records import digest
    from tests.test_approval import signed

    proof = dict(packet["build"]["record"], ref=digest(packet["build"])[7:])
    scan = packet["observation"]["body"]["evidence"]["scan"]
    binding = rescan_subject(trust["target"], proof, scan)
    return dict(packet, rescan=signed(key, **binding)), dict(
        trust,
        scannerKey=b64encode(key.public_key().public_bytes_raw()).decode(),
        scanPin=digest(binding),
    )
