# KonDream · Windows Live2D AI 桌宠

**简体中文** · [English](README.en.md) · [日本語](README.ja.md)

**用中文、英文或日文和白上吹雪、大神澪、时乃空聊天，听她们用日语回应。**

云端回复的文字跟随界面语言，日语配音由本机实时合成。想再听一遍，点一下气泡就能重播。

切换角色时，声音、房间和界面配色会一起变化。三位角色分别记住上次穿的服装。

**源码版本 `v1.2.0`**　·　Linux 分支支持聊天页与 Vulkan 本地语音（见 [Linux 指南](docs/linux-voice.md)）　·　[下载便携版](https://github.com/xeefish/KonDream/releases)　·　[反馈问题](https://github.com/xeefish/KonDream/issues)　·　[作者 B 站](https://b23.tv/o4zgRpy)　·　QQ 交流群 `1140969441`

> **对话与配音**　DeepSeek 或 Gemini 联网生成回复，需自备 API Key。Irodori-TTS 在本地合成语音，支持 NVIDIA 显卡或 CPU 推理。

> **非商业许可** · 允许免费下载、使用、修改和分享。再分发须保留署名和许可，商业用途须事先获得书面授权。[查看完整条款](LICENSE)

### 界面语言

在 **设置 → 界面语言** 中选择简体中文、English 或日本語。选择后即时预览，点击 **保存** 后语音台同步切换，重启后保留。关闭设置或按 Esc 可取消修改。

保存后，新云端回复和互动气泡会使用所选语言，配音仍为日语。日语界面优先显示已有的日语配音文本，原始记录不变。

**升级至 v1.2.0**　仅适用于 v1.1.3。退出程序并备份，在 `KonDream.exe` 旁新建空文件夹，将 `KonDream-Lite-patch-v1.1.3-to-v1.2.0.zip` 解压到该文件夹，运行其中的 `应用补丁.cmd`。其他版本请使用完整包。

每段对话在本机保留最近 200 条消息。超过上限后继续保存新消息，重新打开时从最近 200 条恢复。自动摘要优先于手动确认的记忆被清理。

## 实机预览

点击图片查看原图。

| 白上吹雪 · 对话 | 大神澪 · 对话 |
| :---: | :---: |
| [![白上吹雪的蓝色聊天界面](docs/preview/v1.1.0/fubuki-chat.png)](docs/preview/v1.1.0/fubuki-chat.png) | [![大神澪的红色聊天界面](docs/preview/v1.1.0/mio-chat.png)](docs/preview/v1.1.0/mio-chat.png) |
| **白上吹雪 · 浓香金桂** | **大神澪 · 娇美红椿** |
| [![吹雪换上金桂服装](docs/preview/v1.1.0/fubuki-outfit.png)](docs/preview/v1.1.0/fubuki-outfit.png) | [![澪换上红椿服装](docs/preview/v1.1.0/mio-outfit.png)](docs/preview/v1.1.0/mio-outfit.png) |

<details>
<summary>展开查看 Live2D 互动、角色选择、历史与记忆、音乐和设置</summary>

[![点击吹雪的呆毛后触发互动回复](docs/preview/v1.1.0/fubuki-touch.png)](docs/preview/v1.1.0/fubuki-touch.png)

| 角色选择 | 历史与记忆 |
| :---: | :---: |
| [![角色选择面板](docs/preview/v1.1.0/characters.png)](docs/preview/v1.1.0/characters.png) | [![历史对话与长期记忆](docs/preview/v1.1.0/history.png)](docs/preview/v1.1.0/history.png) |
| **音乐播放器** | **聊天与语音设置** |
| [![播放列表与音量控制](docs/preview/v1.1.0/music.png)](docs/preview/v1.1.0/music.png) | [![对话模型、推理引擎与画面设置](docs/preview/v1.1.0/settings.png)](docs/preview/v1.1.0/settings.png) |

</details>

## 第一次使用

1. 将 v1.2.0 完整便携版解压到新目录。若使用分卷包，将所有分卷放在一起，用 7-Zip 打开 `.zip.001` 并解压。首次启动会还原并校验澪和空的语音模型，请耐心等待。
2. 在可写目录中保留 `KonDream.exe`、`app` 和 `runtime` 的相对位置，双击 `KonDream.exe`。
3. 打开 **设置**，选择对话服务，填写密钥并保存。没有 NVIDIA 显卡时可选择 CPU 引擎。

## v1.2.0 能做什么

**本次更新**　新增时乃空、四套服装、专属音乐与触摸互动。三位角色均支持 Rust/CUDA 和 CPU/INT8。修复角色切换后采样步数回退，强化补丁版本校验。

| 想做什么 | 从哪里开始 |
| --- | --- |
| 换角色和服装 | 在 **角色** 中选择吹雪、澪或空，再用左下角菜单换装。重新打开桌宠会恢复选择。 |
| 接着上次的话题聊 | 在 **历史** 中打开过去的对话。要开始新话题，点击 **对话**。 |
| 听日语配音 | 点击回复气泡重播。**设置** 中可调整推理引擎、采样步数和语音音量。 |
| 边聊边听音乐 | 顶栏和 **音乐** 页共用一个播放器。可导入本地音乐、调整播放顺序和循环模式。角色朗读时音乐会自动降低音量。 |
| 检查更新 | 启动时自动检查 GitHub 正式版。设置页签出现红点后，在 **设置 → 关于与第三方来源** 查看大小并决定是否安装。新版安装到独立目录，退出旧版后从新目录启动。 |

## 从源码运行

仓库包含应用代码和界面资源。运行前需另备 Python 3.12 环境、语音权重、Live2D 模型及推理程序。克隆仓库不会自动下载这些文件。

| 本地路径 | 用途 |
| --- | --- |
| `.petservice/` | Python 服务环境 |
| `live2d/fubuki/`、`live2d/mio/`、`live2d/sora/` | 三位角色的模型与表情资源 |
| `models/`、`outputs/` | 语音模型与参考音频，具体路径见 [角色配置](pet_voice/characters.py) |
| `pet_voice/rust_runtime/bin/` | Rust 推理程序与运行库 |
| `pet_voice/web/theme/bgm/mio_theme.mp3` | 以及同目录的 `sora_theme.mp3` 为可选的角色主题曲，需自行提供有权使用的本地音频 |

准备好环境后，双击 **启动桌宠聊天.cmd**，或在项目根目录运行以下命令。停止服务可用 **停止桌宠服务.cmd**。

```powershell
# 首次运行前安装离线语言识别依赖
.\.petservice\Scripts\python.exe -m pip install lingua-language-detector==2.1.1 wordfreq==3.1.1 lemminflect==0.2.3

# 启动主服务与聊天界面（默认端口 8876）
.\.petservice\Scripts\python.exe -u -m pet_voice.server --chat --open

# 单独启动语音监控 TUI
.\.petservice\Scripts\python.exe -X utf8 -u tools\start_voice_tui.py

# 运行单元测试
.\.petservice\Scripts\python.exe -m unittest discover -s pet_voice -t . -v
```

### Linux / WSL2 源码启动

`./start.sh` 启动本机浏览器与聊天服务，无需初始化语音推理，也无需 CUDA、PyTorch、pywebview 或 Windows WebView2。要求 Linux x86-64 与 Python 3.12。

需要语音时，参照 [Vulkan 指南](docs/linux-voice.md) 或 [CUDA 指南](docs/linux-runtime-setup.md) 安装运行时及语音资源，再执行 `./start-linux.sh` 启动语音服务并打开聊天页。该入口默认使用 Vulkan；设定 `IRODORI_BACKEND=cuda` 可切换为 CUDA。Linux CUDA 默认传入 `--tile 1024`，可用 `IRODORI_TILE`（整数 `0`–`65536`）覆盖。`./start-linux.sh --stop` 停止语音服务。两种启动方式默认使用同一端口 8876，切换前请先停止当前服务。

首次准备环境时，在仓库根目录执行。默认使用 Python 3.12；可用 `PYTHON_BIN` 指定解释器，脚本会在创建 venv 前检查实际版本。`setup-linux.sh` 只会初始化不存在的 `.petservice`；它会为新建 venv 写入包含规范化项目路径和随机 nonce 的所有权记录。已有环境不会被覆盖，无法证明归属的环境会由清理脚本保留。依赖版本及传递依赖均固定在 `requirements-linux.txt`：

```bash
export HOME="$PWD/.cache/home"
export TMPDIR="$PWD/.cache/tmp"
export XDG_CACHE_HOME="$PWD/.cache/xdg"
export PIP_CACHE_DIR="$PWD/.cache/pip"
export UV_CACHE_DIR="$PWD/.cache/uv"
export PYTHONPYCACHEPREFIX="$PWD/.cache/pycache"
PYTHON_BIN=python3.12 ./setup-linux.sh
.petservice/bin/python -m pip install --cache-dir "$PIP_CACHE_DIR" -r requirements-linux.txt
```

启动默认不调用浏览器；可指定端口并请求自动打开。服务在后台运行，日志写入项目内 `.cache/logs/`：

```bash
./start.sh
./start.sh --no-open --port 8876
./start.sh --port 8876 --open
./stop.sh --port 8876
./test-linux.sh
tools/test_cleanup_linux_cache.sh
./clean-local.sh --dry-run
./clean-local.sh --confirm
```

`./test-linux.sh` 自动发现 `pet_voice` 下的单元测试；仅 Windows 可运行的 DPAPI 用例在 Linux 跳过。`start.sh`、`stop.sh` 和 `test-linux.sh` 都用 `.petservice/bin/python`，并将 HOME、临时目录、XDG、pip、uv 与 Python 缓存放在项目 `.cache/`。

Linux 语音监控 TUI 需要启用语音。项目内环境配置及手动启动命令见 [CUDA 指南的 TUI 一节](docs/linux-runtime-setup.md#manual-linux-tui)。`tools/start_voice_tui.py` 通过 `PET_VOICE_SERVICE_URL`（默认 `http://127.0.0.1:8876`）选择服务地址；直接运行 Rich monitor 时可用 `--port`。网页启动会检查本地 Wayland 或 X11 socket 及可用终端。条件不足时返回 HTTP 409 和手动命令。Linux 成功响应表示启动请求已发出（`mode=launch-requested`、`confirmed_open=false`），终端是否打开尚未确认。

清理前先停止运行中的服务；随后清理可重建环境和生成缓存、临时文件及日志：

```bash
./clean-local.sh --confirm
```

不带参数或使用 `--dry-run` 时，`clean-local.sh` 只预览、不删除；只有 `--confirm` 才执行清理。使用 `./clean-local.sh --confirm` 时，脚本先清理通过项目路径安全检查的 `.cache/{pip,uv,tmp,xdg,pycache,logs}` 内容，再验证 `.petservice`；若旧 venv 的项目路径、nonce 所有权记录、`pyvenv.cfg` 或可执行的 `bin/python` 无法验证，脚本会报告拒绝并保留 venv，且可能返回状态码 1。此前已清理的缓存和日志不会回滚。`.cache/home` 下的对话历史、偏好和密钥文件，以及其他项目数据均保留。

---

## 目录结构

```text
.
├── pet_voice/              # 核心源码（FastAPI 后端、引擎适配、记忆/密钥/BGM 存储、Web UI）
│   ├── web/                # 聊天界面、语音台、音乐页、Live2D 渲染脚本与主题资源
│   └── rust_runtime/       # Rust 引擎文档、配置模板与许可证（bin/ 已忽略）
├── desktop/                # 桌面端宿主启动器、打包与增量补丁工具（patch_tool.py / archive.py）
├── tools/                  # 语音监控 TUI（start_voice_tui.py）
├── docs/preview/           # README 界面预览截图
├── 启动桌宠聊天.cmd          # 启动服务并打开聊天界面
└── 停止桌宠服务.cmd          # 停止后台服务进程
```

> 模型权重（`models/`、`outputs/`）、Live2D 模型（`live2d/`）、运行环境（`.petservice/`、`.petcpu/`）、便携包（`KonDream-Lite/`、`dist/`）与个人密钥文件均按 `.gitignore` 规则留在本地，不纳入 Git 仓库。

---

## 环境要求与资源占用

- **系统**：Windows 10 / 11 x64（已安装 Microsoft Edge WebView2 Runtime）
- **推理引擎**：Rust / CUDA 使用 NVIDIA 显卡，CPU / INT8 可在无独显环境下使用。
- **磁盘空间**　解压完成后建议额外保留 18 GiB。首次启动会还原差异权重，Rust 引擎每个角色还会临时展开约 4.42 GiB，正常退出时清理。

---

<a id="credits"></a>

## 第三方来源与致谢（Third-Party Sources & Attributions）

本项目为非商业粉丝向源码公开项目（Fan Project）。所有第三方代码、模型与素材的版权均归其各自原作者或权利方所有。

### 1. 语音合成模型与推理引擎
- **Irodori-TTS v5 Small**：基础日语语音合成模型与训练框架（MIT License）。
- **DACVAE**：日语音频编解码器权重（许可见 `pet_voice/rust_runtime/licenses/dacvae.txt`）。
- **Irodori-RSVK-TTS-v5-Small**：原生 Rust（CUDA / Vulkan）推理引擎与监控 TUI（<https://github.com/HELPMEEADICE/Irodori-RSVK-TTS-v5-Small>，许可见 `pet_voice/rust_runtime/licenses/`）。

### 2. 前端与 Live2D 渲染库
- **PixiJS v6.5.10**：2D WebGL 渲染引擎（MIT License，见 `pet_voice/web/live2d/pixi-LICENSE.txt`）。
- **@pixi/unsafe-eval**：PixiJS CSP 兼容插件（MIT License，见 `pet_voice/web/live2d/csp-LICENSE.txt`）。
- **pixi-live2d-display**：PixiJS Live2D 集成库（MIT License，见 `pet_voice/web/live2d/display-LICENSE.txt`）。
- **Live2D Cubism Core for Web**：Live2D 官方核心运行时（Live2D Proprietary Software License，见 `pet_voice/web/live2d/live2d-core-LICENSE.txt`）。

### 3. 后端、桌面端与工具依赖
- **Python 3.12 / FastAPI / Uvicorn / Starlette / Pydantic / httpx / Rich / psutil**
- **pywebview / Microsoft Edge WebView2**

### 4. 游戏素材、背景音乐与角色 IP 声明
- **holodori-archive**：部分界面视觉参考与游戏素材来源（<https://holodori-archive.fyi>）。
- **版权声明**：角色 **白上吹雪（Shirakami Fubuki）**、**大神澪（Ookami Mio）**、**时乃空（Tokino Sora）** 及 *hololive Dreams* 相关的 Live2D 模型/动作/表情、界面视觉元素、背景音乐（BGM）与音效等素材，著作权及一切权利均归 **COVER Corporation / hololive production** 及相关版权方所有。
- 本项目与 COVER Corporation、hololive production 及相关游戏官方无任何从属、合作或授权关系，仅供个人学习与非商业交流使用。如版权方提出移除请求，将立即删除相关内容。

### 5. 云端对话接口（由用户自行配置）
- **DeepSeek API**（<https://platform.deepseek.com/>）
- **Google Gemini API**（<https://ai.google.dev/>）
- 本项目不包含任何内置密钥，API Key 仅保存在用户本机 DPAPI 加密文件中。

---

## 使用许可

KonDream 原创代码与文档采用 [KonDream 非商业使用许可协议 1.0](LICENSE)。源码公开，限非商业使用。

| 用途 | 条件 |
| --- | --- |
| 个人使用、学习、研究、修改及二次开发 | 非商业用途免费 |
| 免费分享源码、修改版或便携包 | 保留 xeefish 署名、版权声明、项目链接及许可全文，修改版须说明主要改动 |
| 收费分发、付费代装、广告变现、商业推广或集成到商业产品和服务 | 须事先取得 xeefish 的书面授权 |

本许可自随附该协议的修订起适用。[v1.1.1 标签中的源码](https://github.com/xeefish/KonDream/blob/v1.1.1/LICENSE)及此前已按 MIT 许可提供的副本仍适用原许可。

第三方依赖、角色形象、语音权重、Live2D 资源及游戏影音素材的权利归各自权利人所有。分享含有这些内容的版本前，请另行确认分发权限。
