# Non-HTTP admission smoke test

This smoke test covers the worker, job, and scheduled job profiles. Run it from a trusted `platform-config` checkout with Python 3.10 or later, PyYAML, Helm 3, and kubectl. If the Helm binary is outside the command search path, set `HELM` to its path.

## Run the test locally

The first command previews the disposable namespace, service accounts, admission rules, bindings, and sample requests. The second uses a fake API:

```bash
python3 -B fleet/tests/profile_access.py
python3 -B fleet/tests/test_profile_access.py -v
```

To separately exercise the Common Expression Language (CEL) expressions locally, use [`admission.py`](admission.py) with `cel-python`.

## Run the test in development

This section is for the development operator. Set `DEV_CONTEXT` to the verified development context and `DEV_PLATFORM_PROJECT` to the development platform project ID. Before writing, the script checks the canonical Google Kubernetes Engine (GKE) cluster key and the cluster-local Argo CD handoff. It can't run on staging or production.

Run the normal live test, which checks API acceptance only:

```bash
python3 -B fleet/tests/profile_access.py --context "$DEV_CONTEXT" \
  --platform-project "$DEV_PLATFORM_PROJECT" --apply
```

The test creates a restricted namespace with a random name and three service accounts with token automount turned off. It submits the policies, bindings, and valid Deployment, Job, and CronJob manifests by using Kubernetes server-side dry run. Each manifest carries the ownership mark that Argo CD would write, because the rules refuse one without it.

The test creates no role-based access control (RBAC) grants, Argo CD objects, or executing workloads. A server dry run still requires create permission.

### Check that the policies refuse bad requests

This separate admission check needs an operator with permission to create, inspect, and delete cluster-level validating policies and bindings:

```bash
python3 -B fleet/tests/profile_access.py --context "$DEV_CONTEXT" \
  --platform-project "$DEV_PLATFORM_PROJECT" --apply --exercise-policy
```

The `--exercise-policy` option temporarily installs three chart policies and bindings. Both selectors require the unique namespace name and a second random marker. An additional match condition limits the policies to dry-run `CREATE` requests in that namespace.

The script waits for each policy's observed generation and rejects type warnings. It expects all three valid dry runs to succeed, and verifies that each specific policy denies a changed image and a Secret reference. Job execution, CronJob scheduling, image availability, and Argo CD delivery need separate evidence.

## Cleanup

Cleanup runs in reverse order, even on a failed check. Every deletion requires the original marker and the server-issued unique identifier (UID), and uses a UID precondition. Removing the namespace also removes its service accounts.

If the process dies or a create response is lost, inspect the printed paths and original run marker before you take any recovery action.

> **Warning:** Never bulk-delete by prefix or remove a replacement object.
