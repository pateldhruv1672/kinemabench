#!/usr/bin/env bash
# Build the web console and install the package into the active environment.
set -euo pipefail
cd "$(dirname "$0")/.."
(cd web && npm ci && npm run build)
pip install .
