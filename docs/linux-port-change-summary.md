# Linux 源码移植：最终变更摘要

## 目标与范围

为 Linux / WSL2 提供实验性的本机浏览器和聊天源码启动路径，同时保留 Windows 既有默认启动行为。当前 Linux `start.sh` 使用 `--no-voice`；本次验证覆盖 HTTP/UI 启动，不代表语音推理或桌面体验已经移植完成。

## 主要改动与设计

- `requirements-linux.txt`：Python 3.12 Linux 依赖版本固定；浏览器无语音模式不要求 CUDA、PyTorch、pywebview 或 Windows WebView2。
- `setup-linux.sh`、`start.sh`、`stop.sh`、`test-linux.sh`：setup 使用 Python 3.12 创建项目 `.petservice`；启动、停止和测试使用 `.petservice/bin/python`。启动和停止支持端口参数，启动支持 `--open` / `--no-open`。setup 只创建不存在的 venv，并写入项目路径与随机 nonce 所有权记录。
- `pet_voice/server.py`：新增显式 `--no-voice`；跳过语音 boot，报告 `voice_enabled=false`，对 wake/TUI 语音请求快速返回 409。默认语音启动和 Windows `--chat` 路径保持原有选择逻辑。浏览器打开失败会输出手动访问 URL。
- `clean-local.sh`：默认 dry-run；需要 `--confirm` 才清理缓存或已验证的 venv。验证项目路径、匹配 nonce、`pyvenv.cfg` 和可执行 `bin/python`；无法证明归属的旧 venv 保留。`.cache/home`（历史、偏好、密钥存储）不清理。
- `tools/cleanup_linux_cache.sh`、`tools/test_cleanup_linux_cache.sh`：专用 stage/setup 缓存按所有权标记和项目路径清理；fixture 覆盖无标记、错误 nonce、符号链接和显式确认。
- `README.md`、`README.en.md`、`README.ja.md`：保留 Windows 说明，补充 Linux/WSL2 setup、启动、停止、测试和清理步骤。
- 当前工作树另含 `pet_voice/runtime_paths.py`、`pet_voice/engine.py` 和 `docs/linux-runtime-setup.md` 的 Linux runtime 选择与用户自备资源说明；这些设计不构成真实 GPU 推理通过证明。
- `tools/start_voice_tui.py`：`KONDREAM_IRODORI_MONITOR_BIN` 已复用项目内 runtime monitor 路径解析，拒绝项目外路径和指向项目外的符号链接。
- C 的 Linux 修复包括 compact 孤立标记恢复、拒绝复用尚未就绪的进程，以及将 `XDG_CACHE_HOME` 隔离在项目 `.cache/` 内。

venv 位于项目 `.petservice/`；HOME、临时目录、XDG、pip/uv/Python 缓存和日志位于项目 `.cache/`。setup、启动、停止和测试脚本在创建缓存目录前检查 `.cache` 路径，不接受符号链接或项目外路径。

## 验证结果

### Linux / WSL2

验收基线已同步至上游 `main` 的 v1.1.3（`161f30c`），并包含 updater 8 MiB 分段下载、自动重试及服务器支持时的断点续传改动。

最终 no-voice 实机 smoke 使用端口 `19876`：

- HTTP smoke：**10/10 个预期返回 200 的端点均为 HTTP 200**。
- `/health`：确认 `voice_enabled=false`、`status=idle`。
- `POST /v1/wake`：HTTP **409**，符合无语音模式预期。
- 通过最终 `stop.sh --port 19876` 停止：返回成功；随后端口无监听，服务进程无残留。
- smoke 进程的 `HOME`、`TMPDIR`、`XDG_CACHE_HOME`、`PIP_CACHE_DIR`、`UV_CACHE_DIR`、`PYTHONPYCACHEPREFIX` 均位于项目 `.cache/`。
- `bash -n`、`git diff --check`、脚本 `--help`（返回 0）和无效参数检查（返回 2）通过；cleanup fixture 通过。
- 五组 `test-linux.sh` 模块共 **135 项：132 通过、2 失败、0 错误、1 跳过**。两项失败仅为缺少 8 个内置 BGM OGG 资源：`test_bgm_routes_and_limits`、`test_bgm_order_and_builtin_hide_restore`；DPAPI 用例在 Linux 跳过。
- 模块明细：`test_voice` **52/52**、`test_chat` **49/49**、`test_keystore` **20 通过／21 项（含 1 项 DPAPI 跳过）**、`test_bgm` **0/2（上述资源缺失）**、`test_updater` **11/11**。updater 计数包含上游新增的 4 个分段下载／重试用例。

