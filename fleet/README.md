# Workload cluster placement

The management installer points the child Argo CD root at [fleet/dev](dev/) in this repository. The chart rejects a pinned release until management supplies the corresponding approved domain. Supply an empty release list explicitly to render a root with no domains. The chart defaults include the development example. The existing `apps/` directory belongs to the earlier single-cluster build. Keep it off the child and management roots.

## Handoff

The installer passes these three Helm values in the child root Application. These are example project IDs.

```yaml
environment: development
platformProjectId: example-dev-platform
approvedDomains:
  - name: orders
    projectId: example-dev-orders
    ready: true
```

Management supplies `ready` after verifying the domain project and cluster. Standard provisioning also checks the Shared VPC attachment and applicable grants. The [reservation option](https://github.com/platform-factory/platform-management#private-test-with-a-reserved-orders-project) permits only the data-free pilot while domain billing and attachment are deferred. Before reviewing a data request, check billing and the Shared VPC host in Google Cloud. The same `ready` value appears in both modes.

Leave `releases` out of the installer. Local Argo CD reads the release list for its own environment. The [installer](https://github.com/platform-factory/platform-management/blob/main/apps/files/child.py) points both environments to the shared `fleet/dev` path on main. Review changes to that chart against both environments. Each environment uses a separate cluster and controller.

| Management environment | Additional Helm value file | Workload path | Platform project suffix |
|---|---|---|---|
| development | None, use [values.yaml](dev/values.yaml) | `k8s/dev` | `-dev-platform` |
| staging | [values-staging.yaml](dev/values-staging.yaml) | `k8s/staging` | `-staging-platform` |
| production | [values-production.yaml](dev/values-production.yaml) | `k8s/prod` | `-prod-platform` |

The installer uses the defaults for development and selects the staging file through `spec.source.helm.valueFiles`. It supplies the three authoritative fields above in `valuesObject`. A domain project replaces the final `platform` suffix with its domain name. For example, `example-staging-platform` pairs with `example-staging-orders`. A mismatched environment, project, release file or individual release fails rendering. The staging file replaces the development list and clears its controller pin. The production example starts with both an empty list and an empty pin. Controller installation can proceed before any release is selected.

Production is a chart capability only. Management does not currently provision production. A production workload requires a separate owning-team approval and manual Argo CD sync. The chart checks declarations and cannot verify a reviewer’s identity.

Each approved domain gets a namespace, restricted Pod Security, quotas, ingress and egress denial, and narrow DNS and GKE metadata egress. There is no ingress, public listener or database access by default. A domain without a release rejects Deployments and Services. Kubernetes 1.31 or later with [validating admission policies](https://kubernetes.io/docs/reference/access-authn-authz/validating-admission-policy/) and enforced NetworkPolicy is required.

Adding a verified `groupEmail` on a domain binds only an observation role in that namespace. Omitting it creates no human role or binding on an empty cluster. Management must configure group discovery and independent domain-project permissions. The Role grants no writes, Secret reads, exec or port forwarding. The platform operator performs the private smoke check. The [observer trial](https://github.com/platform-factory/platform-config/pull/63) verified the role with synthetic group membership in a temporary namespace. It did not verify real Google group membership.

## Release one workload

For a team-built image, [prepare and review the container](containers/#prepare-a-candidate-from-an-existing-image) using the profile in the approved registration. Match the registered type to the fleet `profile` explicitly. The release chart defaults to HTTP for backwards compatibility. Verify the image against the team’s build and scan evidence. The dedicated Hello World release checker has fixture-specific assertions.

The development fixture is one HTTP workload, `platform-factory/hello-world` in `orders`. Its [AppProject](dev/templates/releases.yaml) accepts only its repository, local namespace, Deployments and Services. The policy checks the workload identity, image digest, container count and private Service. The controller receives a pinned Git revision. The rendered workload needs a matching digest in its own `k8s/dev` overlay, with the replica count changed from zero to one.

In a release PR, edit only `releases` in the selected environment file. Obtain the numeric GitHub ID from the verified registration binding and compare it with the current repository. Example values below are illustrative.

```yaml
releases:
  - environment: development
    domain: orders
    name: hello-world
    profile: http
    repositoryId: "12345"
    revision: "0123456789abcdef0123456789abcdef01234567"
    image: "us-central1-docker.pkg.dev/example-dev-platform/workloads/hello-world@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    approved: true
```

`approved` is an explicit deployment switch. Require owner review on the protected release source. The chart records the ID but cannot independently verify GitHub ownership or reviewer identity. It derives the repository URL from the allowed name. Stop on any mismatch or replacement. The registry reader grant belongs on the node identity for the target repository before scheduling.

The service account uses the GKE project’s [Workload Identity Federation pool](https://docs.cloud.google.com/kubernetes-engine/docs/how-to/workload-identity). The principal for the pilot is `principal://iam.googleapis.com/projects/PLATFORM_PROJECT_NUMBER/locations/global/workloadIdentityPools/PLATFORM_PROJECT_ID.svc.id.goog/subject/ns/orders/sa/hello-world`. Hello World requires no Google Cloud role. Only an independent grants process may grant access in the domain project. Optional `serviceAccountEmail` enables a link to `hello-world@DOMAIN_PROJECT_ID.iam.gserviceaccount.com` after the matching impersonation binding exists. This chart installs no cloud controller or IAM grants.

## Verify

Use Helm 3, Python 3.10+ and PyYAML. Set `HELM` if the Helm binary is outside the command search path. Run from the repository root.

```sh
helm lint fleet/dev --set-json 'releases=[]'
python3 fleet/tests/check.py
```

To evaluate the actual release before merging, use a trusted clean Hello World checkout at the approved commit. Save the installer inputs above, with the real targets, as `child.yaml` outside the checkout. Run the following with kubectl and the additional `cel-python` package. The scripts render locally and do not contact a cluster.

```sh
python3 fleet/tests/admission.py
python3 fleet/tests/release.py ../hello-world ../child.yaml --repository-id "$VERIFIED_REPOSITORY_ID"
```

The release check compares revision, identity, manifest count, replica count, namespace, service selector and admission expressions. It also checks that mismatched identities, injected volumes, Secret references, unexpected images and public Services fail. The Kubernetes API server makes the final admission decision. Check policy type warnings, exercise a denied request with server-side dry run and verify readiness before allowing traffic.

### Promote the fixture to staging

1. Save the reviewed development values outside the working tree as a record of the source digest. In the workload repository, update only the staging overlay to one replica and the same full image reference. Review and merge that change. The overlay commit can differ from the development commit.
2. In [values-staging.yaml](dev/values-staging.yaml), keep `releaseEnvironment: staging` and `controllerRevision: ""`. Add the release with `environment: staging`, the same GitHub repository ID and digest, and the new full overlay commit SHA. Confirm staging node pull access independently. A development change never promotes an image to staging.
3. Check the trusted checkout at that commit against the actual staging handoff. After the separate staging release merges, run the live check with the staging context.

```sh
python3 fleet/tests/release.py ../hello-world ../staging-child.yaml \
  --repository-id "$VERIFIED_REPOSITORY_ID" --promoted-from ../approved-development.yaml
bash fleet/tests/live.sh "$STAGING_CONTEXT" "$STAGING_PLATFORM_PROJECT" staging
```

Use `--promoted-from` to compare with the source snapshot at promotion time. Later development releases or rollbacks do not change the staging pin.

With the intended development context selected explicitly, an operator can check the private application.

```sh
kubectl --context "$DEV_CONTEXT" -n argocd get application orders-hello-world
kubectl --context "$DEV_CONTEXT" -n orders rollout status deployment/hello-world
kubectl --context "$DEV_CONTEXT" -n orders port-forward service/hello-world 8080:80
```

From another terminal, verify `curl -fsS http://127.0.0.1:8080/` returns `Hello, World!` and `curl -fsS http://127.0.0.1:8080/healthz` returns `Healthy`. Compare the observed image ID with the approved artifact in addition to the response.

The [live check](tests/live.sh) also compares the approved revision, registry digest, pod identity and admission policy against the development cluster. Run `bash fleet/tests/live.sh "$DEV_CONTEXT" "$DEV_PLATFORM_PROJECT"` from this checkout with kubectl, Python 3, PyYAML, jq and curl installed. It tries one server-side dry run with a rejected image and uses a temporary loopback port for both HTTP checks. Audit direct Google IAM grants separately.

## Removal and limits

The installer and child root must leave pruning disabled. A change removing a declaration retains old resources, including an earlier group binding. Revoke grants explicitly on removal and verify effective access. For a group transfer, change the subject in place. For rollback restore the previous approved release revision and digest together.

This chart does not install a public gateway, service mesh, database or custom telemetry backend. The domain baseline permits only infrastructure egress. The separate development Collector adds a narrow OTLP exception. Keep additional write grants out of application namespaces.

## Private traffic tests

The [standalone Envoy test](https://github.com/platform-factory/edge-config/tree/main/fleet/private) forwarded authenticated requests to the private Orders service. The [Istio test](mesh/) used a separate namespace and a copy of the Hello World image to check service identity and strict mutual TLS. Neither test enables a public endpoint or adds a mesh to the domain baseline.

## Independent controller pins

For a reviewed environment root, replace the legacy pin with the following shape. Both revision strings must be replaced with reviewed platform-config commits. The root itself must be pinned separately. Existing roots follow main until migrated with the guarded procedure in platform-management/docs/controller-migration.md.

```yaml
controllerRevision: ""
controllers:
  environment: staging
  observabilityRevision: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  secretsRevision: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
```

The platform controllers render in wave 0 before dependent applications in wave 1. The nested sealing chart grants access only in its own and approved domain namespaces. Even an empty list permits controller initialization. A reviewed child Application health customization must check revision, sync and readiness. Removal retains existing objects, so retirement includes an explicit inventory and withdrawal of any residual permissions. Protected telemetry is separately configured in [the Collector guide](observability/#protected-telemetry).

## Optional controllers

The development pilot includes separate installation and test guides for [OpenTelemetry](observability/) and [Sealed Secrets](secrets/). The pilot pins the platform controller sources in `controllerRevision`. Once the Orders namespace is ready, the legacy path installs both controllers before workload wave 1. Hello World selection only controls its paired diagnostic network exception. These are administrative changes. Review the entire pinned revision. Paired NetworkPolicies allow only Hello World pods in Orders to send metrics, logs and traces to the private Collector on TCP 4317 and 4318. The Collector reports diagnostic counts. It has no external exporter in this configuration. The workload still cannot mount Secrets or read them through environment references. Setting the revision to an empty string before initial installation omits both controllers. Existing resources are retained when a declaration is removed.

## Container workloads

Each approved domain can contain multiple independently pinned repositories. Use one unique workload name and numeric repository ID per release. The workload name also names its Kubernetes service account and image repository. The chart rejects conflicting Application names and reused repository IDs. Environment and profile default to `development` and `http` for the original fixture.

| Profile | Allowed namespaced resources | Sync outside production |
|---|---|---|
| `http` | Deployment and matching private ClusterIP Service | Automatic after release approval |
| `worker` | Deployment | Automatic after release approval |
| `job` | Job | Manual to prevent accidental repeat execution |
| `cronjob` | CronJob | Automatic after release approval |

The [offline workload review](containers/) checks one rendered bundle against trusted registration inputs. Run it before approving a revision. The [GKE dry runs](https://github.com/platform-factory/platform-config/pull/64) checked admission for the additional profiles using the [isolated procedure](tests/profile-access.md). They stopped at admission. In a [separate scheduling test](https://github.com/platform-factory/platform-factory/blob/main/docs/build-log/development-pilot.md#scheduled-execution), an operator ran a CronJob in a temporary namespace. The generated Job ran a command in the approved Hello World image and completed. This leaves application-specific retries and recovery to test.

Batch policies require the approved image, identity, single completion, a bounded deadline, no credential mounts and no overlapping scheduled runs. Only the Kubernetes controller identities listed in [the batch policy](dev/templates/_batch.tpl) can create Jobs for a scheduled workload. Verify the controller identity and a scheduled run in the target cluster before relying on this feature. A completed Job has an immutable pod template. Review cleanup and reruns separately. Removing its release never deletes it automatically.

AppProjects restrict source, destination and resource kinds. The admission policies scope identities to permitted objects in the domain. Workloads sharing a namespace still depend on trusted review of each pinned repository revision and the shared Argo CD controller. These checks do not establish hostile-tenant isolation.

## Enterprise comparison

The [protected fleet reader](enforcement/README.md) provides an isolated comparison, release checks and child admission trial. It has no active signer or hosted enforcement privileges. Keep the pinned preview selections and required chart check during migration. Only the trusted deployment path may choose the installed package, observed evidence and signing keys.
