"""Resolve and deploy exact Git commits using existing authentication."""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .manifest import SHA, RexError, redact


def git(*args, cwd=None):
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=120,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except subprocess.TimeoutExpired as exc:
        raise RexError("Git operation timed out. Check repository access and network.") from exc
    if result.returncode:
        raise RexError("Git operation failed. " + redact(result.stderr.strip()))
    return result.stdout.strip()


def verify_local(source, ref):
    if git("status", "--porcelain", cwd=source):
        raise RexError(
            "Local source has uncommitted changes. Commit or stash them before using --source."
        )
    return git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}", cwd=source)


def resolve_ref(repo, ref, source=None, *, dry_run=False):
    if not isinstance(ref, str) or not ref or ref.startswith("-") or any(c.isspace() for c in ref):
        raise RexError("Invalid Git reference")
    local = verify_local(source, ref) if source else None
    if dry_run:
        return (ref if SHA.fullmatch(ref) else local), False
    if SHA.fullmatch(ref):
        # A full SHA need not be advertised as a branch tip. The worker verifies
        # it can fetch the object and that it is a commit before checking out.
        git("ls-remote", "--", repo, "HEAD")
        if local:
            with tempfile.TemporaryDirectory(prefix="rex-ref-") as directory:
                try:
                    git("init", "--bare", "--quiet", cwd=directory)
                    git("fetch", "--no-tags", repo, ref, cwd=directory)
                except RexError as exc:
                    raise RexError(
                        "Local commit could not be verified on the remote. It may be unpushed."
                    ) from exc
        return ref, False
    if ref == "HEAD":
        candidates = ["HEAD"]
    elif ref.startswith(("refs/heads/", "refs/tags/")):
        candidates = [ref]
    else:
        candidates = [f"refs/heads/{ref}", f"refs/tags/{ref}"]
    for name in candidates:
        if name != "HEAD":
            git("check-ref-format", name)
    patterns = [
        item
        for name in candidates
        for item in ((name, name + "^{}") if name.startswith("refs/tags/") else (name,))
    ]
    refs = {}
    for line in git("ls-remote", "--", repo, *patterns).splitlines():
        sha, name = line.split("\t", 1)
        refs[name] = sha
    matches = [refs.get(name + "^{}", refs.get(name)) for name in candidates if name in refs]
    if not matches:
        if local:
            raise RexError("The local reference has no remote match. Verify it has been pushed.")
        raise RexError(f"Git reference {ref!r} was not found on the remote repository")
    if len(matches) != 1:
        raise RexError("Reference matches a branch and a tag. Specify refs/heads/… or refs/tags/…")
    if not SHA.fullmatch(matches[0]):
        raise RexError("Remote Git did not return a full commit SHA")
    if local and local != matches[0]:
        raise RexError(
            "Local and remote commits differ. The local history may be unpushed or stale."
        )
    return matches[0], True


def verify_checkout(checkout, sha):
    if checkout.is_symlink() or Path(git("rev-parse", "--show-toplevel", cwd=checkout)) != checkout:
        raise RexError("Run checkout directory was replaced")
    if git("rev-parse", "HEAD", cwd=checkout) != sha:
        raise RexError("Run checkout commit changed")
    if git("status", "--porcelain", cwd=checkout):
        raise RexError("Run checkout has uncommitted changes")


def deploy(checkout, repo, sha):
    if not SHA.fullmatch(sha):
        raise RexError("Deployment requires a full immutable commit SHA")
    if checkout.exists() or checkout.is_symlink():
        verify_checkout(checkout, sha)
        return
    with tempfile.TemporaryDirectory(prefix=".checkout-", dir=checkout.parent) as directory:
        temp = Path(directory)
        git("init", "--quiet", cwd=temp)
        git("remote", "add", "origin", repo, cwd=temp)
        git("fetch", "--no-tags", "origin", sha, cwd=temp)
        if git("cat-file", "-t", sha, cwd=temp) != "commit":
            raise RexError("Resolved Git object is not a commit")
        git("checkout", "--quiet", "--detach", sha, cwd=temp)
        verify_checkout(temp, sha)
        shutil.move(temp, checkout)
