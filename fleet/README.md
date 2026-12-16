# Workload cluster placement

The [fleet chart](dev/) is shared across environments. A fresh installation selects no example workload, add-on or upstream repository. This local candidate can render a production request. Production remains inactive until a separately authorized and independently reviewed release.

## Handoff

Management supplies the four fields below from a trusted registration snapshot. This example creates a placement for one domain with no GitOps application. Use the adopter’s lowercase GitHub owner and real project IDs. The `platform-factory` owner is refused.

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

Leave the release selection in the environment file. Each approved domain must have an explicit list of bindings. For a registered workload the entry contains its name, profile, numeric repository ID as a string, exact `owner/name` repository, registry revision and registration revision. Each revision is a full commit. The chart rejects foreign origins and mixed registry snapshots. Selection requires a matching binding and domain. Keep the approved identity outside the proposed workload.

Workload Git sources use `https://github.com/<gitOwner>/<workload>`. Controller and telemetry configuration uses `https://github.com/<gitOwner>/platform-config.git`. The root and each child source need a reviewed revision. Workload and controller applications require manual sync. Credentials for private reads and trust in the reviewed source must be supplied separately. Rendering exercises neither.

| Management environment | Additional Helm value file | Workload path | Platform project suffix |
|---|---|---|---|
| development | None, use [values.yaml](dev/values.yaml) | `k8s/dev` | `-dev-platform` |
| staging | [values-staging.yaml](dev/values-staging.yaml) | `k8s/staging` | `-staging-platform` |
| production | [values-production.yaml](dev/values-production.yaml) | `k8s/prod` | `-prod-platform` |

A domain project replaces the final `platform` suffix with its domain name. A mismatched environment, project, release file or individual release fails rendering. The management installer selects the staging or production file explicitly. Startup of optional controllers is independent of release selection.

