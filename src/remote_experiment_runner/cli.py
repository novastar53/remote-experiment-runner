"""The rex controller CLI."""

import argparse
import json
import os
import shutil
import sys
import tomllib
from pathlib import Path

from . import artifacts, config, deployment, preflight, ssh
from .manifest import RexError, check_identifier, lock, read_json, redact, secure_value, write_json

TEMPLATE = """schema_version = 1

[project]
name = "my-experiment"
repository = "https://github.com/OWNER/REPO.git"
ref = "main"

[environment]
setup = [["uv", "sync", "--locked"]]

[resources]
min_ram_gib = 2
min_disk_gib = 2

[run]
command = ["uv", "run", "--locked", "python", "run_experiment.py"]
"""
CONTROL = ("status", "inspect", "stream", "attach", "stop", "pull")


def parser():
    cli = argparse.ArgumentParser(prog="rex", description="Run pinned workloads over SSH")
    cli.add_argument("--version", action="version", version=f"rex {ssh.provenance()['version']}")
    verbs = cli.add_subparsers(dest="action", required=True)
    init = verbs.add_parser("init", help="Write a starter TOML configuration")
    init.add_argument("path", nargs="?", type=Path, default=Path("remote.toml"))
    init.add_argument("--dry-run", action="store_true")
    verbs.add_parser("doctor", help="Check controller tools")
    for action in ("requirements", "match"):
        entry = verbs.add_parser(
            action,
            help=(
                "Resolve hardware requirements offline"
                if action == "requirements"
                else "Check hardware without deploying or running project code"
            ),
        )
        entry.add_argument("--host", required=action == "match")
        entry.add_argument("--config", type=Path, default=Path("remote.toml"))
        entry.add_argument("--profile")
        entry.add_argument("--set", action="append", default=[])
        entry.add_argument("--json", action="store_true")
    for action in ("setup", "start", "preflight"):
        entry = verbs.add_parser(action)
        entry.add_argument("--run-id")
        entry.add_argument("--host")
        entry.add_argument("--config", type=Path)
        entry.add_argument("--profile")
        entry.add_argument("--set", action="append", default=[])
        entry.add_argument("--dry-run", action="store_true")
        entry.add_argument("--json", action="store_true")
        if action != "preflight":
            entry.add_argument("--ref")
            entry.add_argument("--source", type=Path)
    for action in CONTROL:
        entry = verbs.add_parser(action)
        entry.add_argument("run_id")
        entry.add_argument("--json", action="store_true")
        if action in {"stop", "pull"}:
            entry.add_argument("--dry-run", action="store_true")
        if action == "pull":
            entry.add_argument("--destination", type=Path)
    listing = verbs.add_parser("list")
    listing.add_argument("--json", action="store_true")
    listing.add_argument("--refresh", action="store_true", help="Query each registered worker")
    return cli


def registry():
    default = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "rex"
    return Path(os.environ.get("REX_STATE_DIR", default)).expanduser()


def register(entry):
    root = registry()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = root / (entry["run_id"] + ".json")
    with lock(root / "registry.lock"):
        if path.exists():
            previous = read_json(path)
            identity = ("host", "root", "project", "repository")
            if any(previous[key] != entry[key] for key in identity):
                raise RexError("Run ID already belongs to another target. Choose a new ID.")
        else:
            write_json(path, entry)


def lookup(run_id):
    run_id = check_identifier(run_id, "run ID")
    path = registry() / f"{run_id}.json"
    if not path.is_file():
        raise RexError(f"Unknown local run ID {run_id!r}. See rex list.")
    return read_json(path)


def call(entry, action, data=None, *, interactive=False):
    payload = {
        "root": entry["root"],
        "run_id": entry.get("run_id"),
        "local": entry["host"] == "local",
    }
    result = ssh.invoke(
        entry["host"],
        action,
        {**payload, **(data or {})},
        entry["connect_timeout"],
        interactive=interactive,
    )
    return result


def status(entry):
    try:
        return call(entry, "status")
    except ssh.Unreachable as exc:
        return {
            "run_id": entry["run_id"],
            "state": "unknown",
            "reachable": False,
            "reason": str(exc),
        }


def show(result, as_json=False):
    if result is None:
        return
    if isinstance(result, dict) and not as_json and "state" in result and "run_id" in result:
        code = result.get("exit_status")
        details = f" (exit {code})" if code is not None else ""
        print(f"{result['run_id']}: {result['state']}{details}")
        if result.get("reason"):
            print(result["reason"])
        return
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))


