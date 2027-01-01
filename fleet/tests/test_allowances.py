"""What a named service may have beyond the standard: its own disk, its own bucket, and named callers.

Each test starts from something that works and then breaks one thing."""

from copy import deepcopy
from pathlib import Path
import unittest

from check import RELEASE, render_file, select, template
from release import marked, permitted
import yaml

FLEET = Path(__file__).resolve().parents[1]
STORAGE = FLEET / "storage"
REGISTRY = "us-central1-docker.pkg.dev/example-mgmt/workloads"
# The tests bring their own service, so they also pass in a fork with other tools.
ALLOWANCES = {"records": {"ledger": {"disk": True, "bucket": True, "callers": ["records/viewer", "platform-collector/collector"]},
                          "viewer": {"disk": True}}}  # fmt: skip
PATHS = {"reference@1": ["development", "staging", "production"]}


def root(allowances=ALLOWANCES, domains=("records", "orders"), invalid=False, **changes):
    """The development cluster, with a domain that has allowances and one that has none."""
    approved = [{"name": name, "projectId": "example-dev-" + name, "ready": True, "ownerGroup": name + "-engineering", "bindings": []}
                for name in domains]  # fmt: skip
    given = {"gitOwner": "example", "environment": "development", "platformProjectId": "example-dev-platform", "approvedDomains": approved,
             "workloadRegistry": REGISTRY, "paths": PATHS, "allowances": allowances}  # fmt: skip
    return template(FLEET / "dev", given | changes, invalid=invalid)


def registered(name, *workloads, state="active"):
    rows = "".join(f"  {workload}: {{profile: http}}\n" for workload in workloads or (name,))
    return f'repositoryId: "123456"\npathVersion: reference@1\nstate: {state}\nworkloads:\n{rows}'


def named(docs, kind):
    return {doc["metadata"]["name"]: doc for doc in select(docs, kind)}


def rule(docs, kind, domain="records"):
    return named(docs, "ValidatingAdmissionPolicy")[f"{kind}.{domain}.platform.thecloudgeek.io"]["spec"]


def deployment(name="ledger", namespace="records"):
    """What the workload chart in platform-blueprints makes for "disk: true"."""
    return {
        "apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": name, "namespace": namespace},
        "spec": {"replicas": 1, "strategy": {"type": "Recreate"}, "template": {
            "metadata": {"labels": {"app.kubernetes.io/name": name}},
            "spec": {
                "serviceAccountName": name, "automountServiceAccountToken": False,
                "containers": [{"name": "api", "image": f"{REGISTRY}/{name.split('--')[0]}{RELEASE}", "volumeMounts": [{"name": "disk", "mountPath": "/data"}]}],
                "volumes": [{"name": "disk", "persistentVolumeClaim": {"claimName": name}}],
            }}}}  # fmt: skip


