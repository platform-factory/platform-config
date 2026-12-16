"""Wait for effective admission, using paired API-server dry runs only."""

import hashlib
import json
import re
import time
from datetime import UTC, datetime


def _identity(doc):
    return (
        doc["apiVersion"],
        doc["kind"],
        doc["metadata"]["namespace"],
        doc["metadata"]["name"],
    )


def _digest(data):
    raw = json.dumps(
        data, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def probe(submit, good, bad, *, policy, message, environment, revision, timeout=30):
    """submit(doc, remaining_seconds) must perform a server-side dry run on one pinned target.

    Return a subprocess.CompletedProcess with JSON stdout on acceptance. Expect the
    chart's same-named binding and exact validation message. Fail on unrelated errors.
    """
    if (
        not 0 < timeout <= 120
        or not re.fullmatch("[a-f0-9]{40}", revision)
        or not re.fullmatch("[a-z][a-z0-9-]{0,62}", environment)
        or not re.fullmatch("[a-z][a-z0-9.-]{0,252}", policy)
        or not message.strip()
        or "\n" in message
        or good == bad
        or _identity(good) != _identity(bad)
    ):
        raise ValueError("Invalid readiness request")
    started = time.monotonic()
    deadline = started + timeout

    def send(obj):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Admission was not demonstrated before cutoff")
        result = submit(obj, remaining)
        if time.monotonic() >= deadline:
            raise TimeoutError("Late dry-run response")
        return result

    expected = f"ValidatingAdmissionPolicy '{policy}' with binding '{policy}' denied request: {message}"
    consecutive = attempts = 0
    first = None
    while consecutive < 2:
        attempts += 1
        negative = send(bad)
        if negative.returncode == 0:
            if _identity(json.loads(negative.stdout)) != _identity(bad):
                raise RuntimeError("Unexpected admission response")
            consecutive = 0
            first = None
            time.sleep(min(0.25, max(0, deadline - time.monotonic())))
            continue
        if negative.returncode != 1 or not negative.stderr.strip().endswith(expected):
            raise RuntimeError(
                "Refusal did not match the expected admission policy and binding"
            )
        if first is None:
            first = time.monotonic()
        positive = send(good)
        if positive.returncode or _identity(json.loads(positive.stdout)) != _identity(
            good
        ):
            raise RuntimeError("Positive admission probe failed")
        consecutive += 1
    result = {
        "environment": environment,
        "revision": revision,
        "policy": policy,
        "message": message,
        "allowed": True,
        "denied": True,
        "attempts": attempts,
        "target": "/".join(_identity(good)),
        "observedMs": round(1000 * (first - started)),
        "elapsedMs": round(1000 * (time.monotonic() - started)),
        "sampledAt": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "pairDigest": _digest([good, bad]),
    }
    return dict(result, evidenceDigest=_digest(result))
