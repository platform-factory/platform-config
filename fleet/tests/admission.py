"""Evaluate rendered admission expressions locally with cel-python."""

import sys
import unittest
from pathlib import Path

from check import (
    BASE,
    CHART,
    DOMAIN,
    IMAGE,
    RELEASE,
    bound_domain,
    placement,
    registration,
    render,
    select,
)
from release import check_resources, permitted

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "containers"))
from test_review import fixture


class Admission(unittest.TestCase):
    def test_promotion_has_the_same_digest_and_no_secret_inputs(self):
        for env in ("development", "staging"):
            with self.subTest(env=env):
                child = placement(env)
                path = CHART / "values-staging.yaml" if env == "staging" else None
                rendered = render(
                    dict(child, releases=[dict(RELEASE, environment=env)]),
                    value_file=path,
                )
                objects, pod = fixture("http", "hello-world", "orders", IMAGE)
                if env == "development":
                    pod["containers"][0]["env"] = [
                        {"name": "PF_TELEMETRY", "value": "enabled"}
                    ]
                check_resources(rendered, objects)

    def test_batch_and_worker_admission(self):
        entries = [
            registration("process", "worker", 200),
            registration("reconcile", "job", 201),
            registration("report", "cronjob", 202),
        ]
        docs = render(
            dict(
                BASE,
                releases=[RELEASE, *entries],
                approvedDomains=[bound_domain(DOMAIN, [RELEASE, *entries])],
            )
        )
        policies = {
            d["metadata"]["name"].split(".")[0]: d["spec"]
            for d in select(docs, "ValidatingAdmissionPolicy")
        }
        for entry in entries:
            profile, name, image = entry["profile"], entry["name"], entry["image"]
            with self.subTest(profile=profile):
                (obj,), pod = fixture(profile, name, "orders", image)
                policy = policies[obj["kind"].lower() + "s"]
                self.assertTrue(permitted(policy, obj))
                pod["containers"][0]["envFrom"] = [{"secretRef": {"name": "other"}}]
                self.assertFalse(permitted(policy, obj))
                del pod["containers"][0]["envFrom"]
                pod["containers"][0]["image"] = IMAGE
                self.assertFalse(permitted(policy, obj))
                pod["containers"][0]["image"] = image
                if profile != "cronjob":
                    continue
                # A scheduled Job needs both the CronJob owner and its controller.
                owner = {
                    "apiVersion": "batch/v1",
                    "kind": "CronJob",
                    "controller": True,
                    "name": name,
                }
                job = {
                    "apiVersion": "batch/v1",
                    "kind": "Job",
                    "metadata": {
                        "name": name + "-329182",
                        "namespace": "orders",
                        "ownerReferences": [owner],
                    },
                    "spec": obj["spec"]["jobTemplate"]["spec"],
                }
                controller = "system:serviceaccount:kube-system:cronjob-controller"
                self.assertTrue(permitted(policies["jobs"], job, controller))
                self.assertFalse(permitted(policies["jobs"], job, "reviewer"))
                owner["name"] = "other"
                self.assertFalse(permitted(policies["jobs"], job, controller))


if __name__ == "__main__":
    unittest.main()
