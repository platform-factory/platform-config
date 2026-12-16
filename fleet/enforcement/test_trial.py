"""Verify that a fixture cannot import a false identity into the trusted reader."""

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parents[2]
sys.path[:0] = [
    str(p)
    for p in (
        HERE,
        BASE / "platform-policies",
        BASE / "platform-workflows",
        HERE.parent / "containers",
    )
]
from release.snapshot import snapshot

from trials import trial


class Trial(unittest.TestCase):
    def test_input_pairs_all_profiles(self):
        for profile in ("http", "worker", "job", "cronjob"):
            packet, trust, at = trial(profile=profile)
            obs, args = snapshot(packet, trust, at)
            self.assertIsNone(args["evidence"]["provenance"])
            self.assertEqual(args["request"]["profile"], profile)
            self.assertEqual(obs["manifests"][0]["metadata"]["namespace"], "orders")
            packet["observation"]["body"]["request"]["environment"] = "staging"
            with self.assertRaises(ValueError):
                snapshot(packet, trust, at)

    def test_independent_exception(self):
        packet, trust, at = trial(case=19)
        _, args = snapshot(packet, trust, at)
        self.assertEqual(args["exception"]["approver"], "security")
        packet["exception"]["body"]["grant"]["findings"].append("EX-2")
        with self.assertRaises(ValueError):
            snapshot(packet, trust, at)
