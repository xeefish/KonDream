from pathlib import Path
import json
import os
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pet_voice.runtime_paths import ensure_project_directory, select_runtime_monitor_binary

SERVICE_URL = os.getenv("PET_VOICE_SERVICE_URL", "http://127.0.0.1:8876")
MONITOR_OVERRIDE = "KONDREAM_IRODORI_MONITOR_BIN"
SWITCH_EXIT = 42


def _is_windows() -> bool:
    return os.name == "nt"


def _service_port() -> int:
    parsed = urllib.parse.urlsplit(SERVICE_URL)
    return parsed.port or 8876


def native_monitor_path() -> Path:
    system = "windows" if _is_windows() else "linux"
    return select_runtime_monitor_binary(system=system, root=ROOT)


def native_monitor_available(path: Path | None = None) -> bool:
    path = native_monitor_path() if path is None else Path(path)
    if not path.is_file():
        return False
    return _is_windows() or os.access(path, os.X_OK)


def reset_terminal():
    """Exit any leftover alternate screen buffer and clear stale TUI frames."""
    sys.stdout.write("\x1b[?1049l\x1b[?25h\x1b[0m\x1b[2J\x1b[H")
    sys.stdout.flush()


def run_rust_monitor(rust_port, monitor_path: Path | None = None):
    """Run the optional native monitor until exit or an engine transition."""
    monitor_path = native_monitor_path() if monitor_path is None else Path(monitor_path)
    if not native_monitor_available(monitor_path):
        raise FileNotFoundError(f"Rust monitor is unavailable: {monitor_path}")
    reset_terminal()
    kwargs = {"cwd": ROOT}
    kwargs["env"] = _child_environment()
    proc = subprocess.Popen([
        str(monitor_path), "--lang", "zh", "--url",
        f"http://127.0.0.1:{rust_port}", "--interval", "1000",
    ], **kwargs)
    try:
        while proc.poll() is None:
            time.sleep(0.8)
            try:
                h = request("/health")
            except (OSError, urllib.error.URLError):
                continue
            status = h.get("status")
            engine = h.get("engine")
            port = (h.get("runtime") or {}).get("rust_server_port")
            if engine == "cpu" or status in ("releasing", "loading", "warming") or (status == "ready" and port != rust_port):
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                reset_terminal()
                return SWITCH_EXIT
        reset_terminal()
        return proc.returncode or 0
    except KeyboardInterrupt:
        if proc.poll() is None:
            proc.terminate()
        reset_terminal()
        return 130


def _child_environment() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    python_paths = [ROOT]
    if _is_windows():
        bundled_site = ROOT / "Irodori-TTS/.venv/Lib/site-packages"
        if bundled_site.is_dir():
            python_paths.append(bundled_site)
    env["PYTHONPATH"] = os.pathsep.join(map(str, python_paths))
    if not _is_windows():
        paths = {
            "home": ".cache/home",
            "tmp": ".cache/tmp",
            "logs": ".cache/logs",
            "uv": ".cache/uv",
            "pip": ".cache/pip",
            "xdg_cache": ".cache/xdg-cache",
            "xdg_config": ".cache/xdg-config",
            "xdg_data": ".cache/xdg-data",
            "xdg_state": ".cache/xdg-state",
            "pycache": ".cache/pycache",
        }
        paths = {
            name: ensure_project_directory(ROOT, path, create=True)
            for name, path in paths.items()
        }
        if any(path is None for path in paths.values()):
            raise RuntimeError("Could not create project-local TUI directories")
        env.update(
            HOME=str(paths["home"]),
            TMPDIR=str(paths["tmp"]),
            TMP=str(paths["tmp"]),
            TEMP=str(paths["tmp"]),
            UV_CACHE_DIR=str(paths["uv"]),
            PIP_CACHE_DIR=str(paths["pip"]),
            XDG_CACHE_HOME=str(paths["xdg_cache"]),
            XDG_CONFIG_HOME=str(paths["xdg_config"]),
            XDG_DATA_HOME=str(paths["xdg_data"]),
            XDG_STATE_HOME=str(paths["xdg_state"]),
            PYTHONPYCACHEPREFIX=str(paths["pycache"]),
        )
    else:
        env["UV_CACHE_DIR"] = str(ROOT / ".uv-cache")
        state = ensure_project_directory(ROOT, ".cache/xdg-state", create=True)
        if state is None:
            raise RuntimeError("Could not create project-local XDG_STATE_HOME")
        env["XDG_STATE_HOME"] = str(state)
    return env


