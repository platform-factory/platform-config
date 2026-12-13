#!/usr/bin/env bash
# Run from a trusted platform-config checkout. Needs kubectl, jq, curl, Python 3 and PyYAML.
# The single-quoted verification predicates use jq variables bound by verify.
# shellcheck disable=SC2016
set -euo pipefail
fail() { echo "$*" >&2; exit 1; }
[[ $# == 2 && -n $1 && $2 =~ ^[a-z][a-z0-9-]+-dev-platform$ ]] ||
  fail "Usage: $0 DEV_CONTEXT PLATFORM_PROJECT_ID"
k=(kubectl --context="$1")
project=$2
orders=${project%-platform}-orders
cluster=gke_${project}_us-central1_dev-primary
[[ $("${k[@]}" config view --minify -o 'jsonpath={.contexts[0].context.cluster}') == "$cluster" ]] ||
  fail "Expected kubeconfig cluster $cluster"

values="$(dirname "$0")/../dev/values.yaml"
release=$("${PYTHON:-python3}" -c 'import json,sys,yaml
r, = yaml.safe_load(open(sys.argv[1]))["releases"]
print(json.dumps(r))' "$values")
jq -e '.approved == true and .domain == "orders" and .name == "hello-world" and
  .serviceAccountEmail == null and (.revision | test("^[a-f0-9]{40}$")) and
  (.image | test("@sha256:[a-f0-9]{64}$"))' <<<"$release" >/dev/null || fail "Invalid pilot release"

verify() {
  local namespace=$1 predicate=$2
  shift 2
  "${k[@]}" -n "$namespace" get "$@" -o json --request-timeout=20s |
    jq -e --argjson r "$release" --arg project "$project" --arg orders "$orders" \
      "$predicate" >/dev/null || fail "Verification failed for $namespace $*"
}
healthy='.status.sync.status == "Synced" and .status.health.status == "Healthy" and
  .spec.destination.server == "https://kubernetes.default.svc"'
verify argocd "$healthy"' and .spec.destination.namespace == "argocd" and
  .spec.source.repoURL == "https://github.com/platform-factory/platform-config.git" and
  .spec.source.path == "fleet/dev" and .spec.source.targetRevision == "main" and
  (.spec.source.helm.valuesObject | .platformProjectId == $project and .environment == "development"
    and any(.approvedDomains[]; .name == "orders" and .projectId == $orders and .ready == true))' \
  applications.argoproj.io/workload-root
verify argocd "$healthy"' and .spec.destination.namespace == "orders" and
  .spec.source.repoURL == "https://github.com/platform-factory/hello-world" and
  .spec.source.path == "k8s/dev" and .spec.source.targetRevision == $r.revision and
  .status.sync.revision == $r.revision and
  .metadata.annotations["platform.thecloudgeek.io/image"] == $r.image and
  .metadata.annotations["platform.thecloudgeek.io/repository-id"] == $r.repositoryId' \
  applications.argoproj.io/orders-hello-world
verify orders '.metadata.annotations["platform.thecloudgeek.io/domain-project"] == $orders and
  .metadata.annotations["platform.thecloudgeek.io/platform-project"] == $project' namespace/orders
# Direct Google IAM grants must be audited independently.
verify orders '.automountServiceAccountToken == false and
  .metadata.annotations["iam.gke.io/gcp-service-account"] == null and
  .metadata.annotations["platform.thecloudgeek.io/workload-pool"] == ($project + ".svc.id.goog")' \
  serviceaccount/hello-world
verify orders '.spec.type == "ClusterIP" and .spec.clusterIP and .spec.clusterIP != "None" and
  (.spec.externalIPs | length) == 0 and .spec.selector["app.kubernetes.io/name"] == "hello-world"' \
  service/hello-world
verify orders '.status.availableReplicas == 1 and .spec.replicas == 1 and
  .spec.template.spec.containers[0].image == $r.image' deployment/hello-world
verify orders '[.items[] | select(.metadata.deletionTimestamp == null)] | length == 1 and
  (.[0] | .status.phase == "Running" and .spec.serviceAccountName == "hello-world" and
    .spec.automountServiceAccountToken == false and .spec.containers[0].image == $r.image and
    (.status.containerStatuses[0] | .ready == true and .state.running != null and
      (.imageID | endswith($r.image | split("@")[1]))))' pods -l app.kubernetes.io/name=hello-world
for resource in deployments services; do
  verify orders '.status.observedGeneration != null and .status.observedGeneration == .metadata.generation and
    (.status.typeChecking.expressionWarnings | length) == 0' \
    "validatingadmissionpolicy/$resource.orders.platform.thecloudgeek.io"
done

if denial=$("${k[@]}" -n orders patch deployment/hello-world --type=json --dry-run=server --request-timeout=20s \
  -p '[{"op":"replace","path":"/spec/template/spec/containers/0/image","value":"registry.invalid/denied:probe"}]' 2>&1); then
  fail "Unexpected image passed admission"
fi
[[ $denial == *deployments.orders.platform.thecloudgeek.io*"approved image digest"* ]] ||
  fail "Expected image policy denial, got $denial"

log=$(mktemp)
"${k[@]}" -n orders port-forward --address=127.0.0.1 service/hello-world :80 >"$log" 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; rm -f "$log"' EXIT
trap 'exit 130' INT TERM HUP
for ((i=0; i<80; i++)); do
  port=$(sed -nE 's/^Forwarding from 127\.0\.0\.1:([0-9]+) .*/\1/p' "$log")
  [[ -n $port ]] && break
  kill -0 "$pid" 2>/dev/null || fail "$(cat "$log")"
  sleep 0.25
done
[[ -n $port ]] || fail "Port-forward timed out"
fetch() { curl -q --noproxy '*' -fsS --max-time 5 "http://127.0.0.1:$port$1"; }
[[ $(fetch /healthz) == Healthy && $(fetch /) == 'Hello, World!' ]] || fail "HTTP check failed"
jq -r '"Verified orders/hello-world \(.revision) \(.image). Check direct cloud IAM separately."' <<<"$release"
