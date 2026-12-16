# Proposed compression repository integration

The experiment explorer discovers `experiments/<id>` branches and reads
`experiment.json` there. Keep that convention and preserve each experiment's
parent commit pins. A runner manifest can link back using its repository,
requested branch, and resolved commit. The explorer can consume the CLI's
JSON to show run status, inspect hardware and provenance, and invoke stream or
pull when requested.

Historical branches can be executed as pinned targets without any dependency
on `rex`. After review, keep a config in a separate controller directory.
For Experiment 02's archived CPU protocol, prepare the original environment
from the experiment journal on the worker and set the verified corpus and model
paths. The example below preserves the original entry point and points its
outputs at the isolated artifact directory. Replace the machine-specific paths
before use. No historical run is part of the runner acceptance tests.

```toml
schema_version = 1

[project]
name = "compression-exp02"
repository = "git@github.com:novastar53/llm-lossless-compression-experiments.git"
ref = "b56be2f9763bec0b4390367a2534dc39aec28b2d"

[environment]
inspect = [["/remote/exp02-env/bin/python", "-c", "import torch; print(torch.__version__)"]]

[run]
command = [
  "/remote/exp02-env/bin/python", "-B", "run_experiment.py",
  "--archive", "/remote/data/gutenberg.zip",
  "--checkpoint-dir", "/remote/cache/verified-pythia-14m",
  "--output-dir", "@artifacts",
]
```

For future GPU experiments, have the workload pin CUDA or CPU dependencies
and expose device, precision, checkpoint and dataset options in its own CLI.
Configure the runner's resource and preflight checks accordingly. Have the
workload write model and dataset hashes, precision, batch size and seeds to
`REX_PROVENANCE`. It retains responsibility for tokenizer round trips and
arithmetic decoder parity. The standalone runner has no compression-specific
scoring logic. A project can optionally add `rex` as a locked development
dependency after review.
