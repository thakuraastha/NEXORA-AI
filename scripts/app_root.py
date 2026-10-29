#!/usr/bin/env python3
"""Select the reviewed app build context without evaluating user-controlled shell text."""

import json
from pathlib import Path
import re

manifest = Path(".nexora/project.json")
if manifest.exists():
    data = json.loads(manifest.read_text())
    name = data["project_name"]
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,61}", name):
        raise ValueError("Invalid app name")
    path = Path("generated_projects") / name
    if data["path"] != path.as_posix() or path.is_symlink() or not (path / "app/main.py").is_file():
        raise ValueError("Invalid reviewed application path")
    print(path.as_posix())
elif Path("templates/fastapi-tasks/app/main.py").exists():
    print("templates/fastapi-tasks")
elif Path("app/main.py").exists():
    print(".")
else:
    raise ValueError("No application build context found")
