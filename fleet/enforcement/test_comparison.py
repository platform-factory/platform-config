"""Exercise the protected reader on real Helm output and two synthetic registrations."""

import os
import sys
import unittest
from copy import deepcopy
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
from comparison import classify, compare, normalize
from pilot import run
from plan import bind_owners
from prepare import resources
from registry.trial import sample
from tests.test_cases import bind, scenario


class ReadOnly(unittest.TestCase):
    def test_replay(self):
        report = run()
        self.assertEqual(report["candidate"]["status"], "unselected")
        self.assertEqual(len(report["comparisons"]), 2)
        for row in report["comparisons"]:
            self.assertEqual(row["current"], "selected")
            self.assertEqual(row["proposed"]["decision"], "hold")
            pairing = row["candidateEvidence"]
            self.assertEqual(pairing["decision"], "deny")
            self.assertEqual(pairing["reasons"], ["subject_mismatch"])
            self.assertEqual(
                pairing["selectedDigest"], row["proposed"]["request"]["digest"]
            )
            self.assertEqual(pairing["candidateDigest"], report["candidate"]["digest"])
            self.assertNotEqual(pairing["selectedDigest"], pairing["candidateDigest"])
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
            for error in (
                "wrong-project",
                "wrong-server",
                "duplicate-service",
                "wrong-kind",
                "wrong-version",
                "extra-source-setting",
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
                if error == "wrong-version":
                    docs[0]["apiVersion"] = "example.invalid/v1"
                if error == "extra-source-setting":
                    app["spec"]["source"]["plugin"] = {"name": "unapproved"}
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
        self.assertIsNone(classify([], [], [{"kind": "UnknownResource"}]))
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

    def test_pod_risks_for_each_profile(self):
        image = "ghcr.io/platform-factory/hello-world@sha256:" + "a" * 64
        for profile in ("http", "worker", "job", "cronjob"):
            with self.subTest(profile=profile):
                before = resources(
                    profile,
                    "hello-world",
                    "orders",
                    image,
                    "0 1 * * *" if profile == "cronjob" else None,
                )
                after = deepcopy(before)
                spec = after[0]["spec"]
                if profile == "cronjob":
                    spec = spec["jobTemplate"]["spec"]
                pod = spec["template"]["spec"]
                pod["containers"][0]["image"] = image[:-1] + "f"
                self.assertEqual(classify([], before, after), [])
                pod["automountServiceAccountToken"] = True
                self.assertEqual(
                    classify([], before, after), ["privilegedAccessExpanded"]
                )
                pod["hostNetwork"] = True
                self.assertEqual(
                    classify([], before, after),
                    ["privilegedAccessExpanded", "publicExposureIncreased"],
                )

    def test_comparison_uses_protected_workload_baselines(self):
        from report import report

        binding, _ = sample()
        key = "orders/hello-world"
        args = scenario(1)
        p, req = args["policy"], args["request"]
        image = "ghcr.io/platform-factory/hello-world"
        selection = {
            "name": "hello-world",
            "domain": "orders",
            "repositoryId": binding["repositoryId"],
            "image": image + "@" + req["digest"],
            "revision": req["overlay"],
            "approved": True,
        }
        rendered = {}
        trusted = {
            "change": req["change"],
            "changedPaths": ["fleet/dev/values.yaml"],
            "children": {},
        }
        for env in ("development", "staging"):
            entry = dict(selection, environment=env)
            values = bind_owners(placement(env), [binding])
            child = render(
                dict(values, releases=[entry], controllerRevision=""),
                value_file=CHART
                / ("values.yaml" if env == "development" else "values-staging.yaml"),
            )
            docs = resources("http", "hello-world", "orders", entry["image"])
            rendered[env] = {
                "objects": child,
                "workloads": [{"selection": entry, "manifests": docs}],
            }
            facts = deepcopy(args["evidence"])
            facts["provenance"].update(image=image, repository=binding["repository"])
            request = normalize(
                entry,
                child,
                docs,
                change=req["change"],
                source=req["source"],
                environment=env,
                repository=binding["repository"],
            )
            bind(p, request, facts, {})
            trusted["children"][env] = {
                "before": deepcopy(child),
                "beforeManifests": {key: deepcopy(docs)},
                "expectedSelections": [key],
                "bindings": {key: binding},
                "evidence": {key: {"source": req["source"], "facts": facts}},
            }

        def compare_both():
            return report(rendered, trusted, p, args["at"])["children"]

        for result in compare_both().values():
            self.assertEqual(result["decisions"][0]["decision"], "allow")
        dev = trusted["children"]["development"]
        prior = dev["beforeManifests"].pop(key)
        self.assertIn(
            "risk_unresolved", compare_both()["development"]["decisions"][0]["reasons"]
        )
        for risk in ("privilegedAccessExpanded", "publicExposureIncreased"):
            old = deepcopy(prior)
            if risk == "publicExposureIncreased":
                old[1]["spec"]["ports"][0]["port"] = 8443
            else:
                old[0]["spec"]["template"]["spec"]["serviceAccountName"] = "other"
            dev["beforeManifests"][key] = old
            result = compare_both()
            self.assertEqual(result["development"]["workloadRisks"][key], [risk])
            self.assertEqual(
                result["development"]["decisions"][0]["reasons"],
                ["release_review_required"],
            )
            self.assertEqual(result["staging"]["decisions"][0]["decision"], "allow")
        dev["beforeManifests"][key] = prior
        trusted["changedPaths"] = ["fleet/dev/templates/releases.yaml"]
        for result in compare_both().values():
            self.assertEqual(
                result["decisions"][0]["reasons"], ["release_review_required"]
            )
        dev["expectedSelections"].append(key)
        with self.assertRaises(ValueError):
            compare_both()
        dev["expectedSelections"].pop()
        rendered["development"]["objects"].append(
            {
                "kind": "Application",
                "spec": {"project": "extra"},
                "metadata": {"name": "extra"},
            }
        )
        with self.assertRaises(ValueError):
            compare_both()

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
        assets = Path(os.getenv("PF_TRIAL_EVIDENCE", BASE / "evidence")) / "policy"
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
