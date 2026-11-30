"""Create reviewed hash locks from pip --dry-run --report output and pinned runtime inputs.

Uses only the standard library. Run deliberately when updating dependencies, never in CI.
Release hashes are obtained from PyPI over HTTPS and then committed for review.
"""
import argparse
import concurrent.futures
import json
from pathlib import Path
import re
import urllib.request


def release(requirement):
    name, version = requirement.split("==")
    request = urllib.request.Request(f"https://pypi.org/pypi/{name}/{version}/json")
    with urllib.request.urlopen(request, timeout=30) as response:
        metadata = json.load(response)
    hashes = sorted({file["digests"]["sha256"] for file in metadata["urls"] if not file.get("yanked")})
    if not hashes:
        raise ValueError(f"No release artifacts for {requirement}")
    return requirement + " \\\n" + " \\\n".join("    --hash=sha256:" + value for value in hashes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--pins", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if bool(args.report) == bool(args.pins):
        parser.error("Select exactly one input")
    if args.report:
        data = json.loads(args.report.read_text())
        pins = [item["metadata"]["name"].lower().replace("_", "-") + "==" + item["metadata"]["version"]
                for item in data["install"]]
    else:
        pins = re.findall(r"^([A-Za-z0-9._-]+==[^\s\\]+)", args.pins.read_text(), flags=re.M)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        entries = list(executor.map(release, sorted(set(pins), key=str.lower)))
    args.output.write_text("# Fully pinned release artifacts; regenerate deliberately with scripts/ci/lock_dependencies.py.\n"
                           + "\n".join(entries) + "\n")
    print(f"Locked {len(entries)} packages in {args.output}")


if __name__ == "__main__":
    main()
