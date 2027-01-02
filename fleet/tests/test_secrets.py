"""A service's own locked secret: who may have one, what its folder may hold, and what the controller may reach.

Each test starts from something that works and then breaks one thing."""

from copy import deepcopy
from pathlib import Path
import re
import unittest

from check import RELEASE, render_file, select, template
from release import marked, permitted
from test_allowances import REGISTRY, named, registered, root, rule
import yaml

FLEET = Path(__file__).resolve().parents[1]
REVISION = "c" * 40
API = "172.20.0.0/28"
ON = {"development": {"api": API, "sealedSecrets": REVISION, "secrets": ["orders/shop"]}}


def cluster(allowances={}, security=ON, **more):
    return root(allowances=allowances, security=security, **more)


def listed(*services, **more):
    """The same, with other services in the list."""
    return cluster(security={"development": ON["development"] | {"secrets": list(services)}}, **more)


def pod(name="shop"):
    """What the workload chart in platform-blueprints makes for "secret: true"."""
    return {
        "serviceAccountName": name, "automountServiceAccountToken": False,
        "containers": [{"name": "api", "image": f"{REGISTRY}/{name.split('--')[0]}{RELEASE}",
                        "volumeMounts": [{"name": name + "-app", "mountPath": "/var/run/pf-app", "readOnly": True}]}],
        "volumes": [{"name": name + "-app", "secret": {"secretName": name + "-app", "defaultMode": 292}}],
    }  # fmt: skip


def deployment(name="shop", namespace="orders"):
    return {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": name, "namespace": namespace},
            "spec": {"replicas": 2, "template": {"metadata": {"labels": {"app.kubernetes.io/name": name}}, "spec": pod(name)}}}  # fmt: skip


def job(name="shop"):
    spec = pod(name) | {"restartPolicy": "Never"}
    spec["containers"][0]["image"] = f"{REGISTRY}/{name.split('--')[0]}@sha256:" + "1" * 64
    return {"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": name, "namespace": "orders"},
            "spec": {"backoffLimit": 0, "activeDeadlineSeconds": 60, "template": {"metadata": {"labels": {"app.kubernetes.io/name": name}}, "spec": spec}}}  # fmt: skip


def locked(name="shop", app=None):
    """What kubeseal writes, with the mark that Argo CD adds."""
    whole = {"apiVersion": "bitnami.com/v1alpha1", "kind": "SealedSecret", "metadata": {"name": name + "-app", "namespace": "orders"},
             "spec": {"encryptedData": {"KEY": "AgB"}, "template": {"metadata": {"name": name + "-app", "namespace": "orders"}}}}  # fmt: skip
    return marked(whole, app or "orders-" + name)


