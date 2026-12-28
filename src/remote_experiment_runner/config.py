"""Load and resolve versioned project configurations before SSH."""

import copy
import math
import re
import tomllib
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from .manifest import ENV_NAME, HOST, RexError, check_identifier, secure_value, stable_json

DEFAULT = {
    "schema_version": 1,
    "project": {},
    "remote": {"root": "~/rex", "connect_timeout": 10},
    "environment": {"setup": [], "inspect": [], "lockfiles": ["uv.lock"]},
    "resources": {
        "gpu_count": 0,
        "gpu_models": [],
        "min_cpu_cores": 0,
        "min_vram_gib": 0,
        "min_ram_gib": 0,
        "min_disk_gib": 0,
        "requires_cuda": False,
        "checks": [],
        "require_idle_gpus": False,
    },
    "run": {"env": {}},
    "artifacts": {
        "include": ["artifacts/**"],
        "exclude": [
            "**/checkpoints/**",
            "**/models/**",
            "**/cache/**",
            "**/*.safetensors",
            "**/*.ckpt",
            "**/*.pt",
            "**/*.pth",
            "**/*.bin",
        ],
    },
    "cache": {"uv": True, "huggingface": True, "directories": {}},
    "provenance": {},
}

KEYS = {
    "project": {"name", "repository", "ref"},
    "remote": {"root", "connect_timeout"},
    "environment": {"setup", "inspect", "lockfiles"},
    "resources": set(DEFAULT["resources"]),
    "run": {"command", "shell", "env"},
    "artifacts": {"include", "exclude"},
    "cache": set(DEFAULT["cache"]),
    "provenance": None,
}


def merge(base, override):
    merged = copy.deepcopy(base)
    if (
        "run" in override
        and isinstance(override["run"], dict)
        and isinstance(merged.get("run"), dict)
    ):
        if "command" in override["run"] and "shell" not in override["run"]:
            merged["run"].pop("shell", None)
        elif "shell" in override["run"] and "command" not in override["run"]:
            merged["run"].pop("command", None)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def take_overrides(entries):
    result = {}
    for entry in entries:
        name, separator, raw = entry.partition("=")
        fields = name.split(".")
        if not separator or len(fields) < 2 or any(not ENV_NAME.fullmatch(p) for p in fields):
            raise RexError(
                "--set expects a dotted key and a TOML value, such as resources.gpu_count=1"
            )
        try:
            value = tomllib.loads("value=" + raw)
        except tomllib.TOMLDecodeError as exc:
            raise RexError(f"Invalid TOML value for --set {name}") from exc
        if set(value) != {"value"}:
            raise RexError(f"Supply one TOML value for --set {name}")
        override = value["value"]
        for part in reversed(fields):
            override = {part: override}
        result = merge(result, override)
    return result


def table(value, name):
    if not isinstance(value, dict):
        raise RexError(f"{name} must be a TOML table")
    return value


def literal(value, name):
    if not isinstance(value, str) or not value or any(ord(c) < 32 for c in value):
        raise RexError(f"{name} must be a nonempty string without control characters")
    return value


def path(value, name, *, absolute=False):
    literal(value, name)
    relative = PurePosixPath(value)
    if (
        ".." in relative.parts
        or value in {".", "/", "~"}
        or (absolute and not (relative.is_absolute() or value.startswith("~/")))
        or (not absolute and (relative.is_absolute() or value.startswith("~")))
    ):
        raise RexError(f"Invalid {name} path")
    return value


def repository(value):
    literal(value, "project.repository")
    if re.fullmatch(r"git@[A-Za-z0-9.-]+:[A-Za-z0-9_./-]+", value):
        return value
    parsed = urlsplit(value)
    if parsed.password or parsed.query or parsed.fragment:
        raise RexError("Use an SSH or HTTPS Git URL without credentials")
    if (
        parsed.scheme in {"https", "ssh"}
        and parsed.hostname
        and parsed.path
        and (parsed.scheme == "ssh" or parsed.username is None)
    ):
        return value
    if parsed.scheme == "file" and not parsed.netloc and parsed.path.startswith("/"):
        path(parsed.path, "project.repository", absolute=True)
        return value
    raise RexError("Use an SSH, HTTPS or absolute file:// Git URL")


def command(value, label):
    if (
        isinstance(value, list)
        and value
        and all(isinstance(arg, str) and "\x00" not in arg for arg in value)
        and value[0].strip()
    ):
        return value
    if (
        isinstance(value, dict)
        and set(value) == {"shell"}
        and (
            isinstance(value["shell"], str)
            and value["shell"].strip()
            and "\x00" not in value["shell"]
        )
    ):
        return ["bash", "-o", "pipefail", "-c", value["shell"]]
    raise RexError(f"{label} must be a nonempty argument array or explicit shell command")


