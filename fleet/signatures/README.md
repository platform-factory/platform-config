# Signature checker

This chart runs Sigstore's [policy-controller](https://github.com/sigstore/policy-controller), which checks where a service's image came from. Each image that our [publish workflows](https://github.com/platform-factory/platform-workflows) build carries a build record that GitHub signed, stored beside the image in the registry. The checker reads that record when a workload is created or changed, and reports an image that has no record, or whose record names another builder.

This is a trial. Only development can have it, and it only reports. It refuses nothing, and a workload goes through when the checker is down, slow, or wrong. The rule that [a release names its image by digest](https://github.com/platform-factory/platform-factory/blob/main/docs/adr/0046-a-release-names-its-image-by-digest.md) stays the cluster's own rule, and the checker has no part in it.

An environment has no checker until [`values.yaml`](../dev/values.yaml) names a commit for it.

## What a policy asks

[`values.yaml`](values.yaml) lists the services that have a policy. An image of a listed service passes if its build record says all of the following:

- One of the listed commits of the service's publish workflow built it.
- The workflow was called from the service's own repository, on its `main` branch.
- It ran on a machine that GitHub hosts.

An image of a service that isn't listed gets the warning `no matching policies`.

## Read the results

A failed check is a warning, and nothing else happens. The warning goes to two places:

- **Whoever made the change.** `kubectl` prints lines that start with `Warning:`.
- **The checker's log.** Look for `Failed to validate at least one policy`:

  ```bash
  kubectl -n platform-signatures logs deploy/policy-controller-webhook | grep "Failed to validate at least one policy"
  ```

An image that passes leaves the line `Validated 1 policies for image` in the log. Don't search the log by level: with more than one listed commit, an image that passes also writes an `error` line for each commit that didn't build it.

To see that the checker answers, send a change that changes nothing to a running service, as a dry run, and then read the log:

```bash
kubectl -n NAMESPACE annotate deployment SERVICE signature-question=1 --dry-run=server
kubectl -n platform-signatures logs deploy/policy-controller-webhook --since=1m | grep -E "Validated|Failed to validate"
```

Replace the following:

- `NAMESPACE`: the service's domain, such as `orders`
- `SERVICE`: the name of the service's Deployment, such as `hello-world`

A new line in the log is the proof. A checker that nothing can reach looks healthy and stays silent.

## What it can and can't do

The checker is one pod in the namespace `platform-signatures`. The cluster's API asks it about each new or changed workload in a namespace that has the label `policy.sigstore.dev/include`. [`domains.yaml`](../dev/templates/domains.yaml) gives that label to every domain's namespace.

| | |
|---|---|
| Rights in the cluster | Reads the identity of a workload and its own policies. Keeps its own four entries with the cluster's API, and the definitions of its own two kinds, up to date. Reads and writes settings and one Secret in its own namespace. |
| Network | Only Google's relay pod for the cluster's API can reach it. It can reach the cluster's API, Google's metadata, and HTTPS on public addresses. |
| Registry | A grant in [`platform-access`](https://github.com/platform-factory/platform-access/blob/main/images/pull.yaml) lets it download our service images. The grant names one Kubernetes account in one cluster. There is no key. |

### Differences from the official chart

The official chart has no setting for four things, so the templates here are our own. The official chart is in [`official`](official/) to compare with, and nothing installs it. [`test_signatures.py`](../tests/test_signatures.py) renders both and fails if they differ anywhere else.

- **It never writes into a workload.** The official chart also changes each workload: for an image named by a tag alone, it looks up the digest and writes it in. Kubernetes runs that step before the cluster's own rule looks, so the rule that a release names its digest would never refuse anything again. Here, that step asks only about namespaces with the label `policy.sigstore.dev/rewrite-tags`. Never give a namespace that label.
- **It can't read Secrets outside its own namespace.** The official chart lets it read every Secret in the cluster, to find a workload's pull secrets. Our workloads have none.
- **It can change the definitions of its own two kinds only.** The official chart lets it change the definition of any kind in the cluster.
- **Three objects are left out.** A rule to keep one pod running, which the official chart puts in the wrong namespace. A cleanup job whose image can change. A Service for numbers that nothing reads.

### What "only reports" depends on

Four settings make the checker report and not refuse. Each one, with another value, stops workloads:

| Setting | Where | With another value |
|---|---|---|
| `failurePolicy: Ignore` | [`checker.yaml`](templates/checker.yaml) | Nothing in a domain can change while the checker is down. |
| `timeoutSeconds` | [`checker.yaml`](templates/checker.yaml) | A slow checker holds up each change for longer. |
| `no-match-policy: warn` | [`checker.yaml`](templates/checker.yaml) | An image that no policy covers is refused. |
| `mode: warn` | [`policy.yaml`](templates/policy.yaml) | An image that fails its policy is refused. |

Even so, the checker refuses one thing: an image named by a tag alone. The cluster's own rule refuses that first.

## Turn the checker on

1. In `platform-access`, [add the environment's grant](https://github.com/platform-factory/platform-access#change-access). Without it, every image gets a warning, because the checker can't read its record.
2. In [`values.yaml`](../dev/values.yaml), add the checker to the environment's line under `security`:

   ```yaml
   security:
     development:
       api: 172.28.255.240/28
       signatures: "COMMIT_ID"
   ```

   Replace `COMMIT_ID` with the full ID of a commit on `main` that has this chart.
3. Merge. Then move the cluster's [pin](../README.md#how-a-service-gets-here) to the merge commit, and sync `workload-root`.
4. Make sure that the checker answers, as described in [Read the results](#read-the-results).
5. Make sure that the cluster's own rule still refuses a tag alone. The refusal names a `ValidatingAdmissionPolicy`:

   ```bash
   kubectl -n NAMESPACE set image deployment/SERVICE '*=REGISTRY/SERVICE:TAG' --dry-run=server
   ```

[Falco](../falco/) reports any program that talks to the cluster's API. Its settings have an exception for the checker's pod, so move the environment to a Falco commit that has the exception first.

## Turn the checker off

To stop it now for one domain, take the label off the domain's namespace:

```bash
kubectl label namespace NAMESPACE policy.sigstore.dev/include-
```

The cluster's API stops asking the checker about that namespace at once. The next sync of `workload-root` puts the label back.

To turn it off for longer, remove `signatures` from the environment's line in [`values.yaml`](../dev/values.yaml), merge, and move the pin. No namespace has the label then, so the API asks the checker about nothing. The checker's own objects stay in the cluster until someone deletes them. We haven't tried this second way yet.

## When a publish workflow changes

A build record names the exact commit of the workflow that made it. So every change to a publish workflow in `platform-workflows` needs a change here, before a service moves to it:

1. Add the new commit to `workflows.commits` in [`values.yaml`](values.yaml), and merge.
2. Name that merge commit for `signatures` in the environment's line, merge, and move the pin.

Keep an old commit in the list for as long as any environment runs an image that it built. Without it, those images get a warning at their next change.

## Add a service

Add the service to `services` in [`values.yaml`](values.yaml), with the filename of its publish workflow and the number of its repository:

```bash
gh api repos/OWNER/SERVICE --jq .id
```

Replace `OWNER` with the GitHub organization, and `SERVICE` with the service's repository.

## Upgrade

1. Run `helm pull policy-controller --repo https://sigstore.github.io/helm-charts --version VERSION`, where `VERSION` is the new version, and replace the file in `official`.
2. Change the checksum in [`test_signatures.py`](../tests/test_signatures.py), and run it. It lists every place where our templates no longer match the official chart.
3. For each one, change our template to match, or decide that the difference stays and say why in the test.
4. Change the image's digest in [`values.yaml`](values.yaml).
5. Merge, and then name the commit for `signatures` in the environment's line.

## Limits

- **Nobody gets a message.** A warning reaches only the person who made the change, and the log. No alert watches the log yet.
- **A warning doesn't stop a release.** Argo CD applies a change that gets a warning like any other.
- **Only services have a policy.** The checker doesn't look at the platform's own tools, such as Argo CD, or at Google's.
- **It trusts GitHub and Sigstore's public service.** A record proves which workflow built an image, and not that the source was reviewed.
- **It can reach any public address over HTTPS.** Registries have no fixed addresses that a network rule could name.
- **A first start on a new cluster is untested.** A policy can't be made until the checker answers, so the first sync can fail. Argo CD tries again.
