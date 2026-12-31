"""Environments with other names, and the paths between them. Offline."""

import unittest
from copy import deepcopy
from pathlib import Path

import yaml
from check import CHART, OWNER, REGISTRY, only, render_file, select, template
from paths import changed

# Three installations a fork could choose. The chart must treat them by what they
# are, never by what they are called.
MINIMAL = {
    "environments": {"sandbox": {"folder": "sandbox", "production": False}},
    "paths": {"only@1": ["sandbox"]},
}
ENTERPRISE = {
    "environments": {
        "development": {"folder": "dev", "production": False},
        "quality": {"folder": "quality", "production": False},
        "live": {"folder": "live", "production": True},
    },
    "paths": {"standard@1": ["development", "quality", "live"], "fast@1": ["development", "live"]},
}
ROUTES = {
    "domain": "example.org",
    "revision": "a" * 40,
    "clientCas": ["-----BEGIN CERTIFICATE-----\nTUlJ\n-----END CERTIFICATE-----\n"],
}
SERVICE_FILE = """repositoryId: "123456"
pathVersion: standard@1
state: active
workloads:
  api: {profile: http}
  worker: {profile: worker}
  migrate: {profile: job}
"""


def placed(installation, environment, **changes):
    folder = installation["environments"][environment]["folder"]
    return installation | {
        "gitOwner": OWNER,
        "environment": environment,
        "releaseEnvironment": environment,
        "platformProjectId": f"example-{folder}-platform",
        "workloadRegistry": REGISTRY,
        "approvedDomains": [
            {
                "name": "orders",
                "projectId": f"example-{folder}-orders",
                "ready": True,
                "ownerGroup": "orders-engineering",
                "bindings": [],
            }
        ],
    } | changes


def render(values, invalid=False):
    """The whole installation comes from values, and nothing from the chart's own lists."""
    return template(CHART, values | only(values), invalid=invalid)


class Names(unittest.TestCase):
    def test_production_controls_follow_the_mark_and_not_the_name(self):
        live = render(placed(ENTERPRISE, "live", publicRoutes=ROUTES))
        self.assertEqual(len(select(live, "Gateway")), 1)
        self.assertEqual(
            select(live, "Gateway")[0]["spec"]["addresses"][0]["value"], "live-edge"
        )
        refusal = "only a provisioned production environment serves public routes"
        for environment in ("development", "quality"):
            message = render(placed(ENTERPRISE, environment, publicRoutes=ROUTES), invalid=True)
            self.assertIn(refusal, message)
        # An environment called production gets nothing for its name.
        named = {
            "environments": {"production": {"folder": "prod", "production": False}},
            "paths": {},
        }
        message = render(placed(named, "production", publicRoutes=ROUTES), invalid=True)
        self.assertIn(refusal, message)

    def test_a_service_in_every_installation(self):
        for installation, path in ((MINIMAL, "only@1"), (ENTERPRISE, "standard@1")):
            for environment, settings in installation["environments"].items():
                with self.subTest(environment=environment):
                    root = render(placed(installation, environment))
                    docs = render_file(
                        root, "orders/checkout.yaml", SERVICE_FILE.replace("standard@1", path)
                    )
                    self.assertEqual(
                        {a["spec"]["source"]["path"] for a in select(docs, "Application")},
                        {f"k8s/{settings['folder']}/{w}" for w in ("api", "worker", "migrate")},
                    )

    def test_a_path_that_leaves_out_an_environment(self):
        contents = SERVICE_FILE.replace("standard@1", "fast@1")
        for environment, count in (("development", 9), ("quality", 0), ("live", 9)):
            with self.subTest(environment=environment):
                root = render(placed(ENTERPRISE, environment))
                self.assertEqual(len(render_file(root, "orders/checkout.yaml", contents)), count)

    def test_mistakes_are_refused(self):
        def edited(change):
            copy = deepcopy(ENTERPRISE)
            change(copy)
            return placed(copy, "live")

        for label, change, reason in (
            ("unknown stage", lambda i: i["paths"].update({"odd@1": ["live", "moon"]}), "odd@1 names moon"),
            ("same folder", lambda i: i["environments"]["quality"].update(folder="live"), "use the folder live"),
            ("stage twice", lambda i: i["paths"].update({"odd@1": ["live", "live"]}), "/paths"),
            ("no stages", lambda i: i["paths"].update({"odd@1": []}), "/paths"),
            ("no version", lambda i: i["paths"].update({"odd": ["live"]}), "propertyName 'odd'"),
            ("production in words", lambda i: i["environments"]["live"].update(production="yes"), "/production"),
            ("two words for a folder", lambda i: i["environments"]["quality"].update(folder="quality-a"), "/folder"),
            ("no folder", lambda i: i["environments"]["quality"].pop("folder"), "missing property 'folder'"),
        ):
            with self.subTest(label):
                self.assertIn(reason, render(edited(change), invalid=True))
        unknown = placed(ENTERPRISE, "live") | {"environment": "moon", "releaseEnvironment": "moon"}
        self.assertIn("moon is not in environments", render(unknown, invalid=True))

    def test_a_domain_cannot_take_the_name_of_a_folder(self):
        for name in ("live", "quality-a"):
            with self.subTest(name=name):
                values = placed(ENTERPRISE, "live")
                values["approvedDomains"][0] |= {"name": name, "projectId": f"example-live-{name}"}
                self.assertIn("could take the name of a platform Application", render(values, invalid=True))


