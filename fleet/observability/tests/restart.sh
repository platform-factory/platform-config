#!/usr/bin/env bash
# A disposable local data path. No cloud, default Kubernetes context or customer data.
set -euo pipefail
cd "$(dirname "$0")"
src=${1:?Pass a clean trusted Hello World checkout}
sha=$(git -C "$src" rev-parse HEAD)
test -z "$(git -C "$src" status --porcelain --ignored -- Dockerfile .dockerignore src)"
id=pf-otel-$(openssl rand -hex 6)
img=grafana/otel-lgtm@sha256:6e5adca86c16a083ab3b0b64a2b023e0edf2ab4aafd2135482fabc2e0e443de2
tmp=$(mktemp -d)
label="pf.trial=$id"
backend= sender= volume= network=
cleanup() {
  if [[ -n $sender ]]; then docker rm -f "$sender" >/dev/null; fi
  if [[ -n $backend ]]; then docker rm -f "$backend" >/dev/null; fi
  if [[ -n $volume ]]; then docker volume rm "$volume" >/dev/null; fi
  if [[ -n $network ]]; then docker network rm "$network" >/dev/null; fi
  rm -rf "$tmp"
}
trap cleanup EXIT
sock=${DOCKER_HOST:-$(docker context inspect --format '{{.Endpoints.docker.Host}}')}
[[ "$sock" == unix:///* && -S "${sock#unix://}" ]]
unset DOCKER_CONTEXT
export DOCKER_HOST="$sock"
image=$(docker build --quiet "$src")
docker pull "$img" >/dev/null
network=$(docker network create --label "$label" "$id")
volume=$(docker volume create --label "$label")
backend=$(docker run -d --label "$label" --network "$id" --network-alias otel-collector.observability.svc.cluster.local \
  --memory=2400m --cpus=1.75 --security-opt no-new-privileges --mount "type=volume,src=$volume,dst=/data" \
  -p 127.0.0.1::3000 -p 127.0.0.1::3200 -e GF_ANALYTICS_REPORTING_ENABLED=false \
  -e GF_ANALYTICS_CHECK_FOR_UPDATES=false "$img")
port() { docker port "$1" "$2/tcp" | cut -d: -f2; }
ready() {
  local endpoint="http://127.0.0.1:$(port "$1" "$2")$3"
  for i in {1..60}; do
    if curl -q --noproxy '*' -fs --max-time 2 "$endpoint" >/dev/null; then return; fi
    sleep 2
  done
  echo "Startup timed out" >&2
  return 1
}
verify() {
  python3 -B persist.py --version "$sha" --grafana "$(port "$backend" 3000)" \
    --tempo "$(port "$backend" 3200)" --receipt "$tmp/request.json" "$@"
}
ready "$backend" 3000 /api/health
sender=$(docker run -d --label "$label" --network "$id" --read-only --cap-drop ALL \
  --security-opt no-new-privileges -p 127.0.0.1::8080 -e PF_TELEMETRY=enabled \
  -e OTEL_METRIC_EXPORT_INTERVAL=3000 \
  -e "OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=development,k8s.namespace.name=orders,service.version=$sha" "$image")
ready "$sender" 8080 /healthz
verify --http "$(port "$sender" 8080)"
docker stop --timeout 15 "$sender" >/dev/null
docker restart --timeout 45 "$backend" >/dev/null
ready "$backend" 3000 /api/health
verify
