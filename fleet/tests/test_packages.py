"""Our own package server: off unless asked for, only for runner jobs, and no password anywhere."""

from copy import deepcopy
from pathlib import Path
import json
import unittest

from check import template
from release import permitted
from test_runners import API, PRIVATE, named, root
import yaml

FLEET = Path(__file__).resolve().parents[1]
PIN = "b" * 40
REGISTRY = "us-central1-docker.pkg.dev/example-mgmt/workloads"
ASK = {"revision": PIN, "organization": "999", "publishers": ["111"]}
IMAGE = {"images": {"pulp": ":a1b2c3d4e5f6-20260101T090000Z@sha256:" + "1" * 64}}


def packages(**changes):
    return root(**({"packages": ASK, "workloadRegistry": REGISTRY} | changes))


class Packages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = packages()
        cls.app = named(cls.root, "Application")["platform-packages"]["spec"]
        cls.values = cls.app["source"]["helm"]["valuesObject"]
        cls.made = template(FLEET / "packages", cls.values | IMAGE, files=[])
        cls.pod = named(cls.made, "Deployment")["packages"]["spec"]["template"]
        cls.job = named(cls.made, "CronJob")["snapshots"]["spec"]["jobTemplate"]["spec"]["template"]
        cls.containers = cls.pod["spec"]["initContainers"] + cls.pod["spec"]["containers"]

    def test_off_unless_an_environment_asks(self):
        on = {path.name for path in (FLEET / "dev").glob("values*.yaml") if yaml.safe_load(path.read_text()).get("packages")}
        self.assertLessEqual(on, {"values-shared-nonprod.yaml", "values-shared-prod.yaml"})
        ours = [doc for doc in packages(packages=None) if "packages" in (doc["metadata"].get("namespace") or "") + doc["metadata"]["name"]]
        self.assertEqual(ours, [])

    def test_both_ends_of_the_connection_agree(self):
        jobs = named(self.root, "NetworkPolicy", "cicd")["allowed-runner"]["spec"]
        (way,) = [way for way in jobs["egress"] if "platform-packages" in str(way)]
        self.assertEqual(way["to"][0]["podSelector"]["matchLabels"], self.pod["metadata"]["labels"])
        server = named(self.root, "NetworkPolicy", "platform-packages")["packages"]["spec"]["ingress"][0]
        self.assertEqual({port["port"] for port in way["ports"]}, {port["port"] for port in server["ports"]})
        self.assertEqual(server["from"][0]["podSelector"]["matchLabels"], jobs["podSelector"]["matchLabels"])

    def test_the_project_allows_exactly_what_the_chart_needs(self):
        project = named(self.root, "AppProject")["platform-packages"]["spec"]
        kinds = {(doc["apiVersion"].rpartition("/")[0], doc["kind"]) for doc in self.made}
        self.assertEqual(kinds, {(kind["group"], kind["kind"]) for kind in project["namespaceResourceWhitelist"]})
        self.assertEqual([place["namespace"] for place in project["destinations"]], ["platform-packages"])

    def test_the_pin_is_the_one_that_was_asked_for(self):
        self.assertEqual((self.app["source"]["targetRevision"], self.app["source"]["path"]), (PIN, "fleet/packages"))

    def test_no_password_and_no_key_in_git(self):
        self.assertFalse(named(self.made, "Secret") | named(self.made, "ConfigMap"))
        self.assertNotIn("secretKeyRef", yaml.safe_dump_all(self.made))

    def test_who_may_sign_in(self):
        for container in self.containers:
            if container["name"] == "database":
                continue
            given = json.loads({item["name"]: item["value"] for item in container["env"]}["PACKAGES_GITHUB"])
            self.assertEqual((given["issuer"], given["organization"], given["publishers"]), ("https://token.actions.githubusercontent.com", "999", ["111"]))
            self.assertEqual(given["audience"], "packages-shared-nonprod")  # A token for one environment is worth nothing in the other.

    def test_only_runner_jobs_come_in_and_no_private_address_goes_out(self):
        rule = named(self.root, "NetworkPolicy", "platform-packages")["packages"]["spec"]
        self.assertEqual(rule["podSelector"]["matchLabels"], self.pod["metadata"]["labels"])
        (way,) = rule["ingress"]
        self.assertEqual(way["from"], [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "cicd"}}, "podSelector": {"matchLabels": {"app.kubernetes.io/name": "runner"}}}])
        (service,) = named(self.made, "Service").values()
        self.assertEqual({port["port"] for port in way["ports"]}, {port["port"] for port in service["spec"]["ports"]})
        blocks = [to["ipBlock"] for way in rule["egress"] for to in way["to"] if "ipBlock" in to]
        self.assertEqual(blocks, [{"cidr": "0.0.0.0/0", "except": PRIVATE}])

    def test_the_snapshot_job_reaches_only_the_clusters_api(self):
        rule = named(self.root, "NetworkPolicy", "platform-packages")["snapshots"]["spec"]
        self.assertEqual(rule["podSelector"]["matchLabels"], self.job["metadata"]["labels"])
        self.assertFalse(rule.get("ingress"))
        self.assertEqual([to["ipBlock"] for way in rule["egress"] for to in way["to"] if "ipBlock" in to], [{"cidr": API}])
        (role,) = named(self.root, "Role", "platform-packages").values()
        self.assertEqual([rule["resources"] for rule in role["rules"]], [["volumesnapshots"]])

    def test_the_database_listens_only_inside_the_pod(self):
        database = next(c for c in self.containers if c["name"] == "database")
        self.assertIn("listen_addresses=127.0.0.1", database["args"])
        self.assertEqual(database["restartPolicy"], "Always")

    def test_it_fits_beside_a_runner_job(self):
        always = [c for c in self.containers if c["name"] in ("database", "index", "files", "worker")]
        asked = [c["resources"]["requests"] for c in always]
        self.assertLessEqual(sum(int(item["cpu"].removesuffix("m")) for item in asked), 75)
        self.assertLessEqual(sum(int(item["memory"].removesuffix("Mi")) for item in asked), 700)
        # Argo CD asks for no CPU, so a part without a limit could starve it.
        for container in [*always, *self.job["spec"]["containers"]]:
            self.assertEqual(set(container["resources"]["limits"]), {"cpu", "memory"}, container["name"])

    def test_the_disk_is_never_deleted(self):
        disk = named(self.made, "PersistentVolumeClaim")["packages"]
        self.assertEqual(disk["metadata"]["annotations"]["argocd.argoproj.io/sync-options"], "Prune=false,Delete=false")
        self.assertEqual((disk["spec"]["storageClassName"], disk["spec"]["accessModes"]), ("kept", ["ReadWriteOncePod"]))
        self.assertEqual(named(self.made, "Deployment")["packages"]["spec"]["strategy"], {"type": "Recreate"})

    def test_a_restore_makes_a_second_disk_and_keeps_the_first(self):
        docs = packages(packages=ASK | {"disk": {"name": "packages-2", "snapshot": "before-upgrade"}})
        values = named(docs, "Application")["platform-packages"]["spec"]["source"]["helm"]["valuesObject"]
        made = template(FLEET / "packages", values | IMAGE, files=[])
        (disk,) = named(made, "PersistentVolumeClaim").values()
        self.assertEqual((disk["metadata"]["name"], disk["spec"]["dataSource"]["name"], disk["spec"]["resources"]["requests"]["storage"]), ("packages-2", "before-upgrade", "20Gi"))
        pod = named(made, "Deployment")["packages"]["spec"]["template"]
        (job,) = named(made, "CronJob")["snapshots"]["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"]
        self.assertEqual(job["env"], [{"name": "PACKAGES_DISK", "value": "packages-2"}])
        rule = named(docs, "ValidatingAdmissionPolicy")["pods.packages.platform.thecloudgeek.io"]["spec"]
        self.assertTrue(permitted(rule, pod))
        self.assertFalse(permitted(rule, self.pod))  # Nothing starts on the first disk any more.

    def test_its_disk_type_is_there_without_any_other_service(self):
        self.assertIn("kept", named(packages(allowances=None), "StorageClass"))

    def test_our_pods_are_allowed_and_everything_near_them_is_not(self):
        rule = named(self.root, "ValidatingAdmissionPolicy")["pods.packages.platform.thecloudgeek.io"]["spec"]
        self.assertTrue(permitted(rule, self.pod))
        self.assertTrue(permitted(rule, self.job))
        running = deepcopy(self.job)  # Kubernetes adds the token before the rule looks.
        running["spec"]["volumes"] = [{"name": "kube-api-access", "projected": {"sources": [{"serviceAccountToken": {"path": "token"}}]}}]
        self.assertTrue(permitted(rule, running))
        token = {"name": "more", "projected": {"sources": [{"serviceAccountToken": {"path": "token"}}]}}
        disk = {"name": "more", "persistentVolumeClaim": {"claimName": "packages"}}
        wrong = {
            "another image": (self.pod, lambda pod: pod["containers"][0].update(image="docker.io/library/busybox:1@sha256:" + "1" * 64)),
            "another image that starts first": (self.pod, lambda pod: pod["initContainers"][0].update(image="docker.io/library/busybox:1@sha256:" + "1" * 64)),
            "a tag that can move": (self.pod, lambda pod: pod["containers"][0].update(image=REGISTRY + "/pulp:latest")),
            "a debugging container": (self.pod, lambda pod: pod.update(ephemeralContainers=[{"name": "x", "image": "x"}])),
            "another identity": (self.pod, lambda pod: pod.update(serviceAccountName="default")),
            "a token for the cluster": (self.pod, lambda pod: pod["volumes"].append(token)),
            "its token switched on": (self.pod, lambda pod: pod.update(automountServiceAccountToken=True)),
            "a secret": (self.pod, lambda pod: pod["volumes"].append({"name": "more", "secret": {"secretName": "x"}})),
            "a folder of the machine": (self.pod, lambda pod: pod["volumes"].append({"name": "more", "hostPath": {"path": "/"}})),
            "the disk in the snapshot job": (self.job, lambda pod: pod.update(volumes=[disk])),
        }
        for what, (good, change) in wrong.items():
            with self.subTest(what):
                bad = deepcopy(good)
                change(bad["spec"])
                self.assertFalse(permitted(rule, bad))

    def test_wrong_requests_are_refused(self):
        wrong = {
            "a branch": ({"packages": ASK | {"revision": "main"}}, "revision"),
            "a repository's name": ({"packages": ASK | {"publishers": ["example/pulp"]}}, "publishers"),
            "no organization": ({"packages": {"revision": PIN}}, "organization"),
            "a disk without its snapshot": ({"packages": ASK | {"disk": {"name": "packages-2"}}}, "snapshot"),
            "no runners": ({"runners": None}, "runners"),
        }
        for what, (change, reason) in wrong.items():
            with self.subTest(what):
                self.assertRegex(packages(invalid=True, **change), reason)


if __name__ == "__main__":
    unittest.main()
