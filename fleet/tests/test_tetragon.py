"""Tetragon, a trial: development only, an exact copy of the official chart, and one policy for one service."""

from copy import deepcopy
import hashlib
from pathlib import Path
import unittest

from check import template
from release import permitted
from test_runners import named
from test_trivy import API, PIN, root
import yaml

FLEET = Path(__file__).resolve().parents[1]
# shasum -a 256 of what "helm pull" gives. The chart's own index lists the same number.
OFFICIAL = {"tetragon-1.8.0.tgz": "38a10bca4bffd3efac7cbcc7f99b24dbcd3ef76402aa7bbb72c0b2e2dc0c8111"}
PYTHON = {"/usr/bin/python3", "/usr/bin/python3.12"}


def asked(mode="monitor", environment="development"):
    return {environment: {"api": API, "tetragon": {"revision": PIN, "mode": mode}}}


def chart(**given):
    return template(FLEET / "tetragon", given, name="tetragon", namespace="platform-tetragon", invalid=given.get("mode") == "wrong")


class Tetragon(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = root(asked())
        cls.app = named(cls.root, "Application")["platform-tetragon"]["spec"]
        cls.made = chart()
        (cls.daemon,) = named(cls.made, "DaemonSet").values()
        cls.pod = cls.daemon["spec"]["template"]

    def test_off_unless_development_asks(self):
        for security in (None, {}, {"development": {"falco": PIN, "api": API}}, asked(environment="staging")):
            self.assertNotIn("tetragon", yaml.safe_dump_all(root(security)))
        self.assertIn("mode", root(asked("enforcement"), invalid=True))

    def test_no_other_environment_may_have_it(self):
        # Another environment's values, with its name in place of development.
        text = (FLEET / "dev/templates/tetragon.yaml").read_text()
        self.assertIn('{{- if ne $.Values.environment "development" }}{{ fail', text)
        live = yaml.safe_load((FLEET / "dev/values.yaml").read_text())["security"]
        self.assertLessEqual({name for name, tools in live.items() if "tetragon" in tools}, {"development"})

    def test_the_chart_is_the_official_file(self):
        found = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (FLEET / "tetragon/charts").iterdir()}
        self.assertEqual(found, OFFICIAL)

    def test_one_policy_for_one_service(self):
        for mode in ("monitor", "enforce"):
            made = chart(mode=mode)
            self.assertFalse([doc for doc in made if doc["kind"] == "TracingPolicy"], "this kind would cover the whole cluster")
            (policy,) = [doc for doc in made if doc["kind"] == "TracingPolicyNamespaced"]
            self.assertEqual((policy["metadata"]["name"], policy["metadata"]["namespace"]), ("hello-world", "orders"))
            self.assertEqual(policy["spec"]["podSelector"], {"matchLabels": {"app.kubernetes.io/name": "hello-world"}})
            self.assertEqual(policy["spec"]["options"], [{"name": "policy-mode", "value": mode}])
            (probe,) = policy["spec"]["kprobes"]
            from_python, not_python = probe["selectors"]
            self.assertEqual((from_python["matchBinaries"][0]["operator"], set(from_python["matchBinaries"][0]["values"])), ("In", PYTHON))
            self.assertEqual((not_python["matchArgs"][0]["operator"], set(not_python["matchArgs"][0]["values"])), ("NotEqual", PYTHON | {"/runc"}))
        # Tetragon reads only "monitor" and "enforce". Another word would leave it without a policy.
        self.assertIn("mode must be", chart(mode="wrong"))

    def test_it_reads_and_changes_nothing_in_the_cluster(self):
        role = named(self.root, "ClusterRole")["platform-tetragon"]
        self.assertEqual({verb for rule in role["rules"] for verb in rule["verbs"]}, {"get", "list", "watch"})
        self.assertNotIn("secrets", str(role["rules"]))
        self.assertFalse([doc for doc in self.made if doc["kind"] in ("Role", "ClusterRole", "RoleBinding", "ClusterRoleBinding", "ServiceAccount", "Deployment")])
        (rule,) = named(self.root, "NetworkPolicy", "platform-tetragon").values()
        self.assertEqual((rule["spec"]["podSelector"], set(rule["spec"]["policyTypes"]), rule["spec"].get("ingress")), ({}, {"Ingress", "Egress"}, None))
        self.assertEqual(rule["spec"]["egress"], [{"to": [{"ipBlock": {"cidr": API}}], "ports": [{"protocol": "TCP", "port": 443}]}])

    def test_it_logs_only_what_the_policy_caught(self):
        settings = named(self.made, "ConfigMap")["tetragon-config"]["data"]
        self.assertEqual(settings["export-allowlist"].strip(), '{"event_set":["PROCESS_KPROBE"]}')
        self.assertEqual((settings["server-address"], settings["metrics-server"]), ("unix:///var/run/tetragon/tetragon.sock", ""))

    def test_the_project_allows_exactly_what_the_chart_needs(self):
        project = named(self.root, "AppProject")["platform-tetragon"]["spec"]
        allowed = {(kind["group"], kind["kind"]) for part in ("clusterResourceWhitelist", "namespaceResourceWhitelist") for kind in project[part]}
        self.assertEqual({(doc["apiVersion"].rpartition("/")[0], doc["kind"]) for doc in self.made}, allowed)
        self.assertEqual({doc["metadata"]["namespace"] for doc in self.made if "namespace" in doc["metadata"]}, {place["namespace"] for place in project["destinations"]})
        self.assertEqual((self.app["source"]["targetRevision"], self.app["source"]["path"]), (PIN, "fleet/tetragon"))
        self.assertEqual(self.app["source"]["helm"]["parameters"], [{"name": "mode", "value": "monitor"}])

    def test_tetragon_is_allowed_and_everything_near_it_is_not(self):
        rule = named(self.root, "ValidatingAdmissionPolicy")["pods.tetragon.platform.thecloudgeek.io"]["spec"]
        self.assertTrue(permitted(rule, self.pod))

        def inside(pod):
            return pod["spec"]["containers"][-1]

        wrong = {
            "another image": lambda pod: inside(pod).update(image="docker.io/library/busybox:1@sha256:" + "1" * 64),
            "a tag that can move": lambda pod: inside(pod).update(image="quay.io/cilium/tetragon:v1.8.0"),
            "another image that starts first": lambda pod: pod["spec"]["initContainers"][0].update(image="docker.io/library/busybox:1@sha256:" + "1" * 64),
            "a debugging container": lambda pod: pod["spec"].update(ephemeralContainers=[{"name": "x", "image": "x"}]),
            "another identity": lambda pod: pod["spec"].update(serviceAccountName="default"),
            "full control that stays": lambda pod: inside(pod)["securityContext"].update(privileged=True),
            "nothing said about rights": lambda pod: inside(pod).pop("securityContext"),
            "the machine's network": lambda pod: pod["spec"].update(hostNetwork=True),
            "the machine's processes": lambda pod: pod["spec"].update(hostPID=True),
            "the whole machine's disk": lambda pod: pod["spec"]["volumes"].append({"name": "more", "hostPath": {"path": "/"}}),
        }
        for what, change in wrong.items():
            with self.subTest(what):
                bad = deepcopy(self.pod)
                change(bad)
                self.assertFalse(permitted(rule, bad))


if __name__ == "__main__":
    unittest.main()
