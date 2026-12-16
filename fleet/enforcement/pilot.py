"""Reproduce the fixed v0.2.0 comparison offline, including the original staging input."""

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

HERE = Path(__file__).resolve().parent
BASE = HERE.parents[2]
sys.path[:0] = [str(HERE), str(BASE / "platform-policies"), str(HERE.parent / "tests")]
from comparison import compare, normalize, unknown
from evaluator.records import digest, loads
from release.package import verify

SOURCES = {
    "development": "cca56b3e26d0f76562ea1cf1ebdcf27ccfd9991f",
    "staging": "989361e55bf83ccc04e2ac7a67b19dd38397866b",
}
AT = "2026-12-13T23:00:00Z"


def git(repo, *args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-C", BASE / repo, *args], timeout=30
    )


def snapshot(repo, revision, directory, path, anchor):
    # Verify against the manifest pin and the local checkout, without a mutable remote ref.
    git(repo, "merge-base", "--is-ancestor", anchor, "HEAD")
    if revision != anchor:
        git(repo, "merge-base", "--is-ancestor", revision, anchor)
    data = git(repo, "archive", revision, "--", path)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        if any(not (entry.isfile() or entry.isdir()) for entry in archive):
            raise ValueError("Only regular files and directories are permitted")
        archive.extractall(directory, filter="data")


def placement(environment):
    """The original tag only understood this three-field, Orders-only handoff."""
    slug = {"development": "dev", "staging": "staging"}[environment]
    return {
        "environment": environment,
        "platformProjectId": f"example-{slug}-platform",
        "approvedDomains": [
            {"name": "orders", "projectId": f"example-{slug}-orders", "ready": True}
        ],
    }


def run():
    evidence = Path(os.getenv("PF_TRIAL_EVIDENCE", BASE / "evidence"))
    assets = evidence / "policy"
    pin = loads((assets / "pins.json").read_bytes())["current"]
    policy = verify(
        loads((assets / "current.json").read_bytes()),
        Ed25519PublicKey.from_public_bytes((assets / "test.pub").read_bytes()),
        pin,
        consumer="comparison/v1",
        test=True,
    )
    baseline = BASE.parent / "review/release-v0.2.0/assets"
    manifest = (baseline / "manifest.json").read_bytes()
    if (baseline / "SHA256SUMS").read_text().split() != [
        hashlib.sha256(manifest).hexdigest(),
        "manifest.json",
    ]:
        raise ValueError("Historical release checksum mismatch")
    release = loads(manifest)
    revision = release["repositories"]["platform-config"]
    candidate = release["unpromoted_build"]
    if (
        not release["repositories"].items()
        <= loads((evidence / "upstream.json").read_bytes()).items()
        or candidate["source"] != release["repositories"]["hello-world"]
    ):
        raise ValueError("Select the reviewed v0.2.0 baseline")
    frozen = (
        git("platform-config", "show", revision + ":fleet/tests/staging-source.txt")
        .decode()
        .strip()
    )
    git("platform-config", "merge-base", "--is-ancestor", frozen, revision)
    saved = loads(
        git("platform-config", "show", frozen + ":fleet/dev/values.yaml"), authored=True
    )
    reports = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        snapshot("platform-config", revision, root, "fleet/dev", revision)
        chart = root / "fleet/dev"
        for environment, short in [("development", "dev"), ("staging", "staging")]:
            path = chart / ("values.yaml" if short == "dev" else "values-staging.yaml")
            child = list(
                filter(
                    None,
                    yaml.safe_load_all(
                        subprocess.check_output(
                            [
                                os.getenv("HELM", "helm"),
                                "template",
                                "test",
                                chart,
                                "--namespace",
                                "argocd",
                                "--kube-version",
                                "1.34.0",
                                "-f",
                                path,
                                "-f",
                                "-",
                            ],
                            input=json.dumps(placement(environment)).encode(),
                            timeout=30,
                        )
                    ),
                )
            )
            (selection,) = loads(path.read_bytes(), authored=True)["releases"]
            if short == "staging" and not any(
                all(
                    x[k] == selection[k]
                    for k in ("domain", "name", "image", "repositoryId")
                )
                for x in saved["releases"]
            ):
                raise ValueError("Promotion does not match saved development input")
            repo = selection["name"]
            source = SOURCES[environment]
            git(repo, "merge-base", "--is-ancestor", source, selection["revision"])
            snapshot(
                repo,
                selection["revision"],
                root / short,
                "k8s",
                release["repositories"][repo],
            )
            docs = list(
                yaml.safe_load_all(
                    subprocess.check_output(
                        ["kubectl", "kustomize", root / short / "k8s" / short],
                        timeout=30,
                    )
                )
            )
            request = normalize(
                selection,
                child,
                docs,
                change=revision,
                source=source,
                environment=environment,
                repository="platform-factory/" + repo,
            )
            expected = release["pilot_workload_selections"][short]
            if (request["digest"], request["overlay"]) != (
                expected["image_digest"],
                expected["overlay_commit"],
            ):
                raise ValueError("Selection differs from manifest")
            proposed = compare(
                request,
                None,
                unknown(request, policy, AT),
                policy,
                digest(policy),
                AT,
                risks=None,
            )
            # Reject cross-subject use before trusting any signature or scan.
            # The historical record contains no authenticated current proof.
            if request["digest"] == candidate["digest"]:
                raise ValueError("Candidate unexpectedly selected")
            reports.append(
                {
                    "current": "selected",
                    "proposed": proposed,
                    "candidateEvidence": {
                        "decision": "deny",
                        "reasons": ["subject_mismatch"],
                        "selectedDigest": request["digest"],
                        "candidateDigest": candidate["digest"],
                        "target": proposed["target"],
                    },
                }
            )
    return {
        "mode": "report-only",
        "package": pin,
        "promotionSource": frozen,
        "comparisons": reports,
        "candidate": {
            "status": "unselected",
            "digest": candidate["digest"],
            "source": candidate["source"],
            "verification": "historical release receipt only",
        },
    }


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
