# Linux 桌面与发行包设计

> **阶段 5｜只设计，不实施。** 参照基线 `v1.1.2` / `28da31cccb51f883b5ffd347996d53c4288a9db0`。本工作树当前有并行中的未提交 Linux 适配改动；本文记录方案，不把它们视为已验证接口。未安装依赖、构建包、启动应用或实测 WSLg/WebGL/Live2D。

## 结论摘要

1. Linux 首个可交付目标应是**回环 HTTP 服务 + 用户选用的浏览器**，延续当前正在准备的浏览器/无语音模式；默认不自动开浏览器，未验证之前不承诺 Live2D 或 WebGL 可用。它不增加桌面框架依赖，适合先确认 Linux 服务和聊天路径。
2. 若需要独立桌面窗口，再评估 **pywebview + GTK3/WebKitGTK 4.1**。它与现有 Python 服务更接近，Ubuntu 24.04 依赖有明确文档；选型前必须在原生 Ubuntu 和 WSLg 分别验证 WebGL/Live2D。Tauri 是后续替代路线，Qt WebEngine/Electron 暂不作为“轻量”首选。
3. 发行优先级建议：先做**源码/程序文件 tar 包**，始终不含推理 runtime、模型及角色素材；Ubuntu `.deb` 在可写工作区和许可证审查完成后再做；Arch PKGBUILD/AUR 随后；AppImage 暂缓。
4. 发行版安装路径通常只读，而本项目的 venv、CUDA/JIT cache、日志和输出必须在项目目录。包必须接受明确的**用户可写工作区路径**（例如命令行 `--workspace`），不得暗中退回 `$HOME/.cache` 或向 `/usr` 写运行数据。当前源码还没有这个已验证的数据根接口。
5. 运行环境、模型和角色资源都由用户另行提供，不在安装脚本或启动流程中下载。runtime/CUDA cache 必须落在该工作区内。清理默认只清项目创建且可证明归属的缓存，保留用户填入的 runtime、模型、角色素材和个人资料。

## 现有应用与资源边界

- `pet_voice/server.py`、`pet_voice/web/` 是 Python HTTP/WebSocket 服务和本地网页 UI。当前 Linux 适配改动描述了 `--no-voice` 浏览器模式；这适合作为第一阶段，但仍是并行工作，测试尚未运行。
- 网页目前包含 PixiJS/Live2D 脚本引用（见 `pet_voice/web/chat.html`）；上游完整工作树还包含第三方 WebGL 库和许可证文件。外部角色模型由应用从 `live2d/` 下查找。**网页含有 WebGL 代码不等于图形栈已经工作。**
- Irodori 可执行文件、动态库及模型不是源码 clone 的组成。现有代码还需要 `models/DACVAE/weights.pth`、角色语音权重和参考音频（路径由 `pet_voice/characters.py` 与 `pet_voice/rust_runtime/config*.yaml` 决定）。Live2D 模型、贴图、动作和表情是另一组外部资源。
- 项目 README 说明角色/IP 素材版权归原权利方，Live2D Cubism Core 使用专有许可。发行物不得顺带包含模型、语音权重、参考录音、游戏图片、音乐、音效或未经授权的角色素材。仓库内已有的文件也需按组件清单逐一审查，不能仅按“已在 Git 中”推定可再分发。
- Linux Irodori 路径的当前设计约定来自 `pet_voice/runtime_paths.py`：默认可执行文件为 `.cache/irodori/runtime/linux-<架构>-<版本>-<变体>/irodori`（当前默认版本/变体来自源码）；同目录放它的配套共享库。`KONDREAM_IRODORI_BIN` 是覆盖入口；发行模式应要求相对工作区路径或明确验证其绝对路径仍在工作区内。应用当前请求 CUDA 后端；不能把 Vulkan/CPU 路径描述成已经支持。

## 桌面承载方案比较

