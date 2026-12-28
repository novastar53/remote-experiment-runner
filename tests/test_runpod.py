"""Offline tests for optional controller setup and the documented GPU preview."""

import contextlib
import io
import json
import shlex
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from remote_experiment_runner import cli
from scripts import setup_runpod as setup

MARKET = {"name": "runpod", "marketplaceSource": {"source": setup.MARKETPLACE}}
INSTALLED = {"installed": [{"pluginId": setup.PLUGIN, "enabled": True}]}


class SetupTests(unittest.TestCase):
    def test_installs_once_and_verifies_without_account_actions(self):
        with mock.patch.object(setup, "codex") as codex:
            codex.side_effect = [
                {"marketplaces": []},
                [],
                {"marketplaceName": "runpod"},
                {},
                INSTALLED,
                {"marketplaces": [MARKET]},
                INSTALLED,
            ]
            setup.setup(True)
            setup.setup(True)
            self.assertEqual(
                codex.call_args_list,
                [
                    mock.call("plugin", "marketplace", "list"),
                    mock.call("mcp", "list"),
                    mock.call("plugin", "marketplace", "add", setup.MARKETPLACE),
                    mock.call("plugin", "add", setup.PLUGIN),
                    mock.call("plugin", "list", "--marketplace", "runpod"),
                    mock.call("plugin", "marketplace", "list"),
                    mock.call("plugin", "list", "--marketplace", "runpod"),
                ],
            )

    def test_check_only_and_existing_manual_servers(self):
        for url in (None, "https://mcp.runpod.io/", "https://mcp.getrunpod.io"):
            with self.subTest(url=url), mock.patch.object(setup, "codex") as codex:
                servers = [{"name": "alias", "transport": {"url": url}}] if url else []
                codex.side_effect = [{"marketplaces": []}, servers]
                with self.assertRaises(setup.SetupError):
                    setup.setup(install=bool(url))
                self.assertEqual(codex.call_count, 2)

    def test_conflicting_source_or_disabled_plugin(self):
        other = {"name": "runpod", "marketplaceSource": {"source": "https://example.org/other"}}
        disabled = {"installed": [{"pluginId": setup.PLUGIN, "enabled": False}]}
        for replies in ([{"marketplaces": [other]}], [{"marketplaces": [MARKET]}, disabled]):
            with (
                mock.patch.object(setup, "codex", side_effect=replies),
                self.assertRaises(setup.SetupError),
            ):
                setup.setup(True)

    def test_no_interactive_prompt_or_unfiltered_errors(self):
        failure = subprocess.CalledProcessError(1, ["codex"], stderr=b"private-value")
        output = io.StringIO()
        with (
            mock.patch("subprocess.run", side_effect=failure) as run,
            contextlib.redirect_stderr(output),
        ):
            self.assertEqual(setup.main(["--install"]), 1)
        self.assertNotIn("private-value", output.getvalue())
        self.assertIs(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertTrue(run.call_args.kwargs["capture_output"])
        self.assertEqual(run.call_args.kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")

    def test_documented_preview_offline(self):
        root = Path(__file__).resolve().parents[1]
        doc = (root / "docs/runpod.md").read_text(encoding="utf-8")
        command = doc.split("```bash\nrex start ", 1)[1].split("\n```", 1)[0]
        args = shlex.split(command.replace("\\\n", ""))
        args[args.index("--config") + 1] = str(root / args[args.index("--config") + 1])
        output = io.StringIO()
        with (
            mock.patch.object(cli, "register") as register,
            mock.patch.object(cli, "call") as call,
            mock.patch.object(cli.deployment, "git") as git,
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(cli.main(["start", *args]), 0)
        register.assert_not_called()
        call.assert_not_called()
        git.assert_not_called()
        plan = json.loads(output.getvalue())
        self.assertTrue(plan["dry_run"])
        self.assertEqual(plan["target"]["root"], "/workspace/rex")
        self.assertEqual(plan["target"]["host"], "runpod-study")
        self.assertEqual(plan["request"]["commit"], "91c7bbd23e6d62a22911398701ed000177127829")
        self.assertEqual(plan["request"]["config"]["resources"]["gpu_count"], 1)
        self.assertTrue(plan["request"]["config"]["resources"]["requires_cuda"])
