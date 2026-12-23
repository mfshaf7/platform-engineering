#!/usr/bin/env python3
"""Operator-local Platform recovery. See docs/runbooks/automatic-checkpoints.md."""
import argparse
import datetime as dt
import fcntl
import gzip
import hashlib
import json
import os
from contextlib import closing
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess as sp
import sys
import tarfile
import tempfile
import time

HOME = Path.home()
STATE = HOME / ".local/state/platform-core-recovery/automatic"
BOOT = Path("/proc/sys/kernel/random/boot_id")
CLIENT = Path("/usr/local/lib/platform-engineering/runtime-integrity/local_recovery.py")
MIB = 1 << 20
DIGEST = re.compile(r"[0-9a-f]{40}")
IGNORED = {".git", "node_modules", "logs", "vault-token", "management-token",
           "auth.json", "logins", "startup-logs", "source-checkout-locks"}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def save(path, value):
    tmp = path.with_suffix(".new")
    with tmp.open("w") as out:
        json.dump(value, out, sort_keys=True, indent=2)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def run(*cmd, cwd=None, stdin=None, out=None, timeout=180):
    result = sp.run(cmd, cwd=cwd, input=stdin, timeout=timeout, stderr=sp.PIPE,
                    stdout=sp.PIPE if out is None else out, check=False)
    if result.returncode:
        # Avoid writing arguments, database errors or captured output into the journal.
        raise RuntimeError(f"{Path(cmd[0]).name} {str(cmd[1])[:25]} failed ({result.returncode})")
    return result.stdout or b""


def git(repo, *args):
    return run("git", *args, cwd=repo).decode().strip()


def copy_file(src, dst):
    require(not src.is_symlink() and src.is_file(), "unsafe or missing capture input")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    require(sha(src) == sha(dst), "input changed during capture")


