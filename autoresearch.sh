#!/usr/bin/env bash
# Simulated week of the six-seat example team (examples/product-team) against a deterministic,
# evidence-sensitive mock model. Primary metric: cost_usd (lower is better).
# Exits non-zero if quality < 1 or any irreversible action ran without human approval.
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONHASHSEED=0 PYTHONDONTWRITEBYTECODE=1 PYTHONIOENCODING=utf-8
python bench/run_bench.py
