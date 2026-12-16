"""Last-verified platform releases and the platform release history (DEP-10, DEP-11, CD-9).

Run by deploy/gcp/deploy_on_vm.sh on the VM (standard library only):

  plan NAME CONTAINER STATE_DIR
      Before the deploy changes anything: choose what an automatic rollback of Deployment NAME restores and write
      it as STATE_DIR/NAME.json (a JSON patch of /spec/template), NAME.image and NAME.target. The target is the
      last verified release, the revision named by the nexora.ai/verified-revision annotation (the marker the
      watchdog records for the lab's self-healing), read from the ReplicaSet Kubernetes keeps for it. Without a
      marker, or when that ReplicaSet is gone, the target is the template running now (the previous release),
      and the log says so.
  mark-verified NAME CONTAINER IMAGE [COMMIT]
      After NAME passed post-deploy verification (scripts/ci/verify_rollout.py: digest, readiness, HTTP and the
      functional self-test) with IMAGE: record its current revision as the last verified release
      (annotation-only patch; no rollout).
  record STATE_DIR COMMIT IMAGE STARTED EXIT_CODE RECOVERY
      Record the deploy outcome: append it to the VM's release journal and send every entry not yet recorded to
      the backend (POST /api/platform-releases) from inside the backend pod, which uses its own ADMIN_TOKEN, so
      no credential is read, printed or passed on a command line here. Never fails the deploy.
  start STATE_DIR COMMIT IMAGE STARTED HOLDER
      Before the deploy mutates anything: journal a "started" entry. `record` marks it finished.
  interrupted STATE_DIR
      At the start of a deploy, with the VM's deploy flock held (so no other deploy on this VM runs): every
      started entry without a finish belongs to a run that was killed (SIGKILL after Cloud Build's grace). Record
      it as result "interrupted" with the images observed running now (nothing is redeployed), and write the dead
      holders to STATE_DIR/dead-holders so the Lease they left can be taken over at once.
  applied STATE_DIR
      After the platform apply: record each Deployment's metadata.generation (STATE_DIR/NAME.generation), the
      generation a later rollback requires.
  restore NAME STATE_DIR HOLDER
      The fenced rollback of NAME: one JSON patch that tests this deploy's fence token and holder and the
      generation its own apply produced, then replaces the pod template. Exit 0 restored, 3 superseded by a newer
      deployment (nothing overwritten), 4 fenced out (another operation owns it), 1 failed.
"""
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

NAMESPACE = "nexora"
VERIFIED = "nexora.ai/verified-revision"
VERIFIED_IMAGE = "nexora.ai/verified-image"
VERIFIED_COMMIT = "nexora.ai/verified-commit"
VERIFIED_AT = "nexora.ai/verified-at"
REVISION = "deployment.kubernetes.io/revision"
FENCE = "nexora.io/fence"
FENCE_HOLDER = "nexora.io/fence-holder"
PLATFORM_DEPLOYMENTS = ("nexora-backend", "nexora-frontend")
SUPERSEDED, FENCED_OUT = 3, 4
JOURNAL = Path(os.environ.get("NEXORA_RELEASE_JOURNAL", "/var/lib/nexora/platform-releases.jsonl"))
JOURNAL_LIMIT = 200
RESEND_LIMIT = 20


def kubectl(*args, stdin=None):
    return subprocess.run(["kubectl", "-n", NAMESPACE, *args], input=stdin, capture_output=True, text=True,
                          timeout=120)


def load(text):
    try:
        return json.loads(text) if text and text.strip() else None
    except json.JSONDecodeError:
        return None


def image_of(template, container):
    containers = (template.get("spec") or {}).get("containers") or []
    return next((c.get("image", "") for c in containers if c.get("name") == container),
                containers[0].get("image", "") if containers else "")


