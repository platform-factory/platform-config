import sys
import unittest
from base64 import b64encode
from copy import deepcopy
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [
    str(p)
    for p in (
        HERE,
        ROOT / "platform-policies",
        ROOT / "platform-workflows",
        HERE.parent / "containers",
    )
]
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from evaluator.records import digest
from tests.test_approval import signed

from rollout import activate, image_probe, observe
from trials import recorded, trial

ISSUERS = {"render and refuse": 15368, "trusted release policy": 10001}


def exercise(env, state, key):
    pairs, bindings = recorded()
    at = max(item["scan"]["at"] for item in pairs["hello-world"].values())
    inputs = {}
    signer = Ed25519PrivateKey.generate()
    chart = state["children"][env]["chartPin"]

    def bind_revision(args):
        args["request"]["change"] = ("5" if env == "development" else "6") * 40

    for role, item in pairs["hello-world"].items():
        packet, trust, _ = trial(
            environment=env,
            at=at,
            binding=bindings[0],
            pair=item,
            controls=bind_revision,
            package_key=signer,
            child={"environment": env, "chartPin": chart},
        )
        inputs[role] = packet, trust
    current = inputs["current"][0]["observation"]["body"]
    revision = current["request"]["change"]
    pair_digest, expected_message = image_probe(current["manifests"][0])
    probe = {
        "environment": env,
        "revision": revision,
        "target": "apps/v1/Deployment/orders/hello-world",
        "policy": "deployments.orders.platform.thecloudgeek.io",
        "allowed": True,
        "denied": True,
        "message": expected_message,
        "pairDigest": pair_digest,
        "attempts": 2,
        "sampledAt": at,
    }
    attestation = signed(
        key,
        purpose="readiness",
        environment=env,
        at=at,
        prior=digest(state),
        chartPin=chart,
        inputs=digest(inputs),
        differences=[],
        checks=ISSUERS,
        bypasses=[],
        independentOwnerReview=True,
        strict=True,
        acknowledgement="simulated-ack",
        fallback="simulated-fallback",
        auditReceipt="local-receipt",
        targets={role: trust["target"] for role, (_, trust) in inputs.items()},
        policyDigest=digest(inputs["current"][0]["package"]["bundle"]["policy"]),
        merged=revision,
        probe=dict(probe, evidenceDigest=digest(probe)),
    )
    return {
        "state": state,
        "environment": env,
        "inputs": inputs,
        "attestation": attestation,
        "reader_key": b64encode(key.public_key().public_bytes_raw()).decode(),
        "at": at,
        "issuers": ISSUERS,
    }


def rehearsal(*, development_only=False, key=None):
    state = {
        "mode": "trial",
        "children": {
            "development": {"phase": "comparison", "chartPin": "a" * 40},
            "staging": {"phase": "comparison", "chartPin": "b" * 40},
        },
    }
    key = key or Ed25519PrivateKey.generate()
    for env in ("development", "staging"):
        args = exercise(env, state, key)
        plan = activate(**args)
        other = "development" if env == "staging" else "staging"
        if state["children"][other] != plan["children"][other]:
            raise ValueError("Unexpected child drift")
        subjects = plan["children"][env]["subjects"]
        receipt = signed(
            key,
            purpose="rollout-observation",
            at=args["at"],
            environment=env,
            state=digest(plan),
            acknowledgement="simulated-ack",
            auditReceipt="local-receipt",
            healthy=True,
            running=[subjects[k] for k in ("current", "current", "rollback")],
            denied="signature_required",
        )
        state = observe(plan, env, receipt, args["reader_key"], at=args["at"])
        if development_only:
            break
    return state


class Rollout(unittest.TestCase):
    def test_controlled_progression(self):
        self.assertTrue(
            all(row["phase"] == "observed" for row in rehearsal()["children"].values())
        )

    def test_staging_lineage_and_trust_continuity(self):
        key = Ed25519PrivateKey.generate()
        state = rehearsal(development_only=True, key=key)
        self.assertEqual(
            state["children"]["staging"], {"phase": "comparison", "chartPin": "b" * 40}
        )
        args = exercise("staging", state, key)
        plan = activate(**args)
        self.assertNotEqual(
            plan["children"]["development"]["chartPin"],
            plan["children"]["staging"]["chartPin"],
        )
        other = Ed25519PrivateKey.generate()
        row = plan["children"]["staging"]
        receipt = signed(
            other,
            purpose="rollout-observation",
            at=args["at"],
            environment="staging",
            state=digest(plan),
            acknowledgement="ack",
            auditReceipt="receipt",
            healthy=True,
            running=[row["subjects"][r] for r in ("current", "current", "rollback")],
            denied="signature_required",
        )
        with self.assertRaises(ValueError):
            observe(
                plan,
                "staging",
                receipt,
                b64encode(other.public_key().public_bytes_raw()).decode(),
                at=args["at"],
            )
        replacement = exercise("staging", state, key)
        with self.assertRaises(ValueError):
            activate(**(args | {"inputs": replacement["inputs"]}))
        for field in ("source", "domain", "digest"):
            damaged = deepcopy(state)
            damaged["children"]["development"]["selection"][field] = "unrelated"
            with self.assertRaises(ValueError):
                activate(**exercise("staging", damaged, key))
        with self.assertRaises(ValueError):
            activate(**exercise("staging", state, other))
        with self.assertRaises(ValueError):
            activate(**exercise("development", state, key))

    def test_closed_on_unsigned_stale_or_missing_receipts(self):
        state = {
            "mode": "trial",
            "children": {
                "development": {"phase": "comparison", "chartPin": "a" * 40},
                "staging": {"phase": "comparison", "chartPin": "b" * 40},
            },
        }
        key = Ed25519PrivateKey.generate()
        with self.assertRaises(ValueError):
            activate(**exercise("staging", state, key))
        for child in state["children"]:
            changed = deepcopy(state)
            changed["children"][child]["chartPin"] = "main"
            with self.assertRaises(ValueError):
                activate(**exercise("development", changed, key))
        args = exercise("development", state, key)
        issuers = dict(ISSUERS, **{"trusted release policy": 1})
        altered = dict(
            args["attestation"]["body"],
            checks=dict(issuers, **{"trusted release policy": True}),
        )
        with self.assertRaises(ValueError):
            activate(
                **(args | {"issuers": issuers, "attestation": signed(key, **altered)})
            )
        for change in (
            {"merged": "a" * 40},
            {"checks": {"render and refuse": 15368}},
            {"bypasses": ["operator"]},
            {"acknowledgement": None},
            {"differences": ["unexplained"]},
        ):
            body = dict(args["attestation"]["body"], **change)
            with self.assertRaises(ValueError):
                activate(**(args | {"attestation": signed(key, **body)}))
        body = deepcopy(args["attestation"]["body"])
        item = body["probe"]
        item["message"] = "Access denied by unrelated control"
        del item["evidenceDigest"]
        item["evidenceDigest"] = digest(item)
        with self.assertRaises(ValueError):
            activate(**(args | {"attestation": signed(key, **body)}))
        damaged = deepcopy(args)
        damaged["inputs"]["current"][0]["observation"]["body"]["request"]["overlay"] = (
            "1" * 40
        )
        with self.assertRaises(ValueError):
            activate(**damaged)
        with self.assertRaises(ValueError):
            activate(**(args | {"at": "2027-01-01T00:00:00Z"}))
        with self.assertRaises(ValueError):
            activate(**(args | {"environment": "production"}))


if __name__ == "__main__":
    import json

    print(json.dumps(rehearsal(), indent=2))
