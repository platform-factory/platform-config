"""Refuse a change to a published path, or to an environment that is in use.

  python3 fleet/tests/paths.py BEFORE/values.yaml AFTER/values.yaml

Every service that names a path relies on it staying the same. A changed path would
move all of them at once, production included. Publish the next version instead, and
each service moves when its own file in platform-apps names it.

An environment's folder is part of its projects' names, and its production mark decides
what may be public. Its cluster stops rendering if either no longer fits.
"""

import sys
from pathlib import Path

import yaml


def changed(before, after):
    """One message for each published path that is gone or different, and each changed environment."""
    problems = []
    for name, stages in (before.get("paths") or {}).items():
        now = (after.get("paths") or {}).get(name)
        if now != stages:
            what = "is gone" if now is None else f"changed from {stages} to {now}"
            problems.append(f"{name} {what}. Publish a new version and leave this one as it is")
    for name, row in (before.get("environments") or {}).items():
        now = (after.get("environments") or {}).get(name, row)
        if now != row:
            problems.append(f"{name} changed from {row} to {now}. Add another environment instead")
    return problems


def main():
    before, after = (yaml.safe_load(Path(path).read_text()) for path in sys.argv[1:3])
    problems = changed(before, after)
    for problem in problems:
        print(f"::error::{problem}")
    if not problems:
        print("ok   every published path and environment is unchanged")
    sys.exit(bool(problems))


if __name__ == "__main__":
    main()
