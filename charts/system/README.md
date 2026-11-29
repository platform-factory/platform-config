# charts/system

Everything one tenant gets, from its file in the `systems` repo (ADR-0012,
ADR-0017).

## Why it is shaped this way

Onboarding a tenant is one file (C-05). One recipe therefore has to reach
every place a tenant must exist: its namespace, Argo CD's namespace, and
Google Cloud. Under Crossplane that recipe was a Composition; from M2b it is
this chart, rendered by an Application the `systems` ApplicationSet generates
for each tenant file, in the platform's Argo CD project.

The tenant file does not change, not one byte (ADR-0017 §3). It used to be
applied as a `System` object; now it is read as values.

## The inputs, in order

The generated Application passes three value files, and the last one wins:

1. `systems/tenants/<name>.yaml`: the tenant file (`apiVersion`, `kind`,
   `metadata`, `spec`).
2. `systems/retired.yaml`: `retired:`, names that may not be used again.
3. `environments/<env>.yaml` from this repo: `environment:`, the facts.

`values.schema.json` checks the merged result and is closed at every level.
It carries the System XRD's rules unchanged and refuses more names
(ADR-0017 §6):

| Refused | Why |
|---|---|
| a name ending in `-system` or `-claims` | every tenant's three Applications share the `argocd` namespace: System `orders` owns `orders-claims`, which would also be the tenant Application of a System named `orders-claims` |
| `argocd`, `edge`, `default`, `kyverno`, and any name starting `kube-`, `gke-`, `gmp-`, `cnrm-` or `configconnector-` | namespaces the platform or GKE already uses: the chart would bind the team as `admin` there, and offboarding would delete it |
| `systems`, `config-connector`, `kyverno-policies`, and the Crossplane-era `crossplane`, `crossplane-providers`, `crossplane-platform`, `compositions` | platform Applications in `argocd`, which a tenant Application of the same name would overwrite |
| `jumpbox`, `config-connector` (and `gke-nodes`, by prefix), and `crossplane-provider-gcp` | Google service accounts the platform's Terraform creates, and the old engine's account, whose name stays reserved whether or not the account exists: the chart would adopt an existing account by name and bind it to the tenant's pods |
| `docker-hub`, `quay-io`, `ghcr-io`, `ecr-public`, `registry-k8s-io` | Artifact Registry repositories the platform's Terraform creates: the chart would try to make one the tenant's registry |
| a name on `systems/retired.yaml` | refused by `templates/guard.yaml`, because a schema cannot compare one value with another (ADR-0017 §9) |

The tenant file is approved by the platform, so these refusals guard against
mistakes. The tenant boundary is `charts/claims`' schema. Both are enforced at
Argo CD's render, which no merge can skip, and tested only as CI fixtures,
never against a live cluster.

## What a tenant gets

| Object | Where | Notes |
|---|---|---|
| `Namespace` | `<name>` | `Prune=false`, so a chart change that stopped rendering it cannot delete it (ADR-0019 §1); carries the project annotation Config Connector falls back to |
| `NetworkPolicy` `platform-default-deny`, `platform-allow` | `<name>` | C-34: no traffic in or out except the golden path's allow list (ADR-0021 §15); the namespace also carries Pod Security labels, `baseline` enforced and `restricted` warned and audited |
| `ResourceQuota` | `<name>` | from the size class; makes CPU and memory limits mandatory for every container |
| `RoleBinding` `<name>-admin` | `<name>` | the team's Google Group gets the built-in `admin` role |
| `ServiceAccount` `<name>` | `<name>` | the System's Kubernetes identity, mapped to its Google one |
| `ServiceAccount`, `Role`, `RoleBinding` `database-seed` | `<name>` | lets charts/claims' seed Job create a `<claim>-admin` Secret, and nothing more |
| `ConfigMap` `platform-system` | `<name>` | the facts, for people and tools |
| `AppProject` `<name>` | `argocd` | the tenant's wall on the git side: its repo, its namespace, no cloud kinds, no Argo CD kinds, no RBAC |
| `Application` `<name>` | `argocd` | the service repo's `k8s/`, under the project above |
| `Application` `<name>-claims` | `argocd` | the service's `claims.yaml`, rendered by charts/claims in the platform's project |
| `IAMServiceAccount` `<name>` | `<name>` | `<name>@<project>.iam.gserviceaccount.com` |
| `IAMPolicyMember` ×2 | `<name>` | Workload Identity; registry writer for the team. The Cloud SQL grants are charts/claims': one conditioned pair per database (ADR-0021 §14) |
| `ArtifactRegistryRepository` `<name>` | `<name>` | durable: abandoned, never deleted, by the engine |

