import sys
import unittest
from copy import deepcopy
from pathlib import Path

import yaml
from check import BASE, DOMAIN, registration, render, select
from release import marked, permitted

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "containers"))
from review import review
from secret_refs import check_pod, references
from test_review import fixture


class SecretDelivery(unittest.TestCase):
    def setUp(self):
        entries = [
            registration(name, kind, 100 + i)
            for i, (name, kind) in enumerate(
                zip(
                    ["web", "work", "daily", "timer"],
                    ["http", "worker", "job", "cronjob"],
                )
            )
        ]
        rows = [
            {
                "name": e["name"],
                "profile": e["profile"],
                "repository": "sample/" + e["name"],
                "repositoryId": e["repositoryId"],
                "registryRevision": "a" * 40,
                "registrationRevision": "b" * 40,
                "secretNames": [e["name"] + "-app", e["name"] + "-otlp"],
            }
            for e in entries
        ]
        self.values = dict(
            BASE,
            gitOwner="sample",
            approvedDomains=[dict(DOMAIN, ownerGroup="orders-team", bindings=rows)],
            controllers={
                "environment": "development",
                "secretsRevision": "c" * 40,
                "observabilityRevision": "d" * 40,
            },
        )
        self.entries = entries
        self.policies = {
            d["metadata"]["name"].split(".")[0]: d["spec"]
            for d in select(render(self.values), "ValidatingAdmissionPolicy")
        }

    def test_controller_and_assignment_required(self):
        render(dict(self.values, controllers=None), invalid=True)
        self.values["approvedDomains"][0]["bindings"][0]["secretNames"] = ["work-app"]
        render(self.values, invalid=True)

    def test_no_undeclared_references(self):
        for entry in self.entries:
            name, profile, image = entry["name"], entry["profile"], entry["image"]
            names = [name + "-app", name + "-otlp"]
            docs, pod = fixture(profile, name, "orders", image)
            volumes, mounts = references("orders", name, names)
            pod["volumes"] = volumes
            pod["containers"][0]["volumeMounts"] = mounts
            with self.subTest(profile=profile):
                policy = self.policies[docs[0]["kind"].lower() + "s"]
                self.assertTrue(permitted(policy, marked(docs[0])))
                review(
                    yaml.safe_dump_all(docs).encode(),
                    profile,
                    "orders",
                    name,
                    image,
                    declarations=names,
                )
                check_pod(pod, "orders", name, names)
                metadata = {
                    "labels": {"app.kubernetes.io/name": name},
                    "ownerReferences": [
                        {"apiVersion": "batch/v1", "kind": "Job", "controller": True}
                    ],
                }
                generated = {"metadata": metadata, "spec": pod}
                user = "system:serviceaccount:kube-system:job-controller"
                self.assertTrue(permitted(self.policies["pods"], generated, user))
                self.assertFalse(
                    permitted(self.policies["pods"], generated, "developer")
                )
                pod["volumes"][0]["secret"]["secretName"] = "sibling-app"
                with self.assertRaises(ValueError):
                    review(
                        yaml.safe_dump_all(docs).encode(),
                        profile,
                        "orders",
                        name,
                        image,
                        declarations=names,
                    )
                self.assertFalse(permitted(policy, marked(docs[0])))
                self.assertFalse(permitted(self.policies["pods"], generated, user))
                pod["volumes"][0]["secret"]["secretName"] = names[0]
                for key, value in (
                    ("imagePullSecrets", [{"name": "other"}]),
                    ("initContainers", [{}]),
                    ("ephemeralContainers", [{}]),
                ):
                    copy = deepcopy(pod)
                    copy[key] = value
                    with self.assertRaises(ValueError):
                        check_pod(copy, "orders", name, names)
                    self.assertFalse(
                        permitted(
                            self.policies["pods"], dict(generated, spec=copy), user
                        )
                    )
