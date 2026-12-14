import json
import os
import subprocess
import unittest
from copy import deepcopy

import yaml
from check import BASE, CHART, DOMAIN, RELEASE, render, select
from test_controllers import pins


class ProtectedSignals(unittest.TestCase):
    def test_bootstrap_from_registration(self):
        folder = CHART.parent / "observability"
        settings = yaml.safe_load((folder / "examples/secure.yaml").read_text())[
            "secure"
        ]
        destinations = settings["destinations"]
        name = RELEASE["name"]
        binding = {
            "name": name,
            "repositoryId": RELEASE["repositoryId"],
            "repository": "example/" + name,
            "profile": "http",
            "registryRevision": "d" * 40,
            "registrationRevision": "f" * 40,
            "secretNames": [name + "-otlp"],
        }
        other = dict(
            binding,
            name="delivery",
            repository="example/delivery",
            repositoryId="999",
            secretNames=["delivery-otlp"],
        )
        domains = [
            dict(DOMAIN, ownerGroup="orders-engineering", bindings=[binding, other])
        ]
        inputs = dict(
            BASE,
            gitOwner="example",
            approvedDomains=domains,
            controllers=dict(
                pins("development"),
                telemetry={"credentialVersion": "v1", "destinations": destinations},
            ),
        )
        outputs = select(render(inputs), "Application")
        protected = [x for x in outputs if x["metadata"]["name"].startswith("pf-otel-")]
        self.assertEqual(len(protected), 2)
        for app in protected:
            self.assertEqual(
                app["spec"]["source"]["repoURL"],
                "https://github.com/example/platform-config.git",
            )
            self.assertNotIn("automated", app["spec"]["syncPolicy"])
            values = app["spec"]["source"]["helm"]["valuesObject"]
            self.assertEqual(values["secure"]["ownerGroup"], "orders-engineering")
            raw = subprocess.check_output(
                [
                    os.getenv("HELM", "helm"),
                    "template",
                    "fixture",
                    str(folder),
                    "-n",
                    "observability",
                    "-f",
                    "-",
                ],
                input=json.dumps(values),
                text=True,
            )
            docs = list(yaml.safe_load_all(raw))
            policy = select(docs, "NetworkPolicy")[0]["spec"]
            self.assertEqual(len(policy["egress"][1]["to"]), 3)
            self.assertEqual(select(docs, "Secret"), [])
            config = yaml.safe_load(
                select(docs, "ConfigMap")[0]["data"]["collector.yaml"]
            )
            for protocol in ("http", "grpc"):
                self.assertIn(
                    "client_ca_file",
                    config["receivers"]["otlp"]["protocols"][protocol]["tls"],
                )
            for signal in ("metrics", "logs", "traces"):
                pipeline = config["service"]["pipelines"][signal]
                self.assertEqual(pipeline["exporters"], ["otlp_http/" + signal])
        # Changing a backend or rotating Collector credentials never changes the application.
        updated = deepcopy(inputs)
        updated["controllers"]["telemetry"]["credentialVersion"] = "v2"
        updated["controllers"]["telemetry"]["destinations"]["traces"]["host"] = (
            "different.example.org"
        )
        workload = lambda docs: [
            x for x in select(docs, "Application") if x["spec"]["project"] != "default"
        ]
        self.assertEqual(workload(outputs), workload(render(updated)))
        for bad in (
            {"host": "http://bad.example.org"},
            {"token": "plaintext"},
            {"addresses": ["0.0.0.0/0"]},
        ):
            candidate = deepcopy(inputs)
            candidate["controllers"]["telemetry"]["destinations"]["traces"].update(bad)
            render(candidate, invalid=True)
        render(dict(inputs, approvedDomains=[DOMAIN]), invalid=True)
