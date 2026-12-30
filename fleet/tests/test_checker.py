"""The checker against a pretend cluster. No network, and no waiting."""

import copy
import importlib.util
import json
import os
import subprocess
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

FLEET = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("checker", FLEET / "checker/checker.py")
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)

OLD, NEW, NEXT = "a" * 40, "b" * 40, "c" * 40
TARGETS = [{"namespace": "orders", "name": "hello-world"}]


class Killed(BaseException):
    """The pod dies here."""


class Cluster:
    """Answers like the Kubernetes API. `rules` says how each version's rules behave."""

    def __init__(self, pin=OLD, public=False):
        values = {"environment": "production"}
        if public:
            values["publicRoutes"] = {"domain": "example.org", "revision": pin}
        self.root = {
            "spec": {"source": {"targetRevision": pin, "helm": {"valuesObject": values}}},
            "status": {},
        }
        self.rules = {}  # version -> "good", "loose", "strict", "silent" or "other"
        self.state = {"metadata": {"resourceVersion": "1"}}
        self.log, self.patches, self.kill = [], 0, None
        self.finish(pin, ago=600)

    def finish(self, pin, ago=0, phase="Succeeded"):
        """A sync of this version ended some seconds ago."""
        self.root["spec"]["source"]["targetRevision"] = pin
        self.root.pop("operation", None)
        ended = datetime.now(UTC) - timedelta(seconds=ago)
        self.root["status"]["operationState"] = {
            "phase": phase,
            "finishedAt": ended.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "syncResult": {"revision": pin},
        }
        self.running = pin

    def call(self, method, path, body=None, kind=None):
        if path == checker.ROOT and method == "GET":
            return 200, copy.deepcopy(self.root)
        if path == checker.STATE and method == "GET":
            return 200, copy.deepcopy(self.state)
        if path == checker.STATE and method == "PUT":
            self.state = copy.deepcopy(body)
            if self.kill == "after writing it down" and "restores" in body["data"]["state"]:
                if json.loads(body["data"]["state"])["restores"]:
                    raise Killed
            return 200, body
        if path == checker.ROOT and method == "PATCH":
            return self.patch(body)
        return self.question(path, body)

    def patch(self, change):
        self.patches += 1
        if self.kill == "api":
            raise checker.Unknown("the Kubernetes API did not answer: timed out")
        for step in change:
            *parents, last = step["path"].strip("/").split("/")
            place = self.root
            for key in parents:
                place = place[key]
            if step["op"] == "test" and place[last] != step["value"]:
                return 422, {"message": "the server rejected our request due to an error in our request"}
            if step["op"] != "test":
                place[last] = step["value"]
        if self.kill == "after the patch":
            raise Killed
        return 200, {}

    def question(self, path, body):
        assert path.endswith("?dryRun=All"), "a question must be a dry run"
        behaviour = self.rules.get(self.running, "good")
        resource = path.split("/")[-2]
        rule = f"ValidatingAdmissionPolicy '{resource}.orders.platform.thecloudgeek.io'"
        refusal = 422, {"message": f"{rule} with binding 'x' denied request: no"}
        if behaviour == "silent":
            raise checker.Unknown("the Kubernetes API did not answer: timed out")
        if behaviour == "other":
            return 403, {"message": 'User "x" cannot patch resource "deployments"'}
        valid = isinstance(body, dict)
        if behaviour == "strict" or (behaviour == "good" and not valid):
            return refusal
        return 200, {}

    def round(self, restore=True):
        """One round of the checker. Returns the results it logged."""
        said = []
        checker.call = self.call
        checker.time.sleep = lambda seconds: None
        try:
            checker.look(TARGETS, restore, lambda *line: said.append(line))
        except checker.Unknown as reason:
            said.append(("unknown", "", str(reason)))
        finally:
            self.log += said
        return [line[0] for line in said]

    def kept(self):
        return json.loads(self.state["data"]["state"])

    @property
    def pin(self):
        return self.root["spec"]["source"]["targetRevision"]


