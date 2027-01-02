"""Falco: off unless asked for, an exact copy of the official chart, and no more access than it needs."""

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
OFFICIAL = {"falco-9.2.2.tgz": "b8a1aa984c3d513ab1639be760e6a07a9eb203d4da77a45a1512d382b6d3687d"}
RIGHTS = {"BPF", "PERFMON", "SYS_RESOURCE", "SYS_PTRACE", "DAC_OVERRIDE"}


class Falco(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = root({"development": {"falco": PIN, "api": API}})
        cls.app = named(cls.root, "Application")["platform-falco"]["spec"]
        cls.made = template(FLEET / "falco", {}, name=cls.app["source"]["helm"]["releaseName"], namespace="platform-falco")
        cls.settings = yaml.safe_load(named(cls.made, "ConfigMap")["falco"]["data"]["falco.yaml"])
        (cls.daemon,) = named(cls.made, "DaemonSet").values()
        cls.pod = cls.daemon["spec"]["template"]

    def test_off_unless_an_environment_asks(self):
        for security in (None, {}, {"staging": {"falco": PIN, "api": API}}, {"development": {"trivy": PIN, "api": API}}):
            self.assertNotIn("falco", yaml.safe_dump_all(root(security)))
        self.assertNotIn("trivy-operator", yaml.safe_dump_all(self.root))
        self.assertIn("falco", root({"development": {"falco": "main", "api": API}}, invalid=True))

    def test_the_chart_is_the_official_file(self):
        found = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (FLEET / "falco/charts").iterdir()}
        self.assertEqual(found, OFFICIAL)

    def test_it_reports_to_its_own_log_and_downloads_nothing(self):
        outputs = {name for name, value in self.settings.items() if name.endswith("_output") and isinstance(value, dict) and value.get("enabled")}
        self.assertEqual((outputs, self.settings["json_output"], self.settings["log_syslog"]), ({"stdout_output"}, True, False))
        self.assertEqual(self.settings["priority"], "notice")
        # The programs that download rules, or build a driver, would be more containers.
        self.assertEqual([container["name"] for container in self.pod["spec"]["containers"]], ["falco"])
        self.assertFalse(self.pod["spec"].get("initContainers"))
        self.assertEqual((self.settings["engine"]["kind"], self.settings["load_plugins"]), ("modern_ebpf", ["container"]))

    def test_an_exception_never_switches_a_rule_off(self):
        rules = yaml.safe_load(named(self.made, "ConfigMap")["falco-rules"]["data"]["platform.yaml"])
        for item in rules:
            self.assertNotIn("rule", item)
            self.assertIn("k8s.ns.name", item["condition"], "an exception must say where it applies")
            self.assertNotIn("orders", item["condition"], "a service's namespace must never be an exception")
            # The package server handles files from outside. Only the job beside it may be an exception.
            self.assertEqual(item["condition"].count("platform-packages"), item["condition"].count("k8s.ns.name = platform-packages and k8s.pod.name startswith snapshots-"))
            # The signature checker's namespace is an exception only for the checker's own pod.
            self.assertEqual(item["condition"].count("platform-signatures"), item["condition"].count("k8s.ns.name = platform-signatures and k8s.pod.name startswith policy-controller-webhook-"))

    def test_five_rights_and_not_full_control(self):
        (container,) = self.pod["spec"]["containers"]
        own = container["securityContext"]
        self.assertEqual((own["capabilities"]["drop"], set(own["capabilities"]["add"])), (["ALL"], RIGHTS))
        self.assertFalse(own.get("privileged"))
        self.assertEqual((own["allowPrivilegeEscalation"], own["readOnlyRootFilesystem"]), (False, True))
        folders = {volume["name"]: volume["hostPath"]["path"] for volume in self.pod["spec"]["volumes"] if "hostPath" in volume}
        mounted = {folders[mount["name"]]: mount.get("readOnly", False) for mount in container["volumeMounts"] if mount["name"] in folders}
        # The first is where it asks for the name of a container. It can't ask over a read-only path in the official chart.
        self.assertEqual(mounted, {"/run/containerd": False, "/proc": True, "/etc": True, "/sys/kernel": True})

    def test_it_has_no_token_and_no_role(self):
        self.assertIs(named(self.root, "ServiceAccount", "platform-falco")["falco"]["automountServiceAccountToken"], False)
        self.assertFalse([doc for doc in self.root + self.made if doc["kind"] in ("Role", "ClusterRole", "RoleBinding", "ClusterRoleBinding") and "falco" in str(doc)])

    def test_it_reaches_only_the_names(self):
        (rule,) = named(self.root, "NetworkPolicy", "platform-falco").values()
        spec = rule["spec"]
        self.assertEqual((spec["podSelector"], set(spec["policyTypes"]), spec.get("ingress")), ({}, {"Ingress", "Egress"}, None))
        self.assertEqual({port["port"] for way in spec["egress"] for port in way["ports"]}, {53})
        self.assertNotIn("ipBlock", str(spec))

    def test_the_project_allows_exactly_what_the_chart_needs(self):
        project = named(self.root, "AppProject")["platform-falco"]["spec"]
        self.assertFalse(project.get("clusterResourceWhitelist"))
        self.assertEqual({(doc["apiVersion"].rpartition("/")[0], doc["kind"]) for doc in self.made},
                         {(kind["group"], kind["kind"]) for kind in project["namespaceResourceWhitelist"]})  # fmt: skip
        self.assertEqual([place["namespace"] for place in project["destinations"]], ["platform-falco"])
        self.assertEqual((self.app["source"]["targetRevision"], self.app["source"]["path"]), (PIN, "fleet/falco"))

    def test_falco_is_allowed_and_everything_near_it_is_not(self):
        rule = named(self.root, "ValidatingAdmissionPolicy")["pods.falco.platform.thecloudgeek.io"]["spec"]
        self.assertTrue(permitted(rule, self.pod))
        token = {"name": "more", "projected": {"sources": [{"serviceAccountToken": {"path": "token"}}]}}

        def inside(pod):
            return pod["spec"]["containers"][0]

        wrong = {
            "another image": lambda pod: inside(pod).update(image="docker.io/library/busybox:1@sha256:" + "1" * 64),
            "a name that only starts the same": lambda pod: inside(pod).update(image="mirror.gcr.io/falcosecurity/falco-driver-loader:0.45.2@sha256:" + "1" * 64),
            "a tag that can move": lambda pod: inside(pod).update(image="mirror.gcr.io/falcosecurity/falco:0.45.2"),
            "a second container": lambda pod: pod["spec"]["containers"].append(deepcopy(inside(pod))),
            "a container that starts first": lambda pod: pod["spec"].update(initContainers=[deepcopy(inside(pod))]),
            "a debugging container": lambda pod: pod["spec"].update(ephemeralContainers=[{"name": "x", "image": "x"}]),
            "another identity": lambda pod: pod["spec"].update(serviceAccountName="default"),
            "full control": lambda pod: inside(pod)["securityContext"].update(privileged=True),
            "a sixth right": lambda pod: inside(pod)["securityContext"]["capabilities"]["add"].append("SYS_ADMIN"),
            "the default rights": lambda pod: inside(pod)["securityContext"]["capabilities"].pop("drop"),
            "nothing said about rights": lambda pod: inside(pod).pop("securityContext"),
            "the machine's network": lambda pod: pod["spec"].update(hostNetwork=True),
            "the machine's processes": lambda pod: pod["spec"].update(hostPID=True),
            "the whole machine's disk": lambda pod: pod["spec"]["volumes"].append({"name": "more", "hostPath": {"path": "/"}}),
            "the folder with every pod's secrets": lambda pod: pod["spec"]["volumes"].append({"name": "more", "hostPath": {"path": "/var/lib/kubelet"}}),
            "a token": lambda pod: pod["spec"]["volumes"].append(token),
        }
        for what, change in wrong.items():
            with self.subTest(what):
                bad = deepcopy(self.pod)
                change(bad)
                self.assertFalse(permitted(rule, bad))
        binding = named(self.root, "ValidatingAdmissionPolicyBinding")["pods.falco.platform.thecloudgeek.io"]["spec"]
        self.assertEqual((binding["validationActions"], binding["matchResources"]["namespaceSelector"]["matchLabels"]), (["Deny"], {"kubernetes.io/metadata.name": "platform-falco"}))


if __name__ == "__main__":
    unittest.main()
