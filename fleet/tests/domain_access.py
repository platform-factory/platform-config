"""Check the chart's domain group in a temporary development namespace.

Preview is local. --apply requires a trusted GKE context, namespace and RBAC
administration, and Kubernetes user/group impersonation. It tests Kubernetes
authorization only. It cannot establish Google Group membership or cloud IAM.
"""

import argparse
import json
import re
import secrets
import signal
import subprocess
import sys
import time

from check import OWNER, REGISTRY, bound_domain, render, select

MARK = "platform.thecloudgeek.io/rbac-test"
RBAC = "rbac.authorization.k8s.io"


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def fixtures():
    nonce = secrets.token_hex(8)
    name = "rbac-" + nonce
    user, group = (f"{kind}-{nonce}@example.invalid" for kind in ("user", "team"))
    docs = render(
        {
            "environment": "development",
            "gitOwner": OWNER,
            "platformProjectId": "qa-dev-platform",
            "controllerRevision": "",
            "workloadRegistry": REGISTRY,
            "approvedDomains": [
                bound_domain(
                    {"name": name, "projectId": "qa-dev-" + name, "groupEmail": group, "ready": True}, []
                )
            ],
        }
    )
    (role,) = select(docs, "Role")
    (binding,) = select(docs, "RoleBinding")
    for obj in (role, binding):
        require(
            obj["apiVersion"] == RBAC + "/v1"
            and obj["metadata"]["namespace"] == name
            and obj["metadata"]["name"] == "workload-observer",
            "Unexpected RBAC target",
        )
    require(
        binding["subjects"] == [{"kind": "Group", "apiGroup": RBAC, "name": group}]
        and binding["roleRef"] == {"kind": "Role", "apiGroup": RBAC, "name": "workload-observer"},
        "Unexpected binding",
    )
    for rule in role["rules"]:
        require(
            set(rule["verbs"]) <= {"get", "list", "watch"}
            and not set(rule["resources"]).intersection({"secrets", "*"}),
            "Refusing unsafe observer permissions",
        )
    # The namespace deliberately carries no domain or project registration.
    namespace = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": name,
            "labels": {MARK: nonce, "pod-security.kubernetes.io/enforce": "restricted"},
        },
    }
    return namespace, role, binding, user, group


def invoke(context, *args, doc=None, authorization=False):
    result = subprocess.run(
        ["kubectl", "--context", context, "--request-timeout=30s", *args],
        input=json.dumps(doc) if doc is not None else "",
        text=True,
        capture_output=True,
        timeout=45,
        check=False,
    )
    output = result.stdout.strip()
    if authorization:
        if result.returncode == 0 and output == "yes":
            return True
        if result.returncode == 1 and (output == "no" or output.startswith("no - ")):
            return False
        raise RuntimeError(f"Impersonation or authorization check failed: {result.stderr.strip()}")
    require(result.returncode == 0, f"kubectl {args[0]} failed: {result.stderr.strip()}")
    if args[0] == "config":
        return output
    return json.loads(output) if output else None


def cleanup(context, name, uid, marker):
    def current():
        obj = invoke(context, "get", f"namespace/{name}", "--ignore-not-found", "-o", "json")
        if obj is None:
            return False
        metadata = obj["metadata"]
        require(
            metadata["uid"] == uid and metadata.get("labels", {}).get(MARK) == marker,
            f"Ownership changed. Refusing to remove {name}",
        )
        return True

    if current():
        options = {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": uid}}
        invoke(context, "delete", "--raw", f"/api/v1/namespaces/{name}", "-f", "-", doc=options)
        deadline = time.monotonic() + 90
        while current():
            require(time.monotonic() < deadline, f"Timed out waiting for deletion of {name}")
            time.sleep(2)
    print(f"Removed test namespace {name}")


def verify(context, project, bundle):
    namespace, role, binding, user, group = bundle
    name = namespace["metadata"]["name"]
    marker = namespace["metadata"]["labels"][MARK]
    require(
        context and re.fullmatch(r"[a-z][a-z0-9-]+-dev-platform", project),
        "Expected development target",
    )
    cluster = invoke(
        context, "config", "view", "--minify", "-o", "jsonpath={.contexts[0].context.cluster}"
    )
    require(cluster == f"gke_{project}_us-central1_dev-primary", "Wrong kubeconfig cluster")
    root = invoke(
        context, "-n", "argocd", "get", "applications.argoproj.io/workload-root", "-o", "json"
    )
    source = root["spec"]["source"]
    handoff = source["helm"]["valuesObject"]
    require(
        source["path"] == "fleet/dev"
        and handoff["environment"] == "development"
        and handoff["platformProjectId"] == project
        and any(d["name"] == "orders" and d["ready"] is True for d in handoff["approvedDomains"]),
        "Unexpected child root or project",
    )
    orders = invoke(context, "get", "namespace/orders", "-o", "json")
    require(orders["metadata"]["name"] == "orders", "Expected the Orders namespace")

    def access(verb, resource, expected=False, *, member=True, target=name):
        flags = [f"--as={user}", "--as-group=system:authenticated"]
        if member:
            flags.append(f"--as-group={group}")
        for attempt in range(6):
            allowed = invoke(
                context, "auth", "can-i", verb, resource, "-n", target, *flags, authorization=True
            )
            if allowed == expected or not expected:
                break
            if attempt < 5:
                time.sleep(1)
        label = f"{target} {verb} {resource} ({'member' if member else 'no group'})"
        require(allowed == expected, f"Unexpected authorization for {label}")
        print("Allowed" if allowed else "Denied", label)

    # Abort before creating anything if impersonation fails or the identity has prior access.
    access("get", "pods", target="orders")
    print(f"Creating temporary namespace {name}", flush=True)
    created = invoke(context, "create", "-f", "-", "-o", "json", doc=namespace)["metadata"]
    uid = created.get("uid")
    require(
        uid and created["name"] == name and created["labels"].get(MARK) == marker,
        f"Unconfirmed namespace creation. Inspect {name} before cleanup",
    )
    try:
        access("get", "pods")
        for obj in (role, binding):
            invoke(context, "-n", name, "create", "-f", "-", "-o", "json", doc=obj)
        access("get", "pods", True)
        access("list", "deployments.apps", True)
        access("get", "pods", member=False)
        for verb, resource in (
            ("get", "secrets"),
            ("create", "pods"),
            ("patch", "deployments.apps"),
            ("delete", "pods"),
        ):
            access(verb, resource)
        access("get", "pods", target="orders")
    finally:
        cleanup(context, name, uid, marker)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--context")
    parser.add_argument("--platform-project")
    parser.add_argument(
        "--apply", action="store_true", help="Create and remove the disposable fixture"
    )
    args = parser.parse_args()
    bundle = fixtures()
    if not args.apply:
        print("Offline preview. No cluster calls.")
        print(json.dumps(bundle[:3], indent=2))
        return
    if not args.context or not args.platform_project:
        parser.error("--apply requires --context and --platform-project")
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    verify(args.context, args.platform_project, bundle)
    print("Domain group authorization checks passed")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        sys.exit(str(exc))
