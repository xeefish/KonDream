#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
CACHE="$ROOT/.cache"
PYTHON="$ROOT/.petservice/bin/python"
PORT=8876
OPEN_FLAG=--no-open

usage() {
  echo "Usage: $0 [--port PORT] [--open|--no-open]"
}

while (($#)); do
  case "$1" in
    --port)
      if (($# < 2)); then echo "--port requires a port number" >&2; exit 2; fi
      PORT="$2"
      shift 2
      ;;
    --open)
      OPEN_FLAG=--open
      shift
      ;;
    --no-open)
      OPEN_FLAG=--no-open
      shift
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
  echo "See the Linux setup instructions in README.md." >&2
  exit 1
fi

export HOME="$CACHE/home"
export TMPDIR="$CACHE/tmp"
export XDG_CACHE_HOME="$CACHE/xdg"
export PIP_CACHE_DIR="$CACHE/pip"
export UV_CACHE_DIR="$CACHE/uv"
export PYTHONPYCACHEPREFIX="$CACHE/pycache"
export PYTHONPATH="$ROOT"

LOG="$CACHE/logs/server.log"
nohup "$PYTHON" -u -m pet_voice.server --chat --no-voice --port "$PORT" "$OPEN_FLAG" \
  >>"$LOG" 2>&1 </dev/null &
PID=$!
URL="http://127.0.0.1:$PORT/"

for _ in {1..80}; do
  if "$PYTHON" -c 'import json,sys,urllib.request; d=json.load(urllib.request.urlopen(sys.argv[1], timeout=0.25)); sys.exit(0 if d.get("service")=="pet-voice-v1" and d.get("voice_enabled") is False else 1)' "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then
    echo "KonDream browser mode is ready at $URL"
    echo "Server output: $LOG"
    exit 0
  fi
  if ! kill -0 "$PID" 2>/dev/null; then
    echo "KonDream failed to start; recent log output follows:" >&2
    tail -n 80 "$LOG" >&2 || true
    exit 1
  fi
  sleep 0.1
done

echo "KonDream is still starting. Open $URL after startup; see $LOG for details."
