"""Hardware selection and read-only controller operations, without a real GPU."""

import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from remote_experiment_runner import cli, config, deployment, preflight
from remote_experiment_runner.manifest import RexError


class ResourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "remote.toml"
        self.addCleanup(mock.patch.stopall)
        mock.patch.dict(os.environ, {"REX_STATE_DIR": str(self.root / "registry")}).start()
        os.environ.pop("CUDA_VISIBLE_DEVICES", None)
        self.base = f"""
schema_version = 1
[project]
name = "fixture"
repository = "{self.root.as_uri()}/source"
[remote]
root = "{self.root}/worker"
[run]
command = ["python3", "main.py"]
"""

    def command(self, *args, code=0):
        with contextlib.redirect_stdout(io.StringIO()) as stream:
            self.assertEqual(cli.main([*args, "--config", str(self.path), "--json"]), code)
        return json.loads(stream.getvalue())

    def test_requirements_offline_and_host_precedence(self):
        self.path.write_text(
            self.base
            + """
[resources]
gpu_models = [" NVIDIA A100 "]
min_cpu_cores = 2
[profiles.big.resources]
min_cpu_cores = 4
[hosts.local.resources]
min_cpu_cores = 8
"""
        )
        with (
            mock.patch.object(cli, "call") as worker,
            mock.patch.object(deployment, "git") as git,
        ):
            offline = self.command("requirements", "--profile", "big")
            self.assertIsNone(offline["host"])
            self.assertEqual(offline["resources"]["min_cpu_cores"], 4)
            self.assertEqual(offline["resources"]["gpu_models"], ["NVIDIA A100"])
            self.assertEqual(offline["required_gpu_count"], 1)
            host = self.command("requirements", "--profile", "big", "--host", "local")
            self.assertEqual(host["resources"]["min_cpu_cores"], 8)
            worker.assert_not_called()
            git.assert_not_called()
        self.assertFalse(cli.registry().exists())

    def test_bad_requirements(self):
        for field in (
            'gpu_models="A100"',
            'gpu_models=[" "]',
            "gpu_models=[42]",
            'gpu_models=["A\\nB"]',
            "min_cpu_cores=true",
            "min_cpu_cores=-1",
            "min_cpu_cores=0.5",
        ):
            self.path.write_text(self.base + "[resources]\n" + field)
            with self.subTest(field=field), self.assertRaises(RexError):
                config.resolve(self.path, None)

    def test_quota_and_affinity(self):
        parent = self.root / "parent"
        child = parent / "child"
        child.mkdir(parents=True)
        (child / "cpu.max").write_text("max 100000")
        (parent / "cpu.max").write_text("250000 100000")
        with (
            mock.patch.object(os, "sched_getaffinity", return_value=range(4), create=True),
            mock.patch.object(preflight, "cgroup_scopes", return_value=[child, parent]),
        ):
            self.assertEqual(preflight.available_cores(), 2)
            (parent / "cpu.max").write_text("max 100000")
            self.assertEqual(preflight.available_cores(), 4)

    def test_match_skips_setup_and_checks(self):
        self.path.write_text(
            self.base
            + """
[environment]
setup = [["nonexistent-setup"]]
[resources]
checks = [["nonexistent-check"]]
"""
        )
        result = self.command("match", "--host", "local")
        self.assertTrue(result["hardware"]["passed"])
        self.assertEqual(result["deferred_checks"], 1)
        self.assertNotIn("nonexistent", json.dumps(result))
        mismatch = self.command(
            "match", "--host", "local", "--set", "resources.min_cpu_cores=999999", code=2
        )
        self.assertIn("logical CPUs", mismatch["hardware"]["errors"][0])
        self.assertFalse((self.root / "worker").exists())
        self.assertFalse(cli.registry().exists())

    def test_masks_models_and_multi_gpu(self):
        cards = [
            {
                "index": i,
                "uuid": f"GPU-abc{i}",
                "model": model,
                "processes": [],
                "free_vram_bytes": free << 30,
            }
            for i, (model, free) in enumerate(
                [("A100", 64), ("A100X", 64), ("A100", 4), ("A100", 60)]
            )
        ]
        resources = dict(
            config.DEFAULT["resources"], gpu_models=["a100"], gpu_count=2, min_vram_gib=40
        )
        env = {"CUDA_VISIBLE_DEVICES": "GPU-abc3,0,2,1"}
        with mock.patch.object(preflight, "nvidia", return_value=(cards, "12.6")):
            result = preflight.report(self.root, resources, env)
            self.assertEqual(result["selected_gpu_uuids"], ["GPU-abc3", "GPU-abc0"])
            self.assertIn("model not allowed", cards[1]["rejections"])
            self.assertIn("insufficient free VRAM", cards[2]["rejections"])
            os.environ["CUDA_VISIBLE_DEVICES"] = "0"
            result = preflight.report(self.root, resources, env)
            self.assertFalse(result["passed"])
            self.assertEqual(result["selected_gpu_uuids"], [])
            self.assertEqual(result["eligible_gpu_uuids"], ["GPU-abc0"])
            self.assertEqual(preflight.visible_cards(cards, "GPU-abc"), [])

    def test_detached_workload_uses_same_gpu_as_check(self):
        source = self.root / "source"
        source.mkdir()
        deployment.git("init", "-b", "main", cwd=source)
        (source / "main.py").write_text(
            "import os, pathlib\n"
            "p = pathlib.Path(os.environ['REX_ARTIFACTS']) / 'device.txt'\n"
            "p.write_text(os.environ['CUDA_VISIBLE_DEVICES'])\n"
        )
        deployment.git("add", "main.py", cwd=source)
        deployment.git(
            "-c",
            "user.name=test",
            "-c",
            "user.email=t@example.org",
            "commit",
            "-m",
            "fixture",
            cwd=source,
        )
        smi = self.root / "nvidia-smi"
        smi.write_text("""#!/bin/sh
case "$1" in
  --query-gpu=*) echo '0,GPU-aaaa,A100,8192,4096,0,560'
                 echo '1,GPU-bbbb,H100,8192,4096,0,560' ;;
  --query-compute-apps=*) exit 0 ;;
  *) echo 'CUDA Version: 12.6' ;;
esac
""")
        smi.chmod(0o755)
        os.environ["PATH"] = str(self.root) + os.pathsep + os.environ["PATH"]
        self.path.write_text(
            self.base
            + """
[resources]
gpu_models = ["H100"]
checks = [["python3", "-c", "import os; assert os.environ['CUDA_VISIBLE_DEVICES']=='GPU-bbbb'"]]
"""
        )
        self.command("start", "--host", "local", "--run-id", "gpu-test")
        entry = cli.lookup("gpu-test")
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = cli.call(entry, "inspect")
            if result["status"]["state"] not in {"launching", "running"}:
                break
            time.sleep(0.05)
        self.assertEqual(result["status"]["state"], "completed")
        self.assertEqual(result["manifest"]["hardware"]["selected_gpu_uuids"], ["GPU-bbbb"])
        output = self.root / "worker/runs/gpu-test/artifacts/device.txt"
        self.assertEqual(output.read_text(), "GPU-bbbb")
