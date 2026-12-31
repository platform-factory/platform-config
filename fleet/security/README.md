# Security alerts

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

   Leave out the alert of a tool that the cluster doesn't have. Replace the following:

   - `EMAIL_ADDRESS`: the address that receives the alerts
   - `PROJECT_ID`: the ID of the project to create the alerts in

2. To test the alert for Google's findings, write an entry that looks like a finding. Wait at least three minutes first, because a new alert takes time to start.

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
