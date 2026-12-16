"""Fetch a pinned CI tool binary (linux/amd64) and print its path; fail closed on any checksum mismatch.

The Cloud Build fallback (scripts/ci/cloud_ci.sh) runs in the pinned Python image, which has no Docker
daemon, so the scanners that .github/workflows/ci.yml runs as digest-pinned containers run here as the
same versions' release binaries. Each release archive is pinned by version and sha256 (the value GitHub
publishes for the asset and the project's own checksums file agree on it). The Trivy binary inside the
archive is byte-identical to /usr/local/bin/trivy in the aquasec/trivy:0.69.3 image ci.yml uses; the
Kyverno CLI is the release build of the same commit (e63308f1) as the ghcr.io/kyverno/kyverno-cli:v1.19.2
image that scripts/ci/policy_check.py runs.

Archives are cached under .ci-bin/ (gitignored) and re-verified on every use; the binary is re-extracted
from the verified archive each time, so a modified cache is never executed. No shell, no retries.
Usage: python3 scripts/ci/tools.py --env-file .ci-bin/tools.env kyverno trivy kubeconform
"""
import argparse
import hashlib
from pathlib import Path
import platform
import shlex
import sys
import tarfile
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / ".ci-bin"
# name: (version, release archive URL, archive sha256, binary member of the archive)
TOOLS = {
    "kyverno": ("1.19.2",
                "https://github.com/kyverno/kyverno/releases/download/v1.19.2/kyverno-cli_v1.19.2_linux_x86_64.tar.gz",
                "357eaf1df8bc24ddd5a73979fadeaae6a032e8710f11af264229756e4956bf4a", "kyverno"),
    "trivy": ("0.69.3",
              "https://github.com/aquasecurity/trivy/releases/download/v0.69.3/trivy_0.69.3_Linux-64bit.tar.gz",
              "1816b632dfe529869c740c0913e36bd1629cb7688bd5634f4a858c1d57c88b75", "trivy"),
    "kubeconform": ("0.8.0",
                    "https://github.com/yannh/kubeconform/releases/download/v0.8.0/kubeconform-linux-amd64.tar.gz",
                    "9bc2bffbf71f261128533edaf912153948b7ff238f9a531ae6d34466ec287883", "kubeconform"),
}


class ChecksumMismatch(Exception):
    pass


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def download(url, target):
    # Fixed https URLs from the table above only.
    if not url.startswith("https://github.com/"):
        raise ValueError(f"Refusing to fetch from {url}")
    with urllib.request.urlopen(url, timeout=120) as response, open(target, "wb") as stream:  # nosec B310
        while block := response.read(1 << 20):
            stream.write(block)


def fetch(name, cache=CACHE, fetcher=download):
    """Path to the verified, freshly extracted binary of a pinned tool."""
    version, url, expected, member = TOOLS[name]
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / url.rsplit("/", 1)[1]
    if not archive.exists() or sha256(archive) != expected:
        partial = archive.with_name(archive.name + ".partial")
        fetcher(url, partial)
        actual = sha256(partial)
        if actual != expected:
            partial.unlink()
            raise ChecksumMismatch(f"{name} {version}: sha256 {actual} != pinned {expected}; nothing was extracted")
        partial.replace(archive)
    directory = cache / f"{name}-{version}"
    directory.mkdir(exist_ok=True)
    binary = directory / member
    with tarfile.open(archive) as bundle:
        entry = bundle.getmember(member)
        if not entry.isfile():
            raise ChecksumMismatch(f"{name} {version}: archive member {member} is not a regular file")
        source = bundle.extractfile(entry)
        binary.unlink(missing_ok=True)
        with open(binary, "wb") as stream:
            while block := source.read(1 << 20):
                stream.write(block)
    binary.chmod(0o755)
    return binary


def main(argv):
    """Fetch and verify each named tool; write NAME=path lines (e.g. KUBECONFORM=...) to --env-file."""
    parser = argparse.ArgumentParser(description="Fetch pinned, sha256-verified CI tool binaries")
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("tools", nargs="+", choices=sorted(TOOLS))
    args = parser.parse_args(argv[1:])
    if platform.system() != "Linux" or platform.machine() not in {"x86_64", "amd64"}:
        print("Pinned CI tools are linux/amd64 binaries; run inside the CI image (see cloud_ci.sh)", file=sys.stderr)
        return 2
    args.env_file.unlink(missing_ok=True)
    lines = []
    for name in args.tools:
        try:
            binary = fetch(name)
        except ChecksumMismatch as exc:
            print(f"Checksum verification failed: {exc}", file=sys.stderr)
            return 1
        print(f"{name} {TOOLS[name][0]} verified (sha256 {TOOLS[name][2]}): {binary}")
        lines.append(f"{name.upper()}={shlex.quote(str(binary))}\n")
    args.env_file.write_text("".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