def intake_snapshot(src, dst):
    """Copy a committed SQLite view, never a mixture of live pages and journals."""
    db = src / "requests.sqlite"
    for path, kind in ((src, stat.S_ISDIR), (db, stat.S_ISREG)):
        info = path.lstat()
        require(kind(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
                "unsafe Intake storage")
    for sidecar in ("-journal", "-wal", "-shm"):
        require(not (src / (db.name + sidecar)).is_symlink(), "unsafe Intake journal")
    dst.mkdir(mode=0o700, parents=True, exist_ok=False)
    target = dst / db.name
    target.touch(mode=0o600, exist_ok=False)
    deadline = time.monotonic() + 30

    def progress(status, remaining, total):
        require(time.monotonic() < deadline, "Intake snapshot timed out")

    with closing(sqlite3.connect(db.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)) as reader:
        with closing(sqlite3.connect(target)) as writer:
            reader.backup(writer, pages=256, progress=progress, sleep=0.1)
            require(writer.execute("PRAGMA quick_check").fetchall() == [("ok",)], "invalid Intake snapshot")
            writer.execute("SELECT id, source, status, reviewer FROM requests LIMIT 0")


def tree(src, dst):
    for base, dirs, files in os.walk(src, onerror=lambda err: sys.exit(err.errno)):
        base = Path(base)
        if base == src and src.name == "delivery-work-session-state":
            name = "delivery-intake-requests"
            if name in dirs or name in files:
                require(name in dirs, "invalid Intake directory")
                intake_snapshot(src / name, dst / name)
                dirs.remove(name)
        dirs[:] = [n for n in dirs if n not in IGNORED and not (base/n).is_symlink()]
        for name in files:
            p = base / name
            if (name in IGNORED or p.is_symlink() or not p.is_file() or
                    p.suffix in {".pem", ".key", ".pid", ".tmp", ".part", ".log", ".lock", ".sock"}):
                continue
            copy_file(p, dst / p.relative_to(src))


def changes(repo, dst):
    """Store a portable overlay, including staged-only changes and deletions."""
    def names(*args):
        return set(run("git", *args, cwd=repo).split(b"\0")) - {b""}
    dirty = names("diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", "HEAD")
    new = names("ls-files", "-z", "--others", "--exclude-standard")
    staged = run("git", "diff", "--cached", "--no-ext-diff", "--no-textconv",
                 "--binary", "--full-index", "HEAD", cwd=repo)
    result = {}
    for raw in sorted(dirty | new):
        name = os.fsdecode(raw)
        src = repo/name
        require(src.parent.resolve().is_relative_to(repo.resolve()), "unsafe worktree path")
        if src.is_symlink():
            result[name] = {"symlink": os.readlink(src)}
        elif src.is_file():
            dest = dst/"files"/name
            copy_file(src, dest)
            result[name] = {"sha256": sha(dest), "mode": stat.S_IMODE(dest.stat().st_mode)}
        else:
            require(not src.exists() and raw not in new, "unsupported nested checkout")
            result[name] = None
    if staged:
        dst.mkdir(parents=True, exist_ok=True)
        (dst/"index.patch").write_bytes(staged)
    return {"head": git(repo, "rev-parse", "HEAD"), "files": result,
            "index": hashlib.sha256(staged).hexdigest()}


def remote_heads(sources):
    fields = []
    for i, (name, url) in enumerate(sorted(sources.items())):
        m = re.fullmatch(r"git@github.com:([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)\.git", url)
        require(m and m[2] == name, "unrecognized remote")
        fields.append(f'r{i}:repository(owner:"{m[1]}",name:"{name}")' +
                      '{ref(qualifiedName:"refs/heads/main"){target{oid}}}')
    body = json.loads(run("gh", "api", "graphql", "-f", "query=query{"+" ".join(fields)+"}", timeout=25))
    refs = {n: body["data"][f"r{i}"]["ref"]["target"]["oid"] for i, n in enumerate(sorted(sources))}
    require(all(DIGEST.fullmatch(v) for v in refs.values()), "invalid remote revision")
    return refs


def worktrees(root, parked):
    yield "main", root
    data = run("git", "worktree", "list", "--porcelain", "-z", cwd=root)
    for field in data.split(b"\0"):
        if field.startswith(b"worktree "):
            path = Path(os.fsdecode(field[9:]))
            if path != root and path.is_dir():
                yield "work-" + hashlib.sha256(field).hexdigest()[:16], path
    for path in parked:
        yield "parked-" + path.name, path


def pack(repo, refs, out):
    require(all(DIGEST.fullmatch(x) for x in refs), "invalid git revision")
    with out.open("xb") as target:
        run("git", "-c", "pack.threads=1", "-c", "pack.windowMemory=20m",
            "-c", "pack.deltaCacheSize=16m", "pack-objects", "--revs", "--stdout",
            "--delta-base-offset", "--window=2", "--depth=12", cwd=repo,
            stdin=("\n".join(sorted(refs))+"\n").encode(), out=target)


def source(c, target, remote, transitions=()):
    w, parked = Path(c["workspace"]), Path(c["candidates"])
    dest = target/"source"
    dest.mkdir()
    roots = {p.parent.name for p in w.glob("*/.git")}
    require(roots == set(c["sources"]), "workspace inventory changed, review backup scope")
    candidates = read(parked.parent/"recovered-candidates.json") if parked.exists() else {}
    by_name = {n: [] for n in roots}
    for label, info in candidates.items():
        directory = parked/label
        require(directory.is_dir() and directory.resolve().parent == parked.resolve(), "missing parked work")
        repo = git(directory, "rev-parse", "--git-common-dir")
        by_name[Path(repo).parent.name].append(directory)
    if candidates:
        copy_file(parked.parent/"recovered-candidates.json", dest/"parked.json")
    for name in sorted(roots):
        repo, folder = w/name, dest/name
        folder.mkdir()
        require(git(repo, "remote", "get-url", "origin") == c["sources"][name], "remote changed")
        index = {}
        for label, path in worktrees(repo, by_name[name]):
            info = changes(path, folder/label)
            index[label] = dict(info, original=str(path))
        refs = {v["head"] for v in index.values()}
        refs.add(git(repo, "rev-parse", "refs/heads/main"))
        refs.add(git(repo, "rev-parse", "refs/remotes/origin/main"))
        moves = [m for m in transitions if m["repo"] == name]
        local_main = git(repo, "rev-parse", "refs/heads/main")
        for move in moves:
            for rev in (move["old"], move["new"]):
                if rev != "0"*40:
                    require(DIGEST.fullmatch(rev), "invalid queued revision")
                    refs.add(rev)
        for rev in refs:
            require(git(repo, "cat-file", "-t", rev) == "commit", "missing source base")
        # An unseen GitHub merge is fetched without updating local tracking
        # refs, FETCH_HEAD, branches, or the operator's working files.
        head = remote.get(name)
        if head and head not in refs:
            require(DIGEST.fullmatch(head), "invalid upstream")
            if sp.run(["git","cat-file","-e",head+"^{commit}"], cwd=repo, capture_output=True).returncode:
                run("git", "fetch", "--no-write-fetch-head", "--no-tags", "--no-auto-maintenance",
                    c["sources"][name], head, cwd=repo, timeout=75)
            refs.add(head)
        pack(repo, refs, folder/"history.pack")
        require(git(repo, "rev-parse", "refs/heads/main") == local_main, "main changed during snapshot")
        shallow = repo/".git/shallow"
        if shallow.exists():
            copy_file(shallow, folder/"shallow")
        save(folder/"worktrees.json", {"trees": index, "github": head, "changes": moves,
             "main": local_main, "included": sorted(refs)})


def signature(root):
    return {str(p.relative_to(root)): sha(p) for p in sorted(root.rglob("*")) if p.is_file()}


def capture_pg(c, target, pods):
    data = []
    for ns, profile in c["db"].items():
        matches = [(i["metadata"]["name"], k["name"]) for i in pods if i["metadata"]["namespace"] == ns
                   and i["status"]["phase"] == "Running" and not i["metadata"].get("deletionTimestamp")
                   for k in i["spec"]["containers"]
                   if any(v["ready"] and v["name"] == k["name"] for v in i["status"].get("containerStatuses", []))
                   and re.search(r"/?postgres(ql)?[:@]", k["image"])]
        require(len(matches) == 1, "PostgreSQL server missing or ambiguous")
        pod, container = matches[0]
        prefix = ["kubectl", "-n", ns, "exec", pod, "-c", container, "--", "sh", "-ec", '''
if [ -n "${POSTGRES_PASSWORD_FILE:-}" ]; then
 export PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")"
else
 export PGPASSWORD="$POSTGRES_PASSWORD"
fi
export PGOPTIONS="-c default_transaction_read_only=on"
exec "$@" -U "${POSTGRES_USER:-postgres}"''', "backup"]
        sql = [*prefix, "psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-d", "postgres", "-c"]
        names = run(*sql, "SELECT datname FROM pg_database WHERE datallowconn AND NOT datistemplate ORDER BY 1").decode().splitlines()
        require(set(profile["names"]) <= set(names), "expected database missing")
        for name in names:
            require(re.fullmatch(r"[A-Za-z0-9_.-]+", name), "unsupported database name")
            file = target/(profile["prefix"]+"--"+name+".dump")
            with file.open("xb") as dump:
                run(*prefix, "pg_dump", "-d", name, "--lock-wait-timeout=10s", "-Fc",
                    "-Z", "1", "--no-owner", out=dump, timeout=420)
            with file.open("rb") as dump:
                require(dump.read(5) == b"PGDMP" and file.stat().st_size > 600, "invalid database dump")
            data.append(dict(namespace=ns, database=name, file=file.name))
    return data


VOLUME_ROOT = "/var/lib/rancher/k3s/storage"


def volume_plan(c, pods, pvs):
    sources = {(ns, claim) for ns, claim in c["volumes"]}
    require(len(sources) == len(c["volumes"]), "duplicate volume enrollment")
    owners = set(c["db"]) | {ns for ns, _ in sources}
    discovered = {(p["metadata"]["namespace"], v["persistentVolumeClaim"]["claimName"])
                  for p in pods if p["metadata"]["namespace"] in owners
                  for v in p["spec"].get("volumes", []) if "persistentVolumeClaim" in v
                  and "postgres" not in v["persistentVolumeClaim"]["claimName"]}
    require(discovered <= sources, "new operational volume needs backup enrollment")
    plan = {}
    for ns, claim in c["volumes"]:
        require(re.fullmatch(r"[a-z0-9][a-z0-9-]*", ns) and
                re.fullmatch(r"[a-z0-9][a-z0-9.-]*", claim), "invalid volume enrollment")
        paths = [item["spec"].get("local", {}).get("path", "") for item in pvs
                 if item["status"]["phase"] == "Bound"
                 and item["spec"].get("claimRef", {}).get("namespace") == ns
                 and item["spec"]["claimRef"]["name"] == claim]
        require(len(paths) == 1 and re.fullmatch(re.escape(VOLUME_ROOT) + r"/pvc-[0-9a-f-]{36}_" +
                re.escape(ns+"_"+claim), paths[0]), "invalid or missing local volume")
        plan[Path(paths[0]).name] = dict(namespace=ns, claim=claim, file=ns+"--"+claim+".tgz")
    require(len({v["file"] for v in plan.values()}) == len(plan), "duplicate volume filename")
    return plan


def enroll_volumes(c):
    """Explicit administration only. Never called by a timer or export."""
    scripts = Path(__file__).resolve().parent
    installer = scripts/"install_local_recovery.py"
    policy = scripts.parent/"products/governance-operations-console/runtime-integrity-policy.json"
    require(installer.is_file() and policy.is_file(), "enroll from the reviewed Platform checkout")
    require(read(policy)["distribution"] == c["distro"], "wrong backup distribution")
    pods = json.loads(run("kubectl", "get", "pods", "-A", "-o", "json"))["items"]
    pvs = json.loads(run("kubectl", "get", "pv", "-o", "json"))["items"]
    plan = volume_plan(c, pods, pvs)
    require(plan, "no enrolled volumes")
    digests = [sha(src) for src in (scripts/CLIENT.name, scripts/"runtime_artifact_integrity.py", policy)]
    require(digests == [sha(CLIENT.parent/name) for name in
                        (CLIENT.name, "runtime_artifact_integrity.py", "policy.json")],
            "install the reviewed recovery service first")
    run("/mnt/c/Windows/System32/wsl.exe", "-d", c["distro"], "-u", "root", "--exec",
        "/usr/bin/python3", "-IB", installer, str(os.getuid()), *digests, "--enroll",
        stdin=json.dumps(list(plan)).encode())
    print(f"Enrolled {len(plan)} bound volumes for local backup")


def split_volumes(stream, plan, dest):
    # GNU tar visits named roots in argument order. Never extract a path supplied by tar.
    with gzip.GzipFile(fileobj=stream, mode="rb") as raw, tarfile.open(fileobj=raw, mode="r:") as batch:
        member = batch.next()
        for root, entry in plan.items():
            require(member and member.name == root and member.isdir(), "missing or unexpected volume root")
            file = dest/entry["file"]
            with tarfile.open(file, "x:gz", format=tarfile.GNU_FORMAT) as archive:
                while member and (member.name == root or member.name.startswith(root+"/")):
                    name = "." + member.name[len(root):]
                    require((member.isfile() or member.isdir()) and ".." not in name.split("/")
                            and not member.pax_headers, "unsafe volume entry")
                    archive.addfile(member.replace(name=name), batch.extractfile(member) if member.isfile() else None)
                    batch.members.clear()
                    archive.members.clear()
                    member = batch.next()
                    require(not member or member.name != root, "duplicate volume root")
            run("gzip", "-t", file)
            with tarfile.open(file, "r:gz") as check:
                first = check.next()
                require(first and first.name == "." and first.isdir(), "invalid volume archive root")
                while item := check.next():
                    require((item.isfile() or item.isdir()) and item.name.startswith("./")
                            and ".." not in item.name.split("/"), "unsafe volume archive")
                    check.members.clear()
        require(member is None, "unexpected volume in export")
        # tarfile accepts missing end blocks. Check both the tar terminator and gzip trailer.
        raw.seek(batch.offset)
        limit = tarfile.RECORDSIZE + tarfile.BLOCKSIZE
        padding = raw.read(limit + 1)
        require(2*tarfile.BLOCKSIZE <= len(padding) <= limit and not any(padding)
                and (batch.offset + len(padding)) % tarfile.RECORDSIZE == 0,
                "invalid volume export trailer")


def export_volumes(c, plan, dest):
    if not plan:
        return
    # The system service independently holds the exact binding list. Never
    # supply a path to root. Keep the compressed stream in private scratch.
    info = CLIENT.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
            "unsafe local recovery client")
    request = hashlib.sha256(json.dumps(list(plan)).encode()).hexdigest()
    with tempfile.TemporaryFile(dir=dest) as stream:
        run("/usr/bin/python3", "-IB", CLIENT, "--export", request,
            out=stream, timeout=180*len(plan))
        stream.seek(0)
        split_volumes(stream, plan, dest)


