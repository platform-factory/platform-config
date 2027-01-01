"""Review one rendered workload locally. Never render or deploy it here."""

import argparse
import re
import sys

import yaml
from secret_refs import check_pod, reserved

LABEL = "app.kubernetes.io/name"
KINDS = {
    "http": {"Deployment": "apps/v1", "Service": "v1"},
    "worker": {"Deployment": "apps/v1"},
    "job": {"Job": "batch/v1"},
    "cronjob": {"CronJob": "batch/v1"},
}
MAX_BYTES = 65536


def require(ok, message):
    if not ok:
        raise ValueError(message)


class StrictLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        require(not self.check_event(yaml.AliasEvent), "YAML aliases are unsupported")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        require(
            all(k.tag == "tag:yaml.org,2002:str" for k, _ in node.value),
            "Use plain string keys without YAML merges",
        )
        result = super().construct_mapping(node, deep=deep)
        require(len(result) == len(node.value), "Expected unique string keys")
        return result


def fields(obj, path, required, optional=""):
    keys = set(required.split())
    require(
        isinstance(obj, dict) and keys <= obj.keys() <= keys.union(optional.split()),
        f"Unexpected or missing fields in {path}. Required: {required}. Optional: {optional or 'none'}",
    )
    return obj


def integer(value, low, high, field):
    require(
        type(value) is int and low <= value <= high,
        f"Expected {low}..{high} for {field}",
    )


def resources(spec):
    fields(spec, "resources", "requests limits")
    for key in spec:
        fields(spec[key], key, "cpu memory")
    for key, unit, ceiling in (("cpu", "m", 1000), ("memory", "Mi", 1024)):
        values = []
        for section in ("requests", "limits"):
            raw = spec[section][key]
            require(
                isinstance(raw, str) and re.fullmatch(r"[1-9][0-9]{0,3}" + unit, raw),
                f"Use a positive {key} amount in {unit} for {section}",
            )
            values.append(int(raw[: -len(unit)]))
        require(
            values[0] <= values[1] <= ceiling,
            f"Require {key} request <= limit <= {ceiling}{unit}",
        )


def environment(env, kind, namespace, name):
    """Accept plain settings only. A secret arrives as an approved mount instead."""
    require(isinstance(env, list), "Expected a list of environment settings")
    seen = set()
    for row in env:
        fields(row, "environment setting", "name value")
        key = row["name"]
        require(
            isinstance(key, str) and re.fullmatch("[A-Z][A-Z0-9_]*", key),
            "Use capital letters, digits and _ in a setting name",
        )
        require(isinstance(row["value"], str), f"Quote the value of {key}")
        require(key not in seen, f"{key} is set twice")
        seen.add(key)
    # check_pod limits the value. It does not see the workload type.
    require(
        "PF_TELEMETRY" not in seen
        or (namespace, name, kind) == ("orders", "hello-world", "http"),
        "Only the Hello World HTTP service may set PF_TELEMETRY",
    )


def pod_template(template, name, image, kind, namespace, declarations):
    fields(template, "template", "metadata spec")
    require(
        template["metadata"] == {"labels": {LABEL: name}},
        "Unexpected pod labels or metadata",
    )
    batch = kind in ("job", "cronjob")
    http = kind == "http"
    pod = fields(
        template["spec"],
        "pod",
        "serviceAccountName automountServiceAccountToken securityContext containers"
        + (" terminationGracePeriodSeconds" if http else ""),
        "restartPolicy volumes" if declarations else "restartPolicy",
    )
    require(
        pod["serviceAccountName"] == name
        and pod["automountServiceAccountToken"] is False,
        "Use the approved workload account with token automount disabled",
    )
    require(
        pod.get("restartPolicy", "Always") == ("Never" if batch else "Always"),
        "Invalid restart policy",
    )
    if http:
        # The 60 second pause below, plus 30 seconds for the service to shut down.
        integer(
            pod["terminationGracePeriodSeconds"],
            90,
            90,
            "terminationGracePeriodSeconds",
        )
    security = fields(
        pod["securityContext"], "pod security", "runAsNonRoot seccompProfile"
    )
    require(
        security["runAsNonRoot"] is True
        and security["seccompProfile"] == {"type": "RuntimeDefault"},
        "Require non-root and RuntimeDefault seccomp",
    )
    containers = pod["containers"]
    require(
        isinstance(containers, list) and len(containers) == 1,
        "Expect exactly one container",
    )
    extra = " ports readinessProbe lifecycle" if http else ""
    c = fields(
        containers[0],
        "container",
        "name image securityContext resources" + extra,
        "command env volumeMounts" if declarations else "command env",
    )
    # One image can hold several programs. The command says which one this workload runs.
    if "command" in c:
        require(
            isinstance(c["command"], list)
            and c["command"]
            and all(isinstance(word, str) and word for word in c["command"]),
            "Write the command as a list of words",
        )
    environment(c.get("env", []), kind, namespace, name)
    check_pod(pod, namespace, name, declarations)
    require(c["image"] == image, "Image differs from the approved image")
    require(
        isinstance(c["name"], str)
        and re.fullmatch("[a-z][a-z0-9-]{0,61}[a-z0-9]|[a-z]", c["name"]),
        "Invalid container name",
    )
    sc = fields(
        c["securityContext"],
        "container security",
        "allowPrivilegeEscalation readOnlyRootFilesystem capabilities",
        "privileged",
    )
    require(
        sc["allowPrivilegeEscalation"] is False
        and sc.get("privileged", False) is False
        and sc["readOnlyRootFilesystem"] is True
        and sc["capabilities"] == {"drop": ["ALL"]},
        "Require a read-only container without privileges or capabilities",
    )
    resources(c["resources"])
    if http:
        require(
            c["ports"] == [{"name": "http", "containerPort": 8080}]
            and c["readinessProbe"]
            == {"httpGet": {"path": "/healthz", "port": "http"}},
            "Expected HTTP on 8080 and /healthz readiness",
        )
        # Without this pause, visitors get errors for a few seconds in every release.
        pause = fields(c["lifecycle"], "lifecycle", "preStop")
        pause = fields(pause["preStop"], "preStop", "sleep")
        pause = fields(pause["sleep"], "sleep", "seconds")
        integer(pause["seconds"], 60, 60, "preStop sleep seconds")


