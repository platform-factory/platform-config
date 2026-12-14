import json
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
from tests.test_approval import signed

from closure import assess, subject
from trials import recorded, trial

DATA = ROOT / "evidence/build"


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
    kwargs = dict(
        job=job,
        affected=target,
        due="2026-12-12T00:00:00Z",
        exception="synthetic-expired",
        packet=packet,
        trust=trust,
        at=at,
        observer_key=b64encode(key.public_key().public_bytes_raw()).decode(),
        runtime=runtime,
        index=index,
        manifest=manifest,
    )
    return key, kwargs


class ClosureTest(unittest.TestCase):
    def test_incomplete_or_failed_never_closes(self):
        events = []
        key, args = inputs()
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
        key, args = inputs(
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
