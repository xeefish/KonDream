# KonDream · A Live2D companion for Windows

[简体中文](README.md) · **English** · [日本語](README.ja.md)

Chat with **Shirakami Fubuki**, **Ookami Mio** and **Tokino Sora** in English, Japanese or Chinese and hear them respond in Japanese. Click a reply to replay it. Each character has a room, a voice and a wardrobe of her own. The app remembers which outfit you picked for each one.

[Download for Windows](https://github.com/xeefish/KonDream/releases) · [More screenshots](README.md#实机预览) · [Report an issue](https://github.com/xeefish/KonDream/issues)

| Shirakami Fubuki | Ookami Mio |
| --- | --- |
| ![Fubuki chatting](docs/preview/v1.1.0/fubuki-chat.png) | ![Mio chatting](docs/preview/v1.1.0/mio-chat.png) |

## Change the interface language

To upgrade from v1.1.3 to v1.2.0, close the app, back up the folder, extract the patch into an empty subfolder beside `KonDream.exe`, and run `应用补丁.cmd` there.

Open **设置** (Settings), select **English** under **界面语言** (Language), then click **Save**. The change applies to Voice Studio too. Press Esc to discard the preview. The app remembers your choice on restart.

The interface supports Simplified Chinese, English and Japanese. New cloud replies follow your saved interface language. Speech remains in Japanese. Switching languages leaves your conversations and memories intact.

Each chat saves its latest 200 messages locally. New messages continue to be saved after that limit. When memory space runs low, automatic summaries are removed before memories you confirmed.

## Get started

1. Extract the full v1.2.0 package to a new folder. For a split archive, keep all parts together and open .zip.001 with 7-Zip.
2. Extract to a writable folder and run **KonDream.exe**. Keep the app and runtime folders beside it. Allow time for the first launch to restore Mio’s and Sora’s models.
3. Open **Settings**, choose DeepSeek or Gemini and save your own API key. Cloud chat sends your messages and relevant context to that provider and may incur charges. Irodori-TTS synthesizes speech locally.
4. Choose **Character** to switch companions. Use **Outfit** in the lower left to change clothes. **History** contains past chats and memories. Control the same playlist from **Music** or the player above the chat.

Windows 10 or 11 x64 and WebView2 are required. All three voices support Rust/CUDA and CPU/INT8. Allow 18 GiB of free space after extraction.

## Running from source

The repository does not bundle model weights, Live2D models, the Python environment or the complete inference runtime. See the [asset paths and launch commands](README.md#从源码运行) and [character definitions](pet_voice/characters.py). With the dependencies in place, run the following from the repository root.

```powershell
# Install the offline language detector once
.\.petservice\Scripts\python.exe -m pip install lingua-language-detector==2.1.1 wordfreq==3.1.1 lemminflect==0.2.3

.\.petservice\Scripts\python.exe -m pet_voice.server --chat --open
```

To run the Windows unit tests from the repository root:

```powershell
.\.petservice\Scripts\python.exe -m unittest discover -s pet_voice -t . -v
```

### Linux / WSL2 source mode

`./start.sh` opens a local browser UI and chat without initializing voice inference. This mode does not require CUDA, PyTorch, pywebview or Windows WebView2. Use Linux x86-64 with Python 3.12. `--no-open` is the default; `--open` requests browser launch.

For user-supplied Linux Irodori/CUDA runtime setup and its verification limits, see [Linux runtime setup](docs/linux-runtime-setup.md). The changes and validation results are summarized in [Linux port change summary](docs/linux-port-change-summary.md). The upstream Vulkan voice path is documented in the [Linux setup guide](docs/linux-voice.md).

From the repository root, run `setup-linux.sh` to initialize a missing `.petservice`, then install the exact pins in `requirements-linux.txt`. The setup script writes a project-path and random-nonce ownership record only when it creates a new venv; it never overwrites an existing environment. Cleanup keeps environments whose ownership cannot be proven:

```bash
export HOME="$PWD/.cache/home" TMPDIR="$PWD/.cache/tmp"
export XDG_CACHE_HOME="$PWD/.cache/xdg" PIP_CACHE_DIR="$PWD/.cache/pip"
export UV_CACHE_DIR="$PWD/.cache/uv" PYTHONPYCACHEPREFIX="$PWD/.cache/pycache"
PYTHON_BIN=python3.12 ./setup-linux.sh
.petservice/bin/python -m pip install --cache-dir "$PIP_CACHE_DIR" -r requirements-linux.txt
./start.sh --no-open --port 8876
./start.sh --port 8876 --open
./stop.sh --port 8876
./test-linux.sh
tools/test_cleanup_linux_cache.sh
./clean-local.sh --dry-run
./clean-local.sh --confirm
```

For voice, install the Irodori runtime and voice assets, then run `./start-linux.sh`. It starts the voice service and opens the chat page. The default backend is Vulkan. Select CUDA with `IRODORI_BACKEND=cuda`; Linux CUDA passes `--tile 1024` by default, with `IRODORI_TILE` accepting integers from 0 through 65536. Use `./start-linux.sh --stop` to stop the voice service. Both launchers use port 8876 by default, so stop the running service before switching modes.

`PYTHON_BIN` selects the setup interpreter, which `setup-linux.sh` checks for Python 3.12 before creating the venv. `./test-linux.sh` discovers all `pet_voice` tests and skips the Windows-only DPAPI test on Linux. The no-voice server writes logs under `.cache/logs/`.

The Linux voice TUI needs a voice-enabled service. The runtime guide shows how to launch it with project-local cache, home and temporary directories. `tools/start_voice_tui.py` selects its service using `PET_VOICE_SERVICE_URL` (default `http://127.0.0.1:8876`); the standalone Rich monitor accepts `--port`. Browser-initiated launch checks for an active Wayland or local X11 socket and an available terminal. If either is missing, the endpoint returns HTTP 409 with a manual command. A successful Linux response (`mode=launch-requested`, `confirmed_open=false`) confirms that the request was sent; the terminal opening remains unconfirmed.

Stop a running service before cleanup. With no argument or with `--dry-run`, `./clean-local.sh` previews cleanup. With `--confirm`, it clears the contents of `.cache/{pip,uv,tmp,xdg,pycache,logs}` directories that pass the project-path checks, then validates `.petservice`. A venv whose ownership cannot be verified is kept; the script may exit with status 1 after cleaning caches and logs. `.cache/home` and other project data are preserved.

## License and credits

KonDream is an unofficial fan project. The [KonDream Non-Commercial License 1.0](LICENSE) permits non-commercial use, modification and free redistribution with attribution and the license included. Identify changes in modified versions. Commercial use requires prior written permission from xeefish. Earlier MIT grants remain in effect.

Third-party code, models, characters, artwork and music retain their own terms. See [credits and third-party licenses](README.md#credits). The Chinese license text governs.
