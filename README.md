# Platform Factory workload configuration

Every workload cluster follows the same rules, and a team can't loosen them from its own repository. This repository holds those rules. Each cluster runs its own Argo CD, which reads the [fleet chart](fleet/) and creates the team namespaces, network limits, and image checks.

Each service chooses its image. The [`platform-apps`](https://github.com/platform-factory/platform-apps) repository lists services and their [release paths](fleet/README.md#environments-and-paths). The service repository names the image in `k8s/ENVIRONMENT_FOLDER/WORKLOAD/values.yaml`, where `ENVIRONMENT_FOLDER` is the environment's short folder name and `WORKLOAD` is the workload's name. For example, Hello World uses the `dev`, `staging`, and `prod` folders. The shared tools use `sharednp` and `sharedprd`. For the whole path, see [How a release moves](https://github.com/platform-factory/platform-factory/blob/main/docs/design/workload-delivery.md#how-a-release-moves).

The following table shows where to find each task or topic:

| Task | Where to look |
|---|---|
| Add a service | A file in [`platform-apps`](https://github.com/platform-factory/platform-apps), read as [the fleet guide](fleet/README.md#how-a-service-gets-here) describes |
| Pause or stop a service | [Pause a service](fleet/README.md#pause-a-service) and [Stop a service](fleet/README.md#stop-a-service) |
| See the rules that every service gets | [Fleet guide](fleet/README.md) |
| Give a service a web address | [Public web addresses](fleet/README.md#public-web-addresses) |
| Check a workload before you release it | [Container profiles](fleet/containers/) |
| See where container logs and metrics go | [Collectors and receiver](fleet/tools/) |
| Run a private repository's jobs on our own machines | [GitHub runners](fleet/runners/) |
| Store private Python packages, and keep copies of public ones | [Package server](fleet/packages/) |
| Inspect the optional controllers | [Application telemetry gateway](fleet/observability/) and [Sealed Secrets](fleet/secrets/), each pinned separately |
| Understand service identity | The [last version of the Istio test](https://github.com/platform-factory/platform-config/tree/52e2a757cc3f71b74a41269582e94972b007a0a8/fleet/mesh), which used its own namespace and a second copy of the image |

## How a change here takes effect

Management supplies each cluster's Git owner, project IDs, and approved domains. It also pins the cluster to one reviewed commit of this repository. Merging a change here affects nothing that's running until someone moves that pin and syncs it by hand. For a change to the service chart, you also have to [name the commit in `serviceRevision`](fleet/README.md#change-the-service-chart).

Argo CD follows changes on `main` in `platform-apps` and in each `http` or `worker` workload's release folder. A source change alone needs a build and an update to the image's tag and digest.

Before the first sync of a fork, do the following:

1. Use your own `platform-apps` repository.
2. Set `workloadRegistry` and `serviceRevision` in [`values.yaml`](fleet/dev/values.yaml).
3. [Review the collectors](fleet/README.md#shared-observability-tools). The supplied settings enable log and metric collection in all five workload clusters.

Before you open a pull request, [run the checks offline](fleet/README.md#verify). A successful render gives nobody permission to deploy.

For more information about the controls that apply to a workload, see [Who can change what](https://github.com/platform-factory/platform-factory/blob/main/docs/security.md).

[Platform Factory](https://github.com/platform-factory/platform-factory) · [Apache 2.0](LICENSE) · [Attribution](NOTICE) · [Citation](CITATION.cff)
