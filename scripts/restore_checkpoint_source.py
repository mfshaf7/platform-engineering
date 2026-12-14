#!/usr/bin/env python3
"""Restore one saved worktree to a NEW offline directory."""
import argparse
from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import subprocess


def restore(src, name, dest):
    if dest.exists() or dest.is_symlink():
        raise ValueError("destination must be new")
    data = json.loads((src/"worktrees.json").read_bytes())
    info = data["trees"][name]
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+", name) or name in {".", ".."}:
        raise ValueError("invalid worktree name")
    dest.mkdir(mode=0o700)

    def git(*args, **options):
        subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "pack.threads=1",
                        *args], cwd=dest, check=True, stdout=subprocess.DEVNULL, **options)

    git("init", "-q", "-b", "main")
    if (src/"shallow").exists():
        shutil.copyfile(src/"shallow", dest/".git/shallow")
    with (src/"history.pack").open("rb") as stream:
        git("index-pack", "--stdin", stdin=stream)
    for rev in data["included"]:
        if not re.fullmatch("[0-9a-f]{40}", rev):
            raise ValueError("invalid revision")
        git("update-ref", "refs/recovery/"+rev, rev)
    if info["head"] not in data["included"]:
        raise ValueError("unknown base")
    git("update-ref", "refs/heads/main", info["head"])
    git("fsck", "--full", "--no-dangling")
    git("read-tree", "--reset", "-u", "HEAD")
    for path, entry in sorted(info["files"].items(), key=lambda v: v[1] is not None):
        out = dest/path
        if (Path(path).is_absolute() or {"..", ".git"} & set(Path(path).parts)
                or not out.parent.resolve().is_relative_to(dest.resolve())):
            raise ValueError("unsafe relative path")
        if out.is_symlink() or out.is_file():
            out.unlink()
        if entry is None:
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.is_dir():
            out.rmdir()
        if "symlink" in entry:
            out.symlink_to(entry["symlink"])
        else:
            original = src/name/"files"/path
            with original.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != entry["sha256"]:
                    raise ValueError("overlay checksum mismatch")
            shutil.copyfile(original, out)
            out.chmod(entry["mode"] & 0o777)
    patch = src/name/"index.patch"
    content = patch.read_bytes() if patch.exists() else b""
    if hashlib.sha256(content).hexdigest() != info["index"]:
        raise ValueError("staged changes missing")
    if content:
        git("apply", "--cached", "--binary", "-", input=content)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("tree")
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    restore(args.source, args.tree, args.destination)
