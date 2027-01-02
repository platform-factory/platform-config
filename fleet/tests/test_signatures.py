"""The signature checker, a trial: development only, it only reports, and it never writes into a workload."""

from copy import deepcopy
import hashlib
from pathlib import Path
import unittest

from check import template
from release import permitted
from test_runners import PRIVATE, named
from test_trivy import API, PIN, root
import yaml

FLEET = Path(__file__).resolve().parents[1]
# shasum -a 256 of what "helm pull" gives. The chart's own index lists the same number.
OFFICIAL = {"policy-controller-0.10.5.tgz": "d1c243d566ef11c7e206cc9f6a1187f9e4291325d011d8fc432f50632296336c"}
# The official chart's own settings for "only report". Our templates must come out the same.
REPORT_ONLY = {
    "webhook": {"failurePolicy": "Ignore", "configData": {"no-match-policy": "warn"}},
    "cosign": {"webhookTimeoutSeconds": {"mutating": 3, "validating": 5}},
}
# What the official chart makes and we leave out: a rule that lands in the wrong namespace, a cleanup job
# whose image can change, and a Service for numbers that nothing reads.
LEFT_OUT = {
    ("PodDisruptionBudget", "policy-controller-webhook"), ("Service", "policy-controller-webhook-metrics"), ("Job", "leases-cleanup"),
    ("Role", "policy-controller-cleanup"), ("RoleBinding", "policy-controller-cleanup"), ("ServiceAccount", "policy-controller-webhook-cleanup"),
}  # fmt: skip
ME = {"kind": "ServiceAccount", "name": "policy-controller-webhook", "namespace": "platform-signatures"}
WATCH, REWRITE = "policy.sigstore.dev/include", "policy.sigstore.dev/rewrite-tags"
# The checker puts this line first in every entry. Git has it too, so that Argo CD never takes it out again.
ITS_OWN = {"key": "webhooks.knative.dev/exclude", "operator": "DoesNotExist"}


def keys(docs):
    return {(doc["kind"], doc["metadata"]["name"]) for doc in docs}


def rights(role):
    """Each single thing a role allows, as (group, resource, name or *, verb)."""
    return {(group, resource, name, verb) for rule in role["rules"] for group in rule["apiGroups"] for resource in rule["resources"]
            for name in rule.get("resourceNames", ["*"]) for verb in rule["verbs"]}  # fmt: skip


def asks_about(selector, labels):
    """Whether an entry with this namespaceSelector asks about a namespace with these labels."""
    tests = {"In": lambda rule: labels.get(rule["key"]) in rule["values"], "DoesNotExist": lambda rule: rule["key"] not in labels}
    return all(tests[rule["operator"]](rule) for rule in selector["matchExpressions"])


