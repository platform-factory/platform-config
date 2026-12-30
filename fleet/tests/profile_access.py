"""Check non-HTTP profiles. Preview locally, --apply for server dry runs in dev.

--exercise-policy additionally installs isolated admission policies temporarily.
No mode persists a Deployment, Job or CronJob or starts a workload.
"""

import argparse
import json
import re
import secrets
import signal
import subprocess
import sys
import time
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path

from check import (
    OWNER,
    REGISTRY,
    bound_domain,
    registration,
    render,
    render_services,
    select,
)
from domain_access import invoke, require
from release import marked

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "containers"))
from test_review import fixture

POLICY = "ValidatingAdmissionPolicy"
BINDING = POLICY + "Binding"
API = "admissionregistration.k8s.io/v1"
MARK = "platform.thecloudgeek.io/profile-test"
PROFILES = {"worker": "Deployment", "job": "Job", "cronjob": "CronJob"}
PATHS = {
    "Namespace": "/api/v1/namespaces",
    POLICY: f"/apis/{API}/validatingadmissionpolicies",
    BINDING: f"/apis/{API}/validatingadmissionpolicybindings",
}


def bundle():
    name = "profile-" + secrets.token_hex(7)
    marker = secrets.token_hex(12)
    services = [
        registration("smoke-" + profile, profile, index, name)
        for index, profile in enumerate(PROFILES, 1)
    ]
    docs = render(
        {
            "environment": "development",
            "controllerRevision": "",
            "gitOwner": OWNER,
            "platformProjectId": "qa-dev-platform",
            "workloadRegistry": REGISTRY,
            "approvedDomains": [bound_domain({"name": name, "projectId": "qa-dev-" + name, "ready": True}, services)],
        }
    )
    (ns,) = select(docs, "Namespace")
    require(ns["metadata"]["name"] == name, "Unexpected test namespace")
    ns["metadata"]["labels"][MARK] = marker
    accounts = select(render_services(docs, *services), "ServiceAccount")
    require(
        len(accounts) == 3
        and {a["metadata"]["name"] for a in accounts} == {s["name"] for s in services},
        "Unexpected service accounts",
    )
    for account in accounts:
        require(
            account["metadata"]["namespace"] == name
            and account["automountServiceAccountToken"] is False
            and "iam.gke.io/gcp-service-account" not in account["metadata"].get("annotations", {}),
            "Unsafe test identity",
        )
    checks = []
    for service in services:
        profile = service["profile"]
        (workload,), _ = fixture(profile, service["name"], name, service["image"])
        resource = PROFILES[profile].lower() + "s"
        policy_name = f"{resource}.{name}.platform.thecloudgeek.io"
        policy, binding = [
            next(d for d in select(docs, kind) if d["metadata"]["name"] == policy_name)
            for kind in (POLICY, BINDING)
        ]
        for obj in (policy, binding):
            require(obj["apiVersion"] == API, "Unexpected policy API")
            obj["metadata"]["labels"] = {MARK: marker}
        spec = policy["spec"]
        bound = binding["spec"]
        selector = bound["matchResources"]["namespaceSelector"]
        require(
            bound["policyName"] == policy_name
            and bound["validationActions"] == ["Deny"]
            and selector == {"matchLabels": {"kubernetes.io/metadata.name": name}},
            "Unscoped test binding",
        )
        selector["matchLabels"][MARK] = marker
        # Preserve all chart validations. Narrow matching on BOTH cluster objects.
        spec["matchConstraints"]["namespaceSelector"] = deepcopy(selector)
        spec["matchConditions"] = [
            {
                "name": "only-test-dry-run",
                "expression": f'request.namespace == "{name}" && request.operation == "CREATE" && has(request.dryRun) && request.dryRun',
            }
        ]
        # Argo CD would add this mark, and the rules refuse an object without it.
        checks.append((policy, binding, marked(workload)))
    return ns, accounts, checks


def current(context, path, uid, marker):
    prefix, name = path.rsplit("/", 1)
    kind = prefix.rsplit("/", 1)[1]
    obj = invoke(context, "get", f"{kind}/{name}", "--ignore-not-found", "-o", "json")
    if obj is not None:
        meta = obj["metadata"]
        require(
            meta.get("uid") == uid and meta.get("labels", {}).get(MARK) == marker,
            f"Ownership changed. Refusing cleanup of {path}",
        )
    return obj


def cleanup(context, path, uid, marker):
    if current(context, path, uid, marker):
        invoke(
            context,
            "delete",
            "--raw",
            path,
            "-f",
            "-",
            doc={"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": uid}},
        )
        deadline = time.monotonic() + 90
        while current(context, path, uid, marker):
            require(time.monotonic() < deadline, f"Timed out removing {path}")
            time.sleep(2)
    print("Removed", path)


