import sys
import unittest
from copy import deepcopy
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
from gate import admit, authorize
from trials import admission, recorded, trial, with_rescan
from tests.test_approval import signed


def fresh(key, **changes):
    pairs, rows = recorded()
    row = rows[0]
    pair = pairs[row["name"]]["current"]

    def read(args):
        args["evidence"]["scan"].update(changes, scanDigest=digest(changes))

    packet, trust, at = trial(
        pair=pair, binding=row, environment="development", controls=read
    )
    return *with_rescan(packet, trust, key), at


class SupplementalScans(unittest.TestCase):
    def check(self, packet, trust, at, expected):
        result = authorize(packet, trust, at)
        self.assertEqual(result["decision"], expected, result["reasons"])
        doc = packet["observation"]["body"]["manifests"][0]
        self.assertEqual(
            admit(admission(doc), packet, trust, at, [].append)["response"]["allowed"],
            expected == "allow",
        )
        return result

    def test_new_advisory_remediation_and_failure(self):
        key = Ed25519PrivateKey.generate()
        ok = fresh(key, findings=[])
        issue = {"id": "ADV-1", "score": 8, "fixAvailable": True, "detected": ok[2]}
        bad = fresh(key, findings=[issue])
        self.assertEqual(ok[0]["build"], bad[0]["build"])
        self.assertEqual(ok[1]["target"], bad[1]["target"])
        result = self.check(*bad, "deny")
        self.assertEqual(result["reasons"], ["threshold_exceeded"])
        self.assertEqual(result["remediation"][0]["finding"], "ADV-1")
        allowed = self.check(*ok, "allow")
        self.assertIn(ok[1]["scanPin"][7:], allowed["evidence"])
        self.check(*fresh(key, status="failed"), "hold")
        self.check(*fresh(key, findings=[], at="2000-01-01T00:00:00Z"), "hold")

    def test_require_distinct_matching_pinned_scanner(self):
        key = Ed25519PrivateKey.generate()
        packet, trust, at = fresh(key, findings=[])
        damaged = deepcopy(packet)
        damaged["rescan"]["signature"] = ""
        self.check(damaged, trust, at, "deny")
        self.check(packet, dict(trust, scannerKey=trust["readerKey"]), at, "deny")
        self.check(packet, dict(trust, scanPin=digest("obsolete")), at, "deny")
        for name in ("target", "build", "inventory", "originalScan", "scan"):
            body = dict(packet["rescan"]["body"], **{name: digest("other")})
            self.check(
                dict(packet, rescan=signed(key, **body)),
                dict(trust, scanPin=digest(body)),
                at,
                "deny",
            )
        del packet["rescan"]
        self.check(packet, trust, at, "hold")
        del trust["scanPin"]
        self.check(packet, trust, at, "deny")

    def test_explicitly_unconfirmed_audit_denies(self):
        packet, trust, at = trial()
        review = admission(packet["observation"]["body"]["manifests"][0])
        self.assertFalse(
            admit(review, packet, trust, at, lambda event: False)["response"]["allowed"]
        )
        del review["request"]["userInfo"]
        self.assertFalse(
            admit(review, packet, trust, at, [].append)["response"]["allowed"]
        )
