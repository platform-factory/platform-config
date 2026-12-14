"""Verify both pinned pilot overlays and the exact historical promotion input."""

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import yaml

from check import CHART, placement, render
from release import require

HELLO = "https://github.com/platform-factory/hello-world.git"
REPO_ID = "1495124721"


def git(*args):
    return subprocess.check_output(["git", *map(str, args)], text=True).strip()


def verify(folder):
    pin = (CHART.parent / "tests/staging-source.txt").read_text().strip()
    require(re.fullmatch("[a-f0-9]{40}", pin), "Invalid development commit")
    git("merge-base", "--is-ancestor", pin, "HEAD")
    snapshot = folder / "source.yaml"
    snapshot.write_text(git("show", pin + ":fleet/dev/values.yaml") + "\n")
    checkout = folder / "hello-world"
    git("clone", "--quiet", "--no-checkout", HELLO, checkout)
    for env, filename in (("development", "values.yaml"), ("staging", "values-staging.yaml")):
        source = CHART / filename
        child = placement(env)
        render(child, value_file=source)
        entries = yaml.safe_load(source.read_text())["releases"]
        entries = [e for e in entries if (e["name"], e["domain"]) == ("hello-world", "orders")]
        if not entries:
            print(env, "no Orders Hello World selection")
            continue
        require(len(entries) == 1, "Ambiguous pilot release")
        revision = entries[0]["revision"]
        require(re.fullmatch("[a-f0-9]{40}", revision), "Invalid workload commit")
        git("-C", checkout, "merge-base", "--is-ancestor", revision, "origin/main")
        git("-C", checkout, "checkout", "--quiet", "--detach", revision)
        values = folder / "child.json"
        values.write_text(json.dumps(child))
        subprocess.run([
            sys.executable, str(Path(__file__).with_name("release.py")), str(checkout),
            str(values), "--repository-id", REPO_ID, "--release", str(source),
            *(["--promoted-from", str(snapshot)] if env == "staging" else []),
        ], check=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        verify(Path(directory))