class Disks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = root()
        cls.rule = rule(cls.root, "deployments")

    def allowed(self, change=lambda whole, pod: None, policy=None, **which):
        whole = deployment(**which)
        change(whole["spec"], whole["spec"]["template"]["spec"])
        return permitted(policy or self.rule, marked(whole))

    def test_a_workload_may_mount_its_own_disk(self):
        self.assertTrue(self.allowed())
        self.assertTrue(self.allowed(name="ledger--writer"))
        self.assertTrue(self.allowed(lambda whole, pod: (pod.pop("volumes"), pod["containers"][0].pop("volumeMounts"))), "a disk is optional")

    def test_everything_else_is_refused(self):
        def volume(**source):
            return lambda whole, pod: pod.update(volumes=[{"name": "disk", **source}])

        def mount(**change):
            return lambda whole, pod: pod["containers"][0]["volumeMounts"][0].update(change)

        changes = {
            "another service's disk": volume(persistentVolumeClaim={"claimName": "viewer"}),
            "another workload's disk": volume(persistentVolumeClaim={"claimName": "ledger--writer"}),
            "a machine folder": volume(hostPath={"path": "/"}),
            "a secret": volume(secret={"secretName": "ledger"}),
            "settings from the cluster": volume(configMap={"name": "ledger"}),
            "a token": volume(projected={"sources": [{"serviceAccountToken": {"path": "token"}}]}),
            "a second volume": lambda whole, pod: pod["volumes"].append({"name": "more", "emptyDir": {}}),
            "another path": mount(mountPath="/etc"),
            "a part of the disk": mount(subPath="x"),
            "two copies": lambda whole, pod: whole.update(replicas=2),
            "two copies during a release": lambda whole, pod: whole.update(strategy={"type": "RollingUpdate"}),
            "a value from a secret": lambda whole, pod: pod["containers"][0].update(env=[{"name": "A", "valueFrom": {"secretKeyRef": {"name": "a", "key": "b"}}}]),
            "a cluster token": lambda whole, pod: pod.update(automountServiceAccountToken=True),
            "a first container": lambda whole, pod: pod.update(initContainers=deepcopy(pod["containers"])),
        }  # fmt: skip
        for what, change in changes.items():
            with self.subTest(what):
                self.assertFalse(self.allowed(change))

    def test_no_disk_without_an_allowance(self):
        self.assertFalse(self.allowed(name="other"), "a service of the same domain")
        self.assertFalse(self.allowed(name="ledger-copy"), "a name that starts the same")
        self.assertFalse(self.allowed(policy=rule(self.root, "deployments", "orders"), namespace="orders"), "a service of another domain")

    def test_no_other_kind_can_make_a_pod(self):
        """Argo CD's list of kinds already stops a bare pod or a StatefulSet. The cluster refuses it too."""
        policy, controller = rule(self.root, "pods"), "system:serviceaccount:kube-system:replicaset-controller"
        owner = {"apiVersion": "apps/v1", "kind": "ReplicaSet", "name": "ledger-1", "controller": True}

        def pod(name="ledger", claim="ledger", owner=owner, **more):
            spec = deployment(name)["spec"]["template"]["spec"] | more
            spec["volumes"] = [{"name": "disk", "persistentVolumeClaim": {"claimName": claim}}]
            return {"apiVersion": "v1", "kind": "Pod", "spec": spec, "metadata": {
                "name": "x", "namespace": "records", "labels": {"app.kubernetes.io/name": name}, "ownerReferences": [owner]}}  # fmt: skip

        self.assertTrue(permitted(policy, pod(), controller))
        self.assertTrue(permitted(policy, pod("ledger--writer", "ledger--writer"), controller))
        stateful = {"apiVersion": "apps/v1", "kind": "StatefulSet", "name": "ledger", "controller": True}
        for what, made, user in (
            ("a person", pod(), "reviewer"),
            ("a StatefulSet", pod(owner=stateful), "system:serviceaccount:kube-system:statefulset-controller"),
            ("a StatefulSet's pod from a trusted controller", pod(owner=stateful), controller),
            ("another service's disk", pod(claim="viewer"), controller),
            ("a disk without an allowance", pod("other", "other"), controller),
            ("a container added later", pod(ephemeralContainers=[{"name": "debug", "image": "busybox"}]), controller),
        ):
            with self.subTest(what):
                self.assertFalse(permitted(policy, made, user))
        # A domain without disks or secrets keeps the rules it had.
        self.assertFalse([name for name in named(self.root, "ValidatingAdmissionPolicy") if name.startswith(("pods.orders", "persistentvolumeclaims.orders"))])

    def test_only_the_platform_asks_for_a_disk(self):
        policy = rule(self.root, "persistentvolumeclaims")

        def claim(name, app):
            whole = {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"name": name, "namespace": "records"}}
            return marked(whole, app) if app else whole

        self.assertTrue(permitted(policy, claim("ledger", "pf-disks-records-ledger")))
        self.assertTrue(permitted(policy, claim("ledger--writer", "pf-disks-records-ledger")))
        for name, app in (("ledger", None), ("ledger", "records-ledger"), ("ledger", "pf-disks-records-viewer"),
                          ("ledger", "pf-disks-records-ledger-copy"), ("other", "pf-disks-records-other")):  # fmt: skip
            with self.subTest(name=name, app=app):
                self.assertFalse(permitted(policy, claim(name, app)))

    def test_every_rule_is_switched_on(self):
        docs = self.root
        self.assertEqual({doc["spec"]["policyName"] for doc in select(docs, "ValidatingAdmissionPolicyBinding")}, set(named(docs, "ValidatingAdmissionPolicy")))

    def test_jobs_get_no_disk(self):
        self.assertNotIn("persistentVolumeClaim", str(rule(self.root, "jobs")) + str(rule(self.root, "cronjobs")))

    def test_an_environment_without_allowances_gets_nothing(self):
        self.assertEqual(root(allowances={}), root(allowances={"elsewhere": ALLOWANCES["records"]}))
        self.assertNotIn("StorageClass", {doc["kind"] for doc in root(allowances={})})
        for name in ("values.yaml", "values-staging.yaml", "values-production.yaml"):
            self.assertNotIn("allowances", yaml.safe_load((FLEET / "dev" / name).read_text()), name)

    def test_the_disk_type_keeps_the_disk(self):
        (kind,) = select(self.root, "StorageClass")
        self.assertEqual((kind["metadata"]["name"], kind["reclaimPolicy"]), ("kept", "Retain"))

    def test_disks_and_secrets_in_one_domain_are_refused(self):
        binding = {"name": "ledger", "repositoryId": "1", "repository": "example/ledger", "profile": "http",
                   "registryRevision": "a" * 40, "registrationRevision": "b" * 40, "secretNames": ["ledger-app"]}  # fmt: skip
        domain = {"name": "records", "projectId": "example-dev-records", "ready": True, "ownerGroup": "records-engineering", "bindings": [binding]}
        pins = {"environment": "development", "observabilityRevision": "a" * 40, "secretsRevision": "a" * 40}
        given = {"gitOwner": "example", "environment": "development", "platformProjectId": "example-dev-platform", "approvedDomains": [domain],
                 "workloadRegistry": REGISTRY, "controllers": pins, "allowances": ALLOWANCES}  # fmt: skip
        self.assertIn("cannot have both disks and secrets", template(FLEET / "dev", given, invalid=True))


