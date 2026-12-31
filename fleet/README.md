# Workload cluster placement

The [fleet chart](dev/) is shared across environments. [platform-apps](https://github.com/platform-factory/platform-apps) lists the services it runs, one file per service.

**Before the first sync of a fork**, use your own platform-apps and set `workloadRegistry`, `serviceRevision` and [the environments and paths](#environments-and-paths) in [values.yaml](dev/values.yaml). The supplied settings enable [machine-level log and metric collection](#shared-observability-tools). Configure your own destination or turn collection off first.

## How a service gets here

Some Argo CD words first. An *Application* is one thing Argo CD deploys from Git. An *AppProject* limits what an Application may create, and where. An *ApplicationSet* makes Applications from a list, here one for each file it finds. To *sync* is to make the cluster match Git.

Each cluster has a root Application, `workload-root`, which renders the fleet chart at one reviewed commit. That commit is the cluster's *pin*. Among other things, the chart makes one ApplicationSet, `services`:

1. It reads `<domain>/<service>.yaml` on the `main` branch of platform-apps, for approved domains only.
2. For each file it makes an Application, `service-<domain>-<service>`.
3. That Application renders [fleet/service](service/) with the file, at the commit named by `serviceRevision`.
4. For each workload in the file, the chart makes an identity (a ServiceAccount in namespace `<domain>`), an AppProject and an Application.

A *workload* is a part of a service that runs on its own, such as a web server, a worker or a job. In the cluster, a workload named like its service has the plain name, such as `hello-world`. Any other is `<service>--<workload>`, such as `checkout--api`. No service or workload name may hold two hyphens in a row, so the part before `--` is always the service. The AppProject and the Application are named `<domain>-<name>`, such as `orders-checkout--api`.

Each workload's Application deploys one folder from the service's own repository: `k8s/<environment folder>/<workload>`. An environment outside the service's path gets nothing new, and neither does any environment once the file says `state: retired`. A merge in platform-apps reaches each cluster within minutes, production included. The file cannot change the owner, namespace or image registry. A file in a domain the cluster has not approved does nothing, and nothing reports it.

The ApplicationSet uses only each file's path, so a file with wrong values breaks its own Application and no other. A file that is not YAML at all also holds back new services until it is fixed, and shows `workload-root` as Degraded, which blocks moving the pin. Running services carry on. It never deletes an Application, and losing a file never [stops a service](#stop-a-service).

Every workload of a service runs the service's one image, `<workloadRegistry>/<service>`. Only a workload's own Application may make its Deployment, Service, Job or CronJob, under its own name and with its own ServiceAccount, and only the kinds its profile needs. So one service cannot act as another, and a web server cannot act as the job beside it. It does not stop a person with direct access to the cluster, who can write the mark by hand. It needs Argo CD's *annotation tracking*, its default, where Argo CD writes the owning Application's name into the `argocd.argoproj.io/tracking-id` annotation on each object. If you switch Argo CD to label tracking, expect the cluster to refuse Argo CD's later creates and changes of a Deployment, Service, Job or CronJob. Running pods keep running.

## Environments and paths

[values.yaml](dev/values.yaml) lists the environments and the paths between them:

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

`folder` is the environment's short name, in `k8s/` and in project names. It is one word of lowercase letters and digits. Neither the name nor the folder can be a word that YAML reads as true, false or nothing, such as `no` or `on`. `production: true` marks where the public web address and other production controls belong. Nothing reads the word production in a name, so `live` works as well.

A path is the order in which a release goes through environments. A service names one, with its version, in its platform-apps file. **Never change a path that is on `main`**: every service that names it would move at once. Publish the next version, such as `reference@2`, and each service moves when its own file names it. The required check refuses a changed or removed path. It also refuses a new folder or production mark for an environment that is on `main`, because its cluster depends on both.

**Move every cluster's pin before the first file names a new path.** The platform-apps check reads the paths on `main`, but each cluster knows only the paths at its own pin. Until its pin moves, a cluster keeps running what it has and shows an error on that service.

**Every environment except development needs its own `values-<name>.yaml`** beside values.yaml, with its name as `releaseEnvironment`. Its cluster will not start without the file. This list creates no cluster. [platform-management](https://github.com/platform-factory/platform-management#add-an-environment) does, and has every step.

In a fork without a staging or production environment, leave `values-staging.yaml` and `values-production.yaml` where they are. No cluster reads them, but the tests do.

The optional secret delivery and application telemetry charts still know only `development`, `staging` and `production`. Teach them before you use them in an environment with another name.

## Disks and buckets

A service keeps nothing by itself: its files are gone when its pod stops. One that must keep data needs a yes from both sides.

**The platform allows it, by name**, in the environment's file. This is from [values-shared-prod.yaml](dev/values-shared-prod.yaml):

```yaml
allowances:
  observe:
    loki: {disk: true, bucket: true, callers: [observe/grafana, platform-collector/collector]}
```

**The service asks for it, in its own repository**, in `resources/<folder>/storage.yaml`. Each line names one of its workloads:

```yaml
disks:
  loki: 10Gi
bucket:
  loki: read-write-delete   # or read, write, read-write
```

The [storage chart](storage/) turns that file into a disk or a bucket, and refuses one that is not allowed.

| | Disk | Bucket |
|---|---|---|
| What the service sets | `disk: true` in its chart settings. The disk is at `/data` | The bucket's name, `<domain project>-<service>`, in its own settings |
| Who makes it | The cluster, by itself, once the service's file is in platform-apps | [Management](https://github.com/platform-factory/platform-management#buckets). A person syncs it |
| Who can use it | One copy of that workload | The workloads in the request, each with only the access it names |
| Largest | 50 GiB | No limit, so watch the cost |

- **Nothing here deletes data.** Take the request away, retire the service or delete its Application, and the disk and the bucket stay. They also keep costing money, so a person removes them by hand.
- **Asking for less access takes two steps.** Change the request, or `allowances`, and then sync with Prune: the bucket's Application on management for its access, `workload-root` for the network. Without Prune, the old access stays. The bucket itself is never pruned.
- **A disk can grow, never shrink.** Change the size in the request.
- **Losing a disk loses what is on it.** There is no backup. Keep anything that matters in the bucket.
- **`callers` opens the network.** Without it, nothing can connect to a service in a domain. The named workloads can then reach it on port 8080, and nothing else can. A caller is in the same domain, or is a platform program such as the collector. A service with a bucket can also open HTTPS connections to any public address, because Google's bucket service has no fixed ones. Both openings are only for the workload that has the service's own name.
- **A domain with disks gets no secrets.** The two rules do not fit together yet, so the chart refuses both at once.

An environment without `allowances` has no disks or buckets, and none of these rules.

## Change the service chart

Clusters render `fleet/service` at `serviceRevision`, not at their pin, so a merged chart change does nothing by itself. It takes two pull requests:

1. Change [fleet/service](service/) and merge it.
2. Set `serviceRevision` in [values.yaml](dev/values.yaml) to that merge commit. Name only a commit that is on `main`.

Then move the pins, development first. A cluster uses the new chart once its pin has moved and `workload-root` is synced. [Verify](#verify) shows how to render every real service with your change first.

## Handoff

Management supplies the four fields below from a trusted registration snapshot. This example approves one domain, `booking`. The cluster then reads `booking/*.yaml` in platform-apps. Use the adopter’s lowercase GitHub owner and real project IDs.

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

Each approved domain must have an explicit list of bindings, which may be empty. A binding no longer selects a service. The optional secret delivery and application telemetry rules still read bindings. With an empty list, a new service has no secret grants or application telemetry configured here. The [machine-level collector](#shared-observability-tools) can still read its logs. The optional controllers require `controllers`, and a secret rule requires `secretNames` in a binding. A binding contains the service's name, profile, numeric repository ID as a string, exact `owner/name` repository, registry revision and registration revision. Each revision is a full commit. The chart rejects foreign origins and mixed registry snapshots.

The chart refuses these domain names. One refused name stops the cluster's whole root from rendering.

- `argocd`, `default`, `environments`, `kyverno`, `gateways`, `monitoring`, `observability`, `configconnector-operator-system`, `cert-manager`, `scripts`, `tests` and `platform`
- `dev`, `staging`, `prod`, `workload`, `pf`, `edge`, `service` and the folder of every environment in values.yaml, alone or followed by `-`
- anything starting with `kube-`, `gke-`, `cnrm-`, `istio-`, `kgateway-` or `platform-`
- anything over 40 characters, or not lowercase words of letters and digits joined by single hyphens, starting with a letter

Service repositories, platform-apps and platform-config all live under `https://github.com/<gitOwner>/`. Manually sync the root and the optional controllers at reviewed revisions. An `http` or `worker` workload [follows its own main branch](#follow-main) and syncs by itself. The [service registration check](https://github.com/platform-factory/platform-apps/blob/main/scripts/check_apps.py) requires a public service repository. Supply credentials separately for any private platform sources. Rendering does not check read access.

| Management environment | Additional Helm value file | Service folder | Platform project suffix |
|---|---|---|---|
| development | None, use [values.yaml](dev/values.yaml) | `k8s/dev` | `-dev-platform` |
| staging | [values-staging.yaml](dev/values-staging.yaml) | `k8s/staging` | `-staging-platform` |
| production | [values-production.yaml](dev/values-production.yaml) | `k8s/prod` | `-prod-platform` |
| shared-nonprod | [values-shared-nonprod.yaml](dev/values-shared-nonprod.yaml) | `k8s/sharednp` | `-sharednp-platform` |
| shared-prod | [values-shared-prod.yaml](dev/values-shared-prod.yaml) | `k8s/sharedprd` | `-sharedprd-platform` |
| any other | `values-<name>.yaml` | `k8s/<folder>` | `-<folder>-platform` |

A domain project replaces the final `platform` suffix with its domain name. A mismatched environment, project or environment file fails rendering. The management installer selects the file by the environment's name. In each file, keep `releaseEnvironment` matching the environment and the legacy `controllerRevision` empty. Startup of optional controllers is independent of which services run.

Each approved domain gets a namespace, restricted Pod Security, quotas, ingress and egress denial, and narrow DNS and GKE metadata egress. There is no ingress, public listener or database access by default. Production can add [public web addresses](#public-web-addresses). In each approved domain, the cluster refuses a Deployment, Service, Job or CronJob that a service's own Application did not make. The Jobs that a CronJob makes are the exception. Kubernetes 1.31 or later with [validating admission policies](https://kubernetes.io/docs/reference/access-authn-authz/validating-admission-policy/) and enforced NetworkPolicy is required.

Adding a verified `groupEmail` on a domain binds only an observation role in that namespace. Omitting it creates no human role or binding on an empty cluster. Management must configure group discovery and independent domain-project permissions. The Role grants no writes, Secret reads, exec or port forwarding. The platform operator performs the private smoke check. The [observer trial](https://github.com/platform-factory/platform-config/pull/63) verified the role with synthetic group membership in a temporary namespace. It did not verify real Google group membership.

## Follow main

An `http` or `worker` workload runs what its own repository says. Add its file to platform-apps once, and later releases need no change there or here.

Argo CD watches the workload's folder, such as `k8s/dev/api`, on the service's `main` branch and applies every change. It also undoes manual edits in the cluster.

The cluster accepts the service's own image path, `<workloadRegistry>/<service>`, with a release tag such as `a1b2c3d4e5f6-20260101T090000Z`. It refuses other tags, other names and digests. Whoever can publish to that path, or change the service's `main` branch, chooses what runs. Protect both.

Each folder holds two files: `Chart.yaml` names a version of the workload chart in [platform-blueprints](https://github.com/platform-factory/platform-blueprints), and `values.yaml` holds every setting for that environment. Argo CD downloads the chart and renders it. To move a version along its path, change the image tag in the next environment's `values.yaml` with a pull request.

In production, switch on an approval rule for `k8s/prod` in the service repository before its path includes production. [Hello World](https://github.com/platform-factory/hello-world#approve-production-releases) has an example. This chart cannot check that the rule is on.

## Public web addresses

Management can supply a fifth field, `publicRoutes`, for production only. Rendering fails in any other environment.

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

`clientCas` lists one to eight root certificates, each in its own entry. They are public, so never put a private key here. The gateway refuses every connection that does not present a client certificate signed by one of them, so only the proxy that holds one can reach it. Rendering fails without the list. To replace an authority, list the old and new ones together until the proxy uses the new certificate.

The chart then adds one HTTPS [Gateway](dev/templates/public.yaml) for `*.example.org` and an Argo CD ApplicationSet, which creates one Application per route file. It reads `external/<domain>/*.yaml` on the `main` branch of [edge-config](https://github.com/platform-factory/edge-config) for approved domains only. The [route chart](route/) renders each file at `revision`, the same commit as the cluster's root. Each route gets:

- An HTTPRoute for `<host>.example.org`.
- The Cloud Armor web firewall, with every request recorded in Google's log.
- A health check on `/healthz`.
- A network rule that admits Google's load balancers to that service on port 8080.

A merge in edge-config takes effect without a change here. The [live run](https://github.com/platform-factory/platform-factory/blob/main/docs/build-log/live-run.md) ran the gateway and one route on GKE. The [lock test](https://github.com/platform-factory/platform-factory/blob/main/docs/build-log/gateway-lock.md) applied the client certificate check by hand on the same gateway. The check has come from this chart since 27 December 2026.

## Release one workload at a pinned digest

This is for the `job` and `cronjob` profiles. Each release names one exact image by digest, in the service's own repository, so a retry runs the same code. Nothing is pinned here.

1. Use the approved build workflow to get an image and its scan result.
2. Put the digest in `k8s/<environment folder>/<workload>/values.yaml` in the service repository, then [render the folder and review it](containers/#render-an-environment-and-review-it).
3. Merge it there. Check that nodes can pull the image.
4. A person syncs the workload's Application, such as `orders-checkout--migrate`, in that cluster. Nothing runs before that.

Review any additional permissions separately. The service chart never grants Google Cloud permissions.

## Pause a service

Use this in an emergency. Turning off automatic sync on the service's Application does not hold, because `service-<domain>-<service>` turns it back on. Annotate the Application instead. These commands pause and resume Hello World in the cluster that `kubectl` points at.

```sh
kubectl -n argocd annotate application orders-hello-world argocd.argoproj.io/skip-reconcile=true
kubectl -n argocd annotate application orders-hello-world argocd.argoproj.io/skip-reconcile- argocd.argoproj.io/refresh=normal --overwrite
```

The second command also asks for a refresh. Without it, Argo CD can take a few minutes to notice.

While paused, Argo CD ignores the Application: it does not sync it or undo manual changes, and the status it shows is frozen. A sync already running may still finish. An operator can then change the Deployment by hand, for example with `kubectl set image`, within the cluster's rules. Argo CD marks this feature as alpha, so check it again at each Argo CD upgrade.

The normal way back is still a revert in the service's own repository.

## Stop a service

**No merge deletes a running service.** After its file says `state: retired`, loses a workload or names a shorter path, the service keeps running and keeps taking releases from its own repository. An operator finishes the job in each affected cluster. Ask the owner before you do it in production.

This example stops `status-api` in the `orders` domain, which has one workload with the same name. For a service with several, repeat steps 3 and 4 for each one, such as `orders-checkout--api` and `checkout--api`. Resume it first if it is [paused](#pause-a-service), or the deletion waits forever.

1. Remove its [public address](#public-web-addresses) first, if it has one.
2. Merge the platform-apps change. `service-orders-status-api` then shows *OutOfSync* (the cluster differs from Git), which is your reminder.
3. Once it does, remove the service. A *finalizer* is a mark that makes Kubernetes clean up before it deletes an object. The first command adds one, so that deleting the Application also deletes what it deployed.

   ```sh
   kubectl -n argocd patch application orders-status-api --type merge -p '{"metadata":{"finalizers":["resources-finalizer.argocd.argoproj.io"]}}'
   kubectl -n argocd delete application orders-status-api
   ```

4. Wait for that deletion to finish, then remove the rest.

   ```sh
   kubectl -n argocd delete appproject orders-status-api
   kubectl -n orders delete serviceaccount status-api
   ```

Order matters. Before step 2 reaches the cluster, `service-orders-status-api` would put everything back. That Application stays, empty and Synced.

To move a service to another domain or rename its repository, one platform-apps pull request sets `state: retired` in the old file and adds the new one, with the same repository ID. Then follow these steps for the old name at once. Until then both run.

## Verify

From the repository root with Helm 3, Python 3.11+, PyYAML and cel-python available, run the following offline checks. The [adoption tests](tests/test_adoption.py) supply two temporary teams and render all three environment files. The last command needs a platform-apps checkout next to this repository.

```sh
helm lint fleet/dev
python3 -B fleet/tests/check.py
python3 -B -m unittest discover -s fleet/tests -p test_services.py
python3 -B -m unittest discover -s fleet/tests -p test_paths.py
python3 -B -m unittest discover -s fleet/tests -p test_allowances.py
python3 -B -m unittest discover -s fleet/tests -p test_adoption.py
python3 -B -m unittest discover -s fleet/tests -p test_public_access.py
python3 -B -m unittest discover -s fleet/tests -p test_checker.py
python3 -B fleet/tests/real_services.py ../platform-apps fleet/service
```

[real_services.py](tests/real_services.py) renders every service file with the chart you name. It fails if a file does not render, or makes the wrong objects for its environments. The required check on pull requests runs it too, so a fork needs its own platform-apps with at least one service file. Set `HELM` if Helm is not on your path. A pass does not authenticate a reviewer, verify a signed image or issue deployment authority.

The first digest-pinned Orders releases and controller pin are historical. See [the last version of those files](https://github.com/platform-factory/platform-config/tree/52e2a757cc3f71b74a41269582e94972b007a0a8/fleet/tests/fixtures). The release gate that replayed them is [archived](https://github.com/platform-factory/platform-factory/blob/main/docs/production-controls.md).

## Removal and limits

The installer and child root must leave pruning disabled. A change removing a declaration retains old resources, including an earlier group binding. Revoke grants explicitly on removal and verify effective access. For a group transfer, change the subject in place. To roll back a service, revert the change in its own repository.

With multiple services registered, never move a cluster's pin back to a commit from before it read platform-apps. That commit's list and rules know only Hello World.

This chart does not install a service mesh or database. The domain baseline permits only infrastructure egress. The [machine collector](#shared-observability-tools) runs separately from the [optional application telemetry gateway](observability/). Keep additional write grants out of application namespaces.

## Private traffic tests

The [standalone Envoy test](https://github.com/platform-factory/edge-config/tree/main/fleet/private) forwarded authenticated requests to the private Orders service. The [Istio test](https://github.com/platform-factory/platform-config/tree/52e2a757cc3f71b74a41269582e94972b007a0a8/fleet/mesh), linked at its last version, used a separate namespace and a copy of the Hello World image to check service identity and strict mutual TLS. Neither test enables a public endpoint or adds a mesh to the domain baseline.

## Independent controller pins

For a reviewed environment root, supply the following settings in the selected environment file. The retired controllerRevision field must remain empty. Both revision strings must be replaced with reviewed platform-config commits. The root itself must be pinned separately. Plan migrations of earlier roots separately.

```yaml
controllerRevision: ""
controllers:
  environment: staging
  observabilityRevision: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  secretsRevision: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
```

The platform controllers render in wave 0 before dependent applications in wave 1. The nested sealing chart grants access only in its own and approved domain namespaces. Even an empty list permits controller initialization. A reviewed child Application health customization must check revision, sync and readiness. Removal retains existing objects, so retirement includes an explicit inventory and withdrawal of any residual permissions. Protected telemetry is separately configured in [the Collector guide](observability/#protected-telemetry).

## Shared observability tools

The [machine collector](tools/README.md) reads container logs and usage metrics on every node. It runs independently of the optional [application telemetry gateway](observability/), which receives data that applications send to it.

- **Development, staging and production** send to `shared-prod`. For a new installation, set each sender's `connection.senders.<environment>.collector` to `""` in [values.yaml](dev/values.yaml) to leave it off. To send data, configure your own addresses, certificate, private connections and receiver before setting the collector commit.
- **Shared nonproduction and shared production** each run a local collector. Shared production also runs the receiver. Review `tools` and `allowances` in [values-shared-nonprod.yaml](dev/values-shared-nonprod.yaml) and [values-shared-prod.yaml](dev/values-shared-prod.yaml). For a new installation without these components, omit the corresponding keys under `tools`. Loki, Mimir and Grafana are separate services. Review access and retention before collecting data.

For an existing installation, clearing a sender's pin leaves the collector running. Follow the [shutdown instructions](tools/README.md#let-another-environment-send) as well.

## Container workloads

Each approved domain can hold many services. The file name is the service, and also its repository and its image. A service cannot be called `default` or like its domain. Each workload has its own Kubernetes service account, with the workload's name in the cluster. `<domain>-<name in the cluster>` has at most 53 characters. The [platform-apps](https://github.com/platform-factory/platform-apps) check refuses a name or repository ID used twice, except that a retired file frees its repository. The cluster does not check the ID. Each workload's `profile` picks one of these.

| Profile | Allowed namespaced resources | Sync in all environments |
|---|---|---|
| `http` | Deployment and matching private ClusterIP Service | Automatic |
| `worker` | Deployment | Automatic |
| `job` | Job | Manual to prevent accidental repeat execution |
| `cronjob` | CronJob | Manual |

The [offline workload review](containers/) checks one rendered bundle against trusted registration inputs. Run it before you merge a release. The [GKE dry runs](https://github.com/platform-factory/platform-config/pull/64) checked admission for the additional profiles using the [isolated procedure](tests/profile-access.md). They stopped at admission. In a [separate scheduling test](https://github.com/platform-factory/platform-factory/blob/main/docs/build-log/development-pilot.md#scheduled-execution), an operator ran a CronJob in a temporary namespace. The generated Job ran a command in the approved Hello World image and completed. This leaves application-specific retries and recovery to test.

Batch policies require the approved image, identity, single completion, a bounded deadline, only explicitly assigned credential mounts and no overlapping scheduled runs. Only the Kubernetes controller identities listed in [the batch policy](dev/templates/_batch.tpl) can create Jobs for a scheduled workload. Verify the controller identity and a scheduled run in the target cluster before relying on this feature. A completed Job has an immutable pod template. Review cleanup and reruns separately. No change to a file in platform-apps deletes it.

AppProjects restrict source, destination and resource kinds. The admission policies scope identities to permitted objects in the domain. Workloads sharing a namespace still depend on trusted review of each service repository and the shared Argo CD controller. These checks do not establish hostile-tenant isolation.

## Watch the rules, and go back by itself

The [platform checker](checker/) tests the rules in a running cluster and can send alerts. Automatic restore is a separate setting. [A development drill](checker/README.md#what-we-have-tried) restored the last passing version in 75 seconds. Production restore remains untested.

## Prove that admission is in effect

The `probe` function in [readiness.py](tests/readiness.py) checks a live cluster. It repeats one allowed and one refused object as server-side dry runs until both results hold, so neither object is created.
