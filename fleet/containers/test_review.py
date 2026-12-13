"""Synthetic data only, with no Kubernetes commands or repository access."""

import unittest

import yaml
from review import LABEL, MAX_BYTES, review

NAME = "workload"
NAMESPACE = "orders"
IMAGE = "us-central1-docker.pkg.dev/example/workloads/workload@sha256:" + "a" * 64


def fixture(kind, name=NAME, namespace=NAMESPACE, image=IMAGE):
    # Return the nested pod as well, so the same negative cases exercise every controller.
    def document(api, resource, spec):
        return {
            "apiVersion": api,
            "kind": resource,
            "metadata": {"name": name, "namespace": namespace},
            "spec": spec,
        }

    c = {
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
        "containers": [c],
        "serviceAccountName": name,
        "automountServiceAccountToken": False,
        "securityContext": {
            "runAsNonRoot": True,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
    }
    template = {"metadata": {"labels": {LABEL: name}}, "spec": pod}
    if kind in ("http", "worker"):
        docs = [
            document(
                "apps/v1",
                "Deployment",
                {
                    "replicas": 1,
                    "template": template,
                    "selector": {"matchLabels": {LABEL: name}},
                },
            )
        ]
        if kind == "http":
            c["ports"] = [{"name": "http", "containerPort": 8080}]
            c["readinessProbe"] = {"httpGet": {"path": "/healthz", "port": "http"}}
            docs.append(
                document(
                    "v1",
                    "Service",
                    {
                        "type": "ClusterIP",
                        "selector": {LABEL: name},
                        "ports": [{"name": "http", "port": 80, "targetPort": "http"}],
                    },
                )
            )
    else:
        pod["restartPolicy"] = "Never"
        job = {"template": template, "backoffLimit": 1, "activeDeadlineSeconds": 300}
        docs = [document("batch/v1", "Job", job)]
        if kind == "cronjob":
            docs = [
                document(
                    "batch/v1",
                    "CronJob",
                    {
                        "schedule": "0 2 * * *",
                        "concurrencyPolicy": "Forbid",
                        "jobTemplate": {"spec": job},
                    },
                )
            ]
    return docs, pod


def check(kind, docs, image=IMAGE):
    review(yaml.safe_dump_all(docs).encode(), kind, NAMESPACE, NAME, image)


class ReviewTests(unittest.TestCase):
    kinds = ("http", "worker", "job", "cronjob")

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
                ("container", {"env": [{"name": "TOKEN", "value": "example"}]}),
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
