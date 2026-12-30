"""Evaluate the clusters' admission rules on this machine.

platform-blueprints imports permitted and marked from here, so keep both working
for it. Nothing is deployed. CEL evaluation supplements a later server-side
admission test on the actual workload cluster.
"""

from copy import deepcopy

from celpy import Environment, celtypes, json_to_cel
from check import select

MARK = "argocd.argoproj.io/tracking-id"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def split(text, separator):
    """Kubernetes has this built in. cel-python does not."""
    return celtypes.ListType(celtypes.StringType(x) for x in text.split(separator))


def permitted(policy, obj, username="reviewer"):
    env = Environment()
    scope = {
        "object": json_to_cel(obj),
        "variables": celtypes.MapType({}),
        "request": json_to_cel({"userInfo": {"username": username}}),
    }

    def evaluate(expression):
        program = env.program(env.compile(expression), functions={"split": split})
        return program.evaluate(scope)

    for variable in policy.get("variables", []):
        scope["variables"][variable["name"]] = evaluate(variable["expression"])
    return all(evaluate(v["expression"]) for v in policy["validations"])


def marked(obj, app=None):
    """Copy an object and add the mark Argo CD writes on what an Application makes.

    The default is the workload's own Application, <domain>-<name>. Every
    Deployment, Service, Job and CronJob needs this mark to pass permitted.
    """
    copy = deepcopy(obj)
    metadata = copy["metadata"]
    name, domain = metadata["name"], metadata["namespace"]
    group = copy["apiVersion"].rpartition("/")[0]
    owner = app or f"{domain}-{name}"
    # Argo CD replaces whatever the service's repository wrote here.
    metadata["annotations"] = (metadata.get("annotations") or {}) | {
        MARK: f"{owner}:{group}/{copy['kind']}:{domain}/{name}"
    }
    return copy


def check_resources(rendered, workload):
    require(len(workload) == 2, "Expect exactly one Deployment and one Service")
    (deployment,) = select(workload, "Deployment")
    (service,) = select(workload, "Service")
    (app,) = [
        app
        for app in select(rendered, "Application")
        if app["metadata"]["name"] == "orders-hello-world"
    ]
    domain = app["spec"]["destination"]["namespace"]
    for resource in workload:
        name = resource["metadata"]["name"]
        require(
            resource["metadata"]["namespace"] == domain and name == "hello-world",
            "Unapproved workload target",
        )
    require(
        deployment["spec"]["replicas"] == 1, "Use one replica for the private trial"
    )
    require(
        service["spec"]["selector"].items()
        <= deployment["spec"]["template"]["metadata"]["labels"].items(),
        "Service does not target the deployment",
    )
    policies = {
        p["metadata"]["name"].split(".")[0]: p["spec"]
        for p in select(rendered, "ValidatingAdmissionPolicy")
        if p["metadata"]["name"].endswith(f".{domain}.platform.thecloudgeek.io")
    }
    for kind, obj in (("deployments", deployment), ("services", service)):
        require(
            permitted(policies[kind], marked(obj)), f"Admission check rejected {kind}"
        )
        require(
            not permitted(policies[kind], marked(obj, f"{domain}-other")),
            f"Another service's Application may make this service's {kind}",
        )
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    pod_changes = (
        {"serviceAccountName": "other"},
        {"volumes": [{"name": "data", "secret": {"secretName": "other"}}]},
        {"automountServiceAccountToken": True},
        {"containers": [dict(container, envFrom=[{"secretRef": {"name": "other"}}])]},
        {
            "containers": [
                dict(
                    container,
                    env=[
                        {
                            "name": "TOKEN",
                            "valueFrom": {
                                "secretKeyRef": {"name": "other", "key": "token"}
                            },
                        }
                    ],
                )
            ]
        },
        {"containers": [{"name": "api", "image": "example.invalid/mutable:latest"}]},
    )
    for change in pod_changes:
        copy = deepcopy(deployment)
        copy["spec"]["template"]["spec"].update(change)
        require(
            not permitted(policies["deployments"], marked(copy)),
            f"Unexpectedly permitted {change}",
        )
    for change in (
        {"type": "LoadBalancer"},
        {"type": "NodePort"},
        {"externalIPs": ["192.0.2.3"]},
    ):
        copy = deepcopy(service)
        copy["spec"].update(change)
        require(
            not permitted(policies["services"], marked(copy)),
            f"Unexpectedly permitted {change}",
        )