| 方案 | Linux 依赖与窗口 | WSLg / 无图形会话 | WebGL、Live2D 与适配判断 |
|---|---|---|---|
| **pywebview：GTK + WebKitGTK** | Python 绑定加系统 GTK3、GObject introspection、WebKitGTK。pywebview 官方 Ubuntu 配方列出 `python3-gi`、`python3-gi-cairo`、`gir1.2-gtk-3.0`、`gir1.2-webkit2-4.1`；系统端还需匹配的 WebKitGTK 运行库。比捆绑 Chromium 的方案轻，但依赖发行版提供的 webview 版本。 | 原生 Linux 桌面需要可用 Wayland/X11 display；WSLg 可提供 Linux GUI 窗口，但没有 WSLg/图形会话时窗口不能创建。服务应继续提供无 GUI 的 headless 启动方式。 | WebKitGTK 是实际渲染器，WebGL、GPU 驱动、扩展和 Live2D 模型加载都必须实测。Python venv 与系统 `python3-gi` 的可见性/ABI 是安装设计风险。**候选二阶段方案，不宣称已通过。** |
| **系统浏览器承载本地 UI（推荐先行）** | 不加 pywebview/GTK 依赖；使用现有本地 HTTP 服务，浏览器由用户选择。保持 `127.0.0.1` 绑定，不开放到局域网。 | WSLg 可用于 Linux 浏览器窗口；也可以尝试从 Windows 浏览器访问 WSL 回环转发端口，但网络模式不同，须单独验收。无图形会话下服务/API 可以无头运行，UI 要由可达的图形浏览器承载。 | 可在目标浏览器上直接检查 WebGL；结果仍取决于浏览器、驱动和模型。`--open` 不应成为服务启动条件。系统浏览器的个人 profile/cache 由浏览器控制，项目不得重定向、清空或覆盖用户现有 profile；若“项目产生的所有浏览器缓存也必须在项目内”按字面执行，则须实现**独立且项目内的浏览器 profile**或另行明确缓存边界，再声称满足该要求。 |
| **Tauri + WebKitGTK** | Rust/Tauri 构建链；Linux 官方构建前置条件包括 `libwebkit2gtk-4.1-dev` 等系统开发依赖。可做本地原生窗口，但 KonDream Python API 仍需作为受管理 sidecar 启停。 | 与 GTK/WebKitGTK 一样需要可用 display；WSLg 仅是图形承载方式，不消除 headless 限制。 | 渲染仍是 WebKitGTK，不能解决未经验证的 WebGL/Live2D 风险。另需设计 sidecar 生命周期、回环安全、构建与许可证清单。仅在后续明确需要原生壳/发布流程时再比选。 |
| **Qt WebEngine 或 Electron** | Qt WebEngine 会引入 Qt/PySide 与 Chromium 组件；Electron 自带 Chromium/Node 运行时，安装体积和维护面更大。 | 同样需要图形会话；无 GUI 时仍只能运行后台服务。 | 浏览器引擎差异仍需实测。除非必须依赖 Chromium 特性并接受额外体积，否则不符合当前轻量目标。 |

**WebGL/WSLg 验证边界：** Microsoft 文档说明 WSL 2 可集成运行 X11/Wayland Linux GUI，并在安装匹配驱动时使用 vGPU/OpenGL 加速；这不能证明具体浏览器上的 WebGL、PixiJS 或 Cubism 模型加载正常。当前没有在 WSLg 或原生 Ubuntu 启动窗口、采集 WebGL renderer、加载角色模型或测试动画。因此所有这些能力仍是待验项。

## 发行格式评估

| 格式 | 适用性 | 主要约束与结论 |
|---|---|---|
| **通用源码/程序 tar 包** | **第一种发行候选。** 易放入用户指定的可写项目工作区，不需要 root，也不需要发行版专属安装器。 | 只装经过许可核对的应用源码/资源/第三方许可证和来源说明；不内置 venv、pip/uv cache、runtime、模型或授权不明素材。解压目录本身作为工作区，所有缓存、测试临时目录、日志和运行输出留在其中。需要 Python 3.12 及明确的依赖准备说明。 |
| **Debian/Ubuntu `.deb`** | Ubuntu 24.04 可作为后续受支持目标，声明系统 Python/WebKitGTK（如选择 pywebview）运行依赖和桌面入口。 | `/usr` 下的程序文件不能用作可写工作区。必须先实现显式工作区参数与路径验证；安装/卸载脚本不得联网取 runtime/模型，不得以 root 创建用户运行缓存。附 `debian/copyright`、来源/版本信息；项目当前非商业许可证需要先确认发行与 Debian 仓库类别，不能默认适合 Debian `main`。 |
| **AppImage** | 暂不推荐。 | 本项目第一阶段依赖外部系统浏览器，AppImage 的“一文件含运行依赖”优势有限；若内嵌 pywebview/GTK，还需处理 WebKitGTK、系统图形栈与兼容基线。AppImage 也有 FUSE/提取运行差异。数据和缓存仍须写到单独的用户指定工作区，不能写只读 AppImage 内。 |
| **Arch PKGBUILD / AUR** | 在 Ubuntu/通用包稳定后再评估。 | 需映射为 Arch Python/GI/WebKitGTK 直接依赖，提供可靠 source checksum/签名、测试依赖和许可证文件；不要在 `PKGBUILD` 里抓取模型或受限素材。AUR recipe 不自动解决项目的非商业许可与第三方再分发权限；需按 Arch 的自定义许可证规范记录，先经过权利审查。 |