class Checker(unittest.TestCase):
    def moved(self, behaviour, **options):
        """OLD has passed. Then someone moves the cluster to NEW, which behaves like this."""
        cluster = Cluster(**options)
        self.assertEqual(cluster.round(), ["passed"])
        self.assertEqual(cluster.kept()["passed"], OLD)
        cluster.rules[NEW] = behaviour
        cluster.finish(NEW)
        if options.get("public"):
            cluster.root["spec"]["source"]["helm"]["valuesObject"]["publicRoutes"]["revision"] = NEW
        return cluster

    def test_a_good_version_passes_only_after_the_rules_had_time_to_load(self):
        cluster = self.moved("good")
        self.assertEqual(cluster.round(), ["passed"])
        self.assertEqual(cluster.kept()["passed"], OLD)
        cluster.finish(NEW, ago=checker.SETTLE + 1)
        cluster.round()
        self.assertEqual(cluster.kept()["passed"], NEW)
        self.assertEqual(cluster.patches, 0)

    def test_a_bad_version_is_replaced_once_and_tested_once_more(self):
        for behaviour in ("loose", "strict"):
            with self.subTest(behaviour):
                cluster = self.moved(behaviour)
                self.assertEqual(cluster.round(), ["restoring"])
                self.assertEqual(cluster.pin, OLD)
                self.assertEqual(cluster.root["operation"]["sync"], {"revision": OLD})
                self.assertEqual(cluster.round(), ["waiting"])
                cluster.finish(OLD)
                self.assertEqual(cluster.round(), ["restored", "passed"])
                self.assertEqual(cluster.round(), ["passed"])
                self.assertEqual(cluster.patches, 1)

    def test_production_moves_the_public_addresses_too(self):
        cluster = self.moved("loose", public=True)
        cluster.round()
        routes = cluster.root["spec"]["source"]["helm"]["valuesObject"]["publicRoutes"]
        self.assertEqual(routes, {"domain": "example.org", "revision": OLD})

    def test_public_addresses_on_another_version_stop_the_restore(self):
        cluster = self.moved("loose", public=True)
        cluster.root["spec"]["source"]["helm"]["valuesObject"]["publicRoutes"]["revision"] = NEXT
        for _ in range(checker.STARTS):
            self.assertEqual(cluster.round(), ["restoring", "unknown"])
        self.assertEqual(cluster.round(), ["failed"])
        self.assertEqual((cluster.pin, cluster.patches), (NEW, checker.STARTS))

    def test_the_same_bad_version_is_never_replaced_twice(self):
        cluster = self.moved("loose")
        cluster.round()
        cluster.finish(OLD)
        cluster.round()
        cluster.finish(NEW)
        for _ in range(3):
            self.assertEqual(cluster.round(), ["failed"])
        self.assertEqual((cluster.pin, cluster.patches), (NEW, 1))

    def test_a_failed_restore_stops_there(self):
        cluster = self.moved("loose")
        cluster.round()
        cluster.rules[OLD] = "strict"
        cluster.finish(OLD)
        self.assertEqual(cluster.round(), ["restore-failed"])
        self.assertEqual(cluster.round(), ["failed"])
        self.assertEqual(cluster.patches, 1)

    def test_a_restart_before_the_patch_still_restores_once(self):
        cluster = self.moved("loose")
        cluster.kill = "after writing it down"
        with self.assertRaises(Killed):
            cluster.round()
        self.assertEqual((cluster.pin, cluster.patches), (NEW, 0))
        cluster.kill = None
        self.assertEqual(cluster.round(), ["restoring"])
        cluster.finish(OLD)
        self.assertEqual(cluster.round(), ["restored", "passed"])
        self.assertEqual(cluster.patches, 1)

    def test_a_restart_after_the_patch_does_not_restore_again(self):
        cluster = self.moved("loose")
        cluster.kill = "after the patch"
        with self.assertRaises(Killed):
            cluster.round()
        cluster.kill = None
        cluster.finish(OLD)
        self.assertEqual(cluster.round(), ["restored", "passed"])
        self.assertEqual(cluster.patches, 1)

    def test_it_gives_up_when_the_restore_cannot_start(self):
        cluster = self.moved("loose")
        cluster.kill = "api"
        for _ in range(checker.STARTS):
            self.assertEqual(cluster.round(), ["restoring", "unknown"])
        self.assertEqual(cluster.round(), ["failed"])
        self.assertEqual(cluster.patches, checker.STARTS)

    def test_no_clear_answer_never_restores(self):
        for behaviour in ("silent", "other"):
            with self.subTest(behaviour):
                cluster = self.moved(behaviour)
                for _ in range(5):
                    self.assertEqual(cluster.round(), ["unknown"])
                self.assertEqual((cluster.pin, cluster.patches), (NEW, 0))

    def test_answers_that_change_between_tries_are_not_a_failure(self):
        cluster = self.moved("loose")
        answers = iter(["loose"] * 4 + ["good"] * 4)
        ask = cluster.question

        def question(path, body):
            cluster.rules[NEW] = next(answers)
            return ask(path, body)

        cluster.question = question
        self.assertEqual(cluster.round(), ["unknown"])
        self.assertEqual(cluster.patches, 0)

    def test_a_failure_on_a_version_that_passed_only_alerts(self):
        cluster = Cluster()
        cluster.round()
        cluster.rules[OLD] = "loose"
        self.assertEqual(cluster.round(), ["failed"])
        self.assertEqual(cluster.patches, 0)

    def test_without_an_earlier_pass_there_is_nothing_to_restore(self):
        cluster = Cluster()
        cluster.rules[OLD] = "strict"
        self.assertEqual(cluster.round(), ["failed"])
        self.assertEqual(cluster.patches, 0)

    def test_with_restore_off_it_only_reports(self):
        cluster = self.moved("loose")
        self.assertEqual(cluster.round(restore=False), ["failed"])
        self.assertIn(OLD, cluster.log[-1][2])
        self.assertEqual((cluster.pin, cluster.patches), (NEW, 0))

    def test_a_sync_that_is_missing_running_or_broken_is_not_a_pass(self):
        cluster = self.moved("good")
        cluster.finish(NEW, ago=600, phase="Failed")
        self.assertEqual(cluster.round(), ["unfinished"])
        cluster.root["operation"] = {"sync": {"revision": NEW}}
        self.assertEqual(cluster.round(), ["waiting"])
        cluster.finish(NEW, ago=600)
        cluster.root["spec"]["source"]["targetRevision"] = NEXT
        self.assertEqual(cluster.round(), ["waiting"])
        self.assertEqual(cluster.kept()["passed"], OLD)

    def test_a_restore_goes_only_to_a_version_that_passed_here(self):
        # NEW is replaced before it had time to pass, so OLD is still the one to go back to.
        cluster = self.moved("good")
        cluster.round()
        cluster.rules[NEXT] = "loose"
        cluster.finish(NEXT)
        cluster.round()
        self.assertEqual(cluster.pin, OLD)


