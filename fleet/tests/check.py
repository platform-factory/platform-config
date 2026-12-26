"""Render trusted and rejected placements without a Kubernetes cluster."""

import json
import os
import subprocess
import unittest
from pathlib import Path

import yaml

CHART = Path(__file__).resolve().parents[1] / "dev"
DOMAIN = {"name": "orders", "projectId": "example-dev-orders", "ready": True}
PLATFORM = "example-dev-platform"
IMAGE = (
    f"us-central1-docker.pkg.dev/{PLATFORM}/workloads/hello-world@sha256:" + "1" * 64
)
RELEASE = {
    "domain": "orders",
    "name": "hello-world",
    "repositoryId": "12345",
    "revision": "deadbeef" * 5,
    "approved": True,
    "image": IMAGE,
}

# Synthetic registration inputs for chart tests only. Real consumers must pass
# an independent handoff, never derive a binding from a proposed release.
OWNER = "example-enterprise"


def bound_domain(domain, releases):
    name = domain["name"]
    return dict(
        domain,
        ownerGroup=name + "-engineering",
        bindings=[
            {
                "name": r["name"],
                "profile": r.get("profile", "http"),
                "repository": OWNER + "/" + r["name"],
                "repositoryId": r["repositoryId"],
                "registryRevision": "a" * 40,
                "registrationRevision": "b" * 40,
            }
            for r in releases
            if r["domain"] == name
        ],
    )


BASE = {
    "gitOwner": OWNER,
    "controllerRevision": "",
    "platformProjectId": PLATFORM,
    "approvedDomains": [bound_domain(DOMAIN, [RELEASE])],
    "releases": [RELEASE],
}


def render(values, *, invalid=False, value_file=None):
    proc = subprocess.run(
        [
            os.getenv("HELM", "helm"),
            "template",
            "test",
            str(CHART),
            "--namespace",
            "argocd",
            "--kube-version",
            "1.34.0",
            *(["-f", str(value_file)] if value_file else []),
            "-f",
            "-",
        ],
        input=json.dumps(values),
        text=True,
        capture_output=True,
        check=False,
    )
    if invalid:
        if proc.returncode == 0:
            raise AssertionError(f"Unexpected success: {values}")
        if "schema" not in proc.stderr and "execution error" not in proc.stderr:
            raise AssertionError(proc.stderr)
        return None
    if proc.returncode:
        raise AssertionError(proc.stderr)
    return list(filter(None, yaml.safe_load_all(proc.stdout)))


def select(objects, kind):
    return [obj for obj in objects if obj["kind"] == kind]


def placement(environment):
    suffix = {"development": "dev", "staging": "staging", "production": "prod"}[
        environment
    ]
    return {
        "environment": environment,
        "gitOwner": OWNER,
        "platformProjectId": f"example-{suffix}-platform",
        "approvedDomains": [
            bound_domain(dict(DOMAIN, projectId=f"example-{suffix}-orders"), [RELEASE])
        ],
    }


def registration(name, profile, repository_id, domain="orders"):
    return dict(
        RELEASE,
        domain=domain,
        name=name,
        profile=profile,
        repositoryId=str(repository_id),
        image=IMAGE.replace("hello-world", name),
    )


