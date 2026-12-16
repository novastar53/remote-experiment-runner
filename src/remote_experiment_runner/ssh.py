"""Transport a versioned stdlib worker over system SSH."""

import base64
import hashlib
import importlib.metadata
import io
import json
import os
import shlex
import subprocess
import sys
import zipfile
from pathlib import Path

from .manifest import RexError, redact

WORKER_MODULES = (
    "__init__.py",
    "artifacts.py",
    "deployment.py",
    "environment.py",
    "jobs.py",
    "manifest.py",
    "preflight.py",
    "worker.py",
)
BOOTSTRAP = (
    "import base64,pathlib,runpy,sys,tempfile; "
    "temp=tempfile.TemporaryDirectory(prefix='rex-worker-'); "
    "p=pathlib.Path(temp.name)/'worker.pyz'; "
    "p.write_bytes(base64.b64decode(sys.argv.pop(1))); "
    "sys.argv[0]=str(p); runpy.run_path(str(p),run_name='__main__')"
)


class Unreachable(RexError):
    """No response was received from the worker."""


def worker_bundle():
    source = Path(__file__).parent
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            zipfile.ZipInfo("__main__.py"),
            "from remote_experiment_runner.worker import main\nmain()\n",
            compress_type=zipfile.ZIP_DEFLATED,
        )
        for name in WORKER_MODULES:
            archive.writestr(
                zipfile.ZipInfo(f"remote_experiment_runner/{name}"),
                (source / name).read_bytes(),
                compress_type=zipfile.ZIP_DEFLATED,
            )
    return stream.getvalue()


def provenance():
    try:
        distribution = importlib.metadata.distribution("remote-experiment-runner")
        source = json.loads(distribution.read_text("direct_url.json") or "{}")
        revision = source.get("vcs_info", {}).get("commit_id")
        version = distribution.version
    except importlib.metadata.PackageNotFoundError:
        revision, version = None, "0.1.0"
    return {
        "version": version,
        "source_revision": revision,
        "worker_sha256": hashlib.sha256(worker_bundle()).hexdigest(),
    }


def ssh_options(timeout):
    return [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={timeout}",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
    ]


def invoke(host, operation, payload, timeout=10, *, interactive=False):
    encoded = base64.b64encode(worker_bundle()).decode("ascii")
    args = ["python3", "-B", "-c", BOOTSTRAP, encoded, operation, json.dumps(payload)]
    if host == "local":
        args[0] = sys.executable
        launched = args
    else:
        launched = [
            *ssh_options(timeout),
            *(["-tt"] if operation == "attach" else ["-T"]),
            "--",
            host,
            shlex.join(args),
        ]
    if len(launched[-1].encode()) > 120_000:
        raise RexError(
            "Configuration payload is too large for SSH. Put large inputs in the repository."
        )
    try:
        result = subprocess.run(launched, capture_output=not interactive, text=True)
    except KeyboardInterrupt:
        if operation in {"attach", "stream"}:
            return None
        raise
    if result.returncode == 255 and host != "local":
        raise Unreachable(
            "SSH host is unreachable or authentication failed. "
            + redact((result.stderr or "").strip())
        )
    if interactive:
        if result.returncode:
            raise RexError(f"{operation} exited with code {result.returncode}")
        return None
    try:
        response = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        detail = redact(result.stderr.strip())
        raise RexError("Worker did not produce a valid response. " + detail) from exc
    if result.returncode:
        raise RexError(response.get("error", f"Worker exited with code {result.returncode}"))
    return response


def transfer(host, source, destination, timeout):
    source = source.rstrip("/") + "/"
    options = ["rsync", "-rt", "--protect-args"]
    if host != "local":
        options += ["-e", shlex.join(ssh_options(timeout))]
        source = f"{host}:{source}"
    process = subprocess.run(
        [*options, "--", source, os.fspath(destination) + "/"],
        capture_output=True,
        text=True,
    )
    if process.returncode:
        raise RexError("rsync transfer failed. " + redact(process.stderr.strip()))
