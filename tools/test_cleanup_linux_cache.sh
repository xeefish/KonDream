#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
CACHE="$ROOT/.cache"
if [[ -L "$CACHE" || ( -e "$CACHE" && ! -d "$CACHE" ) ]]; then
  echo "Refusing fixture tests with an unsafe project .cache: $CACHE" >&2
  exit 1
fi
mkdir -p -- "$CACHE"
FIXTURE="$CACHE/.cleanup-fixture-$BASHPID-$RANDOM"
if [[ -e "$FIXTURE" || -L "$FIXTURE" ]]; then
  echo "Fixture path unexpectedly exists: $FIXTURE" >&2
  exit 1
fi
mkdir -- "$FIXTURE"
cleanup() {
  if [[ -d "$FIXTURE" && ! -L "$FIXTURE" ]]; then
    rm -rf -- "$FIXTURE"
  fi
}
trap cleanup EXIT

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

expect_failure() {
  local output rc
  set +e
  output=$("$@" 2>&1)
  rc=$?
  set -e
  (( rc != 0 )) || fail "expected failure: $*"
  printf '%s\n' "$output" | grep -Eq 'REFUSED|Refusing' || fail "failure did not report a refusal: $output"
}

expect_cache_symlink_refusal() {
  local output
  if output=$("$@" 2>&1); then
    fail "expected a .cache path refusal: $*"
  fi
  if [[ "$output" != 'REFUSED: symlink in .cache path: '* || "$output" == *$'\n'* ]]; then
    fail "expected only a .cache symlink refusal, got: $output"
  fi
}

new_cleanup_case() {
  local case_root=$1
  mkdir -p -- "$case_root/tools" "$case_root/.cache"
  cp -- "$ROOT/tools/cleanup_linux_cache.sh" "$case_root/tools/cleanup_linux_cache.sh"
  chmod +x "$case_root/tools/cleanup_linux_cache.sh"
}

# Missing stage marker must block deletion.
case_root="$FIXTURE/missing-stage-marker"
new_cleanup_case "$case_root"
mkdir -p -- "$case_root/.cache/kondream-linux-stage1"
printf '%s\n' keep > "$case_root/.cache/kondream-linux-stage1/payload"
expect_failure "$case_root/tools/cleanup_linux_cache.sh" --confirm
[[ -f "$case_root/.cache/kondream-linux-stage1/payload" ]] || fail 'unmarked stage was deleted'

# A wrong stage marker must also block deletion.
case_root="$FIXTURE/wrong-stage-marker"
new_cleanup_case "$case_root"
mkdir -p -- "$case_root/.cache/kondream-linux-stage2"
printf '%s\n' wrong > "$case_root/.cache/kondream-linux-stage2/.kondream-cleanup-allow"
printf '%s\n' keep > "$case_root/.cache/kondream-linux-stage2/payload"
expect_failure "$case_root/tools/cleanup_linux_cache.sh" --confirm
[[ -f "$case_root/.cache/kondream-linux-stage2/payload" ]] || fail 'wrong-marker stage was deleted'

# A stage symlink is refused even when its target is outside the cleanup root.
case_root="$FIXTURE/symlink-stage"
new_cleanup_case "$case_root"
outside="$FIXTURE/outside-stage"
mkdir -p -- "$outside"
printf '%s\n' keep > "$outside/payload"
ln -s -- "$outside" "$case_root/.cache/kondream-linux-stage3"
expect_failure "$case_root/tools/cleanup_linux_cache.sh" --confirm
[[ -L "$case_root/.cache/kondream-linux-stage3" ]] || fail 'stage symlink was removed'
[[ -f "$outside/payload" ]] || fail 'symlink target was modified'

# A valid marker is only removed after an explicit --confirm.
case_root="$FIXTURE/valid-stage"
new_cleanup_case "$case_root"
mkdir -p -- "$case_root/.cache/kondream-linux-stage1"
printf '%s\n' 'OpenCode-owned KonDream stage1 cache' > "$case_root/.cache/kondream-linux-stage1/.kondream-cleanup-allow"
printf '%s\n' remove > "$case_root/.cache/kondream-linux-stage1/payload"
"$case_root/tools/cleanup_linux_cache.sh" --dry-run >/dev/null
[[ -f "$case_root/.cache/kondream-linux-stage1/payload" ]] || fail 'dry-run removed valid stage'
"$case_root/tools/cleanup_linux_cache.sh" --confirm >/dev/null
[[ ! -e "$case_root/.cache/kondream-linux-stage1" ]] || fail 'valid stage was not removed with --confirm'

