"""Exercise adopter-owned sources with two teams and no authenticated services."""

import unittest
from copy import deepcopy

from check import (
    ENVIRONMENTS,
    OWNER,
    bound_domain,
    names,
    registration,
    render,
    render_services,
    select,
    values_file,
)


def trial(environment):
    suffix = ENVIRONMENTS[environment]
    services = [
        registration("booking-api", "http", 801, "booking"),
        registration("confirmation-worker", "worker", 802, "messaging"),
    ]
    return {
        "environment": environment,
        "gitOwner": OWNER,
        "platformProjectId": f"example-{suffix}-platform",
        "approvedDomains": [
            bound_domain(
                {
                    "name": s["domain"],
                    "projectId": f"example-{suffix}-{s['domain']}",
                    "ready": True,
                },
                services,
            )
            for s in services
        ],
        "workloadRegistry": f"us-east1-docker.pkg.dev/example-registry/pf-approved-{suffix}",
    }, services


class Adoption(unittest.TestCase):
    def test_every_source_and_image_belongs_to_the_adopter(self):
        for env, overlay in ENVIRONMENTS.items():
            with self.subTest(environment=env):
                handoff, services = trial(env)
                path = values_file(env)
                initial = render(handoff, value_file=path)
                self.assertEqual(select(initial, "Application"), [])
                self.assertEqual(names(initial, "Namespace"), {"booking", "messaging"})
                controllers = {
                    "environment": env,
                    "observabilityRevision": "a" * 40,
                    "secretsRevision": "b" * 40,
                }
                docs = render(dict(handoff, controllers=controllers), value_file=path)
                docs += render_services(docs, *services)
                apps = {
                    obj["metadata"]["name"]: obj for obj in select(docs, "Application")
                }
                self.assertEqual(len(apps), 4)
                github = f"https://github.com/{OWNER}/"
                for app in apps.values():
                    self.assertTrue(
                        app["spec"]["source"]["repoURL"].startswith(github)
                    )
                for project in select(docs, "AppProject"):
                    for source in project["spec"]["sourceRepos"]:
                        self.assertTrue(source.startswith(github), source)
                # The files that name the services come from the adopter as well.
                (listing,) = select(docs, "ApplicationSet")
                (generator,) = listing["spec"]["generators"]
                sources = [generator["git"], *listing["spec"]["template"]["spec"]["sources"]]
                self.assertEqual(
                    {s["repoURL"] for s in sources},
                    {github + "platform-apps.git", github + "platform-config.git"},
                )
                for service in services:
                    name, team = service["name"], service["domain"]
                    app = apps[f"{team}-{name}"]
                    self.assertEqual(app["spec"]["destination"]["namespace"], team)
                    self.assertEqual(
                        app["spec"]["source"],
                        {
                            "repoURL": github + name,
                            "path": f"k8s/{overlay}/{name}",
                            "targetRevision": "main",
                        },
                    )
                    self.assertEqual(
                        app["metadata"]["annotations"]["platform.thecloudgeek.io/image"],
                        f"{handoff['workloadRegistry']}/{name}",
                    )
                for component in ("secrets", "observability"):
                    spec = apps[f"{overlay}-{component}-bootstrap"]["spec"]
                    self.assertNotIn("automated", spec["syncPolicy"])
                    self.assertEqual(
                        spec["source"]["repoURL"], github + "platform-config.git"
                    )
                    self.assertEqual(
                        spec["source"]["targetRevision"],
                        controllers[component + "Revision"],
                    )

    def test_incompatible_or_missing_handoff(self):
        handoff, _ = trial("development")
        render(handoff)

        def refused(inputs, reason):
            self.assertIn(reason, render(inputs, invalid=True))

        for owner in ("", "Platform-Factory", "host/repo", "bad.org"):
            with self.subTest(owner=owner):
                refused(dict(handoff, gitOwner=owner), "/gitOwner")
        refused(
            {k: v for k, v in handoff.items() if k != "gitOwner"},
            "management must supply the adopter gitOwner",
        )
        # A valid owner that is not the one the registrations name.
        refused(dict(handoff, gitOwner="old-org"), "conflicting workload binding")
        for key, value, reason in (
            ("repository", "platform-factory/booking-api", "conflicting workload"),
            ("repositoryId", "802", "conflicting workload binding"),
            ("registryRevision", "f" * 40, "mixed registry revisions"),
        ):
            with self.subTest(key=key):
                inputs = deepcopy(handoff)
                inputs["approvedDomains"][0]["bindings"][0][key] = value
                refused(inputs, reason)
        for key in ("bindings", "ownerGroup"):
            with self.subTest(missing=key):
                inputs = deepcopy(handoff)
                del inputs["approvedDomains"][0][key]
                refused(inputs, f"missing property '{key}'")
        refused(dict(handoff, controllerRevision="a" * 40), "/controllerRevision")
        refused(dict(handoff, autoSync=True), "additional properties 'autoSync'")
