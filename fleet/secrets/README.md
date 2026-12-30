# Sealed Secrets for private development

A platform operator can opt the development workload cluster into [Bitnami Sealed Secrets](https://github.com/bitnami/sealed-secrets/tree/v0.41.2). The [fleet chart](../dev/) installs it from [bootstrap](bootstrap/), before the services, only when [`controllers`](../README.md#independent-controller-pins) is set. Skip manual installation on a cluster where it is set. Use this pilot with disposable data only.

[install.yaml](install.yaml) creates a reserved namespace and a local Argo CD project and Application. Argo installs [chart 2.22.0](https://github.com/bitnami/sealed-secrets/releases/tag/helm-v2.22.0) with the controller image pinned by digest. The controller can read and manage Secrets in `orders` and `platform-sealed-secrets`. The only cluster-level permission granted to it is to check whether the Orders namespace exists. The CRD is cluster-wide. Both Services use ClusterIP. There is no ingress or grant to all authenticated users.

Keep control of the Application and project with platform operators. They can install cluster RBAC. The Orders workload project still admits only Deployments and Services, and its admission policy blocks secret consumption by Hello World. A separate review must authorize any workload secret delivery.

## Check the artifacts locally

Use Helm 3, Python 3 with PyYAML, Bash, kubectl, [kubeseal 0.41.2](https://github.com/bitnami/sealed-secrets/releases/tag/v0.41.2), jq and OpenSSL. Run from the repository root.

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

The chart check verifies the archive SHA-256 locally and inspects the rendered RBAC, image and Services. Argo fetches the specified chart version from the upstream Helm repository at sync time. The offline smoke test generates a disposable key pair and random sample in a private temporary directory. It checks decryption and rejects changes to either the namespace or the Secret name. The temporary directory is removed on exit.

## Opt in on the workload cluster

Confirm the approved development context and platform project independently. Set `DEV_CONTEXT` and `DEV_PLATFORM_PROJECT` accordingly. The local Argo CD root must be healthy and Orders must already exist. Stop if a controller, key namespace or Sealed Secrets CRD is already present. Review existing ownership before any migration. Argo needs outbound access to the chart repository and GitHub release assets. Nodes need access to Docker Hub.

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

Once Argo has synced the Application, check the Deployment and run the online sample with the same context. The operator needs permission to use the Kubernetes Service proxy. Use an absolute kubeconfig path if overriding the default.

```bash
kubectl --context "$DEV_CONTEXT" -n argocd get application dev-sealed-secrets
kubectl --context "$DEV_CONTEXT" -n platform-sealed-secrets rollout status deployment/dev-sealed-secrets
bash fleet/secrets/smoke.sh "$DEV_CONTEXT"
```

[smoke.sh](smoke.sh) fetches the cluster's public certificate, creates the sample Secret with client dry run, then runs `kubeseal --cert public.pem --scope strict` and `kubeseal --validate` against the controller. The strict binding covers both `orders` and `orders-sealing-check`. No sample object is persisted. Validation checks decryptability only. It does not exercise reconciliation or workload consumption.

## Keys and recovery

- Use a distinct key set per cluster. Fetch the public certificate through an authenticated, verified context. Restrict access to the controller namespace and its key Secrets. Protect generated Kubernetes Secrets through RBAC and encryption at rest.
- Before using real data, establish an encrypted off-cluster backup and test restoration in isolation. Back up **all** controller key Secrets labeled `sealedsecrets.bitnami.com/sealed-secrets-key` in `platform-sealed-secrets`, including historic keys. Refresh the backup after every renewal, scheduled here every 720 hours. Keep private keys, backups and plaintext out of Git, shell history, chat, agent inputs and logs.
- For a replacement of the same cluster, restore the original labeled key Secrets in the controller namespace before starting the controller. Restart it if already running. Verify existing ciphertext with the restored keys. A fresh controller cannot recover old ciphertext on its own. If keys are lost, reissue the underlying credentials and seal them again.
- Renewal leaves existing credentials unchanged. On suspected compromise, replace the sealing key first, then rotate affected credentials and seal their replacements using the new certificate. Assume prior ciphertext remains exposed to anyone who obtained its key. See the [upstream key guidance](https://github.com/bitnami/sealed-secrets/blob/v0.41.2/README.md#secret-rotation).
- Automatic pruning is off. Review the live Application when updating the bootstrap manifest. Removing this directory leaves installed resources intact. Preserve keys and inventory every dependent object before removing the controller, CRD or namespace.

## Registered workloads

**A new service gets no secrets yet.** Services are listed in [platform-apps](https://github.com/platform-factory/platform-apps), but secret delivery still reads the bindings that management sends with each domain. A service added only in platform-apps has none. The chart makes no secret rule unless a binding has `secretNames`.

The enterprise path uses [the environment bootstrap](bootstrap/) independently
of the legacy development installer. A protected child handoff can include
`secretNames` only within a verified workload binding and with independent
controller revisions. Support is limited to `<workload>-app` and
`<workload>-otlp`, mounted read-only under `/var/run/pf-app` and
`/var/run/pf-otlp`. The platform owns the second secret and its three TLS files.
The [reference checks](../containers/secret_refs.py) produce volume and mount
fragments. Pass the independently verified list to the container reviewer with
`declarations=names`. Workloads without assignments remain stateless.

The chart checks Deployment, Job, CronJob and controller-created Pod references,
including scheduled work. Apply admission rules before delivering secrets.
Wait for the local controller and certificate, then use paired API dry runs
for each relevant profile. Only allow a rollout after both the exact mounts
and a refused sibling reference have been observed on the target under the
expected policy. Confirm the registered service account and the approved image. No controller writes or tenant credentials are needed
for the following local Helm and CEL exercise.

```sh
python3 -B -m unittest discover -s fleet/tests -p test_secret_delivery.py -v
```
