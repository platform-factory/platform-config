"""Render the fleet chart and its services without a Kubernetes cluster."""

import json
import os
import re
import subprocess
import tempfile
import unittest
from collections import Counter
from copy import deepcopy
from pathlib import Path

import yaml

CHART = Path(__file__).resolve().parents[1] / "dev"
# The tests bring their own environments and paths, so they also pass in a fork with
# other names. test_paths.py checks the real ones in dev/values.yaml.
EXAMPLE = {
    "environments": {
        "development": {"folder": "dev", "production": False},
        "staging": {"folder": "staging", "production": False},
        "production": {"folder": "prod", "production": True},
    },
    "paths": {"reference@1": ["development", "staging", "production"]},
}
DOMAIN = {"name": "orders", "projectId": "example-dev-orders", "ready": True}
PLATFORM = "example-dev-platform"
REGISTRY = "us-central1-docker.pkg.dev/example-mgmt/workloads"
TAG = ":a1b2c3d4e5f6-20260101T090000Z"
DIGEST = "@sha256:" + "1" * 64
# What a web service or worker names: the tag for people, then the digest that the cluster pulls by.
RELEASE = TAG + DIGEST
ENVIRONMENTS = {"development": "dev", "staging": "staging", "production": "prod"}
PATH_VERSION = "reference@1"
SERVICE = {
    "domain": "orders",
    "name": "hello-world",
    "repositoryId": "12345",
    "profile": "http",
    "image": f"{REGISTRY}/hello-world{RELEASE}",
}

# Synthetic registration inputs for chart tests only. Real clusters get their
# domains and bindings from management.
OWNER = "example-enterprise"


def bound_domain(domain, services):
    name = domain["name"]
    return dict(
        domain,
        ownerGroup=name + "-engineering",
        bindings=[
            {
                "name": s["name"],
                "profile": s["profile"],
                "repository": OWNER + "/" + s["name"],
                "repositoryId": s["repositoryId"],
                "registryRevision": "a" * 40,
                "registrationRevision": "b" * 40,
            }
            for s in services
            if s["domain"] == name
        ],
    )


BASE = {
    "gitOwner": OWNER,
    "controllerRevision": "",
    "platformProjectId": PLATFORM,
    "approvedDomains": [bound_domain(DOMAIN, [SERVICE])],
    "workloadRegistry": REGISTRY,
}


def nobody_sends(values):
    """No environment sends to shared-prod, or has a security tool, unless the test says so. The real settings may switch one on."""
    values = deepcopy(values)
    real = yaml.safe_load((CHART / "values.yaml").read_text()).get("security") or {}
    asked = values.get("security") or {}
    # Helm adds the real line to the test's line, so empty each real setting that the test leaves out.
    values["security"] = {env: dict.fromkeys(real.get(env) or {}) | asked[env] if env in asked else None for env in real | asked}
    senders = values.setdefault("connection", {}).setdefault("senders", {})
    for name in yaml.safe_load((CHART / "values.yaml").read_text())["connection"]["senders"]:
        senders.setdefault(name, {}).setdefault("collector", "")
    return values


def template(chart, values, *, files=(), name="test", namespace="argocd", invalid=False, as_it_is=False):
    """Run Helm. The files come first, so the values win, as in Argo CD."""
    if Path(chart).resolve() == CHART.resolve() and not as_it_is:
        values = nobody_sends(values)
    command = [os.getenv("HELM", "helm"), "template", name, str(chart)]
    command += ["--namespace", namespace, "--kube-version", "1.34.0"]
    for file in files:
        command += ["-f", str(file)]
    proc = subprocess.run(
        [*command, "-f", "-"],
        input=json.dumps(values),
        text=True,
        capture_output=True,
        check=False,
    )
    if invalid:
        if proc.returncode == 0:
            raise AssertionError(f"Unexpected success: {values}")
        if not any(
            reason in proc.stderr
            for reason in ("schema", "execution error", "failed to parse")
        ):
            raise AssertionError(proc.stderr)
        return proc.stderr
    if proc.returncode:
        raise AssertionError(proc.stderr)
    return list(filter(None, yaml.safe_load_all(proc.stdout)))


