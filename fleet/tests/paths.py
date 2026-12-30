"""Refuse a change to a published path.

  python3 fleet/tests/paths.py BEFORE/values.yaml AFTER/values.yaml

Every service that names a path relies on it staying the same. A changed path would
move all of them at once, production included. Publish the next version instead, and
each service moves when its own file in platform-apps names it.
"""

import sys
from pathlib import Path

import yaml


def changed(before, after):
    """One message for each published path that is gone or different."""
    problems = []
    for name, stages in (before.get("paths") or {}).items():
        now = (after.get("paths") or {}).get(name)
        if now != stages:
            what = "is gone" if now is None else f"changed from {stages} to {now}"
            problems.append(f"{name} {what}. Publish a new version and leave this one as it is")
    return problems


def main():
    before, after = (yaml.safe_load(Path(path).read_text()) for path in sys.argv[1:3])
    problems = changed(before, after)
    for problem in problems:
        print(f"::error::{problem}")
    if not problems:
        print("ok   every published path is unchanged")
    sys.exit(bool(problems))


if __name__ == "__main__":
    main()