def validate_sections(config):
    for name, section in config.items():
        if name == "schema_version":
            if type(section) is not int or section != 1:
                raise RexError("Only configuration schema_version = 1 is supported")
            continue
        if name not in KEYS:
            raise RexError(f"Unknown configuration table {name}")
        table(section, name)
        if KEYS[name] is not None and set(section) - KEYS[name]:
            raise RexError(
                f"Unknown fields in [{name}]: {', '.join(sorted(set(section) - KEYS[name]))}"
            )


def resolve(filename, host, profile=None, overrides=(), *, require_project=True):
    if host is not None and not HOST.fullmatch(host):
        raise RexError("Invalid SSH host alias or user@hostname")
    document = {}
    if filename is not None:
        with filename.open("rb") as stream:
            document = tomllib.load(stream)
        if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
            raise RexError("Configuration requires schema_version = 1")
    profiles = table(document.pop("profiles", {}), "profiles")
    hosts = table(document.pop("hosts", {}), "hosts")
    validate_sections(document)
    for name, config in profiles.items():
        check_identifier(name, "profile")
        validate_sections(table(config, name))
    for name, config in hosts.items():
        if not HOST.fullmatch(name):
            raise RexError("Invalid SSH alias in [hosts]")
        validate_sections(table(config, name))
    if profile is not None and profile not in profiles:
        raise RexError(f"Unknown profile {profile!r}")
    config = merge(DEFAULT, document)
    config = merge(config, profiles.get(profile, {}))
    config = merge(config, hosts.get(host, {}))
    config = merge(config, take_overrides(overrides))
    validate_sections(config)
    validate(config, require_project)
    try:
        secure_value(config)
        stable_json(config)
    except (TypeError, ValueError) as exc:
        raise RexError("Configuration and provenance must be representable as finite JSON") from exc
    return config


def validate(config, require_project):
    project, remote = config["project"], config["remote"]
    if require_project or project:
        check_identifier(project.get("name"), "project name")
        repository(project.get("repository"))
        ref = literal(project.get("ref", "HEAD"), "project.ref")
        if ref.startswith("-") or any(c.isspace() for c in ref):
            raise RexError("Invalid project.ref")
    path(remote["root"], "remote.root", absolute=True)
    if type(remote["connect_timeout"]) is not int or not 1 <= remote["connect_timeout"] <= 120:
        raise RexError("remote.connect_timeout must be an integer between 1 and 120")
    resource = config["resources"]
    for key in ("gpu_count", "min_cpu_cores"):
        if type(resource[key]) is not int or resource[key] < 0:
            raise RexError(f"resources.{key} must be a nonnegative integer")
    models = resource["gpu_models"]
    if not isinstance(models, list) or any(
        not isinstance(model, str) or not model.strip() or not model.isprintable()
        for model in models
    ):
        raise RexError("resources.gpu_models must be an array of nonempty model names")
    resource["gpu_models"] = [model.strip() for model in models]
    for key in ("min_vram_gib", "min_ram_gib", "min_disk_gib"):
        n = resource[key]
        if type(n) not in (float, int) or not 0 <= n < math.inf:
            raise RexError(f"resources.{key} must be a finite nonnegative number")
    for key, section in (
        ("requires_cuda", resource),
        ("require_idle_gpus", resource),
        ("uv", config["cache"]),
        ("huggingface", config["cache"]),
    ):
        if type(section[key]) is not bool:
            raise RexError(f"{key} must be a boolean")
    for section, key in (
        ("environment", "setup"),
        ("environment", "inspect"),
        ("resources", "checks"),
    ):
        entries = config[section][key]
        if not isinstance(entries, list):
            raise RexError(f"{section}.{key} must be an array of commands")
        config[section][key] = [command(entry, f"{section}.{key}") for entry in entries]
    for section, key in (
        ("environment", "lockfiles"),
        ("artifacts", "include"),
        ("artifacts", "exclude"),
    ):
        entries = config[section][key]
        if not isinstance(entries, list):
            raise RexError(f"{section}.{key} must be an array of paths or patterns")
        for entry in entries:
            path(entry, f"{section}.{key}")
    spec = config["run"]
    if "command" in spec and "shell" in spec:
        raise RexError("Choose either run.command or run.shell")
    if "shell" in spec:
        spec["command"] = command({"shell": spec.pop("shell")}, "run.shell")
    elif require_project or "command" in spec:
        spec["command"] = command(spec.get("command"), "run.command")
    for key, value in table(spec["env"], "run.env").items():
        if (
            not ENV_NAME.fullmatch(key)
            or key.startswith("REX_")
            or not isinstance(value, str)
            or "\x00" in value
        ):
            raise RexError("run.env requires environment names and string values; REX_ is reserved")
    for key, value in table(config["cache"]["directories"], "cache.directories").items():
        if not ENV_NAME.fullmatch(key) or key.startswith("REX_"):
            raise RexError("cache.directories keys must be environment variable names")
        path(value, "cache.directories")
