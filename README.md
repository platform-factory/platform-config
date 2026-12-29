# Platform Factory workload configuration

Every workload cluster follows the same rules, and a team cannot loosen them from its own repository. This repository holds those rules. Each cluster runs its own Argo CD, which reads the [fleet chart](fleet/) and creates the team namespaces, network limits and image checks.

**For an HTTP service or a worker, this repository does not choose which version runs.** It is registered here once for each environment. After that, the `k8s/dev`, `k8s/staging` and `k8s/prod` folders in its own repository name the image. A job or scheduled job still needs each version pinned here. [How a release moves](https://github.com/platform-factory/platform-factory/blob/main/docs/design/workload-delivery.md#how-a-release-moves) shows the whole path.

| Task | Where to look |
|---|---|
| Register a service | The `releases` list for [development](fleet/dev/values.yaml), [staging](fleet/dev/values-staging.yaml) or [production](fleet/dev/values-production.yaml) |
| See the rules every service gets | [Fleet guide](fleet/README.md) |
| Give a service a web address | [Public web addresses](fleet/README.md#public-web-addresses) |
| Check a workload before registering it | [Container profiles](fleet/containers/) |
| Inspect the optional controllers | [OpenTelemetry](fleet/observability/) and [Sealed Secrets](fleet/secrets/), each pinned separately |
| Understand service identity | The [Istio test](fleet/mesh/), which used its own namespace and a second copy of the image |

## How a change here takes effect

Management supplies each cluster's Git owner, project IDs, approved domains and registered repositories. It also pins the cluster to one reviewed commit of this repository. Merging here changes nothing that is running until that commit is moved and synced by hand. A registered service that follows its own `main` branch updates by itself.

The three environment files register this project's own Hello World. In a fork, set `releases` to `[]` until you register your own service.

[Run the checks offline](fleet/README.md#verify) before you open a pull request. A successful render gives nobody permission to deploy.

[Which controls apply to a workload?](https://github.com/platform-factory/platform-factory/blob/main/docs/security.md) · [Platform Factory](https://github.com/platform-factory/platform-factory) · [Apache 2.0](LICENSE) · [Attribution](NOTICE) · [Citation](CITATION.cff)