def owned(deployment, replicaset):
    meta = deployment.get("metadata") or {}
    return any(ref.get("kind") == "Deployment" and ref.get("name") == meta.get("name")
               and (not meta.get("uid") or ref.get("uid") == meta.get("uid"))
               for ref in (replicaset.get("metadata") or {}).get("ownerReferences") or [])


def rollback_target(deployment, replicasets, container):
    """(template, target) an automatic rollback restores: the last verified release if its ReplicaSet is still
    kept, else the template running now. Pure: the deploy script's tests call it directly."""
    meta = deployment.get("metadata") or {}
    annotations = meta.get("annotations") or {}
    current = deployment["spec"]["template"]
    verified = annotations.get(VERIFIED, "")
    verified_image = annotations.get(VERIFIED_IMAGE, "")
    candidates = [rs for rs in replicasets if owned(deployment, rs)]

    def revision(rs):
        value = ((rs.get("metadata") or {}).get("annotations") or {}).get(REVISION, "")
        return int(value) if value.isdigit() else -1

    match = None
    if verified:
        match = next((rs for rs in candidates if str(revision(rs)) == verified
                      and (not verified_image or image_of(rs["spec"]["template"], container) == verified_image)), None)
        if match is None and verified_image:
            # Kubernetes renumbers a ReplicaSet when a rollback reuses it; the verified image still identifies it.
            same = [rs for rs in candidates if image_of(rs["spec"]["template"], container) == verified_image]
            match = max(same, key=revision) if same else None
    if match is None:
        why = ("no last-verified marker" if not verified
               else f"verified revision {verified} is no longer kept by Kubernetes")
        return current, {"deployment": meta.get("name", ""), "kind": "previous", "image": image_of(current, container),
                         "revision": annotations.get(REVISION, ""), "commit_sha": "", "note": why}
    template = json.loads(json.dumps(match["spec"]["template"]))
    # The ReplicaSet's template carries its pod-template-hash label; restore the Deployment's own labels.
    template.setdefault("metadata", {})["labels"] = dict((current.get("metadata") or {}).get("labels") or {})
    return template, {"deployment": meta.get("name", ""), "kind": "verified", "image": image_of(template, container),
                      "revision": str(revision(match)), "commit_sha": annotations.get(VERIFIED_COMMIT, ""),
                      "note": f"last verified revision {revision(match)}"
                              + (f" (verified {annotations[VERIFIED_AT]})" if annotations.get(VERIFIED_AT) else "")}


def plan(name, container, state):
    state = Path(state)
    got = kubectl("get", "deployment", name, "-o", "json")
    deployment = load(got.stdout) if got.returncode == 0 else None
    if not deployment or "spec" not in deployment:
        print(f"{name}: not deployed yet; nothing to roll back to")
        return 0
    selector = ",".join(f"{k}={v}" for k, v in
                        ((deployment["spec"].get("selector") or {}).get("matchLabels") or {}).items())
    listed = kubectl("get", "replicasets", *(["-l", selector] if selector else []), "-o", "json")
    replicasets = (load(listed.stdout) or {}).get("items", []) if listed.returncode == 0 else []
    deployment.setdefault("metadata", {}).setdefault("name", name)
    template, target = rollback_target(deployment, replicasets, container)
    (state / f"{name}.json").write_text(json.dumps([{"op": "replace", "path": "/spec/template", "value": template}]))
    (state / f"{name}.image").write_text(target["image"])
    (state / f"{name}.target").write_text(json.dumps(target))
    (state / f"{name}.commit").write_text(target["commit_sha"])
    if target["kind"] == "verified":
        print(f"{name}: automatic rollback target is the {target['note']} ({target['image']})")
    else:
        print(f"{name}: WARNING automatic rollback target falls back to the previous release ({target['note']}): "
              f"{target['image']}", file=sys.stderr)
    return 0