def job_template(spec):
    fields(
        spec,
        "job",
        "template backoffLimit activeDeadlineSeconds",
        "parallelism completions",
    )
    for key in ("parallelism", "completions"):
        integer(spec.get(key, 1), 1, 1, key)
    integer(spec["backoffLimit"], 0, 3, "backoffLimit")
    integer(spec["activeDeadlineSeconds"], 1, 3600, "activeDeadlineSeconds")
    return spec["template"]


def schedule(value):
    parts = value.split() if isinstance(value, str) else []
    require(len(parts) == 5, "Expected a five-field schedule")
    for token, low, high in zip(
        parts, (0, 0, 1, 1, 0), (59, 23, 31, 12, 6), strict=True
    ):
        if token == "*":
            continue
        require(
            re.fullmatch(r"(?:[*]/)?[0-9]{1,2}", token),
            "Each schedule field should be an integer, * or */N",
        )
        if token.startswith("*/"):
            integer(int(token[2:]), 1, high, "schedule step")
        else:
            integer(int(token), low, high, "schedule field")


def review(data, kind, namespace, name, image, *, declarations=()):
    require(0 < len(data) <= MAX_BYTES, "Expected at most 64 KiB of rendered YAML")
    # The name in the cluster is <service>, or <service>--<workload>.
    slug = r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*"
    require(
        len(namespace) <= 40
        and re.fullmatch(slug, namespace)
        and len(name) <= 51
        and re.fullmatch(f"{slug}(?:--{slug})?", name),
        "Invalid approved name or namespace",
    )
    require(not reserved(namespace), "Reserved namespace")
    require(
        re.fullmatch(
            r"[a-z0-9][a-z0-9.-]+(?:/[a-z0-9][a-z0-9._-]*)+/"
            + re.escape(name.split("--")[0])
            + r"(?:@sha256:[a-f0-9]{64}|:[0-9a-f]{12}-[0-9]{8}T[0-9]{6}Z(?:@sha256:[a-f0-9]{64})?)",
            image,
        ),
        "Expected the approved repository with a release tag, a SHA-256 digest, or a tag followed by a digest",
    )
    objects = {}
    try:
        for obj in yaml.load_all(data, Loader=StrictLoader):
            fields(obj, "document", "apiVersion kind metadata spec")
            key = obj["kind"]
            require(
                isinstance(key, str)
                and key not in objects
                and KINDS[kind].get(key) == obj["apiVersion"],
                f"Unexpected, duplicate or unsupported resource for {kind}",
            )
            require(
                obj["metadata"] == {"name": name, "namespace": namespace},
                "Unexpected identity or metadata",
            )
            objects[key] = obj["spec"]
    except (yaml.YAMLError, RecursionError, UnicodeError) as exc:
        raise ValueError("Invalid rendered YAML") from exc
    require(objects.keys() == KINDS[kind].keys(), f"Incomplete {kind} bundle")
    labels = {LABEL: name}
    if kind == "http":
        service = {
            "type": "ClusterIP",
            "selector": labels,
            "ports": [{"name": "http", "port": 80, "targetPort": "http"}],
        }
        require(
            objects["Service"] == service,
            "Expected the matching private ClusterIP Service",
        )
    if kind in ("http", "worker"):
        deploy = fields(
            objects["Deployment"], "deployment", "replicas selector template"
        )
        integer(deploy["replicas"], 1, 1, "replicas")
        require(
            deploy["selector"] == {"matchLabels": labels},
            "Deployment selector differs from workload",
        )
        template = deploy["template"]
    elif kind == "job":
        template = job_template(objects["Job"])
    else:
        cron = fields(
            objects["CronJob"], "cronjob", "schedule concurrencyPolicy jobTemplate"
        )
        require(cron["concurrencyPolicy"] == "Forbid", "Overlapping runs are forbidden")
        schedule(cron["schedule"])
        template = job_template(
            fields(cron["jobTemplate"], "jobTemplate", "spec")["spec"]
        )
    pod_template(template, name, image, kind, namespace, declarations)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=KINDS, required=True)
    parser.add_argument("--namespace", required=True)
    parser.add_argument(
        "--name", required=True, help="Approved workload and service account name"
    )
    parser.add_argument(
        "--image",
        required=True,
        help="Independently approved repository:tag, repository@sha256 digest, or repository:tag@sha256 digest",
    )
    args = parser.parse_args()
    try:
        review(sys.stdin.buffer.read(MAX_BYTES + 1), **vars(args))
    except ValueError as exc:
        parser.exit(1, f"Review failed: {exc}\n")
    print(f"Local review passed for {args.kind} {args.namespace}/{args.name}")


if __name__ == "__main__":
    main()
