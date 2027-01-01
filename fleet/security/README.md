# Security alerts and checks

Google checks every cluster's version and settings, and writes what it finds to the project's log. Our own [image scanner](../trivy/) looks for known flaws in the images that run, and [Falco](../falco/) looks for programs that do what attackers do. Nobody gets a message unless you ask for one. The alerts in this folder send an email when one of them finds something.

| File | When it sends an email |
|---|---|
| [`google-findings.json`](alerts/google-findings.json) | Google has a new high or critical finding. At most one email an hour. |
| [`image-flaws.json`](alerts/image-flaws.json) | An image has more high or critical flaws, with a fix, than at any time in the last two days. One email for each image. It needs the [image scanner](../trivy/). |
| [`falco.json`](alerts/falco.json) | Any report from [Falco](../falco/). At most one email an hour. The email leaves out the command, because it can contain a secret. |

A Google finding is either a security bulletin, such as GCP-2026-095, or a setting in your own files. The email names it.

## Create the alerts

You need `gcloud`, `curl`, and `jq`, and permission to create alerts in the project. The script uses your own Google sign-in.

1. From `fleet/security/alerts`, run the script once for each project:

   ```bash
   ALERT_EMAIL=EMAIL_ADDRESS ./create.sh PROJECT_ID google-findings.json image-flaws.json falco.json
   ```

   Leave out the alert of a tool that the cluster doesn't have. Google refuses the alert for images until the scanner's first numbers arrive, a few minutes after it starts. Replace the following:

   - `EMAIL_ADDRESS`: the address that receives the alerts
   - `PROJECT_ID`: the ID of the project to create the alerts in

2. To test the alert for Google's findings, write an entry that looks like a finding. Wait ten minutes first, because a new alert takes time to start. In one of our projects it took more than four.

   ```bash
   gcloud logging write containersecurity.googleapis.com/finding \
     '{"finding": "TEST-IGNORE-ME", "resourceName": "none", "severity": "SEVERITY_HIGH", "state": "ACTIVE"}' \
     --payload-type=json --project=PROJECT_ID --monitored-resource-type=k8s_cluster \
     --monitored-resource-labels=project_id=PROJECT_ID,location=REGION,cluster_name=CLUSTER_NAME
   ```

   Replace the following:

   - `PROJECT_ID`: the ID of the project that has the alert
   - `REGION`: the cluster's location, such as `us-central1`
   - `CLUSTER_NAME`: the name of the cluster

3. Make sure that the email arrives. In our test, Google raised the alert 23 seconds after the entry. The alert for images needs no test entry. It has no earlier count to compare with, so its first emails name the images that have flaws now. To test the alert for Falco, [open a shell in a pod](../falco/README.md#turn-on-falco).

The script skips an alert that already exists, and compares only the name. To change an alert, delete it in Google Cloud, and then run the script again. Keep the email address out of Git.

The first two alerts report only what's new:

- To see Google's earlier findings, open **Security** in the Google Kubernetes Engine console.
- To see every flaw in an image, [read the scanner's reports](../trivy/README.md#read-the-reports).

If an update removes many flaws from an image, a new flaw in the next two days can stay below the old count. Its email then arrives up to two days late.

## The check on pull requests

Every pull request here runs [Kubescape](https://github.com/kubescape/kubescape) on everything that our charts make. It looks for dangerous settings, such as a privileged container. A finding that's high or critical fails the required check.

Kubescape runs as a container with no network and no credentials. It can read only the rendered files, and its rules come from one exact release.

If it refuses your change, fix the setting. If the setting is right, add an entry with a reason to [`settings_accepted.yaml`](../tests/settings_accepted.yaml). The check also fails for an entry that no longer finds anything, so the list stays true.

To run the check yourself, you need Docker, Helm, and Python with PyYAML. Download the two rule files as [the workflow](../../.github/workflows/charts.yml) does, and then run the following command from the repository's root:

```bash
HELM=helm python3 -B fleet/tests/settings_scan.py RULES_FOLDER
```

Replace `RULES_FOLDER` with the folder that holds the two files.

To update Kubescape, change the image in [`settings_scan.py`](../tests/settings_scan.py). To update its rules, change the release and both checksums in the workflow.
