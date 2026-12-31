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
CERTIFICATE = "-----BEGIN CERTIFICATE-----\nZXhhbXBsZQ==\n-----END CERTIFICATE-----\n"
SETTINGS = yaml.safe_load((FLEET / "dev/values.yaml").read_text())
SENDERS = SETTINGS["connection"]["senders"]


def values(folder="sharednp", **changes):
    prefix = f"example-{folder}-"
    domains = [{"name": name, "projectId": prefix + name, "ready": True, "ownerGroup": name + "-engineering", "bindings": []}
               for name in ("cicd", "observe")]  # fmt: skip
    return {"gitOwner": "example", "environment": "shared-nonprod", "platformProjectId": prefix + "platform",
            "approvedDomains": domains, "tools": dict.fromkeys(TOOLS, PIN)} | changes  # fmt: skip


def root(**changes):
    return template(FLEET / "dev", values(**changes), files=[FLEET / "dev/values-shared-nonprod.yaml"])


def receiving(**changes):
    """shared-prod, with every tool and the receiver."""
    changes = {"environment": "shared-prod", "tools": dict.fromkeys((*TOOLS, "receiver"), PIN)} | changes
    return template(FLEET / "dev", values("sharedprd", **changes), files=[FLEET / "dev/values-shared-prod.yaml"])


def sending(environment="development", invalid=False, connection=None, **changes):
    """An environment that sends, and stores nothing itself."""
    folder = SETTINGS["environments"][environment]["folder"]
    link = {"certificate": CERTIFICATE, "senders": {environment: {"collector": PIN}}} | (connection or {})
    given = {"gitOwner": "example", "environment": environment, "platformProjectId": f"example-{folder}-platform", "approvedDomains": [], "connection": link}
    own = FLEET / f"dev/values-{(given | changes)['environment']}.yaml"
    return template(FLEET / "dev", given | changes, files=[own] if own.exists() else [], invalid=invalid)


def charts(docs):
    """What each tool's Argo CD Application would make."""
    apps = [app["spec"]["source"] for app in named(docs, "Application").values() if app["spec"]["source"].get("path") == "fleet/tools"]
    return {app["helm"]["valuesObject"]["tool"]: template(FLEET / "tools", app["helm"]["valuesObject"], files=[]) for app in apps}