## Moving a System to another team

Edit `spec.owner.team`. The RoleBinding, the AppProject's role, the labels and
the ConfigMap update in place. The team's IAM members change hands: an IAM
member's fields cannot change, so the ones naming the team carry the team in
their object name. A move renders one new registry writer member here and two
new Cloud SQL members per database in charts/claims, and Argo CD prunes the
old ones (ADR-0017 §10). C-27 measures it.

**Do not merge a move while the cluster is down.** Prune needs the old
objects, and `cycle.sh down` destroys the cluster without deleting them. After
the next `up` there is nothing to prune, so the old group keeps its
project-level `roles/cloudsql.client` and `roles/cloudsql.instanceUser`
bindings, one conditioned pair per database, and its
`roles/artifactregistry.writer` binding on the System's registry. If such a
move was merged, remove those bindings by hand. This is read from the charts
and `cycle.sh`, not observed; platform-factory/platform-bootstrap#29 tracks
detecting it.

## Removing a System

A PR, then a person's step (ADR-0019 §1), and the person's step is two
commands, in this order:

1. **One PR to `systems`** removes the tenant file and adds its name to
   `retired.yaml`. The `systems` check fails a PR that forgets the second part.
   After the merge, the tenant's `<name>-system` Application can no longer
   render, so Argo CD stops syncing it. Nothing is deleted yet.
2. **A person deletes the claims Application first:**
   `argocd app delete <name>-claims`, and waits until it is gone. Its objects
   are deleted while the `<claim>-admin` Secret still exists, so Config
   Connector releases each durable one (abandons it) and clears its finalizer.
   Skip this step for a System with no databases.
3. **Then the System:** `argocd app delete <name>-system`. Its finalizer
   removes the namespace and every non-durable object in it. The registry and
   any databases stay, abandoned, for ADR-0015 §5's runbook.

Why step 2 comes first: Config Connector reads a database's `<claim>-admin`
Secret even when it is only letting go of the instance. If the namespace's
teardown deleted that Secret first, the engine would retry for ever, and the
namespace would hang in Terminating [code confirmed at v1.156.0, effect
inferred until C-31's return build; see the permission trace in
`platform-roles`].

One thing the runbook has to clean up: when a namespace is deleted, the
registry's object can go before the team's writer grant on it, and then that
grant is left on the abandoned registry (same trace). ADR-0015 §5's runbook
removes it with the registry.

**Do not merge a removal while the cluster is down** either. After the next
`up` the two Applications never existed, so steps 2 and 3 delete nothing. The
team's bindings listed under the move above are left, and so are the System's
service account, its Workload Identity binding and the service account's own
Cloud SQL bindings. If such a removal was merged, remove them by hand
(platform-factory/platform-bootstrap#29).

The `systems` ApplicationSet never deletes an Application by itself, so a PR
that renamed or emptied `tenants/` would delete nothing.

## Chart details

- **Helm 3.19.x**, as for charts/claims: Argo CD v3.4.6 bundles 3.19.4.
- **The tenant Application skips `database.yaml`** in the service's `k8s/`.
  svc-hello kept its Crossplane claim there so a rollback to Crossplane still
  had one to read (ADR-0017 §12). The exclusion was to go when M2b closed; as
  of 2026-11-28 it is still here, and svc-hello still has the file.
- **The claims Application reads this repo at `environment.platformRevision`**,
  which is `main`. It named the M2b branch while the engine swap was built
  (ADR-0017 §12).
