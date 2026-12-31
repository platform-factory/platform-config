# Development OpenTelemetry gateway

This page covers the optional gateway for telemetry that applications send. For the collectors that read container logs and metrics on each machine, see [The log collector and the receiver](../tools/).

This chart runs a single [OpenTelemetry Collector Core 0.167.0](https://github.com/open-telemetry/opentelemetry-collector-releases/blob/v0.167.0/distributions/otelcol/manifest.yaml) in the workload cluster. It receives metrics, logs, and traces pushed over the OpenTelemetry Protocol (OTLP).

The chart starts turned off, and installing it without overrides creates no Kubernetes objects. The [fleet chart](../dev/) adds a private instance, from a pinned revision, only when [`controllers`](../README.md#independent-controller-pins) is set. No environment file here sets it. Skip manual installation when Argo CD manages the chart.

Enabling the chart creates the following objects:

- A dedicated service account with no token mount
- A ConfigMap
- One small Deployment
- A `ClusterIP` Service
- A NetworkPolicy

The Collector requests 50m CPU and 96 MiB of memory, and is limited to 250m and 192 MiB. The chart installs no ingress route, node agent, application instrumentation, long-term storage, or dashboard. The [basic debug exporter](https://github.com/open-telemetry/opentelemetry-collector/blob/v0.167.0/exporter/debugexporter/README.md#basic-verbosity) reports counts and Collector metadata in its logs. Use synthetic data for the trial.

## Run the local checks

You need Helm 3, Python 3.10 or later, and PyYAML. If the Python tests need it, set `HELM` to the path of the Helm binary. From the repository root, run the checks:

```bash
helm lint fleet/observability
python3 fleet/observability/tests/check.py
COLLECTOR_DOCKER=1 python3 fleet/observability/tests/check.py
```

The last command, the Docker check, also validates both [Collector configurations](https://opentelemetry.io/docs/collector/configuration/) by using the pinned multi-architecture image. It sends a synthetic point, log, and span to loopback. It then checks the counts and that the payload marker is absent. The export configuration is validated offline with a synthetic header.

## Run a private smoke test

Use a dedicated `observability` namespace with NetworkPolicy enforcement and no other policies that allow traffic to this collector. By default, the policy denies all pod ingress and egress. Platform operators can still use Kubernetes port forwarding.

This test checks OTLP/HTTP receipt and processing. It doesn't exercise pod-to-pod policies, gRPC, or backend delivery.

1. Set `DEV_CONTEXT` explicitly to the context of the development workload cluster.
2. Install the chart and forward its port:

   ```bash
   helm upgrade --install otel fleet/observability --kube-context "$DEV_CONTEXT" \
     --namespace observability --create-namespace --set enabled=true --wait --timeout 5m
   kubectl --context "$DEV_CONTEXT" -n observability port-forward \
     --address 127.0.0.1 service/otel-collector 14318:4318
   ```

3. In another terminal with the same `DEV_CONTEXT`, send three requests and read the Collector summaries:

   ```bash
   python3 fleet/observability/tests/smoke.py
   kubectl --context "$DEV_CONTEXT" -n observability logs deployment/otel-collector --since=2m
   ```

4. In the logs, look for one data point, one log record, and one span. The string `pf.synthetic.record` should be absent.
5. To stop the port forwarding, press Control+C in the first terminal.

For ongoing GitOps management, use a separate trusted Argo CD Application with the following settings:

- The source is `fleet/observability` at the approved `platform-config` revision.
- The destination namespace is `observability`, with namespace creation enabled.
- The explicit values are the same as in the preceding steps.

Choose one owner for this installation.

## Development sender

The [fleet chart](../dev/templates/controllers.yaml) sets `enabled: true` and `allowHelloWorld: false`, so this sender is off. A standalone installation also leaves the sender off by default.

With `allowHelloWorld: true`, the Collector chart grants OTLP ingress only from pods labeled `app.kubernetes.io/name: hello-world` in `orders`, and adds the matching egress policy in `orders`. To enable the sender, you need permission to manage that policy. Enabling it leaves the application unchanged.

> **Caution:** This path uses cleartext in-cluster OTLP with label-based access and has no client authentication. Keep sensitive telemetry out of it.

The [instrumented development release](https://github.com/platform-factory/platform-config/pull/65) enabled `PF_TELEMETRY` in [the application overlay](https://github.com/platform-factory/hello-world/blob/b669cf6ec5ae0d649ace431949e3d9a87c66f117/k8s/dev/kustomization.yaml). The [collector counters](https://github.com/platform-factory/platform-factory/blob/main/docs/build-log/development-pilot.md#independent-releases) showed receipt of logs, metrics, and spans during the test. The [rollback](https://github.com/platform-factory/platform-config/pull/66) restored the earlier application without its exporter. [A subsequent release](https://github.com/platform-factory/platform-config/pull/67) selected the instrumented build again.

Check the selected workload revision and the collector separately. Aggregate counts alone can't identify a request or show how long data was retained.

A separately reviewed, instrumented Hello World release can use the following settings:

- `OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector.observability.svc.cluster.local:4318`
- `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`

OTLP/gRPC uses port `4317`. Only explicitly emitted signals are collected. The health probe is excluded from the Service.

## Optional: Configure a backend

Configure only an approved HTTPS OTLP/HTTP host that accepts all three standard signal paths at its root on port `443`. Use an existing Secret in `observability` whose referenced key contains the complete `Authorization` header value. Manage the Secret separately through the platform secret workflow. Keep credential values out of Helm flags, files, and Git.

The following values configure an example backend:

```yaml
enabled: true
export:
  host: ingest.example.net
  addresses: ["192.0.2.23"]
  authorizationSecret:
    name: collector-auth
    key: authorization
```

Replace the example host and IP address with the approved hostname and its current static IPv4 destinations. When an address changes, update the list.

The exporter verifies TLS with system roots. The policy permits `kube-dns` lookups, and TCP port `443` only to those individual addresses. Before you use the exporter with NodeLocal DNSCache, check the DNS policy.

Backend mode replaces diagnostic output. The [exporter batches in memory](https://opentelemetry.io/blog/2026/collector-batching-migration/) with a 4 MiB queue per signal and limited retries. Outages, restarts, or overload can lose data. Verify arrival at the backend independently.

A configuration change rolls the Deployment. After you rotate a Secret in place, restart the Collector to refresh its environment variable.

## Remove the trial

To remove a trial that Helm manages, do the following:

1. Stop any senders.
2. Uninstall the chart:

   ```bash
   helm uninstall otel --namespace observability --kube-context "$DEV_CONTEXT"
   ```

   The namespace and the externally managed Secret remain.
3. Remove any optional sender settings in the workload release separately.

## Test persistence locally

You need Docker, Bash, Git, OpenSSL, curl, and Python 3. Use a clean, trusted checkout of the instrumented fixture. The script requires the default localhost test settings and should run on a private workstation. From this repository, run the test:

```bash
bash fleet/observability/tests/restart.sh HELLO_WORLD_PATH
```

Replace `HELLO_WORLD_PATH` with the absolute path to your `hello-world` checkout.

The script does the following:

1. Builds the image and starts a pinned Grafana LGTM development backend with a disposable volume and loopback-only HTTP ports.
2. Sends a single traced greeting and checks that the trace and log share an ID.
3. Checks the successful request metric for the same service instance, release, environment, route, and namespace.
4. Stops the sender, restarts the backend, and repeats the queries without another request.
5. Removes its containers, network, and volume. Image layers might remain cached.

The test bypasses the in-cluster collector. A restart on one host doesn't establish durable cloud storage, disaster recovery, or alert delivery.

## Test Orders alert routing locally

You need a local Docker daemon. You don't need webhook credentials or cluster access. From the repository root, run the tests:

```bash
bash fleet/observability/tests/alerts/check.sh
```

The script might pull three pinned images. It uses a private Docker network without published ports and runs two independent tests:

- Prometheus evaluates [the example rule](tests/alerts/rules.yml) against synthetic counters for the metric that the persistence test checks. The alert requires a five-minute increase of at least five HTTP `5xx` responses on the Orders greeting for two minutes. The fixture checks the pending period, firing, recovery, and exclusion of successful traffic, staging, and other namespaces.
- The [probe](tests/alerts/probe.py) submits equivalent alert labels directly to Alertmanager. A local receiver checks both firing and resolution. Changing the owner, environment, or namespace must route the message to the separate test fallback.

This directory is outside the Helm templates, and the pilot installs neither the rule nor the receiver. The thresholds and short delivery intervals are test values. Before live use, do the following:

- Confirm the exported labels.
- Calibrate the threshold.
- Configure authenticated owner and fallback destinations.
- Test receipt and acknowledgment with an on-call engineer.

A missing metric needs a separate availability check.

## Protected telemetry

The optional secure path provisions one platform-operated gateway for each authenticated workload. In names in this section, `WORKLOAD` is the name of that workload.

To configure the gateway, do the following:

1. Select the independently pinned controller configuration in the [fleet guide](../README.md).
2. Supply a reviewed `controllers.telemetry` object with `credentialVersion: v1` and the three `destinations` from [the synthetic example](examples/secure.yaml).
3. In the verified workload binding, declare `WORKLOAD-otlp` under `secretNames`.
4. In `observability`, provision the Collector Secret `otel-WORKLOAD-v1` with the following:

   - A dedicated server key and certificate (`tls.key` and `tls.crt`)
   - An exclusive client issuer for this workload and environment only (`client-ca.crt`)
   - The exporter trust bundle (`export-ca.crt`)

The trusted root supplies the environment, registered `ownerGroup`, domain, and workload. The gateway listens at `otel-WORKLOAD.observability.svc.cluster.local`. The workload certificate is mounted through the independently approved secret mechanism.

> **Warning:** Never let the application supply this chart's values or certificates for other clients. Sharing a client issuer between workloads breaks identity isolation.

Restrict administration of the protected namespace, issuer, and exporter credentials to authorized platform operators. Keep routing changes and client credential issuance out of application Git.

### Destinations and credential rotation

Each destination requires its own HTTPS hostname, allowed IPv4 addresses, and authorization Secret reference, even if the backend is shared. The policy permits only DNS, and TCP port `443` to the combined approved addresses.

To rotate credentials, use versioned Secret references. For a server certificate rotation, increment the gateway credential version. Before you retire old credentials, confirm new end-to-end receipts.

To reroute traces without an application restart, change only the trace destination.

### Data minimization

The transform overrides workload identifiers, removes arbitrary resource and record attributes, and replaces log bodies and span names. It can't classify all instrumentation contents. Review metric names, events, links, scopes, and permitted attributes for data minimization. Don't emit secrets.

Test missing, stale, or future-dated receipts independently at each backend. Queues are bounded in memory and can lose records on restart. Audit delivery is separate.

### Test the protected path locally

You need sibling checkouts of `platform-config` and `hello-world`. From `platform-config`, run the tests:

```bash
python3 -B -m unittest discover -s fleet/tests -p test_telemetry.py
python3 -B fleet/observability/tests/secure.py
```

The last command uses OpenSSL 3 and local Docker. It starts disposable TLS servers, a local .NET application, and the pinned Collector on an internal network. It verifies the following:

- All three destinations
- Client authentication rejection
- A redaction marker
- Collector replacement
- The same sender after trace rerouting

The test contacts no enterprise destination.

### Prepare a rollout

Before any rollout, do the following:

1. Inventory retained pilot policies.
2. Explicitly withdraw the earlier cleartext sender exception.
3. Verify denial.
4. Check injected identity at the approved backend.

If you must reverse a migration, review the old Collector's approved pin, credentials, and routing before you restart it.
