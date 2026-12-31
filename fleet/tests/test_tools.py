"""The shared observability tools: off unless asked for, pinned, and inside the limits of their namespace."""

from collections import Counter
from pathlib import Path
import re
import unittest

from check import render_file, template
import yaml

FLEET = Path(__file__).resolve().parents[1]
TOOLS = ("loki", "mimir", "grafana", "collector")
PIN = "a" * 40


def values(**changes):
    prefix = "example-sharednp-"
    domains = [{"name": name, "projectId": prefix + name, "ready": True, "ownerGroup": name + "-engineering", "bindings": []}
               for name in ("cicd", "observe")]  # fmt: skip
    return {"gitOwner": "example", "environment": "shared-nonprod", "platformProjectId": prefix + "platform",
            "approvedDomains": domains, "tools": dict.fromkeys(TOOLS, PIN)} | changes  # fmt: skip


def root(**changes):
    return template(FLEET / "dev", values(**changes), files=[FLEET / "dev/values-shared-nonprod.yaml"])


def named(docs, kind):
    return {doc["metadata"]["name"]: doc for doc in docs if doc["kind"] == kind}


def amount(text):
    """CPU in thousandths, memory in MiB."""
    number, unit = re.fullmatch(r"([0-9]+)(m|Mi|Gi|)", str(text)).groups()
    return int(number) * {"m": 1, "Mi": 1, "Gi": 1024, "": 1000}[unit]


class Tools(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = root()
        cls.apps = {app["spec"]["source"]["helm"]["valuesObject"]["tool"]: app
                    for app in named(cls.root, "Application").values() if app["spec"]["source"].get("path") == "fleet/tools"}  # fmt: skip
        cls.charts = {tool: template(FLEET / "tools", app["spec"]["source"]["helm"]["valuesObject"], files=[]) for tool, app in cls.apps.items()}

    def test_off_unless_an_environment_asks(self):
        files = {path.name: yaml.safe_load(path.read_text()).get("tools") for path in (FLEET / "dev").glob("values*.yaml")}
        self.assertEqual({name for name, tools in files.items() if tools and "shared" not in name}, set())
        self.assertFalse([doc for doc in root(tools={}) if "fleet/tools" in str(doc) or "platform-collector" in str(doc)])

    def test_each_tool_has_its_own_commit(self):
        self.assertEqual(set(self.apps), set(TOOLS))
        changed = root(tools=dict.fromkeys(TOOLS, PIN) | {"loki": "b" * 40})
        moved = [name for name, app in named(changed, "Application").items() if app != named(self.root, "Application")[name]]
        self.assertEqual(moved, ["observe-loki"])

    def test_a_project_allows_exactly_what_its_tool_needs(self):
        for tool, app in self.apps.items():
            project = named(self.root, "AppProject")[app["spec"]["project"]]["spec"]
            made = {(doc["apiVersion"].rpartition("/")[0], doc["kind"]) for doc in self.charts[tool]}
            self.assertEqual(made, {(kind["group"], kind["kind"]) for kind in project["namespaceResourceWhitelist"]}, tool)
            self.assertEqual([place["namespace"] for place in project["destinations"]], [app["spec"]["destination"]["namespace"]])

    def test_exact_images_and_no_secrets(self):
        for tool, docs in self.charts.items():
            for doc in docs:
                self.assertNotEqual(doc["kind"], "Secret")
                for container in doc["spec"]["template"]["spec"]["containers"] if doc["kind"] in ("StatefulSet", "DaemonSet") else []:
                    self.assertRegex(container["image"], r"^[^@]+:[0-9.]+@sha256:[0-9a-f]{64}$")
            self.assertNotRegex(yaml.safe_dump_all(docs), r"(?i)password\s*[:=]")

    def test_the_three_fit_the_domain_budget(self):
        (quota,) = [doc for doc in self.root if doc["kind"] == "ResourceQuota" and doc["metadata"]["namespace"] == "observe"]
        used = Counter()
        for tool in ("loki", "mimir", "grafana"):
            (pod,) = [doc["spec"]["template"]["spec"] for doc in self.charts[tool] if doc["kind"] == "StatefulSet"]
            for side, sizes in pod["containers"][0]["resources"].items():
                used.update({f"{side}.{name}": amount(size) for name, size in sizes.items()})
        self.assertEqual(len(used), 4)
        for name, size in used.items():
            self.assertLess(size, amount(quota["spec"]["hard"][name]), name)

    def test_no_service_can_take_the_identity_of_a_tool(self):
        for tool in ("loki", "mimir", "grafana"):
            service = f'repositoryId: "123456"\npathVersion: reference@1\nstate: active\nworkloads:\n  {tool}: {{profile: http}}\n'
            self.assertIn("is a shared tool", render_file(self.root, f"observe/{tool}.yaml", service, invalid=True))
            render_file(self.root, f"observe/{tool}-reader.yaml", service.replace(f"  {tool}:", f"  {tool}-reader:"))

    def test_wrong_requests_are_refused(self):
        wrong = {"an unknown tool": {"tools": {"tempo": PIN}}, "a branch": {"tools": {"loki": "main"}}, "no observe domain": {"approvedDomains": values()["approvedDomains"][:1]}}
        for what, change in wrong.items():
            with self.subTest(what):
                message = template(FLEET / "dev", values(**change), files=[FLEET / "dev/values-shared-nonprod.yaml"], invalid=True)
                self.assertRegex(message, "tools")


if __name__ == "__main__":
    unittest.main()
