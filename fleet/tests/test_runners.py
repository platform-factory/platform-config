"""Our own GitHub runners: off unless asked for, exact copies of the official charts, and a job that can reach no secret."""

from copy import deepcopy
import hashlib
from pathlib import Path
import unittest

from check import template
from release import permitted
import yaml

FLEET = Path(__file__).resolve().parents[1]
PIN = "a" * 40
API = "172.26.255.240/28"
# shasum -a 256 of what "helm pull" gives for each chart.
OFFICIAL = {
    "gha-runner-scale-set-controller-0.15.1.tgz": "248807b8ff55fd1a5cc7bb5250558092a162637cfb875ba041eddeeaa51cd747",
    "gha-runner-scale-set-0.15.1.tgz": "233b3c53a7c5ebe91f24ca87736f4b76caf1ae2079482a1d036da828cbe247b1",
}
PRIVATE = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16"]


def root(invalid=False, domains=("cicd", "observe"), **changes):
    prefix = "example-sharednp-"
    given = {"gitOwner": "example", "environment": "shared-nonprod", "platformProjectId": prefix + "platform", "releaseEnvironment": "shared-nonprod",
             "approvedDomains": [{"name": name, "projectId": prefix + name, "ready": True, "ownerGroup": name + "-engineering", "bindings": []} for name in domains],
             "runners": {"revision": PIN, "api": API}} | changes  # fmt: skip
    given = {key: value for key, value in given.items() if value is not None}
    return template(FLEET / "dev", given, files=[], invalid=invalid)


def named(docs, kind, namespace=None):
    return {doc["metadata"]["name"]: doc for doc in docs if doc["kind"] == kind and namespace in (None, doc["metadata"].get("namespace"))}


def runner_pod(runner_set):
    """The pod that the controller makes for one job, at the version we use (newEphemeralRunnerPod in its source)."""
    name = "shared-nonprod-abcde-runner-fghij"
    made = deepcopy(runner_set["spec"]["template"])
    made["metadata"] |= {"name": name, "namespace": "cicd"}
    (container,) = made["spec"]["containers"]
    container["env"] = [{"name": "ACTIONS_RUNNER_INPUT_JITCONFIG", "valueFrom": {"secretKeyRef": {"name": name, "key": "jitToken"}}}]
    return made


