"""Bounded read-after-write check after a successful GHCR manifest publication.

Only the exact image's 'not found' response is polled. Never retry a push, scan,
assertion, authentication failure, network failure or any deployment operation.
"""
import json
import re
import subprocess
import sys
import time


def inspect(image, run=subprocess.run, sleep=time.sleep):
    if not re.fullmatch(r"ghcr\.io/[a-z0-9._/-]+:[a-f0-9]{40}", image):
        raise ValueError("Expected the exact published GHCR commit image")
    expected = f"ERROR: {image}: not found"
    for attempt in range(1, 4):
        # Read-only registry operation. Called only after both architecture pushes and
        # imagetools create have succeeded; the workflow's set -e preserves that order.
        result = run(['docker', 'buildx', 'imagetools', 'inspect', image],
                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30, check=False)
        print(result.stdout, end='' if result.stdout.endswith('\n') else '\n', flush=True)
        print(json.dumps({'operation': 'published_manifest_read', 'attempt': attempt,
                          'exit_code': result.returncode}), flush=True)
        if result.returncode == 0:
            return 0
        lines = result.stdout.strip().splitlines()
        if lines != [expected] or attempt == 3:
            return result.returncode if result.returncode > 0 else 1
        sleep(2 * attempt)
    return 1


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: inspect_published_image.py ghcr.io/owner/repository:full-commit-sha')
    raise SystemExit(inspect(sys.argv[1]))
