import sys
import unittest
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
from gate import admit, authorize, spec_of
from trials import admission, recorded, trial


def submit(packet, trust, at, obj=None, actor="gitops"):
    obj = obj or packet["observation"]["body"]["manifests"][0]
    audit = []
    outcome = admit(admission(obj, actor), packet, trust, at, audit.append)["response"]
    if audit[0]["allowed"] != outcome["allowed"]:
        raise AssertionError("unrecorded admission")
    return outcome["allowed"]


class Boundaries(unittest.TestCase):
    def test_both_pairs(self):
        pairs, bindings = recorded()
        for binding in bindings:
            for env in ("development", "staging"):
                for role in ("current", "rollback"):
                    with self.subTest(
                        workload=binding["name"], environment=env, role=role
                    ):
                        args = trial(
                            pair=pairs[binding["name"]][role],
                            binding=binding,
                            environment=env,
                        )
                        decision = authorize(*args)
                        self.assertEqual(
                            decision["decision"], "allow", decision["reasons"]
                        )
                        self.assertTrue(submit(*args))
                        packet, trust, at = args
                        self.assertFalse(submit(dict(packet, build=None), trust, at))
                        other = "rollback" if role == "current" else "current"
                        self.assertFalse(
                            submit(
                                dict(
                                    packet,
                                    build=pairs[binding["name"]][other]["envelope"],
                                ),
                                trust,
                                at,
                            )
                        )

    def test_denials_at_both_boundaries(self):
        packet, trust, at = trial(case=19)
        self.assertTrue(submit(packet, trust, at))
        for args in (
            (dict(packet, build=None), trust, at),
            (dict(packet, build=trial()[0]["build"]), trust, at),
            (dict(packet, reviews=[]), trust, at),
            (packet, dict(trust, revoked=["exception-1"]), at),
            (packet, dict(trust, packagePin="old"), at),
            (packet, dict(trust, test=False), at),
            (packet, trust, "2026-12-13T14:00:00Z"),
            (packet, trust, "2026-12-14T14:00:00Z"),
            trial(build_overrides={"source": "f" * 40}),
            trial(
                build_overrides={
                    "builder": "other/platform-workflows/.github/workflows/publish.yml@"
                    + "c" * 40
                }
            ),
            trial(build_overrides={"recipe": "sha256:" + "0" * 64}),
        ):
            self.assertNotEqual(authorize(*args)["decision"], "allow")
            self.assertFalse(submit(*args))
        self.assertTrue(submit(packet, trust, at))
        packet["build"]["signature"] = "tampered"
        self.assertFalse(submit(packet, trust, at))

    def test_all_profiles_and_restarts(self):
        for profile in ("http", "worker", "job", "cronjob"):
            args = trial(profile=profile)
            doc = args[0]["observation"]["body"]["manifests"][0]
            self.assertTrue(submit(*args))
            for field in ("serviceAccountName", "containers", "volumes"):
                changed = deepcopy(doc)
                spec_of(changed)["template"]["spec"][field] = "arbitrary"
                self.assertFalse(submit(*args, changed))
            parent, account = (
                ("ReplicaSet", "replicaset-controller")
                if profile in ("worker", "http")
                else ("Job", "job-controller")
            )
            name = "hello-world" if profile == "job" else "hello-world-12345"
            actor = "system:serviceaccount:kube-system:" + account
            pod = deepcopy(spec_of(doc)["template"])
            pod.update(apiVersion="v1", kind="Pod")
            pod["metadata"].update(
                name=name + "-pod",
                namespace="orders",
                ownerReferences=[
                    {
                        "controller": True,
                        "uid": "parent-id",
                        "name": name,
                        "kind": parent,
                        "apiVersion": "apps/v1"
                        if parent == "ReplicaSet"
                        else "batch/v1",
                    }
                ],
            )
            if parent == "ReplicaSet":
                pod["metadata"]["labels"]["pod-template-hash"] = "12345"
            self.assertTrue(submit(*args, pod, actor))
            for field in ("labels", "annotations"):
                changed = deepcopy(pod)
                changed["metadata"].setdefault(field, {})["unreviewed"] = "bad"
                self.assertFalse(submit(*args, changed, actor))
            self.assertFalse(submit(*args, pod, "contributor"))
            pod["spec"]["containers"][0]["image"] = "other.invalid/test"
            self.assertFalse(submit(*args, pod, actor))

    def test_outage(self):
        packet, trust, at = trial()
        doc = packet["observation"]["body"]["manifests"][0]

        def broken(event):
            raise OSError

        result = admit(admission(doc), packet, trust, at, broken)
        self.assertFalse(result["response"]["allowed"])
        self.assertEqual(result["response"]["status"]["message"], "audit_unavailable")

    def test_scheduled_child_admission_and_forbidden_secret(self):
        args = trial(profile="cronjob")
        cron = args[0]["observation"]["body"]["manifests"][0]
        job = {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {
                "namespace": "orders",
                "name": "hello-world-12345",
                "ownerReferences": [
                    {
                        "kind": "CronJob",
                        "apiVersion": "batch/v1",
                        "name": "hello-world",
                        "controller": True,
                        "uid": "cron-1",
                    }
                ],
            },
            "spec": deepcopy(cron["spec"]["jobTemplate"]["spec"]),
        }
        controller = "system:serviceaccount:kube-system:cronjob-controller"
        self.assertTrue(submit(*args, job, controller))
        self.assertFalse(submit(*args, job, "developer"))
        defaulted = deepcopy(job)
        uid = "job-uid"
        labels = {
            prefix + k: v
            for k, v in (("controller-uid", uid), ("job-name", job["metadata"]["name"]))
            for prefix in ("", "batch.kubernetes.io/")
        }
        defaulted["spec"]["template"]["metadata"]["labels"].update(labels)
        defaulted["metadata"].update(
            uid=uid, labels=dict(defaulted["spec"]["template"]["metadata"]["labels"])
        )
        defaulted["spec"].update(
            completions=1,
            parallelism=1,
            suspend=False,
            selector={"matchLabels": {"batch.kubernetes.io/controller-uid": uid}},
        )
        self.assertTrue(submit(*args, defaulted, controller))
        for changes in (
            {"selector": {"matchLabels": {}}},
            {"parallelism": 2},
            {"completions": True},
            {"manualSelector": True},
        ):
            altered = deepcopy(defaulted)
            altered["spec"].update(changes)
            self.assertFalse(submit(*args, altered, controller))
        defaulted["metadata"]["uid"] = "another"
        self.assertFalse(submit(*args, defaulted, controller))
        self.assertFalse(
            submit(dict(args[0], build=None), args[1], args[2], job, controller)
        )
        job["spec"]["template"]["spec"]["containers"][0]["envFrom"] = [
            {"secretRef": {"name": "sibling"}}
        ]
        self.assertFalse(submit(*args, job, controller))

    def test_controller_owned_replicaset(self):
        args = trial(profile="worker")
        doc = args[0]["observation"]["body"]["manifests"][0]
        rs = {
            "apiVersion": "apps/v1",
            "kind": "ReplicaSet",
            "metadata": {
                "namespace": "orders",
                "name": "hello-world-abc123",
                "ownerReferences": [
                    {
                        "kind": "Deployment",
                        "controller": True,
                        "apiVersion": "apps/v1",
                        "name": "hello-world",
                        "uid": "worker-1",
                    }
                ],
            },
            "spec": deepcopy(doc["spec"]),
        }
        rs["spec"]["template"]["metadata"]["labels"]["pod-template-hash"] = "abc123"
        labels = rs["spec"]["template"]["metadata"]["labels"]
        rs["metadata"]["labels"] = dict(labels)
        rs["spec"]["selector"]["matchLabels"] = dict(labels)
        actor = "system:serviceaccount:kube-system:deployment-controller"
        self.assertTrue(submit(*args, rs, actor))
        self.assertFalse(submit(*args, rs, "developer"))
        for spec in (
            {"selector": {"matchLabels": {}}},
            {"replicas": -1},
            {"replicas": True},
            {"extra": True},
        ):
            changed = deepcopy(rs)
            changed["spec"].update(spec)
            self.assertFalse(submit(*args, changed, actor))
        rs["spec"]["replicas"] = 99
        self.assertFalse(submit(*args, rs, actor))
