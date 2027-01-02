#!/usr/bin/env bash
set -euo pipefail

CONFIRM=0
FAILED=0

usage() {
  echo "Usage: $0 [--dry-run|--confirm]"
}
case "${1:-}" in
  ""|--dry-run) ;;
  --confirm) CONFIRM=1 ;;
  -h|--help) usage; exit 0 ;;
  *) usage >&2; exit 2 ;;
esac
if [[ $# -gt 1 ]]; then
  usage >&2
  exit 2
fi

refused() {
  echo "REFUSED: $*" >&2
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
project_dir="${script_path%/*}/."
require_safe_cache_path "$project_dir/.cache" || exit 1
cd -P -- "$project_dir"
ROOT=$PWD
CACHE="$ROOT/.cache"

ensure_project_path() {
  local path=$1 label=$2 resolved
  if [[ -L "$path" ]]; then
    refused "$label is a symlink: $path"
    return 1
  fi
  if [[ -e "$path" && ! -d "$path" ]]; then
    refused "$label is not a directory: $path"
    return 1
  fi
  if [[ ! -e "$path" ]]; then
    return 0
  fi
  resolved=$(realpath -e -- "$path" 2>/dev/null) || {
    refused "$label cannot be resolved: $path"
    return 1
  }
  case "$resolved" in
    "$ROOT"/*) return 0 ;;
    *) refused "$label resolves outside the project: $path -> $resolved"; return 1 ;;
  esac
}

for name in pip uv tmp xdg pycache logs; do
  target="$CACHE/$name"
  if [[ ! -e "$target" && ! -L "$target" ]]; then
    echo "SKIP absent: ${target#"$ROOT"/}"
    continue
  fi
  if ! ensure_project_path "$target" ".cache/$name"; then
    continue
  fi
  if (( CONFIRM )); then
    find -P "$target" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +
    echo "REMOVED contents: ${target#"$ROOT"/}"
  else
    echo "DRY-RUN would remove contents: ${target#"$ROOT"/}"
  fi
done

marker_nonce=""
owner_nonce=""
marker_reason=""
read_ownership_marker() {
  local file=$1 header=$2 output_name=$3 lines nonce
  if [[ -L "$file" || ! -f "$file" ]]; then
    marker_reason="missing or symlinked marker: $file"
    return 1
  fi
  mapfile -t lines < "$file" || {
    marker_reason="cannot read marker: $file"
    return 1
  }
  if [[ ${#lines[@]} -ne 3 || "${lines[0]}" != "$header" || "${lines[1]}" != "project=$ROOT" ]]; then
    marker_reason="marker header or project path mismatch: $file"
    return 1
  fi
  if [[ "${lines[2]}" != nonce=* ]]; then
    marker_reason="marker nonce is missing: $file"
    return 1
  fi
  nonce=${lines[2]#nonce=}
  if [[ ! "$nonce" =~ ^[0-9a-f]{32}$ ]]; then
    marker_reason="marker nonce is invalid: $file"
    return 1
  fi
  printf -v "$output_name" '%s' "$nonce"
  return 0
}

validate_venv() {
  local venv=$1 resolved python_real owner="$CACHE/.kondream-linux-venv-owner"
  marker_nonce=""
  owner_nonce=""
  marker_reason=""
  if [[ -L "$venv" ]]; then
    marker_reason=".petservice is a symlink"
    return 1
  fi
  if [[ ! -d "$venv" ]]; then
    marker_reason=".petservice is not a directory"
    return 1
  fi
  resolved=$(realpath -e -- "$venv" 2>/dev/null) || {
    marker_reason=".petservice cannot be resolved"
    return 1
  }
  if [[ "$resolved" != "$ROOT/.petservice" ]]; then
    marker_reason=".petservice resolves to an unexpected path: $resolved"
    return 1
  fi
  if [[ -L "$venv/pyvenv.cfg" || ! -f "$venv/pyvenv.cfg" ]]; then
    marker_reason="pyvenv.cfg is missing or symlinked"
    return 1
  fi
  if [[ ! -e "$venv/bin/python" || ! -x "$venv/bin/python" ]]; then
    marker_reason="bin/python is missing or not executable"
    return 1
  fi
  if [[ ! -f "$venv/bin/python" && ! -L "$venv/bin/python" ]]; then
    marker_reason="bin/python is neither a file nor a symlink"
    return 1
  fi
  python_real=$(realpath -e -- "$venv/bin/python" 2>/dev/null) || {
    marker_reason="bin/python cannot be resolved"
    return 1
  }
  if [[ ! -f "$python_real" || ! -x "$python_real" ]]; then
    marker_reason="resolved bin/python is not an executable file"
    return 1
  fi
  if ! read_ownership_marker "$venv/.kondream-linux-env" 'KonDream Linux venv ownership v1' marker_nonce; then
    return 1
  fi
  if ! read_ownership_marker "$owner" 'KonDream Linux venv owner v1' owner_nonce; then
    return 1
  fi
  if [[ "$marker_nonce" != "$owner_nonce" ]]; then
    marker_reason="venv and project ownership nonces do not match"
    return 1
  fi
  return 0
}

venv="$ROOT/.petservice"
if [[ ! -e "$venv" && ! -L "$venv" ]]; then
  echo "SKIP absent: .petservice"
elif validate_venv "$venv"; then
  owner="$CACHE/.kondream-linux-venv-owner"
  if (( CONFIRM )); then
    rm -rf -- "$venv"
    if [[ -e "$venv" || -L "$venv" ]]; then
      refused ".petservice could not be removed"
    else
      rm -f -- "$owner"
      if [[ -e "$owner" || -L "$owner" ]]; then
        refused "venv ownership record could not be removed: $owner"
      else
        echo "REMOVED: .petservice and its ownership record"
      fi
    fi
  else
    echo "DRY-RUN would remove: .petservice and its ownership record"
  fi
else
  refused ".petservice was kept because ownership could not be proven: $marker_reason"
fi

if (( FAILED )); then
  if (( ! CONFIRM )); then
    echo "No files were removed. Fix or inspect refused paths, then pass --confirm." >&2
  fi
  exit 1
fi
if (( ! CONFIRM )); then
  echo "Dry run only. Pass --confirm to remove the listed, validated project-local data."
fi