class Signatures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = root({"development": {"signatures": PIN, "api": API}})
        cls.app = named(cls.root, "Application")["platform-signatures"]["spec"]
        helm = cls.app["source"]["helm"]
        cls.given = helm["valuesObject"]
        cls.made = template(FLEET / "signatures", cls.given, name=helm["releaseName"], namespace="platform-signatures")
        cls.official = template(FLEET / "signatures/official" / next(iter(OFFICIAL)), REPORT_ONLY, name=helm["releaseName"], namespace="platform-signatures")
        cls.settings = yaml.safe_load((FLEET / "signatures/values.yaml").read_text())
        (cls.deployment,) = named(cls.made, "Deployment").values()
        cls.pod = cls.deployment["spec"]["template"]
        cls.asks = {kind: named(cls.made, kind + "WebhookConfiguration")["policy.sigstore.dev"]["webhooks"][0] for kind in ("Mutating", "Validating")}

    def test_off_unless_development_asks(self):
        for security in (None, {}, {"staging": {"signatures": PIN, "api": API}}, {"development": {"trivy": PIN, "api": API}}):
            made = yaml.safe_dump_all(root(security))
            self.assertNotIn("signatures", made)
            self.assertNotIn("sigstore", made)
        self.assertIn("signatures", root({"development": {"signatures": "main", "api": API}}, invalid=True))

    def test_no_other_environment_may_have_it(self):
        # Its grant in platform-access names development's cluster, and nobody decided what it does elsewhere.
        text = (FLEET / "dev/templates/signatures.yaml").read_text()
        self.assertIn('{{- if ne $.Values.environment "development" }}{{ fail', text)
        live = yaml.safe_load((FLEET / "dev/values.yaml").read_text())["security"]
        self.assertLessEqual({name for name, tools in live.items() if "signatures" in tools}, {"development"})

    def test_the_chart_to_compare_with_is_the_official_file(self):
        found = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (FLEET / "signatures/official").iterdir()}
        self.assertEqual(found, OFFICIAL)
        # Helm must not load it as a part of our chart.
        self.assertIn("official/", (FLEET / "signatures/.helmignore").read_text().split())

    def test_we_make_what_the_official_chart_makes_and_say_what_we_leave_out(self):
        ours = keys(self.made) | {key for key in keys(self.root) if key in keys(self.official)}
        self.assertEqual(keys(self.official) - ours, LEFT_OUT)
        self.assertEqual(ours - keys(self.official), {("ClusterImagePolicy", service + "-built-by-our-workflow") for service in self.settings["services"]})
        theirs = named(self.official, "CustomResourceDefinition")
        self.assertEqual(named(self.made, "CustomResourceDefinition"), theirs)
        self.assertEqual(len(theirs), 2)
        self.assertEqual(named(self.made, "Service")["webhook"]["spec"], named(self.official, "Service")["webhook"]["spec"])
        for name, settings in named(self.official, "ConfigMap").items():
            # The official "_example" entries are comments that nothing reads.
            expected = {key: value for key, value in settings.get("data", {}).items() if key != "_example"}
            self.assertEqual(named(self.made, "ConfigMap")[name].get("data", {}), expected, name)
        self.assertNotIn("data", named(self.made, "Secret")["webhook-certs"])

    def test_the_pod_is_the_official_one_with_two_lines_for_pod_security(self):
        (theirs,) = named(self.official, "Deployment").values()
        expected = deepcopy(theirs["spec"]["template"]["spec"])
        for empty_or_for_many_copies in ("nodeSelector", "tolerations", "affinity"):
            expected.pop(empty_or_for_many_copies)
        expected["securityContext"] = {"runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"}}
        self.assertEqual(self.pod["spec"], expected)
        self.assertEqual(self.deployment["spec"]["selector"], theirs["spec"]["selector"])
        self.assertEqual(self.deployment["spec"]["replicas"], 1)
        self.assertRegex(self.settings["image"], "^ghcr[.]io/sigstore/policy-controller/policy-controller@sha256:[0-9a-f]{64}$")

    def test_the_entries_are_the_official_ones_except_who_the_changing_one_asks_about(self):
        for kind in ("Mutating", "Validating"):
            theirs, ours = (named(docs, kind + "WebhookConfiguration") for docs in (self.official, self.made))
            self.assertEqual(ours.keys(), theirs.keys())
            for name in ours:
                (expected,), (found,) = deepcopy(theirs[name]["webhooks"]), deepcopy(ours[name]["webhooks"])
                if name == "policy.sigstore.dev":
                    self.assertEqual(expected.pop("namespaceSelector"), {"matchExpressions": [{"key": WATCH, "operator": "In", "values": ["true"]}]})
                    label = REWRITE if kind == "Mutating" else WATCH
                    self.assertEqual(found.pop("namespaceSelector"), {"matchExpressions": [ITS_OWN, {"key": label, "operator": "In", "values": ["true"]}]})
                self.assertEqual(found, expected, name)

    def test_it_never_writes_a_digest_into_a_workload(self):
        # Kubernetes asks the entry that changes a workload before the cluster's own rule looks. If that entry
        # saw a domain's namespace, an image named by a tag alone would get its digest there and pass the rule.
        changing, looking = self.asks["Mutating"]["namespaceSelector"], self.asks["Validating"]["namespaceSelector"]
        spaces = named(self.root, "Namespace")
        self.assertEqual(spaces["orders"]["metadata"]["labels"][WATCH], "true")
        for name, space in spaces.items():
            labels = space["metadata"]["labels"]
            self.assertFalse(asks_about(changing, labels), name)
            self.assertEqual(asks_about(looking, labels), name == "orders", name)
        self.assertTrue(asks_about(changing, {REWRITE: "true"}), "the test must be able to tell the difference")
        for chart in ("dev", "service", "signatures"):
            for path in (FLEET / chart).rglob("*.yaml"):
                if path.name != "checker.yaml":
                    self.assertNotIn(REWRITE, path.read_text(), f"{path} must not give a namespace that label")

    def test_it_only_reports(self):
        # Each of these four, with another value, makes the checker refuse a workload.
        for kind, limit in (("Mutating", 3), ("Validating", 5)):
            self.assertEqual((self.asks[kind]["failurePolicy"], self.asks[kind]["timeoutSeconds"]), ("Ignore", limit))
        self.assertEqual(named(self.made, "ConfigMap")["config-policy-controller"]["data"], {"no-match-policy": "warn"})
        policies = named(self.made, "ClusterImagePolicy")
        self.assertTrue(policies)
        for policy in policies.values():
            self.assertEqual(policy["spec"]["mode"], "warn")

    def test_a_policy_names_the_workflow_each_commit_and_the_repository(self):
        commits = self.settings["workflows"]["commits"]
        for service, source in self.settings["services"].items():
            spec = named(self.made, "ClusterImagePolicy")[service + "-built-by-our-workflow"]["spec"]
            self.assertEqual(spec["images"], [{"glob": f"{self.given['registry']}/{service}@*"}])
            # This record format allows one signer in each authority, so each commit has its own.
            self.assertEqual(len(spec["authorities"]), len(commits))
            for commit, authority in zip(commits, spec["authorities"]):
                (signer,) = authority["keyless"]["identities"]
                workflow = f"https://github.com/example/{self.settings['workflows']['repository']}/.github/workflows/{source['workflow']}"
                self.assertEqual(signer, {"issuer": "https://token.actions.githubusercontent.com", "subject": f"{workflow}@{commit}"})
                self.assertEqual((authority["signatureFormat"], authority["ctlog"]["url"]), ("bundle", "https://rekor.sigstore.dev"))
                (record,) = authority["attestations"]
                self.assertEqual((record["predicateType"], record["policy"]["type"]), ("https://slsa.dev/provenance/v1", "cue"))
                for line in (f'repository: "https://github.com/example/{service}"', 'ref:        "refs/heads/main"',
                             f'repository_id:      "{source["repositoryId"]}"', 'runner_environment: "github-hosted"'):  # fmt: skip
                    self.assertIn(line, record["policy"]["data"])

    def test_it_has_the_official_rights_without_two(self):
        ours, theirs = (rights(named(docs, "ClusterRole")["policy-controller-webhook"]) for docs in (self.root, self.official))
        any_kind = ("apiextensions.k8s.io", "customresourcedefinitions", "*", "update")
        # A right for one name is still there if we have it for every name.
        lost = {right for right in theirs - ours if right[:2] + ("*", right[3]) not in ours}
        self.assertEqual(lost, {("", "secrets", "*", "get"), any_kind})
        # In return, it may change the definitions of its own two kinds, by name.
        self.assertEqual(ours - theirs, {any_kind[:2] + (name, "update") for name in named(self.made, "CustomResourceDefinition")} - theirs)
        self.assertFalse({right for right in ours if right[1] in ("secrets", "configmaps", "pods", "*") or "*" in right[3]})
        inside = {kind: named(docs, "Role", "platform-signatures")["policy-controller-webhook"] for kind, docs in (("ours", self.root), ("theirs", self.official))}
        self.assertEqual(rights(inside["ours"]), rights(inside["theirs"]))
        for kind in ("RoleBinding", "ClusterRoleBinding"):
            for binding in [doc for doc in self.root if doc["kind"] == kind and "policy-controller" in str(doc["metadata"])]:
                self.assertEqual(binding["subjects"], [ME])
        account = named(self.root, "ServiceAccount", "platform-signatures")
        self.assertEqual(list(account), [ME["name"]], "the grant in platform-access names this account")

    def test_the_project_allows_exactly_what_the_chart_needs(self):
        project = named(self.root, "AppProject")["platform-signatures"]["spec"]
        kinds = {(doc["apiVersion"].rpartition("/")[0], doc["kind"]): "namespace" in doc["metadata"] for doc in self.made}
        self.assertEqual({(kind["group"], kind["kind"]) for kind in project["clusterResourceWhitelist"]}, {kind for kind, inside in kinds.items() if not inside})
        self.assertEqual({(kind["group"], kind["kind"]) for kind in project["namespaceResourceWhitelist"]}, {kind for kind, inside in kinds.items() if inside})
        self.assertFalse({kind for _, kind in kinds} & {"Role", "ClusterRole", "RoleBinding", "ClusterRoleBinding", "ServiceAccount", "Namespace"})
        self.assertEqual([place["namespace"] for place in project["destinations"]], ["platform-signatures"])
        self.assertEqual((self.app["source"]["targetRevision"], self.app["source"]["path"]), (PIN, "fleet/signatures"))
        self.assertEqual({doc["metadata"]["namespace"] for doc in self.made if "namespace" in doc["metadata"]}, {"platform-signatures"})

    def test_the_checker_is_allowed_and_everything_near_it_is_not(self):
        rule = named(self.root, "ValidatingAdmissionPolicy")["pods.signatures.platform.thecloudgeek.io"]["spec"]
        token = {"name": "more", "projected": {"sources": [{"serviceAccountToken": {"path": "token"}}]}}
        running = deepcopy(self.pod)  # Kubernetes adds the token before the rule looks.
        running["spec"]["volumes"].append(token)
        for good in (self.pod, running):
            self.assertTrue(permitted(rule, good))

        def inside(pod):
            return pod["spec"]["containers"][0]

        wrong = {
            "another image": lambda pod: inside(pod).update(image="docker.io/library/busybox:1@sha256:" + "1" * 64),
            "a name that only starts the same": lambda pod: inside(pod).update(image="ghcr.io/sigstore/policy-controller/policy-controller-other@sha256:" + "1" * 64),
            "a tag that can move": lambda pod: inside(pod).update(image="ghcr.io/sigstore/policy-controller/policy-controller:v0.13.1"),
            "a second container": lambda pod: pod["spec"]["containers"].append(deepcopy(inside(pod))),
            "a container that starts first": lambda pod: pod["spec"].update(initContainers=[deepcopy(inside(pod))]),
            "a debugging container": lambda pod: pod["spec"].update(ephemeralContainers=[{"name": "x", "image": "x"}]),
            "another identity": lambda pod: pod["spec"].update(serviceAccountName="default"),
            "a Secret": lambda pod: pod["spec"]["volumes"].append({"name": "more", "secret": {"secretName": "webhook-certs"}}),
            "a folder of the machine": lambda pod: pod["spec"]["volumes"].append({"name": "more", "hostPath": {"path": "/"}}),
        }
        for what, change in wrong.items():
            with self.subTest(what):
                bad = deepcopy(self.pod)
                change(bad)
                self.assertFalse(permitted(rule, bad))
        binding = named(self.root, "ValidatingAdmissionPolicyBinding")["pods.signatures.platform.thecloudgeek.io"]["spec"]
        self.assertEqual((binding["validationActions"], binding["matchResources"]["namespaceSelector"]["matchLabels"]), (["Deny"], {"kubernetes.io/metadata.name": "platform-signatures"}))

    def test_the_pod_meets_the_strictest_level(self):
        self.assertEqual(named(self.root, "Namespace")["platform-signatures"]["metadata"]["labels"]["pod-security.kubernetes.io/enforce"], "restricted")
        pod = self.pod["spec"]
        self.assertEqual(pod["securityContext"], {"runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"}})
        for container in pod["containers"]:
            own = container["securityContext"]
            self.assertEqual((own["allowPrivilegeEscalation"], own["capabilities"], own["readOnlyRootFilesystem"]), (False, {"drop": ["ALL"]}, True))
            self.assertTrue(own["runAsUser"])

    def test_only_the_api_reaches_it_and_it_reaches_the_api_and_the_registry(self):
        rules = named(self.root, "NetworkPolicy", "platform-signatures")
        self.assertEqual((rules["deny-by-default"]["spec"]["podSelector"], set(rules["deny-by-default"]["spec"]["policyTypes"])), ({}, {"Ingress", "Egress"}))
        checker = rules["checker"]["spec"]
        self.assertLessEqual(checker["podSelector"]["matchLabels"].items(), self.pod["metadata"]["labels"].items())
        # The cluster's API asks through Google's relay pod. With any other source here, the API's questions
        # never arrive, every workload goes through unchecked, and nothing says so.
        (way,) = checker["ingress"]
        self.assertEqual(way["from"], [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
                                        "podSelector": {"matchLabels": {"k8s-app": "konnectivity-agent"}}}])  # fmt: skip
        ports = {port["name"]: port["containerPort"] for port in self.pod["spec"]["containers"][0]["ports"]}
        self.assertEqual([port["port"] for port in way["ports"]], [ports["https"]])
        self.assertEqual(named(self.made, "Service")["webhook"]["spec"]["ports"][0]["targetPort"], "https")
        blocks = [to["ipBlock"] for way in checker["egress"] for to in way["to"] if "ipBlock" in to]
        self.assertEqual(blocks, [{"cidr": API}, {"cidr": "169.254.169.254/32"}, {"cidr": "0.0.0.0/0", "except": PRIVATE}])

    def test_a_workload_is_never_asked_about_in_the_checkers_own_namespace(self):
        # Otherwise a checker that is down could hold up its own restart.
        labels = named(self.root, "Namespace")["platform-signatures"]["metadata"]["labels"]
        for kind in ("Mutating", "Validating"):
            self.assertFalse(asks_about(self.asks[kind]["namespaceSelector"], labels))


if __name__ == "__main__":
    unittest.main()
