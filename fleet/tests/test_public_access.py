"""Render the public entry point and one route. No cluster or network."""

import json
import os
import subprocess
import unittest

import yaml
from check import CHART, placement, render, select

DOMAIN = "example.org"
ROUTES = {"domain": DOMAIN, "revision": "c" * 40}
PLATFORM = {
    "domain": "orders",
    "route": "hello-world",
    "publicDomain": DOMAIN,
    "securityPolicy": "prod-edge",
}
ROUTE = {"host": "hello-world", "service": "hello-world", "port": 80, "platform": PLATFORM}


def route(values, namespace="orders"):
    return subprocess.run(
        [os.getenv("HELM", "helm"), "template", "test", str(CHART.parent / "route"),
         "--namespace", namespace, "-f", "-"],
        input=json.dumps(values), text=True, capture_output=True, check=False,
    )


class Public(unittest.TestCase):
    def entry(self, environment="production", **kwargs):
        path = CHART / f"values-{environment}.yaml"
        return render(
            dict(placement(environment), releases=[], publicRoutes=ROUTES),
            value_file=path if path.exists() else None, **kwargs,
        )

    def test_only_production_is_public(self):
        docs = self.entry()
        (gateway,) = select(docs, "Gateway")
        self.assertEqual(
            gateway["metadata"]["annotations"]["networking.gke.io/certmap"], "prod-edge"
        )
        self.assertEqual(
            gateway["spec"]["addresses"], [{"type": "NamedAddress", "value": "prod-edge"}]
        )
        (listener,) = gateway["spec"]["listeners"]
        self.assertEqual(
            (listener["protocol"], listener["port"], listener["hostname"]),
            ("HTTPS", 443, "*." + DOMAIN),
        )
        for environment in ("development", "staging"):
            self.entry(environment, invalid=True)
        private = render(
            dict(placement("production"), releases=[]),
            value_file=CHART / "values-production.yaml",
        )
        for kind in ("Gateway", "ApplicationSet", "AppProject"):
            self.assertEqual(select(private, kind), [])

    def test_routes_reach_only_approved_domains(self):
        docs = self.entry()
        (project,) = select(docs, "AppProject")
        (routes,) = select(docs, "ApplicationSet")
        self.assertEqual([d["namespace"] for d in project["spec"]["destinations"]], ["orders"])
        (generator,) = routes["spec"]["generators"]
        self.assertEqual(generator["git"]["files"], [{"path": "external/orders/*.yaml"}])
        spec = routes["spec"]["template"]["spec"]
        chart, files = spec["sources"]
        self.assertEqual({s["repoURL"] for s in (chart, files)}, set(project["spec"]["sourceRepos"]))
        self.assertEqual((chart["path"], chart["targetRevision"]), ("fleet/route", "c" * 40))
        self.assertEqual((files["ref"], files["targetRevision"]), ("routes", "main"))
        self.assertEqual(
            chart["helm"]["valueFiles"], ["$routes/{{ .path.path }}/{{ .path.filename }}"]
        )
        self.assertEqual(set(chart["helm"]["valuesObject"]["platform"]), set(PLATFORM))
        rendered = yaml.safe_load_all(route(ROUTE).stdout)
        allowed = {(k["group"], k["kind"]) for k in project["spec"]["namespaceResourceWhitelist"]}
        self.assertEqual(
            {(d["apiVersion"].rpartition("/")[0], d["kind"]) for d in rendered}, allowed
        )

    def test_one_file_makes_one_protected_address(self):
        result = route(ROUTE)
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = {d["kind"]: d["spec"] for d in yaml.safe_load_all(result.stdout)}
        self.assertEqual(docs["HTTPRoute"]["hostnames"], ["hello-world." + DOMAIN])
        (backend,) = docs["HTTPRoute"]["rules"][0]["backendRefs"]
        self.assertEqual((backend["name"], backend["port"]), ("hello-world", 80))
        self.assertEqual(docs["GCPBackendPolicy"]["default"]["securityPolicy"], "prod-edge")
        for kind in ("GCPBackendPolicy", "HealthCheckPolicy"):
            self.assertEqual(docs[kind]["targetRef"]["name"], "hello-world")
        self.assertEqual(
            docs["NetworkPolicy"]["podSelector"]["matchLabels"],
            {"app.kubernetes.io/name": "hello-world"},
        )
        for bad in ({"host": "a.b"}, {"port": "80"}, {"path": "x"}, {"exposure": "external"}):
            self.assertNotEqual(route(ROUTE | bad).returncode, 0, bad)
        self.assertNotEqual(route(ROUTE, namespace="billing").returncode, 0)


if __name__ == "__main__":
    unittest.main()
