# Sealed Secrets

With [Sealed Secrets](https://github.com/bitnami/sealed-secrets/tree/v0.41.2), a service's passwords are in Git with the rest of its settings, so they're reviewed, versioned, and released the same way. Each value is locked before it's committed, and only the controller in the cluster can open it.

The following table shows where each part is stored:

| Part | What it does | Where it is |
|---|---|---|
| Certificate | Locks a secret | In Git, in [`certificates`](certificates/). It's public. |
| Private key | Opens a secret | In the cluster, and in a backup outside the cluster. Never in Git, even in a private repository. |
| Locked secret | Holds the password | In the service's own repository, with its other Kubernetes files. |
| List of services | Says which services may have a secret in an environment | In this repository, in [`values.yaml`](../README.md#secrets). |

Each environment has its own key, so a secret that's locked for development can't be opened in production.

> **Caution:** In a public repository, anyone can copy a locked secret and keep it. If a private key leaks, replace every password that was ever locked with its certificate, including the ones in old commits.

## Give a service a secret

You need `kubectl` and [kubeseal 0.41.2](https://github.com/bitnami/sealed-secrets/releases/tag/v0.41.2), but no access to the cluster. The following example gives the `status-api` workload in the `orders` domain an `API_KEY` in development:

1. In this repository, add `orders/status-api` to the environment's [list of services](../README.md#secrets).
2. In the service's repository, lock the value. The first command waits for you to paste it, and shows nothing:

   ```bash
   read -rs VALUE
   ```

   ```bash
   mkdir -p k8s/dev/status-api/templates
   printf %s "$VALUE" |
     kubectl create secret generic status-api-app --namespace orders \
       --from-file=API_KEY=/dev/stdin --dry-run=client -o json |
     kubeseal --scope strict -o yaml \
       --cert https://raw.githubusercontent.com/platform-factory/platform-config/main/fleet/secrets/certificates/development.pem \
       > k8s/dev/status-api/templates/status-api-app.yaml
   unset VALUE
   ```

   The name is the workload's name with `-app` at the end. For a workload such as `checkout--worker`, that's `checkout--worker-app`.

3. In `k8s/dev/status-api/values.yaml`, set `secret: true` under `workload`. This needs version 1.4.0 or later of the [workload chart](https://github.com/platform-factory/platform-blueprints#use-a-password-or-key).
4. Open a pull request with both files.

The service reads the value from the `/var/run/pf-app/API_KEY` file. Repeat these steps for each environment, with that environment's certificate and folder.

To change a value, lock the new one and replace the file. The service restarts with the new value. To add another key to the same file, put its name in `--from-file`, and replace the last line of the `kubeseal` command, which starts with `>`, with `--merge-into k8s/dev/status-api/templates/status-api-app.yaml`.

Reverting the commit brings the old value back, so it works only while the old password still does.

## Turn it on in an environment

Store the key outside the cluster before the controller starts. Then there's never a locked secret without a backup. In the following steps, `CONTEXT` is the cluster's name in your kubeconfig file, and `ENVIRONMENT` is the environment's name:

1. Make a key pair. The command prints the new private folder that holds it, which is `FOLDER` in the next steps:

   ```bash
   bash fleet/secrets/keys.sh make
   ```

2. Store both files from that folder in your backup, such as a password manager.
3. Put the key in the cluster:

   ```bash
   bash fleet/secrets/keys.sh put CONTEXT FOLDER
   ```

4. Copy the certificate into this repository. It's the file that ends in `.crt`:

   ```bash
   cp FOLDER/*.crt fleet/secrets/certificates/ENVIRONMENT.pem
   ```

5. Delete the folder.
6. In one pull request, add the certificate, and name a commit of this repository under `security` in [`values.yaml`](../dev/values.yaml):

   ```yaml
   security:
     development:
       sealedSecrets: "0123456789abcdef0123456789abcdef01234567"
       secrets: [orders/status-api]
   ```

7. After the merge, move the cluster's pin and sync `workload-root`.

The controller can read and write Secrets only in its own namespace and in domains where a service is allowed one. Nothing can connect to it, and it can reach only the cluster's own API.

## Keys and recovery

Kubernetes stores the private key as a Secret in the `platform-sealed-secrets` namespace. Restrict who can read that namespace. Keep private keys, backups, and plaintext out of Git, shell history, chat, agent inputs, and logs.

### Back up the keys

The key that you stored when you turned Sealed Secrets on opens everything that was locked with the certificate in Git. The controller also makes another key every 720 hours. Nothing is locked with that key unless someone fetches its certificate from the cluster instead of using the one in Git.

To copy every key that the cluster has to a new private folder, run the following command. Then store the files and delete the folder:

```bash
bash fleet/secrets/keys.sh save CONTEXT
```

### Restore the keys to a replacement cluster

A new controller can't open old secrets on its own. Put the files from your backup in a private folder, and then run the following command:

```bash
bash fleet/secrets/keys.sh put CONTEXT FOLDER
```

If the controller is already running, the command restarts it. Every locked secret in Git then opens again, without a change in any service.

If the keys are lost, issue new passwords and lock them again with a new certificate.

### Replace a key

A new key doesn't change any password. If a key might have leaked, do the following:

1. Make a new key, store it, and put it in the cluster, as described in [Turn it on in an environment](#turn-it-on-in-an-environment).
2. Replace the certificate in Git.
3. Replace every password that the old key opens, and lock the new ones.

Assume that whoever has the old key can read every secret that was locked with it. For more information, see the [upstream key guidance](https://github.com/bitnami/sealed-secrets/blob/v0.41.2/README.md#secret-rotation).

### Remove the controller

Removing the line in `values.yaml` leaves everything in the cluster.

> **Warning:** Before you remove the controller, its CustomResourceDefinition (CRD), or its namespace, store the keys and list every locked secret. Deleting a locked secret from the cluster also deletes the Secret that was made from it.

## Earlier development installer

Before the `security` setting, an operator installed the controller by hand, for development only. The files remain for a cluster that was set up that way.

A platform operator can opt the development workload cluster into [Bitnami Sealed Secrets](https://github.com/bitnami/sealed-secrets/tree/v0.41.2). The [fleet chart](../dev/) installs it from [`bootstrap`](bootstrap/), before the services, only when [`controllers`](../README.md#independent-controller-pins) is set. Skip manual installation on a cluster where `controllers` or `security.sealedSecrets` is set. Use this pilot with disposable data only.

The [`install.yaml`](install.yaml) file creates a reserved namespace and a local Argo CD project and Application. Argo CD installs [chart 2.22.0](https://github.com/bitnami/sealed-secrets/releases/tag/helm-v2.22.0) with the controller image pinned by digest.

The installation has the following access and exposure:

- The controller can read and manage Secrets in `orders` and `platform-sealed-secrets`.
- The only cluster-level permission granted to the controller is to check whether the `orders` namespace exists.
- The CustomResourceDefinition (CRD) is cluster-wide.
- Both Services use `ClusterIP`.
- There is no ingress or grant to all authenticated users.

Keep control of the Application and project with platform operators, because together they can install cluster-wide role-based access control (RBAC) objects. The Orders workload project still admits only Deployments and Services, and its admission policy blocks secret consumption by Hello World. A separate review must authorize any workload secret delivery.

### Check the artifacts locally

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

### Opt in on the workload cluster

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

## Secrets through bindings

The optional [application telemetry](../observability/#protected-telemetry) gives a workload its certificate through a binding that has `secretNames`. Use it only for that. For a service's own secret, see [Give a service a secret](#give-a-service-a-secret). A domain can't use both.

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
