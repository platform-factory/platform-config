"""The image scanner: off unless asked for, an exact copy of the official chart, and few rights."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import unittest

from check import template
from release import permitted
from test_runners import PRIVATE, named
import yaml

FLEET = Path(__file__).resolve().parents[1]
PIN = "c" * 40
API = "172.28.255.240/28"
# shasum -a 256 of what "helm pull" gives. The chart's own index lists the same number.
OFFICIAL = {"trivy-operator-0.39.0.tgz": "4a0ba2c97dd546fad3d4cd13ebe8139b007876a30904ad50e92b779017bd8aca"}
READ = {"get", "list", "watch"}
REPORTS = "aquasecurity.github.io"


def root(security=None, invalid=False):
    prefix = "example-dev-"
    given = {"gitOwner": "example", "environment": "development", "platformProjectId": prefix + "platform", "releaseEnvironment": "development",
             "approvedDomains": [{"name": "orders", "projectId": prefix + "orders", "ready": True, "ownerGroup": "orders-engineering", "bindings": []}]}  # fmt: skip
    if security is not None:
        given["security"] = security
    return template(FLEET / "dev", given, files=[], invalid=invalid)


def scan_pod(settings, trivy):
    """The pod that the operator makes for one scan, at the version we use (GetPodSpecForImageScan and Get in its source)."""
    image = f"{trivy['trivy.repository']}:{trivy['trivy.tag']}"
    name, _, value = settings["scanJob.podTemplateLabels"].partition("=")
    container = {"image": image, "securityContext": json.loads(settings["scanJob.podTemplateContainerSecurityContext"]),
                 "volumeMounts": [{"name": "tmp", "mountPath": "/tmp"}]}  # fmt: skip
    return {
        "metadata": {"labels": {"app.kubernetes.io/managed-by": "trivy-operator", name: value}},
        "spec": {
            "serviceAccountName": "trivy-operator", "automountServiceAccountToken": False, "restartPolicy": "Never",
            "securityContext": json.loads(settings["scanJob.podTemplatePodSecurityContext"]),
            "volumes": [{"name": "tmp", "emptyDir": {}}, {"name": "scanresult", "emptyDir": {}},
                        {"name": "configfile", "configMap": {"name": "trivy-operator-trivy-config"}}],
            "initContainers": [dict(container, name="list")], "containers": [dict(container, name="app")],
        },
    }  # fmt: skip


class Trivy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = root({"development": {"trivy": PIN, "api": API}})
        cls.app = named(cls.root, "Application")["platform-trivy"]["spec"]
        cls.made = template(FLEET / "trivy", {}, name=cls.app["source"]["helm"]["releaseName"], namespace="platform-trivy")
        settings = named(cls.made, "ConfigMap")
        cls.settings, cls.switches, cls.scanner = (settings[name]["data"] for name in ("trivy-operator", "trivy-operator-config", "trivy-operator-trivy-config"))
        (cls.deployment,) = named(cls.made, "Deployment").values()
        cls.operator = cls.deployment["spec"]["template"]
        cls.scan = scan_pod(cls.settings, cls.scanner)

    def test_off_unless_an_environment_asks(self):
        for security in (None, {}, {"staging": {"trivy": PIN, "api": API}}, {"development": {"api": API}}):
            self.assertNotIn("trivy", yaml.safe_dump_all(root(security)))

    def test_the_chart_is_the_official_file(self):
        found = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (FLEET / "trivy/charts").iterdir()}
        self.assertEqual(found, OFFICIAL)

    def test_only_known_flaws_in_images(self):
        on = {name for name, value in self.switches.items() if value == "true"}
        self.assertEqual(on, {
            "OPERATOR_VULNERABILITY_SCANNER_ENABLED", "OPERATOR_METRICS_FINDINGS_ENABLED",
            # These two only leave out older versions. The second belongs to a check that is off.
            "OPERATOR_VULNERABILITY_SCANNER_SCAN_ONLY_CURRENT_REVISIONS", "OPERATOR_CONFIG_AUDIT_SCANNER_SCAN_ONLY_CURRENT_REVISIONS",
        })  # fmt: skip
        self.assertEqual((self.scanner["trivy.severity"], self.scanner["trivy.ignoreUnfixed"]), ("HIGH,CRITICAL", "true"))
        self.assertEqual((self.switches["OPERATOR_CONCURRENT_SCAN_JOBS_LIMIT"], self.switches["OPERATOR_SCANNER_REPORT_TTL"]), ("1", "24h"))
        self.assertFalse(named(self.made, "ClusterComplianceReport"))

    def test_scans_side_by_side_do_not_lock_each_other_out(self):
        # A pod's containers are scanned at the same time, in one pod that shares a folder.
        self.assertEqual(yaml.safe_load(self.scanner["trivy.configFile"]), {"cache": {"backend": "memory"}})

    def test_a_changed_setting_restarts_the_operator(self):
        settings = json.dumps([self.settings, self.switches, self.scanner], sort_keys=True)
        found = self.operator["metadata"]["annotations"]["platform.thecloudgeek.io/settings"]
        self.assertEqual(found, hashlib.sha256(settings.encode()).hexdigest()[:12], "put the second one in fleet/trivy/values.yaml")

    def test_a_scan_gives_way_to_everything_else(self):
        # At -10 and above, a scan without room would start a machine.
        priority = named(self.root, "PriorityClass")[self.settings["scanJob.podPriorityClassName"]]
        self.assertLess(priority["value"], -10)
        self.assertFalse(priority.get("globalDefault", False))

    def test_it_never_needs_a_right_that_it_does_not_have(self):
        # Each of these makes it read Secrets or start scans outside its own namespace.
        self.assertEqual(self.switches["OPERATOR_ACCESS_GLOBAL_SECRETS_SERVICE_ACCOUNTS"], "false")
        self.assertEqual(self.switches.get("OPERATOR_SCAN_SECRET_TTL", ""), "")
        self.assertEqual(self.settings["vulnerabilityReports.scanJobsInSameNamespace"], "false")
        self.assertNotEqual(self.settings.get("scanJob.automountServiceAccountToken"), "true")
        env = {item["name"]: item.get("value") for item in self.operator["spec"]["containers"][0]["env"]}
        kinds = {"pod": "pods", "replicaset": "replicasets", "statefulset": "statefulsets", "daemonset": "daemonsets", "cronjob": "cronjobs", "job": "jobs"}
        role = named(self.root, "ClusterRole")["platform-trivy"]
        readable = {resource for rule in role["rules"] for resource in rule["resources"]}
        self.assertLessEqual({kinds[kind] for kind in env["OPERATOR_TARGET_WORKLOADS"].split(",")}, readable)
        self.assertEqual((env["OPERATOR_SERVICE_ACCOUNT"], env["OPERATOR_NAMESPACE"]), ("trivy-operator", "platform-trivy"))

    def test_in_the_whole_cluster_it_only_looks_and_reports(self):
        role = named(self.root, "ClusterRole")["platform-trivy"]
        for rule in role["rules"]:
            if rule["resources"] == ["vulnerabilityreports"]:
                self.assertEqual(rule["apiGroups"], [REPORTS])
                continue
            self.assertEqual(set(rule["verbs"]), READ, rule)
            self.assertFalse(set(rule["resources"]) & {"secrets", "configmaps", "serviceaccounts", "nodes", "pods/log", "*"}, rule)
        self.assertNotIn("*", str(role["rules"]))

    def test_it_starts_scans_only_in_its_own_namespace(self):
        writers = [doc for doc in self.root if doc["kind"] in ("Role", "ClusterRole") and "platform-trivy" in str(doc["metadata"])
                   and any("jobs" in rule["resources"] and "create" in rule["verbs"] for rule in doc["rules"])]  # fmt: skip
        self.assertEqual([(doc["kind"], doc["metadata"]["namespace"]) for doc in writers], [("Role", "platform-trivy")])
        (role,) = named(self.root, "Role", "platform-trivy").values()
        for rule in role["rules"]:
            if "secrets" in rule["resources"] and rule["verbs"] != ["create"]:
                self.assertEqual(rule["verbs"], ["get"])
                self.assertTrue(rule["resourceNames"])
        for kind in ("RoleBinding", "ClusterRoleBinding"):
            for binding in [doc for doc in self.root if doc["kind"] == kind and "trivy" in str(doc["metadata"])]:
                self.assertEqual(binding["subjects"], [{"kind": "ServiceAccount", "name": "trivy-operator", "namespace": "platform-trivy"}])

    def test_the_project_allows_exactly_what_the_chart_needs(self):
        project = named(self.root, "AppProject")["platform-trivy"]["spec"]
        roles = named(self.made, "ClusterRole")
        for role in roles.values():  # They let people who may view the cluster read the reports.
            for rule in role["rules"]:
                self.assertEqual((rule["apiGroups"], set(rule["verbs"])), ([REPORTS], READ))
        self.assertEqual({(kind["kind"], kind.get("name")) for kind in project["clusterResourceWhitelist"]},
                         {("CustomResourceDefinition", None)} | {("ClusterRole", name) for name in roles})  # fmt: skip
        inside = {(doc["apiVersion"].rpartition("/")[0], doc["kind"]) for doc in self.made if doc["kind"] != "ClusterRole"}
        self.assertEqual(inside, {(kind["group"], kind["kind"]) for kind in project["namespaceResourceWhitelist"]})
        self.assertEqual([place["namespace"] for place in project["destinations"]], ["platform-trivy"])
        self.assertEqual((self.app["source"]["targetRevision"], self.app["source"]["path"]), (PIN, "fleet/trivy"))

    def test_our_pods_are_allowed_and_everything_near_them_is_not(self):
        rule = named(self.root, "ValidatingAdmissionPolicy")["pods.trivy.platform.thecloudgeek.io"]["spec"]
        token = {"name": "more", "projected": {"sources": [{"serviceAccountToken": {"path": "token"}}]}}
        running = deepcopy(self.operator)  # Kubernetes adds the token before the rule looks.
        running["spec"]["volumes"].append(token)
        for good in (self.operator, running, self.scan):
            self.assertTrue(permitted(rule, good))
        other = "docker.io/library/busybox:1@sha256:" + "1" * 64
        operator_image = self.operator["spec"]["containers"][0]["image"]
        wrong = {
            "another image": (self.operator, lambda pod: pod["spec"]["containers"][0].update(image=other)),
            "a scan with another image": (self.scan, lambda pod: pod["spec"]["containers"][0].update(image=other)),
            "a scan with another image that starts first": (self.scan, lambda pod: pod["spec"]["initContainers"][0].update(image=other)),
            "the operator's program in a scan": (self.scan, lambda pod: pod["spec"]["containers"][0].update(image=operator_image)),
            "a scan that calls itself something else": (self.scan, lambda pod: pod["metadata"].update(labels={})),
            "a tag that can move": (self.scan, lambda pod: pod["spec"]["containers"][0].update(image="mirror.gcr.io/aquasec/trivy:latest")),
            "a debugging container": (self.operator, lambda pod: pod["spec"].update(ephemeralContainers=[{"name": "x", "image": "x"}])),
            "another identity": (self.operator, lambda pod: pod["spec"].update(serviceAccountName="default")),
            "a scan with a token": (self.scan, lambda pod: pod["spec"]["volumes"].append(token)),
            "a scan with its token switched on": (self.scan, lambda pod: pod["spec"].update(automountServiceAccountToken=True)),
            "a scan that says nothing about its token": (self.scan, lambda pod: pod["spec"].pop("automountServiceAccountToken")),
            "a scan with other settings": (self.scan, lambda pod: pod["spec"]["volumes"].append({"name": "more", "configMap": {"name": "x"}})),
            "a scan with a Secret": (self.scan, lambda pod: pod["spec"]["volumes"].append({"name": "more", "secret": {"secretName": "x"}})),
            "a folder of the machine": (self.scan, lambda pod: pod["spec"]["volumes"].append({"name": "more", "hostPath": {"path": "/"}})),
            "a folder of the machine in the operator": (self.operator, lambda pod: pod["spec"]["volumes"].append({"name": "more", "hostPath": {"path": "/"}})),
            "a Secret in the operator": (self.operator, lambda pod: pod["spec"]["volumes"].append({"name": "more", "secret": {"secretName": "x"}})),
        }
        for what, (good, change) in wrong.items():
            with self.subTest(what):
                bad = deepcopy(good)
                change(bad)
                self.assertFalse(permitted(rule, bad))
        binding = named(self.root, "ValidatingAdmissionPolicyBinding")["pods.trivy.platform.thecloudgeek.io"]["spec"]
        self.assertEqual((binding["validationActions"], binding["matchResources"]["namespaceSelector"]["matchLabels"]), (["Deny"], {"kubernetes.io/metadata.name": "platform-trivy"}))

    def test_both_kinds_of_pod_meet_the_strictest_level(self):
        self.assertEqual(named(self.root, "Namespace")["platform-trivy"]["metadata"]["labels"]["pod-security.kubernetes.io/enforce"], "restricted")
        for pod in (self.operator["spec"], self.scan["spec"]):
            self.assertTrue(pod["securityContext"]["runAsNonRoot"] and pod["securityContext"]["runAsUser"])
            self.assertEqual(pod["securityContext"]["seccompProfile"], {"type": "RuntimeDefault"})
            for container in pod.get("initContainers", []) + pod["containers"]:
                own = container["securityContext"]
                self.assertEqual((own["allowPrivilegeEscalation"], own["capabilities"], own["readOnlyRootFilesystem"]), (False, {"drop": ["ALL"]}, True))

    def test_the_operator_reaches_the_cluster_and_a_scan_reaches_the_registries(self):
        rules = named(self.root, "NetworkPolicy", "platform-trivy")
        self.assertEqual((rules["deny-by-default"]["spec"]["podSelector"], set(rules["deny-by-default"]["spec"]["policyTypes"])), ({}, {"Ingress", "Egress"}))
        operator, scan = rules["operator"]["spec"], rules["scan"]["spec"]

        def blocks(rule):
            return [to["ipBlock"] for way in rule["egress"] for to in way["to"] if "ipBlock" in to]

        self.assertEqual(blocks(operator), [{"cidr": API}])
        self.assertEqual(blocks(scan), [{"cidr": "169.254.169.254/32"}, {"cidr": "0.0.0.0/0", "except": PRIVATE}])
        self.assertFalse(scan.get("ingress"))
        (way,) = operator["ingress"]
        self.assertEqual(way["from"], [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "gmp-system"}},
                                        "podSelector": {"matchLabels": {"app.kubernetes.io/name": "collector"}}}])  # fmt: skip
        for rule, pod in ((operator, self.operator), (scan, self.scan)):
            self.assertLessEqual(rule["podSelector"]["matchLabels"].items(), pod["metadata"]["labels"].items())
        ports = {port["name"]: port["containerPort"] for port in self.operator["spec"]["containers"][0]["ports"]}
        (source,) = named(self.made, "PodMonitoring").values()
        (endpoint,) = source["spec"]["endpoints"]
        self.assertEqual([port["port"] for port in way["ports"]], [ports[endpoint["port"]]])

    def test_wrong_requests_are_refused(self):
        wrong = {
            "a branch": ({"trivy": "main", "api": API}, "trivy"),
            "a wide address range": ({"trivy": PIN, "api": "10.0.0.0/8"}, "api"),
            "no address for the API": ({"trivy": PIN}, "api"),
            "a tool that is not there": ({"trivvy": PIN, "api": API}, "trivvy"),
        }
        for what, (security, reason) in wrong.items():
            with self.subTest(what):
                self.assertRegex(root({"development": security}, invalid=True), reason)


if __name__ == "__main__":
    unittest.main()
