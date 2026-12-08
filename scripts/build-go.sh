#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
mkdir -p .fujing/bin
for service in fujing-edge fujing-api fujing-sync; do
  ./scripts/go-tool.sh build -tags nomsgpack -trimpath -o ".fujing/bin/$service.tmp" "./cmd/$service"
  mv -- ".fujing/bin/$service.tmp" ".fujing/bin/$service"
done
