# Release validation

Run these from a checkout with Python 3.11+, uv, Git and rsync:

```bash
uv sync --locked
uv run --locked rex doctor
uv run --locked python -B -m unittest discover -s tests -v
uv build
```

The disposable Linux acceptance test additionally requires a local Docker
daemon and OpenSSH on the controller. The test creates a host key and
short-lived client key, binds SSH to loopback, and removes the test container
at the end.

```bash
docker build -f tests/Dockerfile.integration -t rex-integration:debian12 tests
uv run --locked python -B tests/integration_ssh.py
```

The Debian fixture exercises real SSH, Git, tmux and rsync. It resolves an
annotated tag, runs setup and project preflight, collects both log streams
after the launch connection closes, and checks successful and nonzero exits.
It also rejects a duplicate run ID, pulls a live partial snapshot, interrupts
the selected process group, and verifies artifact SHA-256 hashes. Automated
fixtures cover malformed configuration and overrides, dirty source and
unpushed commits, connection failures, missing NVIDIA utilities, simulated
single and multiple GPU resource checks, stale state, path traversal, and
corrupted downloads.

CUDA was not exercised on physical hardware. The PyTorch and JAX examples are
provided for an authorized GPU worker. No historical compression experiment
or paid cloud resource is needed for validation.
