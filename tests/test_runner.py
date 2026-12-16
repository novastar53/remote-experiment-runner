"""Contract tests for configuration, Git, transport, lifecycle and artifacts."""

import contextlib
import io
import json
import os
import shlex
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from remote_experiment_runner import artifacts, cli, config, deployment, environment, preflight, ssh
from remote_experiment_runner.jobs import Run
from remote_experiment_runner.manifest import RexError, digest, write_json

TOML = """
schema_version = 1
[project]
name = "fixture"
repository = "git@github.com:org/repo.git"
[run]
command = ["python3", "script.py"]
"""


class TemporaryTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()


class ConfigTests(TemporaryTest):
    def load(self, tail="", base=TOML, **kwargs):
        file = self.root / "remote.toml"
        file.write_text(base + tail)
        return config.resolve(file, "fixture-host", **kwargs)

    def test_defaults_and_precedence(self):
        loaded = self.load(
            """
[resources]
min_ram_gib = 1
[profiles.cuda.resources]
min_ram_gib = 2
gpu_count = 1
[hosts.fixture-host.resources]
min_ram_gib = 3
[profiles.cuda.run]
shell = "echo ok | cat"
""",
            profile="cuda",
            overrides=["resources.min_ram_gib=4", "run.env.EXAMPLE='a b'"],
        )
        self.assertEqual(loaded["resources"]["min_ram_gib"], 4)
        self.assertEqual(loaded["resources"]["gpu_count"], 1)
        self.assertEqual(
            loaded["run"]["command"], ["bash", "-o", "pipefail", "-c", "echo ok | cat"]
        )
        self.assertEqual(loaded["run"]["env"]["EXAMPLE"], "a b")

    def test_bad_toml_and_missing_fields(self):
        with self.assertRaises(ValueError):
            self.load("broken = [")
        with self.assertRaisesRegex(RexError, "project name"):
            self.load(base="schema_version = 1")
        with self.assertRaisesRegex(RexError, "schema_version"):
            self.load(base=TOML.replace("= 1", "= 77"))

    def test_paths_and_credentials(self):
        for tail in (
            '\n[remote]\nroot="relative/path"',
            '\n[artifacts]\ninclude=["artifacts/../escape"]',
            '\n[cache.directories]\nCACHE_DIR="/external"',
            '\n[run.env]\nAPI_KEY="forbidden"',
            '\n[run.env]\nREX_ARTIFACTS="/external"',
            "\n[resources]\ngpu_count=-1",
        ):
            with self.subTest(tail=tail), self.assertRaises(RexError):
                self.load(tail)
        with self.assertRaises(RexError):
            self.load(
                base=TOML.replace(
                    "git@github.com:org/repo.git", "https://u:p@github.com/org/repo.git"
                )
            )
        with self.assertRaises(RexError):
            self.load(base=TOML.replace("script.py", "--password=secret"))
        with self.assertRaises(RexError):
            config.resolve(None, "-oProxyCommand=bad", require_project=False)

    def test_plain_argument_is_not_a_shell(self):
        self.assertEqual(
            config.command(["echo", "$(touch x)", ""], "run"), ["echo", "$(touch x)", ""]
        )


class GitTests(TemporaryTest):
    def setUp(self):
        super().setUp()
        self.source = self.root / "repo"
        self.source.mkdir()
        self.git("init", "-b", "main")
        self.git("config", "user.name", "test")
        self.git("config", "user.email", "test@example.invalid")
        self.file = self.source / "data.txt"
        self.file.write_text("first")
        self.git("add", ".")
        self.git("commit", "-m", "first")
        self.git("tag", "-am", "annotated", "v1")
        self.first = self.git("rev-parse", "HEAD")
        self.bare = self.root / "remote.git"
        self.git("clone", "--bare", str(self.source), str(self.bare))
        self.url = self.bare.as_uri()

    def git(self, *args):
        return deployment.git(*args, cwd=self.source)

    def test_branch_tag_exact_commit_and_isolation(self):
        for ref in ("main", "refs/heads/main", "v1", "refs/tags/v1", "HEAD"):
            self.assertEqual(deployment.resolve_ref(self.url, ref), (self.first, True))
        self.assertEqual(deployment.resolve_ref(self.url, self.first), (self.first, False))
        for name in ("one", "two"):
            checkout = self.root / name
            deployment.deploy(checkout, self.url, self.first)
            deployment.verify_checkout(checkout, self.first)
        file = self.root / "one/data.txt"
        file.write_text("local edit")
        with self.assertRaisesRegex(RexError, "uncommitted"):
            deployment.deploy(file.parent, self.url, self.first)
        self.assertEqual(file.read_text(), "local edit")
        self.assertEqual((self.root / "two/data.txt").read_text(), "first")

    def test_dirty_and_unpushed_source(self):
        self.file.write_text("second")
        with self.assertRaisesRegex(RexError, "uncommitted"):
            deployment.resolve_ref(self.url, "main", self.source)
        self.git("commit", "-am", "local-only")
        with self.assertRaisesRegex(RexError, "unpushed"):
            deployment.resolve_ref(self.url, "main", self.source)
        with self.assertRaisesRegex(RexError, "unpushed"):
            deployment.resolve_ref(self.url, self.git("rev-parse", "HEAD"), self.source)

    def test_missing_commit_does_not_install_checkout(self):
        checkout = self.root / "missing"
        with self.assertRaises(RexError):
            deployment.deploy(checkout, self.url, "f" * 40)
        self.assertFalse(checkout.exists())


