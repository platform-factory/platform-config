"""No registry, Kubernetes, signing or cloud access required."""

import ast
import json
import os
import subprocess
import unittest
from copy import deepcopy
from pathlib import Path

import yaml

from component_inventory import inspect_components, verify_archive

HERE = Path(__file__).resolve().parent
FLEET = HERE.parent
WORKSPACE = HERE.parents[2]


def render(name, chart, namespace, values):
    raw = subprocess.check_output(
        [
            os.environ.get("HELM", "helm"),
            "template",
            name,
            chart,
            "--namespace",
            namespace,
            "--include-crds",
            "--values",
            "-",
        ],
        input=json.dumps(values),
        text=True,
        timeout=30,
    )
    return list(filter(None, yaml.safe_load_all(raw)))


class Inventory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reference = json.loads(
            (HERE / "component-inventory.example.json").read_text()
        )
        archive = Path(
            os.environ.get("SEALING_CHART", WORKSPACE / "tools/sealed-secrets.tgz")
        )
        if not archive.is_file():
            raise unittest.SkipTest(
                "provide the reviewed Sealed Secrets archive via SEALING_CHART"
            )
        pin = verify_archive(
            archive.read_bytes(), cls.reference["charts"]["sealing"]["digest"]
        )
        source = next(
            doc
            for doc in render(
                "bootstrap",
                FLEET / "secrets/bootstrap",
                "argocd",
                {"environment": "development", "domains": ["orders"]},
            )
            if doc["kind"] == "Application"
        )["spec"]["source"]
        installer = ast.parse(
            (WORKSPACE / "platform-management/apps/files/child.py").read_text()
        )
        assets = next(
            ast.literal_eval(stmt.value)
            for stmt in installer.body
            if isinstance(stmt, ast.Assign)
            and any(
                isinstance(t, ast.Name) and t.id == "ARTIFACTS" for t in stmt.targets
            )
        )
        url, digest = assets["argo.tgz"]
        collector = FLEET / "observability"
        metadata = yaml.safe_load((collector / "Chart.yaml").read_text())
        cls.charts = {
            "pilotControllerRevision": yaml.safe_load(
                (FLEET / "tests/fixtures/pilot-development.yaml").read_text()
            )["controllerRevision"],
            "collector": {
                "path": "fleet/observability",
                "name": metadata["name"],
                "version": metadata["version"],
            },
            "sealing": {
                "repository": source["repoURL"],
                "name": source["chart"],
                "version": source["targetRevision"],
                "digest": pin,
            },
            "childArgo": {"url": url, "digest": "sha256:" + digest},
        }
        cls.objects = (
            render("otel", collector, "observability", {"enabled": True})
            + render(
                "protected",
                collector,
                "observability",
                yaml.safe_load((collector / "examples/secure.yaml").read_text()),
            )
            + render(
                "dev-sealed-secrets",
                archive,
                "platform-sealed-secrets",
                source["helm"]["valuesObject"],
            )
        )

    def test_current_render_matches_review_fixture(self):
        report = inspect_components(self.reference, self.charts, self.objects)
        self.assertEqual(len(report["images"]), 3)
        print(json.dumps(report, indent=2))

    def test_missing_extra_swapped_and_tag_only(self):
        original = next(doc for doc in self.objects if doc["kind"] == "Deployment")
        others = [doc for doc in self.objects if doc is not original]
        for candidate in (others, [*self.objects, original]):
            with self.assertRaises(ValueError):
                inspect_components(self.reference, self.charts, candidate)
        for field in (
            "name",
            "namespace",
            "container",
            "new-image",
            "tag",
            "digest",
            "missing",
            "init",
        ):
            changed = deepcopy(original)
            pod = changed["spec"]["template"]["spec"]
            item = pod["containers"][0]
            if field in ("name", "namespace"):
                changed["metadata"][field] = "other"
            elif field == "container":
                item["name"] = "other"
            elif field == "new-image":
                item["image"] = item["image"].replace(
                    "docker.io/", "different.invalid/"
                )
            elif field == "tag":
                item["image"] = item["image"].partition("@")[0]
            elif field == "digest":
                item["image"] = item["image"].partition("@")[0] + "@sha256:" + "a" * 64
            elif field == "missing":
                del item["image"]
            else:
                pod["initContainers"] = [item]
            with self.subTest(field=field), self.assertRaises(ValueError):
                inspect_components(self.reference, self.charts, [*others, changed])

    def test_chart_pins_and_tampered_archive(self):
        with self.assertRaises(ValueError):
            verify_archive(b"changed", self.charts["sealing"]["digest"])
        for key in self.charts:
            with self.subTest(component=key), self.assertRaises(ValueError):
                inspect_components(
                    self.reference, dict(self.charts, **{key: None}), self.objects
                )
