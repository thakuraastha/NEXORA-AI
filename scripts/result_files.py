"""Result files are evidence: writers create new files and never silently replace an earlier result."""
import json
import os
from pathlib import Path


class ResultExists(FileExistsError):
    pass


def refuse_existing(path, force=False):
    """Stop before any work when the requested result file already exists (unless the caller passed --force)."""
    if path and Path(path).exists() and not force:
        raise SystemExit(f"{path} already exists; refusing to overwrite an earlier result. Choose another path or "
                         "pass --force to replace it deliberately.")


def write_new(path, data):
    """Create ``path`` with the JSON ``data``; ResultExists if it is already there (exclusive create)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x") as handle:
            handle.write(json.dumps(data, indent=2) + "\n")
    except FileExistsError as exc:
        raise ResultExists(f"{path} already exists; refusing to overwrite an earlier result") from exc
    return path


def replace_atomically(path, data):
    """Replace ``path`` in one step (a reader never sees a half-written file). Only for aliases such as latest.json
    whose content is also kept in its own result file."""
    path = Path(path)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(temporary, path)
    return path
