"""Atomic JSON records and shared input validation."""

import datetime
import fcntl
import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path

IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,78}\Z")
SHA = re.compile(r"[a-f0-9]{40}\Z")
HOST = re.compile(r"(?:[A-Za-z0-9_.-]+@)?[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
SECRET_KEY = re.compile(
    r"(?i)(?:^|[-_])(?:token|password|passwd|secret|credentials?|api_key|private_key|access_key)(?:$|[-_])"
)
SECRET_TEXT = re.compile(
    r"(?i)(?:hf_[a-z0-9]{12,}|gh[pousr]_[a-z0-9]{12,}|github_pat_[a-z0-9_]+"
    r"|AKIA[A-Z0-9]{16}|https?://[^/\s@]+@|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)


class RexError(Exception):
    """An actionable CLI or worker error."""


def check_identifier(value, label):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise RexError(f"Invalid {label}. Use letters, digits, underscores and hyphens.")
    return value


def secure_value(value):
    """Reject common credential formats before recording user-supplied data."""
    if isinstance(value, dict):
        for key, item in value.items():
            if SECRET_KEY.search(key):
                raise RexError("Secret fields belong in the worker's credential store")
            secure_value(item)
    elif isinstance(value, list):
        for item in value:
            secure_value(item)
    elif isinstance(value, str) and (
        SECRET_TEXT.search(value)
        or re.search(r"(?i)--(?:api[-_]key|password|token|secret)(?:=|\s|$)", value)
    ):
        raise RexError("Credentials in recorded configuration or provenance are forbidden")


def redact(text):
    for key, value in os.environ.items():
        if SECRET_KEY.search(key) and len(value) >= 6:
            text = text.replace(value, "[redacted]")
    return SECRET_TEXT.sub("[redacted]", text)


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def stable_json(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def config_hash(config):
    return hashlib.sha256(stable_json(config).encode()).hexdigest()


def write_json(path, value):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".rex-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, allow_nan=False)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(path):
    with path.open("rb") as stream:
        return {
            "bytes": path.stat().st_size,
            "sha256": hashlib.file_digest(stream, "sha256").hexdigest(),
        }


@contextmanager
def lock(path, *, wait=True):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield
