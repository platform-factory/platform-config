"""Ask this cluster's own rules a few questions, over and over, and say what they answered.

Every question is a dry run: the cluster answers as if it were real, then changes nothing.

passed    Every rule accepted the valid request and refused the invalid one.
failed    A rule gave the wrong answer three times in a row.
unknown   A question got no clear answer. This never leads to a restore.

With RESTORE on, a failed new version is replaced once by the last version that passed here.
"""

import json
import os
import signal
import ssl
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

TOKEN = Path("/var/run/secrets/kubernetes.io/serviceaccount")
ROOT = "/apis/argoproj.io/v1alpha1/namespaces/argocd/applications/workload-root"
STATE = "/api/v1/namespaces/platform-checker/configmaps/checker-state"
MERGE, PATCH = "application/merge-patch+json", "application/json-patch+json"

EVERY = 30  # seconds between rounds
TRIES, PAUSE = 3, 10  # a wrong answer counts after 3 tries, 10 seconds apart
# The API servers take a moment to pick up a changed rule. Until then the old rule still
# answers, so a new version counts as passed only this long after its sync ended.
SETTLE = 120
STARTS = 3  # how often to try to start the one restore, if the API does not answer

# Our rules end in this. The checker's own limit does not, so it can never pass for one.
OURS = ".platform.thecloudgeek.io"
VALID = {"metadata": {"annotations": {"platform.thecloudgeek.io/question": "valid"}}}
INVALID = {
    "deployments": [
        {
            "op": "replace",
            "path": "/spec/template/spec/containers/0/image",
            "value": "registry.invalid/refused:question",
        }
    ],
    # Send its traffic to another workload. Only our rule refuses this. Google's clusters refuse
    # some other bad requests by themselves, and then we would not learn what our rule says.
    "services": [
        {
            "op": "replace",
            "path": "/spec/selector/app.kubernetes.io~1name",
            "value": "refused-question",
        }
    ],
}


class Unknown(Exception):
    """No clear answer. The reason goes in the log."""


def call(method, path, body=None, kind="application/json"):
    """Return the HTTP status and the JSON answer from the Kubernetes API."""
    host = os.environ["KUBERNETES_SERVICE_HOST"]
    request = Request(
        f"https://{host}:{os.environ['KUBERNETES_SERVICE_PORT']}{path}",
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Content-Type": kind,
            "Authorization": "Bearer " + (TOKEN / "token").read_text().strip(),
        },
    )
    trust = ssl.create_default_context(cafile=str(TOKEN / "ca.crt"))
    try:
        with urlopen(request, context=trust, timeout=10) as answer:
            return answer.status, json.load(answer)
    except HTTPError as error:
        try:
            return error.code, json.load(error)
        except ValueError:
            return error.code, {"message": f"HTTP {error.code}"}
    except (OSError, ValueError) as error:
        raise Unknown(f"the Kubernetes API did not answer: {error}") from None


def read(path):
    status, body = call("GET", path)
    if status != 200:
        raise Unknown(f"could not read {path.rsplit('/', 1)[1]}: {body.get('message')}")
    return body


def ask(resource, target, body, kind):
    """Return "accepted" or "refused". Anything else is unknown."""
    group = "/apis/apps/v1" if resource == "deployments" else "/api/v1"
    path = f"{group}/namespaces/{target['namespace']}/{resource}/{target['name']}?dryRun=All"
    status, answer = call("PATCH", path, body, kind)
    if status == 200:
        return "accepted"
    message = str(answer.get("message", ""))
    rule = message.partition("ValidatingAdmissionPolicy '")[2].partition("'")[0]
    if rule.endswith(OURS) and "denied request" in message:
        return "refused"
    raise Unknown(f"{resource} question got HTTP {status}: {message[:300]}")


def wrong_answers(targets):
    wrong = []
    for target in targets:
        for resource, invalid in INVALID.items():
            name = f"{resource} rule in {target['namespace']}"
            if ask(resource, target, VALID, MERGE) == "refused":
                wrong.append(f"the {name} refused a valid request")
            if ask(resource, target, invalid, PATCH) == "accepted":
                wrong.append(f"the {name} accepted an invalid request")
    return wrong


def judge(targets):
    """Return the wrong answers, but only if they were wrong every time."""
    wrong = wrong_answers(targets)
    for _ in range(TRIES - 1):
        if not wrong:
            return []
        time.sleep(PAUSE)
        again = wrong_answers(targets)
        if not again:
            raise Unknown("the answers changed between two tries")
        wrong = again
    return wrong


def last_sync(root):
    """Return how the sync of the current version ended, and when. None if it has not ended."""
    pin = root["spec"]["source"]["targetRevision"]
    done = root.get("status", {}).get("operationState", {})
    asked = done.get("syncResult", {}).get("revision") or done.get("operation", {}).get(
        "sync", {}
    ).get("revision")
    if root.get("operation") or not done.get("finishedAt") or asked != pin:
        return None
    ended = datetime.fromisoformat(done["finishedAt"].replace("Z", "+00:00"))
    return done["phase"], ended


