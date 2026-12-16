"""Deterministic CPU, PyTorch CUDA and JAX CUDA smoke workloads."""

import json
import sys
from pathlib import Path

backend, destination = sys.argv[1:]
if backend == "cpu":
    result = sum(value**2 for value in range(100))
elif backend == "pytorch":
    import torch

    values = torch.arange(100, device="cuda", dtype=torch.int64)
    result = int(values.square().sum().item())
elif backend == "jax":
    import jax
    from jax import numpy as jnp

    gpu = jax.devices("gpu")[0]
    values = jax.device_put(jnp.arange(100, dtype=jnp.int32), gpu)
    result = int(jnp.sum(values**2).block_until_ready())
else:
    raise ValueError(f"Unknown backend {backend}")
if result != 328350:
    raise RuntimeError(f"Unexpected fixture result {result}")
record = json.dumps({"backend": backend, "sum_of_squares": result}) + "\n"
(Path(destination) / "result.json").write_text(record)
print(record, end="", flush=True)
