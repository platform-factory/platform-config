import sys
import unittest
from base64 import b64encode
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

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
from evaluator.records import digest
from tests.test_approval import signed

from eligibility import candidate, deploy
from test_rollout import rehearsal
from trials import trial


class DeploymentTest(unittest.TestCase):
    def test_policy_and_due_dates(self):
        a = trial(case=18)
        b = trial(case=18, policy_changes={"blockAt": 9})
        c = trial(case=18, policy_changes={"dueDays": 300})
        logs = []
        results = [deploy(*inputs, logs.append) for inputs in (a, b, c)]
        self.assertEqual([r["decision"] for r in results], ["deny", "allow", "deny"])
        self.assertEqual(len({r["request"]["digest"] for r in results}), 1)
        self.assertNotEqual(results[0]["remediation"], results[2]["remediation"])
        self.assertTrue(
            all(r["remediation"][0]["action"] == "initiate" for r in results)
        )
        self.assertEqual(len(logs), 2)
        packet, trust, at = trial(case=19)
        self.assertEqual(deploy(packet, trust, at, logs.append)["decision"], "allow")
        self.assertEqual(
            deploy(packet, trust, "2026-12-13T14:00:00Z", logs.append)["decision"],
            "deny",
        )
        self.assertEqual(deploy(*trial(case=17), logs.append)["decision"], "hold")

    def test_publication_stays_guarded(self):
        packet, _, at = trial(case=18)
        record = packet["build"]["record"]
        scan = packet["observation"]["body"]["evidence"]["scan"]
        key = Ed25519PrivateKey.generate()
        issuer = b64encode(key.public_key().public_bytes_raw()).decode()
        proof = {
            "purpose": "restricted-publication",
            "mode": "trial",
            "at": at,
            "admission": "enforced",
            "promotion": "enforced",
            "approval": "synthetic-custodian",
            "candidate": record["digest"],
            "destination": record["candidateImage"],
            "registry": "restricted",
            "findings": digest(scan),
            "inventory": record["inventoryDigest"],
            "activeEnvironments": rehearsal()["children"],
        }

        def simulate(data=scan, test=True, **changes):
            return candidate(
                data,
                record["inventoryDigest"],
                signed(key, **(proof | changes)),
                issuer,
                at=at,
                candidate=record["digest"],
                destination=record["candidateImage"],
                test=test,
            )

        self.assertFalse(simulate()["deployable"])
        for change in (
            {"admission": "observe"},
            {"promotion": "off"},
            {"registry": "approved"},
            {"approval": None},
            {"activeEnvironments": {}},
            {"test": False},
        ):
            with self.assertRaises(ValueError):
                simulate(**change)
        for state in ("missing", "failed"):
            data = dict(scan, status=state)
            with self.assertRaises(ValueError):
                simulate(data, findings=digest(data))