class Rights(unittest.TestCase):
    def render(self, **values):
        helm = [os.environ.get("HELM", "helm"), "template", "platform-checker", str(FLEET / "checker"), "-f", "-"]
        done = subprocess.run(helm, input=json.dumps(values), text=True, capture_output=True, check=True)
        return [o for o in yaml.safe_load_all(done.stdout) if o]

    def roles(self, objects):
        return {
            (o["metadata"]["namespace"], r["resources"][0]): (r["resourceNames"], r["verbs"])
            for o in objects
            if o["kind"] == "Role"
            for r in o["rules"]
        }

    def test_restore_off_gives_no_right_to_change_the_version(self):
        objects = self.render()
        self.assertEqual(
            self.roles(objects),
            {
                ("platform-checker", "configmaps"): (["checker-state"], ["get", "update"]),
                ("argocd", "applications"): (["workload-root"], ["get"]),
                ("orders", "deployments"): (["hello-world"], ["patch"]),
                ("orders", "services"): (["hello-world"], ["patch"]),
            },
        )
        self.assertFalse([o for o in objects if o["kind"].startswith("ClusterRole")])

    def test_restore_on_adds_only_that_right(self):
        before, after = self.roles(self.render()), self.roles(self.render(restore=True))
        key = ("argocd", "applications")
        self.assertEqual(after.pop(key), (["workload-root"], ["get", "patch"]))
        before.pop(key)
        self.assertEqual(before, after)

    def test_the_limit_comes_before_the_rights(self):
        objects = self.render(restore=True)
        wave = lambda o: int(o["metadata"].get("annotations", {}).get("argocd.argoproj.io/sync-wave", 0))
        limits = [wave(o) for o in objects if o["kind"].startswith("ValidatingAdmissionPolicy")]
        rights = [wave(o) for o in objects if o["kind"].startswith("Role")]
        self.assertEqual(len(limits), 2)
        self.assertLess(max(limits), min(rights))

    def test_git_holds_no_contents_for_the_state(self):
        (state,) = [o for o in self.render() if o["metadata"]["name"] == "checker-state"]
        self.assertNotIn("data", state)


if __name__ == "__main__":
    unittest.main()
