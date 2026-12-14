"""Exercise the protected reader on real Helm output and two synthetic registrations."""

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parents[2]
sys.path[:0] = [
    str(p)
    for p in (
        HERE,
        BASE / "platform-policies",
        BASE / "platform-domains",
        BASE / "platform-management/apps/files",
        HERE.parent / "containers",
        HERE.parent / "tests",
    )
]
from check import CHART, placement, render
from plan import bind_owners
from prepare import resources
from registry.trial import sample
from tests.test_cases import bind, scenario

from comparison import classify, compare, normalize
from pilot import run


class ReadOnly(unittest.TestCase):
    def test_replay(self):
        report = run()
        self.assertEqual(report["candidate"]["status"], "unselected")
        self.assertEqual(len(report["comparisons"]), 2)
        for row in report["comparisons"]:
            self.assertEqual(row["current"], "selected")
            self.assertEqual(row["proposed"]["decision"], "hold")
            self.assertTrue(
                {"owner_unresolved", "provenance_unavailable"}
                <= set(row["proposed"]["reasons"])
            )

    def test_both_children(self):
        orders, other = sample()
        for environment in ("development", "staging"):
            args = scenario(1)
            p, r, e = args["policy"], args["request"], args["evidence"]
            image = "ghcr.io/platform-factory/hello-world"
            entry = {
                "name": orders["name"],
                "domain": "orders",
                "repositoryId": orders["repositoryId"],
                "image": image + "@" + r["digest"],
                "revision": r["overlay"],
                "approved": True,
                "environment": environment,
            }
            values = bind_owners(placement(environment), [orders])
            file = (
                CHART / "values-staging.yaml"
                if environment == "staging"
                else CHART / "values.yaml"
            )
            child = render(
                dict(values, releases=[entry], controllerRevision=""), value_file=file
            )
            objects = resources("http", "hello-world", "orders", entry["image"])
            r = normalize(
                entry,
                child,
                objects,
                change=r["change"],
                source=r["source"],
                environment=environment,
                repository=orders["repository"],
            )
            from copy import deepcopy

            for error in (
                "wrong-project",
                "wrong-server",
                "duplicate-service",
                "wrong-kind",
            ):
                changed, docs = deepcopy(child), deepcopy(objects)
                (app,) = [
                    doc
                    for doc in changed
                    if doc["kind"] == "Application"
                    and doc["metadata"]["name"] == "orders-hello-world"
                ]
                if error == "wrong-project":
                    app["spec"]["project"] = "default"
                if error == "wrong-server":
                    app["spec"]["destination"]["server"] = "https://other.invalid"
                if error == "duplicate-service":
                    docs.append(objects[-1])
                if error == "wrong-kind":
                    docs[0]["kind"] = "Job"
                with self.assertRaises(ValueError):
                    normalize(
                        entry,
                        changed,
                        docs,
                        change=r["change"],
                        source=r["source"],
                        environment=environment,
                        repository=orders["repository"],
                    )
            e["provenance"].update(image=image, repository=r["repository"])
            bind(p, r, e, {})

            def decision(owner, risks, r=r, e=e, p=p, args=args):
                return compare(r, owner, e, p, args["pin"], args["at"], risks=risks)[
                    "decision"
                ]

            self.assertEqual(decision(orders, []), "allow")
            self.assertEqual(decision(other, []), "deny")
            self.assertEqual(decision(None, []), "hold")
            self.assertEqual(decision(orders, ["sharedChartChanged"]), "hold")
            e["reviews"] = []
            e["checks"] = []
            self.assertEqual(decision(orders, []), "hold")
            objects[0]["spec"]["template"]["spec"]["containers"][0]["image"] = (
                "untrusted"
            )
            with self.assertRaises(ValueError):
                normalize(
                    entry,
                    child,
                    objects,
                    change=r["change"],
                    source=r["source"],
                    environment=environment,
                    repository=orders["repository"],
                )

    def test_classification(self):
        self.assertEqual(
            classify(["fleet/dev/templates/x"], [], [{"kind": "Role"}]),
            ["privilegedAccessExpanded", "sharedChartChanged"],
        )
        self.assertEqual(
            classify([], [], [{"kind": "Gateway"}]), ["publicExposureIncreased"]
        )
        self.assertIsNone(classify(["unrecognized"], [], []))
        self.assertEqual(
            classify(
                ["fleet/dev/values.yaml"],
                [],
                [
                    {
                        "kind": "Application",
                        "spec": {
                            "project": "default",
                            "source": {"targetRevision": "a" * 40},
                        },
                    }
                ],
            ),
            ["privilegedAccessExpanded"],
        )

    def test_untrusted_report_input_cannot_supply_evidence(self):
        import json
        import subprocess
        import tempfile

        from report import report

        rendered = {
            env: {
                "objects": [],
                "workloads": [
                    {
                        "selection": {
                            "domain": "orders",
                            "name": "api",
                            "approved": True,
                            "signed": True,
                            "ownerGroup": "self",
                        }
                    }
                ],
            }
            for env in ("development", "staging")
        }
        trusted = {
            "changedPaths": ["fleet/dev/templates/roles.yaml"],
            "change": "1" * 40,
            "children": {
                env: {
                    "bindings": {},
                    "evidence": {},
                    "before": [],
                    "expectedSelections": ["orders/api"],
                }
                for env in rendered
            },
        }
        assets = BASE / "evidence/policy"
        pin = json.loads((assets / "pins.json").read_text())["current"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "trusted.json"
            path.write_text(json.dumps(trusted))
            raw = subprocess.check_output(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    HERE / "report.py",
                    "--observations",
                    path,
                    "--bundle",
                    assets / "current.json",
                    "--key",
                    assets / "test.pub",
                    "--pin",
                    pin,
                    "--at",
                    "2026-12-13T13:00:00Z",
                ],
                input=json.dumps(rendered).encode(),
                cwd=folder,
            )
            for child in json.loads(raw)["children"].values():
                self.assertEqual(child["decisions"][0]["decision"], "hold")
            self.assertEqual(list(Path(folder).iterdir()), [path])
        del rendered["staging"]
        with self.assertRaises(ValueError):
            report(rendered, trusted, {}, None)
