# Falco

[Falco](https://falco.org) watches what programs do on each machine, and reports what looks like an attack: a shell in a running container, a program that wasn't in the image, or a read of the machine's password file. The [image scanner](../trivy/) finds a known flaw. Falco notices when somebody uses one.

It reports only. It never stops a program.

An environment has no Falco until [`values.yaml`](../dev/values.yaml) names a commit for it.

## Read the reports

Falco writes one line of JSON for each report to its own log. The platform's log collector and Google both read that log. An [alert](../security/) sends at most one email an hour, and an attack often causes several reports. After an email, read the log too.

```bash
kubectl -n platform-falco logs daemonset/falco | grep '"rule"'
```

In each report, `rule` says what happened. Under `output_fields`, `k8s.ns.name` and `k8s.pod.name` say where, and `proc.cmdline` has the command.

## What it can and can't do

| Falco can | Falco can't |
|---|---|
| See every program that starts and every file that opens on its machine | Use the full control that a "privileged" container has |
| Ask the machine's container software which pod an event belongs to | Reach any other program, and no program can reach it |
| Look up names inside the cluster | Use the cluster's API, because it has no token |

It uses five named rights of Linux: four to watch the kernel, and one to read what belongs to other users' programs.

The connection to the container software deserves care. Whoever controls it controls the machine, and the software has no read-only version of it. For that reason, a rule in the cluster allows only the exact Falco image. It can have no other rights and no other folders. No network path leads in or out, except to look up names.

## Rules

Falco uses the stable rules that are part of its image, from level `notice` up. It downloads no others.

Our exceptions are under `customRules` in [`values.yaml`](values.yaml). To add one:

1. Find the rule's own place for exceptions in the [stable rules](https://github.com/falcosecurity/rules/blob/main/rules/falco_rules.yaml). Its name starts with `user_known` or `known`.
2. Limit the exception to a namespace, and write down why it's normal there. Don't switch a rule off, and don't make an exception for a service's namespace.
3. Merge, and then name the commit for one environment at a time.

## Turn on Falco

1. In [`values.yaml`](../dev/values.yaml), add `falco` to the environment's line under `security`:

   ```yaml
   security:
     development:
       api: 172.28.255.240/28
       falco: "COMMIT_ID"
   ```

   Replace `COMMIT_ID` with the full ID of a commit on `main` that has this chart.
2. Merge. Then move the cluster's [pin](../README.md#how-a-service-gets-here) to the merge commit, and sync `workload-root`.
3. Test it. Open a shell in a pod that doesn't matter, and look for `Terminal shell in container` in the log.

## Upgrade

1. Run `helm pull falco --repo https://falcosecurity.github.io/charts --version VERSION`, where `VERSION` is the new version, and replace the file in `charts`.
2. Change the version in `Chart.yaml`, the image version and digest in [`values.yaml`](values.yaml), and the checksum in [`test_falco.py`](../tests/test_falco.py).
3. Read what changed in the [stable rules](https://github.com/falcosecurity/rules/releases). A new rule can report something that's normal here.
4. Merge, and then name the commit for one environment at a time, starting with `development`.

## Limits

- **It covers only our machines.** Google runs the cluster's control plane, and Falco doesn't watch it.
- **It can miss events on a very busy machine.** It then reports that it dropped some.
- **It knows patterns, not intentions.** Your own debugging looks the same as an attack.
