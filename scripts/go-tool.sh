#!/usr/bin/env bash
set -euo pipefail
if [[ -n "${FUJING_GO:-}" ]]; then exec "$FUJING_GO" "$@"; fi
if command -v go >/dev/null; then exec go "$@"; fi
# Also accept toolchains already installed by Go's toolchain manager.
cache="${GOMODCACHE:-${GOPATH:-$HOME/go}/pkg/mod}"
mapfile -t tools < <(compgen -G "$cache/golang.org/toolchain@v0.0.1-go*.linux-$(uname -m | sed -e 's/x86_64/amd64/' -e 's/aarch64/arm64/')/bin/go" | sort -Vr)
if (( ${#tools[@]} )); then exec "${tools[0]}" "$@"; fi
echo "需要 Go 1.24+；请安装 Go 或设置 FUJING_GO。" >&2
exit 1