class Pods(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = cluster()

    def allowed(self, change=lambda pod: None, name="shop"):
        whole = deployment(name)
        change(whole["spec"]["template"]["spec"])
        return permitted(rule(self.root, "deployments", "orders"), marked(whole))

    def test_a_workload_may_mount_its_own_secret(self):
        self.assertTrue(self.allowed())
        self.assertTrue(self.allowed(name="shop--worker"))
        self.assertTrue(permitted(rule(self.root, "jobs", "orders"), marked(job())))

    def test_the_allowance_can_come_first(self):
        """The platform allows it before the service uses it, so every release without one must keep working."""
        for name in ("shop", "other"):
            self.assertTrue(self.allowed(lambda pod: (pod.pop("volumes"), pod["containers"][0].pop("volumeMounts")), name))

    def test_everything_else_is_refused(self):
        def volume(**source):
            return lambda pod: pod["volumes"][0].update(source)

        def mount(**change):
            return lambda pod: pod["containers"][0]["volumeMounts"][0].update(change)

        changes = {
            "another service's secret": volume(secret={"secretName": "other-app", "defaultMode": 292}),
            "another workload's secret": volume(secret={"secretName": "shop--worker-app", "defaultMode": 292}),
            "one that may be missing": volume(secret={"secretName": "shop-app", "defaultMode": 292, "optional": True}),
            "a machine folder": lambda pod: pod.update(volumes=[{"name": "shop-app", "hostPath": {"path": "/"}}]),
            "a token": lambda pod: pod.update(automountServiceAccountToken=True),
            "a second volume": lambda pod: pod["volumes"].append({"name": "x", "emptyDir": {}}),
            "another place": mount(mountPath="/etc"),
            "one it may write to": mount(readOnly=False),
            "a part of the volume": mount(subPath="x"),
            "an environment variable": lambda pod: pod["containers"][0].update(env=[{"name": "A", "valueFrom": {"secretKeyRef": {"name": "shop-app", "key": "KEY"}}}]),
            "all keys as variables": lambda pod: pod["containers"][0].update(envFrom=[{"secretRef": {"name": "shop-app"}}]),
            "a first container": lambda pod: pod.update(initContainers=[{"name": "x"}]),
            "a pull secret": lambda pod: pod.update(imagePullSecrets=[{"name": "shop-app"}]),
        }
        for what, change in changes.items():
            with self.subTest(what):
                self.assertFalse(self.allowed(change))

    def test_no_secret_without_an_allowance(self):
        for name in ("other", "shop-copy"):
            self.assertFalse(self.allowed(name=name), name)
        elsewhere = deployment(namespace="records")
        self.assertFalse(permitted(rule(self.root, "deployments"), marked(elsewhere)), "another domain")

    def test_no_other_kind_can_make_a_pod(self):
        policy, controller = rule(self.root, "pods", "orders"), "system:serviceaccount:kube-system:replicaset-controller"
        owner = {"apiVersion": "apps/v1", "kind": "ReplicaSet", "name": "shop-1", "controller": True}
        made = {"metadata": {"labels": {"app.kubernetes.io/name": "shop"}, "ownerReferences": [owner]}, "spec": pod()}
        self.assertTrue(permitted(policy, made, controller))
        self.assertFalse(permitted(policy, made, "reviewer"))
        other = deepcopy(made)
        other["spec"]["volumes"][0]["secret"]["secretName"] = "other-app"
        self.assertFalse(permitted(policy, other, controller))


class Locked(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rule = rule(cluster(), "sealedsecrets", "orders")

    def test_a_workload_brings_its_own(self):
        self.assertTrue(permitted(self.rule, locked()))
        self.assertTrue(permitted(self.rule, locked("shop--worker")))

    def test_nobody_else_does(self):
        whole = locked()
        del whole["metadata"]["annotations"]
        for what, given in (
            ("a person", whole),
            ("another service", locked(app="orders-other")),
            ("another workload of the service", locked(app="orders-shop--worker")),
            ("a service without an allowance", locked("other")),
            ("a name that starts the same", locked("shop-copy")),
        ):
            with self.subTest(what):
                self.assertFalse(permitted(self.rule, given))

    def test_only_a_plain_secret_comes_out(self):
        """Kubernetes writes an account's token into a Secret of the right type, so a template must not choose it."""
        token = {"type": "kubernetes.io/service-account-token", "metadata": {"annotations": {"kubernetes.io/service-account.name": "other"}}}
        for what, change in (
            ("a token for another account", token),
            ("another type", {"type": "kubernetes.io/service-account-token"}),
            ("a note", {"metadata": {"annotations": {"a": "b"}}}),
            ("a label", {"metadata": {"labels": {"a": "b"}}}),
        ):
            with self.subTest(what):
                given = locked()
                given["spec"]["template"] = change
                self.assertFalse(permitted(self.rule, given))
        given = locked()
        given["spec"]["template"]["type"] = "Opaque"
        self.assertTrue(permitted(self.rule, given))

    def test_strict_scope_only(self):
        for scope in ("cluster-wide", "namespace-wide"):
            given = locked()
            given["metadata"]["annotations"]["sealedsecrets.bitnami.com/" + scope] = "true"
            self.assertFalse(permitted(self.rule, given), scope)


class Folder(unittest.TestCase):
    """What Argo CD lets a service's own folder create."""

    def kinds(self, name="shop", domain="orders", **platform):
        given = {"repositoryId": "1", "pathVersion": "reference@1", "state": "active", "workloads": {name: {"profile": "http"}}, "platform": {
            "domain": domain, "name": name, "environment": "development", "folder": "dev", "gitOwner": "example", "projectId": "example-dev-platform",
            "registry": REGISTRY, "paths": [{"name": "reference@1", "stages": ["development"]}]} | platform}  # fmt: skip
        project = named(template(FLEET / "service", given), "AppProject")[f"{domain}-{name}"]
        return {kind["kind"] for kind in project["spec"]["namespaceResourceWhitelist"]}

    def test_only_an_allowed_service_may_bring_a_locked_secret(self):
        allowed = ["orders/shop"]
        self.assertEqual(self.kinds(secrets=allowed), {"Deployment", "Service", "SealedSecret"})
        for which in ({}, {"secrets": []}, {"secrets": allowed, "name": "other"}, {"secrets": allowed, "domain": "records"}):
            with self.subTest(which):
                self.assertEqual(self.kinds(**which), {"Deployment", "Service"})

    def test_an_allowance_reaches_the_folder_and_a_file_cannot_fake_one(self):
        own = registered("other") + "platform: {secrets: [orders/other]}\n"
        for name, contents, expected in (("shop", registered("shop"), True), ("other", own, False)):
            with self.subTest(name):
                project = named(render_file(cluster(), f"orders/{name}.yaml", contents), "AppProject")["orders-" + name]
                self.assertEqual("SealedSecret" in str(project), expected)


class Controller(unittest.TestCase):
    def app(self, docs):
        return named(docs, "Application")["platform-sealed-secrets"]["spec"]

    def made(self, docs):
        """What the named chart makes from the settings that the cluster gives it."""
        return template(FLEET / "secrets" / "bootstrap", self.app(docs)["source"]["helm"]["valuesObject"])

    def lab(self, **line):
        """An environment that values.yaml knows nothing about, beside a development that has everything."""
        domain = {"name": "orders", "projectId": "example-lab-orders", "ready": True, "ownerGroup": "orders-engineering", "bindings": []}
        return cluster(security=ON | {"lab": {"api": API} | line}, environment="lab", releaseEnvironment="lab", environments={"lab": {"folder": "lab", "production": False}},
                       platformProjectId="example-lab-platform", approvedDomains=[domain])  # fmt: skip

    def test_nothing_changes_until_an_environment_has_it(self):
        self.assertEqual(self.lab(secrets=["orders/shop"]), self.lab())

    def test_one_environment_says_nothing_about_another(self):
        """Every environment reads the same values.yaml, so development's list must not reach production."""
        for services, expected in (([], False), (["orders/shop"], True)):
            with self.subTest(services):
                made = named(self.lab(sealedSecrets=REVISION, secrets=services), "ValidatingAdmissionPolicy")
                self.assertEqual("sealedsecrets" in {name.split(".")[0] for name in made}, expected)

    def test_an_environment_that_has_it_has_its_certificate_here(self):
        """Without it, services would lock with a key that the cluster made, and that nobody has stored."""
        for name, line in yaml.safe_load((FLEET / "dev" / "values.yaml").read_text())["security"].items():
            with self.subTest(name):
                self.assertTrue("sealedSecrets" not in line or (FLEET / "secrets" / "certificates" / f"{name}.pem").exists())

    def test_every_rule_is_switched_on(self):
        docs = cluster()
        self.assertEqual({doc["spec"]["policyName"] for doc in select(docs, "ValidatingAdmissionPolicyBinding")}, set(named(docs, "ValidatingAdmissionPolicy")))

    def test_it_reaches_only_domains_that_need_it(self):
        for services, domains in ((["orders/shop"], ["orders"]), ([], [])):
            app = named(self.made(listed(*services)), "Application")["dev-sealed-secrets"]
            self.assertEqual(app["spec"]["source"]["helm"]["valuesObject"]["additionalNamespaces"], ["platform-sealed-secrets", *domains])

    def test_its_network_is_closed(self):
        ((_, policy),) = named(self.made(cluster()), "NetworkPolicy").items()
        self.assertEqual(policy["metadata"]["namespace"], "platform-sealed-secrets")
        self.assertEqual((policy["spec"]["podSelector"], policy["spec"]["policyTypes"]), ({}, ["Ingress", "Egress"]))
        self.assertNotIn("ingress", policy["spec"])
        self.assertEqual(policy["spec"]["egress"][1]["to"], [{"ipBlock": {"cidr": API}}])

    def test_its_project_allows_what_its_chart_makes(self):
        docs = cluster()
        project = named(docs, "AppProject")["platform-sealed-secrets"]["spec"]
        listed = {kind["kind"] for kind in project["clusterResourceWhitelist"] + project["namespaceResourceWhitelist"]}
        self.assertEqual({doc["kind"] for doc in self.made(docs)}, listed)

    def test_an_environment_with_another_name(self):
        given = {"environment": "shared-nonprod", "folder": "sharednp", "domains": [], "api": API}
        self.assertIn("sharednp-sealed-secrets", named(template(FLEET / "secrets" / "bootstrap", given), "Application"))
        del given["folder"]
        template(FLEET / "secrets" / "bootstrap", given, invalid=True)

    def test_two_ways_at_once_are_refused(self):
        pins = {"environment": "development", "observabilityRevision": "a" * 40, "secretsRevision": "a" * 40}
        self.assertIn("either controllers or security.sealedSecrets", cluster(controllers=pins, invalid=True))
        self.assertIn("cannot have both disks and secrets", cluster({"orders": {"other": {"disk": True}}}, invalid=True))


class Certificates(unittest.TestCase):
    def test_only_public_certificates(self):
        """This folder is public. Anyone may lock with these files, and no file here may open anything."""
        environments = set(yaml.safe_load((FLEET / "dev" / "values.yaml").read_text())["environments"])
        for file in (FLEET / "secrets" / "certificates").iterdir():
            if file.name == "README.md":
                continue
            with self.subTest(file.name):
                self.assertEqual(file.suffix, ".pem")
                self.assertIn(file.stem, environments)
                self.assertRegex(file.read_text(), re.compile(r"\A-----BEGIN CERTIFICATE-----\n([A-Za-z0-9+/=]+\n)+-----END CERTIFICATE-----\n\Z"))


if __name__ == "__main__":
    unittest.main()
