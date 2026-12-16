"""Workload environment setup and metadata."""

import os
import platform
import subprocess
import sys
import threading
from pathlib import Path

from .manifest import RexError, digest, redact


def build_environment(run, config):
    env = {**os.environ, **config["run"]["env"]}
    env["PATH"] = os.pathsep.join([str(Path.home() / ".local/bin"), env.get("PATH", "")])
    cache = run.root / "cache"
    mapping = {**config["cache"]["directories"]}
    if config["cache"]["uv"]:
        mapping.setdefault("UV_CACHE_DIR", "uv")
    if config["cache"]["huggingface"]:
        mapping.setdefault("HF_HUB_CACHE", "huggingface")
    paths = {}
    for name, directory in mapping.items():
        target = (cache / directory).resolve()
        if not target.is_relative_to(cache.resolve()):
            raise RexError("Cache directory escapes the configured cache root")
        target.mkdir(parents=True, exist_ok=True, mode=0o700)
        paths[name] = str(target)
    env.update(paths)
    env.update(
        REX_RUN_ID=run.id,
        REX_CHECKOUT=str(run.checkout),
        REX_ARTIFACTS=str(run.artifacts),
        REX_PROVENANCE=str(run.directory / "provenance.json"),
        UV_PROJECT_ENVIRONMENT=str(run.directory / "venv"),
        GIT_TERMINAL_PROMPT="0",
        PYTHONDONTWRITEBYTECODE="1",
    )
    env.pop("VIRTUAL_ENV", None)
    return env, paths


def resolve_args(argv, env):
    substitutions = {
        "@checkout": env.get("REX_CHECKOUT"),
        "@artifacts": env.get("REX_ARTIFACTS"),
        "@venv": env.get("UV_PROJECT_ENVIRONMENT"),
        "@python": str(Path(env["UV_PROJECT_ENVIRONMENT"]) / "bin/python")
        if "UV_PROJECT_ENVIRONMENT" in env
        else None,
    }
    return [substitutions.get(arg) or arg for arg in argv]


def launch(argv, cwd, env):
    return subprocess.Popen(
        resolve_args(argv, env),
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=True,
    )


def collect(process, stdout, stderr, *, check_stop=None):
    """Drain both streams concurrently and preserve the workload exit status."""

    def relay(source, destination):
        with source, destination.open("a", encoding="utf-8") as target:
            for line in iter(lambda: source.readline(65536), ""):
                target.write(redact(line))
                target.flush()

    readers = [
        threading.Thread(target=relay, args=(source, destination), daemon=True)
        for source, destination in ((process.stdout, stdout), (process.stderr, stderr))
    ]
    for reader in readers:
        reader.start()
    if check_stop:
        while process.poll() is None:
            check_stop()
            try:
                process.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                continue
    code = process.wait()
    for reader in readers:
        reader.join(timeout=2)
    return code


def capture(argv, cwd, env, timeout=30):
    try:
        result = subprocess.run(
            resolve_args(argv, env),
            cwd=cwd,
            env=env,
            text=True,
            errors="replace",
            capture_output=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"command": argv, "exit_status": None, "stderr": redact(str(exc)), "stdout": ""}
    return {
        "command": argv,
        "exit_status": result.returncode,
        "stdout": redact(result.stdout),
        "stderr": redact(result.stderr),
    }


def describe(run, config, env, paths, setup_codes):
    lockfiles = {}
    for name in config["environment"]["lockfiles"]:
        file = run.checkout / name
        if file.is_file() and not file.is_symlink() and file.resolve().is_relative_to(run.checkout):
            lockfiles[name] = digest(file)
    python = Path(env["UV_PROJECT_ENVIRONMENT"]) / "bin/python"
    reports = []
    commands = config["environment"]["inspect"]
    if python.is_file():
        commands = [
            [
                str(python),
                "-c",
                "import sys, json, importlib.metadata as m; print(sys.version); "
                "print(json.dumps(sorted((p.metadata['Name'],p.version) "
                "for p in m.distributions())))",
            ],
            *commands,
        ]
    for argv in commands:
        reports.append(capture(argv, run.checkout, env))
    return {
        "worker_python": sys.version.split()[0],
        "platform": platform.platform(),
        "lockfiles": lockfiles,
        "setup_exit_statuses": setup_codes,
        "inspection": reports,
        "cache_paths": paths,
    }
