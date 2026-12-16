"""Hardware discovery without importing the workload framework."""

import csv
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

from .environment import capture

GIB = 1024**3
MIB = 1024**2


def tool(argv):
    return subprocess.check_output(argv, text=True, stderr=subprocess.PIPE, timeout=8).strip()


def memory():
    if platform.system() == "Darwin":
        try:
            total = int(tool(["sysctl", "-n", "hw.memsize"]))
        except subprocess.CalledProcessError:
            info = tool(["hostinfo"])
            amount, unit = re.search(r"Primary memory available: ([0-9.]+) (\w+)", info).groups()
            scale = {"gigabytes": GIB, "megabytes": MIB, "kilobytes": 1024}
            total = int(float(amount) * scale[unit.lower()])
        output = tool(["vm_stat"])
        page_size = int(re.search(r"page size of (\d+) bytes", output)[1])
        pages = dict(re.findall(r"^Pages (free|inactive|speculative):\s+(\d+)\.", output, re.M))
        return total, sum(map(int, pages.values())) * page_size
    fields = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, _, value = line.partition(":")
        if key in {"MemTotal", "MemAvailable"}:
            fields[key] = int(value.split()[0]) * 1024
    total, available = fields["MemTotal"], fields["MemAvailable"]
    cgroup = Path("/sys/fs/cgroup")
    try:
        group = next(
            line[3:]
            for line in Path("/proc/self/cgroup").read_text().splitlines()
            if line.startswith("0::")
        )
        scope = cgroup / group.lstrip("/")
        for parent in (scope, *scope.parents):
            if not parent.is_relative_to(cgroup):
                break
            maximum, current = parent / "memory.max", parent / "memory.current"
            if maximum.is_file() and current.is_file():
                limit = maximum.read_text().strip()
                if limit != "max":
                    total = min(total, int(limit))
                    available = min(available, max(0, int(limit) - int(current.read_text())))
    except (OSError, ValueError, StopIteration):
        pass
    return total, available


def cpu_model():
    if platform.system() == "Darwin":
        try:
            return tool(["sysctl", "-n", "machdep.cpu.brand_string"])
        except subprocess.CalledProcessError:
            return platform.machine()
    for line in Path("/proc/cpuinfo").read_text().splitlines():
        key, _, value = line.partition(":")
        if key.strip() in {"model name", "Hardware"} and value.strip():
            return value.strip()
    return platform.processor() or platform.machine()


def smi(*args):
    return list(
        csv.reader(
            tool(["nvidia-smi", *args, "--format=csv,noheader,nounits"]).splitlines(),
            skipinitialspace=True,
        )
    )


def nvidia(env, warnings):
    cards = []
    cuda = None
    if not shutil.which("nvidia-smi", path=env.get("PATH")):
        warnings.append("nvidia-smi was not found")
        return cards, cuda
    try:
        rows = smi(
            "--query-gpu=index,uuid,name,memory.total,memory.free,utilization.gpu,driver_version"
        )
        for index, uuid, name, total, free, utilization, driver in rows:
            cards.append(
                {
                    "index": int(index),
                    "uuid": uuid,
                    "model": name,
                    "total_vram_bytes": int(total) * MIB,
                    "free_vram_bytes": int(free) * MIB,
                    "utilization_percent": int(utilization) if utilization.isdigit() else None,
                    "driver": driver,
                    "processes": None,
                }
            )
        version = re.search(r"CUDA Version:\s*(\d+\.\d+)", tool(["nvidia-smi"]))
        cuda = version[1] if version else None
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        warnings.append(f"NVIDIA discovery failed ({type(exc).__name__})")
    try:
        rows = (
            smi("--query-compute-apps=gpu_uuid,pid,process_name,used_gpu_memory") if cards else []
        )
        for card in cards:
            card["processes"] = [
                {"pid": int(pid), "name": name, "vram_mib": int(used) if used.isdigit() else None}
                for uuid, pid, name, used in rows
                if uuid == card["uuid"]
            ]
    except (OSError, ValueError, subprocess.SubprocessError):
        warnings.append("GPU processes are unavailable")
    mask = env.get("CUDA_VISIBLE_DEVICES")
    nodes = mask.split(",") if mask is not None else None
    for card in cards:
        card["visible"] = nodes is None or any(
            selector == str(card["index"])
            or (selector.startswith("GPU-") and card["uuid"].startswith(selector))
            for selector in nodes
        )
    return cards, cuda


def report(root, resources, env=None, cwd=None):
    env = os.environ if env is None else env
    root = next(path for path in (root, *root.parents) if path.exists())
    warnings, errors = [], []
    total, available = memory()
    disk = shutil.disk_usage(root)
    gpus, cuda = nvidia(env, warnings)
    required = max(
        resources["gpu_count"], int(resources["requires_cuda"] or resources["min_vram_gib"] > 0)
    )
    selected = [
        card
        for card in gpus
        if card["visible"]
        and (
            card["free_vram_bytes"] >= resources["min_vram_gib"] * GIB
            and (not resources["require_idle_gpus"] or card["processes"] == [])
        )
    ]
    if len(selected) < required:
        errors.append(
            f"Need {required} eligible GPUs; found {len(selected)} "
            "with required free VRAM and availability"
        )
    if resources["requires_cuda"] and cuda is None:
        errors.append("NVIDIA driver did not report CUDA capability")
    if available < resources["min_ram_gib"] * GIB:
        errors.append("Available system RAM is below min_ram_gib")
    if disk.free < resources["min_disk_gib"] * GIB:
        errors.append("Available disk space is below min_disk_gib")
    checks = []
    if resources["checks"] and cwd is None:
        errors.append(
            "Project checks require a prepared run. Use rex setup, then preflight --run-id."
        )
    if cwd is not None and not errors:
        for command in resources["checks"]:
            result = capture(command, cwd, env, timeout=60)
            checks.append(result)
            if result["exit_status"] != 0:
                errors.append(f"Project preflight check {len(checks)} failed")
    return {
        "schema_version": 1,
        "passed": not errors,
        "errors": errors,
        "warnings": warnings,
        "os": platform.platform(),
        "architecture": platform.machine(),
        "cpu_model": cpu_model(),
        "logical_cores": os.cpu_count(),
        "ram": {"total_bytes": total, "available_bytes": available},
        "disk": {"path": str(root), "total_bytes": disk.total, "available_bytes": disk.free},
        "gpu_count": len(gpus),
        "gpus": gpus,
        "eligible_gpu_uuids": [card["uuid"] for card in selected],
        "driver_cuda_version": cuda,
        "checks": checks,
        "reserves_resources": False,
    }
