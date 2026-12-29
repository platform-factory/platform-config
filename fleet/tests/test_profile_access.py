"""Mock the API boundary and reuse the actual Helm chart and Kubernetes fixtures."""

import io
import unittest
from copy import deepcopy
from unittest.mock import patch

import profile_access as test
from release import permitted

PROJECT = "example-dev-platform"


class Smoke(unittest.TestCase):
    def setUp(self):
        self.live = {}
        self.created = []
        self.positive = []
        self.rejected = []
        self.fault = ""

    def mock(self, context, *args, doc=None, authorization=False):
        self.assertEqual(context, "dev")
        if authorization:
            return self.fault != "permission"
        if args[0] == "config":
            return (
                "different" if self.fault == "cluster" else f"gke_{PROJECT}_us-central1_dev-primary"
            )
        if args[0] == "-n":
            return {
                "spec": {
                    "source": {
                        "path": "fleet/dev",
                        "helm": {
                            "valuesObject": {
                                "environment": "development",
                                "platformProjectId": PROJECT,
                            }
                        },
                    }
                }
            }
        if args[0] == "get":
            obj = deepcopy(self.live.get(args[1]))
            if obj and self.fault == "replaced" and obj["kind"] == test.BINDING:
                obj["metadata"]["uid"] = "different"
            return obj
        if args[0] == "delete":
            self.assertEqual(args[1], "--raw")
            key = "/".join(args[2].split("/")[-2:])
            obj = self.live[key]
            self.assertEqual(args[2], test.PATHS[obj["kind"]] + "/" + obj["metadata"]["name"])
            self.assertEqual(doc["preconditions"]["uid"], obj["metadata"]["uid"])
            del self.live[key]
            return {}
        self.assertEqual(args[0], "create")
        obj = deepcopy(doc)
        kind, meta = obj["kind"], obj["metadata"]
        if kind in test.PROFILES.values():
            self.assertIn("--dry-run=server", args)
            self.assertEqual(meta["namespace"], self.namespace)
            # Judge the object with the installed policy, as the API server would.
            policy = next(
                (
                    x
                    for x in self.created
                    if x["kind"] == test.POLICY
                    and x["metadata"]["name"].startswith(kind.lower() + "s.")
                ),
                None,
            )
            refused = [
                rule["message"]
                for rule in (policy["spec"]["validations"] if policy else [])
                if not permitted(dict(policy["spec"], validations=[rule]), obj)
            ]
            if refused:
                if self.fault == "allowed":
                    return obj
                if self.fault == "other":
                    raise RuntimeError("Forbidden by RBAC")
                self.rejected.append((kind, *refused))
                raise RuntimeError(
                    policy["metadata"]["name"] + " denied request: " + refused[0]
                )
            self.positive.append(kind)
            return obj
        if "--dry-run=server" in args:
            self.assertIn(kind, (test.POLICY, test.BINDING))
            return obj
        self.assertIn(kind, ("Namespace", "ServiceAccount", test.POLICY, test.BINDING))
        if kind == "Namespace":
            self.namespace = meta["name"]
            self.marker = meta["labels"][test.MARK]
        if kind == "ServiceAccount":
            self.assertEqual(meta["namespace"], self.namespace)
            self.assertFalse(obj["automountServiceAccountToken"])
        else:
            key = test.PATHS[kind].split("/")[-1] + "/" + meta["name"]
            meta.update(uid="uid-" + str(len(self.created)), generation=1)
            if kind == test.POLICY:
                warnings = ["bad expression"] if self.fault == "warning" else []
                obj["status"] = {
                    "observedGeneration": 1,
                    "typeChecking": {"expressionWarnings": warnings},
                }
            if kind in (test.POLICY, test.BINDING):
                selector = {"kubernetes.io/metadata.name": self.namespace, test.MARK: self.marker}
                field = "matchConstraints" if kind == test.POLICY else "matchResources"
                self.assertEqual(obj["spec"][field]["namespaceSelector"]["matchLabels"], selector)
                if kind == test.POLICY:
                    condition = obj["spec"]["matchConditions"][0]["expression"]
                    self.assertIn(f'request.namespace == "{self.namespace}"', condition)
                    self.assertIn("&& request.dryRun", condition)
            self.live[key] = obj
        self.created.append(obj)
        return obj

    def exercise(self, active=True):
        with (
            patch.object(test, "invoke", side_effect=self.mock),
            patch.object(test.time, "sleep"),
            patch("sys.stdout", new=io.StringIO()),
        ):
            test.verify("dev", PROJECT, active)

    def test_no_policy_writes_without_separate_option(self):
        self.exercise(False)
        self.assertEqual([o["kind"] for o in self.created], ["Namespace"] + ["ServiceAccount"] * 3)
        self.assertEqual(self.positive, list(test.PROFILES.values()))
        self.assertFalse(self.live)

    def test_guarded_policies_and_positive_and_negative_dry_runs(self):
        self.exercise()
        self.assertEqual(self.positive, list(test.PROFILES.values()))
        # Each bad object breaks one rule only, so each rule is shown to work.
        self.assertEqual([len(r) for r in self.rejected], [2] * 6)
        self.assertEqual(len(set(self.rejected)), 6)
        self.assertFalse(self.live)

    def test_no_modification_without_trusted_target_and_permissions(self):
        for self.fault in ("cluster", "permission"):
            with self.subTest(fault=self.fault), self.assertRaises(RuntimeError):
                self.exercise()
            self.assertFalse(self.created)

    def test_cleanup_on_partial_install_or_wrong_denial(self):
        for self.fault in ("warning", "other", "allowed"):
            with self.subTest(fault=self.fault), self.assertRaises(RuntimeError):
                self.exercise()
            self.assertFalse(self.live)

    def test_owner_replacement_prevents_deletion(self):
        self.fault = "replaced"
        with self.assertRaisesRegex(RuntimeError, "Ownership changed"):
            self.exercise()
        self.assertEqual({x["kind"] for x in self.live.values()}, {test.BINDING})

    def test_workload_writes_are_impossible(self):
        with patch.object(test, "invoke") as client:
            for kind in test.PROFILES.values():
                with self.assertRaises(RuntimeError):
                    test.create("dev", {"kind": kind}, dry=False)
            client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
