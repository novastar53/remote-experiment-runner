---
name: rex-runpod
description: Set up the official Runpod integration, check a Runpod Pod for rex, or run and retrieve a Git-pinned experiment over full SSH. Use for Runpod worker selection, connection failures, and handoff between Runpod and the remote experiment runner.
---

# Runpod workers for rex

Run this workflow from the controller. Use the official Runpod plugin for
account and Pod operations. Use `rex` for Git deployment, environment setup,
job control, and artifact verification.

## Connect the agent

1. For a setup request, consult [Runpod's guide](https://agents.runpod.io/).
   In a Codex checkout, run `python3 scripts/setup_runpod.py` to check and
   `python3 scripts/setup_runpod.py --install` to install when requested.
   In ChatGPT, use the official Runpod plugin instead. For Claude Code,
   follow the Claude section of the guide.
2. Keep one MCP registration. Never place a Runpod token in Git, SSH options,
   experiment settings, logs, or the worker. Leave runpodctl and Flash
   uninstalled unless the task requires them.
3. Ask the user to restart the client and complete OAuth when needed. Verify
   with a read-only Pod listing. An empty successful response confirms access.
   Report plugin installation, account verification and worker readiness
   separately. End a setup-only request here.

## Use a worker

1. Identify the intended account, Pod ID, SSH alias, source repository, full
   commit, workload TOML and run ID. Use the Runpod discovery and Pod doctor
   guidance when available. An existing, trusted SSH alias can work without
   Runpod account access. Never infer a Pod from its display name alone.
2. Read the selected commit's [hardware requirements](../../../docs/configuration.md#hardware-requirements)
   with `rex requirements --config remote.toml --json` from that checkout.
   For Scientist use `scientist run ID --requirements --revision SHA`.
   Keep the profile consistent. Compare the effective GPU count, acceptable
   models, per-device free VRAM, logical CPUs, available RAM, and free space
   on the intended volume. Provider capacity is an estimate. Do not silently
   relax a requirement to obtain a cheaper instance.

   For new capacity, present the GPU, count, region, quoted rate, storage,
   expected duration, spending limit and teardown plan. Obtain authorization
   for paid actions before starting, renting or resizing. Do not create a
   replacement just because a worker is unreachable.
3. Follow [the connection and run checklist](../../../docs/runpod.md).
   Verify the Pod ID and current mapped TCP address, host key, non-interactive
   login, tools, writable run root and GPU resources. Use
   `rex match --config remote.toml --host ALIAS --json` or
   `scientist run ID --match --host ALIAS --revision SHA`. Review host
   overrides. Stop on mismatch or an unreachable worker. Confirm the configured
   Git remote is readable from the worker without forwarding personal secrets.
4. Preview the exact commit and workload with `rex start --dry-run`. Check the
   plan's host, root, commit, resources and command. If the user requested a
   preview, stop here. Launch only within the approved scope. Use Scientist's
   existing run workflow when it owns the experiment-to-run association.
5. Track status by run ID. Check logs and the manifest before retrying an
   interrupted or unreachable run. Retrieve results with `rex pull` and verify
   the final snapshot before releasing storage. Report the commit, run ID,
   result location, verification status and whether the Pod is still billable.
6. Stopping a job leaves the Pod running. Follow the agreed cleanup plan,
   confirm the exact Pod and any storage that would be lost, then recheck
   provider state. Never terminate a Pod on a failed pull or unknown job state.