def capture_data(c, target):
    dest = target/"data"
    dest.mkdir()
    pods = json.loads(run("kubectl", "get", "pods", "-A", "-o", "json"))["items"]
    pvs = json.loads(run("kubectl", "get", "pv", "-o", "json"))["items"]
    plan = volume_plan(c, pods, pvs)
    databases = capture_pg(c, dest, pods)
    export_volumes(c, plan, dest)
    save(dest/"inventory.json", {"databases": databases, "volumes": list(plan.values())})


def capture_host(c, target, full):
    rt, win = Path(c["runtime"]), Path(c["windows"])
    dest = target/"host"
    for name in ["active.json", "core-online.json", "artifact-recovery.json"]:
        copy_file(rt/name, dest/"runtime"/name)
    for name in ["private", "record-authority", "oos-platform-operation", "oos-repository-custody",
                 "project-runtime", "provider", "intake-owner-sources", "retired-intake-owner-sources"]:
        tree(rt/name, dest/"runtime"/name)
    for name in ["governance-console", "workspace-intake/receipts", "product-publication",
                 "workspace-intake-receipts", "proposal-target-bootstrap"]:
        tree(rt.parent/name, dest/"platform"/name)
    for action in ["status", "activate", "refresh-credentials"]:
        files = sorted((rt/"receipts").glob("*-"+action+".json"))
        if files:
            copy_file(files[-1], dest/"runtime/receipts"/files[-1].name)
    workspace = Path(c["workspace"])
    sessions = workspace/".dev-integration"
    for folder in sessions.glob("*/"+HOME.name):
        if folder.is_dir() and (folder/"current-session.yaml").is_file() and "smoke" not in folder.parent.name:
            for f in ["current-session.yaml", "local-secrets.env"]:
                if (folder/f).is_file():
                    copy_file(folder/f, dest/"sessions"/folder.parent.name/f)
    delivery = sessions/"accepted-idea-delivery"/HOME.name
    require((delivery/"current-session.yaml").is_file(), "delivery session missing")
    for name in ("completion-evidence receipts workspace-inventory-state workspace-intake-state "
                 "delivery-work-session-state agent-console-state lifecycle-transition-state "
                 "model-profile-request-state product-publication prototype-closure prototype-landing "
                 "prototype-maturity proposal-target-application orchestration-activation "
                 "orchestration-retirement").split():
        tree(delivery/name, dest/"delivery"/name)
    if not full:
        return
    for src in [Path("/etc/wsl.conf"), win/".wslconfig", STATE/"config.json", Path(__file__).resolve()]:
        copy_file(src, dest/"startup"/src.name)
    handoff = workspace/"workspace-governance/docs/archive/session-handoff-current.md"
    if handoff.exists():
        copy_file(handoff, dest/"handoff.md")
    for p in (HOME/".config/systemd/user").iterdir():
        if p.name.startswith(("workspace-devint-", "governance-console-", "platform-checkpoint.")):
            if p.is_dir():
                tree(p, dest/"systemd"/p.name)
            else:
                copy_file(p, dest/"systemd"/p.name)
    location = win/"AppData/Local/OpenClaw"
    for p in (location/"bootstrap").glob("*.ps1"):
        copy_file(p, dest/"startup"/p.name)
    copy_file(location/"vault/platform-vault-init.cms", dest/"startup/platform-vault-init.cms")
    (dest/"startup/task.xml").write_bytes(run("/mnt/c/Windows/System32/schtasks.exe",
                                               "/Query", "/TN", r"\PlatformCoreHostStack", "/XML"))
    run("vault", "operator", "raft", "snapshot", "save", dest/"vault.snap")
    run("vault", "operator", "raft", "snapshot", "inspect", "-details", dest/"vault.snap")


