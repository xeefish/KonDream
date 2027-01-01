# Linux / WSL2 Irodori CUDA runtime setup

This guide documents the user-supplied Irodori v0.2.0 Linux x86_64 CUDA runtime and a KonDream `.petservice` Python environment (see the [project README](../README.md)). You supply the runtime and voice assets separately. `./start-linux.sh` defaults to the upstream Vulkan runtime under `pet_voice/rust_runtime/bin/irodori`; set `IRODORI_BACKEND=cuda` to use the CUDA runtime described here. **Real CUDA startup and synthesis have not been verified on Linux or WSL2 for KonDream.**

## 1. Runtime release and checksums

These SHA-256 values come from the archive `digest` fields in the [official v0.2.0 release metadata](https://api.github.com/repos/HELPMEEADICE/Irodori-Rust/releases/tags/v0.2.0):

| Official archive | SHA-256 |
| --- | --- |
| [irodori-cuda-linux-x86_64.7z](https://github.com/HELPMEEADICE/Irodori-Rust/releases/download/v0.2.0/irodori-cuda-linux-x86_64.7z) | `01756743a6f6f2848f2ce6e3884f6dd903ed596425cfd1f9dcd568495d461f6b` |
| [irodori-both-linux-x86_64.7z](https://github.com/HELPMEEADICE/Irodori-Rust/releases/download/v0.2.0/irodori-both-linux-x86_64.7z) | `8157c173d119e3d6ef216c5cf1f0e9b0016fe4c1832e1e33f6832417b1da58ef` |

Use the CUDA-only archive for this setup. KonDream's Rust voice adapter requests CUDA even when using the `both` archive.

In the directory containing the archive, verify it before extracting:

```bash
printf '%s  %s\n' \
  '01756743a6f6f2848f2ce6e3884f6dd903ed596425cfd1f9dcd568495d461f6b' \
  'irodori-cuda-linux-x86_64.7z' | sha256sum --check
```

Expect `irodori-cuda-linux-x86_64.7z: OK`. If you use the `both` archive, substitute its filename and digest from the table. Stop if verification fails. The archive contains the Linux executable `irodori`, the optional `irodori-monitor`, and bundled CUDA libraries. Supply weights separately.

## 2. Place the runtime inside the project

`setup-linux.sh` defaults to `PYTHON_BIN=python3.12`; set `PYTHON_BIN` to another executable when needed. It checks the executable's actual major/minor version and refuses anything other than Python 3.12 before creating `.petservice`.

From the KonDream project root, create the versioned runtime directory once, before extracting:

```bash
.petservice/bin/python -B -m pet_voice.runtime_paths --prepare-runtime-dir
```

With `IRODORI_BACKEND=cuda`, the default version and variant, and no binary override, it prints:

```text
<project>/.cache/irodori/runtime/linux-x86_64-v0.2.0-cuda
```

This directory is under Git-ignored `.cache/`. The helper rejects symlinked directory components and refuses to claim an existing target. If you already have the runtime in place, inspect its layout and skip the creation step. Extract the verified archive so `irodori` and its shared libraries sit directly in that directory. If extraction did not preserve the executable bit, set it on `irodori`:

```bash
chmod u+x -- .cache/irodori/runtime/linux-x86_64-v0.2.0-cuda/irodori
```

The application selects this versioned binary when `IRODORI_BACKEND=cuda`. Vulkan uses the binary shipped in `pet_voice/rust_runtime/bin/irodori`. To pin a specific executable inside the project, export `KONDREAM_IRODORI_BIN` before launching Python. For example:

```bash
export KONDREAM_IRODORI_BIN="$PWD/.cache/irodori/runtime/linux-x86_64-v0.2.0-cuda/irodori"
```

The override names the executable, including `irodori`. Relative overrides are anchored to the project root. Explicit binary and monitor paths must resolve inside the project; a symlink pointing outside is rejected.

Runtime identity settings are optional. `KONDREAM_IRODORI_VERSION` defaults to `v0.2.0`; `KONDREAM_IRODORI_VARIANT` defaults to `cuda` when `IRODORI_BACKEND=cuda` and to `vulkan` otherwise. They name the versioned runtime directory (`linux-x86_64-<version>-<variant>`). `KONDREAM_IRODORI_COMMIT` overrides the runtime revision used to separate runtime/cache identities; it does not download or select an executable. When unset, the default v0.2.0 runtime uses revision `9370067e990805fe9af3a9067979022bc5b71a3f`. Set an explicit commit/revision when replacing a runtime in place so cached artifacts cannot be confused with the previous build.

For an optional monitor executable, `KONDREAM_IRODORI_MONITOR_BIN` is the preferred override; `KONDREAM_IRODORI_MONITOR` remains a compatibility alias. Both values name the executable itself and must resolve inside the project. Without either override, the helper looks for `irodori-monitor` beside the selected `irodori` binary. The monitor is optional; the Python Rich monitor can be used when it is absent.

## 3. WSL2 CUDA driver requirements

In WSL2, CUDA uses the **Windows host's NVIDIA driver**. Keep that driver compatible with WSL CUDA. **Do not install a Linux NVIDIA GPU driver inside WSL.** For native Linux, use a compatible driver on the Linux host.

The driver must be able to load the release's CUDA 13.3 PTX. The archive bundles cuBLAS/cuBLASLt, and KonDream prepends the executable's directory to the child process's `LD_LIBRARY_PATH`. A device shown by `nvidia-smi` only confirms device visibility; use the smoke test to check model loading and synthesis.

References:

- [Irodori-Rust v0.2.0 release](https://github.com/HELPMEEADICE/Irodori-Rust/releases/tag/v0.2.0)
- [Irodori-Rust v0.2.0 Linux and CUDA instructions](https://github.com/HELPMEEADICE/Irodori-Rust/blob/v0.2.0/README.zh-CN.md)
- [NVIDIA CUDA on WSL guide](https://docs.nvidia.com/cuda/wsl-user-guide/index.html)
- [CUDA 13.3 release notes](https://docs.nvidia.com/cuda/archive/13.3.0/cuda-toolkit-release-notes/index.html)

## 4. Required model and voice assets

Place your assets at the project-relative paths in [`pet_voice/characters.py`](../pet_voice/characters.py) and the corresponding YAML. For the smoke test, prepare one character:

| Character | Merged model directory (contains `model.safetensors`) | Reference WAV | Config |
| --- | --- | --- | --- |
| Fubuki | `outputs/fubuki_rust_lora_3000_merged/Irodori-TTS-v5-Small/` | `outputs/fubuki_round6_rust_bf16_merged_fixed/reference_003_reconstructed.wav` | [`config.yaml`](../pet_voice/rust_runtime/config.yaml) |
| Mio | `outputs/mio_rust_lora_3000_merged/Irodori-TTS-v5-Small/` | `outputs/mio_rust_lora_3000_merged/reference_mio.wav` | [`config_mio.yaml`](../pet_voice/rust_runtime/config_mio.yaml) |

- Put `tokenizer/tokenizer.json` under the chosen model directory. Keep `tokenizer/tokenizer_config.json` there if supplied with the tokenizer. Irodori loads the tokenizer at startup.
- Both characters use the DACVAE codec weights at `models/DACVAE/weights.pth`.
- Use a reference WAV you are authorized to use. Keep weights, tokenizer files, and references in their configured directories, outside the runtime extraction directory. The upstream `models-lock.json` checksums apply to the original upstream model files; merged character weights have their own hashes.
- If using a compact model, keep `compact.safetensors` and its matching `header.bin` together in the model directory. With NumPy available and enough free disk space, KonDream can expand them into `model.safetensors` if that file is absent. An existing full model is preserved. The standalone smoke test can leave an expanded file in the model directory.

## 5. Decoder precision

On Linux the default requested decoder mode is `auto`. Keep that default for the first smoke test:

```bash
export KONDREAM_IRODORI_DECODER_MATH=auto
```

KonDream passes `--decoder-math auto`, which overrides the YAML setting. Irodori selects a decoder mode based on the GPU and cuBLASLt support; inspect the actual `codec_math` in `/healthz`. The main model's `dtype` is a separate field (KonDream requests `bf16`). `KONDREAM_IRODORI_DECODER_MATH` takes precedence over the legacy `IRODORI_DECODER_MATH` variable.

### 显存占用与 `--tile` 默认参数

Irodori v0.2.0 上游 CLI 将 `--tile` 定义为全局参数，默认值为 `4096`。社区贡献者 stwi13 在 Arch Linux、RTX 3050 Laptop 4GB、驱动 620.85.02 和官方 v0.2.0 CUDA build 上实测：其他应用已占用约 1.2GB 显存时，使用上游默认参数合成会报 `CUDA_ERROR_OUT_OF_MEMORY`；追加 `--tile 1024` 后可以正常合成。该卡以 24 步生成 5.6 秒音频约需 1.4 秒；同一卡上的 Vulkan 路径约需 4.8 秒。这些是社区测试者的实测数据，不是本机 GPU 测试；本机仍未验证 CUDA 合成。

为降低 4GB 显存设备上的默认占用，Linux 在 `IRODORI_TILE` 未设置或值为空/全空白时，运行 Irodori 默认追加 `--tile 1024`；Windows 和其他非 Linux 平台在未设置时不传 `--tile`，沿用 Irodori 自身默认值。显式设置 `IRODORI_TILE` 时，合法值会在所有平台传入；值必须是 ASCII 十进制整数且范围为 `0`–`65536`。例如，设为 `4096` 可恢复 Irodori v0.2.0 上游默认 tile 值。非法值会记录 warning 并回退到平台默认值。

## 6. Health and synthesis smoke test

After the runtime and one character's assets are in place, run this from the project root. **This test uses the GPU.** The adapter starts Irodori on an available loopback port, validates `GET /healthz`, sends one request to `POST /v1/irodori/synthesize`, and stops the child when finished. The WAV is checked in memory. The example uses Fubuki; use `Voice("mio")` for Mio's assets.

```bash
export KONDREAM_IRODORI_DECODER_MATH=auto
export IRODORI_BACKEND=cuda

no_proxy=127.0.0.1,localhost .petservice/bin/python -B - <<'PY'
import io
import json
import wave
from pet_voice.engine import Voice

voice = Voice("fubuki")
try:
    # Starts the local service and validates GET /healthz.
    voice._ensure_started()
    print("KonDream adapter health:", json.dumps({
        key: voice.info.get(key)
        for key in ("status", "backend", "precision", "codec_math", "device",
                    "sample_rate", "runtime_log")
    }, ensure_ascii=False))
    assert voice.info["status"] == "ready"
    assert voice.info["backend"] == "cuda"
    assert voice.info["sample_rate"] == 48000

    # Calls POST /v1/irodori/synthesize and checks the returned WAV.
    clip = voice.synthesize("おはよう！", steps=24, seed=42)[0]
    with wave.open(io.BytesIO(clip.wav), "rb") as audio:
        actual = (audio.getframerate(), audio.getnchannels(), audio.getsampwidth())
        assert actual == (48000, 1, 2), actual
        assert audio.getnframes() > 0
    print(f"synthesis: ok; seconds={clip.seconds:.3f}; seed={clip.seed}; sample_rate={clip.sample_rate}")
finally:
    voice.close()
PY
```

Irodori's raw `/healthz` must report `status=ok`, `backend=cuda`, non-empty `dtype` and `codec_math`, and `sample_rate=48000`. KonDream records the successful check as `status=ready` and exposes `dtype` as `precision` in `voice.info`. Successful synthesis prints `synthesis: ok` after the adapter accepts a non-silent, non-empty 48 kHz mono PCM16 WAV. The server log stays at `.cache/irodori/runs/run-*/logs/rust_tts_server.log`.

## 7. Diagnostics and reduced operation

- **Missing executable or disallowed path:** `Rust voice runtime executable is missing` names the selected file. `must resolve within project root` means a configured path failed the project boundary check. Check the extraction directory and `KONDREAM_IRODORI_BIN`.
- **Launch or shared library error:** `Could not launch Irodori runtime` can indicate missing execute permission or the wrong binary format. `Linux loader or a shared library is missing` can occur before the child starts. If the child logs `error while loading shared libraries`, check that the executable and bundled `.so` files are together.
- **CUDA or PTX failure:** look for `Irodori CUDA initialization failed`, a CUDA driver/device error, or unsupported PTX in the runtime log. On WSL2, check the Windows host driver and WSL GPU integration.
- **Missing or incompatible voice assets:** `Rust voice runtime asset is missing` identifies a config, model, reference or DACVAE path before Irodori launches. Check the runtime log for tokenizer or weight-loading errors if Irodori starts and then fails.
- **Wrong HTTP API or response:** a 404/405 on the native endpoints or an invalid `/healthz` payload indicates a runtime/API mismatch. Check the release, backend and health fields above; consult the run log on a startup timeout.

In voice-enabled mode, a missing runtime or asset leaves voice unavailable. KonDream's `/health` can report `status=error` with the failure detail; the Rust adapter does not switch to CPU automatically. `start.sh` always launches the browser/chat server with its built-in `--no-voice` default, so it does not enable GPU voice inference. The GPU smoke test in section 6 directly constructs `pet_voice.engine.Voice` and validates the Rust adapter; it does not change `start.sh`'s default. To keep using the browser and chat without CUDA, use the Linux launcher. Stop any existing KonDream instance on that port with `./stop.sh` first:

```bash
./start.sh
curl --noproxy '*' http://127.0.0.1:8876/health
```

Expect `voice_enabled: false` with `status: idle` on this service endpoint. Synthesis and voice monitoring are disabled. Irodori's `/healthz` is a different endpoint on the Rust child's port. `./start.sh --no-open --port 8876` explicitly suppresses browser launch; this is also the default. `--open` requests opening the local page. `start.sh` always launches with `--no-voice`, regardless of `--no-open`.

### 服务端异常退出时的 Irodori 子进程回收

Linux 服务为 `irodori` 子进程设置 `PR_SET_PDEATHSIG(SIGKILL)`。Linux 的 parent-death signal 绑定到发起 fork 的线程，因此子进程统一由常驻 spawn 线程启动；若由一次性 HTTP 请求线程 fork，请求线程结束时可能连带立即杀死 Irodori。常驻 spawn 线程避免这一误杀，同时使服务端即使被 `SIGKILL` 终止，内核也会向 Irodori 发送 `SIGKILL`，避免留下孤儿子进程。正常使用 `./stop.sh` 仍走原有的优雅停止流程。

### Manual Linux TUI

The TUI needs a voice-enabled KonDream service and a ready voice engine. `tools/start_voice_tui.py` reads `PET_VOICE_SERVICE_URL` (default `http://127.0.0.1:8876`) and does not accept a `--port` option. Set that variable to the service base URL, without a trailing slash, to select another port. If no service is running at that URL, the launcher starts a voice-enabled service there with browser auto-open disabled.

For a manual launch from the project root, use the project-local home, temporary, XDG, pip/uv and Python cache paths:

```bash
export HOME="$PWD/.cache/home"
export TMPDIR="$PWD/.cache/tmp"
export TMP="$TMPDIR" TEMP="$TMPDIR"
export XDG_CACHE_HOME="$PWD/.cache/xdg-cache"
export XDG_CONFIG_HOME="$PWD/.cache/xdg-config"
export XDG_DATA_HOME="$PWD/.cache/xdg-data"
export PIP_CACHE_DIR="$PWD/.cache/pip"
export UV_CACHE_DIR="$PWD/.cache/uv"
export PYTHONPYCACHEPREFIX="$PWD/.cache/pycache"
export PYTHONPATH="$PWD"
export PYTHONUTF8=1
PET_VOICE_SERVICE_URL=http://127.0.0.1:8876 \
  .petservice/bin/python -X utf8 -u tools/start_voice_tui.py
```

The launcher passes the same project-local environment to a service it starts and to its Rich/native monitor child. To run the Rich monitor directly against an existing service, its `--port` option selects the KonDream service port:

```bash
.petservice/bin/python -B -m pet_voice.monitor --port 8876
```

When the browser asks the Linux service to open a TUI, the service checks for a live Wayland socket named by `WAYLAND_DISPLAY` (resolving relative names under `XDG_RUNTIME_DIR`) or a local X11 socket matching `DISPLAY` under `/tmp/.X11-unix` or `/mnt/wslg/.X11-unix`. It then looks for a terminal executable such as `x-terminal-emulator`, `gnome-terminal`, `konsole`, `xterm`, `kitty`, `alacritty`, `foot`, or `wezterm`. If no graphical socket or no supported terminal is available, the endpoint returns HTTP 409 with a copyable manual command containing the project-local environment and Python path.

If the terminal process can be launched, the Linux response is `mode: "launch-requested"` and `confirmed_open: false`. This confirms that a launch request was issued; it does not confirm that a visible terminal opened. The browser UI displays that distinction and includes the manual command. This response behavior is Linux-specific; the Windows TUI launch behavior is unchanged. In WSL2, keep the service and TUI in the same distro/session. Exiting the TUI does not stop a service that was already running.

### Linux API key storage and fallback

On Linux, secure key persistence requires the pinned `keyring==25.7.0` stack and a usable system backend. For Secret Service, the user's D-Bus session must be active (`DBUS_SESSION_BUS_ADDRESS` set) and a Secret Service provider must be running. KonDream probes it with read-only D-Bus calls: it reads the default alias and collection lock state, and searches existing item metadata only when the collection is unlocked. The probe does not start the service, create a collection, unlock it, or read stored secret values. If the default collection is missing, locked, or its state cannot be confirmed, `saved_state` is `unknown` and secure storage is reported unavailable; it is not treated as an empty store. Check `/chat/config` → `key_storage` and `saved_state` for the detected state.

KWallet is recognized as a native keyring backend, but KonDream cannot confirm its saved-item state without prompting. It therefore fails closed: storage is reported unavailable, `saved_state` remains `unknown`, and keyring save/delete operations are not attempted. When saving from the page in this state, the key can be kept only in that page's session memory; it is cleared on page exit/reload and is never written to a plaintext file. A direct save request returns 503 when secure storage is unavailable.

Windows continues to use its existing DPAPI-protected key file. Linux only detects legacy DPAPI files; it leaves those files untouched because Linux cannot decrypt them. The page reports this through `/chat/config` → `key_migration`.

The server recognizes `DEEPSEEK_API_KEY` and `GEMINI_API_KEY`; a key supplied by the current page session takes precedence over the corresponding environment variable, which takes precedence over a securely stored key. Do not put real key values in shell history, logs, screenshots, or test reports. Windows DPAPI key files cannot be decrypted on Linux; detected files are preserved and the user must configure a key again or use an environment variable.

### Manual Linux updates

The Linux source-launch path does not use the Windows portable-app updater. Stop the service before updating. Move to a full Git checkout of the desired documented commit and use the matching project patch with `git apply --check` before applying it; tester snapshots may be detached at a base commit, so do not run an unreviewed pull/rebase over an applied patch. Keep `.cache/home`, user assets in `outputs/` and `models/`, and the versioned runtime under `.cache/irodori/runtime/` outside source replacement. For an existing venv, update the pinned Python packages with `.petservice/bin/python -m pip install --cache-dir .cache/pip -r requirements-linux.txt`, then run `-m pip check`; `setup-linux.sh` is for creating a new venv and intentionally refuses to overwrite an existing one. Update Irodori separately: download a user-approved release, verify its published SHA-256, and extract it into a distinct versioned runtime directory before changing the runtime identity settings above. Do not overwrite a runtime that may be in use.

## 8. Project-local cache and safe cleanup

Each Rust process has a marked session under `.cache/irodori/runs/run-*/`. Its `HOME`, `XDG_CACHE_HOME`, `XDG_CONFIG_HOME`, and `XDG_DATA_HOME` point to `home/`, `xdg-cache/`, `xdg-config/`, and `xdg-data/` in that session. `TMPDIR` points to `tmp/`, `CUDA_CACHE_PATH` to `cuda/`, and the log is under `logs/`. The helpers check directory components for symlinks and project-root escape.

Stop the voice service and any tests using the project before cleanup. `./clean-local.sh` with no arguments and `./clean-local.sh --dry-run` both preview the project-cache/venv cleanup without deleting anything; `--confirm` is required for that cleanup. An unverifiable venv is kept, and the command may return 1 after ordinary cache/log cleanup has already completed. For routine Irodori session cleanup, remove marked `runs/run-*` and `test-runs/test-*` directories under `.cache/irodori`. This preserves the runtime, user-supplied models, and reference recordings:

```bash
.petservice/bin/python -B -m pet_voice.runtime_paths --clean-managed
```

Runtime cleanup is a separate operation. First inspect the dry-run list; it deletes nothing:

```bash
.petservice/bin/python -B -m pet_voice.runtime_paths --clean-runtime
```

If you intend to delete **all listed runtime directories**, check their contents and back up anything you want to keep. The destructive operation requires an explicit second flag:

```bash
.petservice/bin/python -B -m pet_voice.runtime_paths --clean-runtime --confirm-runtime-cleanup
```

The runtime command rescans the immediate subdirectories of `.cache/irodori/runtime` and deletes eligible directories, including unmarked ones. Symlinks are skipped. It deletes the contents of those directories, including any user-provided binaries or libraries. For routine cache and log cleanup, use `--clean-managed` to retain the runtime.
