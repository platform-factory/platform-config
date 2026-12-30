# Platform Factory workload configuration

Every workload cluster follows the same rules, and a team cannot loosen them from its own repository. This repository holds those rules. Each cluster runs its own Argo CD, which reads the [fleet chart](fleet/) and creates the team namespaces, network limits and image checks.

**This repository does not choose which version runs.** Services are listed in [platform-apps](https://github.com/platform-factory/platform-apps), one file each. The `k8s/dev`, `k8s/staging` and `k8s/prod` folders in a service's own repository name the image. [How a release moves](https://github.com/platform-factory/platform-factory/blob/main/docs/design/workload-delivery.md#how-a-release-moves) shows the whole path.

| Task | Where to look |
|---|---|
| Add a service | A file in [platform-apps](https://github.com/platform-factory/platform-apps), read as [the fleet guide](fleet/README.md#how-a-service-gets-here) describes |
| Pause or stop a service | [Pause](fleet/README.md#pause-a-service) and [stop](fleet/README.md#stop-a-service) |
| See the rules every service gets | [Fleet guide](fleet/README.md) |
| Give a service a web address | [Public web addresses](fleet/README.md#public-web-addresses) |
| Check a workload before you release it | [Container profiles](fleet/containers/) |
| Inspect the optional controllers | [OpenTelemetry](fleet/observability/) and [Sealed Secrets](fleet/secrets/), each pinned separately |
| Understand service identity | The [last version of the Istio test](https://github.com/platform-factory/platform-config/tree/52e2a757cc3f71b74a41269582e94972b007a0a8/fleet/mesh), which used its own namespace and a second copy of the image |

## How a change here takes effect

Management supplies each cluster's Git owner, project IDs and approved domains. It also pins the cluster to one reviewed commit of this repository. Merging here changes nothing that is running until that commit is moved and synced by hand. A change to the service chart also has to be [named in `serviceRevision`](fleet/README.md#change-the-service-chart). A merge in platform-apps, or in an `http` or `worker` service's `main` branch, takes effect by itself.

In a fork, make your own platform-apps and set `workloadRegistry` and `serviceRevision` in [values.yaml](fleet/dev/values.yaml).

[Run the checks offline](fleet/README.md#verify) before you open a pull request. A successful render gives nobody permission to deploy.

[Which controls apply to a workload?](https://github.com/platform-factory/platform-factory/blob/main/docs/security.md) · [Platform Factory](https://github.com/platform-factory/platform-factory) · [Apache 2.0](LICENSE) · [Attribution](NOTICE) · [Citation](CITATION.cff)
