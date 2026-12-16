"""Exercise real OpenSSH, tmux and rsync against a disposable Debian container."""

import contextlib
import json
import os
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TEST_WORKLOAD = """import json, os, signal, sys, time
from pathlib import Path
mode = sys.argv[1]
if mode == "slow":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(23))
out = Path(os.environ["REX_ARTIFACTS"])
(out / "result.txt").write_text("deterministic experiment output\\n")
(out / "link.txt").symlink_to("/etc/passwd")
(out / "weights.safetensors").write_text("never export this by default")
Path(os.environ["REX_PROVENANCE"]).write_text(json.dumps({"random_seed": 42}))
print("stdout from workload", flush=True)
print("stderr from workload", file=sys.stderr, flush=True)
if mode == "slow":
    time.sleep(25)
elif mode == "fail":
    sys.exit(17)
"""


def command(*args, cwd=None, env=None, check=True):
    process = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=60)
    if check and process.returncode:
        # Never echo the SSH payload or temporary credentials.
        raise RuntimeError(
            f"{args[0]} failed ({process.returncode})\n{process.stdout}\n{process.stderr}"
        )
    return process


def until(action, predicate, seconds=20):
    deadline = time.monotonic() + seconds
    last = None
    while time.monotonic() < deadline:
        last = action()
        if predicate(last):
            return last
        time.sleep(0.25)
    raise RuntimeError(f"Did not observe expected state before timeout: {last}")


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def git_fixture(root):
    source = root / "fixture"
    source.mkdir()
    command("git", "init", "-b", "main", cwd=source)
    command("git", "config", "user.name", "Rex integration", cwd=source)
    command("git", "config", "user.email", "integration@example.invalid", cwd=source)
    (source / "workload.py").write_text(TEST_WORKLOAD)
    command("git", "add", "workload.py", cwd=source)
    command("git", "commit", "-m", "Pinned CPU fixture", cwd=source)
    command("git", "tag", "-am", "integration tag", "fixture-v1", cwd=source)
    commit = command("git", "rev-parse", "HEAD", cwd=source).stdout.strip()
    repository = root / "fixture.git"
    command("git", "clone", "--bare", str(source), str(repository))
    return repository, commit


