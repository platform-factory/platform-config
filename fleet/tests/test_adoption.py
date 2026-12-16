"""Exercise adopter-owned sources with two teams and no authenticated services."""

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

import yaml
from check import CHART, OWNER, bound_domain, registration, render, select
from selected import verify_selection


def trial(environment, suffix):
    teams = (
        ("booking", "booking-api", "http", 801),
        ("messaging", "confirmation-worker", "worker", 802),
    )
    domains = []
    releases = []
    for team, workload, profile, number in teams:
        release = registration(workload, profile, number, team)
        release["environment"] = environment
        release["image"] = release["image"].replace(
            "example-dev-platform/workloads", f"example-registry/pf-approved-{suffix}"
        )
        releases.append(release)
        domain = {"name": team, "projectId": f"example-{suffix}-{team}", "ready": True}
        domains.append(bound_domain(domain, [release]))
    return {
        "environment": environment,
        "gitOwner": OWNER,
        "platformProjectId": f"example-{suffix}-platform",
        "approvedDomains": domains,
    }, releases


class Adoption(unittest.TestCase):
    def test_manual_placement_and_empty_defaults(self):
        for env, overlay in (
            ("development", "dev"),
            ("staging", "staging"),
            ("production", "prod"),
        ):
            with self.subTest(environment=env):
                handoff, releases = trial(env, overlay)
                path = None if env == "development" else CHART / f"values-{env}.yaml"
                initial = render(handoff, value_file=path)
                self.assertEqual(select(initial, "Application"), [])
                self.assertEqual(
                    {ns["metadata"]["name"] for ns in select(initial, "Namespace")},
                    {"booking", "messaging"},
                )
                controllers = {
                    "environment": env,
                    "observabilityRevision": "a" * 40,
                    "secretsRevision": "b" * 40,
                }
                docs = render(
                    dict(handoff, releases=releases, controllers=controllers),
                    value_file=path,
                )
                apps = {
                    obj["metadata"]["name"]: obj["spec"]
                    for obj in select(docs, "Application")
                }
                self.assertEqual(len(apps), 4)
                for app in apps.values():
                    self.assertNotIn("automated", app["syncPolicy"])
                    self.assertTrue(
                        app["source"]["repoURL"].startswith(
                            f"https://github.com/{OWNER}/"
                        )
                    )
                for release in releases:
                    name, team = release["name"], release["domain"]
                    app = apps[f"{team}-{name}"]
                    self.assertEqual(app["destination"]["namespace"], team)
                    self.assertEqual(
                        app["source"],
                        {
                            "repoURL": f"https://github.com/{OWNER}/{name}",
                            "path": f"k8s/{overlay}",
                            "targetRevision": release["revision"],
                        },
                    )
                for component in ("secrets", "observability"):
                    src = apps[f"{overlay}-{component}-bootstrap"]["source"]
                    self.assertEqual(
                        src["repoURL"],
                        f"https://github.com/{OWNER}/platform-config.git",
                    )
                    self.assertEqual(
                        src["targetRevision"], controllers[component + "Revision"]
                    )

    def test_incompatible_or_missing_handoff(self):
        handoff, releases = trial("development", "dev")
        for owner in (
            None,
            "",
            "platform-factory",
            "Platform-Factory",
            "old-org",
            "host/repo",
            "bad.org",
        ):
            with self.subTest(owner=owner):
                inputs = dict(handoff, releases=releases, gitOwner=owner)
                if owner is None:
                    del inputs["gitOwner"]
                render(inputs, invalid=True)
        for key, value in (
            ("repository", "platform-factory/booking-api"),
            ("repositoryId", "802"),
            ("profile", "worker"),
            ("registryRevision", "f" * 40),
        ):
            inputs = deepcopy(handoff)
            inputs["approvedDomains"][0]["bindings"][0][key] = value
            render(dict(inputs, releases=releases), invalid=True)
        for key in ("bindings", "ownerGroup"):
            inputs = deepcopy(handoff)
            del inputs["approvedDomains"][0][key]
            render(dict(inputs, releases=releases), invalid=True)
        render(
            dict(handoff, releases=[dict(releases[0], domain="messaging")]),
            invalid=True,
        )
        render(
            dict(handoff, releases=releases, controllerRevision="a" * 40), invalid=True
        )
        render(dict(handoff, releases=releases, autoSync=True), invalid=True)

    def test_selection_checks_each_environment(self):
        with tempfile.TemporaryDirectory() as root:
            for env, slug in (
                ("development", "dev"),
                ("staging", "staging"),
                ("production", "prod"),
            ):
                handoff, releases = trial(env, slug)
                path = Path(root) / "selection.yaml"
                proposed = {"releaseEnvironment": env, "releases": releases}
                path.write_text(yaml.safe_dump(proposed))
                self.assertEqual(verify_selection(env, path, handoff, OWNER), 2)
                for data, owner in (
                    (None, OWNER),
                    (handoff, "other"),
                    (dict(handoff, environment="other"), OWNER),
                ):
                    with self.assertRaises(ValueError):
                        verify_selection(env, path, data, owner)
                path.write_text(yaml.safe_dump(dict(proposed, gitOwner=OWNER)))
                with self.assertRaises(ValueError):
                    verify_selection(env, path, handoff, OWNER)
                path.write_text(
                    yaml.safe_dump(
                        dict(proposed, releases=[dict(releases[1], revision="0" * 40)])
                    )
                )
                render(handoff, value_file=path, invalid=True)
