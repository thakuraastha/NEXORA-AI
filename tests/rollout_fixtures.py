"""Kubernetes objects shaped like the API serializes them (sanitize_for_serialization, camelCase), for the
rollout classifier, verifier and trial-harness tests. Messages are copied from real kubelet/scheduler wording."""

import copy

NAME = "nexora-app"
REVISION = "4"
NEW_HASH = "7c9f8b6d4"
OLD_HASH = "5d6c7b8a9"
NEW_POD = f"{NAME}-{NEW_HASH}-x2kq9"
OLD_POD = f"{NAME}-{OLD_HASH}-m7tlp"


def deployment(*, replicas=1, ready=1, updated=1, available=1, total=None, observed=4, generation=4,
               unavailable=0, conditions=(), revision=REVISION, image="ghcr.io/acme/app:new"):
    return {
        "metadata": {"name": NAME, "namespace": "nexora", "generation": generation,
                     "annotations": {"deployment.kubernetes.io/revision": revision}},
        "spec": {
            "replicas": replicas,
            "selector": {"matchLabels": {"app": NAME}},
            "template": {"metadata": {"labels": {"app": NAME}},
                         "spec": {"containers": [{"name": "app", "image": image}]}},
        },
        "status": {
            "observedGeneration": observed, "replicas": replicas if total is None else total,
            "updatedReplicas": updated, "readyReplicas": ready, "availableReplicas": available,
            "unavailableReplicas": unavailable, "conditions": list(conditions),
        },
    }


def progress_deadline_exceeded():
    return {"type": "Progressing", "status": "False", "reason": "ProgressDeadlineExceeded",
            "message": f'ReplicaSet "{NAME}-{NEW_HASH}" has timed out progressing.'}


def replica_set(*, revision=REVISION, template_hash=NEW_HASH, conditions=()):
    return {
        "metadata": {"name": f"{NAME}-{template_hash}", "labels": {"app": NAME, "pod-template-hash": template_hash},
                     "annotations": {"deployment.kubernetes.io/revision": revision}},
        "status": {"replicas": 1, "conditions": list(conditions)},
    }


def running(started_at="2026-12-15T10:00:05Z"):
    return {"running": {"startedAt": started_at}}


def waiting(reason, message=""):
    return {"waiting": {"reason": reason, **({"message": message} if message else {})}}


def terminated(reason, exit_code, message=""):
    return {"terminated": {"reason": reason, "exitCode": exit_code, "startedAt": "2026-12-15T10:00:05Z",
                           "finishedAt": "2026-12-15T10:00:07Z", **({"message": message} if message else {})}}


def pod(*, name=NEW_POD, template_hash=NEW_HASH, phase="Running", state=None, last_state=None, started=True,
        ready=True, restarts=0, scheduled=True, scheduled_reason="", scheduled_message="", reason=None, message=None,
        containers=True, ready_reason="ContainersNotReady"):
    conditions = [{"type": "PodScheduled", "status": "True" if scheduled else "False",
                   **({"reason": scheduled_reason} if scheduled_reason else {}),
                   **({"message": scheduled_message} if scheduled_message else {})}]
    if scheduled:
        conditions.append({"type": "Ready", "status": "True" if ready else "False",
                           **({} if ready else {"reason": ready_reason})})
    status = {"phase": phase, "conditions": conditions}
    if reason:
        status["reason"] = reason
    if message:
        status["message"] = message
    if containers and scheduled:
        status["containerStatuses"] = [{
            "name": "app", "image": "ghcr.io/acme/app:new", "ready": ready, "started": started,
            "restartCount": restarts, "state": state if state is not None else running(),
            "lastState": last_state or {},
        }]
    return {"metadata": {"name": name, "labels": {"app": NAME, "pod-template-hash": template_hash},
                         "creationTimestamp": "2026-12-15T10:00:01Z"},
            "spec": {"nodeName": "nexora-vm" if scheduled else None}, "status": status}


def event(reason, message, *, name=NEW_POD, kind="Pod", type_="Warning", count=1):
    return {"type": type_, "reason": reason, "message": message, "count": count,
            "involvedObject": {"kind": kind, "name": name}, "lastTimestamp": "2026-12-15T10:00:09Z"}


def snapshot(dep=None, pods=(), events=(), replica_sets=None, errors=()):
    return {
        "deployment": copy.deepcopy(dep if dep is not None else deployment()),
        "replica_sets": copy.deepcopy(list(replica_sets) if replica_sets is not None
                                      else [replica_set(), replica_set(revision="3", template_hash=OLD_HASH)]),
        "pods": copy.deepcopy(list(pods)),
        "events": copy.deepcopy(list(events)),
        "errors": list(errors),
    }


# Rolling states of a single-replica release with maxSurge 1 / maxUnavailable 0.
def rolling(**pod_kwargs):
    """New pod present next to the old ready one; the Deployment has not converged."""
    return snapshot(deployment(total=2, ready=1, updated=1, available=1, unavailable=1),
                    [pod(name=OLD_POD, template_hash=OLD_HASH), pod(**pod_kwargs)])


def converged():
    return snapshot(deployment(), [pod()])


IMAGE_PULL_MESSAGE = ('failed to pull and unpack image "registry.invalid/nexora/absent:t1": failed to resolve reference '
                      '"registry.invalid/nexora/absent:t1": failed to do request: Head '
                      '"https://registry.invalid/v2/nexora/absent/manifests/t1": dial tcp: lookup registry.invalid: '
                      'no such host')
