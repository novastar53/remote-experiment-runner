"""Detached job lifecycle shared by SSH and local execution."""

import contextlib
import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import artifacts, environment, preflight
from .deployment import deploy, verify_checkout
from .manifest import (
    RexError,
    check_identifier,
    config_hash,
    lock,
    now,
    read_json,
    redact,
    secure_value,
    write_json,
)

ACTIVE = {"launching", "running"}
FINAL = {"completed", "failed", "interrupted"}


class Run:
    def __init__(self, root, run_id, local=False):
        self.root = Path(root).expanduser().resolve()
        self.id = check_identifier(run_id, "run ID")
        self.directory = self.root / "runs" / self.id
        if self.directory.is_symlink() or (self.root / "runs").is_symlink():
            raise RexError("Run directory was replaced by a symlink")
        self.checkout = self.directory / "checkout"
        self.artifacts = self.directory / "artifacts"
        self.state_path = self.directory / "status.json"
        self.manifest_path = self.directory / "manifest.json"
        self.local = local
        fingerprint = hashlib.sha256(os.fsencode(self.root)).hexdigest()[:10]
        self.session = f"rex-{fingerprint}-{self.id}"

    def state(self):
        return read_json(self.state_path)

    def manifest(self):
        return read_json(self.manifest_path)

    def update_state(self, state, **fields):
        previous = self.state() if self.state_path.exists() else {}
        write_json(self.state_path, {**previous, **fields, "state": state, "updated_at": now()})

    def update_manifest(self, **fields):
        write_json(self.manifest_path, {**self.manifest(), **fields})

    def prepare(self, request):
        config, commit = request["config"], request["commit"]
        configuration_hash = config_hash(config)
        if self.manifest_path.exists():
            previous = self.manifest()
            if (
                previous["configuration_hash"],
                previous["resolved_commit"],
                previous["requested_ref"],
            ) != (configuration_hash, commit, request["ref"]):
                raise RexError(
                    "Run ID is already associated with a different configuration or Git revision"
                )
            if self.state()["state"] == "ready":
                verify_checkout(self.checkout, commit)
                return previous
            raise RexError(
                f"Run ID already exists in state {self.state()['state']}. Choose a new ID."
            )
        self.artifacts.mkdir(mode=0o700)
        self.update_state("created", run_id=self.id, created_at=now(), exit_status=None)
        manifest = {
            "schema_version": 1,
            "runner": request["runner"],
            "run_id": self.id,
            "project": config["project"]["name"],
            "repository": config["project"]["repository"],
            "requested_ref": request["ref"],
            "resolved_commit": commit,
            "configuration_hash": configuration_hash,
            "configuration": config,
            "host": request["host"],
            "backend": "local" if self.local else "ssh",
            "created_at": now(),
            "setup_commands": config["environment"]["setup"],
            "workload_command": config["run"]["command"],
            "provenance": config["provenance"],
            "start_at": None,
            "finish_at": None,
            "exit_status": None,
            "artifact_files": {},
        }
        write_json(self.manifest_path, manifest)
        self.update_state("preparing", phase="setup")
        statuses = []
        try:
            deploy(self.checkout, manifest["repository"], commit)
            env, paths = environment.build_environment(self, config)
            for argv in config["environment"]["setup"]:
                verify_checkout(self.checkout, commit)
                process = environment.launch(argv, self.checkout, env)
                code = environment.collect(
                    process,
                    self.directory / "setup.stdout.log",
                    self.directory / "setup.stderr.log",
                )
                statuses.append(exit_status(code))
                if code:
                    raise RexError(
                        f"Setup command {len(statuses)} exited with code {exit_status(code)}"
                    )
            verify_checkout(self.checkout, commit)
            details = environment.describe(self, config, env, paths, statuses)
            self.update_manifest(environment=details, setup_exit_status=0)
        except (OSError, RexError) as exc:
            suffix = statuses[-1] if statuses and statuses[-1] else 1
            self.update_manifest(
                setup_exit_status=suffix,
                setup_command_exit_statuses=statuses,
                finish_at=now(),
                exit_status=suffix,
            )
            self.update_state("failed", phase="setup", exit_status=suffix, reason=redact(str(exc)))
            raise
        self.update_state("ready")
        return self.manifest()

    def check(self):
        manifest = self.manifest()
        config = manifest["configuration"]
        env, _ = environment.build_environment(self, config)
        try:
            result = preflight.report(self.directory, config["resources"], env, cwd=self.checkout)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            result = {
                "schema_version": 1,
                "passed": False,
                "errors": [redact(str(exc))],
                "warnings": [],
            }
        write_json(self.directory / "preflight.json", result)
        self.update_manifest(hardware=result)
        return result

    def start(self):
        if self.state()["state"] != "ready":
            raise RexError("Only a ready run can start")
        verify_checkout(self.checkout, self.manifest()["resolved_commit"])
        if not self.local and not shutil.which("tmux"):
            raise RexError("tmux is missing on the Linux worker. Install it before launching.")
        report = self.check()
        if not report["passed"]:
            raise RexError("Resource preflight failed. " + " ".join(report["errors"]))
        bundle = self.directory / "worker.pyz"
        shutil.copyfile(sys.argv[0], bundle)
        payload = json.dumps({"root": str(self.root), "run_id": self.id, "local": self.local})
        args = [sys.executable, "-B", str(bundle), "supervise", payload]
        self.update_state(
            "launching",
            phase="workload",
            launched_at=now(),
            tmux_session=None if self.local else self.session,
        )
        try:
            if self.local:
                with (self.directory / "supervisor.log").open("a") as log:
                    subprocess.Popen(
                        args,
                        start_new_session=True,
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=log,
                        cwd=self.directory,
                    )
            else:
                result = subprocess.run(
                    ["tmux", "new-session", "-d", "-s", self.session, *args],
                    capture_output=True,
                    text=True,
                )
                if result.returncode:
                    raise RexError("tmux could not start the run. " + redact(result.stderr.strip()))
        except (OSError, RexError) as exc:
            self.update_manifest(finish_at=now(), exit_status=None)
            self.update_state("failed", exit_status=None, reason=redact(str(exc)))
            raise
        return self.state()

    def reconcile(self):
        state = self.state()
        if state["state"] == "preparing":
            try:
                with lock(self.directory / "control.lock", wait=False):
                    # The caller can request status immediately after the setup process died.
                    if self.state()["state"] == "preparing":
                        self.finish("interrupted", None, "Setup process disappeared")
            except BlockingIOError:
                pass
        if state["state"] not in ACTIVE:
            return self.state()
        if state["state"] == "launching":
            age = (
                datetime.now(timezone.utc) - datetime.fromisoformat(state["launched_at"])
            ).total_seconds()
            if age < 20:
                return state
        try:
            with lock(self.directory / "active.lock", wait=False):
                if self.state()["state"] in ACTIVE:
                    self.finish(
                        "interrupted",
                        None,
                        "Detached supervisor disappeared before recording an exit",
                    )
        except BlockingIOError:
            pass
        return self.state()

    def supervise(self):
        with lock(self.directory / "active.lock", wait=False):
            if self.state()["state"] != "launching":
                return
            manifest = self.manifest()
            config = manifest["configuration"]
            marker = self.directory / "stop-requested"
            start = now()
            self.update_manifest(start_at=start)
            self.update_state("running", start_at=start)
            interrupted = False
            process = None

            def forward(signum=signal.SIGTERM, _frame=None):
                nonlocal interrupted
                interrupted = True
                if process is not None and process.poll() is None:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(
                            process.pid, signum if signum == signal.SIGINT else signal.SIGTERM
                        )

            def check_stop():
                if not interrupted and marker.exists():
                    forward()

            for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(signum, forward)
            try:
                verify_checkout(self.checkout, manifest["resolved_commit"])
                env, _ = environment.build_environment(self, config)
                preflight.bind_gpus(env, manifest["hardware"]["selected_gpu_uuids"])
                check_stop()
                if interrupted:
                    self.finish("interrupted", None, "Stopped before workload start")
                    return
                args = environment.resolve_args(manifest["workload_command"], env)
                self.update_manifest(resolved_workload_command=args)
                for name in ("stdout.log", "stderr.log"):
                    (self.directory / name).touch()
                process = environment.launch(args, self.checkout, env)
                if interrupted:
                    forward()
                code = environment.collect(
                    process,
                    self.directory / "stdout.log",
                    self.directory / "stderr.log",
                    check_stop=check_stop,
                )
                state = (
                    "interrupted"
                    if interrupted or marker.exists() or code in {-1, -2, -15}
                    else ("completed" if code == 0 else "failed")
                )
                self.finish(state, exit_status(code), process_returncode=code)
            except (OSError, RexError) as exc:
                reason = redact(str(exc))
                with (self.directory / "stderr.log").open("a") as log:
                    log.write(reason + "\n")
                self.finish("interrupted" if interrupted else "failed", None, reason)

    def finish(self, state, code, reason=None, **extra):
        manifest = self.manifest()
        added = self.directory / "provenance.json"
        provenance = dict(manifest["provenance"])
        warnings = []
        if added.is_file() and not added.is_symlink():
            try:
                fd = os.open(added, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                        raise RexError("Workload provenance must be a regular file")
                    data = stream.read((1 << 20) + 1)
                if len(data) > 1 << 20:
                    raise RexError("Workload provenance must be at most 1 MiB")
                document = json.loads(data)
                if not isinstance(document, dict):
                    raise RexError("Workload provenance must be a JSON object")
                secure_value(document)
                provenance.update(document)
            except (OSError, ValueError, RexError) as exc:
                warnings.append(f"Workload provenance ignored ({type(exc).__name__})")
        files, skipped = artifacts.inventory(self, manifest["configuration"]["artifacts"])
        finish = now()
        self.update_manifest(
            finish_at=finish,
            exit_status=code,
            provenance=provenance,
            provenance_warnings=warnings,
            artifact_files=files,
            skipped_artifacts=skipped,
        )
        self.update_state(state, finish_at=finish, exit_status=code, reason=reason, **extra)

    def stop(self):
        if self.state()["state"] not in ACTIVE:
            raise RexError("Run is not active")
        (self.directory / "stop-requested").touch()
        return {"run_id": self.id, "stop_requested": True}

    def stream(self):
        offsets = {"stdout.log": 0, "stderr.log": 0}
        while True:
            state = self.reconcile()["state"]
            for name, target in (
                ("stdout.log", sys.stdout.buffer),
                ("stderr.log", sys.stderr.buffer),
            ):
                path = self.directory / name
                if path.is_file() and not path.is_symlink():
                    with path.open("rb") as source:
                        source.seek(offsets[name])
                        for block in iter(lambda: source.read(65536), b""):
                            target.write(block)
                            target.flush()
                        offsets[name] = source.tell()
            if state not in ACTIVE:
                return
            time.sleep(0.25)

    def attach(self):
        if self.local:
            raise RexError("The local backend does not have a tmux session. Use rex stream.")
        result = subprocess.run(["tmux", "attach-session", "-t", "=" + self.session])
        if result.returncode:
            raise RexError("The run's tmux session is unavailable. Use rex status and rex stream.")


def exit_status(returncode):
    return 128 - returncode if returncode < 0 else returncode