def load():
    """Return what earlier rounds wrote down, and the object it is kept in."""
    kept = read(STATE)
    state = json.loads(kept.get("data", {}).get("state") or '{"passed": "", "restores": {}}')
    return state, kept


def save(state, kept):
    # Sending the version we read back makes this fail if anything else wrote in between.
    kept["data"] = {"state": json.dumps(state, indent=1, sort_keys=True)}
    status, answer = call("PUT", STATE, kept)
    if status != 200:
        raise Unknown(f"could not write checker-state: {answer.get('message')}")
    return answer


def restore(root, bad, good):
    """Ask Argo CD to run the good version. Only the version changes, never a setting."""
    paths = ["/spec/source/targetRevision"]
    if "publicRoutes" in root["spec"]["source"].get("helm", {}).get("valuesObject", {}):
        # Production's public addresses use the same version.
        paths.append("/spec/source/helm/valuesObject/publicRoutes/revision")
    change = [{"op": "test", "path": p, "value": bad} for p in paths]
    change += [{"op": "replace", "path": p, "value": good} for p in paths]
    change.append(
        {
            "op": "add",
            "path": "/operation",
            "value": {
                "initiatedBy": {"username": "platform-checker"},
                "retry": {"limit": 2, "backoff": {"duration": "15s"}},
                "sync": {"revision": good},
            },
        }
    )
    status, answer = call("PATCH", ROOT, change, PATCH)
    if status != 200:
        raise Unknown(f"could not start the restore: {str(answer.get('message'))[:300]}")


def look(targets, may_restore, say):
    """One round. It reports through say(result, version, text)."""
    root = read(ROOT)
    pin = root["spec"]["source"]["targetRevision"]
    ended = last_sync(root)
    if ended is None:
        return say("waiting", pin, "This version has not finished syncing.")
    phase, when = ended
    state, kept = load()
    wrong = judge(targets)
    # A restore that has reached the cluster and still needs its one repeat test.
    retest = next(
        (r for r in state["restores"].values() if r["to"] == pin and not r["result"]), None
    )

    if not wrong:
        if phase != "Succeeded":
            return say("unfinished", pin, f"The rules answer correctly, but the sync ended as {phase}.")
        if retest:
            say("restored", pin, "The earlier version is back and its rules answer correctly.")
            retest["result"] = "passed"
            save(state, kept)
        elif state["passed"] != pin and (datetime.now(UTC) - when).total_seconds() >= SETTLE:
            state["passed"] = pin
            save(state, kept)
        return say("passed", pin, "Every rule accepted a valid request and refused an invalid one.")

    found = "; ".join(wrong)
    if retest:
        say(
            "restore-failed",
            pin,
            f"The earlier version is back, but {found}. Nothing more happens by itself. "
            "Look for a rule that the bad version added: a restore leaves it in place.",
        )
        retest["result"] = "failed"
        save(state, kept)
        return None
    if pin == state["passed"]:
        return say("failed", pin, f"{found}. This version passed before, so a restore would not help.")
    good = state["passed"]
    if not good:
        return say("failed", pin, f"{found}. No version has passed here yet, so there is none to restore.")
    if not may_restore:
        return say("failed", pin, f"{found}. Restore is off here. It would have gone back to {good}.")
    tried = state["restores"].get(pin, {"to": good, "starts": 0, "result": ""})
    if tried["result"]:
        return say("failed", pin, f"{found}. It was already replaced once, so a person must decide.")
    if tried["starts"] >= STARTS:
        return say("failed", pin, f"{found}. The restore did not start after {STARTS} tries, so a person must act.")

    # Write it down first. After a restart, this is how the next round knows.
    tried["starts"] += 1
    state["restores"][pin] = tried
    save(state, kept)
    say("restoring", pin, f"{found}. Going back to {tried['to']}.")
    return restore(root, pin, tried["to"])


def say(result, version, text):
    bad = {"failed", "restoring", "restore-failed"}
    level = "ERROR" if result in bad else "INFO" if result in {"passed", "restored"} else "WARNING"
    line = {"severity": level, "result": result, "version": version, "message": text}
    print(json.dumps(line), flush=True)


def main():
    targets = json.loads(os.environ["TARGETS"])
    may_restore = os.environ["RESTORE"] == "true"
    while True:
        # A round that hangs ends the program, and Kubernetes starts it again.
        signal.alarm(150)
        try:
            look(targets, may_restore, say)
        except Unknown as reason:
            say("unknown", "", str(reason))
        signal.alarm(0)
        time.sleep(EVERY)


if __name__ == "__main__":
    main()
