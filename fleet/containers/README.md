# Review a rendered workload locally

Before you merge a release, run the service through [`review.py`](review.py). The script checks the Kubernetes YAML that the cluster would receive and refuses anything the platform doesn't support. It needs Python 3.10 or later and PyYAML. It reads standard input and makes no cluster, registry, or Git calls. A pass grants no access and changes no cluster rule.

Developers don't write that YAML. The workload chart in [platform-blueprints](https://github.com/platform-factory/platform-blueprints) builds it from two files in the service's repository, for example `k8s/dev/hello-world/Chart.yaml` and `k8s/dev/hello-world/values.yaml`. The first file names the chart version. The second holds every setting for that environment.

## Render an environment and review it

You need Helm 3 and a checkout of the service next to this repository. The `helm dependency update` command downloads the chart into `k8s/dev/hello-world/charts/`. The next two commands render the environment and review the result:

```bash
set -o pipefail
helm dependency update ../hello-world/k8s/dev/hello-world &&
  helm template hello-world ../hello-world/k8s/dev/hello-world --namespace orders |
  python3 fleet/containers/review.py --kind http --namespace orders \
    --name hello-world --image "$APPROVED_IMAGE"
```

The options say what you expect to run. Set `APPROVED_IMAGE` to the value for `--image`.

> **Caution:** Never copy the options from the YAML or the values file that you're checking. If you do, the check proves nothing.

The following table shows where to get each option:

| Option | Where to get it |
|---|---|
| `--kind`, `--namespace`, `--name` | The service's reviewed file in [platform-apps](https://github.com/platform-factory/platform-apps). Its folder is the domain, and each workload's `profile` is the kind. The name is the service's, or `SERVICE--WORKLOAD` for a workload with another name. It's also the Kubernetes service account. |
| `--image` | The workflow run that built, scanned, and published the image. Give the full path with a release tag, such as `:a1b2c3d4e5f6-20260101T090000Z`, a digest, which is `@sha256:` and 64 characters, or a tag followed by a digest. |

An `http` or `worker` service [follows `main`](../README.md#follow-main) and needs a tag followed by a digest. A `job` or `cronjob` is [released at a digest](../README.md#release-one-workload-at-a-pinned-digest) alone. The cluster refuses every other form in each case, but this review accepts all three.

The command returns a nonzero exit code when a check fails. With `tag: unpublished`, the chart renders nothing, so there is nothing to review and the check fails. The review can't tell whether an image exists, passed its scan, or has approval.

## Accepted workloads

The following table lists what the review requires for each kind of workload:

| `--kind` | Required objects | Additional checks |
|---|---|---|
| `http` | One `apps/v1` Deployment and one `v1` Service | One replica, named HTTP port `8080`, readiness on `/healthz`, private `ClusterIP` port `80`, a 60-second pause before shutdown, and a 90-second limit to stop |
| `worker` | One `apps/v1` Deployment | One replica with no declared listener or Service |
| `job` | One `batch/v1` Job | One completion at a time, restart policy `Never`, an explicit backoff limit from 0 to 3, and a deadline from 1 to 3600 seconds |
| `cronjob` | One `batch/v1` CronJob | Same requirements as a Job, concurrency policy `Forbid`, and five schedule fields that use integers, `*`, or `*/N` |

The pause keeps a service answering while the load balancer stops sending it requests. The other three kinds must not set a pause or a limit to stop.

The review accepts a small part of Kubernetes on purpose:

- A bundle is limited to 64 KiB.
- Each object carries only the approved name and namespace in its metadata.
- Pod labels and any selectors use only `app.kubernetes.io/name` with the workload name.
- A single non-root container uses an image with a release tag, a digest, or both, and the last part of the image path matches the service's name.
- The container runs with `RuntimeDefault` seccomp, no privilege escalation, all capabilities dropped, a read-only root file system, and service account token automount turned off.

Each container sets positive CPU requests and limits in millicores (`m`) and memory in mebibytes (`Mi`). Requests can't exceed limits. Limits stop at `1000m` and `1024Mi` per container. The chart allows larger amounts and any number of replicas, so a file can render and still fail here. Cluster quota and actual capacity are checked separately.

The review rejects unknown fields and extra resources. These include infrastructure declarations for VMs, functions, or networks, plus Secrets, service accounts, role-based access control (RBAC), sidecars, arbitrary volumes, host access, and annotations. A workload can set `command`, a list of words that starts another program from the same image.

The command in the preceding section checks workloads without secrets. A protected reader can pass independently approved names to `review(..., declarations=...)`. Each name must match an exact read-only application or client credential mount for the workload. Never obtain this list from a proposed manifest.

Any service can set plain environment settings, each with a name in capital letters and a text value. In `values.yaml`, put quotes around a number or `true`. The review refuses `valueFrom` and `envFrom`, which read a value from somewhere else, such as a Secret. It can't tell whether a plain value is a password, so look for that yourself.

Only the Orders Hello World HTTP service can set `PF_TELEMETRY`, and it can't set anything else. In development, it uses `PF_TELEMETRY=enabled` without a client certificate. The protected configuration requires both `PF_TELEMETRY=mtls` and the approved `hello-world-otlp` mount. Backend credentials stay with the Collector.

The review can't verify repository ownership, image contents, cloud Identity and Access Management (IAM), or runtime behavior. The release review, image scanning, and Kubernetes admission checks remain separate.

## Test without infrastructure

The [tests](test_review.py) construct synthetic manifests in memory for all four profiles and exercise rejection cases across every controller:

```bash
python3 -m unittest discover -s fleet/containers -v
```

The separate [Google Kubernetes Engine (GKE) admission trial](https://github.com/platform-factory/platform-config/pull/64) used server-side dry runs for the three non-HTTP profiles.