### Windows

Windows 集成全套测试结果见 PR 描述；本文不沿用集成前的 Windows 快照计数。

**安全残余风险：**常规 junction/reparse 检查已覆盖；同权限本机进程若在检查与后续路径操作之间并发替换目录，TOCTOU 竞态尚未封闭。该并发对手超出当前单机威胁模型。

## 外部资源与未验证事项

真实语音需要用户自行提供兼容的 Irodori Linux runtime、模型权重及 tokenizer、DACVAE 权重、角色参考音频和配置。WSL2 CUDA 还依赖 Windows 主机提供的 NVIDIA WSL 驱动和受支持 GPU。以上资源或硬件不在本次 no-voice smoke 范围内；**真实 CUDA 初始化、合成及性能未验证**。Live2D 模型资源也需另行提供；本次只确认相关网页路由可达，**没有验证模型加载或渲染**。聊天配置端点可访问，但没有在本次 smoke 中验证带密钥的外部聊天请求。

## 清理

停止服务后执行 `./clean-local.sh --confirm`。默认不带 `--confirm` 只做 dry-run。脚本清理项目内 pip/uv/Python 缓存、临时文件和日志；只在所有权记录完整且匹配时移除 `.petservice`，保留 `.cache/home` 与其他项目数据。当前旧 venv 的旧式固定标记无法证明归属，已按规则保留。

`clean-local.sh --confirm` 先清理通过路径检查的普通缓存和日志目录，再校验 `.petservice`。当前旧 venv 因所有权记录不匹配而被拒绝保留时，普通缓存/日志仍可能已经删除，脚本随后返回 **1**；该返回值表示清理存在拒绝项，不表示此前没有删除，也不表示所有目标均已清理。

`tools/cleanup_linux_cache.sh` 默认只做 dry-run；只有传入 `--confirm` 才删除通过项目路径及归属校验的目标。phase0 目标按空目录结构校验，setup 和 stage1 目标要求匹配的所有权标记；stage2/3 缺少标记时会拒绝并保留。若部分目标已清理、另一些目标因缺标记或校验失败而保留，脚本仍返回 **1**，表示清理未完整完成。

Irodori runtime 默认保留：`.petservice/bin/python -B -m pet_voice.runtime_paths --clean-managed` 只清理带标记的 session/test-session，不遍历或删除 `.cache/irodori/runtime`。runtime 清理是独立操作：`.petservice/bin/python -B -m pet_voice.runtime_paths --clean-runtime` 默认只列出候选项；只有显式使用 `.petservice/bin/python -B -m pet_voice.runtime_paths --clean-runtime --confirm-runtime-cleanup` 才删除 runtime 目录。

## Issue / PR 摘要

> Add an experimental Linux/WSL2 browser and chat source-launch path with pinned Python 3.12 dependencies, project-local setup/cache handling, and explicit no-voice behavior. Validation baseline is upstream main v1.1.3 (`161f30c`), including updater range downloads, retries, and resume support. The Linux HTTP smoke passed on port 19876 (10 expected-200 endpoints returned 200; wake returned 409; stop left no listener or process). The five Linux `test-linux.sh` modules ran 135 tests: 132 passed, 2 failed because eight bundled BGM OGG assets are absent, 0 errors, and 1 Windows-only DPAPI test was skipped. `test_updater` passed 11/11, including four upstream range/retry cases. Windows integration test results are in the PR description. Routine junction/reparse checks are covered, but the TOCTOU race where a same-privilege local process swaps a directory between checking and path operations is not closed and is outside the current single-machine threat model. C's Linux fixes include compact orphan-marker recovery, rejecting reuse of a process that is not ready, and keeping `XDG_CACHE_HOME` within the project. `--clean-managed` preserves runtime directories; runtime cleanup requires separate explicit confirmation. Live2D rendering and real CUDA/model inference remain unverified; voice assets and supported host GPU/runtime are user-provided prerequisites.
