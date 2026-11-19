"""DEV-ONLY package.

Everything under ``dev_only/`` is for development and testing only:
stub adapters, SAMPLE data and fixtures labelled ``SAMPLE-D3-v1``.

This package is:
* excluded from the installable distribution (pyproject.toml),
* excluded from the production Docker image (Dockerfile / .dockerignore),
* never imported statically by ``app/`` (enforced by tests),
* rejected at startup if importable in production (app/safeguards.py).
"""

DEV_ONLY = True
SAMPLE_DATASET = "SAMPLE-D3-v1"
