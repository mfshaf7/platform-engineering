"""Private, release-bound execution for the two existing Console timers."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import shutil
import site
import subprocess
import sys
import tempfile

PLATFORM = "platform-engineering"
SCRIPT = Path("products/governance-operations-console/scripts/console_scheduled_release.py")
ACTIONS = ("refresh-credentials", "refresh-observations")
PROFILE_FILES = {
    "workspace-governance": "contracts/developer-integration-profiles.yaml",
    "operator-orchestration-service": "dev-integration/profiles/accepted-idea-delivery/profile.yaml",
}


class ReleaseError(RuntimeError):
    pass


def git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
    result = subprocess.run(["git", "--no-replace-objects", "-c", "core.hooksPath=" + os.devnull,
                             "-C", str(repo), *args], env=env, capture_output=True, timeout=60)
    if result.returncode:
        raise ReleaseError("Scheduled Console release source is unavailable.")
    return result.stdout


def content_digest(repo: Path) -> str:
    """Check actual file bytes, even when the index has cached equal stat data."""
    digest = hashlib.sha256()
    for path in sorted(repo.rglob("*")):
        relative = path.relative_to(repo)
        if relative.parts[0] == ".git":
            continue
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ReleaseError("Unexpected scheduled release entry.")
        if path.is_file():
            digest.update(os.fsencode(relative) + b"\0")
            with path.open("rb") as source:
                digest.update(hashlib.file_digest(source, "sha256").digest())
    return digest.hexdigest()


def verify(repo: Path, revision: str, tree: str):
    """Run before importing product code, including any ignored Python modules."""
    if (not all(re.fullmatch("[0-9a-f]{40}", ref) for ref in (revision, tree))
            or repo.parent.resolve() != repo.parent or repo.parent.stat().st_mode & 0o077
            or repo.parent.stat().st_uid != os.getuid()
            or repo.resolve() != repo or not (repo / ".git").is_dir()
            or (repo / ".git").is_symlink() or repo.stat().st_uid != os.getuid()
            or repo.stat().st_mode & 0o077 or (repo / ".git/objects/info/alternates").exists()
            or git(repo, "diff", "--cached", "--name-only", revision)
            or git(repo, "rev-parse", "HEAD", "HEAD^{tree}").decode().splitlines() != [revision, tree]
            or git(repo, "status", "--porcelain", "--ignored", "--untracked-files=all")):
        raise ReleaseError("Scheduled Console code differs from the installed release. Reactivate the reviewed release.")


def retire_previous(state, current):
    """Keep the running and one previous copy. Skip anything we cannot prove disposable."""
    root = state / "scheduled"
    if root.resolve() != root or current.parent != root or not current.is_dir():
        return
    candidates = sorted((item for item in root.iterdir() if item != current
                         and re.fullmatch("[0-9a-f]{40}", item.name)
                         and not item.is_symlink() and item.is_dir()),
                        key=lambda item: item.stat().st_mtime_ns, reverse=True)
    for repo in candidates[1:]:
        try:
            tree = git(repo, "rev-parse", "HEAD^{tree}").decode().strip()
            verify(repo, repo.name, tree)
            if (not (repo / SCRIPT).is_file() or git(repo, "remote")
                    or (repo / ".git/console-release").read_text() != content_digest(repo)
                    or git(repo, "for-each-ref", "--format=%(refname)").strip() != b"refs/heads/main"
                    or (repo / ".git/worktrees").exists()):
                continue
            shutil.rmtree(repo)
        except (OSError, ReleaseError, subprocess.TimeoutExpired):
            print("Preserved an unverified scheduled release for inspection.", file=sys.stderr)


def install(source: Path, state: Path, security: dict) -> Path:
    """Build only on activation. Never copy a developer's index, files or ignored code."""
    revision, tree = security["platform_revision"], security["platform_tree"]
    if not all(re.fullmatch("[0-9a-f]{40}", ref) for ref in (revision, tree)):
        raise ReleaseError("Scheduled Console release requires an exact revision and tree.")
    root = state / "scheduled"
    root.mkdir(mode=0o700, exist_ok=True)
    if root.resolve() != root or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ReleaseError("Scheduled release directory must be private.")
    repo = root / revision
    if not repo.exists() and not repo.is_symlink():
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            staged = Path(tmp) / PLATFORM
            staged.mkdir(mode=0o700)
            git(staged, "init", "-q", "-b", "main")
            # Fetch one commit and its ancestry. No remote, branches from the
            # source, hardlinks, alternates or worktree registration survive.
            git(staged, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules",
                "--no-write-fetch-head", "--", source.as_uri(), revision)
            git(staged, "checkout", "--quiet", "-B", "main", revision)
            verify(staged, revision, tree)
            (staged / ".git/console-release").write_text(content_digest(staged))
            staged.rename(repo)
    verify(repo, revision, tree)
    if (repo / ".git/console-release").read_text() != content_digest(repo):
        raise ReleaseError("Scheduled release contents changed.")
    return repo


