# Image scanner

This chart runs [Trivy Operator](https://github.com/aquasecurity/trivy-operator), which checks the images that run in a cluster for known flaws. A build can check an image only on the day it's made. This check runs every day, so it also finds flaws that became known later, and it covers images that others made, such as Argo CD.

It reports only flaws that are high or critical and have a fix. It changes nothing and blocks nothing. An [alert](../security/) sends an email when an image has a new flaw.

An environment has no scanner until [`values.yaml`](../dev/values.yaml) names a commit for it.

## Read the reports

Each container gets one report, in the namespace where it runs. List them:

```bash
kubectl get vulnerabilityreports -A -o wide
```

See the flaws in one of them, with the version that fixes each:

```bash
kubectl -n NAMESPACE get vulnerabilityreport NAME -o json |
  jq -r '.report.vulnerabilities[] | [.severity, .vulnerabilityID, .resource, .installedVersion, .fixedVersion] | @tsv'
```

Replace the following:

- `NAMESPACE`: the namespace of the report
- `NAME`: the name of the report

## What it can and can't do

There are two kinds of pod, both in the namespace `platform-trivy`:

| Pod | What it does | Rights in the cluster | Network |
|---|---|---|---|
| Operator | Reads what runs, starts scans, and writes reports | Reads workloads everywhere, and writes reports. Starts jobs only in its own namespace. | The cluster's API |
| Scan | Downloads one image and checks it | None | Google's metadata, and HTTPS to public addresses |

The official chart also gives the operator the right to start jobs and read logs in every namespace. With that right, a job in the `argocd` namespace could use Argo CD's own identity. [`trivy.yaml`](../dev/templates/trivy.yaml) replaces those rights with narrower ones, and the operator can't read any Secret or setting outside its own namespace.

A scan opens files that somebody else made, so it never gets a token for the cluster. A rule in the cluster refuses a scan that has one.

Scans have the lowest priority. A scan that finds no room waits, and never starts another machine. Any other pod may take its place.

The operator doesn't try a replaced or failed scan again until it rechecks everything, which can take about ten hours. Until then, that image has no new report. To see which scans failed, and why, look for `Scan job container` in the operator's log. To scan again now, restart the operator:

```bash
kubectl -n platform-trivy delete pod -l app.kubernetes.io/name=trivy-operator
```

To download our own service images, a scan uses a grant in [`platform-access`](https://github.com/platform-factory/platform-access/blob/main/images/pull.yaml). The grant names one Kubernetes account in one cluster. There is no key.

## Turn the scanner on

1. In `platform-access`, [add the environment's grant](https://github.com/platform-factory/platform-access#change-access). Without it, scans of your own service images fail.
2. In [`values.yaml`](../dev/values.yaml), add the environment to `security`:

   ```yaml
   security:
     development:
       api: 172.28.255.240/28
       trivy: "COMMIT_ID"
   ```

   Replace `COMMIT_ID` with the full ID of a commit on `main` that has this chart. The `api` range is `master` in the environment's file in [`platform-management`](https://github.com/platform-factory/platform-management/tree/main/apps/files).
3. Merge. Then move the cluster's [pin](../README.md#how-a-service-gets-here) to the merge commit, and sync `workload-root`.
4. After six minutes, look for errors in the log. The operator can look healthy for five minutes while it waits for a right that it doesn't have.

   ```bash
   kubectl -n platform-trivy logs deploy/trivy-operator
   ```

5. If a report is missing, look at the events of the scans. A refused scan shows no other error.

   ```bash
   kubectl -n platform-trivy get events --field-selector involvedObject.kind=Job
   ```

## Upgrade

1. Run `helm pull trivy-operator --repo https://aquasecurity.github.io/helm-charts/ --version VERSION`, where `VERSION` is the new version, and replace the file in `charts`.
2. Change the version in `Chart.yaml`, both image versions with their digests in [`values.yaml`](values.yaml), and the checksum in [`test_trivy.py`](../tests/test_trivy.py).
3. Read what changed in the official chart's `generated/role.yaml`. If the operator needs a new right, decide whether to give it.
4. Merge, and then name the commit for one environment at a time, starting with `development`.

## Limits

- **It doesn't scan Google's own namespaces.** We can't change those images.
- **It doesn't scan the jobs on our GitHub runners.** Each job is a new pod, so each would start another scan of the same image. When you update the [runners](../runners/), check their image yourself.
- **It downloads its list of flaws every time.** This list is the one thing here that isn't pinned to an exact version, because an old list finds nothing new.
- **It doesn't know which flaws you accepted elsewhere.** A flaw that the build check ignores for a written reason still shows up here.
- **A scan can reach any public address over HTTPS.** Registries have no fixed addresses that a network rule could name.
