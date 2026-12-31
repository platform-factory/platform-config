# Sealed Secrets for private development

A platform operator can opt the development workload cluster into [Bitnami Sealed Secrets](https://github.com/bitnami/sealed-secrets/tree/v0.41.2). The [fleet chart](../dev/) installs it from [`bootstrap`](bootstrap/), before the services, only when [`controllers`](../README.md#independent-controller-pins) is set. Skip manual installation on a cluster where `controllers` is set. Use this pilot with disposable data only.

The [`install.yaml`](install.yaml) file creates a reserved namespace and a local Argo CD project and Application. Argo CD installs [chart 2.22.0](https://github.com/bitnami/sealed-secrets/releases/tag/helm-v2.22.0) with the controller image pinned by digest.

The installation has the following access and exposure:

- The controller can read and manage Secrets in `orders` and `platform-sealed-secrets`.
- The only cluster-level permission granted to the controller is to check whether the `orders` namespace exists.
- The CustomResourceDefinition (CRD) is cluster-wide.
- Both Services use `ClusterIP`.
- There is no ingress or grant to all authenticated users.

Keep control of the Application and project with platform operators, because together they can install cluster-wide role-based access control (RBAC) objects. The Orders workload project still admits only Deployments and Services, and its admission policy blocks secret consumption by Hello World. A separate review must authorize any workload secret delivery.

## Check the artifacts locally

You need Helm 3, Python 3 with PyYAML, Bash, kubectl, [kubeseal 0.41.2](https://github.com/bitnami/sealed-secrets/releases/tag/v0.41.2), jq, and OpenSSL. From the repository root, run the chart check and the offline smoke test:

```bash
(
  set -eu
  tmp=$(mktemp -d /tmp/pf-sealed-chart.XXXXXXXX)
  trap 'rm -rf -- "$tmp"' EXIT
  curl -fsSL -o "$tmp/chart.tgz" https://github.com/bitnami/sealed-secrets/releases/download/helm-v2.22.0/sealed-secrets-2.22.0.tgz
  python3 fleet/secrets/check.py "$tmp/chart.tgz"
)
bash fleet/secrets/smoke.sh
```

The chart check verifies the archive SHA-256 locally and inspects the rendered RBAC, image, and Services. Argo CD fetches the specified chart version from the upstream Helm repository at sync time.

The offline smoke test generates a disposable key pair and random sample in a private temporary directory. It checks decryption and rejects changes to either the namespace or the Secret name. The script removes the temporary directory on exit.

## Opt in on the workload cluster

Before you start, check the following:

- The local Argo CD root is healthy, and the `orders` namespace exists.
- No controller, key namespace, or Sealed Secrets CRD is already present. If one is, stop. Review existing ownership before any migration.
- Argo CD has outbound access to the chart repository and GitHub release assets.
- Nodes have access to Docker Hub.
- You have permission to use the Kubernetes Service proxy.

To install the controller, do the following:

1. Confirm the approved development context and platform project independently.
2. Set `DEV_CONTEXT` to the context and `DEV_PLATFORM_PROJECT` to the project ID. If you override the default kubeconfig, use an absolute path.
3. Check the cluster and create the resources:

   ```bash
   (
     set -euo pipefail
     : "${DEV_CONTEXT:?}" "${DEV_PLATFORM_PROJECT:?}"
     k=(kubectl --context "$DEV_CONTEXT")
     "${k[@]}" -n argocd get application workload-root -o json |
       jq -e --arg project "$DEV_PLATFORM_PROJECT" '
         .spec.source.repoURL == "https://github.com/platform-factory/platform-config.git"
         and .spec.source.path == "fleet/dev"
         and .spec.source.helm.valuesObject.environment == "development"
         and .spec.source.helm.valuesObject.platformProjectId == $project
         and .status.health.status == "Healthy" and .status.sync.status == "Synced"' >/dev/null
     "${k[@]}" get namespace orders -o json |
       jq -e --arg project "$DEV_PLATFORM_PROJECT" '
         .metadata.labels["platform.thecloudgeek.io/environment"] == "development"
         and .metadata.annotations["platform.thecloudgeek.io/platform-project"] == $project' >/dev/null
     existing=$("${k[@]}" get crd/sealedsecrets.bitnami.com namespace/platform-sealed-secrets --ignore-not-found -o name)
     test -z "$existing"
     "${k[@]}" create --dry-run=server -f fleet/secrets/install.yaml
     "${k[@]}" create -f fleet/secrets/install.yaml
   )
   ```

4. After Argo CD has synced the Application, check the Deployment and run the online sample with the same context:

   ```bash
   kubectl --context "$DEV_CONTEXT" -n argocd get application dev-sealed-secrets
   kubectl --context "$DEV_CONTEXT" -n platform-sealed-secrets rollout status deployment/dev-sealed-secrets
   bash fleet/secrets/smoke.sh "$DEV_CONTEXT"
   ```

The [`smoke.sh`](smoke.sh) script does the following:

1. Fetches the cluster's public certificate.
2. Creates the sample Secret with client dry run.
3. Runs `kubeseal --cert public.pem --scope strict`.
4. Runs `kubeseal --validate` against the controller.

The strict binding covers both `orders` and `orders-sealing-check`. No sample object is persisted. Validation checks decryptability only. It doesn't exercise reconciliation or workload consumption.

## Keys and recovery

The following sections cover how to protect, back up, and restore the sealing keys, how to respond to a suspected compromise, and how to update or remove the installation.

### Protect the keys

Use a distinct key set for each cluster. Fetch the public certificate through an authenticated, verified context. Restrict access to the controller namespace and its key Secrets. Protect generated Kubernetes Secrets through RBAC and encryption at rest.

Keep private keys, backups, and plaintext out of Git, shell history, chat, agent inputs, and logs.

### Back up the keys

Before you use real data, establish an encrypted off-cluster backup and test restoration in isolation. Back up all controller key Secrets labeled `sealedsecrets.bitnami.com/sealed-secrets-key` in `platform-sealed-secrets`, including historic keys. Refresh the backup after every renewal, scheduled here every 720 hours.

### Restore the keys to a replacement cluster

A fresh controller can't recover old ciphertext on its own. When you replace the same cluster, do the following:

1. Before you start the controller, restore the original labeled key Secrets in the controller namespace. If the controller is already running, restart it after you restore them.
2. Verify existing ciphertext with the restored keys.

If keys are lost, reissue the underlying credentials and seal them again.

### Respond to a suspected compromise

Renewal leaves existing credentials unchanged. If you suspect a compromise, do the following:

1. Replace the sealing key.
2. Rotate affected credentials.
3. Seal their replacements by using the new certificate.

Assume that prior ciphertext remains exposed to anyone who obtained its key. For more information, see the [upstream key guidance](https://github.com/bitnami/sealed-secrets/blob/v0.41.2/README.md#secret-rotation).

### Update or remove the installation

Automatic pruning is off. When you update the bootstrap manifest, review the live Application. Removing this directory leaves installed resources intact.

> **Warning:** Before you remove the controller, CRD, or namespace, preserve keys and inventory every dependent object.

## Registered workloads

A new service doesn't get secrets yet. Services are listed in [platform-apps](https://github.com/platform-factory/platform-apps), but secret delivery still reads the bindings that management sends with each domain. A service added only in `platform-apps` has none. The chart makes no secret rule unless a binding has `secretNames`.

The enterprise path uses [the environment bootstrap](bootstrap/) independently of the earlier development installer. A protected child handoff can include `secretNames` only within a verified workload binding and with independent controller revisions.

Support is limited to the following secrets, where `WORKLOAD` is the workload's name. Both mounts are read-only:

- `WORKLOAD-app` is mounted under `/var/run/pf-app`.
- `WORKLOAD-otlp` is mounted under `/var/run/pf-otlp`. The platform owns this secret and its three TLS files.

The [reference checks](../containers/secret_refs.py) produce volume and mount fragments. Pass the independently verified list to the container reviewer with `declarations=names`. Workloads without assignments remain stateless.

The chart checks references in Deployments, Jobs, CronJobs, and controller-created Pods, including scheduled work. To deliver secrets, do the following:

1. Apply admission rules before you deliver any secrets.
2. Wait for the local controller and certificate.
3. Use paired API dry runs for each relevant profile.
4. Confirm the registered service account and the approved image.
5. Allow a rollout only after you observe both the exact mounts and a refused sibling reference on the target under the expected policy.

The following local exercise covers Helm and the Common Expression Language (CEL). It needs no controller writes or tenant credentials:

```bash
python3 -B -m unittest discover -s fleet/tests -p test_secret_delivery.py -v
```
