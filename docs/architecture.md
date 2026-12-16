# Architecture

`rex` resolves the workload's branch or annotated tag on the controller.
A full SHA may refer to a commit other than an advertised tip. The worker
checks that Git can fetch that object and that it is a commit before checkout.
The worker uses an isolated detached checkout and verifies the exact commit
and working tree before setup and execution. Optional `--source` additionally
checks the local working tree and compares the requested named reference to
the remote. Both Git endpoints use their existing authentication. The runner
never publishes changes from a workload.

The controller serializes a small, standard-library worker into a content-hashed
zipapp and sends it over the system SSH client. The worker stores a copy with a
launched run, and tmux starts that copy independently of the controller. A local
backend invokes the same worker using a detached process. It exposes the same
logs and stop handling and has no tmux session to attach to.

The remote root contains `cache/` and `runs/<run-id>/`. A run contains its
checkout, separate workload environment when used, `manifest.json`,
`preflight.json`, `status.json`, setup and workload stdout/stderr, and
`artifacts/`. Controller registry records under `$XDG_STATE_HOME/rex` or
`~/.local/state/rex` let later commands locate their run without a configuration
file. `REX_STATE_DIR` can override the controller registry path.

Jobs move through created, preparing, ready, launching, and running to
completed, failed, or interrupted. A vanished supervisor is interrupted with an
unknown process exit status. SSH connection failures report unknown/unreachable
on the controller and leave worker state alone. A stop request is forwarded by
the run's own supervisor only to its workload process group. Logs and partial
files survive interruptions. To repeat, choose a new run ID.

`manifest.json` and `status.json` use schema version 1. The manifest includes
the runner package version and Git revision when present in installation
metadata, a SHA-256 of the worker payload, project identity, requested reference,
resolved commit, configuration hash, environment, hardware, original and
resolved commands, UTC times, exit status, and artifact hashes. Direct local
editable installs without Git provenance still carry the worker content hash.
Project provenance is opaque to the runner. Machine-readable `list`, `status`,
`inspect`, and `preflight` results can be consumed without a web service. Future
explorer clients can use the manifest's repository, reference and commit to link
a run to its scientific branch.

A pull captures a snapshot into the run's separate remote snapshot directory.
It skips files that change during capture, labels in-progress or incomplete
snapshots accordingly, and serves only selected regular files and run metadata.
Rsync transfers into temporary local storage. The client verifies inventory,
byte counts, and SHA-256 before placing a new snapshot under
`.rex/runs/<run-id>/<snapshot-id>/`. The published project result tree stays
separate. Snapshot directories and caches remain until the owner removes them.