def connect(root, container):
    key = root / "integration_key"
    command("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key))
    authorized = "/home/rex/.ssh/authorized_keys"
    command("docker", "cp", str(key.with_suffix(".pub")), f"{container}:{authorized}")
    command("docker", "exec", container, "chown", "rex:rex", authorized)
    command("docker", "exec", container, "chmod", "600", authorized)
    binding = command("docker", "port", container, "22/tcp").stdout.strip()
    port = binding.rsplit(":", 1)[1]

    def read_host_key():
        return command(
            "docker", "exec", container, "cat", "/etc/ssh/ssh_host_ed25519_key.pub", check=False
        )

    host_key = until(read_host_key, lambda result: result.returncode == 0).stdout.split()[:2]
    known = root / "known_hosts"
    known.write_text(f"[127.0.0.1]:{port} {' '.join(host_key)}\n")
    config = root / "ssh-config"
    config.write_text(f"""Host integration
    HostName 127.0.0.1
    User rex
    Port {port}
    IdentityFile "{key}"
    UserKnownHostsFile "{known}"
    StrictHostKeyChecking yes
    IdentitiesOnly yes
""")
    launcher = root / "bin"
    launcher.mkdir()
    ssh = launcher / "ssh"
    ssh.write_text(
        "#!/bin/sh\nexec "
        + shlex.join(
            [
                shutil.which("ssh"),
                "-F",
                str(config),
            ]
        )
        + ' "$@"\n'
    )
    ssh.chmod(0o700)
    until(
        lambda: command(str(ssh), "-o", "BatchMode=yes", "integration", "true", check=False),
        lambda result: result.returncode == 0,
    )
    return {
        **os.environ,
        "PATH": f"{launcher}{os.pathsep}{os.environ['PATH']}",
        "REX_STATE_DIR": str(root / "registry"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def exercise(root, env, repo, commit):
    config = root / "project.toml"
    config.write_text(f"""schema_version = 1
[project]
name = "cpu-fixture"
repository = "{repo.as_uri()}"
ref = "fixture-v1"
[environment]
setup = [["python3", "-c", "print('setup complete')"]]
[resources]
min_ram_gib = 0.05
checks = [["python3", "-c", "import pathlib; assert pathlib.Path('workload.py').is_file()"]]
[run]
command = ["python3", "workload.py", "success"]
""")

    def cli(*args, checked=True):
        return command(
            sys.executable,
            "-B",
            "-m",
            "remote_experiment_runner.cli",
            *args,
            cwd=root,
            env=env,
            check=checked,
        )

    def configured(run_id, action, *extra):
        return cli(
            action,
            "--host",
            "integration",
            "--config",
            str(config),
            "--run-id",
            run_id,
            "--json",
            *extra,
        )

    dry = json.loads(configured("dry", "start", "--dry-run").stdout)
    check(
        dry["request"]["commit"] is None and not (root / "registry").exists(),
        "Dry-run mutated registry",
    )
    probe = json.loads(cli("preflight", "--host", "integration", "--json").stdout)
    check(
        probe["passed"] and probe["gpu_count"] == 0 and "Linux" in probe["os"],
        "CPU discovery failed",
    )
    prepared = json.loads(configured("success", "setup").stdout)
    check(
        prepared["resolved_commit"] == commit and prepared["setup_exit_status"] == 0,
        "Annotated tag or setup failed",
    )
    check(
        json.loads(cli("preflight", "--run-id", "success", "--json").stdout)["passed"],
        "Project preflight failed",
    )

    configured("success", "start")

    # Each status and log request is a fresh SSH connection after rex start returned.
    def status(run_id):
        return json.loads(cli("status", run_id, "--json").stdout)

    done = until(lambda: status("success"), lambda value: value["state"] == "completed")
    logs = cli("stream", "success")
    check(
        done["exit_status"] == 0
        and "stdout from workload" in logs.stdout
        and "stderr from workload" in logs.stderr,
        "Lost initial exit or logs",
    )
    metadata = json.loads(cli("inspect", "success", "--json").stdout)["manifest"]
    check(
        metadata["provenance"]["random_seed"] == 42 and metadata["artifact_files"],
        "Provenance or artifact hashes were lost",
    )
    completed = json.loads(cli("pull", "success").stdout)
    verify_result(completed, final=True)
    duplicate = cli(
        "start",
        "--host",
        "integration",
        "--config",
        str(config),
        "--run-id",
        "success",
        checked=False,
    )
    check(
        duplicate.returncode != 0 and "already exists" in duplicate.stderr, "Duplicate run launched"
    )

    configured("failure", "start", "--set", 'run.command=["python3","workload.py","fail"]')
    failure = until(lambda: status("failure"), lambda value: value["state"] == "failed")
    check(failure["exit_status"] == 17, "Workload failure code was not preserved")
    configured("partial", "start", "--set", 'run.command=["python3","workload.py","slow"]')
    until(lambda: status("partial"), lambda value: value["state"] == "running")
    partial = until(
        lambda: json.loads(cli("pull", "partial").stdout),
        lambda result: "artifacts/result.txt" in result["snapshot"]["files"],
    )
    verify_result(partial, final=False)
    cli("stop", "partial")
    stopped = until(lambda: status("partial"), lambda value: value["state"] == "interrupted")
    check(stopped["exit_status"] == 23, "Stop did not preserve the workload's handled exit code")
    verify_result(json.loads(cli("pull", "partial").stdout), final=True)
    print(
        "PASS: real Debian SSH/tmux/rsync; pinned tag, setup, preflight, completion, logs, "
        "duplicate prevention, exit 17, partial snapshot, interruption exit 23 and verified pulls"
    )


def verify_result(result, final):
    from remote_experiment_runner.artifacts import verify

    directory = Path(result["directory"])
    manifest = result["snapshot"]
    verified = verify(directory, manifest["run_id"], manifest["snapshot"])
    check(verified["final"] == final, "Incorrect snapshot finality")
    data = directory / "artifacts/result.txt"
    check(data.read_text() == "deterministic experiment output\n", "Wrong artifact")
    check(
        sorted(path.name for path in data.parent.iterdir()) == ["result.txt"], "Export leaked files"
    )


def main():
    image = os.environ.get("REX_TEST_IMAGE", "rex-integration:debian12")
    container = "rex-test-" + secrets.token_hex(6)
    with tempfile.TemporaryDirectory(prefix="rex-integration-") as folder:
        root = Path(folder).resolve()
        repo, commit = git_fixture(root)
        command("docker", "run", "-d", "--name", container, "-p", "127.0.0.1::22", image)
        try:
            command("docker", "exec", container, "mkdir", "-p", str(root))
            command("docker", "cp", str(repo), f"{container}:{root}")
            command("docker", "exec", container, "chown", "-R", "rex:rex", str(root))
            env = connect(root, container)
            exercise(root, env, repo, commit)
        finally:
            with contextlib.suppress(RuntimeError):
                command("docker", "rm", "-f", container)


if __name__ == "__main__":
    main()
