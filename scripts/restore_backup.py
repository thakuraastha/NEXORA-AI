"""Restore a verified SQLite backup to a NEW destination; never overwrite a running database."""

import argparse
import hashlib
from pathlib import Path
import sqlite3
import os


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    if args.destination.exists():
        raise SystemExit("Destination already exists. Preserve it and choose a new path.")
    if hashlib.sha256(args.backup.read_bytes()).hexdigest() != args.sha256:
        raise SystemExit("Backup checksum does not match")
    with sqlite3.connect(f"file:{args.backup.resolve()}?mode=ro", uri=True) as source:
        if source.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise SystemExit("Backup integrity check failed")
        os.close(os.open(args.destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with sqlite3.connect(args.destination) as target:
            source.backup(target)
    args.destination.chmod(0o600)
    print("Verified backup restored to", args.destination)


if __name__ == "__main__":
    main()
