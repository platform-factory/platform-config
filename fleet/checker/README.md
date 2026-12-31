# Platform checker

The checker tests a cluster's admission rules every 30 seconds. In the reference deployment, development, staging, and production have alerts configured. [Automatic restore](#restore) is off by default. The [development drill](#what-we-have-tried) tested it separately.

## Checks and results

The rules here are the [admission policies](../dev/templates/admission.yaml), which decide what a service can put in the cluster. For each service in `targets`, the checker sends the four requests in the following table:

| Object | Valid request | Invalid request |
|---|---|---|
| Deployment | Add a harmless note | Use an image from another registry |
| Service | Add a harmless note | Send its traffic to another workload |

Each request is a *dry run*. The cluster answers as if the request were real and changes nothing.

The following table shows what each answer leads to:

| Answer | Result | What happens |
|---|---|---|
| Valid accepted, invalid refused | `passed` | The version counts as working two minutes after its sync ended. |
| Wrong three times in a row | `failed` | You get an alert. With `restore: true`, the checker can also [restore an earlier version](#restore). |
| No clear answer | `unknown` | Nothing is restored. If it lasts 10 minutes, you get an alert. |

## Restore

With `restore: true`, the checker replaces a new version that fails with the last version that passed in this cluster:

1. The checker writes down what it is about to do.
2. It moves `workload-root` to the earlier version and asks Argo CD to sync it.
3. It tests once more and reports `restored` or `restore-failed`.

The checker never replaces the same version twice, not even after a restart. If someone tries that version again, the checker only alerts. It also only alerts when the version has passed before, because then the version isn't the cause.

A restore [moves the fleet revision](checker.py) on `workload-root`. When `publicRoutes` is present, the route chart revision moves with it. This restores the earlier fleet chart, admission rules, and chart pins stored in that revision.

Other settings from management stay in place. The [service registrations](../dev/templates/services.yaml) and [route files](../dev/templates/public.yaml) still follow `main` in `platform-apps` and `edge-config`. A restore doesn't revert those files or a release in a service repository.

Before you move a cluster to a new version, do the following:

- Check the new version against what is running. If a new rule refuses a valid request for a target, the checker reports a failure after three consecutive wrong answers. It can restore a previous version only with `restore: true`. It doesn't wait for the service to catch up.
- Make sure that the version the cluster already runs can still read what is on `main`. For example, a version from before a file format changed can't be restored.

## Limitations

- **It doesn't remove what a bad version added.** Argo CD deletes nothing on the way back. If a new rule is the problem, you get `restore-failed` and must remove the rule by hand.
- **It doesn't test everything.** It doesn't test the rules for jobs and scheduled jobs, or whether a service answers its visitors.
- **It doesn't judge a version that fails to sync.** The result is `unfinished`, and you get an alert after 10 minutes.
- **A restore might need GitHub.** Argo CD reads the earlier version from its cache if it still has it.

## Permissions

The following table lists what the checker can do in each namespace:

| Namespace | Permission | Limit |
|---|---|---|
| `orders` | Change the Deployment and Service of each target | Dry runs only |
| `argocd` | Read `workload-root` | None |
| `argocd`, only with `restore: true` | Change `workload-root` | Only its version, only to one of the last 10 this cluster ran, and only with a plain sync |
| `platform-checker` | Read and write its own notes | One object |

Without a limit, permission to change `workload-root` is full control of the cluster, because the change could name any repository. The `checker-limits` policy sets the limits, and the checker can't change it. Someone who takes over the checker could still move the cluster between those 10 versions, including a bad one. The checker has no Google Cloud permissions.

## Install the checker

Use a reviewed commit on `main`. Start with development. Leave `restore` off until the checker has run quietly for a few days.

1. In [`install.yaml`](install.yaml), set `targetRevision` to the commit.
2. Apply the file.
3. Sync the `platform-checker` Application by hand.
4. Look for `passed` in the log:

   ```bash
   kubectl -n platform-checker logs deploy/platform-checker --tail=5
   ```

5. From `fleet/checker`, create the alerts. The script uses your own Google sign-in.

   ```bash
   ALERT_EMAIL=EMAIL_ADDRESS alerts/create.sh PROJECT_ID
   ```

   Replace the following:

   - `EMAIL_ADDRESS`: the address that receives the alerts
   - `PROJECT_ID`: the ID of the project to create the alerts in

   The count starts empty, so expect one early "no passing check" email in the first minutes. Ignore it.
6. Wait until the checker has passed for more than 10 minutes.
7. To test the alert, stop the checker:

   ```bash
   kubectl -n platform-checker scale deploy/platform-checker --replicas=0
   ```

8. Make sure that the email arrives. Our alert was raised after 15 minutes, 5 of them Google's own delay.
9. Set the number of replicas back to 1.

The checker has its own Application and its own version. A bad platform version can't change or remove it.

<a name="what-we-have-tried"></a>

## Test results

We ran the following tests on December 31, 2026 (UTC), in development on Google Kubernetes Engine (GKE):

- **A bad version.** One rule refused every Deployment. The checker put the earlier version back and tested it in 75 seconds. Hello World's pod didn't restart. Both emails arrived.
- **A silent checker.** The email came, and nothing was restored. Short restarts didn't raise the alert.

A production restore remains untested. Before you enable restore in production, check that the earlier fleet chart can still render the current public routes.

## Follow up after a restore

1. Read the checker's notes, which name the version that failed:

   ```bash
   kubectl -n platform-checker get configmap checker-state -o yaml
   ```

2. Fix the failed version in a new commit.
3. Move the cluster to that commit.

To allow a second restore of the same version, delete its entry under `restores`.
