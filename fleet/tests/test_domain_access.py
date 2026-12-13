"""Render with Helm, simulate all kubectl responses and verify deletion preconditions."""

import io
import json
import subprocess
import unittest
from unittest.mock import patch

import domain_access as access

PROJECT = "example-dev-platform"
CONTEXT = "only-development"


class DomainAccess(unittest.TestCase):
    def setUp(self):
        self.bundle = access.fixtures()
        self.namespace, self.role, self.binding, self.user, self.group = self.bundle
        self.name = self.namespace["metadata"]["name"]
        self.created = []
        self.deleted = False
        self.calls = []
        self.fault = ""
        output = patch("sys.stdout", new=io.StringIO())
        self.addCleanup(output.stop)
        output.start()

    def kubectl(self, command, **kwargs):
        self.assertEqual(command[:4], ["kubectl", "--context", CONTEXT, "--request-timeout=30s"])
        args = command[4:]
        self.calls.append(args)
        body = json.loads(kwargs["input"]) if kwargs["input"] else None

        def result(data, status=0, error=""):
            text = data if isinstance(data, str) else json.dumps(data)
            return subprocess.CompletedProcess(command, status, text, error)

        if args[0] == "config":
            return result(
                "wrong" if self.fault == "cluster" else f"gke_{PROJECT}_us-central1_dev-primary"
            )
        if "applications.argoproj.io/workload-root" in args:
            handoff = {
                "environment": "staging" if self.fault == "root" else "development",
                "platformProjectId": PROJECT,
                "approvedDomains": [{"name": "orders", "ready": True}],
            }
            return result(
                {"spec": {"source": {"path": "fleet/dev", "helm": {"valuesObject": handoff}}}}
            )
        if "namespace/orders" in args:
            return result({"metadata": {"name": "orders"}})
        if "create" in args and args[0] != "auth":
            if self.fault == "collision":
                return result("", 1, "AlreadyExists")
            if self.fault == "partial" and body["kind"] == "RoleBinding":
                return result("", 1, "Forbidden")
            self.created.append(body)
            body["metadata"]["uid"] = "original"
            return result(body)
        if args[:2] == ["auth", "can-i"]:
            self.assertIn("--as=" + self.user, args)
            self.assertIn("--as-group=system:authenticated", args)
            if self.fault == "impersonation":
                return result("", 1, "User may not impersonate groups")
            verb, resource = args[2:4]
            bound = len(self.created) == 3
            allowed = (
                bound
                and "--as-group=" + self.group in args
                and args[5] == self.name
                and (verb, resource) in (("get", "pods"), ("list", "deployments.apps"))
            )
            if self.fault == "secret" and resource == "secrets":
                allowed = True
            if self.fault == "cross" and bound and args[5] == "orders":
                allowed = True
            return result("yes" if allowed else "no - not authorized", 0 if allowed else 1)
        if args[0] == "get" and args[1] == "namespace/" + self.name:
            if self.deleted:
                return result("")
            meta = dict(
                self.namespace["metadata"],
                uid="other" if self.fault == "replacement" else "original",
            )
            if self.fault == "marker":
                meta["labels"] = {}
            return result({"metadata": meta})
        if args[0] == "delete":
            self.assertEqual(
                args, ["delete", "--raw", "/api/v1/namespaces/" + self.name, "-f", "-"]
            )
            self.assertEqual(
                body,
                {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": "original"}},
            )
            self.deleted = True
            return result({})
        self.fail(f"Unexpected command {args}")

    def verify(self):
        with patch("subprocess.run", side_effect=self.kubectl):
            access.verify(CONTEXT, PROJECT, self.bundle)

    def test_exact_chart_roles_and_guarded_cleanup(self):
        self.assertTrue(self.user.endswith("@example.invalid"))
        self.assertTrue(self.group.endswith("@example.invalid"))
        self.assertNotEqual(access.fixtures()[0]["metadata"]["name"], self.name)
        self.verify()
        for doc in self.created:
            del doc["metadata"]["uid"]
        self.assertEqual(self.created, [self.namespace, self.role, self.binding])
        self.assertTrue(self.deleted)
        self.assertTrue(any(call[:4] == ["auth", "can-i", "get", "secrets"] for call in self.calls))

    def test_no_writes_on_wrong_target_or_impersonation_error(self):
        for fault in ("cluster", "root", "impersonation", "collision"):
            self.fault = fault
            with self.subTest(fault=fault), self.assertRaises(RuntimeError):
                self.verify()
            self.assertFalse(self.created)
            self.assertFalse(self.deleted)

    def test_cleanup_on_failed_access_check_or_partial_setup(self):
        for fault in ("partial", "secret", "cross"):
            self.created = []
            self.deleted = False
            self.fault = fault
            with self.subTest(fault=fault), self.assertRaises(RuntimeError):
                self.verify()
            self.assertTrue(self.deleted)

    def test_never_delete_a_replacement_or_unmarked_namespace(self):
        for fault in ("marker", "replacement"):
            self.created = []
            self.fault = fault
            with (
                self.subTest(fault=fault),
                self.assertRaisesRegex(RuntimeError, "Ownership changed"),
            ):
                self.verify()
            self.assertFalse(self.deleted)


if __name__ == "__main__":
    unittest.main()
