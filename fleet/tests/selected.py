"""Compare every selected application with an independent management handoff.

This offline check never fetches a private repository or grants deployment
authority. The protected release reader separately verifies workload content,
provenance, reviews and promotion eligibility.
"""

import json
import os
import sys

import yaml
from check import CHART, render, select

FILES = {
    "development": "values.yaml",
    "staging": "values-staging.yaml",
    "production": "values-production.yaml",
}
FIELDS = {"gitOwner", "environment", "platformProjectId", "approvedDomains"}


def verify_selection(env, path, handoff, owner):
    release = yaml.safe_load(path.read_text())
    if (
        release.get("releaseEnvironment", "development") != env
        or release.get("environment", env) != env
        or "gitOwner" in release
        or release.get("platformProjectId", "") != ""
        or release.get("approvedDomains", []) != []
        or "publicRoutes" in release
    ):
        raise ValueError("Release file cannot override installation placement")
    if handoff is None:
        if release["releases"] != [] or release.get("controllers"):
            raise ValueError(f"Missing management handoff for {env}")
        handoff = {"environment": env}
    elif (
        set(handoff) - {"publicRoutes"} != FIELDS
        or handoff["environment"] != env
        or handoff["gitOwner"] != owner
        or not owner
    ):
        raise ValueError(f"Unexpected management handoff for {env}")
    apps = select(render(handoff, value_file=path), "Application")
    expected = {r["domain"] + "-" + r["name"]: r for r in release["releases"]}
    for app in apps:
        name = app["metadata"]["name"]
        spec = app["spec"]
        source = spec["source"]
        if ("automated" in spec["syncPolicy"]) != (source["targetRevision"] == "main"):
            raise ValueError("Only a workload that follows main syncs automatically")
        if spec["project"] == "default":
            if source["repoURL"] != f"https://github.com/{owner}/platform-config.git":
                raise ValueError("Wrong controller source")
            continue
        entry = expected.pop(name, None)
        if (
            not entry
            or spec["destination"]["namespace"] != entry["domain"]
            or source["repoURL"] != f"https://github.com/{owner}/{entry['name']}"
            or source["targetRevision"] != entry["revision"]
            or app["metadata"]["annotations"]["platform.thecloudgeek.io/repository-id"]
            != entry["repositoryId"]
        ):
            raise ValueError("Unexpected workload selection")
    if expected:
        raise ValueError("Selected workload absent from render")
    return len(apps)


if __name__ == "__main__":
    try:
        owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "").lower()
        handoffs = json.loads(os.environ.get("PF_FLEET_HANDOFFS") or "{}")
        if not isinstance(handoffs, dict) or handoffs.keys() - FILES.keys():
            raise ValueError("Unexpected management handoffs")
        for env, filename in FILES.items():
            count = verify_selection(env, CHART / filename, handoffs.get(env), owner)
            print(f"{env}: checked {count} selected applications offline")
    except (AssertionError, KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
        sys.exit(f"Fleet selection rejected: {exc}")