### 固定目录与自备资源约定

对源码树或用户选定的可写工作区 `WORKSPACE`，建议保持如下边界（不要求把大资源装入发行包）：

```text
WORKSPACE/
├── .petservice/                         # 项目 venv；只在项目准备步骤创建
├── .cache/
│   ├── home/                            # 项目隔离 HOME；保留历史、偏好等数据
│   ├── pip/  uv/  tmp/  xdg/  pycache/  logs/
│   └── irodori/
│       ├── runtime/linux-<arch>-<version>-<variant>/irodori
│       └── runs/run-<id>/{cuda,tmp,logs}/
├── models/DACVAE/weights.pth            # 用户自备
├── outputs/<character-model>/...        # 用户自备语音权重/参考音频
└── live2d/<character>/models/...        # 用户自备且有权使用的角色资源
```

- 启动、测试、runtime child process 应把 `HOME`、`TMPDIR`、`TMP`、`TEMP`、`XDG_CACHE_HOME`、`PIP_CACHE_DIR`、`UV_CACHE_DIR`、`PYTHONPYCACHEPREFIX`、`CUDA_CACHE_PATH` 和日志目标约束到 `WORKSPACE` 内。补查 GTK/WebKit 等进程的 XDG 配置/数据目录和测试产生的临时文件，不能只检查 Python 主进程。
- 语音 runtime 按用户自行取得的 Linux 构建版本、架构和后端放入上述版本化 runtime 目录；同目录提供所需 `.so`。由项目前置该目录到子进程 `LD_LIBRARY_PATH`，保留离线模式，不自动从 GitHub/Hugging Face 下载。用 manifest 写明来源、版本、架构、SHA-256、上游许可证和所需 CUDA/驱动范围。
- 发行包不含语音模型、DACVAE 权重、角色语音参考音频、Live2D 模型或角色专有素材。用户按现有源码配置路径自行放置；若未来要改成单独资源根，必须显式配置并验证仍在工作区内。
- 浏览器本身的 cache/profile 是独立软件的用户数据。不得把清理脚本指向系统浏览器的默认 profile。若要对“所有缓存都在项目内”作严格保证，必须提供工作区内的应用专用 profile 并逐浏览器验证；在此之前将该条作为已知边界，不能声称默认浏览器路径完全满足。

## 许可证、更新与来源声明

- 根目录 `LICENSE` 是 KonDream 的非商业许可，要求再分发保留署名、版权声明、项目链接及许可全文；商业用途需书面授权。它不是可随意标注为 MIT/GPL 的通用许可证。发行和包仓库定位应先由权利人确认。
- 生成组件清单/SBOM，逐项归档版本、来源 URL、许可证文本、版权声明和是否打包。按实际组件提供 `NOTICE`/`THIRD-PARTY-NOTICES`；Debian 包随包提供 `debian/copyright`；Arch 包将对应精确许可证安装到 `/usr/share/licenses/<pkgname>/`。不要把项目许可证误套到第三方库或模型上。
- README 列出的 PixiJS、`@pixi/unsafe-eval`、pixi-live2d-display 分别保留其许可与来源；Live2D Cubism Core 是专有许可组件。确认再分发条款前，不把 Cubism Core、Live2D 角色模型、音视频及游戏素材放进通用发行包。只带许可证文件而省略其代码也不自动构成运行许可。
- Irodori runtime 与模型是分别授权的项目；即使某一 runtime 源码许可证允许分发，也仍按本项目边界由用户自备。用户自带文件的许可、来源、哈希由用户保存，KonDream 不复制或清理它们。
- 当前 web UI 挂入更新路由，`pet_voice/updater.py` 的安装逻辑包含 Windows 路径/`os.startfile` 假设。Linux 包应先禁用或实现 Linux 专属更新流程，避免界面误触后下载 Windows release 或产生工作区外文件；不把自动更新纳入首版。

## 推荐分阶段路线

1. **浏览器无语音原型**：完成正在并行中的 Linux loopback/no-voice 路径；默认无自动打开；确认 API、启动/停止和错误说明。模型与 GUI 缺失时能清楚告知。
2. **图形矩阵验证**：在原生 Ubuntu 24.04（桌面）和 WSLg 分别跑 system-browser；记录浏览器/内核、驱动、WebGL renderer、console/network 错误。只有在授权测试素材可用时才测试 Live2D 模型、贴图、动作、角色切换。另测纯 headless 服务和 WSL Windows-browser loopback 访问。
3. **runtime 与资源治理**：对用户自备 Irodori 二进制检查架构、动态库、实际 `/healthz` API、CUDA 驱动和模型路径；以离线条件验证。拆分“可清除 session/cache”和“保留用户 runtime/模型”的清理能力，再确认所有进程的缓存/日志仍位于工作区。
4. **原生桌面试验**：仅当产品确实需要单窗口时，在隔离分支做 pywebview GTK/WebKitGTK 原型，与浏览器版本在 WebGL、键盘输入、音频、窗口关闭/服务回收、无 display 下启动行为方面对比。若 WebKitGTK 不满足目标，再考虑 Tauri；不要因此默认转向 Electron。
5. **发行包**：先产出经许可审查的代码-only tar 包；确认 `--workspace` 后再制作 Ubuntu 24.04 `.deb`。Arch PKGBUILD 在对应 Arch clean build/check 后考虑。AppImage 仅在明确需要跨发行版单文件分发、且依赖与 workspace/cache 方案验证后重估。

