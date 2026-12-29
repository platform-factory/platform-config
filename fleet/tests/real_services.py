"""Render every real platform-apps file with each fleet/service chart given.

  HELM=helm python3 fleet/tests/real_services.py PLATFORM_APPS CHART [CHART ...]
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

FOLDERS = {"development": "dev", "staging": "staging", "production": "prod"}
KINDS = ["AppProject", "Application", "ServiceAccount"]
apps, *charts = map(Path, sys.argv[1:])
fleet = yaml.safe_load((Path(__file__).parent.parent / "dev/values.yaml").read_text())
files = [f for f in sorted(apps.glob("*/*.yaml")) if f.parent.name not in {".github", "scripts", "tests"}]
if not files or not charts:
    sys.exit("Give a platform-apps checkout with service files, and at least one chart")

for chart in charts:
    for file in files:
        listed = yaml.safe_load(file.read_text())["environments"]
        for environment, folder in FOLDERS.items():
            platform = {
                "domain": file.parent.name, "name": file.stem, "environment": environment, "folder": folder,
                "gitOwner": "platform-factory", "projectId": f"example-{folder}-platform",
                "registry": fleet["workloadRegistry"],
            }
            command = [os.environ.get("HELM", "helm"), "template", "service", str(chart), "-n", "argocd", "-f", str(file), "-f", "-"]
            result = subprocess.run(command, input=json.dumps({"platform": platform}), text=True, capture_output=True)
            if result.returncode:
                sys.exit(f"{file} does not render for {environment} with {chart}: {result.stderr}")
            made = sorted(o["kind"] for o in yaml.safe_load_all(result.stdout) if o)
            if made != (KINDS if environment in listed else []):
                sys.exit(f"{file} makes {made} in {environment} with {chart}")
    print(f"{chart}: {len(files)} services render in every environment")
