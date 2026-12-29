# Non-HTTP admission smoke test

Run from a trusted platform-config checkout with Python 3.10+, PyYAML, Helm 3 and kubectl. Set `HELM` to the Helm binary if it is outside the command search path.

## Local only

```sh
python3 -B fleet/tests/profile_access.py
python3 -B fleet/tests/test_profile_access.py -v
```

The first command previews the disposable namespace, service accounts, admission rules, bindings and sample requests. The second uses a fake API. Use [admission.py](admission.py) with cel-python to separately exercise the CEL expressions locally.

## Development operator

Use the verified development context and the development platform project ID. The script checks the canonical GKE cluster key and the cluster-local Argo CD handoff before writing. It cannot run on staging or production.

```sh
python3 -B fleet/tests/profile_access.py --context "$DEV_CONTEXT" \
  --platform-project "$DEV_PLATFORM_PROJECT" --apply
```

The normal live test creates a restricted namespace with a random name and three service accounts with token automount disabled. It submits the policies, bindings and valid Deployment, Job and CronJob manifests using Kubernetes server-side dry run. Each manifest carries the ownership mark that Argo CD would write, because the rules refuse one without it. It creates no RBAC grants, Argo CD objects or executing workloads. A server dry run still requires create permission. This mode checks API acceptance only.

For a separate admission check, an operator with permission to create, inspect and delete cluster-level validating policies and bindings can run the following.

```sh
python3 -B fleet/tests/profile_access.py --context "$DEV_CONTEXT" \
  --platform-project "$DEV_PLATFORM_PROJECT" --apply --exercise-policy
```

This option temporarily installs three chart policies and bindings. Both selectors require the unique namespace name and a second random marker. An additional match condition limits the policies to dry-run CREATE requests in that namespace. The script waits for each policy’s observed generation and rejects type warnings. It expects all three valid dry runs to succeed and verifies that each specific policy denies a changed image and a Secret reference. Job execution, CronJob scheduling, image availability and Argo CD delivery need separate evidence.

Cleanup runs in reverse order even on a failed check. Every deletion requires the original marker and server-issued UID and uses a UID precondition. Removing the namespace also removes its service accounts. If the process dies or a create response is lost, inspect the printed paths and original run marker before taking any recovery action. Never bulk-delete by prefix or remove a replacement object.
