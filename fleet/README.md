# Workload cluster placement

All environments share the [fleet chart](dev/). The [`platform-apps`](https://github.com/platform-factory/platform-apps) repository lists the services that the chart runs, one file per service.

Before the first sync of a fork, do the following:

1. Use your own `platform-apps` repository.
2. Set `workloadRegistry`, `serviceRevision`, and [the environments and paths](#environments-and-paths) in [`values.yaml`](dev/values.yaml).
3. Configure your own destination for logs and metrics, or turn collection off. The supplied settings enable [machine-level log and metric collection](#shared-observability-tools).

## How a service gets here

This page uses the following Argo CD terms:

- *Application*: one thing that Argo CD deploys from Git.
- *AppProject*: a limit on what an Application can create, and where.
- *ApplicationSet*: an object that makes Applications from a list. Here, it makes one for each file that it finds.
- *Sync*: to make the cluster match Git.

Each cluster has a root Application, `workload-root`, which renders the fleet chart at one reviewed commit. That commit is the cluster's *pin*. Among other things, the chart makes one ApplicationSet, `services`, which starts the following sequence. On this page, uppercase words inside a name, such as `DOMAIN` and `SERVICE`, stand for your own values. `WORKLOAD_REGISTRY` and `GIT_OWNER` are the values of the `workloadRegistry` and `gitOwner` settings:

1. The ApplicationSet reads `DOMAIN/SERVICE.yaml` on the `main` branch of `platform-apps`, for approved domains only.
2. For each file, it makes an Application, `service-DOMAIN-SERVICE`.
3. That Application renders the [`fleet/service`](service/) chart with the file, at the commit named by `serviceRevision`.
4. For each workload in the file, the chart makes an identity (a ServiceAccount in namespace `DOMAIN`), an AppProject, and an Application.

A *workload* is a part of a service that runs on its own, such as a web server, a worker, or a job. In the cluster, a workload that has the same name as its service uses the plain name, such as `hello-world`. Any other workload is `SERVICE--WORKLOAD`, such as `checkout--api`. No service or workload name can contain two hyphens in a row, so the part before `--` is always the service. The AppProject and the Application are named `DOMAIN-NAME_IN_CLUSTER`, such as `orders-checkout--api`.

Each workload's Application deploys one folder from the service's own repository: `k8s/ENVIRONMENT_FOLDER/WORKLOAD`. An environment outside the service's path gets nothing new, and neither does any environment after the file says `state: retired`.

A merge in `platform-apps` reaches each cluster within minutes, production included. The file can't change the owner, namespace, or image registry. A file in a domain that the cluster hasn't approved does nothing, and nothing reports it.

The ApplicationSet uses only each file's path, so a file with wrong values breaks its own Application and no other. A file that isn't YAML at all also holds back new services until it's fixed. It also shows `workload-root` as `Degraded`, which blocks moving the pin. Running services carry on. The ApplicationSet never deletes an Application, and losing a file never [stops a service](#stop-a-service).

Every workload of a service runs the service's one image, `WORKLOAD_REGISTRY/SERVICE`. Only a workload's own Application can make its Deployment, Service, Job, or CronJob. The Application must make them under the workload's own name and with its own ServiceAccount, and can make only the kinds that the workload's profile needs. So one service can't act as another, and a web server can't act as the job beside it.

This rule needs Argo CD's *annotation tracking*, which is the default. With annotation tracking, Argo CD writes the owning Application's name into the `argocd.argoproj.io/tracking-id` annotation on each object. The rule doesn't stop a person with direct access to the cluster, who can write that annotation by hand.

If you switch Argo CD to label tracking, expect the cluster to refuse Argo CD's later creates and changes of a Deployment, Service, Job, or CronJob. Running pods keep running.

## Environments and paths

The [`values.yaml`](dev/values.yaml) file lists the environments and the paths between them:

```yaml
environments:
  development: {folder: dev, production: false}
  staging: {folder: staging, production: false}
  production: {folder: prod, production: true}
  shared-nonprod: {folder: sharednp, production: false}
  shared-prod: {folder: sharedprd, production: true}
paths:
  reference@1: [development, staging, production]
  shared@1: [shared-nonprod, shared-prod]
```

The `folder` value is the environment's short name, in `k8s/` and in project names. It's one word of lowercase letters and digits. Neither the environment name nor the folder can be a word that YAML reads as true, false, or nothing, such as `no` or `on`.

The `production: true` setting marks where the public web address and other production controls belong. Nothing reads the word "production" in a name, so `live` works as well.

A path is the order in which a release goes through environments. A service names one path, with its version, in its `platform-apps` file.

> **Caution:** Never change a path that's on `main`. Every service that names it would move at once.

To change the order, publish the next version, such as `reference@2`. Each service moves when its own file names that version. The required check refuses a changed or removed path. It also refuses a new folder or production mark for an environment that's on `main`, because the environment's cluster depends on both.

Move every cluster's pin before the first file names a new path. The `platform-apps` check reads the paths on `main`, but each cluster knows only the paths at its own pin. Until its pin moves, a cluster keeps running what it has and shows an error on that service.

Every environment except development needs its own `values-ENVIRONMENT_NAME.yaml` file beside `values.yaml`, with the environment's name as `releaseEnvironment`. Without that file, the environment's cluster doesn't start.

The list in `values.yaml` creates no cluster. The `platform-management` repository does. For every step, see [Add an environment](https://github.com/platform-factory/platform-management#add-an-environment).

In a fork without a staging or production environment, leave `values-staging.yaml` and `values-production.yaml` where they are. No cluster reads them, but the tests do.

The optional application telemetry chart knows only `development`, `staging`, and `production`. Before you use it in an environment with another name, change it to accept that name.

## Disks and buckets

A service keeps nothing by itself: its files are gone when its pod stops. A service that must keep data needs a yes from both the platform and the service.

The platform allows storage by name, in the environment's file. The following example is from [`values-shared-nonprod.yaml`](dev/values-shared-nonprod.yaml):

```yaml
allowances:
  observe:
    loki: {disk: true, bucket: true, callers: [observe/grafana, platform-collector/collector]}
```

The service asks for storage in its own repository, in `resources/ENVIRONMENT_FOLDER/storage.yaml`. Each line names one of the service's workloads:

```yaml
disks:
  loki: 10Gi
bucket:
  loki: read-write-delete   # or read, write, read-write
```

The [storage chart](storage/) turns that file into a disk or a bucket, and refuses one that isn't allowed. The following table compares the two:

| Property | Disk | Bucket |
|---|---|---|
| What the service sets | `disk: true` in its chart settings. The disk is at `/data`. | The bucket's name, `DOMAIN_PROJECT-SERVICE`, in its own settings. |
| Who makes it | The cluster, by itself, after the service's file is in `platform-apps`. | [Management](https://github.com/platform-factory/platform-management#buckets). A person syncs it. |
| Who can use it | One copy of that workload. | The workloads in the request, each with only the access that the request names. |
| Largest size | 50 GiB. | No limit, so watch the cost. |

The following rules apply to disks and buckets:

- **Nothing here deletes data.** If you take the request away, retire the service, or delete its Application, the disk and the bucket stay. They also keep costing money, so a person removes them by hand.
- **Asking for less access takes two steps.** Change the request or `allowances`, and then sync with Prune. To change bucket access, sync the bucket's Application on management. To change the network, sync `workload-root`. Without Prune, the old access stays. The bucket itself is never pruned.
- **A disk can grow, never shrink.** To grow a disk, change the size in the request.
- **Losing a disk loses what is on it.** There is no backup. Keep anything that matters in the bucket.
- **The `callers` list opens the network.** Without it, nothing can connect to a service in a domain. With it, the named workloads can reach the service on port 8080, and nothing else can. A caller is in the same domain, or is a platform program such as the collector.
- **A bucket also opens the network.** A service with a bucket can open HTTPS connections to any public address, because Google's bucket service has no fixed addresses. This opening and the `callers` opening are only for the workload that has the service's own name.
- **A domain with disks gets no secrets.** The two rules don't fit together, so the chart refuses both at once.

An environment without `allowances` has no disks or buckets, and none of these rules.

## Secrets

A service keeps its passwords in its own repository, in a locked file next to its other Kubernetes files. Only the cluster can open it. Like a disk, a secret needs a yes from both the platform and the service.

The platform lists the service under `security` in [`values.yaml`](dev/values.yaml), separately for each environment:

```yaml
security:
  development:
    secrets: [orders/status-api]
```

Each of the service's workloads can then have one secret, which only that workload can mount. The list does nothing until the environment runs Sealed Secrets. It isn't part of `allowances`, because every environment reads `values.yaml`, and a secret in development must not also allow one in production. A domain can't have both disks and secrets. For how to turn it on, lock a secret, and back up the key, see [Sealed Secrets](secrets/).

## Change the service chart

Clusters render `fleet/service` at `serviceRevision`, not at their pin, so a merged chart change does nothing by itself. For more information about how to render every real service with your change first, see the [Verify a change](#verify) section.

A chart change takes two pull requests, and then a move of the pins:

1. In the first pull request, change [`fleet/service`](service/) and merge it.
2. In the second pull request, set `serviceRevision` in [`values.yaml`](dev/values.yaml) to that merge commit. Name only a commit that's on `main`.
3. Move the pins, development first. A cluster uses the new chart after its pin moves and `workload-root` is synced.

## Handoff from management

From a trusted registration snapshot, management supplies the four fields in the following example. The example approves one domain, `booking`. The cluster then reads `booking/*.yaml` in `platform-apps`. Use the adopter's lowercase GitHub owner and real project IDs.

```yaml
gitOwner: example-enterprise
environment: development
platformProjectId: example-dev-platform
approvedDomains:
  - name: booking
    projectId: example-dev-booking
    ready: true
    ownerGroup: booking-engineering
    bindings: []
```

Each approved domain must have an explicit list of bindings, which can be empty. A binding doesn't select a service. The optional application telemetry rules do read bindings. With an empty list, a new service has no application telemetry configured here. Its [secret](#secrets) needs no binding. The [machine-level collector](#shared-observability-tools) can still read its logs.

The optional controllers require `controllers`, and a secret rule requires `secretNames` in a binding. A binding contains the following values:

- The service's name
- The service's profile
- The numeric repository ID, as a string
- The exact `owner/name` repository
- The registry revision, as a full commit
- The registration revision, as a full commit

The chart rejects foreign origins and mixed registry snapshots.

The chart also refuses some domain names. One refused name stops the cluster's whole root from rendering. The chart refuses the following names:

- `argocd`, `default`, `environments`, `kyverno`, `gateways`, `monitoring`, `observability`, `configconnector-operator-system`, `cert-manager`, `scripts`, `tests`, and `platform`
- `dev`, `staging`, `prod`, `workload`, `pf`, `edge`, `service`, and the folder of every environment in `values.yaml`, alone or followed by `-`
- Any name that starts with `kube-`, `gke-`, `cnrm-`, `istio-`, `kgateway-`, or `platform-`
- Any name over 40 characters
- Any name that isn't lowercase words of letters and digits joined by single hyphens, starting with a letter

Service repositories, `platform-apps`, and `platform-config` all live under `https://github.com/GIT_OWNER/`. Manually sync the root and the optional controllers at reviewed revisions. An `http` or `worker` workload [follows its own `main` branch](#follow-main) and syncs by itself.

The [service registration check](https://github.com/platform-factory/platform-apps/blob/main/scripts/check_apps.py) requires a public service repository. Supply credentials separately for any private platform sources. Rendering doesn't check read access.

The following table shows the values file, service folder, and project suffix for each environment:

| Management environment | Additional Helm values file | Service folder | Platform project suffix |
|---|---|---|---|
| `development` | None, use [`values.yaml`](dev/values.yaml) | `k8s/dev` | `-dev-platform` |
| `staging` | [`values-staging.yaml`](dev/values-staging.yaml) | `k8s/staging` | `-staging-platform` |
| `production` | [`values-production.yaml`](dev/values-production.yaml) | `k8s/prod` | `-prod-platform` |
| `shared-nonprod` | [`values-shared-nonprod.yaml`](dev/values-shared-nonprod.yaml) | `k8s/sharednp` | `-sharednp-platform` |
| `shared-prod` | [`values-shared-prod.yaml`](dev/values-shared-prod.yaml) | `k8s/sharedprd` | `-sharedprd-platform` |
| Any other | `values-ENVIRONMENT_NAME.yaml` | `k8s/ENVIRONMENT_FOLDER` | `-ENVIRONMENT_FOLDER-platform` |

A domain project replaces the final `platform` suffix with its domain name. A mismatched environment, project, or environment file fails rendering. The management installer selects the file by the environment's name. In each file, keep `releaseEnvironment` matching the environment, and keep the retired `controllerRevision` field empty. Startup of optional controllers is independent of which services run.

Each approved domain gets a namespace, restricted Pod Security, quotas, ingress and egress denial, and narrow DNS and Google Kubernetes Engine (GKE) metadata egress. By default, there is no ingress, public listener, or database access. Production can add [public web addresses](#public-web-addresses).

In each approved domain, the cluster refuses a Deployment, Service, Job, or CronJob that a service's own Application didn't make. The Jobs that a CronJob makes are the exception. The cluster needs Kubernetes 1.31 or later with [validating admission policies](https://kubernetes.io/docs/reference/access-authn-authz/validating-admission-policy/) and enforced NetworkPolicy.

Adding a verified `groupEmail` on a domain binds only an observation role in that namespace. Omitting it creates no human role or binding on an empty cluster. Management must configure group discovery and independent domain-project permissions. The Role grants no writes, Secret reads, exec, or port forwarding. The platform operator performs the private smoke check.

The [observer trial](https://github.com/platform-factory/platform-config/pull/63) verified the role with synthetic group membership in a temporary namespace. It didn't verify real Google group membership.

<a name="follow-main"></a>

## Follow the main branch

An `http` or `worker` workload runs what its own repository says. After you add its file to `platform-apps`, later releases need no change there or here.

Argo CD watches the workload's folder, such as `k8s/dev/api`, on the service's `main` branch and applies every change. It also undoes manual edits in the cluster.

The cluster accepts the service's own image path, `WORKLOAD_REGISTRY/SERVICE`, with a release tag such as `a1b2c3d4e5f6-20260101T090000Z`, followed by the image's digest, which is `@sha256:` and 64 characters. It refuses a tag without a digest, a digest without a tag, other tags, and other names. The cluster pulls the image by its digest, so a different image behind the same tag can't start. The tag tells people which release is running, and nothing checks that the tag and the digest name the same image. Whoever can publish to that path, or change the service's `main` branch, chooses what runs. Protect both.

Each folder holds two files:

- `Chart.yaml` names a version of the workload chart in [`platform-blueprints`](https://github.com/platform-factory/platform-blueprints).
- `values.yaml` holds every setting for that environment.

Argo CD downloads the chart and renders it. To move a version along its path, change the image's tag and digest in the next environment's `values.yaml` file with a pull request.

Before a service's path includes production, turn on an approval rule for `k8s/prod` in the service repository. For an example, see [Approve production releases](https://github.com/platform-factory/hello-world#approve-production-releases) in the Hello World repository. This chart can't check that the rule is on.

## Public web addresses

Management can supply a fifth field, `publicRoutes`, but only for an environment with `production: true`. Rendering fails in any other environment. The following example shows the field:

```yaml
publicRoutes:
  domain: example.org
  revision: "0123456789abcdef0123456789abcdef01234567"
  clientCas:
    - |
      -----BEGIN CERTIFICATE-----
      ...
      -----END CERTIFICATE-----
```

The `clientCas` field lists one to eight root certificates, each in its own entry. They're public, so never put a private key here. The gateway refuses every connection that doesn't present a client certificate signed by one of them, so only the proxy that holds one can reach it. Rendering fails without the list. To replace an authority, list the old and new ones together until the proxy uses the new certificate.

The chart then adds one HTTPS [Gateway](dev/templates/public.yaml) for `*.example.org` and an Argo CD ApplicationSet, which creates one Application per route file. The ApplicationSet reads `external/DOMAIN/*.yaml` on the `main` branch of [`edge-config`](https://github.com/platform-factory/edge-config) for approved domains only. The [route chart](route/) renders each file at `revision`, the same commit as the cluster's root. Each route gets the following:

- An HTTPRoute for `HOST.example.org`
- The Cloud Armor web firewall, with every request recorded in Google's log
- A health check on `/healthz`
- A network rule that admits Google's load balancers to that service on port 8080

A merge in `edge-config` takes effect without a change here.

The [live run](https://github.com/platform-factory/platform-factory/blob/main/docs/build-log/live-run.md) ran the gateway and one route on GKE. The [lock test](https://github.com/platform-factory/platform-factory/blob/main/docs/build-log/gateway-lock.md) applied the client certificate check by hand on the same gateway. The check has come from this chart since December 27, 2026.

## Release one workload at a pinned digest

This procedure is for the `job` and `cronjob` profiles. Each release names one exact image by digest, in the service's own repository, so a retry runs the same code. Nothing is pinned here.

To release a workload, follow these steps:

1. Use the approved build workflow to get an image and its scan result.
2. In the service repository, put the digest in `k8s/ENVIRONMENT_FOLDER/WORKLOAD/values.yaml`.
3. [Render the folder and review it](containers/#render-an-environment-and-review-it).
4. Merge the change in the service repository.
5. Check that nodes can pull the image.
6. In the environment's cluster, sync the workload's Application, such as `orders-checkout--migrate`, by hand. Nothing runs before that.

Review any additional permissions separately. The service chart never grants Google Cloud permissions.

## Pause a service

Use this procedure in an emergency. Turning off automatic sync on the service's Application doesn't hold, because `service-DOMAIN-SERVICE` turns it back on. Annotate the Application instead.

The following commands act on Hello World in the cluster that `kubectl` points at. To pause it, run this command:

```bash
kubectl -n argocd annotate application orders-hello-world argocd.argoproj.io/skip-reconcile=true
```

To resume it, run this command:

```bash
kubectl -n argocd annotate application orders-hello-world argocd.argoproj.io/skip-reconcile- argocd.argoproj.io/refresh=normal --overwrite
```

The command that resumes it also asks for a refresh. Without it, Argo CD can take a few minutes to notice.

While the Application is paused, Argo CD ignores it: Argo CD doesn't sync it or undo manual changes, and the status that it shows is frozen. A sync that's already running might still finish. An operator can then change the Deployment by hand, for example with `kubectl set image`, within the cluster's rules. Argo CD marks this feature as alpha, so check it again at each Argo CD upgrade.

The normal way back is still a revert in the service's own repository.

## Stop a service

No merge deletes a running service. After its file says `state: retired`, loses a workload, or names a shorter path, the service keeps running and keeps taking releases from its own repository. An operator finishes the job in each affected cluster. Before you do it in production, ask the owner.

The following example stops `status-api` in the `orders` domain, which has one workload with the same name. For a service with several workloads, repeat steps 3 and 4 for each one, such as `orders-checkout--api` and `checkout--api`.

If the service is [paused](#pause-a-service), resume it first. Otherwise, the deletion waits forever.

Before step 2 reaches the cluster, `service-orders-status-api` would put everything back. Follow these steps in order:

1. If the service has a [public address](#public-web-addresses), remove the address.
2. Merge the `platform-apps` change. `service-orders-status-api` then shows `OutOfSync` (the cluster differs from Git), which is your reminder.
3. After `service-orders-status-api` shows `OutOfSync`, remove the service:

   ```bash
   kubectl -n argocd patch application orders-status-api --type merge -p '{"metadata":{"finalizers":["resources-finalizer.argocd.argoproj.io"]}}'
   kubectl -n argocd delete application orders-status-api
   ```

   The first command adds a *finalizer*, a mark that makes Kubernetes clean up before it deletes an object. With it, deleting the Application also deletes what the Application deployed.

4. Wait for that deletion to finish, and then remove the rest:

   ```bash
   kubectl -n argocd delete appproject orders-status-api
   kubectl -n orders delete serviceaccount status-api
   ```

The `service-orders-status-api` Application stays, empty and `Synced`.

To move a service to another domain or rename its repository, follow these steps:

1. In one `platform-apps` pull request, set `state: retired` in the old file and add the new file, with the same repository ID.
2. Follow the preceding procedure for the old name at once. Until you finish, both run.

<a name="verify"></a>

## Verify a change

The following offline checks need Helm 3, Python 3.11 or later, PyYAML, and cel-python. If Helm isn't on your path, set `HELM`. The last command needs a `platform-apps` checkout next to this repository.

Run the checks from the repository root:

```bash
helm lint fleet/dev
python3 -B fleet/tests/check.py
python3 -B -m unittest discover -s fleet/tests -p test_services.py
python3 -B -m unittest discover -s fleet/tests -p test_paths.py
python3 -B -m unittest discover -s fleet/tests -p test_allowances.py
python3 -B -m unittest discover -s fleet/tests -p test_secrets.py
python3 -B -m unittest discover -s fleet/tests -p test_adoption.py
python3 -B -m unittest discover -s fleet/tests -p test_public_access.py
python3 -B -m unittest discover -s fleet/tests -p test_checker.py
python3 -B fleet/tests/real_services.py ../platform-apps fleet/service
```

The [adoption tests](tests/test_adoption.py) supply two temporary teams and render development, staging, and production.

The [`real_services.py`](tests/real_services.py) script renders every service file with the chart that you name. It fails if a file doesn't render, or makes the wrong objects for its environments. The required check on pull requests runs it too, so a fork needs its own `platform-apps` repository with at least one service file.

A pass doesn't authenticate a reviewer, verify a signed image, or issue deployment authority.

The first digest-pinned Orders releases and controller pin are historical. For more information, see [the last version of those files](https://github.com/platform-factory/platform-config/tree/52e2a757cc3f71b74a41269582e94972b007a0a8/fleet/tests/fixtures). The release gate that replayed them is [archived](https://github.com/platform-factory/platform-factory/blob/main/docs/production-controls.md).

## Removal and limits

The installer and child root must leave pruning turned off. A change that removes a declaration keeps the old resources, including an earlier group binding. When you remove a declaration, revoke its grants explicitly and verify effective access. For a group transfer, change the subject in place. To roll back a service, revert the change in its own repository.

With multiple services registered, never move a cluster's pin back to a commit from before it read `platform-apps`. That commit's list and rules know only Hello World.

Every cluster also gets [a rule for Kubernetes' garbage collector](dev/templates/garbage-collector.yaml), the program that deletes what belongs to a deleted object. The rule is Google's workaround for [GCP-2026-095](https://docs.cloud.google.com/kubernetes-engine/security-bulletins#gcp-2026-095). Remove it when every control plane has a version that the bulletin lists as fixed.

This chart doesn't install a service mesh or database. The domain baseline permits only infrastructure egress. The [machine collector](#shared-observability-tools) runs separately from the [optional application telemetry gateway](observability/). Keep additional write grants out of application namespaces.

## Private traffic tests

The [standalone Envoy test](https://github.com/platform-factory/edge-config/tree/main/fleet/private) forwarded authenticated requests to the private Orders service. The [Istio test](https://github.com/platform-factory/platform-config/tree/52e2a757cc3f71b74a41269582e94972b007a0a8/fleet/mesh), linked at its last version, used a separate namespace and a copy of the Hello World image to check service identity and strict mutual TLS. Neither test enables a public endpoint or adds a mesh to the domain baseline.

## Independent controller pins

For a reviewed environment root, supply the following settings in the selected environment file:

```yaml
controllerRevision: ""
controllers:
  environment: staging
  observabilityRevision: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  secretsRevision: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
```

The retired `controllerRevision` field must remain empty. Replace both revision strings with reviewed `platform-config` commits. Pin the root itself separately, and plan migrations of earlier roots separately.

The platform controllers render in wave 0, before dependent applications in wave 1. The nested sealing chart grants access only in its own and approved domain namespaces. Even an empty list permits controller initialization. A reviewed health customization for child Applications must check revision, sync, and readiness.

Removal keeps existing objects, so retirement includes an explicit inventory and withdrawal of any residual permissions. Protected telemetry is configured separately. For more information, see [Protected telemetry](observability/#protected-telemetry) in the Collector guide.

## Shared observability tools

The [machine collector](tools/README.md) reads container logs and usage metrics on every node. It runs independently of the optional [application telemetry gateway](observability/), which receives data that applications send to it.

The setup depends on the environment:

- **Development, staging, and production:** these environments send to `shared-prod`. For a new installation, to leave a sender off, set its `connection.senders.ENVIRONMENT.collector` to `""` in [`values.yaml`](dev/values.yaml). To send data, configure your own addresses, certificate, private connections, and receiver before you set the collector commit.
- **Shared nonproduction and shared production:** these environments each run a local collector. Shared production also runs the receiver. Review `tools` and `allowances` in [`values-shared-nonprod.yaml`](dev/values-shared-nonprod.yaml) and [`values-shared-prod.yaml`](dev/values-shared-prod.yaml). For a new installation without these components, omit the corresponding keys under `tools`.

Loki, Mimir, and Grafana are separate services. Before you collect data, review access and retention.

For an existing installation, clearing a sender's pin leaves the collector running. Follow the [shutdown instructions](tools/README.md#let-another-environment-send) as well.

## Container workloads

Each approved domain can hold many services. The following naming rules apply:

- The filename is the name of the service, its repository, and its image.
- A service can't be named `default` or have the same name as its domain.
- Each workload has its own Kubernetes service account, with the workload's name in the cluster.
- `DOMAIN-NAME_IN_CLUSTER` has at most 53 characters.

The [`platform-apps`](https://github.com/platform-factory/platform-apps) check refuses a name or repository ID that's used twice, except that a retired file frees its repository. The cluster doesn't check the ID.

Each workload's `profile` value picks one of the following profiles:

| Profile | Allowed namespaced resources | Sync in all environments |
|---|---|---|
| `http` | Deployment and matching private ClusterIP Service | Automatic |
| `worker` | Deployment | Automatic |
| `job` | Job | Manual, to prevent accidental repeat execution |
| `cronjob` | CronJob | Manual |

The [offline workload review](containers/) checks one rendered bundle against trusted registration inputs. Run it before you merge a release.

The [GKE dry runs](https://github.com/platform-factory/platform-config/pull/64) checked admission for the additional profiles by using the [isolated procedure](tests/profile-access.md). They stopped at admission. In a [separate scheduling test](https://github.com/platform-factory/platform-factory/blob/main/docs/build-log/development-pilot.md#scheduled-execution), an operator ran a CronJob in a temporary namespace. The generated Job ran a command in the approved Hello World image and completed. Application-specific retries and recovery remain untested.

Batch policies require the following:

- The approved image and identity
- A single completion
- A bounded deadline
- Only explicitly assigned credential mounts
- No overlapping scheduled runs

Only the Kubernetes controller identities listed in [the batch policy](dev/templates/_batch.tpl) can create Jobs for a scheduled workload. Before you rely on this feature, verify the controller identity and a scheduled run in the target cluster.

A completed Job has an immutable pod template. Review cleanup and reruns separately. No change to a file in `platform-apps` deletes a completed Job.

AppProjects restrict source, destination, and resource kinds. The admission policies scope identities to permitted objects in the domain. Workloads that share a namespace still depend on trusted review of each service repository and the shared Argo CD controller. These checks don't establish hostile-tenant isolation.

## Rule monitoring and automatic restore

The [platform checker](checker/) tests the rules in a running cluster and can send alerts. Automatic restore is a separate setting. In a [development drill](checker/README.md#what-we-have-tried), it restored the last passing version in 75 seconds. Production restore remains untested.

For emails about problems that Google finds in a cluster, see [Security alerts](security/). An environment runs the following tools only if [`values.yaml`](dev/values.yaml) names them: the [image scanner](trivy/) checks what runs in a cluster for known flaws, and [Falco](falco/) reports programs that do what attackers do. [Tetragon](tetragon/) can stop such a program. We tried it in development, and no environment runs it now. The [signature checker](signatures/) reports a service image that our publish workflows didn't build. It's a trial, for development only.

## Prove that admission is in effect

The `probe` function in [`readiness.py`](tests/readiness.py) checks a live cluster. It repeats one allowed and one refused object as server-side dry runs until both results hold, so neither object is created.
