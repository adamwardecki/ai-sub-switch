#!/usr/bin/env bash
set -euo pipefail
python -m venv .tools
.tools/bin/pip install -q uv==0.11.7
.tools/bin/uv sync --locked
