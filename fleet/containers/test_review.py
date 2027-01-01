"""Synthetic data only, with no Kubernetes commands or repository access."""

import unittest

import yaml
from review import LABEL, MAX_BYTES, review
from secret_refs import check_pod, references

NAME = "workload"
NAMESPACE = "orders"
IMAGE = "us-central1-docker.pkg.dev/example/workloads/workload@sha256:" + "a" * 64


def resources(kind, name, namespace, image):
    """Build a sample of each type with the settings the workload chart fixes."""

    def document(api, resource, spec):
        return {
            "apiVersion": api,
            "kind": resource,
            "metadata": {"name": name, "namespace": namespace},
            "spec": spec,
        }

    container = {
        "name": "main",
        "image": image,
        "securityContext": {
            "readOnlyRootFilesystem": True,
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
        },
        "resources": {
            "requests": {"cpu": "50m", "memory": "96Mi"},
            "limits": {"cpu": "250m", "memory": "256Mi"},
        },
    }
    pod = {
        "containers": [container],
        "serviceAccountName": name,
        "automountServiceAccountToken": False,
        "securityContext": {
            "runAsNonRoot": True,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
    }
    template = {"metadata": {"labels": {LABEL: name}}, "spec": pod}
    if kind in ("http", "worker"):
        deployment = {
            "replicas": 1,
            "template": template,
            "selector": {"matchLabels": {LABEL: name}},
        }
        docs = [document("apps/v1", "Deployment", deployment)]
        if kind == "http":
            pod["terminationGracePeriodSeconds"] = 90
            container["ports"] = [{"name": "http", "containerPort": 8080}]
            container["readinessProbe"] = {
                "httpGet": {"path": "/healthz", "port": "http"}
            }
            container["lifecycle"] = {"preStop": {"sleep": {"seconds": 60}}}
            service = {
                "type": "ClusterIP",
                "selector": {LABEL: name},
                "ports": [{"name": "http", "port": 80, "targetPort": "http"}],
            }
            docs.append(document("v1", "Service", service))
        return docs
    pod["restartPolicy"] = "Never"
    job = {"template": template, "backoffLimit": 1, "activeDeadlineSeconds": 300}
    if kind == "job":
        return [document("batch/v1", "Job", job)]
    cron = {
        "schedule": "0 2 * * *",
        "concurrencyPolicy": "Forbid",
        "jobTemplate": {"spec": job},
    }
    return [document("batch/v1", "CronJob", cron)]


def fixture(kind, name=NAME, namespace=NAMESPACE, image=IMAGE):
    docs = resources(kind, name, namespace, image)
    spec = docs[0]["spec"]
    if kind == "cronjob":
        spec = spec["jobTemplate"]["spec"]
    pod = spec["template"]["spec"]
    return docs, pod


def check(kind, docs, image=IMAGE):
    review(yaml.safe_dump_all(docs).encode(), kind, NAMESPACE, NAME, image)


class ReviewTests(unittest.TestCase):
    kinds = ("http", "worker", "job", "cronjob")

    def test_telemetry_mode_matches_the_approved_client_mount(self):
        name = "hello-world"
        image = IMAGE.replace("/workload@", "/hello-world@")
        for names, mode, expected in (
            (["hello-world-otlp"], "mtls", True),
            (["hello-world-app", "hello-world-otlp"], "mtls", True),
            (["hello-world-otlp"], "enabled", False),
            (["hello-world-otlp"], None, False),
            (["hello-world-app"], "mtls", False),
            ([], "mtls", False),
        ):
            with self.subTest(names=names, mode=mode):
                docs, pod = fixture("http", name, NAMESPACE, image)
                if names:
                    volumes, mounts = references(NAMESPACE, name, names)
                    pod["volumes"] = volumes
                    pod["containers"][0]["volumeMounts"] = mounts
                if mode:
                    pod["containers"][0]["env"] = [
                        {"name": "PF_TELEMETRY", "value": mode}
                    ]
                args = (
                    yaml.safe_dump_all(docs).encode(),
                    "http",
                    NAMESPACE,
                    name,
                    image,
                )
                if expected:
                    review(*args, declarations=names)
                    check_pod(pod, NAMESPACE, name, names)
                else:
                    with self.assertRaises(ValueError):
                        review(*args, declarations=names)
                    with self.assertRaises(ValueError):
                        check_pod(pod, NAMESPACE, name, names)

    def test_no_mounts_in_platform_namespaces(self):
        for domain in (
            "kyverno",
            "cert-manager",
            "edge",
            "istio-system",
            "kgateway-test",
        ):
            with self.subTest(domain=domain), self.assertRaises(ValueError):
                references(domain, "api", ["api-app"])

    def test_telemetry_switch_is_specific_to_the_orders_http_fixture(self):
        switch = {"name": "PF_TELEMETRY", "value": "enabled"}
        for kind, domain, name, env, allowed in (
            ("http", "orders", "hello-world", [switch], True),
            ("worker", "orders", "hello-world", [switch], False),
            ("http", "payments", "hello-world", [switch], False),
            ("http", "orders", "different", [switch], False),
            ("http", "orders", "hello-world", [dict(switch, value="other")], False),
            (
                "http",
                "orders",
                "hello-world",
                [switch, dict(switch, name="OTHER")],
                False,
            ),
            ("http", "orders", "hello-world", [dict(switch, valueFrom={})], False),
        ):
            with self.subTest(kind=kind, domain=domain, name=name, env=env):
                image = IMAGE.replace("/workload@", f"/{name}@")
                documents, pod = fixture(kind, name, domain, image)
                pod["containers"][0]["env"] = env
                args = (
                    yaml.safe_dump_all(documents).encode(),
                    kind,
                    domain,
                    name,
                    image,
                )
                if allowed:
                    review(*args)
                else:
                    with self.assertRaises(ValueError):
                        review(*args)

    def test_one_registered_workload(self):
        for kind in self.kinds:
            with self.subTest(kind=kind):
                docs, _ = fixture(kind)
                check(kind, docs[::-1])

    def test_a_workload_of_a_service_uses_the_image_of_the_service(self):
        own = "us-central1-docker.pkg.dev/example/workloads/checkout@sha256:" + "a" * 64
        for kind in self.kinds:
            for name, image, allowed in (
                ("checkout--api", own, True),
                ("checkout", own, True),
                ("checkout--api", own.replace("/checkout@", "/checkout--api@"), False),
                ("checkout--api", own.replace("/checkout@", "/api@"), False),
                ("checkout-api", own, False),
                ("checkout--", own, False),
                ("checkout--api--x", own, False),
                ("checkout--" + "a" * 42, own, False),
            ):
                with self.subTest(kind=kind, name=name, image=image):
                    docs, _ = fixture(kind, name, image=image)
                    arguments = (yaml.safe_dump_all(docs).encode(), kind, NAMESPACE, name, image)
                    if allowed:
                        review(*arguments)
                    else:
                        with self.assertRaises(ValueError):
                            review(*arguments)

    def test_a_command_is_a_list_of_words(self):
        for command, allowed in (
            (["python", "worker.py"], True),
            ([], False),
            ("python worker.py", False),
            (["python", 3], False),
            (["python", ""], False),
            (None, False),
        ):
            for kind in self.kinds:
                with self.subTest(kind=kind, command=command):
                    docs, pod = fixture(kind)
                    pod["containers"][0]["command"] = command
                    if allowed:
                        check(kind, docs)
                    else:
                        with self.assertRaises(ValueError):
                            check(kind, docs)

    def test_boundaries_for_every_controller(self):
        for kind in self.kinds:
            for group, change in (
                ("metadata", {"namespace": "payments"}),
                ("metadata", {"name": "another"}),
                ("metadata", {"annotations": {"argocd.argoproj.io/hook": "PreSync"}}),
                ("pod", {"hostNetwork": True}),
                ("pod", {"hostPID": True}),
                ("pod", {"serviceAccountName": "admin"}),
                ("pod", {"automountServiceAccountToken": True}),
                ("pod", {"initContainers": [{"name": "setup"}]}),
                ("pod", {"imagePullSecrets": [{"name": "private"}]}),
                ("pod", {"volumes": [{"hostPath": {"path": "/"}}]}),
                ("pod", {"volumes": [{"secret": {"secretName": "private"}}]}),
                ("security", {"runAsNonRoot": False}),
                ("security", {"seccompProfile": {"type": "Unconfined"}}),
                ("container", {"image": IMAGE[:-1] + "b"}),
                ("container", {"image": "example.invalid/workload:latest"}),
                ("container", {"envFrom": [{"secretRef": {"name": "private"}}]}),
                (
                    "container",
                    {
                        "env": [
                            {
                                "name": "TOKEN",
                                "valueFrom": {
                                    "secretKeyRef": {"name": "private", "key": "token"}
                                },
                            }
                        ]
                    },
                ),
                ("container", {"volumeMounts": [{"mountPath": "/host"}]}),
                ("container", {"ports": [{"hostPort": 9999}]}),
                ("permissions", {"privileged": True}),
                ("permissions", {"capabilities": {"add": ["NET_ADMIN"]}}),
                ("permissions", {"allowPrivilegeEscalation": True}),
                ("permissions", {"readOnlyRootFilesystem": False}),
                ("limits", {"cpu": "0m"}),
                ("limits", {"memory": "4096Mi"}),
                ("requests", {"cpu": "500m"}),
            ):
                docs, pod = fixture(kind)
                c = pod["containers"][0]
                targets = {
                    "metadata": docs[0]["metadata"],
                    "pod": pod,
                    "security": pod["securityContext"],
                    "container": c,
                    "permissions": c["securityContext"],
                    **c["resources"],
                }
                targets[group].update(change)
                with (
                    self.subTest(kind=kind, change=change),
                    self.assertRaises(ValueError),
                ):
                    check(kind, docs)

    def test_image_is_a_release_tag_or_a_digest(self):
        repository = IMAGE.split("@")[0]
        tag = ":a1b2c3d4e5f6-20260101T090000Z"
        digest = "@sha256:" + "a" * 64
        for suffix, allowed in (
            (tag, True),
            (digest, True),
            ("", False),
            (":latest", False),
            (":unpublished", False),
            (":a1b2c3d4e5f6", False),
            (":A1B2C3D4E5F6-20260101T090000Z", False),
            (tag + "-extra", False),
            (tag + "\n", False),
            (tag + digest, True),
            (tag + digest + "0", False),
            (tag + digest[:-1], False),
            (digest + tag, False),
            (":latest" + digest, False),
            (digest[:-1], False),
            ("-other" + tag, False),
        ):
            for kind in self.kinds:
                with self.subTest(kind=kind, suffix=suffix):
                    docs, _ = fixture(kind, image=repository + suffix)
                    if allowed:
                        check(kind, docs, repository + suffix)
                    else:
                        with self.assertRaises(ValueError):
                            check(kind, docs, repository + suffix)
        docs, _ = fixture("http", image=repository + tag)
        for other in (IMAGE, repository + tag.replace("0900", "0901")):
            with self.subTest(other=other), self.assertRaises(ValueError):
                check("http", docs, other)

    def test_plain_settings(self):
        plain = {"name": "LOG_LEVEL", "value": "info"}
        source = {"configMapKeyRef": {"name": "settings", "key": "level"}}
        for env, allowed in (
            ([plain], True),
            ([plain, {"name": "RETRIES", "value": "3"}], True),
            ([{"name": "LOG_LEVEL", "valueFrom": source}], False),
            ([dict(plain, valueFrom=source)], False),
            ([dict(plain, valueFrom=None)], False),
            ([dict(plain, extra="x")], False),
            ([{"name": "LOG_LEVEL"}], False),
            ([dict(plain, value=3)], False),
            ([dict(plain, value=None)], False),
            ([dict(plain, name="log-level")], False),
            ([dict(plain, name=1)], False),
            ([plain, dict(plain, value="debug")], False),
            ([plain, {"name": "PF_TELEMETRY", "value": "enabled"}], False),
            (["LOG_LEVEL=info"], False),
            ({"LOG_LEVEL": "info"}, False),
            (None, False),
        ):
            for kind in self.kinds:
                with self.subTest(kind=kind, env=env):
                    docs, pod = fixture(kind)
                    pod["containers"][0]["env"] = env
                    if allowed:
                        check(kind, docs)
                    else:
                        with self.assertRaises(ValueError):
                            check(kind, docs)

    def test_http_pauses_before_shutdown(self):
        pause = {"preStop": {"sleep": {"seconds": 60}}}
        for lifecycle in (
            None,
            {},
            {"preStop": {"sleep": {"seconds": 59}}},
            {"preStop": {"sleep": {"seconds": 61}}},
            {"preStop": {"sleep": {"seconds": "60"}}},
            {"preStop": {"exec": {"command": ["sleep", "60"]}}},
            {"preStop": dict(pause["preStop"], exec={"command": ["id"]})},
            dict(pause, postStart={"exec": {"command": ["id"]}}),
        ):
            docs, pod = fixture("http")
            pod["containers"][0]["lifecycle"] = lifecycle
            with self.subTest(lifecycle=lifecycle), self.assertRaises(ValueError):
                check("http", docs)
        for seconds in (None, 0, 30, 89, 91, "90", 90.0):
            docs, pod = fixture("http")
            pod["terminationGracePeriodSeconds"] = seconds
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                check("http", docs)
        docs, pod = fixture("http")
        del pod["containers"][0]["lifecycle"]
        with self.assertRaises(ValueError):
            check("http", docs)
        docs, pod = fixture("http")
        del pod["terminationGracePeriodSeconds"]
        with self.assertRaises(ValueError):
            check("http", docs)
        for kind in ("worker", "job", "cronjob"):
            docs, pod = fixture(kind)
            pod["containers"][0]["lifecycle"] = pause
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                check(kind, docs)
            docs, pod = fixture(kind)
            pod["terminationGracePeriodSeconds"] = 90
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                check(kind, docs)

    def test_missing_limit_and_extra_container(self):
        docs, pod = fixture("job")
        del pod["containers"][0]["resources"]["limits"]["cpu"]
        with self.assertRaises(ValueError):
            check("job", docs)
        docs, pod = fixture("worker")
        pod["containers"].append({"name": "second", "image": IMAGE})
        with self.assertRaises(ValueError):
            check("worker", docs)

    def test_no_other_resources(self):
        docs, _ = fixture("worker")
        for resource in (
            "Service",
            "Secret",
            "Pod",
            "ComputeInstance",
            "ComputeNetwork",
            "CloudFunctionsFunction",
            "NetworkPolicy",
            "RoleBinding",
            "ServiceAccount",
            "List",
            "Deployment",
        ):
            extra = dict(docs[0], kind=resource)
            with self.subTest(resource=resource), self.assertRaises(ValueError):
                check("worker", docs + [extra])

    def test_private_service_only(self):
        for change in (
            {"type": "LoadBalancer"},
            {"type": "NodePort"},
            {"externalIPs": ["192.0.2.1"]},
            {"selector": {LABEL: "other"}},
        ):
            docs, _ = fixture("http")
            docs[1]["spec"].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                check("http", docs)
        with self.assertRaises(ValueError):
            check("http", docs[:1])

    def test_job_bounds(self):
        docs, _ = fixture("cronjob")
        docs[0]["spec"]["schedule"] = "*/15 * * * 3"
        check("cronjob", docs)
        for change in (
            {"activeDeadlineSeconds": 0},
            {"backoffLimit": 99},
            {"parallelism": True},
        ):
            docs, _ = fixture("job")
            docs[0]["spec"].update(change)
            with self.assertRaises(ValueError):
                check("job", docs)
        for change in (
            {"concurrencyPolicy": "Allow"},
            {"schedule": "65 25 * * *"},
            {"schedule": ""},
            {"schedule": "*/0 * * * *"},
        ):
            docs, _ = fixture("cronjob")
            docs[0]["spec"].update(change)
            with self.assertRaises(ValueError):
                check("cronjob", docs)

    def test_invalid_or_ambiguous_input(self):
        docs, pod = fixture("worker")
        raw = yaml.safe_dump_all(docs)
        for data in (
            b"",
            b"x" * (MAX_BYTES + 1),
            b"[]",
            b"x: &x [*x]",
            raw.replace(
                "namespace: orders", "namespace: other\n  namespace: orders"
            ).encode(),
        ):
            with self.assertRaises(ValueError):
                review(data, "worker", NAMESPACE, NAME, IMAGE)
        for namespace in ("default", "argocd", "kube-system", "platform-internal"):
            with self.subTest(namespace=namespace), self.assertRaises(ValueError):
                review(
                    raw.replace(
                        "namespace: orders", "namespace: " + namespace
                    ).encode(),
                    "worker",
                    namespace,
                    NAME,
                    IMAGE,
                )
        pod["containers"][0]["image"] = "untrusted:latest"
        with self.assertRaises(ValueError):
            check("worker", docs, image="untrusted:latest")


if __name__ == "__main__":
    unittest.main()