def only(installation):
    """These environments and paths and no others. Helm adds a list to the chart's own, so
    take out the chart's other names."""
    chart = yaml.safe_load((CHART / "values.yaml").read_text())
    return {
        key: {name: None for name in chart[key]} | installation[key]
        for key in ("environments", "paths")
    }


def render(values, *, invalid=False, value_file=None):
    files = [value_file] if value_file else []
    # What a test gives is added to the example, as Helm would add it to the chart's own.
    lists = {key: EXAMPLE[key] | values.get(key, {}) for key in EXAMPLE}
    values = {"environment": "development"} | values | only(lists)
    return template(CHART, values, files=files, invalid=invalid)


def generated(root, path):
    """The Application that the chart's ApplicationSet makes for one platform-apps file.

    This stands in for Argo CD's generator. It knows only the file's path, so an
    ApplicationSet that starts to read a file's contents fails here.
    """
    (services,) = [
        a for a in select(root, "ApplicationSet") if a["metadata"]["name"] == "services"
    ]
    folder, _, filename = path.rpartition("/")
    known = {
        "{{ .path.path }}": folder,
        "{{ .path.filename }}": filename,
        "{{ index .path.segments 0 }}": folder.split("/")[0],
        '{{ trimSuffix ".yaml" .path.filename }}': filename.removesuffix(".yaml"),
    }

    def fill(value):
        if isinstance(value, dict):
            return {k: fill(v) for k, v in value.items()}
        if isinstance(value, list):
            return [fill(v) for v in value]
        if isinstance(value, str):
            return re.sub("{{.*?}}", lambda match: known[match[0]], value)
        return value

    return fill(services["spec"]["template"])


def render_file(root, path, contents, *, invalid=False):
    """Render one platform-apps file the way its generated Application does."""
    app = generated(root, path)
    chart, files = app["spec"]["sources"]
    helm = chart["helm"]
    # Refuse any other Helm input, because this function would ignore it.
    if helm.keys() != {"releaseName", "valueFiles", "valuesObject"}:
        raise AssertionError(f"Unexpected Helm inputs {sorted(helm)}")
    if helm["valueFiles"] != [f"${files['ref']}/{path}"]:
        raise AssertionError(f"Unexpected value files {helm['valueFiles']}")
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "service.yaml"
        file.write_text(contents)
        return template(
            CHART.parents[1] / chart["path"],
            helm["valuesObject"],
            files=[file],
            name=helm["releaseName"],
            namespace=app["spec"]["destination"]["namespace"],
            invalid=invalid,
        )


def service_file(service, **changes):
    """The contents of a platform-apps file for a service with one workload."""
    fields = {
        "repositoryId": service["repositoryId"],
        "pathVersion": PATH_VERSION,
        "state": "active",
        "workloads": {service["name"]: {"profile": service["profile"]}},
    }
    return yaml.safe_dump(fields | changes)


def render_services(root, *services):
    """What the clusters get for these services, besides the fleet chart's own objects."""
    return [
        obj
        for s in services
        for obj in render_file(root, f"{s['domain']}/{s['name']}.yaml", service_file(s))
    ]


def select(objects, kind):
    return [obj for obj in objects if obj["kind"] == kind]


def names(objects, kind):
    return {obj["metadata"]["name"] for obj in select(objects, kind)}


def placement(environment):
    prefix = f"example-{ENVIRONMENTS[environment]}-"
    return {
        "environment": environment,
        "gitOwner": OWNER,
        "platformProjectId": prefix + "platform",
        "approvedDomains": [
            bound_domain(dict(DOMAIN, projectId=prefix + "orders"), [SERVICE])
        ],
        "workloadRegistry": REGISTRY,
    }


def values_file(environment):
    """The file management selects for a cluster. Development uses the defaults."""
    if environment == "development":
        return None
    return CHART / f"values-{environment}.yaml"