class Placements(unittest.TestCase):
    def test_explicit_environment_selection(self):
        for env, overlay in (("staging", "staging"), ("production", "prod")):
            with self.subTest(environment=env):
                child = placement(env)
                path = CHART / f"values-{env}.yaml"
                # The real handoff must clear both development defaults.
                config = yaml.safe_load(path.read_text())
                self.assertEqual(config["releaseEnvironment"], env)
                self.assertEqual(config["controllerRevision"], "")
                self.assertIn("releases", config)
                for entry in config["releases"]:
                    self.assertEqual(entry["environment"], env)
                render(child, invalid=True)
                render(placement("development"), value_file=path, invalid=True)
                blank = render(dict(child, releases=[]), value_file=path)
                self.assertFalse(select(blank, "Application"))
                self.assertFalse(select(blank, "ServiceAccount"))
                release = dict(RELEASE, environment=env, profile="http")
                docs = render(dict(child, releases=[release]), value_file=path)
                (app,) = select(docs, "Application")
                self.assertEqual(app["spec"]["source"]["path"], "k8s/" + overlay)
                self.assertEqual(
                    app["spec"]["source"]["targetRevision"], RELEASE["revision"]
                )
                annotations = app["metadata"]["annotations"]
                self.assertEqual(annotations["platform.thecloudgeek.io/image"], IMAGE)
                self.assertEqual(
                    annotations["platform.thecloudgeek.io/repository-id"],
                    RELEASE["repositoryId"],
                )
                self.assertNotIn("automated", app["spec"]["syncPolicy"])
                (ns,) = select(docs, "Namespace")
                self.assertEqual(
                    ns["metadata"]["labels"]["platform.thecloudgeek.io/environment"],
                    env,
                )
                (account,) = select(docs, "ServiceAccount")
                self.assertEqual(
                    account["metadata"]["annotations"][
                        "platform.thecloudgeek.io/workload-pool"
                    ],
                    child["platformProjectId"] + ".svc.id.goog",
                )
                for bad in (
                    {"releases": [RELEASE]},
                    {"platformProjectId": PLATFORM},
                    {"approvedDomains": [DOMAIN]},
                    {"controllerRevision": "a" * 40},
                ):
                    render(child | bad, invalid=True, value_file=path)

    def test_multi_domain_profiles(self):
        worker = registration("processing", "worker", 27)
        job = registration("settlement", "job", 28)
        cron = registration("summary", "cronjob", 29)
        other = registration("capture", "http", 30, "payments")
        docs = render(
            dict(
                BASE,
                releases=[RELEASE, worker, job, cron, other],
                approvedDomains=[
                    bound_domain(DOMAIN, [RELEASE, worker, job, cron]),
                    bound_domain(
                        dict(DOMAIN, name="payments", projectId="example-dev-payments"),
                        [other],
                    ),
                ],
            )
        )
        expected = {
            "orders-hello-world": {"Deployment", "Service"},
            "orders-processing": {"Deployment"},
            "orders-settlement": {"Job"},
            "orders-summary": {"CronJob"},
            "payments-capture": {"Deployment", "Service"},
        }
        apps = {a["metadata"]["name"]: a["spec"] for a in select(docs, "Application")}
        self.assertEqual(apps.keys(), expected.keys())
        self.assertNotIn("automated", apps["orders-settlement"]["syncPolicy"])
        for project in select(docs, "AppProject"):
            key = project["metadata"]["name"]
            spec = project["spec"]
            self.assertEqual(
                {x["kind"] for x in spec["namespaceResourceWhitelist"]}, expected[key]
            )
            self.assertEqual(spec["sourceRepos"], [apps[key]["source"]["repoURL"]])
            self.assertEqual(spec["destinations"], [apps[key]["destination"]])
            self.assertEqual(apps[key]["destination"]["namespace"], key.split("-")[0])
        policies = {
            p["metadata"]["name"].split(".platform.")[0]: p["spec"]
            for p in select(docs, "ValidatingAdmissionPolicy")
        }
        self.assertEqual(len(policies), 6)
        self.assertEqual(len(select(docs, "ValidatingAdmissionPolicyBinding")), 6)
        for key, approved in (
            ("deployments.orders", [RELEASE, worker]),
            ("deployments.payments", [other]),
            ("jobs.orders", [job, cron]),
        ):
            spec = policies[key]
            images = next(v for v in spec["variables"] if v["name"] == "images")
            self.assertEqual(
                json.loads(images["expression"]),
                {r["name"]: r["image"] for r in approved},
            )
            self.assertIn("envFrom", str(spec["validations"]))
            self.assertIn("valueFrom", str(spec["validations"]))
        self.assertNotIn("processing", str(policies["services.orders"]))
        self.assertNotIn("hello-world", str(policies["services.payments"]))
        self.assertIn("cronjob-controller", str(policies["jobs.orders"]))

    def test_reused_workload_and_repository_ids_are_denied(self):
        for r in (
            registration("other", "worker", RELEASE["repositoryId"]),
            registration("hello-world", "worker", 22),
            registration("default", "http", 23),
            registration("orders", "http", 24),
            registration("invalid", "vm", 25),
            dict(registration("worker", "worker", 26), image=IMAGE),
        ):
            with self.subTest(release=r):
                render(dict(BASE, releases=[RELEASE, r]), invalid=True)