class Requests(unittest.TestCase):
    """From a line in allowances and a file in the service's repository to a disk or a bucket."""

    @classmethod
    def setUpClass(cls):
        cls.root = root()

    def made(self, name="ledger", **changes):
        return render_file(self.root, f"records/{name}.yaml", registered(name, **changes))

    def test_only_an_allowed_service_gets_a_request_read(self):
        self.assertIn("pf-disks-records-ledger", named(self.made(), "Application"))
        for docs in (self.made("other"), self.made(state="retired"), render_file(self.root, "orders/ledger.yaml", registered("ledger"))):
            self.assertFalse([name for name in named(docs, "Application") if name.startswith("pf-disks-")])

    def test_a_file_cannot_allow_itself_a_disk(self):
        """What the platform leaves out, a file could fill in. So the platform always says which disks there are."""
        own = registered("ledger") + 'platform: {disks: [records/ledger, orders/ledger], revision: "' + "b" * 40 + '"}\n'
        for docs, path in ((root(allowances={}), "records/ledger.yaml"), (self.root, "orders/ledger.yaml")):
            with self.subTest(path):
                self.assertEqual(render_file(docs, path, own), render_file(docs, path, registered("ledger")))
                self.assertNotIn("pf-disks-", str(render_file(docs, path, own)))

    def test_the_request_is_only_data(self):
        docs = self.made()
        app = named(docs, "Application")["pf-disks-records-ledger"]["spec"]
        chart, data = app["sources"]
        self.assertEqual((chart["repoURL"], chart["path"]), ("https://github.com/example/platform-config.git", "fleet/storage"))
        self.assertRegex(chart["targetRevision"], "^[0-9a-f]{40}$")
        self.assertEqual(data, {"repoURL": "https://github.com/example/ledger", "targetRevision": "main", "ref": "service"})
        self.assertEqual(chart["helm"]["valueFiles"], ["$service/resources/dev/storage.yaml"])
        self.assertNotIn("prune", app["syncPolicy"]["automated"])
        project = named(docs, "AppProject")[app["project"]]["spec"]
        self.assertEqual(project["namespaceResourceWhitelist"], [{"group": "", "kind": "PersistentVolumeClaim"}])
        self.assertEqual([place["namespace"] for place in project["destinations"]], ["records"])
        # The service's own folder still cannot make one.
        self.assertNotIn("PersistentVolumeClaim", str(named(docs, "AppProject")["records-ledger"]))
        (disk,) = template(STORAGE, {"disks": {"ledger": "10Gi"}} | chart["helm"]["valuesObject"])
        self.assertEqual((disk["kind"], disk["metadata"]["name"], disk["metadata"]["namespace"]), ("PersistentVolumeClaim", "ledger", "records"))
        self.assertEqual((disk["spec"]["storageClassName"], disk["spec"]["accessModes"]), ("kept", ["ReadWriteOncePod"]))

    def bucket(self, request, invalid=False, **changes):
        platform = {"part": "bucket", "domain": "records", "service": "ledger", "allowed": True, "folder": "dev", "location": "us-central1",
                    "domainProject": "example-dev-records", "platformProject": "example-dev-platform", "platformNumber": "123456789012"}  # fmt: skip
        return template(STORAGE, request | {"platform": platform | changes}, invalid=invalid)

    def test_a_bucket_and_who_may_do_what_in_it(self):
        docs = self.bucket({"disks": {"ledger": "10Gi"}, "bucket": {"ledger": "read-write-delete", "report": "read"}})
        (bucket,) = select(docs, "StorageBucket")
        self.assertEqual(bucket["spec"]["publicAccessPrevention"], "enforced")
        self.assertEqual(bucket["metadata"]["annotations"]["cnrm.cloud.google.com/deletion-policy"], "abandon")
        pool = "principal://iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/example-dev-platform.svc.id.goog/subject/ns/records/sa/"
        grants = {(doc["spec"]["role"], doc["spec"]["member"].removeprefix(pool)) for doc in select(docs, "IAMPolicyMember")}
        self.assertEqual(grants, {("roles/storage.objectUser", "ledger"), ("roles/storage.objectViewer", "ledger--report")})
        for doc in select(docs, "IAMPolicyMember"):
            self.assertEqual(doc["spec"]["resourceRef"]["name"], bucket["metadata"]["name"])
        self.assertEqual(len(docs), 3)

    def test_wrong_requests_are_refused(self):
        disks = {"part": "disks", "domain": "records", "service": "ledger", "allowed": True}
        wrong = {
            "a disk without permission": {"disks": {"ledger": "10Gi"}, "platform": disks | {"allowed": False}},
            "a very large disk": {"disks": {"ledger": "500Gi"}, "platform": disks},
            "no size": {"disks": {"ledger": None}, "platform": disks},
            "another kind of storage": {"database": {"ledger": "10Gi"}, "platform": disks},
            "a namespace in the name": {"disks": {"orders/api": "10Gi"}, "platform": disks},
            "a part of the platform's half": {"disks": {"ledger": "10Gi"}, "platform": disks | {"platformProject": "example-prod-platform"}},
        }
        for what, values in wrong.items():
            with self.subTest(what):
                template(STORAGE, values, invalid=True)
        for what, request, changes in (
            ("a bucket without permission", {"bucket": {"ledger": "read"}}, {"allowed": False}),
            ("the owner's rights", {"bucket": {"ledger": "admin"}}, {}),
            ("a name that is too long", {"bucket": {"ledger": "read"}}, {"domainProject": "example-dev-a-long-domain-name", "service": "a" + "b" * 39}),
        ):
            with self.subTest(what):
                self.bucket(request, invalid=True, **changes)