write_venv() {
  local case_root=$1 marker_nonce=${2:-} owner_nonce=${3:-}
  mkdir -p -- "$case_root/.cache" "$case_root/.petservice/bin"
  printf '%s\n' 'home = /usr/bin' > "$case_root/.petservice/pyvenv.cfg"
  printf '%s\n' '#!/bin/sh' > "$case_root/.petservice/bin/python"
  chmod +x "$case_root/.petservice/bin/python"
  if [[ -n "$marker_nonce" ]]; then
    printf '%s\n' \
      'KonDream Linux venv ownership v1' \
      "project=$case_root" \
      "nonce=$marker_nonce" > "$case_root/.petservice/.kondream-linux-env"
  fi
  if [[ -n "$owner_nonce" ]]; then
    printf '%s\n' \
      'KonDream Linux venv owner v1' \
      "project=$case_root" \
      "nonce=$owner_nonce" > "$case_root/.cache/.kondream-linux-venv-owner"
  fi
}

new_clean_case() {
  local case_root=$1
  cp -- "$ROOT/clean-local.sh" "$case_root/clean-local.sh"
  chmod +x "$case_root/clean-local.sh"
}

nonce_a=0123456789abcdef0123456789abcdef
nonce_b=fedcba9876543210fedcba9876543210

# A venv without a marker is preserved.
case_root="$FIXTURE/venv-no-marker"
new_cleanup_case "$case_root"
new_clean_case "$case_root"
write_venv "$case_root"
expect_failure "$case_root/clean-local.sh" --confirm
[[ -d "$case_root/.petservice" ]] || fail 'unmarked venv was deleted'

# A marker with a nonce different from the project ownership record is preserved.
case_root="$FIXTURE/venv-wrong-nonce"
new_cleanup_case "$case_root"
new_clean_case "$case_root"
write_venv "$case_root" "$nonce_a" "$nonce_b"
expect_failure "$case_root/clean-local.sh" --confirm
[[ -d "$case_root/.petservice" ]] || fail 'wrong-nonce venv was deleted'

# A venv symlink is preserved and never followed.
case_root="$FIXTURE/venv-symlink"
new_cleanup_case "$case_root"
new_clean_case "$case_root"
outside="$FIXTURE/outside-venv"
mkdir -p -- "$outside"
printf '%s\n' keep > "$outside/payload"
ln -s -- "$outside" "$case_root/.petservice"
expect_failure "$case_root/clean-local.sh" --confirm
[[ -L "$case_root/.petservice" ]] || fail 'venv symlink was removed'
[[ -f "$outside/payload" ]] || fail 'venv symlink target was modified'

# A complete marker, matching nonce record, pyvenv.cfg and executable bin/python is removable.
case_root="$FIXTURE/venv-valid"
new_cleanup_case "$case_root"
new_clean_case "$case_root"
write_venv "$case_root" "$nonce_a" "$nonce_a"
"$case_root/clean-local.sh" --dry-run >/dev/null
[[ -d "$case_root/.petservice" ]] || fail 'dry-run removed valid venv'
"$case_root/clean-local.sh" --confirm >/dev/null
[[ ! -e "$case_root/.petservice" ]] || fail 'valid venv was not removed with --confirm'
[[ ! -e "$case_root/.cache/.kondream-linux-venv-owner" ]] || fail 'valid venv owner record was not removed'