def _open_service_log(path: Path):
    path = Path(path)
    try:
        relative_parent = path.parent.relative_to(ROOT)
    except ValueError:
        raise RuntimeError(f"Refusing service log path outside project: {path}") from None
    logs = ensure_project_directory(ROOT, relative_parent, create=True)
    if logs is None or path.name != "voice_tui_service.log":
        raise RuntimeError(f"Refusing service log path outside project logs: {path}")
    if _is_windows():
        # Windows has no dir_fd variant of os.open; validate both the directory
        # chain and existing leaf immediately before opening it.
        resolved_parent = path.parent.resolve(strict=True)
        if resolved_parent != logs:
            raise RuntimeError(f"Refusing changed service log parent: {path.parent}")
        if path.is_symlink() or (
            getattr(path, "is_junction", None) and path.is_junction()
        ):
            raise OSError(f"Refusing unsafe service log file: {path}")
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            mode = None
        if mode is not None and not stat.S_ISREG(mode):
            raise OSError(f"Refusing unsafe service log file: {path}")
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)
        descriptor = os.open(path, flags, 0o600)
    else:
        # Walk from the project root with openat/no-follow, then open the leaf
        # relative to the pinned directory so replaced components cannot redirect it.
        directory_flags = (
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        )
        directory_fd = os.open(ROOT, directory_flags)
        try:
            for part in relative_parent.parts:
                next_fd = os.open(part, directory_flags, dir_fd=directory_fd)
                os.close(directory_fd)
                directory_fd = next_fd
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(path.name, flags, 0o600, dir_fd=directory_fd)
        finally:
            os.close(directory_fd)
    return os.fdopen(descriptor, "ab", buffering=0)


def run_cpu_monitor(auto_switch: bool = False):
    """Run Rich using this process's Python; auto-switch only with native monitor."""
    reset_terminal()
    command = [
        sys.executable, "-X", "utf8", "-B", "-u", "-m", "pet_voice.monitor",
        "--port", str(_service_port()),
    ]
    if auto_switch:
        command.append("--auto-switch")
    code = subprocess.call(command, cwd=ROOT, env=_child_environment())
    reset_terminal()
    return code


def request(path, payload=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        SERVICE_URL + path,
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
    )
    with urllib.request.urlopen(req, timeout=3) as response:
        return json.load(response)


def main():
    native_path = native_monitor_path()
    use_native_monitor = native_monitor_available(native_path)
    if os.name == "nt" and not use_native_monitor:
        raise SystemExit("TUI 或桌宠服务运行环境缺失；请检查项目文件。")

    service_process = None
    log_handle = None
    log_path = ROOT / ("outputs" if _is_windows() else ".cache/logs") / "voice_tui_service.log"
    try:
        try:
            health = request("/health")
        except (OSError, urllib.error.URLError):
            env = _child_environment()
            with _open_service_log(log_path) as log_handle:
                command = [
                    sys.executable, "-X", "utf8", "-B", "-u", "-m", "pet_voice.server",
                    "--no-open", "--port", str(_service_port()),
                ]
                kwargs = {
                    "cwd": ROOT,
                    "env": env,
                    "stdin": subprocess.DEVNULL,
                    "stdout": log_handle,
                    "stderr": subprocess.STDOUT,
                }
                if _is_windows():
                    kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                service_process = subprocess.Popen(command, **kwargs)
            print("正在启动桌宠语音服务并加载语音引擎…")
            health = None

        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            if service_process and service_process.poll() is not None:
                raise RuntimeError(f"桌宠服务已退出，日志：{log_path}")
            if health is None:
                try:
                    health = request("/health")
                except (OSError, urllib.error.URLError):
                    time.sleep(0.5)
                    continue
            if health.get("service") != "pet-voice-v1":
                raise RuntimeError(f"{_service_port()} 端口由其他服务占用。")
            if health.get("voice_enabled") is False:
                raise RuntimeError("当前服务通过 --no-voice 禁用了语音监控。")
            status = health.get("status")
            if status == "idle":
                request("/v1/wake", {})
                health = None
                print("正在唤醒桌宠语音引擎…")
            elif status == "ready":
                break
            elif status == "error":
                raise RuntimeError(health.get("error") or "桌宠语音服务初始化失败。")
            else:
                health = None
                time.sleep(0.5)
        else:
            raise TimeoutError(f"等待语音引擎就绪超时，请检查 {log_path}。")

        mode = "原生 / Rich" if use_native_monitor else "Python Rich"
        print(f"语音引擎已就绪，正在打开监控 TUI（{mode}）。退出 TUI 不会关闭桌宠服务。")
        while True:
            try:
                h = request("/health")
            except (OSError, urllib.error.URLError):
                time.sleep(0.8)
                continue
            status = h.get("status")
            engine = h.get("engine")
            port = (h.get("runtime") or {}).get("rust_server_port")
            if use_native_monitor and status == "ready" and engine == "rust" and port:
                code = run_rust_monitor(port, native_path)
            else:
                code = run_cpu_monitor(auto_switch=use_native_monitor)
            if code != SWITCH_EXIT:
                return code
            if not use_native_monitor:
                return 1
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"启动 TUI 失败：{exc}", file=sys.stderr)
        return 1
    finally:
        if log_handle:
            log_handle.close()


if __name__ == "__main__":
    raise SystemExit(main())