FAULT = re.compile(r"segfault|invalid opcode|general protection|ext4-fs error|I/O error|"
                   r"oom.kill|out of memory|hardware error|machine check|memory failure|Oops:|BUG:|"
                   r"device offline error|Aborting journal on device", re.I)
BLOCKS = Path("/sys/class/block")
EXT4 = Path("/sys/fs/ext4")
UUIDS = Path("/dev/disk/by-uuid")
MOUNTS = Path("/proc/self/mountinfo")


def docker_recovery(log, faults):
    """Accept for review only the detach, replay and CLI remount sequence on WSL."""
    why = "unresolved kernel fault, backup paused for investigation"
    # Match whole kernel messages. Never guess by disk letter, age or an error substring.
    disk = re.fullmatch(r"device offline error, dev (sd[a-z]+), sector \d+ op 0x1:\(WRITE\) .*", faults[0])
    require(disk is not None, why)
    old = disk[1]
    writes = rf"device offline error, dev {old}, sector \d+ op 0x1:\(WRITE\) .*"
    require(len(faults) >= 5 and faults[1] == f"Aborting journal on device {old}-8." and
            all(re.fullmatch(writes, f) for f in faults[2:-3]) and
            re.fullmatch(rf"Buffer I/O error on dev {old}, logical block \d+, lost sync page write", faults[-3]) and
            faults[-2] == f"JBD2: I/O error when updating journal superblock for {old}-8.", why)
    iso = re.fullmatch(r"I/O error, dev (loop\d+), sector \d+ op 0x0:\(READ\) .*", faults[-1])
    require(iso is not None and not (BLOCKS/old).exists(), why)
    loop = iso[1]
    tail = log.rsplit(faults[-1], 1)[-1]
    unmount = re.search(rf"EXT4-fs \({old}\): unmounting filesystem ([a-f0-9-]{{36}})\.", tail)
    require(unmount is not None, why)
    uuid = unmount[1]
    current = (UUIDS/uuid).resolve(strict=True).name
    require(re.fullmatch("sd[a-z]+", current) and current != old, why)
    after = tail[unmount.end():]
    replay = f"EXT4-fs ({current}): recovery complete"
    mount = f"EXT4-fs ({current}): mounted filesystem {uuid} r/w "
    require(replay in after and mount in after.split(replay, 1)[1] and
            f"{loop}: detected capacity change from 0 to " in after.split(mount, 1)[1], why)
    require((BLOCKS/current/"ro").read_text().strip() == "0" and
            (BLOCKS/loop/"ro").read_text().strip() == "1" and
            (EXT4/current/"errors_count").is_file() and
            all(p.read_text().strip() == "0" for p in EXT4.glob("*/errors_count")), why)
    backing = (BLOCKS/loop/"loop/backing_file").read_text().strip()
    require(re.fullmatch(r"/mnt/docker-desktop-disk/isocache/entries/docker-wsl-cli\.iso/[a-f0-9]{64}",
                         backing), why)
    mounts = [line.split() for line in MOUNTS.read_text().splitlines()
              if f" - iso9660 /dev/{loop} " in line]
    require(any(len(m) > 5 and m[4] == "/mnt/wsl/docker-desktop/cli-tools"
                and "ro" in m[5].split(",") for m in mounts), why)
    return [old, uuid, current, loop, backing]


def reviewed_incident(log):
    lines = [line for line in log.splitlines() if FAULT.search(line)]
    if not lines:
        return None
    faults = [re.sub(r"^\[\s*\d+\.\d+\] ", "", line) for line in lines]
    try:
        identity = docker_recovery(log, faults)
    except OSError as exc:
        raise RuntimeError("device evidence unavailable, backup paused for investigation") from exc
    evidence = [BOOT.read_text().strip(), lines, identity]
    return hashlib.sha256(json.dumps(evidence).encode()).hexdigest()


def check_kernel(log, checkpoint=False):
    if not FAULT.search(log):
        return
    why = "kernel fault detected, backup paused for investigation"
    receipt = STATE/"reviewed-docker-recovery"
    require(checkpoint and receipt.is_file() and not receipt.is_symlink() and
            receipt.stat().st_uid == os.getuid() and not receipt.stat().st_mode & 0o077, why)
    require(read(receipt) == reviewed_incident(log), why)


def review_recovery(action, args):
    incident = reviewed_incident(run("dmesg").decode(errors="replace"))
    require(incident, "no recovered Docker fault to review")
    if action == "review-docker-recovery":
        require(not args, "no additional arguments expected")
        print("Recovered Docker disk. Review the kernel log and both stores before resuming.")
        print(incident)
        return
    require(args == [incident], "incident changed or not confirmed")
    save(STATE/"reviewed-docker-recovery", incident)
    print("Recorded this boot's reviewed Docker incident. Run a checkpoint to verify recovery.")