def mark_verified(name, container, image, commit=""):
    got = kubectl("get", "deployment", name, "-o", "json")
    deployment = load(got.stdout) if got.returncode == 0 else None
    if not deployment:
        print(f"{name}: last-verified marker not recorded (Deployment not readable)", file=sys.stderr)
        return 1
    revision = ((deployment.get("metadata") or {}).get("annotations") or {}).get(REVISION, "")
    if not revision.isdigit() or image_of(deployment["spec"]["template"], container) != image:
        print(f"{name}: last-verified marker not recorded (revision or image differs from the verified one)",
              file=sys.stderr)
        return 1
    fenced = fence_of_run(name)
    annotations = (deployment.get("metadata") or {}).get("annotations") or {}
    if fenced and (annotations.get(FENCE) != fenced[0] or annotations.get(FENCE_HOLDER) != fenced[1]):
        print(f"{name}: last-verified marker not recorded (fenced out: another operation owns the Deployment)",
              file=sys.stderr)
        return 1
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # Conditioned on the object just read (and checked for this run's fence above).
    version = (deployment.get("metadata") or {}).get("resourceVersion")
    done = kubectl("annotate", "deployment", name, "--overwrite", *([f"--resource-version={version}"] if version else []),
                   f"{VERIFIED}={revision}", f"{VERIFIED_IMAGE}={image}", f"{VERIFIED_COMMIT}={commit or 'unknown'}",
                   f"{VERIFIED_AT}={stamp}")
    if done.returncode != 0:
        print(f"{name}: last-verified marker not recorded (annotate failed)", file=sys.stderr)
        return 1
    print(json.dumps({"deployment": name, "verified_revision": revision, "image": image, "commit_sha": commit}))
    return 0


def fence_of_run(name):
    """(token, holder) this deploy claimed on `name`, from NEXORA_FENCE_STATE / NEXORA_FENCE_HOLDER."""
    state, holder = os.environ.get("NEXORA_FENCE_STATE"), os.environ.get("NEXORA_FENCE_HOLDER")
    path = Path(state) / f"{name}.fence" if state else None
    if not holder or path is None or not path.exists():
        return None
    return path.read_text().strip(), holder


def pointer(key):
    return "/metadata/annotations/" + key.replace("~", "~0").replace("/", "~1")


def judge_refusal(deployment, token, holder, generation):
    """Why a fenced patch was refused, from a fresh read: 'fenced_out', 'superseded_by_newer_deployment' or ''."""
    if deployment is None:
        return "fenced_out"
    annotations = (deployment.get("metadata") or {}).get("annotations") or {}
    if token and (annotations.get(FENCE) != token or annotations.get(FENCE_HOLDER) != holder):
        return "fenced_out"
    if generation and str((deployment.get("metadata") or {}).get("generation")) != generation:
        return "superseded_by_newer_deployment"
    return ""


def restore(name, state, holder):
    state = Path(state)
    plan_file = state / f"{name}.json"
    replace = load(plan_file.read_text()) if plan_file.exists() else None
    if not replace:
        print(f"{name}: no rollback target recorded", file=sys.stderr)
        return 1
    token = (state / f"{name}.fence").read_text().strip() if (state / f"{name}.fence").exists() else ""
    generation = (state / f"{name}.generation").read_text().strip() if (state / f"{name}.generation").exists() else ""
    tests = []
    if token:
        tests += [{"op": "test", "path": pointer(FENCE), "value": token},
                  {"op": "test", "path": pointer(FENCE_HOLDER), "value": holder}]
    if generation.isdigit():
        tests.append({"op": "test", "path": "/metadata/generation", "value": int(generation)})
    patch_file = state / f"{name}.restore.json"
    patch_file.write_text(json.dumps(tests + replace))
    done = kubectl("patch", "deployment", name, "--type=json", "--patch-file", str(patch_file))
    if done.returncode == 0:
        print(json.dumps({"deployment": name, "restore": "patched", "fence": token, "generation": generation}))
        return 0
    got = kubectl("get", "deployment", name, "-o", "json")
    why = judge_refusal(load(got.stdout) if got.returncode == 0 else None, token, holder, generation)
    print(json.dumps({"deployment": name, "restore": why or "failed", "detail": done.stderr.strip()[-200:]}))
    return {"superseded_by_newer_deployment": SUPERSEDED, "fenced_out": FENCED_OUT}.get(why, 1)


