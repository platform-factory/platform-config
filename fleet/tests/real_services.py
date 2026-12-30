"""Render every real platform-apps file with each fleet/service chart given.

  HELM=helm python3 fleet/tests/real_services.py PLATFORM_APPS CHART [CHART ...]
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

KINDS = ["AppProject", "Application", "ServiceAccount"]
apps, *charts = map(Path, sys.argv[1:])
fleet = yaml.safe_load((Path(__file__).parent.parent / "dev/values.yaml").read_text())
files = [f for f in sorted(apps.glob("*/*.yaml")) if f.parent.name not in {".github", "scripts", "tests"}]
if not files or not charts:
    sys.exit("Give a platform-apps checkout with service files, and at least one chart")

for chart in charts:
    for file in files:
        service = yaml.safe_load(file.read_text())
        # A file in the format before several workloads lists its environments itself.
        workloads = service.get("workloads", [file.stem])
        if service.get("state") == "retired":  # Its path may no longer exist.
            stages = []
        else:
            stages = service.get("environments") or fleet["paths"].get(service.get("pathVersion"), [])
        for environment, settings in fleet["environments"].items():
            folder = settings["folder"]
            platform = {
                "domain": file.parent.name, "name": file.stem, "environment": environment, "folder": folder,
                "gitOwner": "platform-factory", "projectId": f"example-{folder}-platform",
                "registry": fleet["workloadRegistry"],
                "paths": [{"name": name, "stages": order} for name, order in fleet["paths"].items()],
            }
            command = [os.environ.get("HELM", "helm"), "template", "service", str(chart), "-n", "argocd", "-f", str(file), "-f", "-"]
            result = subprocess.run(command, input=json.dumps({"platform": platform}), text=True, capture_output=True)
            if result.returncode:
                sys.exit(f"{file} does not render for {environment} with {chart}: {result.stderr}")
            made = sorted(o["kind"] for o in yaml.safe_load_all(result.stdout) if o)
            if made != (sorted(KINDS * len(workloads)) if environment in stages else []):
                sys.exit(f"{file} makes {made} in {environment} with {chart}")
    print(f"{chart}: {len(files)} services render in every environment")
