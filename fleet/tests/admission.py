"""Evaluate rendered admission expressions locally with cel-python."""

import sys
import unittest
from pathlib import Path

import celpy
from check import (
    BASE,
    COLLECTOR,
    DIGEST,
    ENVIRONMENTS,
    REGISTRY,
    SERVICE,
    TAG,
    placement,
    registration,
    render,
    render_services,
    select,
    values_file,
)
from release import check_resources, marked, permitted

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "containers"))
from test_review import fixture


class Admission(unittest.TestCase):
    def test_promotion_has_the_same_image_and_no_secret_inputs(self):
        for env in ENVIRONMENTS:
            with self.subTest(env=env):
                rendered = render(placement(env), value_file=values_file(env))
                rendered += render_services(rendered, SERVICE)
                objects, pod = fixture(
                    "http", "hello-world", "orders", SERVICE["image"]
                )
                if env == "development":
                    pod["containers"][0]["env"] = [
                        {"name": "PF_TELEMETRY", "value": "enabled"}
                    ]
                check_resources(rendered, objects)

    def test_only_the_garbage_collector_loses_the_proxy(self):
        # Every cluster needs this rule, so an empty root must have it too.
        for values in ({}, BASE):
            policy, binding = (
                {obj["metadata"]["name"]: obj["spec"] for obj in select(render(values), kind)}[COLLECTOR]
                for kind in ("ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding")
            )
            self.assertEqual(policy["failurePolicy"], "Fail")
            (match,) = policy["matchConstraints"]["resourceRules"]
            self.assertEqual(match["operations"], ["CONNECT"])
            self.assertEqual(match["resources"], ["pods/proxy", "services/proxy", "nodes/proxy"])
            self.assertEqual(binding, {"policyName": COLLECTOR, "validationActions": ["Deny"]})
            # It refuses whoever it matches, so it must match nobody else.
            self.assertEqual([rule["expression"] for rule in policy["validations"]], ["false"])
            (condition,) = policy["matchConditions"]
            cel = celpy.Environment()
            program = cel.program(cel.compile(condition["expression"]))
            for user, matched in (
                ("system:serviceaccount:kube-system:generic-garbage-collector", True),
                ("system:kube-controller-manager", True),
                ("system:serviceaccount:argocd:generic-garbage-collector", False),
                ("system:serviceaccount:argocd:argocd-application-controller", False),
                ("operator@example.org", False),
            ):
                with self.subTest(user=user):
                    request = celpy.json_to_cel({"userInfo": {"username": user}})
                    self.assertEqual(bool(program.evaluate({"request": request})), matched)

    def test_release_tag_admission(self):
        repo = REGISTRY + "/hello-world"
        policy = next(
            d["spec"]
            for d in select(render(BASE), "ValidatingAdmissionPolicy")
            if d["metadata"]["name"].startswith("deployments.")
        )
        for image, allowed in (
            (repo + TAG + DIGEST, True),
            (repo + TAG, False),
            (repo + ":latest" + DIGEST, False),
            (repo + TAG + DIGEST + "0", False),
            (repo + ":latest", False),
            (repo, False),
            (repo + "-other" + TAG, False),
            (repo + ":x/evil" + TAG, False),
            ("registry.invalid/hello-world" + TAG, False),
            (repo + DIGEST, False),
        ):
            with self.subTest(image=image):
                (deployment, _), _ = fixture("http", "hello-world", "orders", image)
                self.assertEqual(permitted(policy, marked(deployment)), allowed)

    def test_batch_and_worker_admission(self):
        entries = [
            registration("process", "worker", 200),
            registration("reconcile", "job", 201),
            registration("report", "cronjob", 202),
        ]
        policies = {
            d["metadata"]["name"].split(".")[0]: d["spec"]
            for d in select(render(BASE), "ValidatingAdmissionPolicy")
        }
        for entry in entries:
            profile, name, image = entry["profile"], entry["name"], entry["image"]
            with self.subTest(profile=profile):
                (obj,), pod = fixture(profile, name, "orders", image)
                policy = policies[obj["kind"].lower() + "s"]
                self.assertTrue(permitted(policy, marked(obj)))
                pod["containers"][0]["envFrom"] = [{"secretRef": {"name": "other"}}]
                self.assertFalse(permitted(policy, marked(obj)))
                del pod["containers"][0]["envFrom"]
                pod["containers"][0]["image"] = image.replace(name, "hello-world")
                self.assertFalse(permitted(policy, marked(obj)))
                pod["containers"][0]["image"] = image
                if profile != "cronjob":
                    continue
                # A scheduled Job needs both the CronJob owner and its controller.
                # Kubernetes makes it, so it has no mark from Argo CD.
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
