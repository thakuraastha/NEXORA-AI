"""Submit a reviewed source directory to the configured Kubernetes validation namespace."""

import json
from pathlib import Path
import sys
from backend.services.artifact_validation import validate_runtime
from backend.services.generator_service import validate_files


def main():
    directory = Path(sys.argv[1]).resolve()
    if not directory.is_dir():
        raise ValueError("Pass a reviewed project directory")
    files = {}
    for path in directory.rglob("*"):
        relative = path.relative_to(directory)
        if any(
            part in {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", "data"} for part in relative.parts
        ):
            continue
        if path.is_symlink():
            raise ValueError("Source symlinks are not accepted")
        if path.is_file():
            if path.stat().st_size > 200000:
                raise ValueError("Source file exceeds the bounded upload limit")
            files[relative.as_posix()] = path.read_text()
    validate_files(files)
    result = validate_runtime(files)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["status"] == "passed" else 1)


if __name__ == "__main__":
    main()
