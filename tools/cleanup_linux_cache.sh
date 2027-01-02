#!/usr/bin/env bash
set -euo pipefail

# This script owns only the prior phase-0 tree and dedicated setup/stage caches.
# clean-local.sh owns the regular .cache/{pip,uv,tmp,xdg,pycache,logs} paths.
CONFIRM=0
FAILED=0
if [[ $# -gt 1 ]]; then
  echo "Usage: $0 [--dry-run|--confirm]" >&2
  exit 2
fi
case "${1:-}" in
  ""|--dry-run) ;;
  --confirm) CONFIRM=1 ;;
  -h|--help) echo "Usage: $0 [--dry-run|--confirm]"; exit 0 ;;
  *) echo "Unknown option: $1" >&2; exit 2 ;;
esac

refused() {
  printf 'REFUSED: %s\n' "$*" >&2
  FAILED=1
}

require_safe_cache_path() {
  # Walk from / so no check traverses an unchecked ancestor. Check before
  # resolving the path, which could hide a symlink in the invocation path.
  local rest="${1#/}/" prefix= part
  while [[ -n "$rest" ]]; do
    part=${rest%%/*}
    rest=${rest#*/}
    case "$part" in
      ''|.) continue ;;
      ..) prefix=${prefix%/*}; continue ;;
    esac
    prefix="$prefix/$part"
    if [[ -L "$prefix" ]]; then
      refused "symlink in .cache path: $prefix"
      return 1
    fi
  done
  if [[ -e "$prefix" && ! -d "$prefix" ]]; then
    refused ".cache is not a directory: $prefix"
    return 1
  fi
}

script_path=${BASH_SOURCE[0]}
[[ "$script_path" == /* ]] || script_path="$PWD/$script_path"
project_dir="${script_path%/*}/.."
require_safe_cache_path "$project_dir/.cache" || exit 1
cd -P -- "$project_dir"
ROOT=$PWD
CACHE="$ROOT/.cache"

project_path_is_safe() {
  local path=$1 resolved
  if [[ -L "$path" ]]; then
    refused "symlink target is never removed: $path"
    return 1
  fi
  resolved=$(realpath -e -- "$path" 2>/dev/null) || {
    refused "path cannot be resolved: $path"
    return 1
  }
  case "$resolved" in
    "$ROOT"/*) return 0 ;;
    *) refused "path resolves outside the project: $path -> $resolved"; return 1 ;;
  esac
}

phase0_is_ours_and_empty() {
  local path=$1 suite sub count
  [[ -d "$path" && ! -L "$path" ]] || return 1
  [[ -z "$(find -P "$path" -type f -print -quit)" ]] || return 1
  [[ -z "$(find -P "$path" -type l -print -quit)" ]] || return 1
  for suite in voice chat bgm updater; do
    [[ -d "$path/$suite" && ! -L "$path/$suite" ]] || return 1
    for sub in home tmp xdg-cache xdg-config xdg-data pip-cache; do
      [[ -d "$path/$suite/$sub" && ! -L "$path/$suite/$sub" ]] || return 1
    done
  done
  count=$(find -P "$path" -mindepth 1 -type d | wc -l)
  [[ "$count" -eq 28 ]]
}

owned_marker_matches() {
  local path=$1 marker=$2 expected=$3 marker_path
  [[ -d "$path" && ! -L "$path" ]] || return 1
  marker_path="$path/$marker"
  [[ -f "$marker_path" && ! -L "$marker_path" ]] || return 1
  [[ "$(cat -- "$marker_path")" == "$expected" ]]
}

TARGETS=(
  "$CACHE/phase0-baseline-20261231-rLFZvF"
  "$CACHE/kondream-linux-setup"
  "$CACHE/kondream-linux-stage1"
  "$CACHE/kondream-linux-stage2"
  "$CACHE/kondream-linux-stage3"
)

for path in "${TARGETS[@]}"; do
  rel=${path#"$ROOT"/}
  if [[ ! -e "$path" && ! -L "$path" ]]; then
    printf 'SKIP absent: %s\n' "$rel"
    continue
  fi
  if ! project_path_is_safe "$path"; then
    continue
  fi

  expected=""
  case "$rel" in
    .cache/phase0-baseline-20261231-rLFZvF)
      if ! phase0_is_ours_and_empty "$path"; then
        refused "phase-0 cache is not the expected empty layout; kept: $rel"
        continue
      fi
      ;;
    .cache/kondream-linux-setup)
      expected='OpenCode-owned KonDream Linux setup cache'
      ;;
    .cache/kondream-linux-stage1)
      expected='OpenCode-owned KonDream stage1 cache'
      ;;
    .cache/kondream-linux-stage2)
      expected='OpenCode-owned KonDream stage2 cache'
      ;;
    .cache/kondream-linux-stage3)
      expected='OpenCode-owned KonDream stage3 cache'
      ;;
    *)
      refused "target is not allowlisted: $rel"
      continue
      ;;
  esac

  if [[ -n "$expected" ]] && ! owned_marker_matches "$path" .kondream-cleanup-allow "$expected"; then
    refused "missing or mismatched ownership marker; kept: $rel"
    continue
  fi

  if (( CONFIRM )); then
    if [[ -L "$path" ]]; then
      refused "target became a symlink before removal; kept: $rel"
      continue
    fi
    rm -rf -- "$path"
    printf 'REMOVED: %s\n' "$rel"
  else
    printf 'DRY-RUN would remove: %s\n' "$rel"
  fi
done

if (( ! CONFIRM )); then
  echo 'Dry run only. Pass --confirm to remove only validated, project-local targets.'
fi
if (( FAILED )); then
  exit 1
fi