def create(context, obj, *, dry=True):
    args = ["create", "-f", "-", "-o", "json", "--validate=strict"]
    if dry:
        args.append("--dry-run=server")
    else:
        require(obj["kind"] in (*PATHS, "ServiceAccount"), "A workload must never be persisted")
    if "namespace" in obj["metadata"]:
        args.extend(["--namespace", obj["metadata"]["namespace"]])
    return invoke(context, *args, doc=obj)


def install(context, stack, obj):
    path = PATHS[obj["kind"]] + "/" + obj["metadata"]["name"]
    marker = obj["metadata"]["labels"][MARK]
    print("Creating", path, flush=True)
    created = create(context, obj, dry=False)
    meta = created["metadata"]
    uid = meta.get("uid")
    require(
        uid and meta["name"] == obj["metadata"]["name"] and meta["labels"].get(MARK) == marker,
        f"Cannot verify creation. Inspect {path}",
    )
    stack.callback(cleanup, context, path, uid, marker)
    if obj["kind"] in (POLICY, BINDING):
        field = "matchConstraints" if obj["kind"] == POLICY else "matchResources"
        actual, expected = created["spec"], obj["spec"]
        require(
            actual[field]["namespaceSelector"] == expected[field]["namespaceSelector"]
            and actual.get("matchConditions") == expected.get("matchConditions")
            and actual.get("policyName") == expected.get("policyName"),
            f"Test scope changed for {path}",
        )
    if obj["kind"] == POLICY:
        deadline = time.monotonic() + 45
        while True:
            live = current(context, path, uid, marker)
            require(live, "Test policy missing")
            status = live.get("status", {})
            if status.get("observedGeneration") == live["metadata"]["generation"]:
                warnings = status.get("typeChecking", {}).get("expressionWarnings", [])
                require(not warnings, f"Policy type warnings for {path}: {warnings}")
                break
            require(time.monotonic() < deadline, f"Policy not checked: {path}")
            time.sleep(1)


def message(policy, part):
    """The refusal text of the one rule whose expression contains this part."""
    (rule,) = [v for v in policy["spec"]["validations"] if part in v["expression"]]
    return rule["message"]


def denial(context, policy, workload, change, message):
    altered = deepcopy(workload)
    spec = altered["spec"]
    if altered["kind"] == "CronJob":
        spec = spec["jobTemplate"]["spec"]
    spec["template"]["spec"]["containers"][0].update(change)
    for _ in range(12):
        try:
            create(context, altered)
        except RuntimeError as exc:
            if (
                policy["metadata"]["name"] in str(exc)
                and "denied request" in str(exc)
                and message in str(exc)
            ):
                return
            raise
        time.sleep(1)  # Allow the API server's binding cache to converge.
    raise RuntimeError(f"Unexpected admission of modified {workload['kind']}")


def verify(context, project, exercise):
    require(
        context and re.fullmatch(r"[a-z][a-z0-9-]+-dev-platform", project), "Expected development"
    )
    cluster = invoke(
        context, "config", "view", "--minify", "-o", "jsonpath={.contexts[0].context.cluster}"
    )
    require(cluster == f"gke_{project}_us-central1_dev-primary", "Wrong kubeconfig cluster")
    root = invoke(
        context, "-n", "argocd", "get", "applications.argoproj.io/workload-root", "-o", "json"
    )
    source = root["spec"]["source"]
    values = source["helm"]["valuesObject"]
    require(
        source["path"] == "fleet/dev"
        and values["environment"] == "development"
        and values["platformProjectId"] == project,
        "Wrong child root",
    )
    for path in PATHS.values() if exercise else [PATHS["Namespace"]]:
        resource = path.rsplit("/", 1)[1]
        for verb in ("get", "create", "delete"):
            require(
                invoke(context, "auth", "can-i", verb, resource, authorization=True),
                f"Need {verb} {resource} before setup",
            )
    ns, accounts, checks = bundle()
    with ExitStack() as stack:
        install(context, stack, ns)
        for account in accounts:
            create(context, account, dry=False)
        for policy, binding, workload in checks:
            if exercise:
                install(context, stack, policy)
                install(context, stack, binding)
                denial(
                    context,
                    policy,
                    workload,
                    {"image": "registry.invalid/rejected:probe"},
                    message(policy, "variables.registry"),
                )
                denial(
                    context,
                    policy,
                    workload,
                    {"envFrom": [{"secretRef": {"name": "forbidden"}}]},
                    message(policy, "envFrom"),
                )
            else:
                create(context, policy)
                create(context, binding)
            create(context, workload)
            print(
                workload["kind"],
                "accepted by server dry run",
                "and two negative cases denied" if exercise else "(schema only)",
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--context")
    parser.add_argument("--platform-project")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--exercise-policy", action="store_true")
    args = parser.parse_args()
    if not args.apply:
        if args.exercise_policy:
            parser.error("--exercise-policy requires --apply")
        print(json.dumps(bundle(), indent=2))
        return
    if not args.context or not args.platform_project:
        parser.error("Supply --context and --platform-project")
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    verify(args.context, args.platform_project, args.exercise_policy)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        sys.exit(str(exc))
