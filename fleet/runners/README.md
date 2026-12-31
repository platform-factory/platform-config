# GitHub runners

A *runner* is the machine that carries out a GitHub Actions job. GitHub supplies runners, and most repositories should use those. The runners on this page are our own. They run inside the [shared services environments](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0038-two-shared-services-environments.md), for private repositories only. For the reasons, see [ADR-0043](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0043-our-own-runners-for-private-repositories.md).

This chart wraps GitHub's own tool, [Actions Runner Controller](https://docs.github.com/en/actions/concepts/runners/actions-runner-controller). The following table shows its parts:

| Part | What it does | Namespace |
|---|---|---|
| Controller | Makes and removes the other two parts | `platform-runners` |
| Listener | Asks GitHub for jobs. GitHub never connects to us. | `platform-runners` |
| Runner | Does one job, and is then deleted | `cicd` |

The copies of GitHub's two charts in [`charts`](charts) are the official files. A test compares their checksums.

## Use a runner

In a private repository that the runner group lists, name the environment in the job:

```yaml
jobs:
  test:
    runs-on: shared-prod
```

Use `shared-prod` for real work. The `shared-nonprod` runners are for testing a new version of the runners themselves.

A job can do the following:

- Run scripts, tests, and actions written in JavaScript, as a user without `sudo`.
- Use up to 1 CPU, 2 GiB of memory, and 8 GiB of disk space for its files.
- Open HTTPS connections to any public address.

A job can't do the following:

- Build a container image, or use `container:`, `services:`, or an action that runs in Docker. Docker needs rights over the whole machine, and the `cicd` domain refuses them.
- Reach a private address, such as Loki, Grafana, or the private address of the cluster's API. The one exception is the package server, in the namespace `platform-packages`. The API also has a public name. A job can connect to it, but has no permission there.
- Use Google Cloud. Its identity has no permissions.

One job runs at a time in each environment. The next one waits.

## Let a repository use the runners

> **Warning:** Never add a public repository. Anyone can open a pull request there, and its code would run in our cluster. [GitHub gives the same advice](https://docs.github.com/en/actions/reference/security/secure-use).

An organization owner does the following:

1. In the organization's settings, go to **Actions** > **Runner groups**, and select the environment's group.
2. Add the repository to the group's list. Leave **Allow public repositories** off.

Before you make a listed repository public, remove it from the list.

## Turn the runners on

1. As an organization owner, create a [GitHub App](https://docs.github.com/en/actions/tutorials/use-actions-runner-controller/authenticate-to-the-api) with one permission: the organization permission **Self-hosted runners**, set to **Read and write**. Turn its webhook off. Generate a private key, and install the App on the organization.
2. In **Actions** > **Runner groups**, create a group with the environment's name, for selected repositories only.
3. In **Actions** > **General**, turn off runners at the repository level. Otherwise, a repository's administrator can add a runner outside the groups.
4. Check that the environment has the `cicd` domain. Without it, nothing is installed, and no error appears.
5. In the environment's file, such as [`values-shared-nonprod.yaml`](../dev/values-shared-nonprod.yaml), name a commit of this repository and the address range of the cluster's API:

   ```yaml
   runners:
     revision: "COMMIT_ID"
     api: 172.26.255.240/28
   ```

   Replace `COMMIT_ID` with the full 40-character commit ID. The range is `master` in the environment's file in [`platform-management`](https://github.com/platform-factory/platform-management/tree/main/apps/files).

6. Give the cluster the App's key. The controller needs it when it starts:

   ```bash
   kubectl -n cicd create secret generic github-app \
     --from-literal=github_app_id=APP_ID \
     --from-literal=github_app_installation_id=INSTALLATION_ID \
     --from-file=github_app_private_key=KEY_FILE
   ```

   Replace the following:

   - `APP_ID`: the App's numeric ID
   - `INSTALLATION_ID`: the number at the end of the installation's web address
   - `KEY_FILE`: the path of the private key

7. Delete the key file. Never commit it.
8. Merge. Then move the cluster's [pin](../README.md#how-a-service-gets-here) to the merge commit, and sync `workload-root`. The following command moves the pin:

   ```bash
   kubectl -n argocd patch application workload-root --type merge \
     -p '{"spec":{"source":{"targetRevision":"MERGE_COMMIT_ID"}}}'
   ```

   Replace `MERGE_COMMIT_ID` with the full 40-character ID of the merge commit.

## Who can read the App's key

Treat the key like an administrator's password. A program that has it can do the following:

- Add and remove the organization's runners.
- Change the runner groups, including which repositories they list and whether they allow public ones.
- Add a runner of its own to a group, and receive the listed repositories' jobs, with their code and secrets.

The key is in two Secrets: `github-app` in `cicd`, and the listener's settings in `platform-runners`, where the controller copies it. The following rules keep it from jobs:

- A runner has no token for the cluster, so it can't ask for a Secret.
- The cluster refuses a pod in `cicd` that uses any Secret except one with the pod's own name, which holds the registration for one runner. It also refuses a pod named `github-app`.
- The controller and the listener run in a namespace of their own, where only their image can run.

The controller can read every Secret in `cicd`, so keep no others there.

## Upgrade

GitHub stops giving jobs to a runner when a newer version has been out for [63 days](https://docs.github.com/en/actions/reference/runners/self-hosted-runners). Plan an upgrade about every two months.

1. In [`values.yaml`](values.yaml), change the runner's image to the [new version](https://github.com/actions/runner/releases) and its digest.
2. For a new version of the controller, also replace both files in `charts`, both versions in `Chart.yaml`, the controller's image, and the checksums in [`test_runners.py`](../tests/test_runners.py). First read the release notes.
3. Merge. Nothing changes in any environment yet.
4. In `values-shared-nonprod.yaml`, name that commit. Merge, [move the pin and sync](#turn-the-runners-on), and run a job there.
5. Do the same for `shared-prod`, in `values-shared-prod.yaml`.

To go back, name the earlier commit, and then merge, move the pin, and sync again.

## Replace the key

1. In the App's settings, generate a second private key.
2. In each cluster, delete the `github-app` Secret and create it again with the new key.
3. Restart the controller with `kubectl -n platform-runners rollout restart deployment controller`, and run a job.
4. In the App's settings, delete the old key.

## Limits

- **HTTPS is open to every public address.** GitHub has no fixed addresses that a network rule could name. A job can therefore send data to any website, so list only repositories whose authors you trust.
- **Traffic to the package server isn't encrypted.** It is plain HTTP inside the cluster, and it includes the job's token for that server, which is valid for minutes.
- **Jobs share a machine with Loki, Mimir, and Grafana.** A program that breaks out of its container could reach them. For code that you don't trust, use separate machines.
- **There is one copy of everything, in one zone.** While a cluster is down, its jobs wait. GitHub cancels a job that has waited for 24 hours.
- **Publishing, signing, and recovery stay on GitHub's runners.** They must work when this cluster doesn't.
