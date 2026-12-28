# Configuration

Use a TOML file with `schema_version = 1`. A project can track its file with
its scientific code or keep it beside another checkout. The controller loads
and validates the file locally. It sends the resolved configuration to the
worker along with the full commit SHA. `rex start --dry-run` prints the plan
without a network request or registry write. A moving Git reference is
displayed unresolved unless `--source` supplies a local revision.

| Table | Fields and behavior |
| --- | --- |
| `project` | Required `name` and `repository`. Optional `ref`, default `HEAD`. Use HTTPS or SSH with existing Git credentials. Absolute `file://` repository URLs require the same accessible path at both endpoints. |
| `remote` | `root`, default `~/rex`, and `connect_timeout`, default 10 seconds. Use an absolute path or a path beginning with `~/`. |
| `environment` | Arrays of commands for `setup` and `inspect`. `lockfiles` lists checkout-relative paths to hash, default `["uv.lock"]`. Setup runs in the clean deployed checkout and writes separate logs. Inspect stdout and stderr become environment metadata. |
| `resources` | `gpu_count`, `min_cpu_cores`, `min_vram_gib` per GPU, `min_ram_gib`, and `min_disk_gib`, default zero. `gpu_models` defaults to an empty list. `requires_cuda` and `require_idle_gpus` default false. `checks` is an array of project-defined preflight commands run after setup and before launch. |
| `run` | Required `command` as an argument array, or explicit `shell`. Optional `env` holds non-secret strings. |
| `artifacts` | Run-relative `include` and `exclude` globs, with exclude taking precedence. Defaults include `artifacts/**` and exclude common weight formats and checkpoint/model subdirectories. Add `checkout/results/**` when deliberately exporting checkout results. |
| `cache` | `uv` and `huggingface` default true. `directories` maps environment variable names to relative subdirectories of the shared remote cache root. |
| `provenance` | User-supplied JSON-compatible fields. The workload may add metadata by writing a JSON object to the path in `REX_PROVENANCE`. |

Configuration precedence runs from built-in defaults to the TOML's main tables,
the selected profile, the selected SSH host entry, and finally CLI overrides.
Maps merge by key and arrays are replaced. `--ref` chooses the reference in
preference to `project.ref`. For example:

```toml
[profiles.cuda.resources]
gpu_count = 1
requires_cuda = true

[hosts.gpu-server.resources]
min_vram_gib = 16
```

```bash
rex start --host gpu-server --config remote.toml --profile cuda \
  --set 'resources.min_disk_gib=20' --ref refs/heads/benchmark \
  --run-id run-001 --dry-run
```

Array elements are passed literally. A standalone `@checkout`, `@artifacts`,
`@venv`, or `@python` is replaced with the corresponding absolute path
(`@python` is the run environment's interpreter). A shell workload can
reference `REX_CHECKOUT`, `REX_ARTIFACTS`, `REX_RUN_ID`, `REX_PROVENANCE`,
and `UV_PROJECT_ENVIRONMENT`. Choose `[run] shell = "…"` or an explicit inline
`{ shell = "…" }` in a setup, inspect, or preflight array to run Bash with
`pipefail`. Keep arbitrary shell input and credentials out of configuration
and use only trusted projects and commands.

```toml
[environment]
setup = [["uv", "sync", "--locked", "--extra", "cuda"]]

[run]
command = ["uv", "run", "--locked", "python", "evaluate.py", "--output", "@artifacts"]

[artifacts]
include = ["artifacts/**"]
exclude = ["**/scratch/**", "**/checkpoints/**"]
```

Setup and job processes receive `UV_PROJECT_ENVIRONMENT` outside the checkout.
Projects using another framework or environment manager should direct its
outputs to that run's own environment path. Ignore deliberate source-tree
build products in Git so setup leaves the deployed working tree clean.

## Hardware requirements

With rex 0.2.0, commit one `remote.toml` on each experiment branch. Add
these fields to its resources table as needed.

```toml
[resources]
gpu_count = 1
gpu_models = ["NVIDIA A100-SXM4-80GB", "NVIDIA H100 80GB HBM3"]
min_vram_gib = 64
requires_cuda = true
require_idle_gpus = true
min_cpu_cores = 8
min_ram_gib = 64
min_disk_gib = 150
```

- `gpu_models` is an optional list of acceptable names as reported by
  `nvidia-smi`. Comparison uses the complete name, ignores case and strips
  outer whitespace. Omit the list or use `[]` for any model. A nonempty
  list, a CUDA requirement or positive VRAM implies at least one GPU.
  Each selected device must independently satisfy every GPU constraint.
- `min_cpu_cores` defaults to zero. It counts logical CPUs, limited by
  affinity and visible cgroup v2 CPU quotas rounded down to whole CPUs.
  It measures capacity, not current CPU utilization. RAM and disk use
  available bytes, and VRAM uses free bytes per card. One GiB is 2^30 bytes.
- GPU selection respects both the inherited and configured
  `CUDA_VISIBLE_DEVICES` masks. Use NVIDIA indices or unambiguous GPU UUIDs.
  Prefer UUIDs where CUDA and NVIDIA index orders might differ. The first
  matching devices in mask order are passed by UUID to project preflight
  checks and the detached workload. With no GPU requirement the existing
  workload environment is unchanged. This is device selection, not isolation.
- Find the effective request in `configuration.resources` and the observed
  inventory and assignment in `hardware.gpus` and `hardware.selected_gpu_uuids`
  from `rex inspect RUN_ID --json`. A selection does not prove GPU utilization.

```bash
rex requirements --config remote.toml --json
rex requirements --config remote.toml --host gpu-server --json
rex match --config remote.toml --host gpu-server
rex match --config remote.toml --host gpu-server --json
```

Both commands resolve the same full configuration as launch, including
`--profile` and `--set`. Requirements runs offline and skips host overrides
until you supply a host. Review host-specific overrides before approving
a worker. JSON includes `required_gpu_count` even for implicit requests.
Match contacts only the specified worker, reads its hardware, and returns
0 for compatible, 2 for incompatible or 1 for a runtime error. Check
`hardware.passed`, `hardware.errors` and the per-GPU rejection reasons.
Neither command fetches Git, creates a run, installs dependencies, executes
project checks or reserves resources. Project checks are counted under
`deferred_checks`. Launch repeats the hardware check after setup and runs
the configured project checks before starting the workload.
