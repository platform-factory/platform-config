# Platform checker

A small program in each cluster that tests the cluster's own rules every 30 seconds. If a new platform version breaks a rule in production, it can put the last working version back, once.

## What it does

The rules here are the [admission policies](../dev/templates/admission.yaml), which decide what a service may put in the cluster. For each service in `targets`, the checker sends four requests:

| About | Valid request | Invalid request |
|---|---|---|
| Deployment | Add a harmless note | Use an image from another registry |
| Service | Add a harmless note | Send its traffic to another workload |

Each one is a *dry run*. The cluster answers as if it were real and changes nothing.

| Answer | Meaning | What happens |
|---|---|---|
| Valid accepted, invalid refused | `passed` | The version counts as working two minutes after its sync ended |
| Wrong three times in a row | `failed` | An alert. With `restore: true`, see below |
| No clear answer | `unknown` | Nothing is restored. If it lasts 10 minutes, an alert |

## Restore

With `restore: true`, a new version that fails is replaced by the last version that passed **in this cluster**:

1. The checker writes down what it is about to do.
2. It moves `workload-root` to the earlier version and asks Argo CD to sync it.
3. It tests once more and reports `restored` or `restore-failed`.

It never replaces the same version twice, not even after a restart. If someone tries that version again, it only alerts. It also only alerts when the version has passed before, because then the version is not the cause.

**Everything on `workload-root` goes back together**: the rules, the list of services, the service chart and the public routes. The settings from management stay.

**Check a new version against what is running first.** If a new rule refuses a service that already runs, the checker sees a refused valid request and goes back within a minute or so. It does not wait for the service to catch up.

**Before you move a cluster to a new version, make sure the version it runs now can still read what is on `main`.** For example, a version from before a file format changed cannot be restored.

## What it cannot do

- **It does not remove what a bad version added.** Argo CD deletes nothing on the way back. If a new rule is the problem, you get `restore-failed` and remove the rule by hand.
- **It does not test the rules for jobs and scheduled jobs**, or whether a service answers its visitors.
- **It does not judge a version that fails to sync.** That is `unfinished`, and an alert after 10 minutes.
- **A restore may need GitHub.** Argo CD reads the earlier version from its cache if it still has it.

## Rights

| Where | Right | Limit |
|---|---|---|
| `orders` | Change the Deployment and Service of each target | Dry runs only |
| `argocd` | Read `workload-root` | |
| `argocd`, only with `restore: true` | Change `workload-root` | Only its version, only to one of the last 10 this cluster ran, and only with a plain sync |
| `platform-checker` | Read and write its own notes | One object |

Without a limit, the right to change `workload-root` is full control of the cluster, because it could name any repository. The policy `checker-limits` sets the limits. The checker cannot change it. Someone who takes over the checker could still move the cluster between those 10 versions, a bad one included. It has no Google Cloud permissions.

## Install

Use a reviewed commit on `main`. Start with development. Leave `restore` off until it has run quietly for a few days.

1. Put the commit in [install.yaml](install.yaml), apply it and sync `platform-checker` by hand.
2. Look for `passed`: `kubectl -n platform-checker logs deploy/platform-checker --tail=5`
3. Create the alerts. This uses your own Google login: `ALERT_EMAIL=you@example.org alerts/create.sh PROJECT_ID`
4. Switch the checker off for 15 minutes and make sure the email arrives: `kubectl -n platform-checker scale deploy/platform-checker --replicas=0`. Then set it back to 1.

It has its own Application and its own version. A bad platform version cannot change or remove it.

## After a restore

Read the notes with `kubectl -n platform-checker get configmap checker-state -o yaml`. They name the version that failed. Fix it in a new commit and move to that one.

To allow a second restore of the same version, delete its entry under `restores`.