Each approved domain gets a namespace, restricted Pod Security, quotas, ingress and egress denial, and narrow DNS and GKE metadata egress. There is no ingress, public listener or database access by default. A domain without a release rejects Deployments and Services. Kubernetes 1.31 or later with [validating admission policies](https://kubernetes.io/docs/reference/access-authn-authz/validating-admission-policy/) and enforced NetworkPolicy is required.

Adding a verified `groupEmail` on a domain binds only an observation role in that namespace. Omitting it creates no human role or binding on an empty cluster. Management must configure group discovery and independent domain-project permissions. The Role grants no writes, Secret reads, exec or port forwarding. The platform operator performs the private smoke check. The [observer trial](https://github.com/platform-factory/platform-config/pull/63) verified the role with synthetic group membership in a temporary namespace. It did not verify real Google group membership.

## Release one workload

Use the approved build workflow to obtain a signed image and complete scan evidence. For a team-built image, [prepare and review the container](containers/#prepare-a-candidate-from-an-existing-image) using the profile in the approved registration. For a release proposal, supply the approved repository ID, target environment, domain, name, profile, a full overlay revision, an immutable image reference and `approved: true`. The flag expresses intent. Production still needs independent peer approval and an authorized sync. Check the proposed release against the management handoff, the [workload profile](containers/) and the [protected release reader](enforcement/README.md). Review any additional permissions separately. Verify node pull access before scheduling. The release chart never grants Google Cloud permissions.

Record the numeric GitHub repository ID from the verified registration and compare it with the current repository. Stop on any mismatch or replacement. This example requires a corresponding binding for the workload in the management handoff. Substitute the reviewed revision and signed image digest.

```yaml
releases:
  - environment: development
    domain: booking
    name: booking-api
    profile: http
    repositoryId: "12345"
    revision: "0123456789abcdef0123456789abcdef01234567"
    image: "us-central1-docker.pkg.dev/example-dev-platform/workloads/booking-api@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    approved: true
```

## Verify

From the repository root with Helm 3, Python 3.11+, PyYAML and cel-python available, run the following offline checks. The [adoption tests](tests/test_adoption.py) supply two temporary teams and exercise all three environment files, mismatched origins, missing approval bindings, altered pins and manual synchronization.

```sh
helm lint fleet/dev
python3 -B fleet/tests/check.py
python3 -B -m unittest discover -s fleet/tests -p test_adoption.py
python3 -B fleet/tests/selected.py
```

For nonempty selections, supply the matching four-field handoffs in `PF_FLEET_HANDOFFS`, a JSON object keyed by full environment name. Set `GITHUB_REPOSITORY_OWNER` to the approved owner in local tests. A missing handoff blocks a selected release. The proposal workflow uses the same repository variable for non-sensitive placement metadata only. Never put private credentials or confidential data into proposal workflows.

The selection check renders each environment and compares all application sources with their registered placement. It does not fetch a private workload, authenticate a reviewer, verify a signed image, compare historical promotion evidence or issue deployment authority. Require independent protected checks on the actual overlay, credentials, signatures and previous release before a live sync.

The original Orders release selections and controller pin are historical and live under [test fixtures](tests/fixtures/). For historical enforcement tests, `PF_TRIAL_EVIDENCE` may point to the original private evidence directory. The comparison replays the checksummed preview manifest against local Git history.

### Preserve the development source through staging and rollback

The development source is the full `platform-config` commit that selected the approved development image. Record that commit alongside the proposed staging change and verify it is in the protected branch history. Save its `fleet/dev/values.yaml` for the promotion check. The staging overlay revision belongs to the workload repository and may differ from its development revision. Keep the same repository ID and full image digest in both environments. Retain the development source when development moves on. For a staging rollback, restore the matching source record, approved digest and overlay revision together.

In [values-staging.yaml](dev/values-staging.yaml), keep `releaseEnvironment: staging` and the legacy `controllerRevision` empty. Verify the staging handoff independently, including node pull access. The [historical Orders source pin](tests/staging-source.txt) belongs only to the Hello World fixture. For a matching Hello World checkout, [release.py](tests/release.py) accepts `--promoted-from` with the frozen development values file and checks the exact repository ID and image. For other workloads require equivalent protected verification. The current selection check alone does not prove promotion.

## Removal and limits

The installer and child root must leave pruning disabled. A change removing a declaration retains old resources, including an earlier group binding. Revoke grants explicitly on removal and verify effective access. For a group transfer, change the subject in place. For rollback restore the previous approved release revision and digest together.

This chart does not install a public gateway, service mesh, database or custom telemetry backend. The domain baseline permits only infrastructure egress. Optional collectors require scoped telemetry settings. Keep additional write grants out of application namespaces.

## Private traffic tests

The [standalone Envoy test](https://github.com/platform-factory/edge-config/tree/main/fleet/private) forwarded authenticated requests to the private Orders service. The [Istio test](mesh/) used a separate namespace and a copy of the Hello World image to check service identity and strict mutual TLS. Neither test enables a public endpoint or adds a mesh to the domain baseline.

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

## Container workloads

Each approved domain can contain multiple independently pinned repositories. Use one unique workload name and numeric repository ID per release. The workload name also names its Kubernetes service account and image repository. The chart rejects conflicting Application names and reused repository IDs. Environment and profile default to `development` and `http` for the original fixture.

| Profile | Allowed namespaced resources | Sync in all environments |
|---|---|---|
| `http` | Deployment and matching private ClusterIP Service | Manual after release approval |
| `worker` | Deployment | Manual after release approval |
| `job` | Job | Manual to prevent accidental repeat execution |
| `cronjob` | CronJob | Manual after release approval |

The [offline workload review](containers/) checks one rendered bundle against trusted registration inputs. Run it before approving a revision. The [GKE dry runs](https://github.com/platform-factory/platform-config/pull/64) checked admission for the additional profiles using the [isolated procedure](tests/profile-access.md). They stopped at admission. In a [separate scheduling test](https://github.com/platform-factory/platform-factory/blob/main/docs/build-log/development-pilot.md#scheduled-execution), an operator ran a CronJob in a temporary namespace. The generated Job ran a command in the approved Hello World image and completed. This leaves application-specific retries and recovery to test.

Batch policies require the approved image, identity, single completion, a bounded deadline, only explicitly assigned credential mounts and no overlapping scheduled runs. Only the Kubernetes controller identities listed in [the batch policy](dev/templates/_batch.tpl) can create Jobs for a scheduled workload. Verify the controller identity and a scheduled run in the target cluster before relying on this feature. A completed Job has an immutable pod template. Review cleanup and reruns separately. Removing its release never deletes it automatically.

AppProjects restrict source, destination and resource kinds. The admission policies scope identities to permitted objects in the domain. Workloads sharing a namespace still depend on trusted review of each pinned repository revision and the shared Argo CD controller. These checks do not establish hostile-tenant isolation.

## Enterprise comparison

The [protected fleet reader](enforcement/README.md) provides an isolated comparison, release checks and child admission trial. It has no active signer or hosted enforcement privileges. Keep the pinned preview selections and required chart check during migration. Only the trusted deployment path may choose the installed package, observed evidence and signing keys.