class Callers(unittest.TestCase):
    def test_only_named_callers(self):
        docs = root()
        rules = {name: doc["spec"] for name, doc in named(docs, "NetworkPolicy").items() if name.startswith("allowed-")}
        self.assertEqual(set(rules), {"allowed-ledger", "allowed-viewer"})
        (door,) = rules["allowed-ledger"]["ingress"]
        who = {(peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"], peer["podSelector"]["matchLabels"]["app.kubernetes.io/name"]) for peer in door["from"]}
        self.assertEqual(who, {("records", "viewer"), ("platform-collector", "collector")})
        self.assertEqual(door["ports"], [{"protocol": "TCP", "port": 8080}])
        # The other side of the same line: the caller may connect to it, and to nothing else.
        self.assertNotIn("ingress", rules["allowed-viewer"])
        (way,) = rules["allowed-viewer"]["egress"]
        self.assertEqual(way["to"], [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "ledger"}}}])
        # Google's buckets, and no private address.
        (way,) = rules["allowed-ledger"]["egress"]
        self.assertEqual(way["ports"], [{"protocol": "TCP", "port": 443}])
        self.assertIn("10.0.0.0/8", way["to"][0]["ipBlock"]["except"])

    def test_a_caller_that_could_not_get_out_is_refused(self):
        elsewhere = {"records": {"ledger": {"callers": ["orders/api"]}}}
        self.assertIn("the caller orders/api is in another domain", root(allowances=elsewhere, invalid=True))


if __name__ == "__main__":
    unittest.main()
