# Shared observability tools

Logs, metrics and dashboards for the [shared services environments](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0038-two-shared-services-environments.md). [ADR-0039](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0039-observability-tools.md) says why it looks like this, and [ADR-0040](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0040-private-connection-to-shared-prod.md) how other environments send to it.

**Not in use yet.** No environment turns these on. They have run together only on a throwaway local cluster, with a pretend bucket service.

| Tool | What it does | Where its data is |
|---|---|---|
| `collector` | Runs on every machine. Reads container logs and usage numbers, and sends both | Nowhere. It passes them on |
| `loki` | Stores logs | A bucket, and a 10 GiB disk for what is not uploaded yet |
| `mimir` | Stores metrics | A bucket, and a 10 GiB disk for about the last two hours |
| `grafana` | Shows both | Nowhere. Dashboards are in [files](files) |
| `receiver` | Only in `shared-prod`. Takes logs and metrics from other environments, and checks who sends them | Nowhere. It passes them on |

Loki, Mimir and Grafana are one pod each, in the `observe` domain. The collector has its own namespace, `platform-collector`, because it reads `/var/log/pods` on the machine and no domain may read a machine's folders. The receiver has `platform-receiver`, because it has a private address outside the cluster and no domain may have one.

The older collector in [fleet/observability](../observability) is something else. It waits for data that an application sends. This one reads what containers print and what machines measure, so an application does nothing.

## Turn a tool on

First, Loki and Mimir each need a bucket named `<observe project>-<tool>`, and permission to read, write and delete objects in it. Nothing here creates those.

Then name a commit of this repository for each tool in the environment's file, such as [values-shared-nonprod.yaml](../dev/values-shared-nonprod.yaml):

```yaml
tools:
  loki: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  mimir: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  grafana: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  collector: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
```

## Let another environment send

An environment either stores or sends. One that sends gets only a collector, which sends everything to the receiver in `shared-prod`.

**How the receiver knows who is sending.** Every cluster can sign a short note that says "this is me". Kubernetes calls it a service account token. The collector shows one that is good for an hour and only for this receiver. The receiver has one port for each environment, and each port accepts only notes signed by that environment's cluster. The port also decides the name the data is stored under, whatever the sender says. So `development` cannot write as `production`. Google publishes the public half of every cluster's signature, so there are no passwords to hand out or replace.

There is one certificate, the receiver's own, so a sender knows it is talking to the right one.

1. Make the certificate, on a computer you trust:

   ```sh
   openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 365 \
     -subj /CN=receiver.shared-prod -addext subjectAltName=DNS:receiver.shared-prod \
     -keyout receiver.key -out receiver.crt
   ```

2. Put the text of `receiver.crt` in `connection.certificate` in [values.yaml](../dev/values.yaml). It is the public half. Never commit `receiver.key`.
3. Name a commit for `receiver` under `tools` in [values-shared-prod.yaml](../dev/values-shared-prod.yaml). Its pod waits for the next step.
4. Give the receiver both halves, then delete `receiver.key`:

   ```sh
   kubectl -n platform-receiver create secret tls receiver-tls --cert=receiver.crt --key=receiver.key
   ```

5. Make [the private connection](https://github.com/platform-factory/platform-network#the-private-connection) in platform-network.
6. Name a commit as the `collector` of one sender in [values.yaml](../dev/values.yaml), development first. Its logs and metrics appear in Grafana in `shared-prod`, under its own name.

To stop an environment, empty its `collector` line. Argo CD leaves the collector running, so delete the Application `platform-collector` and the DaemonSet there too. Its private address keeps costing about $7 a month until you [remove that as well](https://github.com/platform-factory/platform-network#remove-something).

**Replace the certificate before its year is over.** Make a new one and put its text in `connection.certificate` below the old one. Once every collector has restarted with both, replace the Secret and delete the receiver's pod. Then remove the old text.

## Upgrade a tool

1. Change its image in [values.yaml](values.yaml), or its settings in [files](files), and merge. Nothing changes yet.
2. Name that commit for the tool in `values-shared-nonprod.yaml`. Check that data still arrives.
3. Name the same commit in `values-shared-prod.yaml`. For a sender's collector, name it in the sender's line in `values.yaml`, one environment at a time.

To go back, name the earlier commit. Read the tool's release notes first: some versions cannot read what a newer one wrote.

## Open Grafana

```sh
kubectl -n observe port-forward pod/grafana-0 3000
```

Then open http://localhost:3000. There are no accounts and no password. Nothing in the cluster can connect to Grafana, so only a person who may already forward a port in `observe` can open it.

## Limits

- **One copy of each.** While a tool restarts, its data cannot be read. Collectors keep trying for about five minutes, then drop data.
- **A deleted disk is gone**, and with it up to about two hours of metrics and logs. Deleting the pod is safe.
- **Data is kept for 30 days.** Change `retentionDays` in [values.yaml](values.yaml).
- **Loki and Mimir believe the environment name on each request.** Network rules let only Grafana, the collector and the receiver connect.
- **They may open HTTPS connections to any public address**, because Google's bucket service has no fixed ones.
- **If the receiver starts while Google's page with the public keys is away, it refuses everybody.** Senders do not try again after a refusal, so what they send in that time is lost. It accepts them again by itself when the page is back.
- **The receiver knows the cluster, not the program.** Any program in `development` that reaches the private address can send as `development`, but never as another environment. The domains' network rules keep our services away from that address.
- **Nothing warns before the receiver's certificate ends.** After that day no other environment can send.
- **Grafana saves nothing.** A dashboard made in the browser is gone after a restart, so add it to [files](files).
- **No alerts, and no traces.**