def config(docs, name):
    """A tool's settings file, as the tool would read it."""
    return yaml.safe_load(named(docs, "ConfigMap")[name]["data"][name + ".yaml"])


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
        for docs in (self.root, receiving(), sending()):
            made = charts(docs)
            for app in named(docs, "Application").values():
                if app["spec"]["source"].get("path") != "fleet/tools":
                    continue
                tool = app["spec"]["source"]["helm"]["valuesObject"]["tool"]
                project = named(docs, "AppProject")[app["spec"]["project"]]["spec"]
                kinds = {(doc["apiVersion"].rpartition("/")[0], doc["kind"]) for doc in made[tool]}
                self.assertEqual(kinds, {(kind["group"], kind["kind"]) for kind in project["namespaceResourceWhitelist"]}, tool)
                self.assertEqual([place["namespace"] for place in project["destinations"]], [app["spec"]["destination"]["namespace"]])

    def test_exact_images_and_no_secrets(self):
        for docs in [*self.charts.values(), charts(receiving())["receiver"], charts(sending())["collector"]]:
            for doc in docs:
                self.assertNotEqual(doc["kind"], "Secret")
                for container in doc["spec"]["template"]["spec"]["containers"] if doc["kind"] in ("StatefulSet", "DaemonSet", "Deployment") else []:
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

    def test_nobody_sends_until_their_own_line_says_so(self):
        self.assertEqual({sender["collector"] for sender in SENDERS.values()} | {SETTINGS["connection"]["certificate"]}, {""})
        quiet = {name: sender | {"collector": ""} for name, sender in SENDERS.items()}
        for name in SENDERS:
            # Another environment being on changes nothing here.
            others = {other: {"collector": PIN if other != name else ""} for other in SENDERS}
            off = sending(name, connection={"certificate": "", "senders": quiet})
            self.assertEqual(sending(name, connection={"senders": others}), off)
            self.assertFalse([doc for doc in off if "fleet/tools" in str(doc) or "platform-collector" in str(doc)])

    def test_a_sender_gets_only_a_collector_and_one_way_out(self):
        for name, line in SENDERS.items():
            docs = sending(name)
            self.assertEqual(set(charts(docs)), {"collector"})
            self.assertNotIn("observe", named(docs, "Namespace"))
            rule = next(doc for doc in docs if doc["kind"] == "NetworkPolicy" and doc["metadata"]["namespace"] == "platform-collector")
            away = [way for way in rule["spec"]["egress"] if "to" in way]
            self.assertEqual(away, [{"to": [{"ipBlock": {"cidr": line["address"] + "/32"}}], "ports": [{"protocol": "TCP", "port": line["port"]}]}])
            made = charts(docs)["collector"]
            settings = config(made, "collector")
            self.assertEqual(settings["exporters"]["otlphttp"]["endpoint"], f"https://{line['address']}:{line['port']}")
            self.assertEqual(set(settings["exporters"]), {"otlphttp"})
            self.assertTrue(settings["extensions"]["bearertokenauth"]["wait_for_token_file"], "a token that is never renewed must show at the start")
            (pod,) = [doc["spec"]["template"]["spec"] for doc in made if doc["kind"] == "DaemonSet"]
            (token,) = [volume["projected"]["sources"][0]["serviceAccountToken"] for volume in pod["volumes"] if "projected" in volume]
            self.assertEqual((token["audience"], token["expirationSeconds"]), (settings["exporters"]["otlphttp"]["tls"]["server_name_override"], 3600))

    def test_two_certificates_while_one_replaces_the_other(self):
        both = charts(sending(connection={"certificate": CERTIFICATE + CERTIFICATE.replace("ZXhh", "YXhh")}))["collector"]
        self.assertEqual(named(both, "ConfigMap")["collector"]["data"]["receiver.crt"].count("BEGIN CERTIFICATE"), 2)
        before, after = (next(doc["spec"]["template"] for doc in docs if doc["kind"] == "DaemonSet") for docs in (charts(sending())["collector"], both))
        self.assertNotEqual(before, after, "a new certificate must restart the collector")

    def test_each_port_belongs_to_one_environment(self):
        docs = receiving()
        made = charts(docs)["receiver"]
        settings = config(made, "receiver")
        self.assertEqual(set(settings["service"]["pipelines"]), {f"{kind}/{name}" for name in SENDERS for kind in ("logs", "metrics")})
        for name, line in SENDERS.items():
            door = settings["receivers"]["otlp/" + name]["protocols"]["http"]
            self.assertTrue(door["endpoint"].endswith(f":{line['port']}"))
            self.assertEqual(door["auth"]["authenticator"], "oidc/" + name)
            (known,) = settings["extensions"]["oidc/" + name]["providers"]
            folder = SETTINGS["environments"][name]["folder"]
            cluster = f"https://container.googleapis.com/v1/projects/example-{folder}-platform/locations/us-central1/clusters/{folder}-primary"
            self.assertEqual(known, {"issuer_url": cluster, "jwks_url": cluster + "/jwks", "audience": "receiver.shared-prod"})
            for kind in ("logs", "metrics"):
                flow = settings["service"]["pipelines"][f"{kind}/{name}"]
                self.assertEqual((flow["receivers"], flow["exporters"]), (["otlp/" + name], [f"otlphttp/{kind}-{name}"]))
                self.assertEqual(settings["exporters"][f"otlphttp/{kind}-{name}"]["headers"], {"X-Scope-OrgID": name})
        ports = {line["port"] for line in SENDERS.values()}
        service = named(made, "Service")["receiver"]["spec"]
        self.assertEqual({port["port"] for port in service["ports"]}, ports)
        self.assertEqual(service["loadBalancerSourceRanges"], [SETTINGS["connection"]["range"]])
        rule = next(doc for doc in docs if doc["kind"] == "NetworkPolicy" and doc["metadata"]["namespace"] == "platform-receiver")
        self.assertEqual({port["port"] for port in rule["spec"]["ingress"][0]["ports"]}, ports)

    def test_grafana_shows_every_sender_and_its_own(self):
        sources = yaml.safe_load(next(text for doc in charts(receiving())["grafana"] if doc["kind"] == "ConfigMap" for text in doc["data"].values() if "datasources:" in text))
        self.assertEqual({source["name"] for source in sources["datasources"]}, {f"{kind} {name}" for kind in ("Logs", "Metrics") for name in (*SENDERS, "shared-prod")})

    def test_a_wrong_connection_is_refused(self):
        key = CERTIFICATE.replace("CERTIFICATE", "PRIVATE KEY")
        on = {"development": {"collector": PIN}}
        far = {"elsewhere": {"address": "10.9.0.250", "port": 4409, "collector": ""}}
        wrong = {
            "no certificate": ({"connection": {"certificate": "", "senders": on}}, "needs the receiver's certificate"),
            "a private key": ({"connection": {"certificate": key, "senders": on}}, "connection.certificate|connection/certificate"),
            "a branch": ({"connection": {"senders": {"development": {"collector": "main"}}}}, "connection.senders.development.collector|connection/senders/development/collector"),
            "storing and sending": ({"tools": {"loki": PIN}}, "either stores or sends"),
            "the receiver in another environment": ({"tools": {"receiver": PIN}, "connection": {"senders": {}}}, "names shared-prod as the receiver"),
            "a sender nobody knows": ({"environment": "shared-prod", "tools": {"receiver": PIN}, "connection": {"senders": far}}, "elsewhere cannot send"),
        }
        for what, (change, reason) in wrong.items():
            with self.subTest(what):
                self.assertRegex(sending(invalid=True, **change), reason)


if __name__ == "__main__":
    unittest.main()
