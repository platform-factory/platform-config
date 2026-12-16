import gzip
import json
import os
import sys
import unittest
from base64 import b64decode, b64encode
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
from closure import assess, subject
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from evaluator.records import digest
from tests.test_approval import signed
from trials import recorded, trial, with_rescan
from trusted_build.remediate import verified_outcome

DATA = Path(os.getenv("PF_TRIAL_EVIDENCE", ROOT / "evidence")) / "build"


def bind_test_receipt(job, pair, root):
    """Join the historical reproduction to the matching, separately scanned B04 image.

    This tests the old digest with the B04 test receipt. It makes no claim that
    the December 13 repair worker itself produced a fresh scan.
    """
    receipt = pair["envelope"]
    job.update(
        verified_outcome(
            job,
            {
                "source": job["source"],
                "testedSource": receipt["record"]["source"],
                "replacement": job["replacement"],
                "tested": True,
                "artifact": job["artifact"],
                "receipt": receipt,
                "scan": gzip.decompress((root / "findings.json.gz").read_bytes()),
                "inventory": gzip.decompress(
                    (root / "image.spdx.json.gz").read_bytes()
                ),
            },
            Ed25519PublicKey.from_public_bytes(b64decode(pair["publicKey"])),
            receipt["record"],
            test=True,
        )
    )


def inputs(environment="development", observed=None, approval=True, index_row=0):
    pairs, bindings = recorded()
    row = bindings[index_row]
    name = row["name"]
    pair = pairs[name]["current"]
    job = json.loads((DATA / "E05-events.json").read_text())[index_row]
    target = job["deployments"][0]
    if environment == "production":
        row = dict(row, environments=["production"])
        target["target"] = target["target"].replace("development/", "production/")
    at = observed["at"] if observed else pair["scan"]["at"]
    packet, trust, _ = trial(environment=environment, pair=pair, binding=row, at=at)
    if not approval:
        packet["reviews"] = []
    root = DATA / "B04" / name / "current"
    bind_test_receipt(job, pair, root)
    index, manifest = [(root / f).read_bytes() for f in ("index.json", "manifest.json")]
    image = pair["expected"]["image"] + "@" + pair["expected"]["digest"]
    observation = observed or dict(
        pair["expected"],
        image=image,
        overlay=pair["overlay"],
        at=at,
        runtimeImageId=subject(index),
        configDigest=json.loads(manifest)["config"]["digest"],
        podUid="synthetic",
        ready=True,
        crictlRepoDigests=[image],
        nodeRepoDigest=image,
        target=target["target"],
        scanDigest=pair["scan"]["scanDigest"],
    )
    key = Ed25519PrivateKey.generate()
    runtime = signed(
        key,
        purpose="runtime-observation",
        at=at,
        replicas=[observation],
        target=target["target"],
        desired=1,
    )
    kwargs = {
        "job": job,
        "affected": target,
        "due": "2026-12-12T00:00:00Z",
        "exception": "synthetic-expired",
        "packet": packet,
        "trust": trust,
        "at": at,
        "observer_key": b64encode(key.public_key().public_bytes_raw()).decode(),
        "runtime": runtime,
        "index": index,
        "manifest": manifest,
    }
    return key, kwargs


