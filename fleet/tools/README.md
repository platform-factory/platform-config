# Shared observability tools

Logs, metrics and dashboards for the [shared services environments](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0038-two-shared-services-environments.md). [ADR-0039](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0039-observability-tools.md) says why it looks like this.

**Not in use yet.** No environment turns these on. They have run together only on a throwaway local cluster, with a pretend bucket service.

| Tool | What it does | Where its data is |
|---|---|---|
| `collector` | Runs on every machine. Reads container logs and usage numbers, and sends both | Nowhere. It passes them on |
| `loki` | Stores logs | A bucket, and a 10 GiB disk for what is not uploaded yet |
| `mimir` | Stores metrics | A bucket, and a 10 GiB disk for about the last two hours |
| `grafana` | Shows both | Nowhere. Dashboards are in [files](files) |

Loki, Mimir and Grafana are one pod each, in the `observe` domain. The collector has its own namespace, `platform-collector`, because it reads `/var/log/pods` on the machine and no domain may read a machine's folders.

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

## Upgrade a tool

1. Change its image in [values.yaml](values.yaml), or its settings in [files](files), and merge. Nothing changes yet.
2. Name that commit for the tool in `values-shared-nonprod.yaml`. Check that data still arrives.
3. Name the same commit in `values-shared-prod.yaml`.

To go back, name the earlier commit. Read the tool's release notes first: some versions cannot read what a newer one wrote.

## Open Grafana

```sh
kubectl -n observe port-forward pod/grafana-0 3000
```

Then open http://localhost:3000. There are no accounts and no password. Nothing in the cluster can connect to Grafana, so only a person who may already forward a port in `observe` can open it.

## Limits

- **One copy of each.** While a tool restarts, its data cannot be read. Collectors keep trying for a few minutes, then drop data.
- **A deleted disk is gone**, and with it up to about two hours of metrics and logs. Deleting the pod is safe.
- **Data is kept for 30 days.** Change `retentionDays` in [values.yaml](values.yaml).
- **Loki and Mimir believe the environment name on each request.** Network rules let only Grafana and the collector connect.
- **They may open HTTPS connections to any public address**, because Google's bucket service has no fixed ones.
- **Each cluster sees only itself.** Other environments cannot send data here yet.
- **Grafana saves nothing.** A dashboard made in the browser is gone after a restart, so add it to [files](files).
- **No alerts, and no traces.**
