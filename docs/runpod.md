# Runpod workers

Use the official Runpod integration on the controller for Pod discovery and
management. An existing Pod with full SSH access can run `rex` directly.
The runner has no new runtime dependencies. It never rents a GPU on startup.

## Connect your agent

Follow [Runpod's agent guide](https://agents.runpod.io/) for the client you
use. Choose one integration per client. Installing the plugin and signing in
are separate steps.

- **ChatGPT** — Install Runpod (Official) from the plugin directory and
  approve the Runpod sign-in. A connected ChatGPT session still needs access
  to the controller to run SSH commands.
- **Codex** — From this checkout on the controller, use a current Codex CLI
  and Python 3.11+. Run the following commands.

```bash
python3 scripts/setup_runpod.py --install
python3 scripts/setup_runpod.py
```

The first command adds the official GitHub marketplace and enables
`runpod@runpod` in that user's Codex installation. The second only checks.
The plugin includes Runpod skills and the hosted MCP connection. If you
already have a manual entry for `mcp.runpod.io` or `mcp.getrunpod.io`, the
helper stops before adding another. Review the existing setup in Codex.
Fully quit and reopen Codex Desktop, or start a fresh CLI session.

For **Claude Code**, use Runpod's plugin instead.

```bash
claude plugin marketplace add runpod/runpod-plugins-official
claude plugin install runpod@runpod
```

Run `/reload-plugins`, then choose Runpod in `/mcp` and sign in.

For any client, ask the agent to **list my Runpod Pods without making
changes** and approve OAuth when prompted. A successful empty list is valid.
Confirm the account if you expected existing Pods. No API key is needed for
this interactive flow. Leave the Flash SDK and provider CLI for tasks that
need them. Stop here if you only wanted the agent connected.

## Select capacity

Run `rex requirements --config remote.toml --json` at the intended commit
before choosing a Pod. Review the [hardware requirements](configuration.md#hardware-requirements)
and compare the quoted capacity with the experiment's minimums. Allow for
framework overhead, data, free space after setup and the difference between
decimal GB and GiB. Confirm the rate, storage, budget and cleanup plan before
provisioning. After connecting to the Pod, use the matching host and profile
to check actual availability.

## Attach an existing worker

Use [full SSH over exposed TCP](https://docs.runpod.io/pods/configuration/use-ssh)
with a public IP and a running SSH daemon on container port 22. The basic
`ssh.runpod.io` terminal connection cannot support this transfer workflow.
Get the current external IP, mapped port and login user from the Pod's
**Connect** tab. Add an alias to the controller's `~/.ssh/config`. The
values below are illustrative. Give each Pod its own stable alias because
the runner records that alias for subsequent status and pull commands.

```sshconfig
Host runpod-study
    HostName 192.0.2.10
    Port 32061
    User root
    IdentityFile ~/.ssh/id_ed25519
    IdentitiesOnly yes
    ForwardAgent no
```

Verify the SSH host key against a trusted source such as the Pod console
before accepting it. Check the address again after a restart. Follow
[remote setup](remote_setup.md) for Git access and worker requirements.
Use a read-only deploy credential for private repositories. Keep Runpod
credentials off the worker and out of experiment files.

Confirm that `/workspace` is the intended writable volume mount for this Pod.
Use a different absolute root throughout if needed. Check the controller,
the non-interactive SSH environment and basic GPU visibility before a run.

```bash
rex doctor
ssh -o BatchMode=yes runpod-study 'set -e; python3 -c "import sys; sys.exit(sys.version_info < (3, 11))"; git --version; tmux -V; rsync --version; uv --version; nvidia-smi -L; test -w /workspace'
rex match --host runpod-study --config examples/pytorch.toml --json \
  --set 'remote.root="/workspace/rex"'
```

The PyTorch example uses uv on the worker. The initial hardware check does
not run framework tests or reserve GPUs. The workload performs its configured
checks after environment setup.

## Preview and collect a run

From this checkout, preview the bundled PyTorch example at the v0.1.0 commit.
The preview requires no account, network access or running Pod.

```bash
rex start --host runpod-study --config examples/pytorch.toml \
  --set 'remote.root="/workspace/rex"' \
  --ref 91c7bbd23e6d62a22911398701ed000177127829 \
  --run-id runpod-smoke-001 --dry-run
```

Check the repository, SHA, host, storage root, command and resource limits.
Both machines need access to this private repository to run the example.
After confirming the budget and runtime, repeat the command without
`--dry-run` to launch. Use a fresh run ID for each attempt.

```bash
rex status runpod-smoke-001 --json
rex stream runpod-smoke-001
rex inspect runpod-smoke-001 --json
rex pull runpod-smoke-001 --json
```

Use a successful pull with `snapshot.final` true and inspect the downloaded
files. Check the exit status separately. A failed or interrupted workload
can also produce a final snapshot. Review artifact exclusions and save any
required checkpoints separately before cleanup.

**A stopped job can still cost money.** `rex stop runpod-smoke-001` interrupts
only the job. Manage the Pod separately under the agreed cleanup plan.
Stopping can leave storage charges and clears container-local data.
Termination removes the Pod's volume disk. Separately attached network
volumes have their own lifecycle. Check the [Pod lifecycle guide](https://docs.runpod.io/pods/manage-pods)
and confirm the exact resource and retained data before taking action.
