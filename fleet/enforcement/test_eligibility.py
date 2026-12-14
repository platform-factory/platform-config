import sys
import unittest
from base64 import b64encode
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
from tests.test_approval import signed

from eligibility import candidate, deploy
from gate import admit, authorize
from test_rollout import rehearsal
from trials import admission, recorded, trial


class DeploymentTest(unittest.TestCase):
    def test_signed_pairs_and_negative_controls_in_every_environment(self):
        pairs, bindings = recorded()
        environments = ["development", "staging", "production", "qa"]

        def configure(args):
            rules = args["policy"]["environments"]
            rules["qa"] = dict(rules["staging"])
            args["evidence"]["registration"]["environments"] = environments

        def check(packet, trust, at, allowed):
            self.assertEqual(
                authorize(packet, trust, at)["decision"] == "allow", allowed
            )
            events = []
            controller = packet["observation"]["body"]["manifests"][0]
            review = admission(controller)
            reply = admit(review, packet, trust, at, events.append)["response"]
            self.assertEqual(reply["allowed"], allowed)
            pod = deepcopy(controller["spec"]["template"])
            pod.update(kind="Pod", apiVersion="v1")
            pod["metadata"]["labels"]["pod-template-hash"] = "12345"
            parent = controller["metadata"]["name"] + "-12345"
            pod["metadata"].update(
                namespace=controller["metadata"]["namespace"],
                name=parent + "-restart",
                ownerReferences=[
                    {
                        "controller": True,
                        "kind": "ReplicaSet",
                        "name": parent,
                        "apiVersion": "apps/v1",
                        "uid": "synthetic-controller",
                    }
                ],
            )
            restart = admission(
                pod,
                "system:serviceaccount:kube-system:replicaset-controller",
                "restart",
            )
            reply = admit(restart, packet, trust, at, events.append)["response"]
            self.assertEqual(reply["allowed"], allowed)
            self.assertEqual([row["allowed"] for row in events], [allowed, allowed])

        for env in environments:
            with self.subTest(environment=env):
                for binding in bindings:
                    for pair in pairs[binding["name"]].values():
                        args = trial(
                            environment=env,
                            binding=binding,
                            pair=pair,
                            controls=configure,
                        )
                        check(*args, True)
                packet, trust, at = trial(case=19, environment=env, controls=configure)
                check(packet, trust, at, True)
                check(dict(packet, build=None), trust, at, False)
                check(
                    dict(packet, build=dict(packet["build"], signature="invalid")),
                    trust,
                    at,
                    False,
                )
                for change in (
                    {
                        "builder": "other/platform-workflows/.github/workflows/publish.yml@"
                        + "d" * 40
                    },
                    {"source": "e" * 40},
                    {"digest": "sha256:" + "d" * 64},
                ):
                    check(
                        *trial(
                            case=19,
                            environment=env,
                            controls=configure,
                            build_overrides=change,
                        ),
                        False,
                    )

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
                required_environments={"development", "staging"},
                test=test,
            )

        self.assertFalse(simulate()["deployable"])
        for change in (
            {"admission": "observe"},
            {"promotion": "off"},
            {"registry": "approved"},
            {"approval": None},
            {"activeEnvironments": {}},
            {
                "activeEnvironments": {
                    "development": proof["activeEnvironments"]["development"]
                }
            },
            {"test": False},
        ):
            with self.assertRaises(ValueError):
                simulate(**change)
        for state in ("missing", "failed"):
            data = dict(scan, status=state)
            with self.assertRaises(ValueError):
                simulate(data, findings=digest(data))
        for data in (dict(scan, scanDigest="unbound"), dict(scan, findings=None)):
            with self.assertRaises(ValueError):
                simulate(data, findings=digest(data))
