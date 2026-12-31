# Development OpenTelemetry gateway

For the collectors that read container logs and metrics on each machine, see [the collector and receiver guide](../tools/). This page covers the optional gateway for telemetry sent by applications.

This chart runs a single [OpenTelemetry Collector Core 0.167.0](https://github.com/open-telemetry/opentelemetry-collector-releases/blob/v0.167.0/distributions/otelcol/manifest.yaml) in the workload cluster. It receives pushed OTLP metrics, logs and traces. The chart starts disabled. The [fleet chart](../dev/) adds a private instance, from a pinned revision, only when [`controllers`](../README.md#independent-controller-pins) is set. No environment file here sets it. Skip manual installation when Argo CD manages it. Installing the chart without overrides creates no Kubernetes objects.

Enabling the chart creates a dedicated service account with no token mount, a ConfigMap, one small Deployment, a ClusterIP Service and a NetworkPolicy. The Collector requests 50m CPU and 96 MiB of memory and is limited to 250m and 192 MiB. The chart installs no ingress route, node agent, application instrumentation, long-term storage or dashboard. The [basic debug exporter](https://github.com/open-telemetry/opentelemetry-collector/blob/v0.167.0/exporter/debugexporter/README.md#basic-verbosity) reports counts and Collector metadata in its logs. Use synthetic data for the trial.

## Local checks

From the repository root, use Helm 3, Python 3.10+ and PyYAML. Set `HELM` to the binary path for the Python tests if needed. The Docker check also validates both [Collector configurations](https://opentelemetry.io/docs/collector/configuration/) using the pinned multi-architecture image. It sends a synthetic point, log and span to loopback and checks the counts and absence of the payload marker. The export configuration is validated offline with a synthetic header.

```sh
helm lint fleet/observability
python3 fleet/observability/tests/check.py
COLLECTOR_DOCKER=1 python3 fleet/observability/tests/check.py
```

## Private smoke test

Select the development workload cluster explicitly in `DEV_CONTEXT`. Use a dedicated `observability` namespace with NetworkPolicy enforcement and no other policies allowing traffic to this collector. By default the policy denies all pod ingress and egress. Platform operators can still use Kubernetes port forwarding.

```sh
helm upgrade --install otel fleet/observability --kube-context "$DEV_CONTEXT" \
  --namespace observability --create-namespace --set enabled=true --wait --timeout 5m
kubectl --context "$DEV_CONTEXT" -n observability port-forward \
  --address 127.0.0.1 service/otel-collector 14318:4318
```

In another terminal with the same `DEV_CONTEXT`, send three requests and examine the Collector summaries.

```sh
python3 fleet/observability/tests/smoke.py
kubectl --context "$DEV_CONTEXT" -n observability logs deployment/otel-collector --since=2m
```

Look for one data point, one log record and one span. The string `pf.synthetic.record` should be absent from the logs. This checks OTLP/HTTP receipt and processing. It does not exercise pod-to-pod policies, gRPC or backend delivery. Stop the port-forward with Ctrl+C.

For ongoing GitOps management, use a separate trusted Argo CD Application targeting `fleet/observability` at the approved platform-config revision with destination namespace `observability`, namespace creation enabled and the same explicit values. Choose one owner for this installation.

## Development sender

The [fleet chart](../dev/templates/controllers.yaml) sets `enabled: true` and `allowHelloWorld: false`, so this sender is off. With `allowHelloWorld: true`, the Collector chart grants OTLP ingress only from pods labeled `app.kubernetes.io/name: hello-world` in `orders` and adds the matching egress policy in `orders`. A standalone installation also leaves the sender disabled by default. Enabling it requires permission to manage that policy. It leaves the application unchanged. This path uses cleartext in-cluster OTLP with label-based access and has no client authentication. Keep sensitive telemetry out of it.

The [instrumented development release](https://github.com/platform-factory/platform-config/pull/65) enabled `PF_TELEMETRY` in [the application overlay](https://github.com/platform-factory/hello-world/blob/b669cf6ec5ae0d649ace431949e3d9a87c66f117/k8s/dev/kustomization.yaml). The [collector counters](https://github.com/platform-factory/platform-factory/blob/main/docs/build-log/development-pilot.md#independent-releases) showed receipt of logs, metrics and spans during the test. The [rollback](https://github.com/platform-factory/platform-config/pull/66) restored the earlier application without its exporter. [A subsequent release](https://github.com/platform-factory/platform-config/pull/67) selected the instrumented build again. Check the selected workload revision and the collector separately. Aggregate counts alone cannot identify a request or show how long data was retained.

A separately reviewed, instrumented Hello World release can use `OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector.observability.svc.cluster.local:4318` and `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`. OTLP/gRPC uses port 4317. Only explicitly emitted signals are collected. The health probe is excluded from the Service.

## Optional backend

Configure only an approved HTTPS OTLP/HTTP host that accepts all three standard signal paths at its root on port 443. Use an existing Secret in `observability` whose referenced key contains the complete Authorization header value. Manage it separately through the platform secret workflow. Keep credential values out of Helm flags, files and Git.

```yaml
enabled: true
export:
  host: ingest.example.net
  addresses: ["192.0.2.23"]
  authorizationSecret:
    name: collector-auth
    key: authorization
```

Replace the example host and IP with the approved hostname and its current static IPv4 destinations. The exporter verifies TLS with system roots. The policy permits kube-dns lookups and TCP 443 only to those individual addresses. Check the DNS policy before use with NodeLocal DNSCache. An address change requires updating the list. Backend mode replaces diagnostic output. The [exporter batches in memory](https://opentelemetry.io/blog/2026/collector-batching-migration/) with a 4 MiB queue per signal and limited retries. Outages, restarts or overload can lose data. Verify arrival at the backend independently.

A configuration change rolls the Deployment. After rotating a Secret in place, restart the Collector to refresh its environment variable.

## Removal

For a Helm-managed trial, stop any senders, then run `helm uninstall otel --namespace observability --kube-context "$DEV_CONTEXT"`. The namespace and externally managed Secret remain. Remove any optional sender settings in the workload release separately.

## Test persistence locally

Run `bash fleet/observability/tests/restart.sh /absolute/path/to/hello-world` from this repository with Docker, Bash, Git, OpenSSL, curl and Python 3. Use a clean, trusted checkout of the instrumented fixture. The script builds the image and starts a pinned Grafana LGTM development backend with a disposable volume and loopback-only HTTP ports. It requires the default localhost test settings and should run on a private workstation.

The test sends a single traced greeting and checks that the trace and log share an ID. It checks the successful request metric for the same service instance, release, environment, route and namespace. It then stops the sender, restarts the backend and repeats the queries without another request. Cleanup removes its containers, network and volume. Image layers may remain cached. The test bypasses the in-cluster collector. A restart on one host does not establish durable cloud storage, disaster recovery or alert delivery.

## Test Orders alert routing locally

Run `bash fleet/observability/tests/alerts/check.sh` from the repository root with a local Docker daemon. It may pull three pinned images. No webhook credentials or cluster access are needed. The test uses a private Docker network without published ports.

1. Prometheus evaluates [the example rule](tests/alerts/rules.yml) against synthetic counters for the metric checked by the persistence test. The alert requires a five-minute increase of at least five HTTP 5xx responses on the Orders greeting for two minutes. The fixture checks the pending period, firing, recovery and exclusion of successful traffic, staging and other namespaces.
2. The [probe](tests/alerts/probe.py) submits equivalent alert labels directly to Alertmanager. A local receiver checks both firing and resolution. Changing the owner, environment or namespace must route the message to the separate test fallback.

These are two independent tests. This directory is outside Helm templates. The pilot installs neither rule nor receiver. The thresholds and short delivery intervals are test values. Before live use, confirm the exported labels, calibrate the threshold, configure authenticated owner and fallback destinations, and test receipt and acknowledgement with an on-call engineer. A missing metric needs a separate availability check.

## Protected telemetry

The optional secure path provisions one platform-operated gateway per authenticated workload. Select the independently pinned controller configuration in the [fleet guide](../README.md). Supply a reviewed `controllers.telemetry` object with `credentialVersion: v1` and the three `destinations` from [the synthetic example](examples/secure.yaml). In the verified workload binding declare `<workload>-otlp` under `secretNames`. The trusted root supplies the environment, registered ownerGroup, domain and workload. Never let the application supply this chart's values or certificates for other clients.

The gateway listens at `otel-<workload>.observability.svc.cluster.local`. The workload certificate is mounted through the independently approved secret mechanism. Provision the Collector Secret `otel-<workload>-v1` in observability using a dedicated server key and certificate (`tls.key`, `tls.crt`), an exclusive client issuer for this workload and environment only (`client-ca.crt`) and the exporter trust bundle (`export-ca.crt`). Sharing a client issuer between workloads breaks identity isolation. Restrict the protected namespace, issuer, and exporter credential administration to authorized platform operators. Keep routing changes and client credential issuance out of application Git.

Each destination requires its own HTTPS hostname, allowed IPv4 addresses and authorization Secret reference, even if the backend is shared. The policy permits only DNS and TCP 443 to the combined approved addresses. Rotate credentials using versioned Secret references and bump the gateway credential version for a server certificate rotation. Confirm new end-to-end receipts before retiring old credentials. Change only the trace destination to reroute traces without an application restart.

The transform overrides workload identifiers, removes arbitrary resource and record attributes and replaces log bodies and span names. It cannot classify all instrumentation contents. Review metric names, events, links, scopes and permitted attributes for data minimization. Do not emit secrets. Test missing, stale or future-dated receipts independently at each backend. Queues are bounded in memory and can lose records on restart. Audit delivery is separate.

To test locally with sibling platform-config and hello-world repositories, run these commands from platform-config. The last uses OpenSSL 3 and local Docker. It starts disposable TLS servers, a local .NET application and the pinned Collector on an internal network. It verifies all three destinations, client-auth rejection, a redaction marker, Collector replacement and the same sender after trace rerouting. No enterprise destination is contacted.

```sh
python3 -B -m unittest discover -s fleet/tests -p test_telemetry.py
python3 -B fleet/observability/tests/secure.py
```

Before any rollout, inventory retained pilot policies. Explicitly withdraw the legacy cleartext sender exception, verify denial and check injected identity at the approved backend. Restart the old Collector only after reviewing its approved pin, credentials and routing if a migration must be reversed.
