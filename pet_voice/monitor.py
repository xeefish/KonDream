"""Read-only dashboard styled to match the native Rust Irodori TTS Monitor."""

import argparse
import http.client
import json
import math
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

import psutil
from rich import box
from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text


STATUS = {
    "idle": ("模型未加载", "yellow"),
    "releasing": ("释放模型中", "yellow"),
    "loading": ("加载模型中", "yellow"),
    "warming": ("正在预热", "yellow"),
    "error": ("加载失败", "bold red"),
    "offline": ("未连接", "bold red"),
}
RESULT = {"done": "完成", "interrupted": "打断", "timeout": "超时", "error": "失败"}
EMOTION = {"neutral": "自然", "gentle": "温柔", "playful": "俏皮", "happy": "开心", "surprised": "惊讶"}
STAGES = [
    (("predict_duration",), "Duration", "#5ce1e6"),
    (("sample", "sample_rf"), "RF / Flow", "#6aa8ff"),
    (("decode", "decode_latent"), "DACVAE", "#c084fc"),
]
BORDER = "#3b4c73"


def poll(conn):
    try:
        conn.request("GET", "/health?monitor=true")
        response = conn.getresponse()
        state = json.loads(response.read())
        if response.status == 200 and state.get("service") == "pet-voice-v1":
            return state
    except (OSError, http.client.HTTPException, ValueError, AttributeError):
        pass
    conn.close()
    return dict(status="offline", active=False)