@contextmanager
def profile_workspace(workspace, revisions):
    """Pin the two target definitions, while reading live runner-owned sessions.

    A new published profile suspension must withhold issuance even before the
    next deployment. Unrelated registry entries may advance independently.
    """
    import yaml

    profile = "accepted-idea-delivery"
    with tempfile.TemporaryDirectory(prefix="console-renewal-") as directory:
        root = Path(directory)
        (root / ".dev-integration").symlink_to(workspace / ".dev-integration", target_is_directory=True)
        for name, relative in PROFILE_FILES.items():
            repo = workspace / name
            accepted = git(repo, "show", f"{revisions[name]}:{relative}")
            current = git(repo, "show", f"refs/remotes/origin/main:{relative}")
            if name == "workspace-governance":
                try:
                    bound, published = (yaml.safe_load(raw)["profiles"][profile] for raw in (accepted, current))
                except (KeyError, TypeError, yaml.YAMLError):
                    raise ReleaseError("The active delivery profile admission is unavailable.") from None
                if (not isinstance(bound, dict) or bound != published or bound.get("lifecycle") != "active"
                        or bound.get("runtime_owner") != PLATFORM
                        or bound.get("owner_repo") != "operator-orchestration-service"
                        or bound.get("profile_path") != PROFILE_FILES["operator-orchestration-service"]):
                    raise ReleaseError("The active delivery profile admission changed.")
            elif current != accepted:
                raise ReleaseError("The published delivery target changed.")
            target = root / name / relative
            target.parent.mkdir(mode=0o700, parents=True)
            target.write_bytes(accepted)
        yield root


def command(python, repo, action):
    """Bind the bootstrap itself in the unit, then check the rest before any imports."""
    if action not in ACTIONS:
        raise ReleaseError("Unsupported scheduled Console action.")
    revision, tree = git(repo, "rev-parse", "HEAD", "HEAD^{tree}").decode().splitlines()
    verify(repo, revision, tree)
    launcher = repo / SCRIPT
    digest = hashlib.sha256(launcher.read_bytes()).hexdigest()
    bootstrap = (
        "import hashlib,sys;from pathlib import Path;"
        "p=Path(sys.argv[1]);raw=p.read_bytes();"
        "hashlib.sha256(raw).hexdigest()==sys.argv[2] or sys.exit('Scheduled Console launcher changed');"
        "exec(compile(raw,str(p),'exec'),dict(__name__='__main__',__file__=str(p)))"
    )
    content = (repo / ".git/console-release").read_text()
    if content != content_digest(repo):
        raise ReleaseError("Scheduled release contents changed before installation.")
    return [python, "-I", "-B", "-c", bootstrap, str(launcher), digest, revision, tree, content, action]


def launch(launcher, revision, tree, content, action):
    repo = launcher.parents[3]
    if action not in ACTIONS or launcher != repo / SCRIPT:
        raise ReleaseError("Unsupported scheduled Console invocation.")
    for key in list(os.environ):
        if key.startswith("GIT_") or key == "WORKSPACE_ROOT":
            del os.environ[key]
    os.environ["GIT_NO_REPLACE_OBJECTS"] = "1"
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ.pop("PYTHONPATH", None)
    verify(repo, revision, tree)
    if content != content_digest(repo):
        raise ReleaseError("Scheduled release contents changed since activation.")
    # This installation uses user-installed Python libraries (including
    # referencing). Keep -I isolation from the cwd, PYTHONPATH, .pth startup
    # hooks and usercustomize. Resolve dependencies only after code checks.
    sys.path[:0] = [str(launcher.parent), site.getusersitepackages()]
    import console_complete_runtime as runtime

    if repo != runtime.STATE_ROOT / "scheduled" / revision:
        raise ReleaseError("Scheduled job is outside the installed Console release.")
    sys.argv = [str(launcher), action]
    return runtime.main()


if __name__ == "__main__":
    try:
        raise SystemExit(launch(Path(__file__), *sys.argv[3:]))
    except (ReleaseError, OSError, subprocess.TimeoutExpired) as error:
        raise SystemExit(f"Console scheduled release check failed: {error}") from None