class TransportTests(TemporaryTest):
    def test_argument_quoting_and_connection_limits(self):
        payload = {"string": "space ; $(cat /tmp/secret) ' literal\nnewline"}
        with (
            mock.patch.object(ssh, "worker_bundle", return_value=b"test"),
            mock.patch.object(
                ssh.subprocess,
                "run",
                return_value=mock.Mock(stdout='{"ok": true}', stderr="", returncode=0),
            ) as invoke,
        ):
            result = ssh.invoke("fixture-host", "setup", payload, timeout=7)
        self.assertTrue(result["ok"])
        argv = invoke.call_args.args[0]
        self.assertIn("ConnectTimeout=7", argv)
        self.assertIn("ServerAliveCountMax=3", argv)
        self.assertNotIn("StrictHostKeyChecking=no", " ".join(argv))
        self.assertEqual(json.loads(shlex.split(argv[-1])[-1]), payload)

    def test_disconnect_and_remote_error(self):
        for code, output, error in [
            (255, "", ssh.Unreachable),
            (1, '{"error":"bad prereq"}', RexError),
        ]:
            with (
                self.subTest(code=code),
                self.assertRaises(error),
                mock.patch.object(
                    ssh.subprocess,
                    "run",
                    return_value=mock.Mock(stdout=output, stderr="failure", returncode=code),
                ),
            ):
                ssh.invoke("fixture-host", "setup", {})

    def test_dry_run_does_not_contact_hosts_or_write_registry(self):
        file = self.root / "remote.toml"
        file.write_text(TOML)
        registry = self.root / "registry"
        with (
            mock.patch.dict(os.environ, {"REX_STATE_DIR": str(registry)}),
            mock.patch.object(ssh, "invoke") as invoke,
            mock.patch.object(deployment, "git") as git,
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            result = cli.main(
                [
                    "start",
                    "--config",
                    str(file),
                    "--host",
                    "fixture-host",
                    "--run-id",
                    "test",
                    "--dry-run",
                ]
            )
        self.assertEqual(result, 0)
        invoke.assert_not_called()
        git.assert_not_called()
        self.assertFalse(registry.exists())
        self.assertIsNone(json.loads(output.getvalue())["request"]["commit"])

    def test_unreachable_state(self):
        with mock.patch.object(cli, "call", side_effect=ssh.Unreachable("offline")):
            status = cli.status({"run_id": "test"})
        self.assertEqual(status["state"], "unknown")
        self.assertFalse(status["reachable"])


class JobTests(TemporaryTest):
    def test_stale_supervisor_is_interrupted_without_an_exit_code(self):
        run = Run(self.root, "stale", local=True)
        run.directory.mkdir(parents=True)
        write_json(run.manifest_path, {"configuration": config.DEFAULT, "provenance": {}})
        run.update_state("running", run_id=run.id)
        result = run.reconcile()
        self.assertEqual(result["state"], "interrupted")
        self.assertIsNone(result["exit_status"])
        self.assertIn("supervisor disappeared", result["reason"])

    def test_logged_exit_status_and_environment_credential_redaction(self):
        with mock.patch.dict(os.environ, {"HF_TOKEN": "fixture-value-to-hide"}):
            process = environment.launch(
                [
                    "python3",
                    "-c",
                    "import os,sys;print(os.environ['HF_TOKEN']);"
                    "print('stderr',file=sys.stderr);sys.exit(17)",
                ],
                self.root,
                os.environ,
            )
            stdout, stderr = self.root / "out", self.root / "err"
            self.assertEqual(environment.collect(process, stdout, stderr), 17)
            self.assertEqual(stdout.read_text().strip(), "[redacted]")
            self.assertEqual(stderr.read_text().strip(), "stderr")


class ArtifactTests(TemporaryTest):
    def setUp(self):
        super().setUp()
        self.run = Run(self.root, "artifact-run")
        self.run.artifacts.mkdir(parents=True)
        data = self.run.artifacts / "nested"
        data.mkdir()
        (data / "result.csv").write_text("fixed data")
        (data / "checkpoint.pt").write_text("weights")
        (data / ".env").write_text("private")
        (data / "link.csv").symlink_to("/etc/passwd")
        (data / "discard.csv").write_text("not selected")
        self.rules = config.DEFAULT["artifacts"] | {"exclude": ["**/*.pt", "**/discard.csv"]}

    def test_partial_and_final_snapshots_conserve_inventory(self):
        for state, final in (("running", False), ("completed", True)):
            export = artifacts.export(self.run, self.rules, state)
            remote = Path(export["directory"])
            index = artifacts.verify(remote, self.run.id, export["snapshot"])
            self.assertEqual(index["final"], final)
            self.assertEqual(set(index["files"]), {"artifacts/nested/result.csv"})
            targets = self.root / "local"

            def local_transfer(_host, source, target, _timeout):
                shutil.copytree(source, target, dirs_exist_ok=True)

            result = artifacts.receive(
                targets,
                "local",
                self.run.id,
                export["snapshot"],
                str(remote),
                local_transfer,
                timeout=1,
            )
            with self.assertRaises(FileExistsError):
                artifacts.receive(
                    targets,
                    "local",
                    self.run.id,
                    export["snapshot"],
                    str(remote),
                    local_transfer,
                    timeout=1,
                )
            self.assertTrue(Path(result["directory"]).is_dir())

    def test_tamper_traversal_and_links(self):
        export = artifacts.export(self.run, self.rules, "completed")
        remote = Path(export["directory"])
        file = remote / "artifacts/nested/result.csv"
        file.write_text("changed")
        with self.assertRaisesRegex(RexError, "checksum"):
            artifacts.verify(remote, self.run.id, export["snapshot"])
        manifest = remote / artifacts.INVENTORY
        index = json.loads(manifest.read_text())
        index["files"]["../escape"] = digest(file)
        write_json(manifest, index)
        with self.assertRaisesRegex(RexError, "Unsafe"):
            artifacts.verify(remote, self.run.id, export["snapshot"])
        manifest.unlink()
        manifest.symlink_to(file)
        with self.assertRaisesRegex(RexError, "symlinked"):
            artifacts.verify(remote, self.run.id, export["snapshot"])
        with self.assertRaises(OSError):
            artifacts.verified_copy(self.run.directory, "artifacts/nested/link.csv")


class PreflightTests(TemporaryTest):
    def setUp(self):
        super().setUp()
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(preflight, "memory", return_value=(16 << 30, 8 << 30)).start()
        mock.patch.object(preflight, "cpu_model", return_value="fixture CPU").start()
        self.resources = dict(config.DEFAULT["resources"])

    def report(self):
        return preflight.report(self.root, self.resources, env={"PATH": "/bin"})

    def test_cpu_without_nvidia_tools(self):
        with mock.patch.object(preflight.shutil, "which", return_value=None):
            self.assertTrue(self.report()["passed"])
            self.resources["requires_cuda"] = True
            self.assertFalse(self.report()["passed"])

    def test_single_and_multiple_gpu_and_insufficient_vram(self):
        gpu_rows = [
            ["0", "GPU-aaaa", "GPU one", "8192", "7000", "5", "560.0"],
            ["1", "GPU-bbbb", "GPU two", "8192", "2500", "71", "560.0"],
        ]
        jobs = [["GPU-bbbb", "123", "worker", "1000"]]
        self.resources.update(gpu_count=1, requires_cuda=True, min_vram_gib=5)
        with (
            mock.patch.object(preflight.shutil, "which", return_value="/bin/nvidia-smi"),
            mock.patch.object(
                preflight,
                "smi",
                side_effect=lambda query: gpu_rows if "query-gpu" in query else jobs,
            ),
            mock.patch.object(preflight, "tool", return_value="CUDA Version: 12.6"),
        ):
            result = self.report()
            self.assertTrue(result["passed"])
            self.assertEqual(result["gpu_count"], 2)
            self.assertEqual(result["eligible_gpu_uuids"], ["GPU-aaaa"])
            self.assertEqual(result["gpus"][1]["processes"][0]["pid"], 123)
            self.resources["gpu_count"] = 2
            self.assertFalse(self.report()["passed"])

    def test_disk_and_project_check_failure(self):
        self.resources["min_disk_gib"] = 1
        with mock.patch.object(
            preflight.shutil, "disk_usage", return_value=mock.Mock(total=20, free=10)
        ):
            self.assertIn("Available disk space", " ".join(self.report()["errors"]))
        self.resources.update(min_disk_gib=0, checks=[["python3", "-c", "raise SystemExit(17)"]])
        result = preflight.report(self.root, self.resources, cwd=self.root)
        self.assertFalse(result["passed"])
        self.assertEqual(result["checks"][0]["exit_status"], 17)


if __name__ == "__main__":
    unittest.main()
