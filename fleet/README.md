# Development workload cluster

The management installer points the child Argo CD root at [fleet/dev](dev/) in this repository. The chart rejects a pinned release until management supplies the corresponding approved domain. With no domain and an empty release list it renders nothing. The existing `apps/` directory belongs to the earlier single-cluster build. Keep it off the child and management roots.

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

Leave `releases` out of the installer. Local Argo CD reads that list from [values.yaml](dev/values.yaml) so a workload promotion is independent of management.

Each approved domain gets a namespace, restricted Pod Security, quotas, ingress and egress denial, and narrow DNS and GKE metadata egress. There is no ingress, public listener or database access by default. A domain without a release rejects Deployments and Services. Kubernetes 1.31 or later with [validating admission policies](https://kubernetes.io/docs/reference/access-authn-authz/validating-admission-policy/) and enforced NetworkPolicy is required.

Adding a verified `groupEmail` on a domain binds only an observation role in that namespace. Omitting it creates no human role or binding on an empty cluster. Management must configure group discovery and independent domain-project permissions. The Role grants no writes, Secret reads, exec or port forwarding. The platform operator performs the private smoke check.

## Release one workload

The first trial permits one HTTP workload, `platform-factory/hello-world` in `orders`. The [AppProject](dev/templates/releases.yaml) accepts only its repository, local namespace, Deployments and Services. The policy checks the workload identity, image digest, container count and private Service. The controller receives a pinned Git revision. The rendered workload needs a matching digest in its own `k8s/dev` overlay, with the replica count changed from zero to one.

In a release PR, edit only `releases` in [values.yaml](dev/values.yaml). Obtain the numeric GitHub ID from the verified registration binding and compare it with the current repository. Example values below are illustrative.

```yaml
releases:
  - domain: orders
    name: hello-world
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
python3 fleet/tests/release.py ../hello-world ../child.yaml --repository-id "$VERIFIED_REPOSITORY_ID"
```

The release check compares revision, identity, manifest count, replica count, namespace, service selector and admission expressions. It also checks that mismatched identities, injected volumes, unexpected images and public Services fail. The Kubernetes API server makes the final admission decision. Check policy type warnings, exercise a denied request with server-side dry run and verify readiness before allowing traffic.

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

This pilot targets one private HTTP app. It does not configure a public gateway, service mesh, managed database or custom telemetry backend. NetworkPolicy permits infrastructure access only. Expand it deliberately alongside those features. The admission rules specifically govern Deployments and Services. Keep unrelated workload kinds outside the tenant AppProject and avoid additional write grants in that namespace.

## Optional controllers

The development pilot includes separate installation and test guides for [OpenTelemetry](observability/) and [Sealed Secrets](secrets/). The pilot pins the platform controller sources in `controllerRevision`. After the private workload is healthy, local Argo CD installs both controllers. These are administrative changes. Review the entire pinned revision. The collector accepts no application traffic by default. Setting the revision to an empty string before initial installation omits both controllers. Existing resources are retained when a declaration is removed. Use synthetic telemetry and disposable test values until a destination and recovery process are in place.

## Container workloads

The [offline workload review](containers/) checks HTTP services, workers, Jobs and CronJobs against a trusted namespace, service account and approved digest. Its small development defaults apply to this check. The live release chart remains limited to Hello World.
