# The log collector and the receiver

The collector and the receiver bring logs and metrics to the [shared services environments](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0038-two-shared-services-environments.md). Two architecture decision records (ADRs) give the background. [ADR-0039](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0039-observability-tools.md) says why the design looks like this, and [ADR-0040](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0040-private-connection-to-shared-prod.md) says how other environments send to `shared-prod`.

Both tools have been in use since December 31, 2026. Both shared environments store their own data. `development`, `staging`, and `production` send theirs to `shared-prod`.

The following table describes the two tools:

| Tool | What it does | Where its data is |
|---|---|---|
| `collector` | Runs on every machine. Reads container logs and usage numbers, and sends both. | Nowhere. It passes them on. |
| `receiver` | Runs only in `shared-prod`. Takes logs and metrics from other environments, and checks who sends them. | Nowhere. It passes them on. |

What they deliver goes to [Loki](https://github.com/platform-factory/loki) for logs and [Mimir](https://github.com/platform-factory/mimir) for metrics, and [Grafana](https://github.com/platform-factory/grafana) shows both. Those three are ordinary services in the `observe` domain, each with its own repository.

The collector and the receiver can't be ordinary services. The collector reads `/var/log/pods` on the machine, and no domain is allowed to read a machine's folders. The receiver has a private address outside the cluster, and no domain is allowed to have one. So each has a namespace of its own, `platform-collector` and `platform-receiver`.

The older collector in the [development OpenTelemetry gateway](../observability) is something else. It waits for data that an application sends. This one reads what containers print and what machines measure, so an application does nothing.

## Turn a tool on

Loki and Mimir must run first. Then name a commit of this repository in the environment's file, such as [`values-shared-nonprod.yaml`](../dev/values-shared-nonprod.yaml):

```yaml
tools:
  collector: "COMMIT_ID"
```

Replace `COMMIT_ID` with the full 40-character commit ID.

## Let another environment send

An environment either stores or sends. One that sends gets only a collector, which sends everything to the receiver in `shared-prod`.

### Sender identity

Every cluster can sign a short note that says "this is me." Kubernetes calls it a *service account token*. The collector shows one that is good for an hour and only for this receiver.

The receiver has one port for each environment, and each port accepts only notes signed by that environment's cluster. The port also decides the name that the data is stored under, whatever the sender says. So `development` can't write as `production`.

Google publishes the public half of every cluster's signature, so there are no passwords to hand out or replace. There is one certificate, the receiver's own, so a sender knows that it's talking to the right one.

### Connect an environment

> **Warning:** Never commit `receiver.key`. It's the private half of the certificate.

1. On a computer that you trust, make the certificate:

   ```bash
   openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 365 \
     -subj /CN=receiver.shared-prod -addext subjectAltName=DNS:receiver.shared-prod \
     -keyout receiver.key -out receiver.crt
   ```

2. In [`fleet/dev/values.yaml`](../dev/values.yaml), put the text of `receiver.crt` in `connection.certificate`. It's the public half.
3. In [`values-shared-prod.yaml`](../dev/values-shared-prod.yaml), name a commit for `receiver` under `tools`. The receiver's pod waits for the next step.
4. Give the receiver both halves:

   ```bash
   kubectl -n platform-receiver create secret tls receiver-tls --cert=receiver.crt --key=receiver.key
   ```

5. Delete `receiver.key`.
6. In `platform-network`, make [the private connection](https://github.com/platform-factory/platform-network#the-private-connection).
7. In [`fleet/dev/values.yaml`](../dev/values.yaml), name a commit as the `collector` of one sender, development first. Its logs and metrics appear in Grafana in `shared-prod`, under its own name.

### Stop an environment from sending

1. In `fleet/dev/values.yaml`, empty the environment's `collector` line. Argo CD leaves the collector running.
2. In that environment, delete the Application `platform-collector` and the DaemonSet.
3. [Remove the private address](https://github.com/platform-factory/platform-network#remove-something) in `platform-network`. Until you do, it keeps costing about $7 a month.

### Replace the certificate

Replace the certificate before its year is over:

1. Make a new certificate, and put its text in `connection.certificate` below the old one.
2. Wait until every collector has restarted with both.
3. Replace the Secret.
4. Delete the receiver's pod.
5. Remove the old text.

## Upgrade a tool

1. Change the tool's image in [`fleet/tools/values.yaml`](values.yaml), or its settings in [`fleet/tools/files`](files), and merge. Nothing changes in any environment yet.
2. In `values-shared-nonprod.yaml`, name that commit for the tool.
3. Check that data still arrives.
4. In `values-shared-prod.yaml`, name the same commit. For a sender's collector, name it in the sender's line in `fleet/dev/values.yaml`, one environment at a time.

Before you go back to an earlier version, read the tool's release notes, because some versions can't read what a newer one wrote. Then name the earlier commit.

## Limits

- **Collectors keep trying for about five minutes** when Loki, Mimir, or the receiver is away. Then they drop the one request they were sending, at most 1 MB, and go on with the next. Lines that they haven't read yet wait in their files on the machine, until Kubernetes replaces those files.
- **A collector pod that replaces another says "Dropping data" at first.** It reads every file from the start again, and Loki refuses lines that are an hour older than the newest it has. Normally the earlier pod has already sent those. A line it never sent is missing from Loki, and so is anything dropped for another reason.
- **Loki and Mimir believe the environment name on each request.** Network rules let only Grafana, the collector, and the receiver connect.
- **If the receiver starts while Google's page with the public keys is away, it refuses everybody.** Senders don't try again after a refusal, so what they send in that time is lost. The receiver accepts them again by itself when the page is back.
- **The receiver knows the cluster, not the program.** Any program in `development` that reaches the private address can send as `development`, but never as another environment. The domains' network rules keep our services away from that address.
- **Nothing warns you before the receiver's certificate ends.** After that day, no other environment can send.
- **There are no alerts and no traces.**
