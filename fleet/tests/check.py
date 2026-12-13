"""Render trusted and rejected development registrations without a Kubernetes cluster."""

import json
import os
from pathlib import Path
import subprocess
import unittest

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
BASE = {
    "controllerRevision": "",
    "platformProjectId": PLATFORM,
    "approvedDomains": [DOMAIN],
    "releases": [RELEASE],
}


def render(values, *, invalid=False):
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


class Fleet(unittest.TestCase):
    def test_platform_controllers(self):
        revision = "a" * 40
        apps = select(render(dict(BASE, controllerRevision=revision)), "Application")
        self.assertEqual(len(apps), 3)
        platform = {a["spec"]["source"]["path"]: a["spec"] for a in apps if a["spec"]["project"] == "default"}
        self.assertEqual(set(platform), {"fleet/observability", "fleet/secrets"})
        for spec in platform.values():
            self.assertEqual(spec["source"]["targetRevision"], revision)
            self.assertEqual(spec["source"]["repoURL"], "https://github.com/platform-factory/platform-config.git")
            self.assertFalse(spec["syncPolicy"]["automated"]["prune"])
        self.assertEqual(platform["fleet/secrets"]["source"]["directory"]["include"], "install.yaml")
        collector = platform["fleet/observability"]
        self.assertEqual(collector["destination"]["namespace"], "observability")
        self.assertEqual(collector["source"]["helm"]["valuesObject"],
                         {"enabled": True, "allowHelloWorld": False, "export": {}})
        render(dict(BASE, controllerRevision="main"), invalid=True)
        render(dict(BASE, approvedDomains=[dict(DOMAIN, name="observability")], releases=[]), invalid=True)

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
                    dict(DOMAIN, groupEmail="orders@example.invalid"),
                    dict(DOMAIN, name="customers", projectId="example-dev-customers"),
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
                "repoURL": "https://github.com/platform-factory/hello-world",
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
        self.assertFalse(spec["syncPolicy"]["automated"]["prune"])
        self.assertTrue(spec["syncPolicy"]["automated"]["selfHeal"])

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
                    dict(BASE, approvedDomains=[DOMAIN | override], releases=[]),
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
