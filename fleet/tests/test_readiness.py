import json
import unittest
from subprocess import CompletedProcess
from unittest.mock import patch

from readiness import probe


class Readiness(unittest.TestCase):
    def setUp(self):
        self.good = {
            "kind": "Pod",
            "apiVersion": "v1",
            "metadata": {"name": "api", "namespace": "orders"},
        }
        self.bad = dict(self.good, spec={"volumes": []})
        self.deny = CompletedProcess(
            [],
            1,
            "",
            "Error from server: ValidatingAdmissionPolicy "
            "'pods.orders' with binding 'pods.orders' denied request: Wrong secret",
        )
        self.allow = CompletedProcess([], 0, json.dumps(self.good), "")

    def run_case(self, responses):
        iterator = iter(responses)
        return probe(
            lambda obj, timeout: next(iterator),
            self.good,
            self.bad,
            policy="pods.orders",
            message="Wrong secret",
            environment="development",
            revision="a" * 40,
        )

    def test_requires_two_consistent_pairs(self):
        with patch("readiness.time.sleep"):
            result = self.run_case(
                [self.allow, self.deny, self.allow, self.deny, self.allow]
            )
        self.assertEqual(result["attempts"], 3)
        self.assertTrue(result["allowed"] and result["denied"])

    def test_unrelated_denials_and_timeouts_do_not_count(self):
        for denial in (
            "Forbidden by RBAC",
            "connection refused",
            "Wrong secret",
            self.deny.stderr.replace("binding 'pods.orders'", "binding 'other'"),
        ):
            with self.assertRaises(RuntimeError):
                self.run_case([CompletedProcess([], 1, "", denial)])
        with self.assertRaises(RuntimeError):
            self.run_case([self.deny, self.deny])
        with (
            patch("readiness.time.monotonic", side_effect=[10, 11, 41]),
            self.assertRaises(TimeoutError),
        ):
            self.run_case([self.deny])