def _gpu_number(value: str) -> float | None:
    value = value.strip()
    if not value or value.upper() in {"N/A", "NA", "NOT SUPPORTED", "[N/A]"}:
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def gpu_stats(exe):
    if not exe:
        return None
    try:
        fields = "utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw"
        out = subprocess.check_output(
            [exe, "--id=0", "--query-gpu=" + fields, "--format=csv,noheader,nounits"],
            text=True, stderr=subprocess.DEVNULL, timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        values = [value.strip() for value in out.strip().split(",")]
        if len(values) != 5:
            return None
        load, used, total, temp, watts = (_gpu_number(value) for value in values)
        return dict(load=load, used=used, total=total, temp=temp, watts=watts)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None

def dot_bar(ratio, width=28, color="#6aa8ff"):
    ratio = max(0.0, min(1.0, float(ratio)))
    filled = int(round(width * ratio))
    t = Text()
    t.append("━" * filled, style=color)
    t.append("·" * (width - filled), style="#3a455e")
    return t


def speed_text(turn):
    if not turn or turn.get("cached") or not turn.get("synthesis_ms") or not turn.get("audio_s"):
        return "—"
    return f"{turn['audio_s'] * 1000 / turn['synthesis_ms']:.2f}x"


def fmt_uptime(seconds):
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def build_header(state, port, started_at):
    status = state.get("status", "offline")
    info = state.get("runtime") or {}
    engine = state.get("engine") or info.get("backend", "")
    active = bool(state.get("active"))
    p = state.get("progress")

    if active:
        label, color = ("解码中" if p and p["step"] == p["steps"] else "采样中"), "#34d399"
    elif status == "ready":
        label, color = "空闲", "#2dd4bf"
    else:
        label, color = STATUS.get(status, ("等待中", "yellow"))

    top = Text()
    top.append(" ◆ IRODORI ", style="bold #5ce1e6")
    top.append("/  ", style="#5b6a88")
    top.append("TTS MONITOR", style="bold #9fb0cc")
    top.append("   ● ", style=color)
    top.append(label, style=f"bold {color}")
    top.append(f"      http://127.0.0.1:{port}", style="#8aa0c2")
    top.append(f"      {time.strftime('%H:%M:%S')}", style="#6b7e9c")

    mode_tag = "CPU" if engine == "cpu" else "RUST" if engine == "rust" else "LOCAL"
    threads = info.get("threads", "—")
    precision = (info.get("cpu_mode") or info.get("precision") or "—").upper()
    rate = info.get("sample_rate", 48000)

    sub = Text()
    if engine == "cpu":
        sub.append(f" {mode_tag} · {threads}T", style="bold #e2e8f0")
    else:
        sub.append(f" {mode_tag} · CUDA #{info.get('device', 0)}", style="bold #e2e8f0")
    sub.append(f"     {precision}", style="#9fb0cc")
    sub.append(f"     {rate} Hz", style="#9fb0cc")
    if state.get("character"):
        sub.append(f"     {state['character']}", style="#7dd3fc")
    sub.append(f"     ↑ {fmt_uptime(time.monotonic() - started_at)}", style="#6b7e9c")

    return Panel(Group(top, sub), box=box.ROUNDED, border_style=BORDER, padding=(0, 1))


def build_status_panel(state, proc_cpu, proc_rss, sys_cpu, mem_used, mem_total, mem_pct, gpu):
    lines = Table.grid(expand=True, padding=(0, 1))
    lines.add_column(width=11, style="#9fb0cc")
    lines.add_column(ratio=1)
    lines.add_column(width=10, justify="right", style="#e2e8f0")
    lines.add_column(width=7, justify="right", style="#6b7e9c")

    lines.add_row("Sys CPU", dot_bar(sys_cpu / 100.0, 26, "#5ce1e6"), f"{sys_cpu:5.1f}%", "")
    lines.add_row("Sys RAM", dot_bar(mem_pct / 100.0, 26, "#6aa8ff"), f"{mem_used:4.1f}G", f"{mem_pct:4.0f}%")
    if proc_rss is not None:
        rss_ratio = min(1.0, proc_rss / max(1.0, mem_total * 1024))
        lines.add_row("Worker CPU", dot_bar(min(1.0, proc_cpu / 100.0), 26, "#c084fc"), f"{proc_cpu:5.0f}%", "")
        lines.add_row("Worker RSS", dot_bar(rss_ratio, 26, "#38bdf8"), f"{proc_rss:5.0f}M", "")
    if gpu is not None:
        load = gpu.get("load")
        used = gpu.get("used")
        temperature = gpu.get("temp")
        load_bar = (
            dot_bar(load / 100.0, 26, "#34d399")
            if load is not None else Text("N/A", style="#6b7e9c")
        )
        used_text = f"{used:4.0f}M" if used is not None else "N/A"
        temp_text = f"{temperature:.0f}°C" if temperature is not None else "N/A"
        lines.add_row("GPU 0", load_bar, used_text, temp_text)

    p = state.get("progress")
    current = state.get("current")
    footer = Text()
    if p and p.get("steps"):
        ratio = p["step"] / p["steps"]
        footer.append(" 采样进度  ", style="#9fb0cc")
        footer.append_text(dot_bar(ratio, 22, "#2dd4bf"))
        footer.append(f"  {p['step']}/{p['steps']} 步 (第 {p['index'] + 1} 句)", style="bold #2dd4bf")
    elif current:
        footer.append(
            f" 本轮处理中 · {current['chars']} 字符 · {current['steps']} 步 · {EMOTION.get(current['emotion'], '自然')}",
            style="#5ce1e6",
        )
    else:
        info = state.get("runtime") or {}
        load_s = float(info.get("load_s") or info.get("startup_s") or ((info.get("setup_ms") or 0) / 1000.0))
        warm_s = float(info.get("warmup_s") or 0)
        cached_n = len(state.get("cached_phrases", []))
        footer.append(
            f" 加载 {load_s:.2f}s   预热 {warm_s:.2f}s   缓存短句 {cached_n} 条",
            style="#6b7e9c",
        )

    return Panel(Group(lines, Text(""), footer), title="设备与资源", title_align="left",
                 box=box.ROUNDED, border_style=BORDER, padding=(0, 1))


def build_last_turn_panel(state):
    current, recent = state.get("current"), state.get("recent", [])
    detail = current or (recent[0] if recent else None)
    grid = Table.grid(expand=True, padding=(0, 1))
    grid.add_column(style="#9fb0cc", width=10)
    grid.add_column(style="bold #e2e8f0", justify="right")

    if not detail:
        return Panel(Text("暂无合成记录", style="#6b7e9c"), title="最近一轮", title_align="left",
                     box=box.ROUNDED, border_style=BORDER, padding=(0, 1))

    title = "当前轮次" if current else "上轮统计"
    grid.add_row("合成耗时", f"{detail['synthesis_ms']:.0f} ms")
    grid.add_row("音频时长", f"{detail['audio_s']:.2f} s")
    grid.add_row("实时倍速", speed_text(detail))
    grid.add_row("总用时", f"{detail['elapsed_s']:.2f} s")
    grid.add_row("步数 / 语气", f"{detail['steps']} · {EMOTION.get(detail['emotion'], '自然')}")
    grid.add_row("末句种子", str(detail["seed"]) if detail.get("seed") is not None else "—")
    grid.add_row("缓存命中", f"{detail['cached']} 句")

    return Panel(grid, title=title, title_align="left",
                 box=box.ROUNDED, border_style=BORDER, padding=(0, 1))


def build_stages_panel(state):
    current, recent = state.get("current"), state.get("recent", [])
    detail = current or (recent[0] if recent else None)
    stages = (detail or {}).get("stages_ms") or {}
    stage_vals = [
        (label, color, next((float(stages[k]) for k in keys if stages.get(k) is not None), 0.0))
        for keys, label, color in STAGES
    ]
    total = sum(val for _, _, val in stage_vals)

    table = Table.grid(expand=True, padding=(0, 1))
    table.add_column(width=12, style="#9fb0cc")
    table.add_column(ratio=1)
    table.add_column(width=11, justify="right", style="#5ce1e6")
    table.add_column(width=8, justify="right", style="#c084fc")

    if total > 0:
        for label, color, val in stage_vals:
            ratio = val / total
            table.add_row(label, dot_bar(ratio, 40, color), f"{val:6.2f} ms", f"{ratio * 100:5.1f}%")
    else:
        table.add_row("阶段数据", Text("等待下一轮合成完成后显示", style="#6b7e9c"), "", "")

    return Panel(table, title="阶段耗时", title_align="left",
                 box=box.ROUNDED, border_style=BORDER, padding=(0, 1))


def build_history_panel(state):
    recent = state.get("recent", [])
    table = Table(box=None, expand=True, padding=(0, 1), show_edge=False, header_style="bold #7c90b2")
    for title in ("时间", "结果", "句数", "字符", "步数", "合成", "音频", "倍速", "缓存"):
        table.add_column(title, justify="right" if title != "时间" else "left", no_wrap=True)
    if recent:
        for row in recent[:5]:
            ok = row["result"] == "done"
            table.add_row(
                time.strftime("%H:%M:%S", time.localtime(row["ended_at"])),
                RESULT.get(row["result"], row["result"]),
                f"{row['done']}/{row['total']}",
                str(row["chars"]),
                str(row["steps"]),
                f"{row['synthesis_ms']:.0f} ms",
                f"{row['audio_s']:.2f} s",
                speed_text(row),
                str(row["cached"]),
                style="#34d399" if ok else "#fbbf24",
            )
    else:
        table.add_row("—", "暂无", "—", "—", "—", "—", "—", "—", "—", style="#6b7e9c")
    return Panel(table, title="最近 5 轮 · 最新在上", title_align="left",
                 box=box.ROUNDED, border_style=BORDER, padding=(0, 1))


def make_layout(state, port, started_at, metrics, auto_switch=False):
    layout = Layout()
    layout.split_column(
        Layout(name="header", size=4),
        Layout(name="middle", size=9),
        Layout(name="stages", size=5),
        Layout(name="history", minimum_size=7),
        Layout(name="footer", size=1),
    )
    layout["middle"].split_row(
        Layout(name="status", ratio=3),
        Layout(name="last", ratio=2),
    )
    layout["header"].update(build_header(state, port, started_at))
    layout["status"].update(build_status_panel(state, *metrics))
    layout["last"].update(build_last_turn_panel(state))
    layout["stages"].update(build_stages_panel(state))
    layout["history"].update(build_history_panel(state))
    switching = "Rust ↔ CPU 自动切换   " if auto_switch else ""
    layout["footer"].update(
        Text(f" {switching}Ctrl+C 退出监视（不关闭桌宠服务）", style="#6b7e9c")
    )
    return layout


def sample_metrics(state, gpu):
    mem = psutil.virtual_memory()
    sys_cpu = psutil.cpu_percent()
    mem_used = (mem.total - mem.available) / 2**30
    mem_total = mem.total / 2**30
    mem_pct = mem.percent
    proc_cpu = 0.0
    proc_rss = None
    info = state.get("runtime") or {}
    pids = []
    for key in ("rust_server_pid", "worker_pid"):
        pid = info.get(key)
        if pid and pid not in pids:
            pids.append(pid)
    if pids:
        rss_total = 0.0
        seen_any = False
        for pid in pids:
            try:
                proc = psutil.Process(pid)
                proc_cpu += proc.cpu_percent()
                rss_total += proc.memory_info().rss / 2**20
                seen_any = True
            except psutil.Error:
                pass
        if seen_any:
            proc_rss = rss_total
    return (proc_cpu, proc_rss, sys_cpu, mem_used, mem_total, mem_pct, gpu)


def watch(port, once=False, auto_switch=False):
    console = Console()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    smi = shutil.which("nvidia-smi")
    started_at = time.monotonic()
    psutil.cpu_percent()
    try:
        with ThreadPoolExecutor(max_workers=1) as worker:
            pending = worker.submit(gpu_stats, smi) if smi else None
            if once:
                state = poll(conn)
                time.sleep(0.1)
                gpu = pending.result() if pending else None
                console.print(make_layout(state, port, started_at, sample_metrics(state, gpu), auto_switch))
                return 0
            gpu = None
            metrics = (0.0, None, 0.0, 0.0, 1.0, 0.0, None)
            next_gpu, next_sys = time.monotonic() + 2, 0.0
            with Live(console=console, auto_refresh=False, screen=True) as live:
                while True:
                    state = poll(conn)
                    if (
                        auto_switch
                        and state.get("status") == "ready"
                        and state.get("engine") == "rust"
                        and (state.get("runtime") or {}).get("rust_server_port")
                    ):
                        return 42
                    now = time.monotonic()
                    if pending and pending.done():
                        gpu, pending = pending.result(), None
                    if smi and not pending and now >= next_gpu:
                        pending = worker.submit(gpu_stats, smi)
                        next_gpu = now + 2
                    if now >= next_sys:
                        metrics = sample_metrics(state, gpu)
                        next_sys = now + 0.8
                    live.update(make_layout(state, port, started_at, metrics, auto_switch), refresh=True)
                    time.sleep(0.08 if state.get("active") else 0.25 if state.get("status") == "ready" else 0.6)
    except KeyboardInterrupt:
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8876)
    parser.add_argument("--once", action="store_true", help="打印一次状态后退出")
    parser.add_argument("--auto-switch", action="store_true", help="切回 Rust 引擎时返回 42 交由启动器切回原生 TUI")
    args = parser.parse_args()
    raise SystemExit(watch(args.port, args.once, args.auto_switch))
