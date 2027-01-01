#!/usr/bin/env bash
# Make, store, and restore the keys that open locked secrets. Needs kubectl, jq, and OpenSSL.
#
#   keys.sh make               Make a key pair in a new private folder. Touches no cluster.
#   keys.sh put CONTEXT FOLDER Put every key pair of the folder in the cluster. For a first start and for a restore.
#   keys.sh save CONTEXT       Copy every key pair of the cluster to a new private folder.
#
# A key pair is NAME.key, which is private, and NAME.crt, which is public. This script never prints a
# private key. The folder is in the system's temporary place. Store its files, and then delete it.
set -euo pipefail
umask 077
namespace=platform-sealed-secrets
label=sealedsecrets.bitnami.com/sealed-secrets-key
fail() { echo "$*" >&2; exit 1; }
usage() { sed -n '4,6s/^# *//p' "$0" >&2; exit 2; }

public() { openssl x509 -in "$1" -noout -pubkey; }
# A certificate that does not belong to the key would lock secrets that nothing can open.
check_pair() {
  [[ -f $1.key && -f $1.crt ]] || fail "Expected both $1.key and $1.crt"
  [[ $(openssl pkey -in "$1.key" -pubout) == "$(public "$1.crt")" ]] || fail "$1.key and $1.crt do not belong together"
}

case ${1:-} in
  make)
    [[ $# == 1 ]] || usage
    folder=$(mktemp -d)
    name=sealed-secrets-key-$(date -u +%Y%m%d%H%M%S)
    openssl req -x509 -newkey rsa:4096 -nodes -days 3650 -subj "/CN=$name" \
      -keyout "$folder/$name.key" -out "$folder/$name.crt" 2>/dev/null
    check_pair "$folder/$name"
    echo "$folder"
    ;;
  put)
    [[ $# == 3 ]] || usage
    k=(kubectl --context="$2" --request-timeout=30s)
    shopt -s nullglob
    keys=("$3"/*.key)
    [[ ${#keys[@]} -gt 0 ]] || fail "No .key file in $3"
    for key in "${keys[@]}"; do check_pair "${key%.key}"; done
    "${k[@]}" get namespace "$namespace" >/dev/null 2>&1 || "${k[@]}" create namespace "$namespace" >&2
    for key in "${keys[@]}"; do
      name=$(basename "$key" .key)
      there=$("${k[@]}" -n "$namespace" get secret "$name" --ignore-not-found -o json | jq -r '.data["tls.crt"] // empty' | openssl base64 -d -A)
      if [[ -n $there ]]; then
        [[ $there == "$(cat "$3/$name.crt")" ]] || fail "The cluster already has another key named $name"
        echo "$name is already in the cluster."
        continue
      fi
      # "create", because "apply" would write a second copy of the key into a note on the Secret.
      kubectl create secret tls "$name" --namespace "$namespace" --cert="$3/$name.crt" --key="$key" --dry-run=client -o json |
        jq --arg label "$label" '.metadata.labels[$label] = "active"' |
        "${k[@]}" create -f - >/dev/null
      echo "Put $name in the cluster."
    done
    # The controller reads the keys when it starts.
    "${k[@]}" -n "$namespace" delete pod -l app.kubernetes.io/name=sealed-secrets --ignore-not-found >/dev/null
    ;;
  save)
    [[ $# == 2 ]] || usage
    k=(kubectl --context="$2" --request-timeout=30s)
    names=$("${k[@]}" -n "$namespace" get secrets -l "$label=active" -o json | jq -r '.items[].metadata.name')
    [[ -n $names ]] || fail "The cluster has no keys"
    folder=$(mktemp -d)
    while read -r name; do
      "${k[@]}" -n "$namespace" get secret "$name" -o json > "$folder/$name.json"
      jq -r '.data["tls.key"]' "$folder/$name.json" | openssl base64 -d -A > "$folder/$name.key"
      jq -r '.data["tls.crt"]' "$folder/$name.json" | openssl base64 -d -A > "$folder/$name.crt"
      rm "$folder/$name.json"
      check_pair "$folder/$name"
    done <<<"$names"
    echo "$folder"
    ;;
  *) usage ;;
esac
