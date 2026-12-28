"""Worker entry point. Input and output use a small versioned JSON protocol."""

import json
import os
import subprocess
import sys
from pathlib import Path

from . import artifacts, preflight
from .jobs import Run
from .manifest import RexError, lock, redact


def run_action(action, request):
    root = Path(request["root"]).expanduser().resolve()
    remote = not request.get("local", False)
    if remote and sys.platform != "linux":
        raise RexError("SSH workers must run Linux. Use the local backend on macOS.")
    if action == "match":
        env = os.environ.copy()
        if request["mask"] is not None:
            env["CUDA_VISIBLE_DEVICES"] = request["mask"]
        return preflight.report(
            root, {**request["resources"], "checks": []}, env, hardware_only=True
        )
    if action == "preflight" and not request.get("run_id"):
        return preflight.report(root, request["config"]["resources"])
    run = Run(root, request["run_id"], local=not remote)
    if action == "supervise":
        run.supervise()
        return None
    if action in {"setup", "start"}:
        run.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with lock(run.directory / "control.lock"):
            manifest = run.prepare(request)
            if action == "setup":
                return manifest
            return run.start()
    if not run.manifest_path.is_file():
        raise RexError("Unknown run ID on the worker. Verify the configured host and root.")
    if action == "status":
        return run.reconcile()
    if action == "stream":
        run.stream()
        return None
    if action == "attach":
        run.attach()
        return None
    state = run.reconcile()
    if action == "inspect":
        return {"manifest": run.manifest(), "status": state}
    with lock(run.directory / "control.lock"):
        if action == "stop":
            return run.stop()
        if action == "preflight":
            if state["state"] != "ready":
                raise RexError("Project preflight requires a ready run")
            return run.check()
        if action == "pull":
            return artifacts.export(
                run, run.manifest()["configuration"]["artifacts"], state["state"]
            )
    raise RexError(f"Unknown worker command {action}")


def main():
    os.umask(0o077)
    action, raw = sys.argv[1:]
    try:
        response = run_action(action, json.loads(raw))
        if response is not None:
            print(json.dumps(response, allow_nan=False))
    except (RexError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        error = redact(str(exc))
        if action in {"attach", "stream", "supervise"}:
            print(error, file=sys.stderr)
        else:
            print(json.dumps({"error": error}))
        raise SystemExit(1) from exc
