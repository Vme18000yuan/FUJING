#!/usr/bin/env bash
set -euo pipefail
repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"
./scripts/build-go.sh
./scripts/go-tool.sh test -tags nomsgpack ./...
npm --prefix web run build
uv run --no-project --with maxminddb --with 'psycopg[binary]' python -m unittest discover -s web -p 'test_*.py' -v
