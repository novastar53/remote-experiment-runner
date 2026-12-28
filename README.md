# Remote Experiment Runner

`rex` runs a Git-pinned workload locally or over SSH on a Linux worker. It records
resource checks and provenance, detaches remote jobs in tmux, and verifies
artifacts transferred with rsync. Workloads own their dependencies. The
controller and worker use Python's standard library and system tools.

## Install

Use Python 3.11 or later. For a macOS or Linux controller:

```bash
uv tool install 'remote-experiment-runner @ git+https://github.com/novastar53/remote-experiment-runner.git@v0.1.0'
rex doctor
```

To make the runner a development dependency in an existing project:

```bash
uv add --dev 'remote-experiment-runner @ git+https://github.com/novastar53/remote-experiment-runner.git@v0.1.0'
uv run rex doctor
```

Keep the consuming project's `uv.lock` to retain the resolved Git commit.
Use the SSH Git URL if you access the repository through GitHub SSH. See
[uv Git dependency reference](https://docs.astral.sh/uv/concepts/projects/dependencies/#git)
and [uv tools](https://docs.astral.sh/uv/concepts/tools/).

## Run a workload

Use `rex init` to create a starter TOML file, or clone this repository to use
the three included examples. For the dependency-free CPU example:

```bash
git clone https://github.com/novastar53/remote-experiment-runner.git
cd remote-experiment-runner
rex preflight --host gpu-server --json
rex start --host gpu-server --config examples/cpu.toml --run-id cpu-demo-001 --dry-run
rex start --host gpu-server --config examples/cpu.toml --run-id cpu-demo-001
rex status cpu-demo-001 --json
rex stream cpu-demo-001
rex pull cpu-demo-001
rex inspect cpu-demo-001 --json
```

Substitute a configured SSH alias for `gpu-server`. Use `--host local` to
run the CPU example on your controller. The PyTorch and JAX configurations
in [examples](examples/) install their respective frameworks in separate
workload environments and require an NVIDIA worker. Use `rex setup` to
prepare a run without starting it. `rex list --refresh --json` checks runs
known to this controller. `rex stop` interrupts one run while retaining files.

## Check experiment hardware

The installation examples above pin the earlier v0.1.0 release. For the new
0.2.0 commands, run `uv run rex` in this checkout or install its exact
Git revision. Commit [hardware requirements](docs/configuration.md#hardware-requirements)
in the experiment's `remote.toml`. Resolve them offline, then check an existing
worker without deploying the project.

```bash
rex requirements --config remote.toml --json
rex match --config remote.toml --host gpu-server
```

## Runpod

For optional Pod management, follow [Runpod setup](docs/runpod.md).
From a checkout, `python3 scripts/setup_runpod.py --install` installs the
official Runpod plugin for Codex. Restart Codex, approve OAuth and ask it
to list your Pods. The [rex-runpod skill](.agents/skills/rex-runpod/SKILL.md)
guides agents through the handoff to a full SSH worker. Setup creates no
cloud resources. Existing local and SSH runs require no plugin.

## Reference

- [Remote setup and credentials](docs/remote_setup.md)
- [Configuration, profiles, and workload commands](docs/configuration.md)
- [Architecture, run lifecycle, and provenance](docs/architecture.md)
- [Troubleshooting and limitations](docs/troubleshooting.md)
- [Proposed compression repository integration](docs/compression_integration.md)
- [Validation and reproduction commands](docs/validation.md)
