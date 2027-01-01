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
      # The runner's image has no Python tools of its own.
      - uses: actions/setup-python@a309ff8b426b58ec0e2a45f0f869d46889d02405 # v6.2.0
        with: {python-version: "3.13"}
      - name: Sign in to the package server
        run: |
          token=$(curl -fsS -H "Authorization: Bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \
            "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=packages-shared-prod" | jq -r .value)
          (umask 077; echo "machine packages.platform-packages login __token__ password $token" > ~/.netrc)
      - run: pip install --no-deps --index-url http://packages.platform-packages:24817/pypi/python-own/simple/ PACKAGE==VERSION
```

Replace the following:

- `PACKAGE`: the name of the private package
- `VERSION`: the exact version to install

The `--no-deps` option skips the packages that the private package needs. Install those in a separate step, from `python-proxy`. On the `shared-nonprod` runners, use the audience `packages-shared-nonprod`. Each package server accepts only its own.

GitHub's token is valid for about five minutes. Sign in right before you install, and again if the job installs something later.

> **Warning:** Don't use `--extra-index-url` for a private package. With two indexes, pip takes the highest version from either one, and someone could publish a package with your private package's name on pypi.org. To also make sure that the file is the one you expect, install with a [checksum](https://pip.pypa.io/en/stable/topics/secure-installs/).

To publish, get the token in the same way, and give it to Twine as the password in the same step:

```bash
pip install twine
TWINE_USERNAME=__token__ TWINE_PASSWORD="$token" twine upload --non-interactive \
  --repository-url http://packages.platform-packages:24817/pypi/python-own/legacy/ dist/*
```

Publishing works only on the `main` branch, after a push or when a person starts the workflow. A job can add new files to the list. It can't replace, change, or delete one, so a fix needs a new version.

Twine finishes before Pulp puts the file in the list. To make sure that it worked, look for the new version there a few seconds later.

## Limits

Know the following limits before you rely on the package server:

- **Any runner job can read the list of `python-own`**: each file's name, version, size, checksum, upload time, and required Python version. Pulp protects the files and their descriptions, not the list.
- **Everyone who can publish shares one list.** A repository can add a file to another repository's package, or even to a version that exists, and pip might prefer that file. Name only repositories that you trust, and install with [checksums](https://pip.pypa.io/en/stable/topics/secure-installs/).
- **Traffic inside the cluster isn't encrypted.** A job's token crosses the cluster network as plain text. The token is valid for minutes, and only for that environment's package server.
- **It's slower than pypi.org.** On our runner, 90 files took 46 seconds from the package server and 10 seconds from pypi.org.
- **It runs as one copy.** During a release or a machine change, jobs can't install packages for about a minute.
- **Nothing removes old copies, and nothing warns you.** Every download of a new public package uses some of the disk. When the disk is full, Pulp and its database stop. Check it with `kubectl -n platform-packages exec deploy/packages -c worker -- df -h /data`. To make it larger, raise `disk.size` in [`values.yaml`](values.yaml), merge, and move `revision`. A disk can't shrink.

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
3. Make a snapshot, because an upgrade can change the database. Wait until it's usable:

   ```bash
   kubectl create -f - <<'EOF'
   apiVersion: snapshot.storage.k8s.io/v1
   kind: VolumeSnapshot
   metadata:
     name: SNAPSHOT
     namespace: platform-packages
   spec:
     volumeSnapshotClassName: packages
     source: {persistentVolumeClaimName: DISK}
   EOF
   kubectl -n platform-packages wait volumesnapshot/SNAPSHOT \
     --for=jsonpath='{.status.readyToUse}'=true --timeout=15m
   ```

   Replace the following:

   - `SNAPSHOT`: a new name, such as `before-upgrade-20270115`
   - `DISK`: the disk in use, which is `packages` unless you restored a snapshot before

4. Move `revision` in `shared-nonprod` first. After a job there can install and publish, make a snapshot in `shared-prod`, and move `revision` there.

The daily cleanup never deletes a snapshot that you made by hand. Delete it yourself when you no longer need it.

## Restore a snapshot

A job makes a snapshot of the disk every day, and keeps the newest seven. The disk holds the packages, the database, and the two keys that Pulp made at its first start.

A restore makes a second disk from a snapshot, and leaves the first one alone. Everything that was published after the snapshot is missing from the second disk.

1. List the snapshots, and choose one:

   ```bash
   kubectl -n platform-packages get volumesnapshots
   ```

   Under `READYTOUSE`, it must say `true`. The current server stops before the new one starts, so with a wrong name you have no server.

2. In the environment's file, under `packages`, add the following line. To undo an upgrade too, put back the earlier `revision`. If that revision has a smaller `disk.size` than the snapshot, Google refuses it, so raise the size in a new commit instead.

   ```yaml
     disk: {name: packages-NUMBER, snapshot: SNAPSHOT}
   ```

   Replace the following:

   - `NUMBER`: a number that you haven't used before, such as `2`. After a failed try, use a new one, because Kubernetes can't change where a disk came from.
   - `SNAPSHOT`: the name of the snapshot

3. Merge, move the cluster's pin, and sync `workload-root`. The server restarts on the second disk.
4. Install and publish from a job.

Keep the line in the file, with the same snapshot name, even after the snapshot is gone. Without the line, the server goes back to the first disk. When you no longer need the first disk, delete it by hand: first the PersistentVolumeClaim, then its PersistentVolume, and then the disk in Google Cloud.