def resources(args):
    config_data = config.resolve(args.config, args.host, args.profile, args.set)
    requirements = dict(config_data["resources"])
    checks = requirements.pop("checks")
    mask = config_data["run"]["env"].get("CUDA_VISIBLE_DEVICES")
    result = {
        "action": args.action,
        "host": args.host,
        "profile": args.profile,
        "project": config_data["project"],
        "resources": requirements,
        "required_gpu_count": preflight.required_gpus(requirements),
        "cuda_visible_devices": mask,
        "deferred_checks": len(checks),
        "runner": ssh.provenance(),
    }
    if args.action == "requirements":
        show(result, True)
        return 0
    entry = {"host": args.host, **config_data["remote"]}
    hardware = call(entry, "match", {"resources": requirements, "mask": mask})
    result["hardware"] = hardware
    if args.json:
        show(result, True)
    else:
        print(f"Worker {args.host}: " + ("compatible" if hardware["passed"] else "incompatible"))
        for reason in hardware["errors"]:
            print(f"- {reason}")
        print(f"Available logical CPUs: {hardware['available_cpu_cores']}")
        for key in ("ram", "disk"):
            free = hardware[key]["available_bytes"] / preflight.GIB
            print(f"Free {key}: {free:.2f} GiB (need {requirements[f'min_{key}_gib']} GiB)")
        for gpu in hardware["gpus"]:
            free = gpu["free_vram_bytes"] / preflight.GIB
            chosen = " selected" if gpu["uuid"] in hardware["selected_gpu_uuids"] else ""
            print(f"GPU {gpu['index']}: {gpu['model']}, {free:.2f} GiB free{chosen}")
        print(f"Project checks deferred: {len(checks)}. No resources reserved.")
    return 0 if hardware["passed"] else 2


def configure(args):
    action = args.action
    if action == "preflight" and args.run_id:
        if args.host or args.config or args.profile or args.set:
            raise RexError("Preflight for an existing run uses its recorded host and configuration")
        entry = lookup(args.run_id)
        data = None
    else:
        if not args.host:
            raise RexError(f"{action} requires --host (use local for the local backend)")
        filename = args.config
        if filename is None and action != "preflight":
            filename = Path("remote.toml")
        configuration = config.resolve(
            filename, args.host, args.profile, args.set, require_project=action != "preflight"
        )
        remote = configuration["remote"]
        entry = {
            "host": args.host,
            "connect_timeout": remote["connect_timeout"],
            "root": remote["root"],
        }
        if action == "preflight":
            data = {"config": configuration}
        else:
            project = configuration["project"]
            ref = args.ref if args.ref is not None else project.get("ref", "HEAD")
            secure_value(ref)
            entry.update(
                run_id=check_identifier(args.run_id, "run ID"),
                project=project["name"],
                repository=project["repository"],
                destination=str((Path.cwd() / ".rex/runs").resolve()),
            )
            commit, advertised = deployment.resolve_ref(
                project["repository"], ref, args.source, dry_run=args.dry_run
            )
            data = {
                "config": configuration,
                "ref": ref,
                "commit": commit,
                "advertised": advertised,
                "runner": ssh.provenance(),
                "host": args.host,
            }
    if args.dry_run:
        show({"dry_run": True, "action": action, "target": entry, "request": data}, True)
        return 0
    if action in {"setup", "start"}:
        register(entry)
    result = call(entry, action, data)
    show(result, args.json)
    return 1 if action == "preflight" and not result["passed"] else 0


def control(args):
    entry = lookup(args.run_id)
    action = args.action
    if getattr(args, "dry_run", False):
        show(
            {
                "dry_run": True,
                "action": action,
                "target": entry,
                "destination": str(args.destination)
                if getattr(args, "destination", None)
                else None,
            },
            True,
        )
        return 0
    if action == "status":
        state = status(entry)
        show(state, args.json)
        return 2 if state["state"] == "unknown" else 0
    if action == "pull":
        remote = call(entry, "pull")
        result = artifacts.receive(
            (args.destination or Path(entry["destination"])).expanduser().resolve(),
            entry["host"],
            args.run_id,
            remote["snapshot"],
            remote["directory"],
            ssh.transfer,
            entry["connect_timeout"],
        )
    else:
        result = call(entry, action, interactive=action in {"stream", "attach"})
    show(result, args.json)
    return 0


def doctor():
    commands = ("ssh", "git", "rsync", "uv")
    tools = {name: shutil.which(name) for name in commands}
    missing = [name for name in commands[:3] if not tools[name]]
    if tools["rsync"]:
        import subprocess

        result = subprocess.run([tools["rsync"], "--help"], capture_output=True, text=True)
        if "--protect-args" not in result.stdout and "--secluded-args" not in result.stdout:
            missing.append("rsync with --protect-args support (rsync 3)")
    show(
        {
            "controller": sys.platform,
            "python": sys.version.split()[0],
            "tools": tools,
            "missing_required": missing,
        },
        True,
    )
    return int(bool(missing))


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.action in {"requirements", "match"}:
            return resources(args)
        if args.action in CONTROL:
            return control(args)
        if args.action in {"setup", "start", "preflight"}:
            return configure(args)
        if args.action == "doctor":
            return doctor()
        if args.action == "init":
            if args.dry_run:
                print(TEMPLATE, end="")
            else:
                with args.path.open("x", encoding="utf-8") as stream:
                    stream.write(TEMPLATE)
                print(f"Wrote {args.path}")
            return 0
        entries = [read_json(path) for path in sorted(registry().glob("*.json"))]
        if args.refresh:
            for entry in entries:
                try:
                    entry["status"] = status(entry)
                except RexError as exc:
                    entry["status"] = {"state": "unknown", "reason": str(exc)}
        show(entries, args.json)
        return 0
    except (RexError, OSError, tomllib.TOMLDecodeError, ValueError) as exc:
        print(f"rex: {redact(str(exc))}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
