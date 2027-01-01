# Tetragon

This is a trial, and only development may have it.

[Falco](../falco/) reports an attack. [Tetragon](https://tetragon.io) can stop one: it ends a program as it starts. The trial answers one question: can we block attacks on a service without hurting the service?

## The policy

[`hello-world.yaml`](templates/hello-world.yaml) covers one service. Hello World runs Python and never starts another program, but an attacker who breaks in usually does. The policy stops the following programs in its pod:

- Any program that Python starts, even another Python
- Any program other than Python, whoever starts it, except the machine's own container software (`/runc`)

It can't stop an attacker who stays inside Python. It also names the exact Python version. If the base image moves to another version, the service can't start until the policy changes too.

## Modes

In [`values.yaml`](../dev/values.yaml), `mode` is one of the following:

- `monitor`: report what the policy would stop
- `enforce`: stop it

Start with `monitor`. Restart the service, release a new version, and read the log. Each line names a program that `enforce` would have stopped:

```bash
kubectl -n platform-tetragon logs daemonset/tetragon -c export-stdout
```

Don't skip this. In our trial, the first version of the policy would have stopped `/runc`, which starts everything in a pod.

If the policy stops something healthy, switch it back at once:

```bash
kubectl -n platform-tetragon exec daemonset/tetragon -c tetragon -- \
  tetra tracingpolicy set-mode --domain k8s --namespace orders hello-world monitor
```

This lasts until Tetragon restarts. Change `mode` in Git too.

## What we saw

On December 31, 2026, we tried both modes in development:

- `monitor` reported nothing during a restart and a release of a new image, and one line for each of three programs that we started on purpose.
- `enforce` ended all three at once. Meanwhile, the service answered all 49 requests. A restart and a release worked as before.
- Tetragon used 5m to 29m of CPU and up to 245 MB of memory.
- [Falco](../falco/) reports Tetragon once each time it starts, because it talks to the cluster's API.

Development stays in `monitor` until we decide whether to keep Tetragon.

## What it can do to a machine

Tetragon changes what the machine's kernel does, so whoever controls it controls the machine. A rule in the cluster allows only its exact images there. It has no path to the network except to the cluster's API, where it can read pods and policies and change nothing.
