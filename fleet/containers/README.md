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

## Prepare a candidate from an existing image

Use the type in the [reviewed registration](https://github.com/platform-factory/platform-domains) as the profile. For example, an HTTP service written in Python or Go uses `type: http` in the registration, `--kind http` here and `profile: http` in the fleet release. Check that all three agree.

The following offline example uses a synthetic digest. From the platform-config repository root, run these commands in a shell with Python 3.10+ and PyYAML.

```sh
set -eu
image="ghcr.io/platform-factory/status-api@sha256:$(printf '%064d' 0)"
out=$(mktemp)
python3 fleet/containers/prepare.py --kind http --namespace orders \
  --name status-api --image "$image" > "$out"
cat "$out"
```

[prepare.py](prepare.py) emits Kubernetes YAML on standard output after checking the profile. Supply a five-field schedule with `--schedule '0 2 * * *'` only for `cronjob`. The command has no cluster, registry or Git access. It cannot tell whether an image exists, passed a scan or has approval.

For a real release use a digest from the reviewed build, check the output and copy it into the intended overlay’s `workload.yaml` in the **workload repository**. Keep the top-level `workload.yaml` as the identity record. For example, given a sibling checkout named `status-api`, check its final manifests against independently verified inputs.

```sh
set -eu
rendered=$(mktemp)
kubectl kustomize ../status-api/k8s/dev > "$rendered"
python3 fleet/containers/review.py --kind http --namespace orders \
  --name status-api --image "$APPROVED_IMAGE" < "$rendered"
```

Before changing [the release list](../README.md#release-one-workload), confirm the repository binding and commit, permission to run in that environment, scan results and registry access. A matching path and digest alone cannot establish trust.

## Supported development profiles

| `--kind` | Required objects | Additional checks |
|---|---|---|
| `http` | One apps/v1 Deployment and one v1 Service | One replica, named HTTP port 8080, readiness on /healthz, private ClusterIP port 80 |
| `worker` | One apps/v1 Deployment | One replica with no declared listener or Service |
| `job` | One batch/v1 Job | One completion at a time, restart Never, explicit backoff limit 0–3 and deadline 1–3600 seconds |
| `cronjob` | One batch/v1 CronJob | Same Job requirements, concurrency Forbid and five schedule fields using integers, `*` or `*/N` |

The local profiles intentionally accept a small subset of Kubernetes. A bundle is limited to 64 KiB. Each object carries only the approved name and namespace in its metadata. Pod labels and any selectors use only `app.kubernetes.io/name` with the workload name. A single non-root container uses a digest-pinned image whose final repository segment matches the workload name. It runs with RuntimeDefault seccomp, no privilege escalation, all capabilities dropped, a read-only root filesystem and service account token automount disabled.

Each container sets positive CPU requests and limits in millicores (`m`) and memory in mebibytes (`Mi`). Requests cannot exceed limits. For this small local profile, the limits are capped at 1000m and 1024Mi per container. Cluster quota and actual capacity are checked separately.

The checker rejects unknown fields and extra resources, including infrastructure declarations for VMs, functions or networks, plus Secrets, service accounts, RBAC, sidecars, arbitrary volumes, host access, command overrides and annotations. The command above checks stateless workloads. A protected reader may pass independently approved names to `review(..., declarations=...)`. Each name must match an exact read-only application or client credential mount for the workload. Never obtain this list from a proposed manifest.

Only the Orders Hello World HTTP fixture accepts a telemetry switch. Its legacy development configuration uses `PF_TELEMETRY=enabled` without a client certificate. The protected configuration requires both `PF_TELEMETRY=mtls` and the approved `hello-world-otlp` mount. Backend credentials stay with the Collector. The checker cannot verify repository ownership, image contents, cloud IAM or runtime behavior. The release review, image scanning and Kubernetes admission checks remain separate.

## Test without infrastructure

```sh
python3 -m unittest discover -s fleet/containers -v
```

The separate [GKE admission trial](https://github.com/platform-factory/platform-config/pull/64) used server-side dry runs for the three non-HTTP profiles. The [tests](test_review.py) construct synthetic manifests in memory for all four profiles and exercise rejection cases across every controller.
