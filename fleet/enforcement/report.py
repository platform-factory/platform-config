"""Read-only entry point for an isolated, base-installed comparison worker.

Reads render data only from stdin. No checkout of proposed code, credentials or writes.
"""

import argparse
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[2] / "platform-policies")]
from comparison import classify, compare, normalize, unknown
from evaluator.records import canonical, digest, loads
from release.package import verify


def report(rendered, trusted, policy, at):
    """trusted is an independent observation indexed by environment and domain/name."""
    if set(rendered) != {"development", "staging"}:
        raise ValueError("Require both child renders")
    results = {}
    for env, child in rendered.items():
        source = trusted["children"][env]
        shared = classify(
            trusted["changedPaths"], source.get("before"), child["objects"]
        )
        results[env] = {
            "risks": shared,
            "workloadRisks": {},
            "render": digest(child["objects"]),
            "decisions": [],
        }
        seen = set()
        for row in child["workloads"]:
            entry = row["selection"]
            key = entry["domain"] + "/" + entry["name"]
            if key in seen:
                raise ValueError("Duplicate selection")
            seen.add(key)
            identity = source["bindings"].get(key)
            snapshot = source["evidence"].get(key)
            changes = classify(
                [], source.get("beforeManifests", {}).get(key), row.get("manifests")
            )
            risks = (
                None
                if shared is None or changes is None
                else sorted(set(shared) | set(changes))
            )
            results[env]["workloadRisks"][key] = risks
            if not identity or not snapshot:
                results[env]["decisions"].append(
                    {
                        "key": key,
                        "decision": "hold",
                        "reasons": [
                            "owner_unresolved"
                            if not identity
                            else "provenance_unavailable"
                        ],
                    }
                )
                continue
            request = normalize(
                entry,
                child["objects"],
                row["manifests"],
                environment=env,
                change=trusted["change"],
                source=snapshot["source"],
                repository=identity["repository"],
            )
            facts = snapshot.get("facts") or unknown(request, policy, at)
            result = compare(
                request,
                identity,
                facts,
                policy,
                digest(policy),
                at,
                risks=risks,
                exception=snapshot.get("exception"),
            )
            results[env]["decisions"].append(result)
        expected = source["expectedSelections"]
        if (
            not isinstance(expected, list)
            or len(expected) != len(seen)
            or seen != set(expected)
        ):
            raise ValueError("Selection list differs from protected inventory")
        apps = [
            doc["metadata"]["name"]
            for doc in child["objects"]
            if doc["kind"] == "Application" and doc["spec"]["project"] != "default"
        ]
        if len(set(apps)) != len(apps) or not set(apps) <= {
            key.replace("/", "-") for key in seen
        }:
            raise ValueError("Unaccounted or duplicate workload Application")
    return {"mode": "report-only", "children": results, "change": trusted["change"]}


def main():
    parser = argparse.ArgumentParser()
    for arg in ("observations", "bundle", "key"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--pin", required=True)
    parser.add_argument("--at", required=True)
    args = parser.parse_args()
    policy = verify(
        loads(args.bundle.read_bytes()),
        Ed25519PublicKey.from_public_bytes(args.key.read_bytes()),
        args.pin,
        consumer="comparison/v1",
        test=True,
    )
    output = report(
        loads(sys.stdin.buffer.read(2000001)),
        loads(args.observations.read_bytes()),
        policy,
        args.at,
    )
    print(canonical(output).decode())


if __name__ == "__main__":
    main()
