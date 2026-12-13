# Review a rendered workload locally

Use [review.py](review.py) to check one workload repository's rendered Kubernetes YAML before proposing a release. The tool reads standard input and makes no cluster, registry or Git calls. It needs Python 3.10+ and PyYAML. The [fleet chart](../README.md#container-workloads) supports all four profiles below. The private deployment example uses an HTTP service in Orders. A successful review grants no access and changes no admission policy.

From the platform-config checkout, choose the expected workload type, namespace, name and full image reference independently of the submitted manifests. Use the approved domain registration, workload binding and build digest. The workload name is also its approved Kubernetes service account name. Never derive approval arguments from the YAML being checked.

For the current pilot, a platform reviewer can take the digest from the reviewed [development values](../dev/values.yaml). Run the following against the approved Hello World checkout.

```sh
set -o pipefail
kubectl kustomize ../hello-world/k8s/dev |
  python3 fleet/containers/review.py --kind http --namespace orders \
    --name hello-world --image "$APPROVED_IMAGE"
```

For an already rendered manifest, redirect `< rendered.yaml` into the same Python command. A check failure returns a nonzero exit code. The tool never runs workload code or Kustomize plugins.

## Supported development profiles

| `--kind` | Required objects | Additional checks |
|---|---|---|
| `http` | One apps/v1 Deployment and one v1 Service | One replica, named HTTP port 8080, readiness on /healthz, private ClusterIP port 80 |
| `worker` | One apps/v1 Deployment | One replica with no declared listener or Service |
| `job` | One batch/v1 Job | One completion at a time, restart Never, explicit backoff limit 0–3 and deadline 1–3600 seconds |
| `cronjob` | One batch/v1 CronJob | Same Job requirements, concurrency Forbid and five schedule fields using integers, `*` or `*/N` |

The local profiles intentionally accept a small subset of Kubernetes. A bundle is limited to 64 KiB. Each object carries only the approved name and namespace in its metadata. Pod labels and any selectors use only `app.kubernetes.io/name` with the workload name. A single non-root container uses a digest-pinned image whose final repository segment matches the workload name. It runs with RuntimeDefault seccomp, no privilege escalation, all capabilities dropped, a read-only root filesystem and service account token automount disabled.

Each container sets positive CPU requests and limits in millicores (`m`) and memory in mebibytes (`Mi`). Requests cannot exceed limits. For this small local profile, the limits are capped at 1000m and 1024Mi per container. Cluster quota and actual capacity are checked separately.

The checker rejects unknown fields and extra resources, including infrastructure declarations for VMs, functions or networks, plus Secrets, service accounts, RBAC, sidecars, volumes, host access, command overrides and annotations. The sole accepted environment setting is the literal `PF_TELEMETRY=enabled` for the Orders Hello World HTTP fixture. Secret references remain forbidden. The checker cannot verify repository ownership, image contents, cloud IAM or runtime behavior. The release review, image scanning and Kubernetes admission checks remain separate.

## Test without infrastructure

```sh
python3 -m unittest discover -s fleet/containers -v
```

The separate [GKE admission trial](https://github.com/platform-factory/platform-config/pull/64) used server-side dry runs for the three non-HTTP profiles. The [tests](test_review.py) construct synthetic manifests in memory for all four profiles and exercise rejection cases across every controller.
