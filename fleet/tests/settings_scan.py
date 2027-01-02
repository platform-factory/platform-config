"""Look for dangerous settings in everything our charts make, with Kubescape.

  HELM=helm python3 -B fleet/tests/settings_scan.py RULES

RULES is a folder with security.json and default_config_inputs.json from one release of
kubescape/regolibrary. Kubescape runs without a network, and sees only those two files and
the rendered charts, never this repository. A serious finding fails, unless
settings_accepted.yaml names it with a reason.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from check import template
import test_checker
import test_falco
import test_packages
import test_runners
import test_signatures
import test_tetragon
import test_tools
import test_trivy
import yaml

IMAGE = "quay.io/kubescape/kubescape-cli:v4.0.23@sha256:48bf3e3c7e85062550ee15ef07b15f5bc21f4226f3811a64bca4e42f3dd15870"
SERIOUS = {"High", "Critical"}


def placed(docs, root, path):
    """The objects in the namespace where Argo CD puts them. Without it, no network rule matches."""
    (app,) = [o["spec"] for o in root if o["kind"] == "Application" and o["spec"].get("source", {}).get("path") == path[0] and path[1] in o["metadata"]["name"]]
    return [doc | {"metadata": {"namespace": app["destination"]["namespace"]} | doc["metadata"]} for doc in docs]


def charts():
    """Every chart that starts a container, and the root charts that hold their network rules."""
    for case, name in ((test_falco.Falco, "falco"), (test_trivy.Trivy, "trivy"), (test_runners.Runners, "runners"), (test_packages.Packages, "packages"), (test_tetragon.Tetragon, "tetragon"), (test_signatures.Signatures, "signatures")):
        case.setUpClass()
        yield case.root
        yield placed(case.made, case.root, (f"fleet/{name}", name))
    yield test_checker.Rights().render()
    for root in (test_tools.sending(), test_tools.receiving()):
        yield root
        for tool, made in test_tools.charts(root).items():
            yield placed(made, root, ("fleet/tools", tool))
    # Kubescape does not know a runner set, so it gets the pod that the controller makes from one.
    yield [{"apiVersion": "v1", "kind": "Pod"} | test_runners.runner_pod(test_runners.Runners.set)]


def scan(rendered, rules):
    """{(control, kind/namespace/name): (severity, title)} for everything that failed."""
    with tempfile.TemporaryDirectory() as folder:
        given, results = Path(folder, "given"), Path(folder, "results")
        given.mkdir()
        results.mkdir()
        (results / "none.json").write_text("[]")  # Else it downloads the exceptions of its makers.
        for number, docs in enumerate(rendered):
            (given / f"{number}.yaml").write_text(yaml.safe_dump_all(docs))
        subprocess.run(
            ["docker", "run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL", "--user", f"{os.getuid()}:{os.getgid()}", "--tmpfs", "/tmp:mode=1777", "-e", "HOME=/tmp",
             "-v", f"{given}:/given:ro", "-v", f"{Path(rules).resolve()}:/rules:ro", "-v", f"{results}:/results", IMAGE,
             "scan", "framework", "security", "/given", "--use-from", "/rules/security.json", "--controls-config", "/rules/default_config_inputs.json",
             "--exceptions", "/results/none.json", "--keep-local", "--logger", "error", "--format", "json", "--output", "/results/found.json"],
            check=True, stdout=subprocess.DEVNULL,
        )  # fmt: skip
        found = json.loads((results / "found.json").read_text())
    failed = {}
    for result in found["results"]:
        thing = "/".join(result["resourceID"].split("/")[-3:])
        for control in result["controls"]:
            if control["status"]["status"] == "failed":
                failed[control["controlID"], thing] = (control["severity"], control["name"])
    return failed


def main(rules):
    rendered = list(charts())
    bad = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "bad", "namespace": "example"},
           "spec": {"containers": [{"name": "bad", "image": "example", "securityContext": {"privileged": True}}]}}  # fmt: skip
    failed = scan([*rendered, [bad]], rules)
    # If this one passes, Kubescape is not looking, and a clean result would mean nothing.
    if ("C-0057", "example/Pod/bad") not in failed:
        sys.exit("Kubescape did not notice a privileged container")
    failed = {key: value for key, value in failed.items() if key[1] != "example/Pod/bad"}
    listed = {(item["control"], item["where"]) for item in yaml.safe_load((Path(__file__).parent / "settings_accepted.yaml").read_text()) if item["because"]}
    accepted = {key for key in failed if key in listed or (key[0], "everything") in listed}
    serious = {key for key, (severity, _) in failed.items() if severity in SERIOUS}
    for key in sorted(failed):
        severity, title = failed[key]
        print(f"{'accepted' if key in accepted else severity:9}{key[0]}  {key[1]}  {title}")
    new, gone = serious - accepted, listed - accepted - {(control, "everything") for control, _ in accepted}
    if gone:
        print("No longer found, so remove from settings_accepted.yaml:", *sorted(gone), sep="\n  ")
    if new:
        print("Serious and new. Fix it, or accept it in settings_accepted.yaml with a reason:", *sorted(new), sep="\n  ")
    sys.exit(bool(new or gone))


if __name__ == "__main__":
    main(sys.argv[1])
