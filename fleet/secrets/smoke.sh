#!/usr/bin/env bash
# Never takes plaintext, a certificate, or a key as input.
set -euo pipefail
umask 077
tmp=$(mktemp -d /tmp/pf-kubeseal.XXXXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
trap 'exit 1' HUP INT TERM
cd "$tmp"

case "$#" in
  0)
    # A throwaway, offline test. Never fetch a cluster key for recovery tests.
    export KUBECONFIG=/dev/null
    openssl req -newkey rsa:2048 -nodes -x509 -days 1 -subj /CN=temporary-test \
      -keyout test.key -out public.pem 2>openssl.log
    ;;
  1)
    context=${1:?Explicit development workload context required}
    kubectl --context "$context" get namespace orders -o json |
      jq -e '.metadata.labels["platform.thecloudgeek.io/environment"] == "development"
             and .metadata.labels["platform.thecloudgeek.io/domain"] == "orders"' >/dev/null
    controller=(--context "$context" --controller-namespace platform-sealed-secrets
                --controller-name dev-sealed-secrets --request-timeout 30s)
    kubeseal "${controller[@]}" --fetch-cert > public.pem
    ;;
  *) echo 'Usage: bash smoke.sh [DEV_CONTEXT]' >&2; exit 2 ;;
esac

openssl rand -hex 24 > sample
KUBECONFIG=/dev/null kubectl -n orders create secret generic orders-sealing-check \
  --dry-run=client --from-file=sample=sample -o json |
  kubeseal --cert public.pem --scope strict -o json > sealed.json
jq -e '.kind == "SealedSecret" and .metadata.namespace == "orders"
       and .metadata.name == "orders-sealing-check"
       and (.spec.encryptedData.sample | length > 0)' sealed.json >/dev/null

if [[ $# == 1 ]]; then
  kubeseal "${controller[@]}" --validate < sealed.json
  echo 'The development controller verified the Orders sample. Nothing was applied.'
else
  recover() {
    kubeseal --recovery-unseal --recovery-private-key test.key -o json
  }
  recover < sealed.json | jq -er '.data.sample' | openssl base64 -d > recovered
  cmp -s sample recovered
  # Changing either part of the strict binding must invalidate the ciphertext.
  for field in name namespace; do
    jq --arg field "$field" '.metadata[$field] = "elsewhere"
      | .spec.template.metadata[$field] = "elsewhere"' sealed.json > moved.json
    if recover < moved.json >/dev/null 2>&1; then
      echo "Unexpectedly decrypted after changing $field" >&2
      exit 1
    fi
  done
  echo 'Offline round-trip passed. Changed names and namespaces were rejected.'
fi