def healthy(c, heavy, *, checkpoint=False):
    if Path("/proc/pressure/memory").exists():
        pressure = float(Path("/proc/pressure/memory").read_text().split()[1].split("=")[1])
        available = int(re.search(r"MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text())[1])
        require(pressure < 5 and available >= (2048 if heavy else 1024)*1024, "memory pressure, deferred")
    check_kernel(run("dmesg").decode(errors="replace"), checkpoint)
    boot_time = int(time.time()-float(Path("/proc/uptime").read_text().split()[0]))
    dumps = Path(c["windows"])/"AppData/Local/Temp/wsl-crashes"
    require(not any(p.stat().st_mtime > boot_time for p in dumps.glob("*.dmp")), "new WSL crash dump")
    if heavy:
        ps = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
        free = run(ps, "-NoProfile", "-NonInteractive", "-Command",
                   "(Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory", timeout=30)
        require(int(free.strip()) >= 3*1024*1024, "Windows memory low, deferred")


def deployment(c):
    root = Path(c["runtime"])
    online = read(root/"core-online.json")
    active = read(root/"active.json")
    require(online["boot_id"] == BOOT.read_text().strip(), "waiting for startup")
    receipt = Path(online["core_receipt"])
    require(receipt.resolve().parent == root/"receipts", "invalid runtime receipt")
    result = read(receipt)
    proof = result["proof"]
    require(online["security_decision_digest"] == active["security_decision_digest"]
            == result["security"]["decision_digest"] and proof["core_online"] is True
            and proof["composition_current"] is True and proof["console_status"] == "current",
            "runtime has not confirmed readiness")
    return sha(root/"active.json")


def restic(c, num, *args, cwd=None):
    folder = Path(c["repos"][num])
    require(sha(folder/"config") == c["identities"][num], "wrong recovery store")
    return run("restic", *args, "-r", folder, "--password-file", c["key"], timeout=1200, cwd=cwd)


def snapshots(c, num):
    return json.loads(restic(c, num, "snapshots", "--json", "--host", "platform-core"))


def verify(c, num, item, temp):
    with tempfile.TemporaryDirectory(dir=temp) as name:
        dest = Path(name)
        restic(c, num, "restore", item["id"], "--target", dest, "--verify")
        require(sha(dest/"manifest.json") == item["manifest"], "wrong manifest")
        expected = read(dest/"manifest.json")
        for file, digest in expected.items():
            require(sha(dest/file) == digest, "snapshot content mismatch")


def complete(c, pending, state, temp):
    # Reconcile the exact immutable ID on both sides after any interruption.
    verify(c, 0, pending, temp)
    original = pending["id"]
    def existing():
        return [x for x in snapshots(c, 1) if x.get("original") == original]
    if not existing():
        restic(c, 1, "copy", "--from-repo", c["repos"][0],
               "--from-password-file", c["key"], original)
    found = existing()
    require(len(found) == 1, "mirror snapshot not uniquely identified")
    mirror = found[0]["id"]
    verify(c, 1, dict(pending, id=mirror), temp)
    state["history"][original] = dict(pending, mirror=mirror)
    state["times"][pending["kind"]] = pending["at"]
    if "source" in pending:
        state["source"] = pending["source"]
        state["times"]["work"] = pending["at"]
    if pending["kind"] in {"full", "after-deploy", "before-deploy"}:
        state["times"]["data"] = pending["at"]
    if "deployment" in pending and pending["kind"] != "before-deploy":
        state["deployment"] = pending["deployment"]
        state.pop("ready_deployment", None)
    if pending["kind"] == "after-deploy":
        state["last_verified_deployment"] = original
    state.pop("pending", None)
    save(STATE/"status.json", state)
    print("Verified both recovery stores", pending["kind"], original[:12], mirror[:12], flush=True)


def publish(c, state, temp, kind, remote, reason, transitions=()):
    heavy = kind not in ("work", "merge", "before-merge")
    full = kind in ("full", "before-deploy", "after-deploy")
    healthy(c, heavy, checkpoint=True)
    item = {"kind": kind, "at": int(time.time()), "reason": reason}
    if kind != "data":
        source(c, temp, remote, transitions)
        stable = {}
        for folder in (temp/"source").iterdir():
            if folder.is_dir():
                info = read(folder/"worktrees.json")
                info.pop("changes")
                stable[folder.name] = info
        item["source"] = hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()
        if kind == "work" and item["source"] == state.get("source"):
            state["times"]["work"] = item["at"]
            save(STATE/"status.json", state)
            print("No source changes")
            return
    if heavy:
        marker = deployment(c)
        capture_data(c, temp)
        capture_host(c, temp, full)
        require(deployment(c) == marker, "deployment changed during capture")
        if full:
            item["deployment"] = marker
    healthy(c, False, checkpoint=True)
    save(temp/"manifest.json", signature(temp))
    item["manifest"] = sha(temp/"manifest.json")
    result = restic(c, 0, "backup", "--json", "--host", "platform-core", "--tag", kind,
                    "--tag", item["manifest"], "--read-concurrency", "1", ".", cwd=temp)
    summary = json.loads(result.splitlines()[-1])
    require(summary["message_type"] == "summary", "missing backup receipt")
    found = [x for x in snapshots(c, 0) if x["id"].startswith(summary["snapshot_id"])]
    require(len(found) == 1, "primary snapshot missing")
    item["id"] = found[0]["id"]
    state["pending"] = item
    save(STATE/"status.json", state)
    complete(c, item, state, temp.parent)


def retain(rows, mirror):
    """Return verified IDs to retain, independently on each drive."""
    keep = set()
    # A repeated completion must never consume the last rollback point.
    for kind in ("before-deploy", "after-deploy"):
        latest = max((r for r in rows if r["kind"] == kind), key=lambda r: r["at"], default=None)
        if latest:
            keep.add(latest["id"])
    for kinds, recent, daily, weekly in [
        ({"full"}, 2, 0 if mirror else 7, 0 if mirror else 4),
        ({"work", "merge", "before-merge"}, 2 if mirror else 96, 0 if mirror else 7, 0),
        ({"data"}, 2 if mirror else 24, 0 if mirror else 7, 0),
        ({"before-deploy", "after-deploy"}, 0 if mirror else 12, 0 if mirror else 7, 0),
    ]:
        dates, weeks = set(), set()
        subset = sorted((r for r in rows if r["kind"] in kinds), key=lambda r: -r["at"])
        for i, item in enumerate(subset):
            day = dt.date.fromtimestamp(item["at"])
            week = day.isocalendar()[:2]
            if i < recent or (len(dates) < daily and day not in dates) or (
                    len(weeks) < weekly and week not in weeks):
                keep.add(item["id"])
            dates.add(day)
            weeks.add(week)
    return keep


def rotate(c, state):
    rows = list(state["history"].values())
    if sum(r["kind"] == "full" for r in rows) < 3:
        return
    stores = [{x["id"] for x in snapshots(c, n)} for n in (0, 1)]
    # A missing snapshot is an incident, never a request to mirror its deletion.
    for n, field in [(1, "mirror"), (0, "id")]:
        expected = {r[field] for r in rows if field in r}
        require(expected <= stores[n], "missing backup, retention stopped")
        restic(c, n, "check", "--read-data")
    for n, field in [(1, "mirror"), (0, "id")]:
        protected = retain(rows, n)
        doomed = [r for r in rows if field in r and r["id"] not in protected]
        if not doomed:
            continue
        if not n:
            require(all("mirror" not in r for r in doomed), "mirror still retained")
        restic(c, n, "forget", *[r[field] for r in doomed])
        for row in doomed:
            if n:
                row.pop(field)
            else:
                require("mirror" not in row, "mirror still retained")
                del state["history"][row["id"]]
        save(STATE/"status.json", state)
        if time.time() - state.get("pruned"+str(n), 0) > 7*86400:
            restic(c, n, "prune", "--max-repack-size", "512M")
            state["pruned"+str(n)] = int(time.time())
            save(STATE/"status.json", state)


def choose(now, state, event, deployed, ready):
    last = state["times"]
    if ready and deployed != state.get("deployment"):
        return "after-deploy"
    if ready and now-last.get("full", 0) >= 86400:
        return "full"
    if event:
        return "merge"
    if ready and now-last.get("data", 0) >= 3600:
        return "data"
    if now-last.get("work", 0) >= 900:
        return "work"
    return None


def wait_for_deploy_hook(state, deployed, now):
    """Give the normal completion hook first chance after readiness."""
    pending = state.get("ready_deployment", {})
    if pending.get("marker") != deployed:
        state["ready_deployment"] = {"marker": deployed, "at": now}
        return True
    return 0 <= now - pending["at"] < 120


def queued():
    return sorted((STATE/"events").glob("*.json"))


def notify(name, phase):
    """Durable notifications only. Never run backup work inside a Git ref lock."""
    c = read(STATE/"config.json")
    require(name in c["sources"], "unknown repository")
    for line in sys.stdin:
        old, new, ref = line.strip().split()
        if (old == new or ref not in {"refs/heads/main", "refs/remotes/origin/main"}
                or not DIGEST.fullmatch(old) or not DIGEST.fullmatch(new)):
            continue
        key = hashlib.sha256(str((name, old, new, ref)).encode()).hexdigest()
        path = STATE/"events"/(key+".json")
        if phase == "committed":
            save(path, dict(repo=name, old=old, new=new, ref=ref, phase=phase, at=int(time.time())))


def recovery_page(state, result, num, now, *, has_archive=False):
    """Render from verified journal fields only. No external assets or local file reads in the browser."""
    from html import escape
    labels = {"work": "Work in progress", "merge": "Merge", "before-merge": "Before merge",
              "data": "Hourly data", "full": "Daily backup", "before-deploy": "Before deployment",
              "after-deploy": "After deployment"}
    def stamp(at):
        return dt.datetime.fromtimestamp(at).strftime("%d %b %Y · %H:%M:%S") if at else "Awaiting first check"

    field = "mirror" if num else "id"
    drive = "Mirror" if num else "Primary"
    rows = sorted((item for item in state["history"].values() if item["kind"] in labels and item.get(field)),
                  key=lambda item: -item["at"])
    complete = {"full", "before-deploy", "after-deploy"}
    def card(label, kinds):
        latest = next((r for r in rows if r["kind"] in kinds), None)
        if not latest:
            return f"<section>{label}<h2>Awaiting backup</h2></section>"
        identifier = escape(latest[field][:12])
        return (f'<section>{label}<h2>{stamp(latest["at"])}</h2>'
                f'{labels[latest["kind"]]} <code>{identifier}</code></section>')

    cards = (card("Latest verified backup", set(labels)) +
             card("Databases and files", complete | {"data"}) + card("Full recovery set", complete))
    successful = result == "Last check succeeded" and not state.get("pending")
    upstream = state.get("upstream", "").startswith("checked ")
    due = (now - state["times"].get("work", 0) > 1800 or
           now - state["times"].get("data", 0) > 7200 or now - state["times"].get("full", 0) > 90000)
    healthy = successful and upstream and not due and any(r["kind"] in complete for r in rows)
    note = ("Last check passed" if healthy else "Check the backup log")
    if successful and not upstream:
        note = "Remote check pending"
    elif successful and due:
        note = "Backup overdue"
    additional_link = (
        '<a href="Archive/"><b>Previous backups ↗</b>Find earlier recovery files and incident records.</a>'
        if has_archive else
        '<a href="Recovery-Tools/"><b>Recovery tools ↗</b>Open the restore scripts and recovery guides.</a>'
    )
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'">
<title>Platform recovery · {drive}</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f3f6fa;color:#132d45;font:16px/1.55 'Segoe UI',sans-serif}}
main{{max-width:1120px;margin:auto;padding:5vh 4vw}}header{{background:#102f43;color:white;padding:30px;border-radius:18px}}
header p{{color:#c9dde8;margin:6px 0}}h1{{font-size:clamp(1.8rem,4vw,2.6rem);line-height:1.15;margin:18px 0 10px}}
strong{{background:#baf4da;color:#104b39;padding:5px 12px;border-radius:15px;display:inline-block;font-size:.9rem}}
.warn{{background:#ffe3af;color:#6f3b02}}article,nav{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,255px),1fr));gap:14px;margin:20px 0}}
section,a{{background:white;border:1px solid #d7e1ea;border-radius:13px;padding:18px;color:#465e73;font-size:.94rem}}
h2{{color:#132d45;font-size:1.12rem;margin:6px 0 10px}}code{{display:block;color:#344d62;margin-top:4px}}
a{{text-decoration:none;display:block}}a:hover,a:focus-visible{{border-color:#097573;box-shadow:0 2px 8px #15384d12}}
b{{display:block;font-size:1rem;color:#006d69;margin-bottom:4px}}footer{{font-size:.9rem;color:#526779}}small{{letter-spacing:.1em}}
</style>
<main><header><small>PLATFORM CORE &nbsp; / &nbsp; {drive.upper()} COPY</small>
<h1>Recovery overview</h1><strong id="health" class="warn">Check the report time</strong>
<p>Report generated {stamp(now)} {escape(time.strftime('%Z'))}</p></header>
<article>{cards}</article>
<p>Last source check &nbsp; <bdi>{stamp(state["times"].get("work"))}</bdi> · {len(queued())} pending Git updates</p>
<h2>Recovery and records</h2>
<nav>
<a href="Recovery-Tools/RESTORE.txt"><b>Restore a backup ↗</b>Choose a restore point and follow the recovery steps.</a>
<a href="System/Logs/AUTOMATIC-STATUS.txt"><b>Backup log ↗</b>Check both drives and find snapshot IDs.</a>
<a href="Backups/Manual/"><b>Manual backups ↗</b>Open dated checkpoints and verification results.</a>
{additional_link}
<a href="System/Checksums/SHA256SUMS"><b>File checksums ↗</b>Verify recovery tools and protected files.</a>
<a href="System/Cleanup-History/"><b>Cleanup history ↗</b>Review removals and retention notes.</a>
</nav>
<footer>Times use the backup computer’s clock. Reopen this page for the latest report.
Keep a separate offline copy and store the recovery password separately.
Leave the files inside Backups/Automatic unchanged.</footer></main>
<script>
const badge=document.getElementById("health");
function refresh(){{
 const age=Date.now()/1000-{int(now)};
 const stale=age>300||age< -60;
 badge.textContent=stale?"Report out of date · check the backup log":"{note}";
 badge.className=stale||{str(not healthy).lower()}?"warn":"";
}}
refresh(); setInterval(refresh,15000);
</script></html>"""


def write_report(path, text):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            out.write(text)
            out.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def status(c, state, result):
    text = ["Platform recovery  |  " + time.strftime("%Y-%m-%d %H:%M:%S %Z"), result,
            "", "Last verified on both drives"]
    for kind in ("work", "before-merge", "merge", "data", "full", "before-deploy", "after-deploy"):
        r = max((v for v in state["history"].values() if v["kind"] == kind),
                key=lambda v: v["at"], default=None)
        if r:
            text.append(f'{kind:16} {dt.datetime.fromtimestamp(r["at"])}  E {r["id"][:12]}  C {r.get("mirror", "-")[:12]}')
    text += ["", "Last source check  " + str(dt.datetime.fromtimestamp(state["times"].get("work", 0))),
             "Pending local Git updates  " + str(len(queued())),
             "Remote check  " + state.get("upstream", "waiting"),
             "Check the user service journal if this report stops updating."]
    errors = []
    for num, repo in enumerate(c["repos"]):
        try:
            p = Path(repo)
            if sha(p/"config") != c["identities"][num]:
                errors.append(num)
                continue
            report = "\n".join(text)+"\n"
            if p.parts[-2:] == ("Backups", "Automatic"):
                root = p.parent.parent
                logs = root/"System"/"Logs"
                if logs.resolve() != logs or not logs.is_dir():
                    errors.append(num)
                    continue
                write_report(logs/"AUTOMATIC-STATUS.txt", report)
                archive = root/"Archive"
                page = recovery_page(state, result, num, time.time(),
                                     has_archive=not archive.is_symlink() and archive.is_dir())
                write_report(root/"START-HERE.html", page)
            else:
                write_report(p.parent/"AUTOMATIC-STATUS.txt", report)
        except OSError:
            errors.append(num)
    if errors:
        print("Unable to update recovery report on store(s)", errors, file=sys.stderr)


def tick(c, state, action):
    now = int(time.time())
    boot = BOOT.read_text().strip()
    healthy(c, False, checkpoint=True)
    scratch = STATE/"scratch"
    scratch.mkdir(exist_ok=True, mode=0o700)
    # TemporaryDirectory owns this run's outputs. An interrupted export can
    # contain sensitive recovery material. A name alone never transfers custody.
    require(scratch.resolve() == scratch and scratch.stat().st_uid == os.getuid()
            and not scratch.stat().st_mode & 0o077, "unsafe checkpoint scratch directory")
    if any(scratch.iterdir()):
        print("Previous checkpoint scratch requires private review", file=sys.stderr)
    if state.get("boot") != boot:
        for n in (0, 1):
            restic(c, n, "unlock")
            restic(c, n, "check")
        state["boot"] = boot
        save(STATE/"status.json", state)
    if state.get("pending"):
        complete(c, state["pending"], state, scratch)
    events = queued()
    transitions = [read(p) for p in events]
    due = now-state.get("polled", 0) >= 300
    remote = state.get("remote", {})
    changed = False
    if due or events or action != "tick":
        try:
            heads = remote_heads(c["sources"])
        except (RuntimeError, sp.TimeoutExpired, KeyError, TypeError, ValueError):
            state["upstream"] = "offline or unavailable, using last known revisions"
            state["polled"] = now
        else:
            changed = remote != heads
            remote = heads
            state["upstream"] = "checked " + time.strftime("%Y-%m-%d %H:%M:%S")
            state["polled"] = now
            if not changed:
                state.pop("observed", None)
    if changed and action == "tick" and state.get("observed") == remote:
        state["polled"] = 0
    # Coalesce related repo advances. The old and new commits are packed together.
    if action == "tick" and changed and state.get("observed") != remote:
        state.update(observed=remote, observed_at=now, polled=0)
        save(STATE/"status.json", state)
        return
    if action == "tick" and (events or changed):
        newest = max([state.get("observed_at", 0)] + [int(p.stat().st_mtime) for p in events])
        if now-newest < 60:
            return
    try:
        deployed = deployment(c)
    except (RuntimeError, OSError, KeyError, ValueError):
        deployed = None
    mode = choose(now, state, events or changed, deployed, bool(deployed)) if action == "tick" else action
    if action in ("before-deploy", "after-deploy") and not deployed:
        # Never create a startup dependency on the service being restored.
        if not (Path(c["runtime"])/"core-online.json").exists() or read(
                Path(c["runtime"])/"core-online.json").get("boot_id") != boot:
            state["deferred_activation"] = True
            save(STATE/"status.json", state)
            print("No running baseline on this boot. Capture queued for readiness.")
            return
    if action == "tick" and deployed and state.get("deferred_activation"):
        mode = "after-deploy"
    if action == "tick" and mode == "after-deploy" and wait_for_deploy_hook(state, deployed, now):
        # Leave notices queued until a snapshot actually includes them.
        save(STATE/"status.json", state)
        return
    if mode:
        if mode in {"full", "after-deploy"} and action == "tick":
            try:
                capabilities = run("vault", "token", "capabilities", "sys/storage/raft/snapshot", timeout=10)
                require(b"read" in capabilities or b"root" in capabilities, "Vault read unavailable")
            except (RuntimeError, sp.TimeoutExpired):
                mode = "work" if events or changed or now-state["times"].get("work",0) >= 900 else "data"
                if mode == "data" and now-state["times"].get("data",0) < 3600:
                    raise RuntimeError("Vault access needs renewal, daily backup pending")
                state["vault_due"] = True
            else:
                state.pop("vault_due", None)
        require(shutil.disk_usage(STATE).free > 2048*MIB, "insufficient staging space")
        for repo in c["repos"]:
            require(shutil.disk_usage(repo).free > 2048*MIB, "backup destination low on space")
        with tempfile.TemporaryDirectory(prefix="job-", dir=scratch) as tmp:
            publish(c, state, Path(tmp), mode, remote, "scheduled" if action == "tick" else "operator path", transitions)
        if mode == "after-deploy":
            state.pop("deferred_activation", None)
        if mode != "data":
            if changed:
                state.update(remote=remote, polled=now)
            for path, original in zip(events, transitions):
                if path.exists() and original == read(path):
                    path.unlink(missing_ok=True)
        if mode == "full":
            save(STATE/"status.json", state)
            rotate(c, state)
    save(STATE/"status.json", state)
    if mode == "full":
        state.pop("vault_due", None)
        save(STATE/"status.json", state)
    if action == "tick" and state.get("vault_due"):
        raise RuntimeError("Vault access needs renewal, daily backup pending")
    if action == "tick" and not deployed and now-state["times"].get("data", 0) >= 3600:
        raise RuntimeError("operational backup waiting for runtime readiness")


def install():
    """Install from a reviewed checkout. Never replace an unrelated hook."""
    c = read(STATE/"config.json")
    hooks = {}
    for name in c["sources"]:
        require(re.fullmatch(r"[a-zA-Z0-9._-]+", name) and name not in {".", ".."}, "bad repository")
        repo = Path(c["workspace"])/name
        hook = repo/".git/hooks/reference-transaction"
        configured = sp.run(["git", "config", "--get", "core.hooksPath"], cwd=repo, capture_output=True)
        require(configured.returncode == 1, "custom hooks path requires review")
        text = ('#!/bin/sh\n# platform-checkpoint notification v1\n'
                'if [ "$1" = committed ]; then\n'
                '  /usr/bin/python3 -I "$HOME/.local/state/platform-core-recovery/automatic/runner.py" '
                'notify '+name+' "$1" || echo "Backup notification failed" >&2\nfi\nexit 0\n')
        require(not hook.is_symlink() and (not hook.exists() or hook.read_text() == text),
                "existing reference hook requires review")
        hooks[hook] = text
    (STATE/"events").mkdir(exist_ok=True)
    copy_file(Path(__file__).resolve(), STATE/"runner.next")
    (STATE/"runner.next").replace(STATE/"runner.py")
    for hook, text in hooks.items():
        if not hook.exists():
            hook.parent.mkdir(exist_ok=True)
            with hook.open("x") as f:
                f.write(text)
            hook.chmod(0o700)
    units = HOME/".config/systemd/user"
    units.mkdir(parents=True, exist_ok=True)
    service = units/"platform-checkpoint.service"
    timer = units/"platform-checkpoint.timer"
    for path in [service,timer]:
        require(not path.is_symlink() and (not path.exists() or
                path.read_text().startswith("# Platform checkpoint v1")), "unmanaged unit")
    service.write_text("""# Platform checkpoint v1
[Unit]
Description=Verify and mirror local Platform recovery snapshots

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I %h/.local/state/platform-core-recovery/automatic/runner.py tick
Nice=15
IOSchedulingClass=idle
CPUQuota=75%
MemoryHigh=512M
MemoryMax=1G
TimeoutStartSec=30min
UMask=0077
""")
    timer.write_text("""# Platform checkpoint v1
[Unit]
Description=Check for pending recovery work

[Timer]
OnStartupSec=5min
OnUnitActiveSec=1min
AccuracySec=5s

[Install]
WantedBy=timers.target
""")
    run("systemctl", "--user", "daemon-reload")
    run("systemctl", "--user", "enable", "--now", timer.name)


def notify_storage(previous, state):
    """Best effort only, outside the backup lock and only on a new verified pair."""
    completed = state.get("last_verified_deployment")
    if not completed or completed == previous:
        return
    unit = HOME / ".config/systemd/user/platform-dev-storage.service"
    try:
        if not unit.is_file() or unit.is_symlink() or not unit.read_text().startswith(
                "# Platform dev storage v2\n"):
            return
        run("systemctl", "--user", "start", "--no-block", unit.name, timeout=10)
    except (OSError, RuntimeError, UnicodeError, sp.TimeoutExpired):
        print("Storage maintenance deferred. Check the service journal.", file=sys.stderr)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["install", "enroll-volumes", "before-merge", "tick", "work", "full", "data", "before-deploy",
                                        "after-deploy", "merge", "notify", "review-docker-recovery",
                                        "resume-docker-recovery"])
    parser.add_argument("args", nargs="*")
    args = parser.parse_args()
    if args.action == "install":
        install()
        return
    if args.action == "notify":
        notify(*args.args)
        return
    os.environ.update(PATH=str(HOME/".local/bin")+":/usr/local/bin:/usr/bin:/bin", GOMAXPROCS="2",
                      GOMEMLIMIT="256MiB", KUBECONFIG="/etc/rancher/k3s/k3s.yaml",
                      VAULT_ADDR="http://127.0.0.1:32200", GIT_OPTIONAL_LOCKS="0",
                      GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1")
    with (STATE/"lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        c = read(STATE/"config.json")
        if args.action == "enroll-volumes":
            enroll_volumes(c)
            return
        key = Path(c["key"])
        require(not key.is_symlink() and not (key.stat().st_mode & 0o077) and
                key.stat().st_uid == os.getuid(), "insecure archive key")
        state = read(STATE/"status.json") if (STATE/"status.json").exists() else dict(history={}, times={})
        if args.action in ("review-docker-recovery", "resume-docker-recovery"):
            review_recovery(args.action, args.args)
            return
        previous = state.get("last_verified_deployment")
        try:
            tick(c, state, args.action)
        except Exception as exc:
            status(c, state, "Deferred or failed  " + (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__))
            raise
        status(c, state, "Last check succeeded" if not state.get("pending") else "Verification pending")
    notify_storage(previous, state)


if __name__ == "__main__":
    main()
