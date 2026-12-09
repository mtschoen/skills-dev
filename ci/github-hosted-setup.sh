#!/usr/bin/env bash
# Install the CI tools that the fleet runner image bakes in but GitHub-hosted
# runners lack, at the repository pins, so the workflow's "require the baked
# tool" checks pass unchanged. Every workflow step that calls this carries
# `if: github.server_url == 'https://github.com'`, so the fleet Gitea runners
# never run it and keep using their baked tools.
#
# Usage: ci/github-hosted-setup.sh TOOL... where each TOOL is uv or ruff.
# ruff needs uv, so it installs uv first when asked for ruff.
set -euo pipefail

# The uv the fleet image carries; the installer script is versioned per release.
uv_version=0.13.12
: "${GITHUB_PATH:?}"

script_directory="$(dirname "${BASH_SOURCE[0]}")"

install_uv() {
  # Reinstall on a version mismatch so a runner-preinstalled uv cannot silently
  # replace the pin.
  if command -v uv > /dev/null 2>&1 && [[ "$(uv --version)" == "uv ${uv_version} "* ]]; then
    return 0
  fi
  # UV_NO_MODIFY_PATH stops the installer editing shell profiles; PATH is
  # handled below through GITHUB_PATH instead.
  curl --proto '=https' --tlsv1.2 --retry 3 -LsSf "https://astral.sh/uv/${uv_version}/install.sh" \
    | UV_NO_MODIFY_PATH=1 sh
  # The installer drops uv into ~/.local/bin; later steps need it on PATH.
  printf '%s\n' "$HOME/.local/bin" >> "$GITHUB_PATH"
  export PATH="$HOME/.local/bin:$PATH"
}

install_ruff() {
  install_uv
  uv tool install "ruff==$(< "$script_directory/ruff-version")"
  # Put uv's tool bin dir on PATH even when uv was preinstalled elsewhere, so
  # the freshly installed ruff is found by later steps.
  local tool_bin
  tool_bin="$(uv tool dir --bin)"
  printf '%s\n' "$tool_bin" >> "$GITHUB_PATH"
  export PATH="$tool_bin:$PATH"
}

if [[ $# -eq 0 ]]; then
  printf 'usage: %s TOOL...\n' "$0" >&2
  exit 2
fi
for tool in "$@"; do
  case "$tool" in
    uv) install_uv ;;
    ruff) install_ruff ;;
    *)
      printf 'unknown tool: %s\n' "$tool" >&2
      exit 2
      ;;
  esac
done
