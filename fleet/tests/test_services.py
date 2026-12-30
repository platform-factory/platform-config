"""Try to break the path from one platform-apps file to a running service.

Files covers what the fleet and service charts make of good and hostile files.
Rules covers what the clusters accept from a service's own repository.
Offline. Argo CD's own behavior is not tested here.
"""

import json
import re
import sys
import unittest
from copy import deepcopy
from pathlib import Path

import yaml
from check import (
    BASE,
    CHART,
    DIGEST,
    DOMAIN,
    ENVIRONMENTS,
    OWNER,
    REGISTRY,
    SERVICE,
    TAG,
    bound_domain,
    generated,
    names,
    placement,
    registration,
    render,
    render_file,
    select,
    service_file,
    values_file,
)
from release import MARK, marked, permitted

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "containers"))
from secret_refs import references
from test_review import fixture

PATH = "orders/hello-world.yaml"
GOOD = """repositoryId: "12345"
pathVersion: reference@1
state: active
workloads:
  hello-world: {profile: http}
"""
# The format before several workloads. Remove it once no file uses it.
OLD = """repositoryId: "12345"
profile: http
environments: [development, staging, production]
"""
CHECKOUT = "orders/checkout.yaml"
SEVERAL = """repositoryId: "123456"
pathVersion: reference@1
state: active
workloads:
  api: {profile: http}
  worker: {profile: worker}
  migrate: {profile: job}
"""


def fleet(environment="production", domains=("orders",), **changes):
    values = placement(environment) | changes
    prefix = values["platformProjectId"].removesuffix("platform")
    values["approvedDomains"] = [
        bound_domain(dict(DOMAIN, name=d, projectId=prefix + d), []) for d in domains
    ]
    return render(values, value_file=values_file(environment))