def applied(state):
    for name in PLATFORM_DEPLOYMENTS:
        got = kubectl("get", "deployment", name, "-o", "json")
        deployment = load(got.stdout) if got.returncode == 0 else None
        generation = ((deployment or {}).get("metadata") or {}).get("generation")
        if generation is not None:
            (Path(state) / f"{name}.generation").write_text(str(generation))
    return 0


def start(state, commit, image, started, holder):
    entry = {"phase": "started", "commit_sha": commit, "image": image, "started_at": started, "holder": holder,
             "finished": False}
    write_journal(read_journal() + [entry])
    print(json.dumps({"platform_release": "started", "holder": holder}))
    return 0


def observe_running():
    observed = []
    for name in PLATFORM_DEPLOYMENTS:
        got = kubectl("get", "deployment", name, "-o", "json")
        deployment = load(got.stdout) if got.returncode == 0 else None
        if not deployment:
            continue
        container = "api" if name == "nexora-backend" else "ui"
        annotations = (deployment.get("metadata") or {}).get("annotations") or {}
        observed.append({"deployment": name, "image": image_of(deployment["spec"]["template"], container),
                         "revision": annotations.get(REVISION, "")})
    return observed


def interrupted(state):
    entries = read_journal()
    dead = [e for e in entries if e.get("phase") == "started" and not e.get("finished")]
    if not dead:
        print(json.dumps({"interrupted": []}))
        return 0
    observed = observe_running()
    for entry in dead:
        entry["finished"] = True
        entries.append({"commit_sha": entry["commit_sha"], "image": entry["image"], "started_at": entry["started_at"],
                        "finished_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "result": "interrupted", "recovery": "interrupted", "exit_code": None,
                        "rollback_target": [], "observed": observed, "recorded": False})
    write_journal(entries)
    (Path(state) / "dead-holders").write_text("".join(e.get("holder", "") + "\n" for e in dead))
    pending = [e for e in entries if e.get("phase") != "started" and not e.get("recorded")][-RESEND_LIMIT:]
    try:
        statuses = send(pending)
    except (OSError, subprocess.SubprocessError):
        statuses = [0] * len(pending)
    for item, status in zip(pending, statuses):
        item["recorded"] = status in (200, 201)
    write_journal(entries)
    print(json.dumps({"interrupted": [e.get("holder") for e in dead], "observed": observed}))
    return 0


def outcome(state, commit, image, started, exit_code, recovery):
    """The release record. success: exited 0. rolled_back: failed, and the restored release passed verification.
    failed: anything else (refused before any change, or the rollback itself failed)."""
    exit_code = int(exit_code)
    result = "success" if exit_code == 0 else "rolled_back" if recovery == "verified" else "failed"
    targets = []
    if recovery != "not_required":
        for name in ("nexora-backend", "nexora-frontend"):
            data = load((Path(state) / f"{name}.target").read_text()) if (Path(state) / f"{name}.target").exists() else None
            if data:
                targets.append({k: data[k] for k in ("deployment", "kind", "revision", "image", "commit_sha")})
    return {"commit_sha": commit, "image": image, "started_at": started,
            "finished_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "result": result, "recovery": recovery, "exit_code": min(max(exit_code, 0), 255),
            "rollback_target": targets}