def registration(name, profile, repository_id, domain="orders"):
    # A web service or worker names a release tag and its digest, a job names the digest alone.
    version = RELEASE if profile in ("http", "worker") else DIGEST
    return {
        "domain": domain,
        "name": name,
        "profile": profile,
        "repositoryId": str(repository_id),
        "image": f"{REGISTRY}/{name}{version}",
    }


POLICIES = ("deployments", "services", "jobs", "cronjobs")
# Every cluster has this rule, with or without domains. See garbage-collector.yaml.
COLLECTOR = "deny-garbage-collector-proxy"


def policy_names(*domains):
    return {f"{p}.{d}.platform.thecloudgeek.io" for p in POLICIES for d in domains}


class Placements(unittest.TestCase):
    def test_explicit_environment_selection(self):
        for env in ("staging", "production"):
            with self.subTest(environment=env):
                child = placement(env)
                path = values_file(env)
                config = yaml.safe_load(path.read_text())
                self.assertEqual(
                    config, {"releaseEnvironment": env, "controllerRevision": ""}
                )
                render(child, invalid=True)
                render(placement("development"), value_file=path, invalid=True)
                docs = render(child, value_file=path)
                (ns,) = select(docs, "Namespace")
                self.assertEqual(
                    ns["metadata"]["labels"]["platform.thecloudgeek.io/environment"],
                    env,
                )
                for bad in (
                    {"platformProjectId": PLATFORM},
                    {"approvedDomains": [bound_domain(DOMAIN, [])]},
                    {"controllerRevision": "a" * 40},
                ):
                    render(child | bad, invalid=True, value_file=path)

    def test_service_in_each_environment(self):
        for env, overlay in ENVIRONMENTS.items():
            with self.subTest(environment=env):
                child = placement(env)
                root = render(child, value_file=values_file(env))
                # The root makes no service itself. Each platform-apps file does.
                self.assertFalse(select(root, "Application"))
                self.assertFalse(select(root, "ServiceAccount"))
                docs = render_services(root, SERVICE)
                (app,) = select(docs, "Application")
                self.assertEqual(
                    app["spec"]["source"],
                    {
                        "path": f"k8s/{overlay}/hello-world",
                        "repoURL": f"https://github.com/{OWNER}/hello-world",
                        "targetRevision": "main",
                    },
                )
                self.assertEqual(
                    app["spec"]["syncPolicy"],
                    {
                        "automated": {"selfHeal": True},
                        "syncOptions": ["FailOnSharedResource=true"],
                    },
                )
                annotations = app["metadata"]["annotations"]
                self.assertEqual(
                    annotations["platform.thecloudgeek.io/image"],
                    f"{REGISTRY}/hello-world",
                )
                self.assertEqual(
                    annotations["platform.thecloudgeek.io/repository-id"],
                    SERVICE["repositoryId"],
                )
                (account,) = select(docs, "ServiceAccount")
                attrs = account["metadata"]["annotations"]
                self.assertEqual(
                    attrs["platform.thecloudgeek.io/workload-pool"],
                    child["platformProjectId"] + ".svc.id.goog",
                )
                self.assertEqual(
                    attrs["platform.thecloudgeek.io/domain-project"],
                    child["approvedDomains"][0]["projectId"],
                )

    def test_multi_domain_profiles(self):
        worker = registration("processing", "worker", 27)
        job = registration("settlement", "job", 28)
        cron = registration("summary", "cronjob", 29)
        other = registration("capture", "http", 30, "payments")
        payments = dict(DOMAIN, name="payments", projectId="example-dev-payments")
        services = [SERVICE, worker, job, cron, other]
        root = render(
            dict(
                BASE,
                approvedDomains=[
                    bound_domain(DOMAIN, services),
                    bound_domain(payments, services),
                ],
            )
        )
        docs = render_services(root, *services)
        expected = {
            "orders-hello-world": {"Deployment", "Service"},
            "orders-processing": {"Deployment"},
            "orders-settlement": {"Job"},
            "orders-summary": {"CronJob"},
            "payments-capture": {"Deployment", "Service"},
        }
        apps = {a["metadata"]["name"]: a["spec"] for a in select(docs, "Application")}
        self.assertEqual(apps.keys(), expected.keys())
        for key in ("orders-settlement", "orders-summary"):
            self.assertNotIn("automated", apps[key]["syncPolicy"])
        for project in select(docs, "AppProject"):
            key = project["metadata"]["name"]
            spec = project["spec"]
            self.assertEqual(
                {x["kind"] for x in spec["namespaceResourceWhitelist"]}, expected[key]
            )
            self.assertEqual(spec["sourceRepos"][0], apps[key]["source"]["repoURL"])
            self.assertEqual(spec["destinations"], [apps[key]["destination"]])
            self.assertEqual(apps[key]["destination"]["namespace"], key.split("-")[0])
        expected = policy_names("orders", "payments") | {COLLECTOR}
        self.assertEqual(names(root, "ValidatingAdmissionPolicy"), expected)
        self.assertEqual(names(root, "ValidatingAdmissionPolicyBinding"), expected)
        for policy in select(root, "ValidatingAdmissionPolicy"):
            if policy["metadata"]["name"] == COLLECTOR:
                continue
            kind, domain = policy["metadata"]["name"].split(".")[:2]
            text = str(policy["spec"])
            # Another domain's Applications must never satisfy this domain's rule.
            self.assertIn(f'"{domain}-" +', text)
            self.assertNotIn(
                {"orders": "payments", "payments": "orders"}[domain], text
            )
            if kind != "services":
                self.assertIn("envFrom", text)
                self.assertIn("valueFrom", text)
            self.assertEqual("cronjob-controller" in text, kind == "jobs")

    def test_reused_workload_and_repository_ids_are_denied(self):
        def domains(*services):
            return dict(BASE, approvedDomains=[bound_domain(DOMAIN, services)])

        render(domains(SERVICE, registration("other", "worker", 22)))
        for reused in (
            registration("other", "worker", SERVICE["repositoryId"]),
            registration("hello-world", "worker", 22),
        ):
            with self.subTest(binding=reused):
                message = render(domains(SERVICE, reused), invalid=True)
                self.assertIn("conflicting workload binding", message)


