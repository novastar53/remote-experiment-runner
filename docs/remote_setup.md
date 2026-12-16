# Remote setup

The controller needs Python 3.11+, OpenSSH, Git, and rsync 3. The SSH worker
needs Linux, Python 3.11+, Git, tmux and rsync 3. Workload setup may also need
uv, Bash or other project-specific tools. A CPU worker needs no NVIDIA tools.
A GPU worker should expose its devices and `nvidia-smi` to the SSH login.
The runner never installs system packages or uses sudo. The local backend
supports macOS and Linux with the same Python and Git requirements.

```sshconfig
Host gpu-server
    HostName example.remote.host
    User ubuntu
    IdentityFile ~/.ssh/id_ed25519
```

Verify the host's fingerprint and authenticate once with normal SSH before
using the runner. SSH batch mode disables interactive credential prompts and
retains user-configured host-key checking. Give the worker its own access to a
private experiment repository using a read-only deploy key, agent configuration,
or Git credential helper. Private keys, passwords and auth tokens belong in
the platform's credential mechanisms. Hugging Face authentication belongs with
the workload's own login or secret injection. The runner only configures the
Hub cache directory by default. The same remote user must own the run and its
cache directories.

Setup commands and programs run with the SSH user's privileges. Only configure
trusted worktrees, dependency sources and explicit shell commands. Configured
credentials and recognizable tokens are rejected, and log capture redacts
common token formats and recognized secret environment values. Arbitrary code
can disclose secrets through files, encodings or unrecognized formats, so give
the worker only the credentials it needs. Artifact traversal excludes symlinks,
Git internals, common credential names, and virtual environments. Keep external
keys, datasets and checkpoints out of the run artifact directory.

`rex preflight --host gpu-server` checks hardware without preparing a run.
For framework-specific checks, use `rex setup` followed by
`rex preflight --run-id <id>`, or use `rex start`, which performs both steps.
A successful check does not reserve capacity. Select GPU visibility through
project configuration or the scheduler and treat device selection and dtype
as workload decisions.

For the [GPU examples](../examples/), use an appropriate CUDA 12 NVIDIA driver
and wheel architecture. Those examples pin direct framework versions and
demonstrate isolated setup. Scientific runs should pin the full resolved
dependency graph through their own lockfiles.
[PyTorch CUDA wheels](https://pytorch.org/get-started/previous-versions/).
[JAX CUDA wheels](https://docs.jax.dev/en/latest/installation.html#nvidia-gpu).