class Published(unittest.TestCase):
    def test_a_published_path_never_changes(self):
        before = {"paths": {"a@1": ["x", "y"]}}
        self.assertEqual(changed({}, before), [])
        self.assertEqual(changed(before, before), [])
        self.assertEqual(changed(before, {"paths": {"a@1": ["x", "y"], "a@2": ["y"]}}), [])
        for after in ({}, {"paths": None}, {"paths": {"a@1": ["y", "x"]}}, {"paths": {"a@1": ["x"]}}):
            with self.subTest(after=after):
                self.assertEqual(len(changed(before, after)), 1)

    def test_an_environment_keeps_its_folder_and_mark(self):
        dev, live = {"folder": "dev", "production": False}, {"folder": "live", "production": True}
        before = {"environments": {"development": dev, "live": live}}
        self.assertEqual(changed({}, before), [])
        self.assertEqual(changed(before, before), [])
        self.assertEqual(changed(before, {"environments": before["environments"] | {"new": dev}}), [])
        # A retired environment leaves the list. A path that still names it stops that.
        self.assertEqual(changed(before, {"environments": {"live": live}}), [])
        for wrong in (live | {"production": False}, live | {"folder": "prod"}):
            with self.subTest(wrong=wrong):
                self.assertEqual(len(changed(before, {"environments": {"development": dev, "live": wrong}})), 1)

    def test_every_real_environment_renders_with_the_file_its_cluster_reads(self):
        """platform-management gives a new cluster values-<name>.yaml, and development none."""
        real = yaml.safe_load((CHART / "values.yaml").read_text())
        for name, row in real["environments"].items():
            with self.subTest(environment=name):
                files = [] if name == "development" else [CHART / f"values-{name}.yaml"]
                for file in files:
                    self.assertEqual(yaml.safe_load(file.read_text())["releaseEnvironment"], name)
                values = placed(real, name, **({"publicRoutes": ROUTES} if row["production"] else {}))
                # The list and the environment's own file must come from the chart here.
                for key in (*real, "releaseEnvironment"):
                    if key not in ("environment", "platformProjectId", "approvedDomains"):
                        values.pop(key, None)
                # The domains that the environment's own file names, as its cluster has them.
                orders = values["approvedDomains"][0]
                for domain in {domain for file in files for domain in yaml.safe_load(file.read_text()).get("allowances", {})}:
                    project = orders["projectId"].removesuffix("orders") + domain
                    values["approvedDomains"].append(orders | {"name": domain, "projectId": project, "ownerGroup": domain + "-engineering"})
                root = template(CHART, values, files=files, as_it_is=True)
                self.assertEqual(len(select(root, "Gateway")), int(row["production"]))

    def test_the_chart_publishes_paths_it_can_render(self):
        values = yaml.safe_load((Path(CHART) / "values.yaml").read_text())
        self.assertTrue(values["paths"])
        for stages in values["paths"].values():
            self.assertLessEqual(set(stages), values["environments"].keys())


if __name__ == "__main__":
    unittest.main()