class Fleet(unittest.TestCase):
    def test_platform_controllers(self):
        revision = "a" * 40
        controllers = {
            "environment": "development",
            "observabilityRevision": revision,
            "secretsRevision": revision,
        }
        apps = select(render(dict(BASE, controllers=controllers)), "Application")
        self.assertEqual({a["spec"]["project"] for a in apps}, {"default"})
        platform = {a["spec"]["source"]["path"]: a["spec"] for a in apps}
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
        message = render(
            dict(
                BASE, approvedDomains=[bound_domain(dict(DOMAIN, name="observability"), [])]
            ),
            invalid=True,
        )
        self.assertIn("reserved namespace observability", message)

    def test_empty_root(self):
        self.assertEqual({obj["metadata"]["name"] for obj in render({})}, {COLLECTOR})
        # Placement comes from management. A default here would reach every fork.
        defaults = yaml.safe_load((CHART / "values.yaml").read_text())
        self.assertEqual(
            defaults.keys(),
            {
                "environment",
                "environments",
                "paths",
                "platformProjectId",
                "approvedDomains",
                "controllerRevision",
                "workloadRegistry",
                "serviceRevision",
                "connection",
                "security",
            },
        )
        # The receiver's certificate is public. Its key must never be here.
        self.assertNotIn("PRIVATE KEY", str(defaults["connection"]))
        self.assertEqual(defaults["platformProjectId"], "")
        self.assertEqual(defaults["approvedDomains"], [])

    def test_ready_domain_no_grant_or_workload_by_default(self):
        objects = render(BASE)
        self.assertEqual(
            Counter(obj["kind"] for obj in objects),
            {
                "Namespace": 1,
                "ResourceQuota": 1,
                "NetworkPolicy": 2,
                "ValidatingAdmissionPolicy": 5,
                "ValidatingAdmissionPolicyBinding": 5,
                "AppProject": 1,
                "ApplicationSet": 1,
            },
        )
        # No pod starts without a ServiceAccount, and only a service's file makes one.
        self.assertEqual(names(objects, "AppProject"), {"services"})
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
                        dict(DOMAIN, groupEmail="orders@example.invalid"), [SERVICE]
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
        self.assertEqual(len(select(objects, "Namespace")), 2)
        self.assertEqual(
            names(objects, "ValidatingAdmissionPolicyBinding"),
            policy_names("orders", "customers") | {COLLECTOR},
        )

    def test_service_identity_and_admission(self):
        root = render(BASE)
        (account,) = select(render_services(root, SERVICE), "ServiceAccount")
        self.assertEqual(account["metadata"]["namespace"], "orders")
        self.assertEqual(account["metadata"]["name"], "hello-world")
        self.assertFalse(account["automountServiceAccountToken"])
        self.assertNotIn(
            "iam.gke.io/gcp-service-account", account["metadata"]["annotations"]
        )
        policies = {
            p["metadata"]["name"]: p["spec"]
            for p in select(root, "ValidatingAdmissionPolicy")
            if p["metadata"]["name"] != COLLECTOR
        }
        bindings = [
            b
            for b in select(root, "ValidatingAdmissionPolicyBinding")
            if b["metadata"]["name"] != COLLECTOR
        ]
        self.assertEqual(policies.keys(), policy_names("orders"))
        self.assertEqual({b["spec"]["policyName"] for b in bindings}, policies.keys())
        for binding in bindings:
            spec = binding["spec"]
            self.assertEqual(spec["validationActions"], ["Deny"])
            self.assertEqual(
                spec["matchResources"]["namespaceSelector"]["matchLabels"],
                {"kubernetes.io/metadata.name": "orders"},
            )
            policy = policies[spec["policyName"]]
            self.assertEqual(policy["failurePolicy"], "Fail")
            if not spec["policyName"].startswith("services."):
                (registry,) = [
                    v["expression"]
                    for v in policy["variables"]
                    if v["name"] == "registry"
                ]
                self.assertEqual(json.loads(registry), REGISTRY)
                self.assertIn("serviceAccountName", str(policy))

    def test_argo_destination(self):
        docs = render_services(render(BASE), SERVICE)
        (project,) = select(docs, "AppProject")
        (app,) = select(docs, "Application")
        spec = app["spec"]
        github = f"https://github.com/{OWNER}/"
        self.assertEqual(spec["source"]["repoURL"], github + "hello-world")
        # The second entry only makes Argo CD report a missing chart version clearly.
        self.assertEqual(
            project["spec"]["sourceRepos"],
            [github + "hello-world", github + "platform-blueprints/releases/download/*"],
        )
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

    def test_reject_unsafe_targets(self):
        def domains(*entries):
            return [bound_domain(entry, []) for entry in entries]

        render(dict(BASE, approvedDomains=domains(DOMAIN)))
        for override in [
            {"environment": "production"},
            {"platformProjectId": ""},
            {"gitOwner": ""},
            {"projectId": PLATFORM},
            # The lists that platform-apps replaced. A leftover one must not be ignored.
            {"releases": []},
            {"approvedDomains": domains(DOMAIN, DOMAIN)},
            {"approvedDomains": domains(DOMAIN, dict(DOMAIN, name="another"))},
            {
                "approvedDomains": domains(
                    DOMAIN, dict(DOMAIN, projectId="example-dev-duplicate")
                )
            },
            {"workloadRegistry": ""},
            {"workloadRegistry": "registry.invalid/workloads"},
            {"workloadRegistry": REGISTRY + "/"},
            {"workloadRegistry": REGISTRY + "/hello-world"},
            {"serviceRevision": "main"},
            {"serviceRevision": "0" * 40},
        ]:
            with self.subTest(override=override):
                render(BASE | override, invalid=True)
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
                    dict(BASE, approvedDomains=domains(DOMAIN | override)),
                    invalid=True,
                )


if __name__ == "__main__":
    unittest.main()
