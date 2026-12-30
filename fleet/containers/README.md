# Review a rendered workload locally

Run a service through [review.py](review.py) before you merge a release. It checks the Kubernetes YAML that the cluster would receive and refuses anything the platform does not support. It needs Python 3.10+ and PyYAML. It reads standard input and makes no cluster, registry or Git calls. A pass grants no access and changes no cluster rule.

Developers do not write that YAML. The workload chart in [platform-blueprints](https://github.com/platform-factory/platform-blueprints) builds it from two files in the service's repository, for example `k8s/dev/hello-world/Chart.yaml` and `k8s/dev/hello-world/values.yaml`. The first names the chart version. The second holds every setting for that environment.

## Render an environment and review it

You need Helm 3 and a checkout of the service next to this repository. The first command downloads the chart into `k8s/dev/hello-world/charts/`.

```sh
set -o pipefail
helm dependency update ../hello-world/k8s/dev/hello-world &&
  helm template hello-world ../hello-world/k8s/dev/hello-world --namespace orders |
  python3 fleet/containers/review.py --kind http --namespace orders \
    --name hello-world --image "$APPROVED_IMAGE"
```

The options say what you expect to run. **Never copy them from the YAML or the values file you are checking**, or the check proves nothing.

| Option | Where to get it |
|---|---|
| `--kind`, `--namespace`, `--name` | The service's reviewed file in [platform-apps](https://github.com/platform-factory/platform-apps): its folder is the domain, and each workload's `profile` is the kind. The name is the service's, or `<service>--<workload>` for a workload with another name. It is also the Kubernetes service account. |
| `--image` | The workflow run that built, scanned and published the image. Give the full path with either a release tag, such as `:a1b2c3d4e5f6-20260101T090000Z`, or a digest, `@sha256:` and 64 characters. |

An `http` or `worker` service [follows main](../README.md#follow-main) and needs a tag. A `job` or `cronjob` is [released at a digest](../README.md#release-one-workload-at-a-pinned-digest). The cluster refuses the other form in each case, but this review accepts both.

The command returns a nonzero exit code when a check fails. With `tag: unpublished` the chart renders nothing, so there is nothing to review and the check fails. The review cannot tell whether an image exists, passed its scan or has approval.

## What it accepts

| `--kind` | Required objects | Additional checks |
|---|---|---|
| `http` | One apps/v1 Deployment and one v1 Service | One replica, named HTTP port 8080, readiness on /healthz, private ClusterIP port 80, a 60 second pause before shutdown and a 90 second limit to stop |
| `worker` | One apps/v1 Deployment | One replica with no declared listener or Service |
| `job` | One batch/v1 Job | One completion at a time, restart Never, explicit backoff limit 0–3 and deadline 1–3600 seconds |
| `cronjob` | One batch/v1 CronJob | Same Job requirements, concurrency Forbid and five schedule fields using integers, `*` or `*/N` |

The pause keeps a service answering while the load balancer stops sending it requests. The other three types must not set a pause or a limit to stop.

The review accepts a small part of Kubernetes on purpose. A bundle is limited to 64 KiB. Each object carries only the approved name and namespace in its metadata. Pod labels and any selectors use only `app.kubernetes.io/name` with the workload name. A single non-root container uses an image with a release tag or digest, and the last part of its path matches the service's name. It runs with RuntimeDefault seccomp, no privilege escalation, all capabilities dropped, a read-only root filesystem and service account token automount disabled.

Each container sets positive CPU requests and limits in millicores (`m`) and memory in mebibytes (`Mi`). Requests cannot exceed limits. Limits stop at 1000m and 1024Mi per container. The chart allows larger amounts and any number of replicas, so a file can render and still fail here. Cluster quota and actual capacity are checked separately.

The checker rejects unknown fields and extra resources, including infrastructure declarations for VMs, functions or networks, plus Secrets, service accounts, RBAC, sidecars, arbitrary volumes, host access and annotations. A workload may set `command`, a list of words that starts another program from the same image. The command above checks workloads without secrets. A protected reader may pass independently approved names to `review(..., declarations=...)`. Each name must match an exact read-only application or client credential mount for the workload. Never obtain this list from a proposed manifest.

Any service can set plain environment settings, each with a name in capital letters and a text value. Put quotes around a number or `true` in `values.yaml`. The review refuses `valueFrom` and `envFrom`, which read a value from somewhere else, such as a Secret. It cannot tell whether a plain value is a password, so look for that yourself.

Only the Orders Hello World HTTP service may set `PF_TELEMETRY`, and it may set nothing else. In development it uses `PF_TELEMETRY=enabled` without a client certificate. The protected configuration requires both `PF_TELEMETRY=mtls` and the approved `hello-world-otlp` mount. Backend credentials stay with the Collector. The checker cannot verify repository ownership, image contents, cloud IAM or runtime behavior. The release review, image scanning and Kubernetes admission checks remain separate.

## Test without infrastructure

```sh
python3 -m unittest discover -s fleet/containers -v
```

The separate [GKE admission trial](https://github.com/platform-factory/platform-config/pull/64) used server-side dry runs for the three non-HTTP profiles. The [tests](test_review.py) construct synthetic manifests in memory for all four profiles and exercise rejection cases across every controller.
