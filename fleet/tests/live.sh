#!/usr/bin/env bash
# Run from a trusted platform-config checkout. Needs kubectl, jq, curl, Python 3 and PyYAML.
# The single-quoted verification predicates use jq variables bound by verify.
# shellcheck disable=SC2016
set -euo pipefail
fail() { echo "$*" >&2; exit 1; }
[[ ( $# == 2 || $# == 3 ) && -n $1 ]] || fail "Usage: $0 CONTEXT PLATFORM_PROJECT_ID [ENVIRONMENT, or development]"
environment=${3:-development}
file=values-$environment.yaml
# The folder, such as dev, and whether the environment is marked as production.
read -r overlay production < <("${PYTHON:-python3}" -c 'import json,sys,yaml
settings = yaml.safe_load(open(sys.argv[1]))["environments"].get(sys.argv[2])
if settings:
    print(settings["folder"], json.dumps(settings["production"]))' \
  "$(dirname "$0")/../dev/values.yaml" "$environment") || fail "$environment is not in environments, or Python has no PyYAML"
[[ $2 =~ ^[a-z][a-z0-9-]+-${overlay}-platform$ ]] || fail "Unexpected platform project"
k=(kubectl --context="$1")
project=$2
orders=${project%-platform}-orders
cluster=gke_${project}_us-central1_${overlay}-primary
[[ $("${k[@]}" config view --minify -o 'jsonpath={.contexts[0].context.cluster}') == "$cluster" ]] ||
  fail "Expected kubeconfig cluster $cluster"

registry=$("${PYTHON:-python3}" -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1]))["workloadRegistry"])' \
  "$(dirname "$0")/../dev/values.yaml")
entry=$(curl -q -fsS --max-time 15 https://raw.githubusercontent.com/platform-factory/platform-apps/main/orders/hello-world.yaml) ||
  fail "Could not read Hello World's file in platform-apps"
release=$("${PYTHON:-python3}" -c 'import json,sys,yaml
registry, environment, fleet = sys.argv[1:]
service = yaml.safe_load(sys.stdin)
stages = yaml.safe_load(open(fleet))["paths"].get(service["pathVersion"], [])
if environment not in stages or service["state"] != "active" or "hello-world" not in service["workloads"]:
    sys.exit("platform-apps does not place Hello World here")
print(json.dumps({"image": registry + "/hello-world", "revision": "main", "repositoryId": service["repositoryId"]}))' \
  "$registry" "$environment" "$(dirname "$0")/../dev/values.yaml" <<<"$entry") || fail "Invalid Hello World file"

verify() {
  local namespace=$1 predicate=$2
  shift 2
  "${k[@]}" -n "$namespace" get "$@" -o json --request-timeout=20s |
    jq -e --argjson r "$release" --arg project "$project" --arg orders "$orders" \
      --arg environment "$environment" --arg overlay "$overlay" --arg file "$file" \
      --arg image "${image:-}" "$predicate" >/dev/null || fail "Verification failed for $namespace $*"
}
healthy='.status.sync.status == "Synced" and .status.health.status == "Healthy" and
  .spec.destination.server == "https://kubernetes.default.svc"'
verify argocd "$healthy"' and .spec.destination.namespace == "argocd" and
  .spec.source.repoURL == "https://github.com/platform-factory/platform-config.git" and
  .spec.source.path == "fleet/dev" and (.spec.source.targetRevision | test("^[a-f0-9]{40}$")) and
  ((.spec.source.helm.valueFiles // []) == (if $environment == "development" then [] else [$file] end)) and
  (.spec.source.helm.valuesObject | .platformProjectId == $project and .environment == $environment
    and any(.approvedDomains[]; .name == "orders" and .projectId == $orders and .ready == true))' \
  applications.argoproj.io/workload-root
verify argocd "$healthy"' and .spec.destination.namespace == "orders" and
  .spec.source.repoURL == "https://github.com/platform-factory/hello-world" and
  .spec.source.path == ("k8s/" + $overlay + "/hello-world") and .spec.source.targetRevision == $r.revision and
  (.status.sync.revision | test("^[a-f0-9]{40}$")) and .spec.syncPolicy.automated.selfHeal == true and
  .metadata.annotations["platform.thecloudgeek.io/image"] == $r.image and
  .metadata.annotations["platform.thecloudgeek.io/repository-id"] == $r.repositoryId and
  .metadata.annotations["argocd.argoproj.io/skip-reconcile"] == null' \
  applications.argoproj.io/orders-hello-world
verify argocd "$healthy" applications.argoproj.io/service-orders-hello-world

# Hello World's repository names the release. Read it at the commit Argo CD deployed.
commit=$("${k[@]}" -n argocd get applications.argoproj.io/orders-hello-world \
  -o 'jsonpath={.status.sync.revision}' --request-timeout=20s)
folder_url="https://raw.githubusercontent.com/platform-factory/hello-world/$commit/k8s/$overlay/hello-world"
# The last line of the answer is the HTTP status.
answer=$(curl -q -sS --max-time 15 -w '\n%{http_code}' "$folder_url/values.yaml") ||
  fail "Could not download the release at $commit"
case ${answer##*$'\n'} in
  200)
    image=$("${PYTHON:-python3}" -c 'import sys,yaml
i = yaml.safe_load(sys.stdin)["workload"]["image"]
print(i["repository"] + ":" + i["tag"])' <<<"${answer%$'\n'*}") || fail "Could not read the release at $commit"
    ;;
  *) fail "Could not download the release at $commit, got HTTP ${answer##*$'\n'}" ;;
esac
[[ $image == "$(jq -r .image <<<"$release")":* ]] || fail "Unexpected image repository $image"

verify orders '.metadata.annotations["platform.thecloudgeek.io/domain-project"] == $orders and
  .metadata.labels["platform.thecloudgeek.io/environment"] == $environment and
  .metadata.annotations["platform.thecloudgeek.io/platform-project"] == $project' namespace/orders
# Direct Google IAM grants must be audited independently.
verify orders '.automountServiceAccountToken == false and
  .metadata.annotations["iam.gke.io/gcp-service-account"] == null and
  .metadata.annotations["platform.thecloudgeek.io/workload-pool"] == ($project + ".svc.id.goog")' \
  serviceaccount/hello-world
verify orders '.spec.type == "ClusterIP" and .spec.clusterIP and .spec.clusterIP != "None" and
  (.spec.externalIPs | length) == 0 and .spec.selector["app.kubernetes.io/name"] == "hello-world" and
  (.metadata.annotations["argocd.argoproj.io/tracking-id"] | startswith("orders-hello-world:"))' \
  service/hello-world
verify orders '.status.availableReplicas == 1 and .spec.replicas == 1 and
  .spec.template.spec.containers[0].image == $image and
  (.metadata.annotations["argocd.argoproj.io/tracking-id"] | startswith("orders-hello-world:"))' deployment/hello-world
verify orders '[.items[] | select(.metadata.deletionTimestamp == null)] | length == 1 and
  (.[0] | .status.phase == "Running" and .spec.serviceAccountName == "hello-world" and
    .spec.automountServiceAccountToken == false and .spec.containers[0].image == $image and
    (.status.containerStatuses[0] | .ready == true and .state.running != null and
      (.imageID | startswith($r.image + "@sha256:"))))' pods -l app.kubernetes.io/name=hello-world
for resource in deployments services jobs cronjobs; do
  verify orders '.status.observedGeneration != null and .status.observedGeneration == .metadata.generation and
    (.status.typeChecking.expressionWarnings | length) == 0' \
    "validatingadmissionpolicy/$resource.orders.platform.thecloudgeek.io"
done

if denial=$("${k[@]}" -n orders patch deployment/hello-world --type=json --dry-run=server --request-timeout=20s \
  -p '[{"op":"replace","path":"/spec/template/spec/containers/0/image","value":"registry.invalid/denied:probe"}]' 2>&1); then
  fail "Unexpected image passed admission"
fi
[[ $denial == *deployments.orders.platform.thecloudgeek.io*"approved image release tag"* ]] ||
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

if [[ $production == true ]]; then
  domain=$("${k[@]}" -n argocd get applications.argoproj.io/workload-root \
    -o 'jsonpath={.spec.source.helm.valuesObject.publicRoutes.domain}' --request-timeout=20s)
  [[ -n $domain ]] || fail "Production has no public domain"
  host=hello-world.$domain
  # A signed-out visitor must be sent to the sign-in page, not to the service.
  visitor=$(curl -q -sS --max-time 15 -o /dev/null -w '%{http_code} %{redirect_url}' "https://$host/") ||
    fail "Public address did not answer"
  [[ $visitor =~ ^302\ https://[a-z0-9-]+\.cloudflareaccess\.com/ ]] ||
    fail "Expected a redirect to the sign-in page, got $visitor"
  address=$("${k[@]}" -n edge get gateway external -o 'jsonpath={.status.addresses[0].value}' --request-timeout=20s)
  [[ -n $address ]] || fail "The gateway has no address"
  direct() { curl -q -sS --max-time 15 --resolve "$host:443:$address" "$@"; }
  # Without the certificate the gateway completes the handshake, then hangs up with no HTTP answer.
  refused=$(direct -o /dev/null -w '%{http_code} %{time_appconnect}' "https://$host/" 2>/dev/null) || true
  [[ $refused == "000 "* && $refused != "000 0.000000" ]] ||
    fail "Expected the gateway to refuse a direct call without a certificate, got $refused"
  if [[ -n ${EDGE_CLIENT_CERT:-} && -n ${EDGE_CLIENT_KEY:-} ]]; then
    certificate=(--cert "$EDGE_CLIENT_CERT" --key "$EDGE_CLIENT_KEY")
    [[ $(direct -f "${certificate[@]}" "https://$host/") == 'Hello, World!' ]] ||
      fail "Unexpected answer from the service through the gateway"
    # The firewall refuses this SQL injection test. A 200 means it is not attached.
    blocked=$(direct "${certificate[@]}" -o /dev/null -w '%{http_code}' \
      "https://$host/?id=1%27%20OR%20%271%27=%271") || fail "Firewall check did not answer"
    [[ $blocked == 403 ]] || fail "Expected the web firewall to refuse the request, got $blocked"
  else
    echo "Skipped the service and firewall checks. Set EDGE_CLIENT_CERT and EDGE_CLIENT_KEY to run them."
  fi
  echo "Verified https://$host"
fi
echo "Verified orders/hello-world $image from $commit. Check direct cloud IAM separately."
