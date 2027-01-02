#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
CACHE="$ROOT/.cache"
PYTHON="$ROOT/.petservice/bin/python"
PORT=8876

usage() {
  echo "Usage: $0 [--port PORT]"
}

while (($#)); do
  case "$1" in
    --port)
      if (($# < 2)); then echo "--port requires a port number" >&2; exit 2; fi
      PORT="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      usage >&2
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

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

if [[ ! "$PORT" =~ ^[1-9][0-9]{0,4}$ ]] || ((PORT > 65535)); then
  echo "Port must be an integer from 1 to 65535" >&2
  exit 2
fi
if [[ ! -x "$PYTHON" ]]; then
  echo "Missing project Python environment: $PYTHON" >&2
  exit 1
fi

export HOME="$CACHE/home"
export TMPDIR="$CACHE/tmp"
export XDG_CACHE_HOME="$CACHE/xdg"
export PIP_CACHE_DIR="$CACHE/pip"
export UV_CACHE_DIR="$CACHE/uv"
export PYTHONPYCACHEPREFIX="$CACHE/pycache"
export PYTHONPATH="$ROOT"

if "$PYTHON" -u -m pet_voice.server --stop --port "$PORT" >>"$CACHE/logs/control.log" 2>&1; then
  echo "KonDream stop request sent to port $PORT."
else
  echo "Could not stop KonDream; see $CACHE/logs/control.log." >&2
  tail -n 80 "$CACHE/logs/control.log" >&2 || true
  exit 1
fi