class Fleet(unittest.TestCase):
    def test_platform_controllers(self):
        revision = "a" * 40
        controllers = {
            "environment": "development",
            "observabilityRevision": revision,
            "secretsRevision": revision,
        }
        apps = select(render(dict(BASE, controllers=controllers)), "Application")
        self.assertEqual(len(apps), 3)
        platform = {
            a["spec"]["source"]["path"]: a["spec"]
            for a in apps
            if a["spec"]["project"] == "default"
        }
        self.assertEqual(
            set(platform), {"fleet/observability", "fleet/secrets/bootstrap"}
        )
        for spec in platform.values():
            self.assertEqual(spec["source"]["targetRevision"], revision)
            self.assertEqual(
                spec["source"]["repoURL"],
                f"https://github.com/{OWNER}/platform-config.git",
            )
            self.assertNotIn("automated", spec["syncPolicy"])
        self.assertEqual(
            platform["fleet/secrets/bootstrap"]["source"]["helm"]["valuesObject"],
            {"environment": "development", "domains": ["orders"]},
        )
        collector = platform["fleet/observability"]
        self.assertEqual(collector["destination"]["namespace"], "observability")
        self.assertEqual(
            collector["source"]["helm"]["valuesObject"],
            {"enabled": True, "allowHelloWorld": False, "export": {}},
        )
        render(dict(BASE, controllerRevision="main"), invalid=True)
        render(
            dict(
                BASE, approvedDomains=[dict(DOMAIN, name="observability")], releases=[]
            ),
            invalid=True,
        )

    def test_empty_root(self):
        # Explicitly empty release selection also works after activation in Git.
        self.assertEqual(render({"releases": []}), [])

    def test_ready_domain_no_grant_or_workload_by_default(self):
        objects = render(dict(BASE, releases=[]))
        self.assertEqual(len(objects), 8)
        for kind in (
            "Role",
            "RoleBinding",
            "Application",
            "ServiceAccount",
            "AppProject",
        ):
            self.assertFalse(select(objects, kind))
        policies = select(objects, "ValidatingAdmissionPolicy")
        self.assertEqual(len(policies), 2)
        for policy in policies:
            self.assertEqual(policy["spec"]["validations"][0]["expression"], "false")
        (namespace,) = select(objects, "Namespace")
        self.assertEqual(
            namespace["metadata"]["labels"]["pod-security.kubernetes.io/enforce"],
            "restricted",
        )
        self.assertIn(
            "Delete=false",
            namespace["metadata"]["annotations"]["argocd.argoproj.io/sync-options"],
        )
        (quota,) = select(objects, "ResourceQuota")
        self.assertEqual(quota["spec"]["hard"]["services.loadbalancers"], "0")
        default, allow = select(objects, "NetworkPolicy")
        self.assertEqual(
            default["spec"], {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}
        )
        self.assertNotIn("ingress", allow["spec"])
        self.assertNotIn("0.0.0.0/0", str(allow))

    def test_group_is_scoped_to_one_domain(self):
        objects = render(
            dict(
                BASE,
                approvedDomains=[
                    bound_domain(
                        dict(DOMAIN, groupEmail="orders@example.invalid"), [RELEASE]
                    ),
                    bound_domain(
                        dict(
                            DOMAIN, name="customers", projectId="example-dev-customers"
                        ),
                        [],
                    ),
                ],
            )
        )
        (role,) = select(objects, "Role")
        (binding,) = select(objects, "RoleBinding")
        self.assertEqual(binding["metadata"]["namespace"], "orders")
        self.assertEqual(binding["subjects"][0]["name"], "orders@example.invalid")
        self.assertEqual(binding["roleRef"]["kind"], "Role")
        self.assertEqual(binding["roleRef"]["name"], role["metadata"]["name"])
        for rule in role["rules"]:
            self.assertEqual(set(rule["verbs"]), {"get", "list", "watch"})
            self.assertTrue(
                set(rule["resources"]).isdisjoint(
                    {"*", "secrets", "pods/exec", "pods/portforward"}
                )
            )
        self.assertEqual(len(select(objects, "Application")), 1)
        self.assertEqual(len(select(objects, "Namespace")), 2)
        self.assertEqual(len(select(objects, "ValidatingAdmissionPolicyBinding")), 4)

    def test_release_identity_and_admission(self):
        objects = render(BASE)
        (account,) = select(objects, "ServiceAccount")
        self.assertEqual(account["metadata"]["namespace"], "orders")
        self.assertEqual(account["metadata"]["name"], "hello-world")
        self.assertFalse(account["automountServiceAccountToken"])
        attrs = account["metadata"]["annotations"]
        self.assertEqual(
            attrs["platform.thecloudgeek.io/domain-project"], DOMAIN["projectId"]
        )
        self.assertEqual(
            attrs["platform.thecloudgeek.io/workload-pool"], f"{PLATFORM}.svc.id.goog"
        )
        self.assertNotIn("iam.gke.io/gcp-service-account", attrs)
        policies = {
            p["metadata"]["name"]: p["spec"]
            for p in select(objects, "ValidatingAdmissionPolicy")
        }
        self.assertEqual(len(policies), 2)
        for binding in select(objects, "ValidatingAdmissionPolicyBinding"):
            spec = binding["spec"]
            self.assertEqual(spec["validationActions"], ["Deny"])
            self.assertEqual(
                spec["matchResources"]["namespaceSelector"]["matchLabels"],
                {"kubernetes.io/metadata.name": "orders"},
            )
            policy = policies[spec["policyName"]]
            self.assertEqual(policy["failurePolicy"], "Fail")
            if spec["policyName"].startswith("deployments."):
                self.assertEqual(
                    json.loads(policy["variables"][1]["expression"]),
                    {"hello-world": IMAGE},
                )
                self.assertIn(
                    "serviceAccountName", policy["validations"][0]["expression"]
                )

    def test_pinned_argo_destination(self):
        objects = render(BASE)
        (project,) = select(objects, "AppProject")
        (app,) = select(objects, "Application")
        spec = app["spec"]
        self.assertEqual(
            spec["source"],
            {
                "path": "k8s/dev",
                "repoURL": f"https://github.com/{OWNER}/hello-world",
                "targetRevision": RELEASE["revision"],
            },
        )
        self.assertEqual(project["spec"]["sourceRepos"], [spec["source"]["repoURL"]])
        self.assertEqual(project["spec"]["destinations"], [spec["destination"]])
        self.assertEqual(spec["project"], project["metadata"]["name"])
        self.assertEqual(
            spec["destination"],
            {"server": "https://kubernetes.default.svc", "namespace": "orders"},
        )
        self.assertEqual(
            project["spec"]["clusterResourceBlacklist"], [{"kind": "*", "group": "*"}]
        )
        self.assertEqual(
            {x["kind"] for x in project["spec"]["namespaceResourceWhitelist"]},
            {"Service", "Deployment"},
        )
        self.assertNotIn("automated", spec["syncPolicy"])

    def test_follow_main(self):
        tracked = dict(RELEASE, revision="main", image=IMAGE.split("@")[0])
        for env, overlay in (
            ("development", "dev"),
            ("staging", "staging"),
            ("production", "prod"),
        ):
            with self.subTest(environment=env):
                path = CHART / f"values-{env}.yaml" if env != "development" else None
                docs = render(
                    dict(placement(env), releases=[dict(tracked, environment=env)]),
                    value_file=path,
                )
                (app,) = select(docs, "Application")
                self.assertEqual(app["spec"]["source"]["targetRevision"], "main")
                self.assertEqual(app["spec"]["source"]["path"], "k8s/" + overlay)
                self.assertEqual(
                    app["spec"]["syncPolicy"]["automated"], {"selfHeal": True}
                )
        # A tag with a pinned revision, a digest with main and repeated Jobs are refused.
        for bad in (
            dict(RELEASE, image=tracked["image"]),
            dict(tracked, image=IMAGE),
            dict(tracked, image=tracked["image"] + ":latest"),
            dict(tracked, revision="feature"),
            dict(tracked, profile="job"),
            dict(tracked, profile="cronjob"),
        ):
            with self.subTest(release=bad):
                render(
                    dict(BASE, approvedDomains=[bound_domain(DOMAIN, [bad])], releases=[bad]),
                    invalid=True,
                )

    def test_linked_workload_service_account(self):
        email = "hello-world@example-dev-orders.iam.gserviceaccount.com"
        objects = render(
            dict(BASE, releases=[dict(RELEASE, serviceAccountEmail=email)])
        )
        (account,) = select(objects, "ServiceAccount")
        self.assertEqual(
            account["metadata"]["annotations"]["iam.gke.io/gcp-service-account"], email
        )

    def test_reject_unsafe_targets(self):
        for values in [
            dict(BASE, environment="production"),
            dict(BASE, platformProjectId=""),
            dict(BASE, approvedDomains=[]),
            dict(BASE, projectId=PLATFORM),
            dict(BASE, approvedDomains=[DOMAIN, DOMAIN]),
            dict(BASE, approvedDomains=[DOMAIN, dict(DOMAIN, name="another")]),
            dict(
                BASE,
                approvedDomains=[
                    DOMAIN,
                    dict(DOMAIN, projectId="example-dev-duplicate"),
                ],
            ),
            dict(BASE, releases=[RELEASE, RELEASE]),
        ]:
            with self.subTest(values=values):
                render(values, invalid=True)
        for override in [
            {"name": "argocd"},
            {"name": "default"},
            {"name": "kube-system"},
            {"name": "kgateway-system"},
            {"name": "istio-system"},
            {"name": "edge"},
            {"name": "bad!"},
            {"ready": False},
            {"ready": "true"},
            {"projectId": PLATFORM},
            {"projectId": ""},
            {"groupEmail": "not-a-group"},
            {"projectId": "../escape"},
            {"roles": ["admin"]},
        ]:
            with self.subTest(override=override):
                render(
                    dict(
                        BASE,
                        approvedDomains=[bound_domain(DOMAIN, []) | override],
                        releases=[],
                    ),
                    invalid=True,
                )
        for override in [
            {"domain": "payments"},
            {"name": "other"},
            {"approved": False},
            {"image": "unapproved@sha256:" + "1" * 64},
            {"repositoryId": 1},
            {"repositoryId": "0"},
            {"revision": "main"},
            {"image": "hello:latest"},
            {
                "serviceAccountEmail": "hello-world@other-project.iam.gserviceaccount.com"
            },
            {"source": {"repoURL": "https://example.invalid"}},
            {"replicas": 100},
        ]:
            with self.subTest(override=override):
                render(dict(BASE, releases=[RELEASE | override]), invalid=True)
        for key in ("revision", "approved", "repositoryId", "image"):
            with self.subTest(key=key):
                partial = RELEASE.copy()
                del partial[key]
                render(dict(BASE, releases=[partial]), invalid=True)


if __name__ == "__main__":
    unittest.main()
