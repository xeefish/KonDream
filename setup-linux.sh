#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
CACHE="$ROOT/.cache"
VENV="$ROOT/.petservice"
OWNER="$CACHE/.kondream-linux-venv-owner"
MARKER="$VENV/.kondream-linux-env"
PYTHON_BIN="${PYTHON_BIN:-python3.12}"

usage() {
  echo "Usage: $0"
}
case "${1:-}" in
  "") ;;
  -h|--help) usage; exit 0 ;;
  *) usage >&2; echo "Unknown option: $1" >&2; exit 2 ;;
esac
if [[ $# -gt 1 ]]; then
  usage >&2
  exit 2
fi

refuse_path() {
  echo "Refusing unsafe project path: $1" >&2
  exit 1
}

ensure_project_dir() {
  local path=$1 label=$2 resolved
  if [[ -L "$path" ]]; then
    echo "Refusing $label symlink: $path" >&2
    exit 1
  fi
  if [[ -e "$path" && ! -d "$path" ]]; then
    echo "Refusing $label non-directory: $path" >&2
    exit 1
  fi
  resolved=$(realpath -m -- "$path") || refuse_path "$path"
  case "$resolved" in
    "$ROOT"/*) ;;
    *) refuse_path "$path -> $resolved" ;;
  esac
  mkdir -p -- "$path"
  [[ ! -L "$path" ]] || { echo "Refusing $label symlink after creation: $path" >&2; exit 1; }
}

ensure_project_dir "$CACHE" ".cache"
for name in home tmp xdg pip uv pycache logs; do
  ensure_project_dir "$CACHE/$name" ".cache/$name"
done

if [[ -e "$VENV" || -L "$VENV" ]]; then
  echo "Refusing to initialize an existing .petservice; its ownership must be verified first: $VENV" >&2
  echo "If this environment is yours, inspect it and remove it explicitly before rerunning setup-linux.sh." >&2
  exit 1
fi
if [[ -L "$OWNER" ]]; then
  echo "Refusing a symlinked venv ownership record: $OWNER" >&2
  exit 1
fi
if [[ -e "$OWNER" ]]; then
  echo "Refusing to overwrite an existing venv ownership record: $OWNER" >&2
  echo "Remove it only after confirming that no project venv is using it." >&2
  exit 1
fi

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "Python 3.12 is required; executable not found: $PYTHON_BIN" >&2
  exit 1
fi
python_version=$("$PYTHON_BIN" -c 'import sys; print("%d.%d" % sys.version_info[:2])') || {
  echo "Could not determine Python version from: $PYTHON_BIN" >&2
  exit 1
}
if [[ "$python_version" != "3.12" ]]; then
  echo "Python 3.12 is required; $PYTHON_BIN reports $python_version" >&2
  exit 1
fi
"$PYTHON_BIN" -m venv "$VENV"
if [[ ! -d "$VENV" || -L "$VENV" || ! -f "$VENV/pyvenv.cfg" || ! -e "$VENV/bin/python" || ! -x "$VENV/bin/python" ]]; then
  echo "Python created an incomplete project venv; ownership was not recorded: $VENV" >&2
  exit 1
fi

umask 077
nonce=$(od -An -N16 -tx1 /dev/urandom | tr -d '[:space:]')
if [[ ! "$nonce" =~ ^[0-9a-f]{32}$ ]]; then
  echo "Could not generate a venv ownership nonce." >&2
  exit 1
fi
marker_tmp="$MARKER.tmp.$$"
owner_tmp="$OWNER.tmp.$$"
cleanup_temps() {
  rm -f -- "$marker_tmp" "$owner_tmp"
}
trap cleanup_temps EXIT

printf '%s\n' \
  'KonDream Linux venv ownership v1' \
  "project=$ROOT" \
  "nonce=$nonce" > "$marker_tmp"
printf '%s\n' \
  'KonDream Linux venv owner v1' \
  "project=$ROOT" \
  "nonce=$nonce" > "$owner_tmp"

if [[ -e "$MARKER" || -L "$MARKER" || -e "$OWNER" || -L "$OWNER" ]]; then
  echo "Ownership metadata appeared during setup; leaving the new venv unmarked." >&2
  exit 1
fi
mv -- "$marker_tmp" "$MARKER"
mv -- "$owner_tmp" "$OWNER"
trap - EXIT

printf '%s\n' \
  "Created project-local Python 3.12 environment: $VENV" \
  "Wrote a project-path and random-nonce ownership marker only for this new venv." \
  "Install dependencies with: $VENV/bin/python -m pip install --cache-dir $CACHE/pip -r $ROOT/requirements-linux.txt"