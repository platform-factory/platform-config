#!/usr/bin/env bash
# Run from a trusted platform-config checkout with an explicitly selected development context.
set -euo pipefail
fail() { echo "$*" >&2; exit 1; }
[[ $# == 4 ]] || fail "Usage: $0 CONTEXT PROJECT RENDERED_DIR install|verify|cleanup|retire-crds"
ctx=$1
project=$2
dir=$3
phase=$4
testns=pf-mesh-test
control=pf-mesh-control
owner=mesh-proof.platform-factory.dev/owner
role=istiod-clusterrole-pfmesh-pf-mesh-control
k=(kubectl --context="$ctx")
[[ -n $ctx && $project =~ ^[a-z][a-z0-9-]+-dev-platform$ ]] || fail "Expected a development project"
[[ $("${k[@]}" config view --minify -o 'jsonpath={.contexts[0].context.cluster}') == "gke_${project}_us-central1_dev-primary" ]] ||
  fail "Wrong development cluster"
"${k[@]}" config view --minify -o 'jsonpath={.clusters[0].cluster.server}' |
  grep -Eq '^https://[a-z0-9.-]+[.]gke[.]goog(:443)?/?$' || fail "Expected the GKE DNS endpoint"
"${k[@]}" version -o json | jq -e '.serverVersion.gitVersion|test("^v1[.]36[.]")' >/dev/null ||
  fail "Expected the checked GKE 1.36 minor"
here=$(cd "$(dirname "$0")" && pwd)
python=${PYTHON:-python3}
for stage in namespaces crds policy control pods; do
  [[ -s "$dir/$stage.yaml" ]] || fail "Render a fresh mesh before use"
done
owned() {
  "${k[@]}" get "$1" "$2" -o json |
    jq -e --arg key "$owner" '.metadata.labels[$key]=="pfmesh"' >/dev/null ||
    fail "Unrelated or absent $1/$2"
}
absent() {
  local found
  found=$("${k[@]}" get "$1" "$2" --ignore-not-found -o name)
  [[ -z "$found" ]] || fail "Refusing to replace $found"
}
match_image() {
  local approved
  approved=$(cd "$here" && "$python" -B -c 'from render import release; print(release())')
  [[ $("${k[@]}" -n orders get deployment hello-world -o 'jsonpath={.spec.template.spec.containers[?(@.name=="api")].image}') == "$approved" ]] ||
    fail "Live Orders deployment differs from the approved development image"
  "$python" -B - "$dir/pods.yaml" "$approved" <<'PY'
import sys,yaml
server, = [o for o in yaml.safe_load_all(open(sys.argv[1])) if o["metadata"]["name"]=="hello-world"]
test, = [c for c in server["spec"]["containers"] if c["name"]=="test"]
if test["image"] != sys.argv[2]:
    raise SystemExit("Wrong rendered Hello World digest")
PY
}
case "$phase" in
  install)
    match_image
    absent namespace "$control"
    absent namespace "$testns"
    absent clusterrole "$role"
    absent clusterrolebinding "$role"
    "${k[@]}" get crd -o json | jq -e 'all(.items[]; .spec.group | endswith(".istio.io") | not)' >/dev/null ||
      fail "An Istio installation already exists"
    "${k[@]}" create -f "$dir/crds.yaml"
    "${k[@]}" wait --for=condition=Established --timeout=90s -f "$dir/crds.yaml"
    "${k[@]}" create -f "$dir/namespaces.yaml"
    "${k[@]}" create -f "$dir/policy.yaml"
    "${k[@]}" create -f "$dir/control.yaml"
    "${k[@]}" -n "$control" rollout status deployment/istiod-pfmesh --timeout=240s
    "${k[@]}" -n "$testns" wait --for=create configmap/istio-ca-root-cert --timeout=120s
    "${k[@]}" create -f "$dir/pods.yaml"
    "${k[@]}" wait --for=condition=Ready --timeout=240s -f "$dir/pods.yaml"
    exec bash "$here/live.sh" "$ctx" "$project" "$dir" verify
    ;;
  verify)
    match_image
    owned namespace "$testns"
    "${k[@]}" -n "$testns" get peerauthentications.security.istio.io require-mtls -o json |
      jq -e '.spec.mtls.mode=="STRICT" and (.spec.selector == null)' >/dev/null
    "${k[@]}" -n "$testns" get pods -o json | jq -e '
      (.items|length)==4 and all(.items[];
      ([.status.conditions[]|select(.type=="Ready")|.status]==["True"]) and
      (if .metadata.name=="plaintext" then
        (.spec.serviceAccountName=="allowed" and [.spec.containers[].name]==["test"])
      else ([.spec.containers[].name]|sort)==["istio-proxy","test"] end))' >/dev/null
    for name in allowed denied plaintext; do
      "${k[@]}" -n "$testns" exec -i "$name" -c test -- python3 -IBu - "$name" < "$here/request.py"
    done
    ;;
  cleanup)
    owned namespace "$testns"
    owned namespace "$control"
    owned clusterrolebinding "$role"
    owned clusterrole "$role"
    for ns in "$testns" "$control"; do
      "${k[@]}" -n "$ns" get pods -o json | jq -e --arg ns "$ns" '
      all(.items[]; if $ns=="pf-mesh-control" then (.metadata.name|startswith("istiod-pfmesh-"))
      else (.metadata.name|test("^(allowed|denied|plaintext|hello-world)$")) end)' >/dev/null ||
        fail "Unexpected workloads in $ns"
    done
    "${k[@]}" delete namespace "$testns" --timeout=120s
    "${k[@]}" delete namespace "$control" --timeout=120s
    "${k[@]}" delete clusterrolebinding "$role"
    "${k[@]}" delete clusterrole "$role"
    ;;
  retire-crds)
    absent namespace "$testns"
    absent namespace "$control"
    crds=$("$python" -B -c 'import sys,yaml
for obj in yaml.safe_load_all(open(sys.argv[1])):
    if obj["kind"] != "CustomResourceDefinition" or not obj["spec"]["group"].endswith(".istio.io"):
        raise SystemExit("Unexpected CRD")
    print(obj["metadata"]["name"])' "$dir/crds.yaml")
    for crd in $crds; do
      owned crd "$crd"
      "${k[@]}" get "$crd" -A -o json | jq -e '.items|length==0' >/dev/null || fail "In-use $crd"
    done
    for crd in $crds; do "${k[@]}" delete crd "$crd" --timeout=90s; done
    ;;
  *) fail "Unknown action" ;;
esac