## 风险及验收清单（全部待执行）

- [ ] Ubuntu 24.04 原生桌面与 WSLg 各自可启动；缺少 display 时后台模式可用、UI 错误可理解。
- [ ] `127.0.0.1` 外无法访问 API；从 Windows 浏览器访问 WSL 端口的适用网络模式已记录，不默认暴露到 LAN。
- [ ] 每个目标浏览器记录实际 WebGL renderer；验证 PixiJS 初始化、Live2D Core、授权测试模型、纹理/动作、角色切换和音频。不能只以页面加载或 `/health` 返回 200 作为通过。
- [ ] `WORKSPACE` 是唯一写入根：检查 venv、pip/uv、Python/GTK cache、CUDA/JIT cache、临时文件、日志、更新/解压 staging 和进程退出后的残留路径；覆盖 WSLg 与 headless。
- [ ] 停止后 cleanup 先预览目标并拒绝 symlink/路径逃逸；保留 `.cache/home`、用户提供的 runtime、`models/`、`outputs/`、`live2d/` 和任何已有数据。对无标记/预先存在文件做 sentinel 保留测试。
- [x] **runtime 清理阻断项已修复（依据 C 的变更与测试报告；本轮未独立复测）：** `--clean-managed` 默认不遍历或删除 runtime；C 新增的 `--clean-runtime` 默认仅 dry-run，只有显式传入 `--confirm-runtime-cleanup` 才会删除选定 runtime 目录。C 报告新增 runtime/model/reference 保留测试，voice 测试 49/49 通过。**默认清理边界：** `--clean-managed` 保留用户提供的 runtime、模型和参考音频；runtime 清理在 dry-run 时也不删除任何文件。确认执行专用清理前须核对目标路径；确认后会删除该 runtime 目录内的文件，但不会以该选项删除单独存放的模型或参考音频。
- [ ] 测试在项目内设置所有缓存/临时目录，不自动联网、不产生 `outputs` 以外的新状态；测试失败不得写成通过。
- [ ] `.tar`/`.deb`/AppImage/Arch 构件内容清单检查无模型、授权不明素材、runtime、凭证、缓存或测试数据；许可证/版权清单与实际文件逐一一致。安装与卸载不触碰用户 workspace 既有文件。
- [ ] Linux 发行禁用 Windows-only updater；任何 Linux 更新流程明确版本、目标格式、用户确认和工作区 staging/rollback。

## 调研参考

- 项目内：[README](../README.md)、[AGENTS.md](../AGENTS.md)、[Linux runtime 路径设计](../pet_voice/runtime_paths.py)、[Irodori runtime notice](../pet_voice/rust_runtime/NOTICE.txt)、[第三方许可证目录](../pet_voice/rust_runtime/licenses/)。这些并行中的实现和说明均须在合并后复核。
- [pywebview 安装与 Linux 依赖](https://pywebview.flowrl.com/guide/installation)；[pywebview 简介](https://pywebview.flowrl.com/guide)。
- [Microsoft：Run Linux GUI apps with WSL](https://learn.microsoft.com/en-us/windows/wsl/tutorials/gui-apps)。
- [Tauri v2：Linux prerequisites](https://v2.tauri.app/start/prerequisites/)。
- [MDN：WebGL API](https://developer.mozilla.org/en-US/docs/Web/API/WebGL_API)。
- [AppImage concepts](https://docs.appimage.org/introduction/concepts.html)；[AppImage/FUSE troubleshooting](https://docs.appimage.org/user-guide/troubleshooting/fuse.html)。
- [Debian Policy：source packages 与 `debian/copyright`](https://www.debian.org/doc/debian-policy/ch-source.html#s-debian-copyright)。
- [Arch package guidelines](https://wiki.archlinux.org/title/Arch_package_guidelines)；[PKGBUILD](https://wiki.archlinux.org/title/PKGBUILD)。
- [XDG Base Directory Specification](https://specifications.freedesktop.org/basedir/)。
