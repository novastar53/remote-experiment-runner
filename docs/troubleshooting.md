# Troubleshooting and limitations

| Symptom | What to inspect |
| --- | --- |
| Unknown or unreachable | Run `ssh -o BatchMode=yes gpu-server true`. Confirm host keys, SSH user and private repository access. Inspect the run again after reconnecting. |
| Git cannot resolve or fetch the revision | Check the exact branch/tag spelling, repository credentials at both endpoints, and whether the server permits fetching the pinned commit. `--source` requires a clean checkout with a matching remote reference. |
| Setup failed or the tree became dirty | Use `rex inspect` and pull the setup logs. Correct dependency setup in a new run ID. Generated files must go outside tracked source or match the workload's Git ignore rules. |
| Preflight failed | Look at `preflight.json` or run `rex preflight --run-id <id>` for a ready run. Check eligible GPUs, free VRAM, available system memory and disk, then check the project command output. |
| tmux session vanished | Use `rex status` and `rex pull`. A vanished supervisor can leave a partial run. Begin a new run using a workload-specific checkpoint or recovery command if supported by that workload. |
| Streaming was interrupted | `rex stream` uses an independent SSH connection. Reconnect to read retained stdout and stderr. `rex stop` applies to the workload itself. |
| Download failed or checksums differ | Check both rsync versions and available disk space, then pull into a new snapshot. Unverified transfers are never installed as finished results. |

- Preflight reports the observed host and driver and never reserves a GPU. One host
  can run several jobs, and device allocation, CPU quotas, and GPU partition policies
  remain scheduler or workload responsibilities.
- SSH workers are Linux machines. NVIDIA hardware discovery is based on
  `nvidia-smi`. GPU checks do not establish kernel correctness, available
  compute throughput, or reproducibility across hardware.
- Runs are identified in the current controller's local registry. Initial release
  has no cross-controller discovery or shared scheduler. An existing ID is not
  automatically restarted. Keep custom commands in the foreground so their
  exit status and descendants are observable.
- The stop request is graceful. A program that refuses SIGTERM can remain running
  and needs attention from the remote owner. Setup requires the initial SSH call
  until the run is ready. Detached workload execution does not require that call
  to remain connected.
- Partial snapshots can include complete files produced at different times. Files
  that change during copying are omitted. Workloads can commit checkpoints
  and metrics with atomic renames when application-level consistency matters.
- Full GPU execution and the two CUDA examples have not been hardware-tested.
  The CPU path was verified over real SSH in a disposable Debian container.