class Runners(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = root()
        cls.app = named(cls.root, "Application")["platform-runners"]["spec"]
        cls.made = template(FLEET / "runners", cls.app["source"]["helm"]["valuesObject"], files=[])
        (cls.set,) = named(cls.made, "AutoscalingRunnerSet").values()

    def test_off_unless_an_environment_asks(self):
        on = {path.name for path in (FLEET / "dev").glob("values*.yaml") if yaml.safe_load(path.read_text()).get("runners")}
        self.assertLessEqual(on, {"values-shared-nonprod.yaml", "values-shared-prod.yaml"})
        self.assertNotRegex(yaml.safe_dump_all(root(runners=None)), "runner")

    def test_a_new_cluster_waits_for_the_domain(self):
        self.assertNotRegex(yaml.safe_dump_all(root(domains=("observe",))), "runner")

    def test_the_charts_are_the_official_files(self):
        found = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (FLEET / "runners/charts").iterdir()}
        self.assertEqual(found, OFFICIAL)

    def test_exact_images(self):
        images = [c["image"] for doc in [*named(self.made, "Deployment").values(), self.set] for c in doc["spec"]["template"]["spec"]["containers"]]
        self.assertEqual(len(images), 2)
        for image in images:
            self.assertRegex(image, r"^ghcr\.io/actions/[^@:]+:[0-9.]+@sha256:[0-9a-f]{64}$")

    def test_no_rights_over_the_cluster_and_no_key_in_git(self):
        self.assertFalse(named(self.made, "ClusterRole") | named(self.made, "ClusterRoleBinding") | named(self.made, "Secret"))
        self.assertEqual({doc["metadata"].get("namespace") for doc in self.made if doc["kind"] != "CustomResourceDefinition"}, {"platform-runners", "cicd"})
        self.assertEqual(self.set["spec"]["githubConfigSecret"], "github-app")
        self.assertNotIn("PRIVATE KEY", (FLEET / "runners/values.yaml").read_text())
        for binding in named(self.made, "RoleBinding").values():
            self.assertEqual([(who["name"], who["namespace"]) for who in binding["subjects"]], [("controller", "platform-runners")])

    def test_the_project_allows_exactly_what_the_chart_needs(self):
        project = named(self.root, "AppProject")["platform-runners"]["spec"]
        kinds = {(doc["apiVersion"].rpartition("/")[0], doc["kind"]) for doc in self.made}
        crds = {("apiextensions.k8s.io", "CustomResourceDefinition")}
        self.assertEqual(kinds - crds, {(kind["group"], kind["kind"]) for kind in project["namespaceResourceWhitelist"]})
        self.assertEqual(crds, {(kind["group"], kind["kind"]) for kind in project["clusterResourceWhitelist"]})
        self.assertEqual({place["namespace"] for place in project["destinations"]}, {"platform-runners", "cicd"})

    def test_one_group_and_one_name_for_each_environment(self):
        spec = self.set["spec"]
        self.assertEqual((spec["runnerGroup"], spec["runnerScaleSetName"], spec["githubConfigUrl"]), ("shared-nonprod", "shared-nonprod", "https://github.com/example"))

    def test_one_job_fits_the_domain_and_a_second_waits(self):
        quota = named(self.root, "ResourceQuota", "cicd")["domain-budget"]["spec"]["hard"]
        (container,) = self.set["spec"]["template"]["spec"]["containers"]
        asked = container["resources"]
        self.assertEqual(asked["requests"]["memory"], quota["requests.memory"])
        self.assertEqual(asked["limits"]["cpu"], "1", "leave the other half of the machine to Loki, Mimir, Grafana and Argo CD")
        self.assertEqual((self.set["spec"]["minRunners"], self.set["spec"]["maxRunners"]), (0, 1))

    def test_the_network_reaches_no_private_address(self):
        rules = [named(self.root, "NetworkPolicy", place)[name]["spec"] for place, name in (("cicd", "allowed-runner"), ("platform-runners", "runners"))]
        for rule in rules:
            blocks = [to["ipBlock"] for way in rule["egress"] for to in way["to"] if "ipBlock" in to and to["ipBlock"]["cidr"] != API]
            self.assertEqual(blocks, [{"cidr": "0.0.0.0/0", "except": PRIVATE}])
            self.assertFalse(rule.get("ingress"))
        self.assertNotIn(API, str(rules[0]), "a job must not reach the cluster's API")
        self.assertEqual(rules[0]["podSelector"]["matchLabels"], self.set["spec"]["template"]["metadata"]["labels"])

    def test_a_job_reaches_one_place_in_the_cluster(self):
        def inside(place, name):
            return [way for way in named(self.root, "NetworkPolicy", place)[name]["spec"]["egress"] if any("ipBlock" not in to for to in way["to"])]

        (server,) = inside("cicd", "allowed-runner")
        self.assertEqual(server["to"], [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "platform-packages"}},
                                         "podSelector": {"matchLabels": {"app.kubernetes.io/name": "packages"}}}])  # fmt: skip
        self.assertEqual(sorted((port["protocol"], port["port"]) for port in server["ports"]), [("TCP", 24816), ("TCP", 24817)])
        self.assertNotIn("platform-packages", str(inside("platform-runners", "runners")), "the controller needs no packages")

    def test_a_runner_is_allowed_and_everything_near_it_is_not(self):
        rule = named(self.root, "ValidatingAdmissionPolicy")["jobs-on-runners.cicd.platform.thecloudgeek.io"]["spec"]
        good = runner_pod(self.set)
        self.assertTrue(permitted(rule, good))

        def key(pod):
            pod["spec"]["containers"][0]["env"][0]["valueFrom"]["secretKeyRef"]["name"] = "github-app"

        def key_from(pod):
            pod["spec"]["containers"][0]["envFrom"] = [{"secretRef": {"name": "github-app"}}]

        def mount(pod, **volume):
            pod["spec"]["volumes"].append({"name": "more", **volume})

        wrong = {
            "the App's key": key,
            "the App's key, all at once": key_from,
            "the App's key as a file": lambda pod: mount(pod, secret={"secretName": "github-app"}),
            "a pod with the key's name": lambda pod: (pod["metadata"].update(name="github-app"), key(pod)),
            "the App's key to fetch an image": lambda pod: pod["spec"].update(imagePullSecrets=[{"name": "github-app"}]),
            "a token for the cluster": lambda pod: mount(pod, projected={"sources": [{"serviceAccountToken": {"path": "token"}}]}),
            "a folder of the machine": lambda pod: mount(pod, hostPath={"path": "/"}),
            "another image": lambda pod: pod["spec"]["containers"][0].update(image="docker.io/library/busybox@sha256:" + "1" * 64),
            "a tag that can move": lambda pod: pod["spec"]["containers"][0].update(image="ghcr.io/actions/actions-runner:latest"),
            "a second container": lambda pod: pod["spec"]["containers"].append(deepcopy(pod["spec"]["containers"][0])),
            "a container that starts first": lambda pod: pod["spec"].update(initContainers=deepcopy(pod["spec"]["containers"])),
            "a debugging container": lambda pod: pod["spec"].update(ephemeralContainers=[{"name": "x", "image": "x"}]),
            "another identity": lambda pod: pod["spec"].update(serviceAccountName="default"),
            "its token switched on": lambda pod: pod["spec"].update(automountServiceAccountToken=True),
            "no word about its token": lambda pod: pod["spec"].pop("automountServiceAccountToken"),
        }
        for what, change in wrong.items():
            with self.subTest(what):
                bad = deepcopy(good)
                change(bad)
                self.assertFalse(permitted(rule, bad))

    def test_only_the_controllers_image_runs_beside_the_key(self):
        rule = named(self.root, "ValidatingAdmissionPolicy")["pods.runners.platform.thecloudgeek.io"]["spec"]
        (deployment,) = named(self.made, "Deployment").values()
        good = deployment["spec"]["template"]
        self.assertTrue(permitted(rule, good))
        self.assertFalse(permitted(rule, runner_pod(self.set)))

    def test_both_rules_are_switched_on(self):
        for name, place in (("jobs-on-runners.cicd", "cicd"), ("pods.runners", "platform-runners")):
            binding = named(self.root, "ValidatingAdmissionPolicyBinding")[name + ".platform.thecloudgeek.io"]["spec"]
            self.assertEqual((binding["policyName"], binding["validationActions"]), (name + ".platform.thecloudgeek.io", ["Deny"]))
            self.assertEqual(binding["matchResources"]["namespaceSelector"]["matchLabels"], {"kubernetes.io/metadata.name": place})

    def test_wrong_requests_are_refused(self):
        wrong = {
            "a branch": ({"runners": {"revision": "main", "api": API}}, "revision"),
            "a wide address range": ({"runners": {"revision": PIN, "api": "10.0.0.0/8"}}, "api"),
            "no address for the API": ({"runners": {"revision": PIN}}, "api"),
        }
        for what, (change, reason) in wrong.items():
            with self.subTest(what):
                self.assertRegex(root(invalid=True, **change), reason)


if __name__ == "__main__":
    unittest.main()
