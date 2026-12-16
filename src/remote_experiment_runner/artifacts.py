"""Scoped artifact snapshots and verification."""

import fnmatch
import hashlib
import os
import re
import secrets
import shutil
import stat
import tempfile
from contextlib import ExitStack
from pathlib import Path, PurePosixPath

from .manifest import RexError, digest, read_json, write_json

INVENTORY = "SHA256SUMS.json"
METADATA = (
    "manifest.json",
    "status.json",
    "preflight.json",
    "setup.stdout.log",
    "setup.stderr.log",
    "stdout.log",
    "stderr.log",
)
PRIVATE_DIRS = {".git", ".ssh", ".gnupg", ".venv", "venv", ".cache", ".aws", ".config"}
PRIVATE_FILE = re.compile(
    r"(?i)(^\.env(?:\.|$)|credentials?|id_(rsa|ed25519)|private[-_]?key|"
    r"^tokens?(?:\.|$)|\.pem$|\.key$|\.p12$|^\.netrc$)"
)


def match(name, pattern):
    def visit(parts, rules):
        if not rules:
            return not parts
        if rules[0] == "**":
            return visit(parts, rules[1:]) or (bool(parts) and visit(parts[1:], rules))
        return (
            bool(parts) and fnmatch.fnmatchcase(parts[0], rules[0]) and visit(parts[1:], rules[1:])
        )

    return visit(PurePosixPath(name).parts, PurePosixPath(pattern).parts)


def selected(run, rules):
    for tree in ("artifacts", "checkout"):
        root = run.directory / tree
        for directory, dirs, files in os.walk(root, followlinks=False):
            path = Path(directory)
            dirs[:] = [
                name for name in dirs if name not in PRIVATE_DIRS and not (path / name).is_symlink()
            ]
            for name in sorted(files):
                file = path / name
                relative = file.relative_to(run.directory).as_posix()
                if file.is_symlink() or PRIVATE_FILE.search(name):
                    continue
                if any(match(relative, pattern) for pattern in rules["include"]) and not any(
                    match(relative, pattern) for pattern in rules["exclude"]
                ):
                    yield relative


def verified_copy(root, name, destination=None):
    """Read only regular files and refuse symlinks in every path component."""
    parts = PurePosixPath(name).parts
    with ExitStack() as cleanup:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        directory = os.open(root, flags)
        cleanup.callback(os.close, directory)
        for part in parts[:-1]:
            directory = os.open(part, flags, dir_fd=directory)
            cleanup.callback(os.close, directory)
        fd = os.open(parts[-1], os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK, dir_fd=directory)
        source = cleanup.enter_context(os.fdopen(fd, "rb"))
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise RexError("Artifact is not a regular file")
        output = None
        if destination is not None:
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            output = cleanup.enter_context(target.open("xb"))
        checksum = hashlib.sha256()
        remaining = before.st_size
        while remaining:
            block = source.read(min(remaining, 1 << 20))
            if not block:
                break
            remaining -= len(block)
            checksum.update(block)
            if output:
                output.write(block)
        after = os.fstat(source.fileno())
        if remaining or (after.st_ctime_ns, after.st_mtime_ns, after.st_size) != (
            before.st_ctime_ns,
            before.st_mtime_ns,
            before.st_size,
        ):
            raise RexError("File changed during snapshot")
        return {"bytes": before.st_size, "sha256": checksum.hexdigest()}


def inventory(run, rules, destination=None, *, metadata=False):
    paths = selected(run, rules)
    if metadata:
        paths = [*paths, *(name for name in METADATA if (run.directory / name).is_file())]
    files, skipped = {}, []
    for name in paths:
        try:
            files[name] = verified_copy(run.directory, name, destination)
        except (OSError, RexError) as exc:
            skipped.append({"path": name, "reason": type(exc).__name__})
            if destination is not None:
                (destination / name).unlink(missing_ok=True)
    return files, skipped


def export(run, rules, state):
    snapshots = run.directory / "snapshots"
    snapshots.mkdir(exist_ok=True)
    if snapshots.is_symlink():
        raise RexError("Snapshot directory was replaced")
    identifier = secrets.token_hex(10)
    destination = snapshots / identifier
    destination.mkdir(mode=0o700)
    try:
        files, skipped = inventory(run, rules, destination, metadata=True)
        index = {
            "schema_version": 1,
            "snapshot": identifier,
            "run_id": run.id,
            "final": state in {"completed", "failed", "interrupted"} and not skipped,
            "state": state,
            "files": files,
            "skipped": skipped,
        }
        write_json(destination / INVENTORY, index)
    except BaseException:
        shutil.rmtree(destination)
        raise
    return {"directory": str(destination), "snapshot": identifier}


def verify(directory, run_id, snapshot):
    manifest = directory / INVENTORY
    if not manifest.is_file() or manifest.is_symlink():
        raise RexError("Missing or symlinked artifact manifest")
    index = read_json(manifest)
    if (index.get("schema_version"), index.get("run_id"), index.get("snapshot")) != (
        1,
        run_id,
        snapshot,
    ):
        raise RexError("Artifact manifest identity does not match the requested snapshot")
    expected = index.get("files")
    if not isinstance(expected, dict):
        raise RexError("Invalid artifact manifest")
    for name in expected:
        path = PurePosixPath(name)
        if (
            path.is_absolute()
            or ".." in path.parts
            or path.as_posix() != name
            or name in {".", INVENTORY}
        ):
            raise RexError("Unsafe path in artifact manifest")
    paths = set()
    for entry in directory.rglob("*"):
        if entry.is_symlink():
            raise RexError("Symlinks are forbidden in artifact downloads")
        if entry.is_file():
            paths.add(entry.relative_to(directory).as_posix())
        elif not entry.is_dir():
            raise RexError("Unexpected file type in artifact downloads")
    if paths != {*expected, INVENTORY}:
        raise RexError("Artifact download does not match the file inventory")
    for name, checksum in expected.items():
        if digest(directory / name) != checksum:
            raise RexError(f"Artifact checksum or length mismatch: {name}")
    return index


def receive(root, host, run_id, snapshot, remote, transfer, timeout):
    if not re.fullmatch(r"[a-f0-9]{20}", snapshot) or not remote.startswith("/") or "\n" in remote:
        raise RexError("Invalid artifact snapshot location")
    remote_path = PurePosixPath(remote)
    if ".." in remote_path.parts or remote_path.parts[-4:] != (
        "runs",
        run_id,
        "snapshots",
        snapshot,
    ):
        raise RexError("Remote export is outside the expected run snapshot path")
    destination = root / run_id
    destination.mkdir(parents=True, exist_ok=True)
    if destination.is_symlink():
        raise RexError("Local result directory is a symlink")
    with tempfile.TemporaryDirectory(dir=destination, prefix=".fetch-") as work:
        temporary = Path(work) / "artifacts"
        temporary.mkdir()
        transfer(host, remote, temporary, timeout)
        index = verify(temporary, run_id, snapshot)
        target = destination / snapshot
        target.mkdir()  # Reserve an absent path before installing the verified snapshot.
        try:
            os.rename(temporary, target)
        except OSError:
            target.rmdir()
            raise
    return {"directory": str(target), "snapshot": index}