class ClosureTest(unittest.TestCase):
    def test_current_rescan_must_match_the_running_observation(self):
        observer, args = inputs()
        scanner = Ed25519PrivateKey.generate()
        pairs, bindings = recorded()
        updated = digest("new scan of same release")

        def reader(data):
            data["evidence"]["scan"].update(scanDigest=updated)

        packet, trust, _ = trial(
            environment="development",
            pair=pairs["hello-world"]["current"],
            binding=bindings[0],
            controls=reader,
        )
        args["packet"], args["trust"] = with_rescan(packet, trust, scanner)
        self.assertEqual(assess(**args, emit=lambda _: None)["status"], "drift")
        body = args["runtime"]["body"]
        body["replicas"][0]["scanDigest"] = updated
        args["runtime"] = signed(observer, **body)
        result = assess(**args, emit=lambda _: None)
        self.assertEqual(result["status"], "verified")
        self.assertNotEqual(result["scanDigest"], args["job"]["scanDigest"])
        args["packet"], args["trust"] = with_rescan(packet, trust, observer)
        with self.assertRaises(ValueError):
            assess(**args, emit=lambda _: None)

    def test_repair_receipt_and_corrected_checkout_are_required(self):
        for key in (
            "testedSource",
            "inventoryDigest",
            "scanDigest",
            "receiptDigest",
            "id",
        ):
            _, args = inputs()
            args["job"][key] = "invalid"
            result = assess(**args, emit=lambda _: None)
            self.assertEqual(result["status"], "blocked")
            self.assertEqual(result["reasons"], ["repair_mismatch"])

    def test_major_and_dependency_proposals_need_independent_approval(self):
        pairs, _ = recorded()
        for kind in ("dependency", "platform"):
            _, args = inputs()
            job = args["job"]
            job.update(kind=kind, status="proposal", requiresReview=True)
            if kind == "dependency":
                # Synthetic earlier package with a real, scanned corrected B04 version.
                job.update(
                    source="a" * 40,
                    affected="pkg:nuget/System.Diagnostics.DiagnosticSource@10.0.0",
                    replacement="11.0.0",
                )
            job["id"] = digest(
                {
                    k: job[k]
                    for k in (
                        "repository",
                        "repositoryId",
                        "source",
                        "owner",
                        "kind",
                        "affected",
                        "replacement",
                        "requiresReview",
                    )
                }
            )
            bind_test_receipt(
                job, pairs["hello-world"]["current"], DATA / "B04/hello-world/current"
            )
            reviews = args["packet"]["reviews"]
            args["packet"]["reviews"] = []
            self.assertEqual(
                assess(**args, emit=lambda _: None)["status"], "awaiting_review"
            )
            args["packet"]["reviews"] = reviews
            result = assess(**args, emit=lambda _: None)
            self.assertEqual(result["status"], "verified")
            self.assertEqual(result["repairReviews"], [digest(reviews[0])])
            job["status"] = "tested"
            self.assertEqual(assess(**args, emit=lambda _: None)["status"], "blocked")

    def test_observer_and_replica_identity(self):
        key, args = inputs()
        original = args["runtime"]["body"]
        for patch in (
            {"desired": True},
            {"desired": 2},
            {"desired": 2, "replicas": original["replicas"] * 2},
        ):
            args["runtime"] = signed(key, **(original | patch))
            self.assertEqual(assess(**args, emit=lambda _: None)["status"], "drift")
        args["observer_key"] = args["trust"]["buildKey"]
        with self.assertRaises(ValueError):
            assess(**args, emit=lambda _: None)

    def test_incomplete_or_failed_never_closes(self):
        events = []
        _key, args = inputs()
        self.assertEqual(assess(**args, emit=events.append)["status"], "verified")
        args["runtime"] = None
        self.assertEqual(
            assess(**args, emit=events.append)["status"], "awaiting_rollout"
        )
        self.assertEqual(events[-1]["action"], "escalate")
        args["job"]["status"] = "failed"
        self.assertEqual(assess(**args, emit=events.append)["status"], "failed")

    def test_bad_runtime_and_open_finding(self):
        key, args = inputs()
        for change in (
            {"ready": False},
            {"digest": "wrong"},
            {"nodeRepoDigest": "other"},
            {"runtimeImageId": "other"},
        ):
            observation = dict(args["runtime"]["body"]["replicas"][0], **change)
            args["runtime"] = signed(
                key, **(args["runtime"]["body"] | {"replicas": [observation]})
            )
            self.assertEqual(assess(**args, emit=lambda _: None)["status"], "drift")
        args["affected"]["finding"] = args["packet"]["observation"]["body"]["evidence"][
            "scan"
        ]["findings"][0]["id"]
        self.assertEqual(assess(**args, emit=lambda _: None)["status"], "finding_open")

    def test_separate_production_approval(self):
        _, args = inputs("production", approval=False)
        self.assertEqual(assess(**args, emit=lambda _: None)["status"], "blocked")
        _, args = inputs("production", approval=True)
        self.assertEqual(
            assess(**(args | {"runtime": None}), emit=lambda _: None)["status"],
            "awaiting_rollout",
        )


def replay():
    results = []
    events = []
    samples = json.loads((DATA / "B04-kind.json").read_text())
    for row in samples:
        _key, args = inputs(
            observed=row,
            index_row=int(row["target"].startswith("development/returns/")),
        )
        args["due"] = "2026-12-21T00:00:00Z"
        result = assess(**args, emit=events.append)
        expected = "drift" if row["operation"] == "rollback" else "verified"
        if result["status"] != expected:
            raise RuntimeError("Failed to reconcile the running deployment")
        results.append(dict(result, podUid=row["podUid"], operation=row["operation"]))
    if len(results) != 6:
        raise RuntimeError("Incomplete rollout observations")
    return results


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2))
