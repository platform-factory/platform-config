"""Render the public entry point and one route. No cluster or network."""

import json
import os
import subprocess
import unittest

import yaml
from check import CHART, names, placement, render, select, values_file

DOMAIN = "example.org"
# Shaped like a certificate. The chart checks the form and Google checks the content.
CAS = [
    "-----BEGIN CERTIFICATE-----\n" + letter * 64 + "\n-----END CERTIFICATE-----\n"
    for letter in "AB"
]
ROUTES = {"domain": DOMAIN, "revision": "c" * 40, "clientCas": CAS}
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
    def entry(self, environment="production", routes=ROUTES, **kwargs):
        return render(
            dict(placement(environment), publicRoutes=routes),
            value_file=values_file(environment), **kwargs,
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
        private = render(placement("production"), value_file=values_file("production"))
        self.assertEqual(select(private, "Gateway"), [])
        for kind in ("ApplicationSet", "AppProject"):
            self.assertEqual(names(docs, kind), {"services", "edge"})
            self.assertEqual(names(private, kind), {"services"})

    def test_gateway_refuses_callers_without_a_client_certificate(self):
        docs = self.entry()
        (gateway,) = select(docs, "Gateway")
        names = ["edge-client-ca-0", "edge-client-ca-1"]
        self.assertEqual(
            gateway["spec"]["tls"],
            {"frontend": {"default": {"validation": {
                "mode": "AllowValidOnly",
                "caCertificateRefs": [
                    {"group": "", "kind": "ConfigMap", "name": name} for name in names
                ],
            }}}},
        )
        # GKE refuses a tls block here, because the certificate map supplies the certificate.
        self.assertNotIn("tls", gateway["spec"]["listeners"][0])
        trusted = {
            d["metadata"]["name"]: d for d in select(docs, "ConfigMap")
            if d["metadata"]["namespace"] == "edge"
        }
        self.assertEqual(sorted(trusted), names)

        def wave(doc):
            return int(doc["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"])

        for name, ca in zip(names, CAS):
            self.assertEqual(trusted[name]["data"], {"ca.crt": ca})
            self.assertLess(wave(trusted[name]), wave(gateway))

    def test_a_public_gateway_needs_a_client_authority(self):
        key = CAS[0].replace("CERTIFICATE", "PRIVATE KEY")
        missing = {k: v for k, v in ROUTES.items() if k != "clientCas"}
        self.entry(routes=missing, invalid=True)
        for bad in (
            [], None, CAS[0], [""], ["not a certificate"], [key], [CAS[0] + key],
            ["".join(CAS)], [CAS[0], CAS[0]],
            [CAS[0].replace("A" * 64, "A" * n) for n in range(1, 10)],
        ):
            with self.subTest(bad=bad):
                self.entry(routes=dict(ROUTES, clientCas=bad), invalid=True)

    def test_routes_reach_only_approved_domains(self):
        docs = self.entry()
        (project,), (routes,) = (
            [d for d in select(docs, kind) if d["metadata"]["name"] == "edge"]
            for kind in ("AppProject", "ApplicationSet")
        )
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

    def test_a_route_can_name_one_workload_of_a_service(self):
        result = route(dict(ROUTE, service="checkout--api"))
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("checkout--", "--api", "checkout---api", "a--b--c", "a" * 52):
            with self.subTest(name=name):
                self.assertNotEqual(route(dict(ROUTE, service=name)).returncode, 0)

    def test_one_file_makes_one_protected_address(self):
        result = route(ROUTE)
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = {d["kind"]: d["spec"] for d in yaml.safe_load_all(result.stdout)}
        self.assertEqual(docs["HTTPRoute"]["hostnames"], ["hello-world." + DOMAIN])
        (backend,) = docs["HTTPRoute"]["rules"][0]["backendRefs"]
        self.assertEqual((backend["name"], backend["port"]), ("hello-world", 80))
        self.assertEqual(
            docs["GCPBackendPolicy"]["default"],
            {
                "securityPolicy": "prod-edge",
                "logging": {"enabled": True, "sampleRate": 1000000},
            },
        )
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
