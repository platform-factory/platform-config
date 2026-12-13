# Private service identity test

This development-only experiment uses a second copy of the approved Hello World
image behind a ClusterIP. It checks three calls to `GET /`. Orders receives no
traffic or configuration changes. Cluster setup needs an authorised operator.

| Client | Kubernetes identity in `pf-mesh-test` | Expected result |
| --- | --- | --- |
| `allowed` | `allowed` with a proxy | HTTP 200 and exactly `Hello, World!` |
| `denied` | `denied` with a proxy | HTTP 403 from Envoy RBAC |
| `plaintext` | `allowed` without a proxy | TCP connects, then closes without any HTTP response |

The [policy](fixture.yaml) requires strict mTLS in `pf-mesh-test`. It allows only
`cluster.local/ns/pf-mesh-test/sa/allowed` to call the server's root path on
port 8080. A DNS error, refused TCP connection, timeout or ordinary HTTP error
cannot pass the plaintext check.

## Scope and prerequisites

[Istio 1.31](https://istio.io/latest/docs/releases/supported-releases/) supports
Kubernetes 1.36 and Gateway API 1.6.0. This trial pins
[1.31.5](https://github.com/istio/istio/releases/tag/1.31.5), Helm 3 chart
rendering and image digests. Use a GKE Standard development cluster with the
DNS endpoint, Dataplane V2, working DNS and image pull access. No istio-cni,
gateway or external address is installed. Gateway API reconciliation is disabled.
Leave kgateway and the existing Gateway API CRDs in place.

- The renderer runs [manual sidecar injection](https://istio.io/latest/docs/setup/additional-setup/sidecar-injection/)
  locally for exactly three pods. No admission webhooks or injection labels
  are installed. The injected `istio-init` containers need root with
  `NET_ADMIN` and `NET_RAW` to set up their own pod networking. Do not weaken
  admission policy in another namespace to enable this test.
- One revisioned istiod runs in `pf-mesh-control`. Its namespace watches
  and [discovery selectors](https://istio.io/latest/docs/ops/configuration/mesh/configuration-scoping/)
  are restricted. It needs namespace-local Secret access for credentials, plus
  cluster discovery reads and token and subject access reviews. Istiod watches
  Gateway objects only in `pf-mesh-test` with get, list and watch. It cannot write
  cluster-wide webhooks or manage Gateway API resources. Neither temporary
  namespace should accept other workloads.
- The installer creates 15 Istio CRDs. It refuses an existing Istio installation
  and uses create-only operations. It makes no changes to existing CRDs. The
  controller and test resources remain until cleanup. The test pods expire
  after one hour.

## Render and check locally

Run from `platform-config` on macOS arm64 or Linux amd64 with Python 3.10+,
PyYAML, Helm 3, curl and tar. Set `HELM` or `PYTHON` for explicit binaries.
Only the fetch step needs network access. Use a new private directory and keep
the same rendered files through cleanup.

```bash
work=$(mktemp -d)
bash fleet/mesh/fetch.sh "$work"
dist="$work/istio-1.31.5"
out="$work/rendered"
"${PYTHON:-python3}" -B fleet/mesh/render.py "$dist" "$out"
"${PYTHON:-python3}" -B fleet/mesh/check.py "$dist" "$out"
```

The local check rerenders the files, checks namespace and RBAC boundaries, tests
positive and negative HTTP handling and runs `istioctl analyze --use-kube=false`.
Review all five files before any live operation.

## Run and remove

Use Bash, kubectl and jq. Set `DEV_CONTEXT` and `DEV_PROJECT` independently.
The installer checks the GKE DNS endpoint, cluster name, Kubernetes minor and
live Orders image against the approved development release. It creates the
temporary installation, waits for readiness and runs the probes.

```bash
bash fleet/mesh/live.sh "$DEV_CONTEXT" "$DEV_PROJECT" "$out" install
bash fleet/mesh/live.sh "$DEV_CONTEXT" "$DEV_PROJECT" "$out" verify
```

To inspect the workload identities without displaying private keys, check
the proxy certificate URI for each meshed pod.

```bash
for pod in hello-world allowed denied; do
  sa=$pod
  if [[ $pod == hello-world ]]; then sa=server; fi
  kubectl --context "$DEV_CONTEXT" -n pf-mesh-test exec "$pod" -c istio-proxy -- \
    pilot-agent request GET certs |
    jq -er --arg expected "spiffe://cluster.local/ns/pf-mesh-test/sa/$sa" \
      '[.certificates[].cert_chain[]?.subject_alt_names[]?.uri | select(.==$expected)] |
       if length>0 then .[0] else error("identity not found") end' || break
done
```

After reviewing results, inspect both namespaces for unrelated objects.
Cleanup deletes the two test namespaces and the dedicated cluster role and
binding. CRD retirement is a separate, destructive step. Run it only if all
15 definitions belong to this trial and no other operator needs them.

```bash
bash fleet/mesh/live.sh "$DEV_CONTEXT" "$DEV_PROJECT" "$out" cleanup
bash fleet/mesh/live.sh "$DEV_CONTEXT" "$DEV_PROJECT" "$out" retire-crds
```

A failed install can leave partial resources. Inspect the exact stage files and
live objects before removal. Never force deletion, reuse another installation's
CRDs or grant broader permissions to work around a failed check. This trial
does not establish policy coverage for other namespaces.