# Both cleanup scripts must refuse a linked .cache or ancestor before touching
# regular cache contents, a marked stage, or an owned venv.
for link_case in cache ancestor; do
  case_root="$FIXTURE/cache-path-$link_case/project"
  new_cleanup_case "$case_root"
  new_clean_case "$case_root"
  write_venv "$case_root" "$nonce_a" "$nonce_a"
  cache_target="$case_root/.cache"
  mkdir -- "$cache_target/pip" "$cache_target/kondream-linux-stage1"
  printf '%s\n' keep > "$cache_target/pip/payload"
  printf '%s\n' keep > "$cache_target/kondream-linux-stage1/payload"
  printf '%s\n' 'OpenCode-owned KonDream stage1 cache' > "$cache_target/kondream-linux-stage1/.kondream-cleanup-allow"

  invoke_root=$case_root
  if [[ "$link_case" == cache ]]; then
    link="$cache_target"
    cache_target="$case_root/other-cache"
    mv -- "$link" "$cache_target"
    ln -s -- "$cache_target" "$link"
  else
    link="$FIXTURE/cache-path-ancestor-link"
    ln -s -- "${case_root%/*}" "$link"
    invoke_root="$link/project"
  fi

  for cleanup_script in tools/cleanup_linux_cache.sh clean-local.sh; do
    expect_cache_symlink_refusal "$invoke_root/$cleanup_script" --dry-run
    expect_cache_symlink_refusal "$invoke_root/$cleanup_script" --confirm
    if [[ "$link_case" == ancestor ]]; then
      (
        cd -L -- "$invoke_root"
        expect_cache_symlink_refusal "./$cleanup_script" --confirm
      )
    fi
  done
  [[ -L "$link" ]] || fail "$link_case symlink was removed"
  [[ $(cat -- "$cache_target/pip/payload") == keep ]] || fail "$link_case symlink allowed regular cache cleanup"
  [[ $(cat -- "$cache_target/kondream-linux-stage1/payload") == keep ]] || fail "$link_case symlink allowed stage cleanup"
  [[ -f "$case_root/.petservice/pyvenv.cfg" && -f "$cache_target/.kondream-linux-venv-owner" ]] ||
    fail "$link_case symlink allowed venv cleanup"
done

# start.sh must refuse a .cache symlink before invoking the project interpreter.
case_root="$FIXTURE/start-cache-symlink"
outside="$FIXTURE/outside-start-cache"
mkdir -p -- "$case_root/.petservice/bin" "$outside"
cp -- "$ROOT/start.sh" "$case_root/start.sh"
chmod +x "$case_root/start.sh"
printf '%s\n' '#!/bin/sh' > "$case_root/.petservice/bin/python"
chmod +x "$case_root/.petservice/bin/python"
ln -s -- "$outside" "$case_root/.cache"
expect_failure "$case_root/start.sh" --no-open
[[ -L "$case_root/.cache" ]] || fail 'start.sh removed or followed .cache symlink'
[[ ! -e "$outside/home" ]] || fail 'start.sh created files through a .cache symlink'

# setup-linux.sh creates the nonce marker only for a newly created venv and
# refuses to overwrite the marker on a second invocation.
case_root="$FIXTURE/setup-new-venv"
mkdir -p -- "$case_root"
cp -- "$ROOT/setup-linux.sh" "$case_root/setup-linux.sh"
chmod +x "$case_root/setup-linux.sh"
PYTHON_BIN=python3.12 "$case_root/setup-linux.sh" >/dev/null
[[ -f "$case_root/.petservice/.kondream-linux-env" ]] || fail 'setup did not create the venv marker'
[[ -f "$case_root/.cache/.kondream-linux-venv-owner" ]] || fail 'setup did not create the owner record'
grep -Fq "project=$case_root" "$case_root/.petservice/.kondream-linux-env" || fail 'marker lacks normalized project path'
grep -Eq '^nonce=[0-9a-f]{32}$' "$case_root/.petservice/.kondream-linux-env" || fail 'marker lacks a random nonce'
marker_before=$(cat "$case_root/.petservice/.kondream-linux-env")
expect_failure "$case_root/setup-linux.sh"
[[ "$(cat "$case_root/.petservice/.kondream-linux-env")" == "$marker_before" ]] || fail 'setup overwrote an existing venv marker'

echo 'cleanup fixture tests passed: .cache and ancestor symlinks were refused; unmarked/wrong-nonce/symlink targets were preserved; valid stage and venv required --confirm.'
