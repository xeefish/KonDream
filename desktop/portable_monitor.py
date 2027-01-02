"""Attach to a desktop service; Linux source mode uses the Python monitor."""
from pathlib import Path
import os
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools import start_voice_tui as tui


def _linux_port() -> int:
    if len(sys.argv) >= 2 and sys.argv[1].isdigit():
        port = int(sys.argv[1])
    else:
        port = tui._service_port()
    if not 1 <= port <= 65535:
        raise ValueError("Invalid port")
    return port


def _linux_main() -> int:
    port = _linux_port()
    tui.SERVICE_URL = f"http://127.0.0.1:{port}"
    from pet_voice import monitor
    return monitor.watch(port, auto_switch=False)


def _windows_main() -> int:
    if len(sys.argv) >= 2 and sys.argv[1].isdigit():
        port = int(sys.argv[1])
    else:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
        port_file = base / "KonDreamDesktop/port.txt"
        if not port_file.is_file():
            port_file = base / "YinqiDesktop/port.txt"
        port = int(port_file.read_text())
    if not 1 <= port <= 65535:
        raise ValueError("Invalid port")
    tui.SERVICE_URL = f"http://127.0.0.1:{port}"
    while True:
        state = tui.request("/health")
        if state.get("service") != "pet-voice-v1":
            raise ValueError("Wrong service")
        native = (state.get("runtime") or {}).get("rust_server_port")
        if state["status"] == "ready" and native:
            code = tui.run_rust_monitor(native)
        else:
            code = tui.run_cpu_monitor(auto_switch=tui.native_monitor_available())
        if code != tui.SWITCH_EXIT:
            return code


def main() -> int:
    return _windows_main() if os.name == "nt" else _linux_main()


if __name__ == "__main__":
    if os.name == "nt":
        sys.path.insert(0, str(ROOT / "Irodori-TTS/.venv/Lib/site-packages"))
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as exc:
        print("请先打开 KonDream 主窗口。", exc)
        raise SystemExit(1) from None
