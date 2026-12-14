# Platform Factory workload configuration

Each workload cluster runs its own Argo CD. [Management](https://github.com/platform-factory/platform-management) supplies the environment, project IDs and approved domains. The [fleet chart](fleet/) creates a namespace for each domain and deploys the releases selected for that environment.

| Task | Files and checks |
|---|---|
| Select an image and workload revision | [Development](fleet/dev/values.yaml) or [staging](fleet/dev/values-staging.yaml). Both use the chart in `fleet/dev`. |
| Check the workload | [Container profiles](fleet/containers/) and [release verification](fleet/README.md#verify) cover different stages of review. |
| Inspect development controllers | [OpenTelemetry](fleet/observability/) and [Sealed Secrets](fleet/secrets/) use separate pinned sources. |
| Understand service identity | The [Istio test](fleet/mesh/) used its own namespace and a second copy of the image. |

[Trace a release](https://github.com/platform-factory/platform-factory/blob/main/docs/design/workload-delivery.md) to see how workload revisions and image digests fit together. Production is a chart option only. Management currently has no production target.

[Which controls apply to a workload?](https://github.com/platform-factory/platform-factory/blob/main/docs/security.md)

<details>
<summary>Historical reference · single-cluster installation</summary>

## Earlier single-cluster build

The apps, charts and ApplicationSets below belong to the original reference installation. Keep them separate from management and all workload cluster roots.

**State, 2026-11-29.** Built through milestone M3; the
[glossary](https://github.com/platform-factory/platform-factory/blob/main/docs/GLOSSARY.md)
explains the milestone names and the other project words. Comments in the
files cite numbered claims such as C-28: those are the design's predictions,
not a service's `claims.yaml`. The cluster is torn down between sessions on
purpose. Until M2b this repo drove
Crossplane; that engine is retired and is on the `crossplane` branch
([The retired engine](#the-retired-engine)).

**If you came to copy something.** Five pieces are small enough to lift. Each
is explained under [Guards worth copying](#guards-worth-copying) or
[What the Kyverno policies refuse](#what-the-kyverno-policies-refuse):

- `apps/systems.yaml`, lines 39-60 and 82-89: ApplicationSet settings so a
  removed or renamed file deletes no tenant, and the value-file order.
- `charts/system/templates/argocd.yaml`, lines 6-83: a tenant AppProject and
  its deny list.
- `kyverno/policies/deny-raw-cloud-resources.yaml` and
  `kyverno/policies/deny-edge-objects.yaml`: deny rules that key off who is
  asking.
- `charts/system/templates/guard.yaml`: a retired name cannot be reused.
- `charts/claims/values.schema.json`: a closed schema as the boundary.

The first and fourth are plain Argo CD and Helm. The others are written for
Config Connector, GKE or Cloud SQL, and all but the last two carry this
build's label key. They are written for Argo CD v3.4.6, Kyverno 1.19.2 and
Config Connector 1.156.0. Re-test what you take.
[What is tied to this environment](#what-is-tied-to-this-environment) lists
the rest.

## How the root finds this repo

`platform-bootstrap`'s `3-argocd` layer installs Argo CD and one `root`
Application: this repo, path `apps/`, revision `main`, automated sync with
prune and self-heal (`layers/3-argocd/variables.tf` in that repo). Every file
in `apps/` is one child Application, and each child syncs one component from
elsewhere in this repo or from another repo.

## The tree

```
apps/                         what the root syncs: one file per component
├── config-connector.yaml     wave 0: the engine, from config-connector/
├── kyverno.yaml              wave 2: Kyverno, from the vendored chart in charts/kyverno
├── kyverno-policies.yaml     wave 3: the four ClusterPolicies in kyverno/policies/
├── systems.yaml              wave 4: ApplicationSet; one Application per tenant file in the systems repo, rendering charts/system
├── edge.yaml                 wave 4: the namespace `edge` and the two Gateways, from edge/
└── edge-routes.yaml          wave 5: the `edge` AppProject and two ApplicationSets; one Application per route file in edge-config, rendering charts/route
charts/
├── system/                   the platform's chart: everything one tenant gets
├── claims/                   the platform's chart: a service's databases
├── route/                    the platform's chart: one route
└── kyverno/                  vendored upstream chart 3.9.2, unmodified
config-connector/             the operator, vendored unmodified (1.156.0), and the one ConfigConnector object
edge/                         a small chart: namespace `edge`, Gateways `external` and `internal`
environments/reference.yaml   the facts of this one environment, given to every chart
kyverno/policies/             four validate-only ClusterPolicies
scripts/check_charts.py       the pull-request check
tests/charts/                 the check's must-fail and must-pass cases, and three fixture tenant files
.github/                      CODEOWNERS and workflows/charts.yml
```

Five parts have a README with the detail: `charts/README.md` (the
vendored charts and how to upgrade one), `charts/system/README.md`,
`charts/claims/README.md`, `charts/route/README.md` and
`config-connector/README.md`.

## Order

Argo CD applies sync waves lowest first and waits for a wave to be Healthy
before it starts the next. Between Applications that only works because
`platform-bootstrap`'s layer 3 puts the health check for `Application` back
into Argo CD's config (`layers/3-argocd/argocd.tf`); without it a parent counts
every child as Healthy.

- **Wave 0, `config-connector`.** The operator manifest first, then the
  `ConfigConnector` object at wave 1 inside the same Application, with the dry
  run skipped for the one sync where its CRD does not exist yet
  (`config-connector/configconnector.yaml:28-29`). The Application is Healthy
  when that object reports healthy, and by then the operator has installed
  Config Connector's CRDs (`apps/config-connector.yaml:5-8`).
- **Wave 2, `kyverno`.** Kyverno itself. The next wave's policies are
  instances of its CRD, so they wait for it (`apps/kyverno-policies.yaml:3-7`).
- **Wave 3, `kyverno-policies`.** After the engine, because three of the four
  policies match Config Connector kinds by name and Kyverno can only write a
  webhook rule for a kind it can resolve. Before the tenants, so the policies
  are applied before the first tenant namespace exists
  (`apps/kyverno-policies.yaml:9-16`). Applied is not yet enforcing: see
  "Healthy is a weak signal" below. `global.crdWatcher: true` makes Kyverno
  see a new CRD in seconds rather than at its 15-minute resync
  (`apps/kyverno.yaml:66-78`).
- **Wave 4, `systems` and `edge`.** The tenants, and the Gateways.
- **Wave 5, `edge-routes`.** A route renders into a tenant's namespace, so the
  namespace comes first (`apps/edge-routes.yaml:1-5`).

Every Application here, and every one the ApplicationSets generate, carries
a retry block (10 tries, 15 seconds doubling to 5 minutes) as the backstop,
not the ordering.

## From a tenant file to objects

A tenant, called a `System` in the files and below, is one file in the
[`systems`](https://github.com/platform-factory/systems) repo. This is
`tenants/svc-hello.yaml` without its comments:

```yaml
apiVersion: platform.thecloudgeek.io/v1alpha1
kind: System
metadata:
  name: svc-hello
spec:
  owner:
    team: payments
    repo: platform-factory/svc-hello
  tier: standard
  securityTier: internal
  size: S
```

`apps/systems.yaml` is an ApplicationSet with a git-files generator on
`tenants/*.yaml` (line 58). For each file it makes an Application named
`<name>-system`, in the platform's Argo CD project, that renders
`charts/system` with three value files (lines 86-89). The file is read as
values; nothing applies it as an object.

`charts/system` turns that file into 17 objects: the namespace with
its Pod Security labels, two NetworkPolicies (default deny, and the
platform's allow list), a ResourceQuota from the size class, the team's
`admin` RoleBinding, the System's ServiceAccount, the seed Job's ServiceAccount,
Role and RoleBinding, a ConfigMap of facts, the tenant's AppProject and two
Applications in `argocd`, and four Config Connector objects (a Google service
account, an Artifact Registry repository, and two IAM members: Workload
Identity for the app and registry writer for the team). The table, and what
each object is for, is in `charts/system/README.md`.

The tenant's two Applications:

- `<name>`: the service repo's `k8s/` directory, under the tenant's own
  AppProject (`charts/system/templates/argocd.yaml:97-118`).
- `<name>-claims`: the service repo's `claims.yaml`, rendered by
  `charts/claims` in the platform's project (`argocd.yaml:120-169`).

`charts/system/values.schema.json` checks the merged values and is closed at
every level. It refuses names that would collide with the platform's own: a
name ending `-system` or `-claims`, platform and GKE namespaces, platform
Application names, and the Google service accounts and registries the
platform's Terraform creates (`charts/system/README.md` lists them).

## From a claims file to Config Connector resources

A service asks for a database in a `claims.yaml` at the root of its own repo:

```yaml
databases:
  main:
    engine: POSTGRES_16
    region: us-central1
    size: S
    tier: standard
    backups: true
```

The `<name>-claims` Application renders `charts/claims` with that file as its
only value file. Everything else, the platform writes into the Application's
`helm.valuesObject`: `system` (name, team, tier) and every key of
`environment` (`charts/system/templates/argocd.yaml:147-161`). A
`valuesObject` outranks every value file, so a `claims.yaml` that sets
`system.tier` or `environment.projectID` changes nothing. Every name the
chart builds comes from the release namespace, which Argo CD sets from the
Application's destination, and `charts/claims/templates/guard.yaml` refuses
to render if `system.name` differs from it.

`charts/claims/values.schema.json` is the boundary between a tenant and the
platform. Every level is closed, so an unknown key is refused rather than
ignored. A System may have at most two databases; the name is lowercase
letters and digits; engine, region and size are enums; size L needs
`tier: critical` on the claim and a critical System; only size S may turn
backups off. Review a change to this schema as policy.

One claim renders ten objects: a `SQLInstance`, `SQLDatabase` and `SQLUser`
(the user is the System's Google service account, so the app logs in with no
password), four `IAMPolicyMember`s conditioned on the one instance, a
`ConfigMap` of connection values, a seed Job and a GRANT Job. The instance,
database and user, and the System's registry, are durable: they carry
`cnrm.cloud.google.com/deletion-policy: abandon` from their first sync, so
when Argo CD prunes one, Config Connector lets go of the cloud resource
instead of deleting it. `charts/claims/README.md` has the names, the Jobs,
and what to do after a rebuild.

## From a route file to an HTTPRoute

A route is one file in [`edge-config`](https://github.com/platform-factory/edge-config),
`<exposure>/<system>/<route>.yaml`, with `host`, `service`, `port` and
optionally `path`. There is no exposure field: the folder, `external/` or
`internal/`, says how exposed it is.

`apps/edge-routes.yaml` holds one ApplicationSet per folder (lines 76-145 and
147-216). Each makes an Application per file, named
`edge-<exposure>-<system>-<route>`, under the platform's `edge` AppProject,
which may write an `HTTPRoute` and a `GCPBackendPolicy` and nothing else
(lines 70-74). The ApplicationSet writes `platform.exposure`, `.system` and
`.route` from the file's path into `helm.valuesObject` (lines 123-127 and
194-198), so the file cannot set them, and moving a file from `internal/` to
`external/` is one `git mv`.

`charts/route` renders an `HTTPRoute` attached to Gateway `external` or
`internal` in namespace `edge`, with hostname `<host>.<zone>`, and for an
external route a `GCPBackendPolicy` naming the Cloud Armor policy
`edge-external`. `charts/route/templates/guard.yaml` refuses a render into a
namespace other than the folder's System, or into `edge`. The Gateways come
from `edge/templates/gateways.yaml`, and only a namespace carrying the System
label may attach a route to them.

Removing a route file removes its `HTTPRoute`. That is deliberate: these two
ApplicationSets do not carry the tenant guards below
(`apps/edge-routes.yaml:19-32`).

## What the Kyverno policies refuse

All four are `kyverno.io/v1` `ClusterPolicy`, validate-only, judged at
admission only (`background: false`), with `failurePolicy: Fail`. A "tenant
namespace" is one that carries the label `platform.thecloudgeek.io/system`,
which `charts/system` puts on every namespace it creates.

| Policy | What it refuses (in a tenant namespace, unless the row says otherwise) |
|---|---|
| `deny-raw-cloud-resources` | a create, update or delete of any `sql`, `iam` or `artifactregistry` Config Connector object, by anyone except Argo CD's application controller, Config Connector's two writers and the garbage collector (and, for a delete, the namespace controller) |
| `keep-abandon-annotation` | in every namespace and for every identity: an update that removes or changes `deletion-policy: abandon` on a Cloud SQL instance, database, user or Artifact Registry repository that has it |
| `deny-edge-objects` | a Service of type LoadBalancer or NodePort, from anyone; an Ingress, any Gateway API object or the listed GKE gateway policy kinds, from anyone but Argo CD's application controller (and the garbage collector, and on delete the namespace controller) |
| `require-system-label` | a cloud object or route object whose `platform.thecloudgeek.io/system` label is missing or does not equal the namespace's name |

For the cloud and route kinds the git path needs no Kyverno rule of its own:
the tenant's AppProject already refuses them from the tenant's repo (see the
deny list below), and Kyverno covers `kubectl`, where a team holds the
built-in `admin` role and Config Connector's `cnrm-admin` role aggregates
into it (`kyverno/policies/deny-raw-cloud-resources.yaml:4-11`). The Service
rule is the exception: an AppProject cannot filter on a Service's type, so
that rule exempts nobody and is the only wall on both paths
(`kyverno/policies/deny-edge-objects.yaml:8-16`).

Four things worth knowing before you trust a denial:

- **Validate-only is a decision.** A mutating policy would rewrite an object
  after Argo CD applied it, and Argo CD would report drift for ever
  (`apps/kyverno.yaml:8-12`).
- **The groups are named one by one.** A wildcard group in a Kyverno kind
  selector is written into the webhook as it stands and matches nothing. The
  M2 build found that when a Cloud SQL instance made by hand was admitted.
  Adding a Config Connector service is therefore an order across two repos:
  its group here first, then its permission in `platform-roles`
  (`deny-raw-cloud-resources.yaml:21-28`).
- **A deny with no conditions needs `allowExistingViolations: false`.** With
  Kyverno's default, an update to an object the rule would already have
  refused is let through, and a deny with no conditions refuses every
  object, so every update passed. A rehearsal on 2026-10-06 admitted a
  `kubectl` edit of a database that way
  (`kyverno/policies/deny-raw-cloud-resources.yaml:112-119`); check 9 of
  `scripts/check_charts.py` holds every such rule to it.
- **Healthy is a weak signal.** Argo CD v3.4.6 has no health check for
  `ClusterPolicy`, so `kyverno-policies` is Healthy once the objects exist,
  not once their rules are on a webhook. A rule for a kind the cluster does
  not serve yet is a warning and enforces nothing. Check with `kubectl get
  cpol` (`apps/kyverno-policies.yaml:23-51`).

Removing Kyverno takes two steps. Kyverno creates its webhook configurations
at run time, so they are not in git and Argo CD will not prune them. Delete
the Application, then delete the `kyverno-*-webhook-cfg` objects; left
behind, the `Fail` webhook blocks every write of a gated Config Connector kind
(`apps/kyverno.yaml:110-131`).

## Guards worth copying

**A deleted file deletes no tenant**
([ADR-0019](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0019-a-file-change-deletes-no-tenant-by-itself.md)
§1; the other ADRs cited here are in the same
[folder](https://github.com/platform-factory/platform-factory/tree/main/docs/adr)).
The `systems` ApplicationSet owns every tenant's Application, and each of those owns a
namespace. Four settings make a merge that removes or renames
`apps/systems.yaml`, or renames `tenants/` in the systems repo, delete
nothing:

1. `applicationsSync: create-update`: it never deletes an Application
   (`apps/systems.yaml:60`). Offboarding is a pull request, then a person's
   `argocd app delete` (`charts/system/README.md`, "Removing a System").
2. `Prune=false,Delete=false` on the ApplicationSet itself, so the root
   neither prunes nor deletes it (`apps/systems.yaml:41`).
3. Its own resources finalizer, so a background `kubectl delete` of it leaves
   every Application in place (`apps/systems.yaml:42-43`).
4. `Prune=false` on each tenant Namespace, so a chart change that stopped
   rendering it cannot delete it (`charts/system/templates/namespace.yaml:51`).

Also: `goTemplateOptions: ["missingkey=error"]` (`apps/systems.yaml:49`), so
one malformed tenant file stops generation and, with `create-update`,
changes and deletes nothing. `scripts/check_charts.py` fails if any of the
four goes missing (checks 6 and 8).

What the four do not cover: `metadata.name` edited inside a tenant file
while the file keeps its name. The old tenant's Application then renders the
new name and prunes the old tenant's Applications, AppProject and Config
Connector objects; the Namespace stays. A local rehearsal on 2026-10-27
observed it
([M2b build log](https://github.com/platform-factory/platform-factory/blob/main/docs/build-log/m2b-engine-swap.md),
case (x)). The `systems` repo's check refuses that edit (`name-matches-file`)
but no passing check is required there, and the issue is open here as
`platform-config#34`.

**The platform's facts come last.** Helm lets the last value file win. The
tenant ApplicationSet passes the tenant file, then `systems/retired.yaml`,
then `environments/reference.yaml` (`apps/systems.yaml:86-89`), and the route
ApplicationSets pass the route file, then the environment
(`apps/edge-routes.yaml:119-121` and `190-192`). No team file can replace an
environment fact. Every environment key is read through Helm's `required`
with no default, so a missing key fails the render and names itself
(`environments/reference.yaml:14-20`).

**A retired name stays retired.** The platform finds a System's cloud
resources again by name, so a new System that took a removed one's name would
adopt its databases and registry. `charts/system/templates/guard.yaml:14-16`
refuses a System whose name is on `systems/retired.yaml`. It is a template
and not a schema rule because JSON Schema cannot compare one value with
another.

**The tenant's AppProject is the wall on the git side**
(`charts/system/templates/argocd.yaml:16-83`). A tenant's Application may sync
only from its own repo, only into its own namespace. `clusterResourceWhitelist`
is absent, which allows no cluster-scoped kind. The namespaced deny list
refuses every `*.cnrm.cloud.google.com` kind (cloud resources come only from
`charts/claims`), every `argoproj.io` kind, all of RBAC, `ResourceQuota` and
`LimitRange`, both Kyverno policy groups, `Ingress`, every Gateway API kind
and every `networking.gke.io` kind. `apps/kyverno.yaml:137-151` closes the
Kyverno groups on the `kubectl` side too: the chart's policy roles do not
aggregate into `admin`.

## The pull-request check

`.github/workflows/charts.yml` runs on every pull request and on pushes to
`main`. It checks out this repo and the `systems` repo, installs Helm 3.19.4
(the version Argo CD v3.4.6 bundles) against its published checksum, and runs
`scripts/check_charts.py`. The top of that script lists its numbered checks:
each must-fail case in `tests/charts/cases.yaml` is refused for the reason it
names; every environment key is required; a `claims.yaml` or route file that
sets the platform's keys changes nothing; the real tenant files render and
keep their guards; the root's guards and revisions hold; the Kyverno
policies and Gateways are the ones the ADRs describe. Several checks first
prove they can fail, on a copy with one thing broken. The script renders with
`helm template`, and it fails if Helm is not 3.19.x.

The main branch requires the GitHub Actions job **render and refuse**. It also checks the selected Hello World overlays against the admission policies. For a staging promotion, update [the development source](fleet/tests/staging-source.txt) to a full commit from this repository that selected the same image. The source is frozen so later development releases can move independently.

### Run it offline

The concept repository's
[docs/TRY-IT.md](https://github.com/platform-factory/platform-factory/blob/main/docs/TRY-IT.md)
runs these with Docker and no cloud account. Its step 1 clones the repos into
one folder and builds the `pf-try` toolbox image (Python 3.12 with PyYAML,
and Helm 3.19.4). Its step 2 renders one tenant file the way Argo CD does,
and its step 3 renders svc-hello's database claim against these charts with
svc-hello's own pull-request check. Step 4 is this repo's chart check, run
from that folder:

```sh
tar -cf - systems platform-config | docker run --rm -i pf-try sh -euc '
  tar -xf - && cd platform-config
  python3 scripts/check_charts.py --systems ../systems --branch main'
```

`--systems` is a checkout of the systems repo, because one check renders
every real tenant file. `--branch main` says which branch is being checked,
because on `main` every source that reads this repo must name `main`. Without
Docker, the script's own form is
`HELM=/path/to/helm-3.19.x python3 scripts/check_charts.py --systems ../systems`.

On 2026-11-28, at commit `b6ec260`, TRY-IT.md records 17 objects for step 2;
three refusals, ten objects and `every check passed.` for step 3; and 325
`ok` lines, no `FAIL`, for step 4. These are renders and refusals, not the
cluster: the Kyverno policies do not run offline.

## Cloud-neutral and Google-specific files

This is for a reader on another cloud. Here a file is **Google-specific** if
it names a Google Cloud API or kind (`*.cnrm.cloud.google.com`,
`networking.gke.io`), a GKE annotation, label or GatewayClass, a Google IAM
role or member, a Google address or IP range, or Workload Identity, or if it
relies on how GKE behaves. It is **cloud-neutral** if it names only
Kubernetes, Helm, Argo CD and Kyverno APIs. **Mixed** means neutral in shape,
with the Google lines named. Nothing in this project has been run on another
cloud, so "cloud-neutral" says what a file names and nothing more. Read on
2026-11-28, outside the vendored `charts/kyverno/` and outside `crossplane/`
and `charts/crossplane/`, the retired engine's files, which were on `main`
until 2026-11-29. The `Chart.yaml` files and the READMEs are prose and have
no row. The label key and the GitHub names are this build's, not Google's;
the next section lists them.

| File | Class | What is Google-specific (line numbers) |
|---|---|---|
| `templates/guard.yaml` in `charts/system`, `charts/claims` and `charts/route`; `charts/route/templates/_helpers.tpl`; the `values.yaml` of those three charts and of `edge/` | Cloud-neutral | Nothing. |
| `charts/system/templates/_helpers.tpl`, `charts/claims/templates/_helpers.tpl` | Mixed | The `cnrmAnnotations` helpers emit three `cnrm.cloud.google.com/*` annotations (system 39-43, claims 27-31). |
| `charts/system/templates/namespace.yaml` | Mixed | The `cnrm.cloud.google.com/project-id` annotation (45). The Pod Security labels, the quota and `Prune=false` are Kubernetes and Argo CD. |
| `charts/system/templates/networkpolicy.yaml` | Mixed | Egress to the GKE metadata server `169.254.169.254/32` on 80 and 8080 (84-94), and to the Cloud SQL Private Services Access range on 3307 and 5432 (95-106). Egress on 443 to anywhere (112-117) names no Google address; its comment says it is there for Google APIs (107-111). Ingress from Google's health-check and load-balancer ranges `130.211.0.0/22` and `35.191.0.0/16` and the proxy-only subnet (119-131). The NodeLocal DNSCache rule is there because this cluster has it (68-83); the comment at 9-14 names Dataplane V2 as what enforces the policies. The default deny (26-37) and the `kube-dns` rule (55-67) are Kubernetes only. |
| `charts/system/templates/access.yaml` | Mixed | The team's RoleBinding subject is the Google Group `<team>@<orgDomain>` (3, 32), which GKE resolves through `gke-security-groups@` (8-10). The System's ServiceAccount carries the Workload Identity annotation `iam.gke.io/gcp-service-account` (46). The seed Job's ServiceAccount, Role and RoleBinding (53-87) are Kubernetes only. |
| `charts/system/templates/configmap.yaml` | Mixed | `group` is a Google Group (22), `gsaEmail` a Google service account (23), `registry` an Artifact Registry path (24), `project` the GCP project (29), `region` the GCP region (30). |
| `charts/system/templates/argocd.yaml` | Mixed | The tenant AppProject refuses `*.cnrm.cloud.google.com` (35) and `networking.gke.io` (82-83); the inert `developer` role names the Google Group (91). The rest is Argo CD. |
| `charts/system/templates/identity.yaml`, `charts/system/templates/registry.yaml` | Google-specific | Config Connector `IAMServiceAccount`, `ArtifactRegistryRepository` and `IAMPolicyMember` objects, with `roles/iam.workloadIdentityUser` (identity 36) and `roles/artifactregistry.writer` (registry 63). |
| `charts/claims/templates/databases.yaml` | Google-specific | `SQLInstance`, `SQLDatabase`, `SQLUser` and four `IAMPolicyMember` objects (75-251), Cloud SQL tiers (52-55), the `roles/cloudsql.*` roles (209), an image from the Artifact Registry Docker Hub remote (43), and a `connectionName` in Cloud SQL's `project:region:instance` form (265). Only the two `batch/v1` Job wrappers (270-289) are Kubernetes only. |
| `charts/claims/templates/_jobs.tpl` | Mixed | The seed Job (39-104) talks only to the Kubernetes API. The GRANT Job (126-232) gets a token from `metadata.google.internal` (146-152), looks its instance up in the Cloud SQL Admin API (158-163) and logs in to Postgres with that token (168-171, 187-189); its identity is Workload Identity (136-138). |
| `charts/route/templates/routes.yaml` | Mixed | The `HTTPRoute` (23-54) is Gateway API. An external route also renders a `networking.gke.io/v1` `GCPBackendPolicy` (55-77) naming the Cloud Armor policy `edge-external` (72). |
| `edge/templates/gateways.yaml` | Mixed | The GatewayClasses `gke-l7-global-external-managed` (25) and `gke-l7-rilb` (52), the Certificate Manager annotation `networking.gke.io/certmap` (23), and `NamedAddress` values that name reserved Google addresses (26-28, 53-55). The listeners and `allowedRoutes` are Gateway API. |
| `edge/templates/namespace.yaml`, `edge/templates/_helpers.tpl` | Cloud-neutral | Nothing. |
| The four `values.schema.json` (system, claims, route, edge) | Mixed | The shared `environment` definition requires `network` as `projects/<id>/global/networks/<name>` and the two registries under `*-docker.pkg.dev` (system 184-199). The system schema refuses names starting `gke-`, `gmp-`, `cnrm-` or `configconnector-` (115) and reserves `config-connector` (126). The claims schema's engine enum is Cloud SQL's `POSTGRES_16` and `POSTGRES_17` (77), and its region enum is `us-central1` and `us-east1` (81). |
| `kyverno/policies/deny-raw-cloud-resources.yaml` | Google-specific | Matches the `sql`, `iam` and `artifactregistry` Config Connector groups (70-72, 145-147) and exempts Config Connector's two writers in `cnrm-system` (93-98, 161-165). |
| `kyverno/policies/keep-abandon-annotation.yaml` | Google-specific | Matches four Config Connector kinds (47-50) and guards `cnrm.cloud.google.com/deletion-policy` (57, 71). |
| `kyverno/policies/deny-edge-objects.yaml` | Mixed | The Service rule (70-105), Ingress and Gateway API are Kubernetes kinds. Both edge rules also list six `networking.gke.io` kinds (114-119, 166-171). The comment at 184-187 says the exempt identities are unverified on GKE. |
| `kyverno/policies/require-system-label.yaml` | Mixed | The cloud rule matches the three Config Connector groups (54-56); the route rule adds the six `networking.gke.io` kinds (87-92). The label check is Kyverno only. |
| `apps/config-connector.yaml` | Google-specific | A plain Argo CD Application whose one job is to install `config-connector/` into `configconnector-operator-system` (26, 31). |
| `apps/kyverno.yaml` | Mixed | Kyverno's images come through an Artifact Registry remote, `us-central1-docker.pkg.dev/platform-factory-ref/ghcr-io` (65). |
| `apps/edge-routes.yaml` | Mixed | The `edge` AppProject allows a `networking.gke.io` `GCPBackendPolicy` beside `HTTPRoute` (70-74). |
| `apps/systems.yaml`, `apps/kyverno-policies.yaml` | Cloud-neutral | Nothing in the manifests. A comment in `kyverno-policies.yaml` names Config Connector for the wave order (9-11). What they apply (`charts/system`, `kyverno/policies/`) is classed in its own rows. |
| `apps/edge.yaml` | Mixed | The manifest (21-51) is Argo CD only. Its comment says it needs the Gateway API CRDs, which GKE installs on this cluster, and cannot sync without them (10-13). What it applies, `edge/`, is classed in its own rows. |
| `config-connector/configconnector-operator.yaml`, `config-connector/configconnector.yaml` | Google-specific | The vendored Config Connector operator, image `gcr.io/gke-release/cnrm/operator:1.156.0` (operator 3484), and its `ConfigConnector` object with a `googleServiceAccount` (19-32). |
| `environments/reference.yaml` | Mixed | The GCP project (28), region (32), Workspace domain (36), VPC path (45), Artifact Registry paths (51-53), Cloud DNS zones (72-73), reserved address names (80-81), and the Private Services Access and proxy-only ranges (91, 97). `gitBase`, `platformConfigRepo`, `platformRevision` and `podSecurityVersion` are not Google values. |
| `.github/workflows/charts.yml`, `tests/charts/tenants/` | Cloud-neutral | Nothing. The workflow runs Helm and Python on `ubuntu-latest` with no cloud account. |
| `scripts/check_charts.py`, sections "the charts agree with the environment file", "every environment key is required", "a route file cannot change the platform's facts", "the reality gate refuses an edit too", "a team cannot write Kyverno policy with kubectl", "helm lint, with real value files" | Cloud-neutral | Nothing. They compare schemas and renders, and read Kyverno and Argo CD settings (265-289, 321-346, 677-692, 1240-1311). |
| `scripts/check_charts.py`, sections "every refusal refuses, and every good input renders" and "a claims.yaml cannot change the platform's facts"; `tests/charts/cases.yaml` | Mixed | The claims inputs use Cloud SQL engine names and regions (352; `cases.yaml` 200-299), and a passing claims case is held to the Cloud SQL grant rule (317). |
| `scripts/check_charts.py`, sections "the real tenant files" and "a tenant namespace is isolated by default (C-34)" | Mixed | The Config Connector annotations (410-418), no `roles/cloudsql*` grant from the system chart (392-395), and the NetworkPolicy's Google lines: health-check ranges (1048), the metadata server and the Private Services Access range (1056-1057). |
| `scripts/check_charts.py`, sections "the root app-of-apps", "a route renders what ADR-0021 §3 says", "the edge Applications", "the Gateways" and "the edge policies, and the git door" | Mixed | The Config Connector `googleServiceAccount` (589-594), the `GCPBackendPolicy` and `edge-external` (613-634, 601, 706-707), the Config Connector and `networking.gke.io` kind lists (805-808, 1021), and the GKE GatewayClasses and certificate map annotation (828-829, 848-852). The Argo CD, Gateway API and Kyverno checks around them are neutral. |
| `scripts/check_charts.py`, sections "IAM members are named literally", "svc-hello's database renders what is live" and "Cloud SQL grants are conditioned per database" | Google-specific | Config Connector IAM kinds (431-468), the live Cloud SQL instance (471-541), and the Cloud SQL roles and IAM conditions (1143-1229). |

As the files stand, the guards, the ApplicationSets, the quota, the
default-deny NetworkPolicy, the `HTTPRoute`, the Gateways' listeners, the
Service rule in `deny-edge-objects` and the check's neutral sections name
nothing Google-specific. Everything that goes through Config Connector
(`identity.yaml`, `registry.yaml`, `databases.yaml`, `config-connector/`)
names Google kinds, and the GRANT Job, the GatewayClasses and the
`GCPBackendPolicy` are Google's too. The rest is Mixed: its Google lines are
the ones the table names, chiefly the values in
`environments/reference.yaml`, the schema patterns that check them, the
NetworkPolicy's ranges and the Kyverno kind lists.

## What is tied to this environment

There is one environment file, `environments/reference.yaml`, and the repo
is written for that one build. The lists below are what is specific to it,
for anyone reading or copying a part; they are not instructions for standing
it up somewhere else. Counted with `git grep` on 2026-11-28, outside
`crossplane/` and `charts/crossplane/`, which were on `main` until
2026-11-29.

**The GitHub organisation.** 15 lines in `apps/`: 13 `repoURL` lines (one
each in `config-connector.yaml`, `edge.yaml`, `kyverno.yaml` and
`kyverno-policies.yaml`, three in `systems.yaml`, six in `edge-routes.yaml`)
and the 2 `sourceRepos` of the `edge` AppProject (`edge-routes.yaml:58-59`).
Also `environments/reference.yaml:57` (`platformConfigRepo`, which the claims
Application reads), `.github/workflows/charts.yml:35` (the `systems` checkout)
and `.github/CODEOWNERS`. Outside this repo, the root Application's source is
the default of `root_app_repo_url` in `platform-bootstrap`'s
`layers/3-argocd/variables.tf`.

**The GCP project id, `platform-factory-ref`.** `apps/kyverno.yaml:65` (the
registry Kyverno's images are pulled through),
`config-connector/configconnector.yaml:32` (the engine's Google service
account), and `environments/reference.yaml` lines 28, 45, 52 and 53. The two
outside the environment file are there because no chart renders those
files.

**The label and API prefix, `platform.thecloudgeek.io`.** In 19 files besides
this README: the two ApplicationSet files, the three platform charts'
templates and the system chart's schema, the Gateways, three of the four
Kyverno policies, the check script, the three fixture tenants, and
`charts/route/README.md`. The label key ties the namespaces, the Gateways'
`allowedRoutes` and the policies together, so it changes in all of them at
once. `charts/system/values.schema.json:17` requires
`apiVersion: platform.thecloudgeek.io/v1alpha1`, which every tenant file in
the `systems` repo carries.

**The Workspace domain and zones.** `environments/reference.yaml` lines 36
(`orgDomain`, which turns team `payments` into the Google Group
`payments@thecloudgeek.io`), 72 and 73 (the external and internal DNS zones).

**Everything else in `environments/reference.yaml`**: region, network,
registry paths, IP ranges, Gateway address names and the Pod Security
version. Each value is also written in `platform-bootstrap`'s Terraform, and
the two are kept in step by review, not by a mechanism (lines 22-25). The
claims schema's region enum (`us-central1`, `us-east1`) and the names
`edge-external` (the certificate map and the Cloud Armor policy) refer to
objects that live outside this repo.

**One check is pinned to this build's database.** Check 7 of `scripts/check_charts.py`
compares svc-hello's rendered database with the instance `svc-hello-main` as
it was read from the reference project on 2026-09-22.

## What is not built or not enforced

- **Independent approval remains pending.** As of 13 December 2026, the main
  ruleset requires an up-to-date PR, the chart check and resolved conversations.
  The platform team owns the files. A sole maintainer can still merge a green PR
  and can change its checks. Require a separate owner on the final revision when
  a second reviewer is available.
- **One Google identity for every namespace.** Config Connector runs in
  cluster mode; namespaced mode, one identity per tenant namespace, is
  deferred (`config-connector/configconnector.yaml:3-6`, ADR-0017 §1).
- **Config Connector's images** come from `gcr.io/gke-release`, not through
  an Artifact Registry remote: the one exception to ADR-0010 that ADR-0017
  records (`config-connector/README.md`).
- **The Argo CD `developer` role is inert** until Argo CD has single sign-on
  (`charts/system/templates/argocd.yaml:84-87`).
- **Pod Security `restricted` is warned and audited, not enforced**: the
  platform's own Jobs do not pass it yet
  (`charts/system/templates/namespace.yaml:22-31`).
- **The break-glass database password goes stale on every rebuild.** The
  GRANT Job does not need it; the durable fix is open as
  `platform-bootstrap#23`.
- **Not here:** External Secrets Operator (left out of M3, ADR-0021 §16) and
  external-dns (replaced by wildcard DNS records, ADR-0021 §5).
- **Tenants are separated against accidents, not attackers**
  ([the tenant model](https://github.com/platform-factory/platform-factory/blob/main/docs/design/platform-pattern.md#the-tenant-model)).

## The retired engine

*Note, 2026-11-29.* Until this date `main` also carried 39 files of the
Crossplane engine that M2b retired, under `crossplane/` and
`charts/crossplane/`. No Application in `apps/` synced them. They left
`main` in `platform-config#48`. The engine as it last ran is the branch
[`crossplane`](https://github.com/platform-factory/platform-config/tree/crossplane)
at commit
[`dd6730c`](https://github.com/platform-factory/platform-config/tree/dd6730c72beff7c51acb08ffcd81bc266ad0189f),
which also holds the same 39 files; tag `crossplane-engine` marks that
commit. That branch is what a rebuild on the old engine reads
(`apps/config-connector.yaml:10-12`). The 39 files are also at tag
`m2-close`. The vendored chart was Crossplane 2.3.5, from
`https://charts.crossplane.io/stable/crossplane-2.3.5.tgz` (sha256
`ad9b5005c9b9885ed7c7db712c1fa78643892782d5b3120aa6e101567d3fb698`, vendored
2026-08-27). What a rebuild on the old engine needs outside this repo is in
ADR-0017 decision 12 and in `platform-bootstrap`'s README.

This README described that engine until
`b6ec260`; the earlier text is in git history. Why the engine changed is
ADR-0017 and the
[M2b build log](https://github.com/platform-factory/platform-factory/blob/main/docs/build-log/m2b-engine-swap.md);
what it did under Crossplane is the
[M2 build log](https://github.com/platform-factory/platform-factory/blob/main/docs/build-log/m2-paved-road.md).

## Status

M2b swapped Crossplane for Config Connector (closed 2026-10-31). M3 added
the routes, the Gateways, the edge policies, default-deny network policies
and Pod Security labels for tenant namespaces, and per-database grants
(closed 2026-11-03). What each milestone tested, and what broke, is in the
concept repository's
[build logs](https://github.com/platform-factory/platform-factory/blob/main/docs/build-log/README.md),
in particular
[M3's](https://github.com/platform-factory/platform-factory/blob/main/docs/build-log/m3-approval-boundary.md).
M4, the agent experiment, was designed and dropped before its agent run
started ([M4's entry](https://github.com/platform-factory/platform-factory/blob/main/docs/build-log/m4-factory-slice.md)).

## Licence

[Platform Factory](https://github.com/platform-factory/platform-factory) · [How it was built](https://github.com/platform-factory/platform-factory/blob/main/docs/archive/README.md#how-this-was-built) · [Apache 2.0](LICENSE) · [Attribution](NOTICE) · [Citation](CITATION.cff)

</details>
