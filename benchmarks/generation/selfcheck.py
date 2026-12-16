"""Prove the hand-written acceptance tests are right before trusting them in the benchmark.

For each case in reference/manifest.json, build the workspace the validation Job would receive (the profile's starter,
overlaid with the hand-written reference implementation, a deliberately broken variant on top when named, and the spec's
NEXORA_SCOPE.json), then run the validation harness (backend/services/artifact_validation.py HARNESS) in the validation
image under the Job's restrictions that Docker can reproduce: no network, read-only root and workspace, non-root user,
memory-backed /tmp. A reference must pass every stage; a broken variant must fail at the stage the manifest names.

    python benchmarks/generation/selfcheck.py --image <validation image> [--only web-task-board] [--mount-tests]

--mount-tests runs the repository's current tests instead of the copy built into the image (for editing tests);
without it, the image's acceptance bundle digest must equal the repository's. Requires Docker; executes no model.
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.schemas.acceptance import HttpExpectation  # noqa: E402
from backend.services.artifact_validation import HARNESS, parse_stages  # noqa: E402
from backend.services.project_context import starter_files  # noqa: E402
from scripts.run_generation_benchmark import BENCHMARK, bundle_sha256, load_spec  # noqa: E402

REFERENCE = BENCHMARK / "reference"


def overlay(files, directory):
    for path in sorted(directory.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and "variants" not in path.relative_to(directory).parts:
            files[path.relative_to(directory).as_posix()] = path.read_text()
    return files


def workspace(spec, variant):
    files = overlay(starter_files(spec["profile"]), REFERENCE / spec["id"])
    if variant:
        overlay(files, REFERENCE / spec["id"] / "variants" / variant)
    files["NEXORA_SCOPE.json"] = json.dumps({"request": spec["requirement"], "approved_scope": spec["scope"]})
    return files


def run_case(image, spec, variant, deadline, mount_tests):
    files = workspace(spec, variant)
    examples = [HttpExpectation.model_validate(item).model_dump() for item in spec["scope"]["acceptance_checks"]]
    with tempfile.TemporaryDirectory() as temporary:
        for name, source in files.items():
            target = Path(temporary) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source)
        Path(temporary).chmod(0o755)
        for path in Path(temporary).rglob("*"):
            path.chmod(0o755 if path.is_dir() else 0o644)
        command = [
            "docker", "run", "--rm", "--network=none", "--read-only", "--user", "65534:65534",
            "--tmpfs", "/tmp:size=256m,mode=1777", "--memory", "1g", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "PYTHONPATH=/workspace", "-e", "HOME=/tmp",
            "-e", "NEXORA_ACCEPTANCE_SPEC=" + spec["id"], "-e", f"NEXORA_ACCEPTANCE_DEADLINE={deadline}",
            "-v", f"{temporary}:/workspace:ro", "-w", "/workspace",
        ]
        if mount_tests:
            # The image's layout: acceptance files with specs/ inside (one mount; nested mounts need a writable root).
            bundle = Path(temporary + "-acceptance")
            shutil.copytree(BENCHMARK / "acceptance", bundle, ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(BENCHMARK / "specs", bundle / "specs")
            command += ["-v", f"{bundle}:/opt/nexora-acceptance:ro"]
        command += [image, "python", "-c", HARNESS, json.dumps(examples)]
        try:
            run = subprocess.run(command, capture_output=True, text=True, timeout=deadline + 120)  # nosec B603
        finally:
            shutil.rmtree(temporary + "-acceptance", ignore_errors=True)
    return run.returncode, run.stdout + run.stderr, parse_stages(run.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--image", required=True, help="validation image built from kubernetes/platform/validation.Containerfile")
    parser.add_argument("--only", default="", help="comma-separated spec ids")
    parser.add_argument("--deadline", type=int, default=600, help="harness time budget per case (emulated builds are slow)")
    parser.add_argument("--mount-tests", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    only = {item for item in args.only.split(",") if item}
    cases = json.loads((REFERENCE / "manifest.json").read_text())["cases"]
    failures = 0
    for case in cases:
        if only and case["spec"] not in only:
            continue
        spec = load_spec(case["spec"])
        code, output, stages = run_case(args.image, spec, case["variant"], args.deadline, args.mount_tests)
        observed = {name: (stages or {}).get(name, {}).get("status") for name in case["expect"]}
        problems = [f"{name}: expected {want}, got {observed[name]}" for name, want in case["expect"].items() if observed[name] != want]
        digest = (stages or {}).get("acceptance_bundle", {}).get("sha256")
        if not args.mount_tests and digest != bundle_sha256(spec["id"]):
            problems.append("the image's acceptance bundle differs from the repository's; rebuild the image")
        expected_exit = 0 if all(value != "failed" for value in case["expect"].values()) else 1
        if code != expected_exit:
            problems.append(f"harness exit {code}, expected {expected_exit}")
        label = case["spec"] + (" [" + case["variant"] + "]" if case["variant"] else " [reference]")
        reasons = {name: stage.get("reason") for name, stage in (stages or {}).items() if isinstance(stage, dict) and stage.get("reason")}
        print(json.dumps({"case": label, "result": "ok" if not problems else "MISMATCH", "stages": observed,
                          "reasons": reasons, "problems": problems}), flush=True)
        if problems or args.verbose:
            print(output[-6000:], flush=True)
        failures += bool(problems)
    print(json.dumps({"selfcheck": "passed" if not failures else "failed", "mismatches": failures}))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
