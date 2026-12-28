"""Check or install the official Runpod Codex plugin on the controller."""

import argparse
import json
import os
import subprocess
import sys
from urllib.parse import urlsplit

MARKETPLACE = "https://github.com/runpod/runpod-plugins-official.git"
PLUGIN = "runpod@runpod"
SERVERS = {"mcp.runpod.io", "mcp.getrunpod.io"}


class SetupError(Exception):
    pass


def codex(*args):
    # MCP and marketplace listings can contain sensitive settings. Never echo them.
    try:
        result = subprocess.run(
            ["codex", *args, "--json"],
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=90,
        )
        return json.loads(result.stdout)
    except FileNotFoundError as exc:
        raise SetupError("Install Codex CLI on the controller first.") from exc
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        command = " ".join(args)
        raise SetupError(
            f"'codex {command}' failed. Check plugin support, Codex home permissions "
            "and network access. See https://agents.runpod.io/."
        ) from exc


def installed():
    listing = codex("plugin", "list", "--marketplace", "runpod")
    for plugin in listing["installed"]:
        if plugin["pluginId"] != PLUGIN:
            continue
        if not plugin.get("enabled"):
            raise SetupError("Runpod is installed but disabled. Enable it in Codex and retry.")
        return True
    return False


def setup(install):
    markets = codex("plugin", "marketplace", "list")["marketplaces"]
    existing = [item for item in markets if item["name"] == "runpod"]
    if existing:
        source = existing[0].get("marketplaceSource", {}).get("source", "")
        if source.rstrip("/").removesuffix(".git") != MARKETPLACE.removesuffix(".git"):
            raise SetupError("Another source owns the runpod marketplace. Review it in Codex.")
        if installed():
            return

    for server in codex("mcp", "list"):
        url = server.get("transport", {}).get("url") or ""
        if server["name"] == "runpod" or urlsplit(url).hostname in SERVERS:
            raise SetupError(
                "A Runpod MCP entry already exists. Review it before installing the bundled "
                "plugin. No server was removed or added."
            )

    if not install:
        raise SetupError("Runpod plugin not found. Run this script with --install to add it.")
    if not existing:
        added = codex("plugin", "marketplace", "add", MARKETPLACE)
        if added["marketplaceName"] != "runpod":
            raise SetupError("Unexpected marketplace name. Stopped before plugin installation.")
    codex("plugin", "add", PLUGIN)
    if not installed():
        raise SetupError("Codex did not report an enabled Runpod plugin.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", action="store_true", help="add the plugin if missing")
    args = parser.parse_args(argv)
    try:
        setup(args.install)
    except SetupError as exc:
        print(exc, file=sys.stderr)
        return 1
    except (KeyError, TypeError, AttributeError, ValueError):
        print("Unexpected Codex response. Check your CLI version.", file=sys.stderr)
        return 1
    print("Runpod plugin enabled. Account access is unverified.")
    print("Restart Codex, sign in with Runpod and ask it to list your Pods.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