# Runs inside the backend pod: the pod's own ADMIN_TOKEN authenticates; entries arrive on stdin.
SEND = r'''
import json, os, sys, urllib.error, urllib.request
results = []
for entry in json.load(sys.stdin):
    data = json.dumps(entry).encode()
    request = urllib.request.Request("http://127.0.0.1:8000/api/platform-releases", data=data, method="POST",
        headers={"Authorization": "Bearer " + os.environ["ADMIN_TOKEN"], "Content-Type": "application/json",
                 "Content-Length": str(len(data))})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            results.append(response.status)
    except urllib.error.HTTPError as exc:
        results.append(exc.code)
    except Exception:
        results.append(0)
print(json.dumps(results))
'''


def read_journal():
    if not JOURNAL.exists():
        return []
    return [entry for entry in (load(line) for line in JOURNAL.read_text().splitlines()) if isinstance(entry, dict)]


def write_journal(entries):
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=JOURNAL.parent, prefix=".platform-releases.")
    with os.fdopen(fd, "w") as stream:
        stream.writelines(json.dumps(e) + "\n" for e in entries[-JOURNAL_LIMIT:])
    os.replace(temp, JOURNAL)


def send(entries):
    """HTTP status per entry (0 when the backend could not be reached)."""
    bodies = [{k: v for k, v in e.items() if k != "recorded"} for e in entries]
    done = kubectl("exec", "-i", "deploy/nexora-backend", "-c", "api", "--", "python", "-c", SEND,
                   stdin=json.dumps(bodies))
    statuses = load(done.stdout.strip().splitlines()[-1]) if done.returncode == 0 and done.stdout.strip() else None
    return statuses if isinstance(statuses, list) and len(statuses) == len(entries) else [0] * len(entries)


def record(state, commit, image, started, exit_code, recovery):
    entry = outcome(state, commit, image, started, exit_code, recovery)
    summary = {"platform_release": entry["result"], "commit_sha": commit, "recovery": recovery,
               "rollback_target": [f"{t['deployment']}:{t['kind']}:{t['revision']}" for t in entry["rollback_target"]]}
    try:
        entries = read_journal()
        for item in entries:  # this run's "started" entry: it finished
            if item.get("phase") == "started" and item.get("commit_sha") == commit and item.get("started_at") == started:
                item["finished"] = True
        entries = entries + [{**entry, "recorded": False}]
        write_journal(entries)
        summary["journal"] = str(JOURNAL)
    except OSError as exc:
        entries = [{**entry, "recorded": False}]
        summary["journal"] = f"not written ({type(exc).__name__})"
    pending = [e for e in entries if e.get("phase") != "started" and not e.get("recorded")][-RESEND_LIMIT:]
    try:
        statuses = send(pending)
    except (OSError, subprocess.SubprocessError):
        statuses = [0] * len(pending)
    for item, status in zip(pending, statuses):
        item["recorded"] = status in (200, 201)
    summary["recorded"] = bool(pending) and pending[-1]["recorded"]
    summary["pending"] = sum(not e["recorded"] for e in pending)
    if summary["journal"] == str(JOURNAL):
        try:
            write_journal(entries)
        except OSError:
            pass
    print(json.dumps(summary))
    return 0


def main(argv):
    command, args = (argv[0], argv[1:]) if argv else ("", [])
    if command == "plan" and len(args) == 3:
        return plan(*args)
    if command == "mark-verified" and len(args) in (3, 4):
        return mark_verified(*args)
    if command == "start" and len(args) == 5:
        return start(*args)
    if command == "interrupted" and len(args) == 1:
        try:
            return interrupted(*args)
        except Exception as exc:  # detection is best effort: it never blocks the deploy that follows
            print(json.dumps({"interrupted": "not_checked", "error": type(exc).__name__}), file=sys.stderr)
            return 0
    if command == "applied" and len(args) == 1:
        return applied(*args)
    if command == "restore" and len(args) == 3:
        return restore(*args)
    if command == "record" and len(args) == 6:
        try:
            return record(*args)
        except Exception as exc:  # recording never changes the deploy's result
            print(json.dumps({"platform_release": "not_recorded", "error": type(exc).__name__}), file=sys.stderr)
            return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
