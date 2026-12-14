#!/usr/bin/env bash
# Test locally. Publish no ports, grant no credentials and contact no paging service.
set -euo pipefail
cd "$(dirname "$0")"
sock=${DOCKER_HOST:-$(docker context inspect --format '{{.Endpoints.docker.Host}}')}
[[ "$sock" == unix:///* && -S "${sock#unix://}" ]]
unset DOCKER_CONTEXT
export DOCKER_HOST="$sock"
prom=prom/prometheus@sha256:63805ebb8d2b3920190daf1cb14a60871b16fd38bed42b857a3182bc621f4996
am=prom/alertmanager@sha256:27c475db5fb156cab31d5c18a4251ac7ed567746a2483ff264516437a39b15ba
client=python@sha256:b47659d21a60135f52f162f9a9234784dcef99bdbaf6cd57c8486bfd0eddb29d
for image in "$prom" "$am" "$client"; do
  docker image inspect "$image" >/dev/null 2>&1 || docker pull "$image"
done
common=(--cap-drop ALL --security-opt no-new-privileges --read-only --tmpfs /tmp:rw,nosuid,nodev,size=64m,mode=1777 --mount "type=bind,src=$PWD,dst=/cases,readonly" -w /cases)
docker run --rm --network none "${common[@]}" --entrypoint /bin/promtool "$prom" test rules test.yml
docker run --rm --network none "${common[@]}" --entrypoint /bin/amtool "$am" check-config routes.yml
router=
network=$(docker network create --internal "pf-alert-$(openssl rand -hex 8)")
cleanup() {
  if [[ -n $router ]]; then docker stop -t 2 "$router" >/dev/null; fi
  docker network rm "$network" >/dev/null
}
trap cleanup EXIT
router=$(docker run --rm -d --network "$network" --network-alias router "${common[@]}" \
  --tmpfs /store:rw,nosuid,nodev,size=16m,mode=1777 "$am" --config.file=/cases/routes.yml \
  --storage.path=/store --cluster.listen-address=)
for attempt in {1..30}; do
  if docker exec "$router" /bin/amtool --alertmanager.url=http://localhost:9093 alert query >/dev/null 2>&1; then
    break
  fi
  if [[ $attempt == 30 ]]; then docker logs "$router"; exit 1; fi
  sleep 1
done
docker run --rm --network "$network" --network-alias probe "${common[@]}" \
  --user 65534:65534 "$client" python3 -I -B probe.py
