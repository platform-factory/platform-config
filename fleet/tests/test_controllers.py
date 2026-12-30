"""Exercise child renders and optional downstream Sealed Secrets chart on disk."""

import hashlib
import json
import os
import subprocess
import unittest
from pathlib import Path

import yaml
from check import (
    CHART,
    SERVICE,
    placement,
    render,
    render_services,
    select,
    values_file,
)


def pins(env):
    return {
        "environment": env,
        "observabilityRevision": "a" * 40,
        "secretsRevision": "b" * 40,
    }


def child(env, **values):
    config = dict(
        placement(env),
        controllerRevision="",
        controllers=pins(env),
    )
    config.update(values)
    if config["controllers"] is None:
        del config["controllers"]
    docs = render(config, value_file=values_file(env))
    if config["approvedDomains"]:
        docs += render_services(docs, SERVICE)
    return select(docs, "Application")


def downstream(env, domains):
    source = CHART.parent / "secrets/bootstrap"
    objects = subprocess.check_output(
        [os.environ.get("HELM", "helm"), "template", "fixture", str(source), "-f", "-"],
        input=json.dumps({"environment": env, "domains": domains}),
        text=True,
    )
    return list(yaml.safe_load_all(objects))[-1]


class Controllers(unittest.TestCase):
    def test_empty_and_selected(self):
        for env in ("development", "staging"):
            empty = child(env, approvedDomains=[])
            self.assertEqual(len(empty), 2)
            full = child(env)
            self.assertEqual(len(full), 3)
            wave = "argocd.argoproj.io/sync-wave"
            for app in full:
                annotations = app["metadata"]["annotations"]
                self.assertIn(
                    "Delete=false", annotations["argocd.argoproj.io/sync-options"]
                )
                spec = app["spec"]
                source = spec["source"]
                if spec["project"] == "default":
                    self.assertEqual(annotations[wave], "0")
                    self.assertIn(source["targetRevision"], ("a" * 40, "b" * 40))
                    self.assertNotIn("automated", spec["syncPolicy"])
                else:
                    self.assertEqual(annotations[wave], "1")
                    print(
                        env,
                        "controllers precede preserved overlay",
                        source["targetRevision"],
                    )
            # Without controller pins, only the service's own Application is left.
            (service,) = child(env, controllers=None)
            self.assertEqual(service["metadata"]["name"], "orders-hello-world")

    def test_independent_pins(self):
        initial = child("staging")
        self.assertNotEqual(
            child("development"),
            child(
                "development",
                controllers=dict(pins("development"), secretsRevision="c" * 40),
            ),
        )
        self.assertEqual(child("staging"), initial)
        for cfg in [pins("staging"), dict(pins("development"), secretsRevision="main")]:
            render(
                dict(placement("development"), controllerRevision="", controllers=cfg),
                invalid=True,
            )
        render(
            dict(
                placement("development"),
                controllerRevision="a" * 40,
                controllers=pins("development"),
            ),
            invalid=True,
        )

    def test_sealing_scope(self):
        for domains in ([], ["orders"], ["orders", "returns"]):
            app = downstream("staging", domains)
            values = app["spec"]["source"]["helm"]["valuesObject"]
            self.assertEqual(
                values["additionalNamespaces"], ["platform-sealed-secrets", *domains]
            )
            self.assertFalse(values["rbac"]["clusterRole"])
            self.assertEqual(
                [
                    role["rules"][0]["resourceNames"][0]
                    for role in values.get("extraDeploy", [])
                    if role["kind"] == "ClusterRole"
                ],
                domains,
            )

    @unittest.skipUnless(
        os.environ.get("SEALING_CHART"), "set SEALING_CHART to pinned chart"
    )
    def test_upstream_sealing(self):
        archive = Path(os.environ["SEALING_CHART"])
        self.assertEqual(
            hashlib.sha256(archive.read_bytes()).hexdigest(),
            "1ed23bb224652aa6c8477979d4bddccd207205b27b12b120f62f360890c80606",
        )
        for env in ("development", "staging"):
            for domains in ([], ["orders", "returns"]):
                source = downstream(env, domains)["spec"]["source"]
                rendered = subprocess.check_output(
                    [
                        os.environ.get("HELM", "helm"),
                        "template",
                        "fixture",
                        str(archive),
                        "-n",
                        "platform-sealed-secrets",
                        "-f",
                        "-",
                    ],
                    input=json.dumps(source["helm"]["valuesObject"]),
                    text=True,
                )
                bindings = {
                    x["metadata"]["namespace"]
                    for x in yaml.safe_load_all(rendered)
                    if x and x["kind"] == "RoleBinding"
                }
                self.assertEqual(bindings, set(domains) | {"platform-sealed-secrets"})
