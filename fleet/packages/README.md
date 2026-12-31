# Package server

A *package server* keeps copies of the libraries that builds download, and stores private ones. This chart runs [Pulp](https://github.com/platform-factory/pulp) inside the [shared services environments](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0038-two-shared-services-environments.md). Only jobs on our [own runners](../runners) can connect to it. For the reasons, see [ADR-0044](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0044-our-own-package-server.md).

The following table describes the package lists:

| List | What it holds | Who can download | Who can publish |
|---|---|---|---|
| `python-proxy` | Copies of packages from pypi.org | Any runner job | Nobody |
| `python-own` | Private packages | Jobs of our GitHub organization | The `main` branch of the repositories that the environment's file names |

## Use it in a job

The job must run on our own runners. To install public packages through the package server, set the following variables:

```yaml
jobs:
  test:
    runs-on: shared-prod
    env:
      PIP_INDEX_URL: http://packages.platform-packages:24817/pypi/python-proxy/simple/
      PIP_TRUSTED_HOST: packages.platform-packages
```

To download private packages too, sign in first:

```yaml
    permissions:
      contents: read
      id-token: write
    steps:
      - name: Sign in to the package server
        run: |
          token=$(curl -fsS -H "Authorization: Bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \
            "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=packages" | jq -r .value)
          (umask 077; echo "machine packages.platform-packages login __token__ password $token" > ~/.netrc)
      - run: pip install --extra-index-url http://packages.platform-packages:24817/pypi/python-own/simple/ PACKAGE
```

Replace `PACKAGE` with the name of the private package.

GitHub's token is valid for about five minutes. Sign in right before you install, and again if the job installs something later.

> **Warning:** With two indexes, pip takes the highest version from either one. Someone could publish a package with your private package's name on pypi.org. Install private packages with an exact version and a [checksum](https://pip.pypa.io/en/stable/topics/secure-installs/).

To publish, get the token in the same way, and give it to Twine as the password in the same step:

```bash
TWINE_USERNAME=__token__ TWINE_PASSWORD="$token" twine upload --non-interactive \
  --repository-url http://packages.platform-packages:24817/pypi/python-own/legacy/ dist/*
```

## Limits

Know the following limits before you rely on the package server:

- **Any runner job can read the names and versions in `python-own`.** Pulp protects the files, not the list.
- **Traffic inside the cluster isn't encrypted.** A job's token crosses the cluster network as plain text. The token is valid for minutes, and only for this server.
- **It runs as one copy.** During a release or a machine change, jobs can't install packages for about a minute.
- **Nothing removes old copies.** Watch the disk, and make it larger when it fills up.

## Turn the package server on

1. Publish an image from the [`pulp`](https://github.com/platform-factory/pulp) repository, and put its tag and digest in [`values.yaml`](values.yaml).
2. In the environment's file, such as [`values-shared-nonprod.yaml`](../dev/values-shared-nonprod.yaml), add the following lines:

   ```yaml
   packages:
     revision: "COMMIT_ID"
     organization: "ORGANIZATION_ID"
     publishers: ["REPOSITORY_ID"]
   ```

   Replace the following:

   - `COMMIT_ID`: the full 40-character commit ID of this repository to run
   - `ORGANIZATION_ID`: the number of your GitHub organization, from `gh api orgs/NAME --jq .id`
   - `REPOSITORY_ID`: the number of a repository that can publish, from `gh api repos/OWNER/NAME --jq .id`

3. Merge, move the cluster's pin, and sync `workload-root`.

## Upgrade the package server

1. Merge the change in the `pulp` repository, and note the image's tag and digest.
2. In this repository, put them in `values.yaml`, and merge.
3. Make a snapshot, because an upgrade can change the database:

   ```bash
   kubectl -n platform-packages create job --from=cronjob/snapshots before-upgrade
   ```

4. Move `revision` in `shared-nonprod` first. After a job there can install and publish, move it in `shared-prod`.

## Restore a snapshot

A job makes a snapshot of the disk every day, and keeps the newest seven. The disk holds the packages, the database, and the two keys that Pulp made at its first start.

To see the snapshots, run the following command:

```bash
kubectl -n platform-packages get volumesnapshots
```

A restore makes a second disk from a snapshot and leaves the first one alone. The steps aren't written yet, because nobody has tried a restore on Google Cloud.
