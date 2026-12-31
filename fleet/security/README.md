# Security alerts

Google checks every cluster's version and settings, and writes what it finds to the project's log. Nobody gets a message unless you ask for one. The alert in this folder sends an email when Google finds a high or critical problem.

| File | When it sends an email |
|---|---|
| [`google-findings.json`](alerts/google-findings.json) | A new high or critical finding. At most one email an hour. |

A finding is either a security bulletin, such as GCP-2026-095, or a setting in your own files. The email names it.

## Create the alerts

You need `gcloud`, `curl`, and `jq`, and permission to create alerts in the project. The script uses your own Google sign-in.

1. From `fleet/security/alerts`, run the script once for each project:

   ```bash
   ALERT_EMAIL=EMAIL_ADDRESS ./create.sh PROJECT_ID google-findings.json
   ```

   Replace the following:

   - `EMAIL_ADDRESS`: the address that receives the alerts
   - `PROJECT_ID`: the ID of the project to create the alerts in

2. To test the alert, write an entry that looks like a finding. Wait at least three minutes first, because a new alert takes time to start.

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

3. Make sure that the email arrives. In our test, Google raised the alert 23 seconds after the entry.

The script skips an alert that already exists, and compares only the name. To change an alert, delete it in Google Cloud, and then run the script again. Keep the email address out of Git.

The alert reports only new findings. To see the ones that were there before, open **Security** in the Google Kubernetes Engine console.
