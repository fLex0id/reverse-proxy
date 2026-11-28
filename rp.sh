#!/usr/bin/env bash
# Source entry point for the release selected in main.
set -uo pipefail

main() (
  local raw=https://raw.githubusercontent.com/fLex0id/reverse-proxy/main
  local releases=https://github.com/fLex0id/reverse-proxy/releases/download
  local version installer
  version=$(curl -fsSL --retry 3 --connect-timeout 10 --max-time 30 "$raw/src/main/VERSION") || {
    printf >&2 '%s\n' 'rp: не удалось прочитать версию main.'
    return 1
  }
  [[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+[-+a-zA-Z0-9.]*$ ]] || {
    printf >&2 '%s\n' 'rp: версия main имеет неверный формат.'
    return 1
  }
  installer=$(mktemp "${TMPDIR:-/tmp}/rp-release.XXXXXXXX") || return 1
  trap 'rm -f -- "$installer"' EXIT
  curl -fsSL --retry 3 --connect-timeout 10 --max-time 90 -o "$installer" "$releases/v$version/rp.sh" &&
    [[ -s $installer ]] && bash "$installer" "$@"
)

main "$@"