class Files(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = fleet()

    def refused(self, reason, contents=GOOD, path=PATH, root=None):
        message = render_file(root or self.root, path, contents, invalid=True)
        self.assertIn(reason, message)

    def test_bad_contents_are_refused(self):
        for label, contents, reason in (
            ("empty", "", "missing propert"),
            ("only a comment", "# later\n", "missing propert"),
            ("a list", "- a\n", "failed to parse"),
            ("plain text", "hello\n", "failed to parse"),
            ("not YAML", "a: [\n", "failed to parse"),
            ("number as ID", GOOD.replace('"', ""), "/repositoryId"),
            ("ID zero", GOOD.replace("12345", "0"), "/repositoryId"),
            ("name as ID", GOOD.replace("12345", "hello-world"), "/repositoryId"),
            ("template in ID", GOOD.replace("12345", "{{ .Release.Name }}"), "/repositoryId"),
            ("YAML in ID", GOOD.replace("12345", "1\\nkind: Pod"), "/repositoryId"),
            ("unknown profile", GOOD.replace("http", "vm"), "/hello-world/profile"),
            ("null profile", GOOD.replace("http", "null"), "profile"),
            ("no profile", GOOD.replace("profile: http", ""), "missing property 'profile'"),
            ("unknown path", GOOD.replace("@1", "@2"), "does not know the path reference@2"),
            ("path without a version", GOOD.replace("@1", ""), "/pathVersion"),
            ("version zero", GOOD.replace("@1", "@0"), "/pathVersion"),
            ("unknown state", GOOD.replace("active", "paused"), "/state"),
            ("no workloads", re.sub(r"workloads:.*", "workloads: {}", GOOD, flags=re.S), "/workloads"),
            ("workloads as a list", re.sub(r"workloads:.*", "workloads: [api]", GOOD, flags=re.S), "/workloads"),
            ("workload called default", GOOD.replace("hello-world:", "default:"), "propertyName 'default'"),
            # Helm reads this one as the word true.
            ("workload called y", GOOD.replace("hello-world:", "y:"), "propertyName 'true'"),
            ("workload called no", GOOD.replace("hello-world:", '"no":'), "propertyName 'no'"),
            ("capital in a workload", GOOD.replace("hello-world:", "Api:"), "propertyName 'Api'"),
            ("two hyphens in a workload", GOOD.replace("hello-world:", "a--b:"), "propertyName 'a--b'"),
            ("setting in a workload", GOOD.replace("http", "http, image: x"), "properties 'image'"),
            ("both formats", GOOD + "profile: http\n", "false schema"),
            ("both lists", GOOD + "environments: [development]\n", "false schema"),
        ):
            with self.subTest(label):
                self.refused(reason, contents)
        for key in ("repositoryId", "pathVersion", "state"):
            with self.subTest(missing=key):
                lines = [x for x in GOOD.splitlines() if not x.startswith(key)]
                self.refused(f"missing property '{key}'", "\n".join(lines))

    def test_the_old_format_still_works_and_mistakes_in_it_are_refused(self):
        old = render_file(self.root, PATH, OLD)
        new = render_file(self.root, PATH, GOOD)
        self.assertEqual(len(old), 3)
        # Moving a file to the new format changes the folder and nothing else.
        (before,), (after,) = select(old, "Application"), select(new, "Application")
        self.assertEqual(before["spec"]["source"].pop("path"), "k8s/prod")
        self.assertEqual(after["spec"]["source"].pop("path"), "k8s/prod/hello-world")
        self.assertEqual(old, new)
        for label, contents, reason in (
            ("misspelled environment", OLD.replace("staging", "prod"), "/environments"),
            ("repeated environment", OLD.replace("staging", "development"), "/environments"),
            ("environments as text", re.sub(r"\[.*]", "production", OLD), "/environments"),
            ("null environments", re.sub(r"\[.*]", "null", OLD), "environments"),
            ("no profile", OLD.replace("profile: http\n", ""), "missing property 'profile'"),
            ("no environments", OLD.split("environments")[0], "missing property 'environments'"),
        ):
            with self.subTest(label):
                self.refused(reason, contents)
        for environment in ENVIRONMENTS:
            others = [e for e in ENVIRONMENTS if e != environment]
            root = fleet(environment)
            for listed, count in (([environment], 3), (others, 0), ([], 0)):
                with self.subTest(environment=environment, listed=listed):
                    contents = re.sub(r"\[.*]", json.dumps(listed), OLD)
                    self.assertEqual(len(render_file(root, PATH, contents)), count)
        # The platform decides these, so a file that sets one is refused, not ignored.
        for key, value in (
            ("image", REGISTRY + "/other" + TAG),
            ("revision", "feature"),
            ("domain", "payments"),
            ("name", "other"),
            ("path", "k8s/dev"),
            ("approved", True),
            ("replicas", 100),
            ("serviceAccountEmail", "x@example-prod-orders.iam.gserviceaccount.com"),
            ("source", {"repoURL": "https://example.invalid"}),
            ("global", {}),
        ):
            with self.subTest(extra=key):
                self.refused(
                    f"additional properties '{key}' not allowed",
                    GOOD + yaml.safe_dump({key: value}),
                )

    def test_bad_paths_are_refused(self):
        limits = "a service cannot be named default or like its domain"
        for path, reason in (
            ("orders/sub/deep.yaml", "/platform/domain"),
            ("orders/Bad.yaml", "/platform/name"),
            ("orders/a--b.yaml", "/platform/name"),
            ("orders/a b.yaml", "/platform/name"),
            ("orders/a.b.yaml", "/platform/name"),
            ('orders/a"b.yaml', "/platform/name"),
            ("orders/a\nkind: Pod.yaml", "/platform/name"),
            ("orders/{{ .Values.x }}.yaml", "/platform/name"),
            ("orders/.yaml", "/platform/name"),
            ("orders/" + "a" * 41 + ".yaml", "/platform/name"),
            ("orders/default.yaml", limits),
            ("orders/orders.yaml", limits),
            # One character more than Helm allows for a release name.
            ("a-domain-of-22-letters/" + "b" * 31 + ".yaml", "more than 53 characters"),
        ):
            with self.subTest(path=path):
                self.refused(reason, path=path)
        fits = "a-domain-of-22-letters/" + "b" * 30 + ".yaml"
        self.assertEqual(len(render_file(self.root, fits, GOOD.replace("hello-world:", "b" * 30 + ":"))), 3)
        # The workload counts too. This name has 53 characters, and one more is refused.
        longest = "orders/" + "a" * 20 + ".yaml"
        self.assertEqual(len(render_file(self.root, longest, GOOD.replace("hello-world:", "b" * 24 + ":"))), 3)
        self.refused("more than 53 characters", GOOD.replace("hello-world:", "b" * 25 + ":"), longest)

    def test_platform_values_win_over_the_file(self):
        clean = render_file(self.root, PATH, GOOD)
        # Each value is valid. If the file won, the output would change.
        hostile = {
            "domain": "payments",
            "name": "other",
            "environment": "development",
            "folder": "dev",
            "gitOwner": "evil",
            "projectId": "evil-dev-platform",
            "registry": "ghcr.io/evil",
            "paths": [{"name": "reference@1", "stages": ["development"]}],
        }
        chart = generated(self.root, PATH)["spec"]["sources"][0]
        values = chart["helm"]["valuesObject"]
        self.assertEqual(values.keys(), {"platform"})
        self.assertEqual(values["platform"].keys(), hostile.keys())
        blocks = [{k: v} for k, v in hostile.items()] + [hostile, None, "text", [], {}]
        for block in blocks:
            with self.subTest(platform=block):
                contents = GOOD + yaml.safe_dump({"platform": block})
                self.assertEqual(render_file(self.root, PATH, contents), clean)
        self.refused(
            "additional properties 'token' not allowed", GOOD + "platform: {token: x}\n"
        )
        # A file cannot bring a path of its own, whether as a list or as a map.
        own = GOOD.replace("reference@1", "mine@1")
        for paths in ([{"name": "mine@1", "stages": ["production"]}], {"mine@1": ["production"]}):
            with self.subTest(paths=paths):
                contents = own + yaml.safe_dump({"platform": {"paths": paths}})
                self.refused("does not know the path mine@1", contents)

    def test_an_environment_outside_the_path_gets_nothing(self):
        for environment in ENVIRONMENTS:
            others = [e for e in ENVIRONMENTS if e != environment]
            root = fleet(environment, paths={"own@1": [environment], "others@1": others})
            for path, count in (("own@1", 3), ("others@1", 0)):
                with self.subTest(environment=environment, path=path):
                    contents = service_file(SERVICE, pathVersion=path)
                    self.assertEqual(len(render_file(root, PATH, contents)), count)

    def test_a_retired_service_gets_nothing_even_if_its_path_is_gone(self):
        for path in ("reference@1", "gone@7"):
            with self.subTest(path=path):
                contents = service_file(SERVICE, state="retired", pathVersion=path)
                self.assertEqual(render_file(self.root, PATH, contents), [])

    def test_a_new_path_version_moves_no_service(self):
        paths = {"reference@1": list(ENVIRONMENTS), "reference@2": ["production"]}
        for environment in ENVIRONMENTS:
            with self.subTest(environment=environment):
                before = render_file(fleet(environment), PATH, GOOD)
                after = render_file(fleet(environment, paths=paths), PATH, GOOD)
                self.assertEqual(before, after)

    def test_several_workloads(self):
        docs = render_file(self.root, CHECKOUT, SEVERAL)
        kinds = {
            "checkout--api": ["Deployment", "Service"],
            "checkout--worker": ["Deployment"],
            "checkout--migrate": ["Job"],
        }
        self.assertEqual(names(docs, "ServiceAccount"), kinds.keys())
        apps = {a["metadata"]["name"]: a for a in select(docs, "Application")}
        self.assertEqual(apps.keys(), {"orders-" + name for name in kinds})
        self.assertEqual(names(docs, "AppProject"), apps.keys())
        for project in select(docs, "AppProject"):
            name = project["metadata"]["name"]
            workload = name.removeprefix("orders-")
            app = apps[name]
            allowed = project["spec"]["namespaceResourceWhitelist"]
            # Each workload has its own list, so a web service cannot make a Job.
            self.assertEqual([x["kind"] for x in allowed], kinds[workload])
            self.assertEqual(app["spec"]["project"], name)
            self.assertEqual(
                app["spec"]["source"]["path"], "k8s/prod/" + workload.split("--")[1]
            )
            # One image for all of them, under the service's name.
            self.assertEqual(
                app["metadata"]["annotations"]["platform.thecloudgeek.io/image"],
                REGISTRY + "/checkout",
            )
            self.assertEqual(
                "automated" in app["spec"]["syncPolicy"], workload != "checkout--migrate"
            )

    def test_a_workload_added_or_dropped_leaves_the_others_alone(self):
        whole = render_file(self.root, CHECKOUT, SEVERAL)
        fewer = render_file(self.root, CHECKOUT, SEVERAL.replace("  worker: {profile: worker}\n", ""))
        self.assertEqual(len(fewer), 6)
        self.assertEqual([d for d in whole if "worker" not in d["metadata"]["name"]], fewer)

    def test_each_profile_gets_only_its_own_types(self):
        for profile, kinds, automatic in (
            ("http", ["Deployment", "Service"], True),
            ("worker", ["Deployment"], True),
            ("job", ["Job"], False),
            ("cronjob", ["CronJob"], False),
        ):
            with self.subTest(profile=profile):
                docs = render_file(self.root, PATH, GOOD.replace("http", profile))
                (project,), (app,) = select(docs, "AppProject"), select(docs, "Application")
                allowed = project["spec"]["namespaceResourceWhitelist"]
                self.assertEqual([x["kind"] for x in allowed], kinds)
                # A person presses sync for each release of a job.
                self.assertEqual("automated" in app["spec"]["syncPolicy"], automatic)

    def test_a_service_stays_inside_the_services_project(self):
        (project,) = [
            p for p in select(self.root, "AppProject") if p["metadata"]["name"] == "services"
        ]
        spec = project["spec"]
        app = generated(self.root, PATH)["spec"]
        self.assertEqual(app["project"], "services")
        self.assertEqual({s["repoURL"] for s in app["sources"]}, set(spec["sourceRepos"]))
        self.assertEqual(spec["clusterResourceBlacklist"], [{"group": "*", "kind": "*"}])
        docs = render_file(self.root, PATH, GOOD)
        self.assertEqual(
            {(d["apiVersion"].rpartition("/")[0], d["kind"]) for d in docs},
            {(k["group"], k["kind"]) for k in spec["namespaceResourceWhitelist"]},
        )
        self.assertEqual(
            {d["metadata"]["namespace"] for d in docs},
            {d["namespace"] for d in spec["destinations"]},
        )
        for doc in docs:
            self.assertEqual(
                doc["metadata"]["annotations"]["argocd.argoproj.io/sync-options"],
                "Prune=false,Delete=false",
            )

    def test_the_generator_reads_paths_and_never_stops_a_service(self):
        root = fleet(domains=("orders", "returns"))
        (listing,) = select(root, "ApplicationSet")
        spec = listing["spec"]
        (generator,) = spec["generators"]
        self.assertEqual(
            generator["git"],
            {
                "repoURL": f"https://github.com/{OWNER}/platform-apps.git",
                "revision": "main",
                "files": [{"path": "orders/*.yaml"}, {"path": "returns/*.yaml"}],
            },
        )
        # Wrong contents must break one service only, so no field of a file is read.
        for expression in re.findall("{{(.*?)}}", json.dumps(spec)):
            fields = re.findall(r"(?<![\w\"])\.[\w.]+", expression)
            self.assertTrue(fields, expression)
            self.assertTrue(all(f.startswith(".path.") for f in fields), expression)
        self.assertEqual(spec["goTemplateOptions"], ["missingkey=error"])
        self.assertEqual(
            spec["syncPolicy"],
            {"applicationsSync": "create-update", "preserveResourcesOnDeletion": True},
        )
        template = spec["template"]
        self.assertNotIn("finalizers", template["metadata"])
        self.assertEqual(
            template["spec"]["syncPolicy"], {"automated": {"selfHeal": True}}
        )
        # A cluster runs the reviewed chart, never a branch of it.
        chart, files = template["spec"]["sources"]
        pinned = yaml.safe_load((CHART / "values.yaml").read_text())["serviceRevision"]
        self.assertEqual((chart["path"], chart["targetRevision"]), ("fleet/service", pinned))
        self.assertEqual((files["ref"], files["targetRevision"]), ("apps", "main"))
        self.assertEqual(select(fleet(domains=()), "ApplicationSet"), [])

    def test_two_files_with_one_application_name(self):
        # Argo CD changes neither when two files give one generated name.
        root = fleet(domains=("orders", "orders-hello"))
        pair = [
            (generated(root, path), render_file(root, path, GOOD.replace("hello-world", name)))
            for path, name in (
                ("orders/hello-world.yaml", "hello-world"),
                ("orders-hello/world.yaml", "world"),
            )
        ]
        self.assertEqual(*(names(docs, "Application") for _, docs in pair))
        self.assertEqual(*(app["metadata"]["name"] for app, _ in pair))
        self.assertNotEqual(
            generated(root, "orders/world.yaml")["metadata"]["name"],
            pair[0][0]["metadata"]["name"],
        )

    def test_reserved_domain_names(self):
        def domain(name):
            entry = {"name": name, "projectId": "example-dev-" + name, "ready": True}
            return dict(BASE, approvedDomains=[bound_domain(entry, [])])

        taken = "could take the name of a platform Application"
        reserved = "reserved namespace"
        prefixes = ("dev", "staging", "prod", "workload", "pf", "service")
        for name, reason in (
            *((p, taken) for p in prefixes),
            *((p + "-a", taken) for p in (*prefixes, "edge")),
            *((p, reserved) for p in ("edge", "argocd", "tests", "scripts", "default")),
        ):
            with self.subTest(name=name):
                self.assertIn(reason, render(domain(name), invalid=True))
        for name in ("services", "devices", "edges", "production", "testing"):
            with self.subTest(name=name):
                render(domain(name))


# What each rule says when it refuses. A test names the rule it expects, so an
# object that is refused for some other reason does not count.
OWNER_RULE = "Only this service's own Argo CD Application may create or change it."
BATCH_RULE = "Only registered batch workloads and their controller-created Jobs are allowed."
IMAGE_RULE = "Request the registered workload identity and an approved image release tag."
BATCH_IMAGE_RULE = (
    "Use a digest of the service's own image, one completion, "
    "at most three retries and a one-hour deadline."
)
LABEL_RULE = "The pod identity label must match its workload."
SERVICE_RULE = "Only the approved workload's internal ClusterIP service is allowed."
SECRET_RULE = "The stateless pilot does not mount credentials or load values from sibling resources."
CONTROLLER = "system:serviceaccount:kube-system:cronjob-controller"
CLEANUP = "system:serviceaccount:kube-system:generic-garbage-collector"


def rules_with_secrets():
    """The rules of a domain that uses approved secrets. Only there is a pod rule."""
    values = deepcopy(BASE)
    values["controllers"] = {
        "environment": "development",
        "observabilityRevision": "a" * 40,
        "secretsRevision": "a" * 40,
    }
    values["approvedDomains"][0]["bindings"][0]["secretNames"] = ["hello-world-app"]
    return {
        p["metadata"]["name"].split(".")[0]: p["spec"]
        for p in select(render(values), "ValidatingAdmissionPolicy")
    }


class Rules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policies = {
            p["metadata"]["name"].split(".")[0]: p["spec"]
            for p in select(fleet(), "ValidatingAdmissionPolicy")
        }

    def refusals(self, obj, username="reviewer"):
        """The messages of every rule that refuses this object."""
        policy = self.policies[obj["kind"].lower() + "s"]
        return [
            rule["message"]
            for rule in policy["validations"]
            if not permitted(dict(policy, validations=[rule]), obj, username)
        ]

    def workload(self, profile, name="hello-world", image=None):
        """The objects a service's repository asks for, without Argo CD's mark."""
        image = image or registration(name, profile, 1)["image"]
        return fixture(profile, name, "orders", image)

    def test_every_rule_covers_creation_and_change(self):
        # The other tests judge an object by a rule's text. This one checks that the
        # cluster asks the rule at all, and refuses the object when the rule breaks.
        covers = {}
        for name, policy in rules_with_secrets().items():
            self.assertEqual(policy["failurePolicy"], "Fail")
            (match,) = policy["matchConstraints"]["resourceRules"]
            self.assertEqual(match["operations"], ["CREATE", "UPDATE"])
            covers[name] = (match["apiGroups"], match["resources"])
        self.assertEqual(
            covers,
            {
                "deployments": (["apps"], ["deployments"]),
                "services": ([""], ["services"]),
                "jobs": (["batch"], ["jobs"]),
                "cronjobs": (["batch"], ["cronjobs"]),
                "pods": ([""], ["pods", "pods/ephemeralcontainers"]),
            },
        )

    def test_every_profile_is_accepted_from_its_own_application(self):
        for profile in ("http", "worker", "job", "cronjob"):
            for obj in self.workload(profile, "sample")[0]:
                with self.subTest(profile=profile, kind=obj["kind"]):
                    self.assertEqual(self.refusals(marked(obj)), [])

    def test_one_service_cannot_act_as_another(self):
        # Each object is correct in itself. Only the Application that sends it is wrong.
        (job,), _ = self.workload("job", "hello-world")
        (deployment,), _ = self.workload("worker", "nightly")
        (_, service), _ = self.workload("http", "anything")
        for obj, attacker, rule in (
            (job, "orders-nightly", BATCH_RULE),
            (deployment, "orders-hello-world", OWNER_RULE),
            (service, "orders-hello-world", OWNER_RULE),
        ):
            with self.subTest(kind=obj["kind"]):
                self.assertEqual(self.refusals(marked(obj, attacker)), [rule])
                self.assertEqual(self.refusals(marked(obj)), [])

    def test_only_the_exact_owner_mark_is_accepted(self):
        for profile in ("http", "worker", "job", "cronjob"):
            for obj in self.workload(profile, "sample")[0]:
                rule = OWNER_RULE if profile in ("http", "worker") else BATCH_RULE
                wrong = [
                    marked(obj, owner)
                    for owner in (
                        "orders-other",
                        "orders-sample-x",
                        "orders",
                        "sample",
                        "returns-sample",
                        "service-orders-sample",
                        "argocd_orders-sample",
                    )
                ]
                # A missing mark is refused by the rule. It is not an evaluation error.
                wrong.append(deepcopy(obj))
                for annotations in (
                    {},
                    {"note": "orders-sample:"},
                    {MARK: ""},
                    {MARK: "orders-sample"},
                ):
                    copy = deepcopy(obj)
                    copy["metadata"]["annotations"] = annotations
                    wrong.append(copy)
                for bad in wrong:
                    with self.subTest(kind=obj["kind"], metadata=bad["metadata"]):
                        self.assertEqual(self.refusals(bad), [rule])

    def test_a_mark_written_by_the_repository_is_replaced(self):
        (obj,), _ = self.workload("worker", "nightly")
        obj["metadata"]["annotations"] = {MARK: "orders-nightly:x", "note": "kept"}
        sent = marked(obj, "orders-hello-world")
        self.assertEqual(sent["metadata"]["annotations"]["note"], "kept")
        self.assertEqual(self.refusals(sent), [OWNER_RULE])

    def test_images(self):
        own = REGISTRY + "/hello-world"
        bad = [
            own,
            own + ":latest",
            own + TAG + "-x",
            own + TAG + DIGEST,
            own + "@x" + DIGEST,
            own + DIGEST + "0",
            own + "@sha256:" + "1" * 63,
            own + "@sha256:" + "A" * 64,
            own + "-x" + TAG,
            own + "-x" + DIGEST,
            own + "/evil" + TAG,
            own + "/evil" + DIGEST,
            own + ":x/evil" + TAG,
            own + ":x/evil" + DIGEST,
            REGISTRY + "/other" + TAG,
            REGISTRY + "/other" + DIGEST,
            REGISTRY + "x/hello-world" + TAG,
            "registry.invalid/hello-world" + TAG,
            "registry.invalid/hello-world" + DIGEST,
            f"registry.invalid/{own}{TAG}",
            f"registry.invalid/{own}{DIGEST}",
            "hello-world" + TAG,
            "",
        ]
        for profile, good, wrong_form, rule in (
            ("http", TAG, DIGEST, IMAGE_RULE),
            ("worker", TAG, DIGEST, IMAGE_RULE),
            ("job", DIGEST, TAG, BATCH_IMAGE_RULE),
            ("cronjob", DIGEST, TAG, BATCH_IMAGE_RULE),
        ):
            docs, pod = self.workload(profile)
            for image, expected in (
                (own + good, []),
                (own + wrong_form, [rule]),
                *((image, [rule]) for image in bad),
            ):
                with self.subTest(profile=profile, image=image):
                    pod["containers"][0]["image"] = image
                    self.assertEqual(self.refusals(marked(docs[0])), expected)

    def test_workloads_of_one_service_share_its_image_and_nothing_else(self):
        own, api = REGISTRY + "/checkout", REGISTRY + "/checkout--api"
        for profile, good, rule in (
            ("http", TAG, IMAGE_RULE),
            ("worker", TAG, IMAGE_RULE),
            ("job", DIGEST, BATCH_IMAGE_RULE),
            ("cronjob", DIGEST, BATCH_IMAGE_RULE),
        ):
            docs, pod = self.workload(profile, "checkout--api", own + good)
            for image, expected in (
                (own + good, []),
                # Its name in the cluster is not an image, and neither is a part of it.
                (api + good, [rule]),
                (REGISTRY + "/api" + good, [rule]),
                (REGISTRY + "/checkout-api" + good, [rule]),
                (REGISTRY + "/check" + good, [rule]),
                (REGISTRY + "/hello-world" + good, [rule]),
                (own + "/api" + good, [rule]),
            ):
                with self.subTest(profile=profile, image=image):
                    pod["containers"][0]["image"] = image
                    self.assertEqual(self.refusals(marked(docs[0])), expected)

    def test_one_workload_cannot_act_as_another_of_the_same_service(self):
        image = REGISTRY + "/checkout"
        (job,), _ = self.workload("job", "checkout--migrate", image + DIGEST)
        self.assertEqual(self.refusals(marked(job)), [])
        # The web service's folder asks for the migration job, or for its account.
        for sender in ("orders-checkout--api", "orders-checkout", "orders-checkout--migrate-x"):
            with self.subTest(sender=sender):
                self.assertEqual(self.refusals(marked(job, sender)), [BATCH_RULE])
        (deployment, _), pod = self.workload("http", "checkout--api", image + TAG)
        self.assertEqual(self.refusals(marked(deployment)), [])
        pod["serviceAccountName"] = "checkout--migrate"
        self.assertEqual(self.refusals(marked(deployment)), [IMAGE_RULE])
        # Renaming the object to match the account does not help either.
        deployment["metadata"]["name"] = "checkout--migrate"
        deployment["spec"]["template"]["metadata"]["labels"]["app.kubernetes.io/name"] = "checkout--migrate"
        self.assertEqual(self.refusals(marked(deployment, "orders-checkout--api")), [OWNER_RULE])

    def test_the_default_identity_is_refused(self):
        # Every namespace has this ServiceAccount, so nobody has to register it.
        for profile, rule in (
            ("worker", IMAGE_RULE),
            ("job", BATCH_IMAGE_RULE),
            ("cronjob", BATCH_IMAGE_RULE),
        ):
            with self.subTest(profile=profile):
                (obj,), _ = self.workload(profile, "default")
                self.assertEqual(self.refusals(marked(obj)), [rule])

    def test_a_workload_runs_as_itself_without_credentials(self):
        for profile in ("worker", "job", "cronjob"):
            batch = profile != "worker"
            image = BATCH_IMAGE_RULE if batch else IMAGE_RULE
            for change, rules in (
                (
                    lambda pod: pod.update(serviceAccountName="other"),
                    [BATCH_RULE, BATCH_IMAGE_RULE] if batch else [IMAGE_RULE],
                ),
                (lambda pod: pod["containers"].append(deepcopy(pod["containers"][0])), [image]),
                (lambda pod: pod.update(automountServiceAccountToken=True), [SECRET_RULE]),
                (lambda pod: pod.pop("automountServiceAccountToken"), [SECRET_RULE]),
                (lambda pod: pod.update(volumes=[{"name": "x"}]), [SECRET_RULE]),
                (lambda pod: pod.update(initContainers=[{}]), [SECRET_RULE]),
                (
                    lambda pod: pod["containers"][0].update(envFrom=[{"secretRef": {"name": "x"}}]),
                    [SECRET_RULE],
                ),
                (
                    lambda pod: pod["containers"][0].update(env=[{"name": "X", "valueFrom": {}}]),
                    [SECRET_RULE],
                ),
            ):
                with self.subTest(profile=profile, rules=rules):
                    (obj,), pod = self.workload(profile)
                    change(pod)
                    self.assertEqual(self.refusals(marked(obj)), rules)
        (obj,), _ = self.workload("worker")
        obj["spec"]["template"]["metadata"]["labels"]["app.kubernetes.io/name"] = "other"
        self.assertEqual(self.refusals(marked(obj)), [LABEL_RULE])

    def test_a_service_is_internal_and_points_at_itself(self):
        for change in (
            {"type": "LoadBalancer"},
            {"type": "NodePort"},
            {"externalIPs": ["192.0.2.1"]},
            {"externalName": "example.invalid"},
            {"selector": {"app.kubernetes.io/name": "other"}},
        ):
            with self.subTest(change=change):
                (_, service), _ = self.workload("http")
                service["spec"].update(change)
                self.assertEqual(self.refusals(marked(service)), [SERVICE_RULE])

    def test_batch_limits(self):
        for profile in ("job", "cronjob"):
            for change in (
                lambda spec: spec.update(parallelism=2),
                lambda spec: spec.update(completions=2),
                lambda spec: spec.update(backoffLimit=4),
                lambda spec: spec.update(activeDeadlineSeconds=3601),
                lambda spec: spec.pop("activeDeadlineSeconds"),
                lambda spec: spec["template"]["spec"].update(restartPolicy="OnFailure"),
                lambda spec: spec["template"]["metadata"].update(
                    labels={"app.kubernetes.io/name": "other"}
                ),
            ):
                with self.subTest(profile=profile):
                    (obj,), _ = self.workload(profile)
                    spec = obj["spec"]
                    if profile == "cronjob":
                        spec = spec["jobTemplate"]["spec"]
                    change(spec)
                    self.assertEqual(self.refusals(marked(obj)), [BATCH_IMAGE_RULE])
        (cron,), _ = self.workload("cronjob")
        cron["spec"]["concurrencyPolicy"] = "Allow"
        self.assertEqual(self.refusals(marked(cron)), [BATCH_RULE])

    def test_a_scheduled_job_needs_its_controller_and_its_cronjob(self):
        (cron,), _ = self.workload("cronjob")

        def job(job_name="hello-world-1", **owner):
            cronjob = {
                "apiVersion": "batch/v1",
                "kind": "CronJob",
                "name": "hello-world",
                "controller": True,
            }
            return {
                "apiVersion": "batch/v1",
                "kind": "Job",
                "metadata": {
                    "name": job_name,
                    "namespace": "orders",
                    "ownerReferences": [cronjob | owner],
                },
                "spec": cron["spec"]["jobTemplate"]["spec"],
            }

        self.assertEqual(self.refusals(job(), CONTROLLER), [])
        # Kubernetes updates each Job when its CronJob is deleted. Refused, that never ends.
        self.assertEqual(self.refusals(job(), CLEANUP), [])
        self.assertEqual(self.refusals(job("other-1"), CLEANUP), [BATCH_RULE])
        self.assertEqual(self.refusals(job()), [BATCH_RULE])
        # The mark of the CronJob's own Application does not help a hand-made Job.
        self.assertEqual(self.refusals(marked(job(), "orders-hello-world")), [BATCH_RULE])
        orphan = job()
        del orphan["metadata"]["ownerReferences"]
        for bad in (
            orphan,
            job("other-1"),
            job(name="other"),
            job(kind="ReplicaSet"),
            job(controller=False),
        ):
            with self.subTest(metadata=bad["metadata"]):
                self.assertEqual(self.refusals(bad, CONTROLLER), [BATCH_RULE])

    def test_pods_follow_the_image_rule_when_a_domain_uses_secrets(self):
        self.assertNotIn("pods", self.policies)
        policy = rules_with_secrets()["pods"]
        volumes, mounts = references("orders", "hello-world", ["hello-world-app"])
        owner = {"apiVersion": "apps/v1", "kind": "ReplicaSet", "controller": True}
        user = "system:serviceaccount:kube-system:replicaset-controller"

        def pod_of(image, owner=owner):
            _, pod = self.workload("worker", image=image)
            pod["volumes"] = volumes
            pod["containers"][0]["volumeMounts"] = mounts
            metadata = {
                "labels": {"app.kubernetes.io/name": "hello-world"},
                "ownerReferences": [owner],
            }
            return {"metadata": metadata, "spec": pod}

        for image, username, allowed in (
            (REGISTRY + "/hello-world" + TAG, user, True),
            (REGISTRY + "/hello-world" + DIGEST, user, True),
            (REGISTRY + "/hello-world:latest", user, False),
            (REGISTRY + "/other" + TAG, user, False),
            (REGISTRY + "/other" + DIGEST, user, False),
            (REGISTRY + "/hello-world" + TAG, "reviewer", False),
        ):
            with self.subTest(image=image, username=username):
                self.assertEqual(permitted(policy, pod_of(image), username), allowed)
        image = REGISTRY + "/hello-world" + TAG
        self.assertFalse(permitted(policy, pod_of(image, dict(owner, kind="Node")), user))
        two = pod_of(image)
        two["spec"]["containers"].append(deepcopy(two["spec"]["containers"][0]))
        self.assertFalse(permitted(policy, two, user))


if __name__ == "__main__":
    unittest.main()
