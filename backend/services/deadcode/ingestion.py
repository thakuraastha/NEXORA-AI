"""Bounded, non-executing input collection. All remote clones are temporary."""

import fnmatch
import os
from pathlib import Path
import subprocess
import tempfile
from contextlib import contextmanager
from backend.core.config import ROOT

EXCLUDE = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "target",
    "dist",
    "build",
    "data",
    ".cache",
    ".pytest_cache",
    "vendor",
    "generated_projects",
    "generated",
    "site-packages",
    "__pypackages__",
    ".tox",
    ".nox",
    "htmlcov",
    ".mypy_cache",
    ".ruff_cache",
}
MAX_FILES = 800
MAX_BYTES = 12_000_000


def git_metadata(directory):
    def git(*args):
        result = subprocess.run(["git", "-C", str(directory), *args], capture_output=True, text=True, timeout=10)
        return result.stdout.strip() if result.returncode == 0 else None

    # Remote strings are deliberately omitted; a local git config may embed credentials.
    return {
        "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
        "commit": git("rev-parse", "HEAD"),
        "dirty": bool(git("status", "--porcelain")),
    }


@contextmanager
def inputs(config, project_files=None, github_service=None):
    mode = config["mode"]
    if mode == "project":
        from backend.core.security import content_hash

        yield (
            dict(project_files or {}),
            {
                "kind": "saved-project",
                "project_id": config["project_id"],
                "content_hash": content_hash(project_files or {}),
            },
        )
    elif mode == "upload":
        yield dict(config["files"]), {"kind": "uploaded-files", "label": config["label"]}
    elif mode == "workspace":
        relative = config.get("directory", ".")
        directory = (ROOT / relative).resolve()
        if not directory.is_relative_to(ROOT.resolve()) or not directory.is_dir():
            raise ValueError("Select an existing directory inside NEXORA")
        files, skipped = collect(directory, ROOT, config)
        yield files, {"kind": "workspace", "directory": relative, "skipped": skipped, **git_metadata(ROOT)}
    elif mode == "github":
        from backend.services.github_service import GitHubService

        gh = github_service or GitHubService()
        repository = gh.repo
        import re

        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise ValueError("Configured GitHub repository is invalid")
        with tempfile.TemporaryDirectory(prefix="nexora-scan-") as temporary:
            askpass = Path(temporary) / "askpass"
            askpass.write_text(
                '#!/bin/sh\ncase "$1" in *sername*) printf "%s" "x-access-token";; *) printf "%s" "$NEXORA_SCAN_TOKEN";; esac\n'
            )
            askpass.chmod(0o700)
            destination = Path(temporary) / "repository"
            env = {
                **{key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
                "GIT_ASKPASS": str(askpass),
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "NEXORA_SCAN_TOKEN": gh.client.headers["Authorization"].removeprefix("Bearer "),
            }
            process = subprocess.run(
                [
                    "git",
                    "-c",
                    "credential.helper=",
                    "-c",
                    "core.hooksPath=/dev/null",
                    "-c",
                    "protocol.file.allow=never",
                    "-c",
                    "protocol.ext.allow=never",
                    "clone",
                    "--depth",
                    "1",
                    "--single-branch",
                    "--branch",
                    config.get("branch", "main"),
                    "--",
                    "https://github.com/" + repository + ".git",
                    str(destination),
                ],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=90,
            )
            if process.returncode:
                raise ValueError("Repository clone failed; check configured GitHub access and branch")
            files, skipped = collect(destination, destination, config)
            yield files, {"kind": "github", "repository": repository, "skipped": skipped, **git_metadata(destination)}
    else:
        raise ValueError("Unsupported source mode")


def collect(directory, base, config):
    files = {}
    skipped = []
    total = 0
    patterns = list(config.get("ignore", []))
    ignore_file = directory / ".nexora-deadcodeignore"
    if ignore_file.is_file() and not ignore_file.is_symlink():
        patterns.extend(
            line.strip()
            for line in ignore_file.read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        )
    for current, folders, names in os.walk(directory, followlinks=False):
        folders[:] = sorted(
            folder for folder in folders if folder not in EXCLUDE and not (Path(current) / folder).is_symlink()
        )
        for name in sorted(names):
            path = Path(current) / name
            relative = path.relative_to(base).as_posix()
            if path.is_symlink() or not path.resolve().is_relative_to(directory.resolve()):
                skipped.append({"file": relative, "reason": "symlink or escaped path"})
                continue
            if any(fnmatch.fnmatch(relative, pattern) for pattern in patterns):
                skipped.append({"file": relative, "reason": "configured ignore"})
                continue
            if not config.get("include_tests") and (
                name.startswith("test_") or "tests" in path.relative_to(directory).parts
            ):
                skipped.append({"file": relative, "reason": "tests excluded"})
                continue
            if path.suffix != ".py":
                if path.suffix in {".rs", ".js", ".ts", ".tsx", ".java", ".go", ".c", ".rb"}:
                    skipped.append({"file": relative, "reason": "unsupported language"})
                continue
            if name.endswith("_pb2.py") or name.endswith("_pb2_grpc.py"):
                skipped.append({"file": relative, "reason": "generated protobuf code"})
                continue
            size = path.stat().st_size
            if size > 500_000 or len(files) >= MAX_FILES or total + size > MAX_BYTES:
                skipped.append({"file": relative, "reason": "scan size limit"})
                continue
            try:
                files[relative] = path.read_text(encoding="utf-8")
                total += size
            except (UnicodeError, OSError):
                skipped.append({"file": relative, "reason": "unreadable UTF-8 source"})
    return files, skipped
