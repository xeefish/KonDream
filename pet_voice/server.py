"""Loopback-only TTS API. The event loop owns turns; one worker owns CUDA."""

import argparse
import asyncio
import base64
import inspect
import json
import logging
import os
import re
import secrets
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Literal
from urllib.parse import unquote

import uvicorn
from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles

from .bgm_store import (
    MAX_BGM_BYTES, add_builtin_bgm, count_hidden_builtins, delete_bgm,
    get_custom_bgm, list_bgms, list_hidden_builtins, restore_builtin_bgms,
    save_bgm_order, save_custom_bgm,
)
from .chat import close_clients as close_chat_clients, router as chat_router
from .characters import (
    ALL_OUTFITS, CHAR_ID_RE, CHARACTERS, DEFAULT_CANNED, DEFAULT_CHARACTER,
    CharacterId, character_catalog, get_character, get_outfit_label,
)
from .compact_model import cleanup_compact_safetensors
from .engine import Voice as RustVoice, prefetch_character_assets
from .engine_types import CPU_STEPS, DEFAULT_STEPS, ROOT, RUST_STEPS, STEPS, VALID_ENGINES, Interrupted
from .prefs_store import RuntimePrefs, load_prefs, merge_prefs, save_prefs
from .runtime_paths import ensure_project_directory
from .socket_api import voice_socket
from .turns import (
    EMOTIONS, MAX_SEGMENTS, MAX_TURN, Turn, canonical_tts_pieces, edge_silence, join_pause,
    mouth_track, polish_pcm, speech_rms, validate_text, wrap_wav,
)
from .voice_cache import DiskVoiceCache, VoiceCacheKey
from .voice_pool import VoicePool, configured_max_resident
from .updater import update_router

LOG = logging.getLogger("uvicorn.error")
STATIC = Path(__file__).with_name("web")
AVATAR = ROOT / "live2d"
OUTFITS = ALL_OUTFITS
CANNED = DEFAULT_CANNED
MAX_TRANSCRIPT_BYTES = 2 * 1024 * 1024
Emotion = Literal["neutral", "happy", "gentle", "playful", "surprised"]


class Delta(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str = Field(default="", max_length=MAX_TURN)
    final: bool = True


class Input(Delta):
    engine: Literal["rust", "cpu"] | None = None
    steps: int | None = None
    seed: int | None = Field(default=None, ge=0, le=2147483000)
    emotion: Emotion = "neutral"

    @field_validator("steps")
    @classmethod
    def check_steps(cls, value):
        if value is not None and value not in STEPS:
            raise ValueError(f"steps must be one of {STEPS}")
        return value

    @model_validator(mode="after")
    def check_engine_steps(self):
        if self.steps is not None:
            if self.engine == "cpu" and self.steps not in CPU_STEPS:
                raise ValueError(f"cpu steps must be one of {CPU_STEPS}")
            if self.engine == "rust" and self.steps not in RUST_STEPS:
                raise ValueError(f"rust steps must be one of {RUST_STEPS}")
        return self


class PrefsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    character: CharacterId | None = None
    engine: Literal["rust", "cpu"] | None = None
    voice_steps: int | None = None
    ui_language: Literal["zh-CN", "en", "ja"] | None = None
    chat_model: Literal["deepseek-flash", "gemini-3.5-flash-lite"] | None = None
    voice_volume: int | None = Field(default=None, ge=0, le=150)
    ui_volume: int | None = Field(default=None, ge=0, le=100)
    live2d_fps: Literal[0, 30, 50, 60, 120] | None = None
    live2d_aa: bool | None = None
    avatar_zoom: float | None = Field(default=None, ge=0.7, le=1.8)
    outfits: dict[str, str] | None = None
    bgm_mode: Literal["single", "list", "shuffle"] | None = None
    bgm_volume: int | None = Field(default=None, ge=0, le=100)
    bgm_enabled: bool | None = None
    bgm_track: str | None = Field(default=None, max_length=256)

    @field_validator("voice_steps")
    @classmethod
    def check_voice_steps(cls, value):
        if value is not None and value not in STEPS:
            raise ValueError(f"voice_steps must be one of {STEPS}")
        return value


class Desktop:
    PREWARM_IDLE_DELAY_S = 15.0
    PREWARM_INTER_PIECE_DELAY_S = 1.5

    def __init__(
        self,
        factory,
        *,
        disk_cache: DiskVoiceCache | None = None,
        max_resident: int | None = None,
        preferred_steps: int | None = None,
    ):
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="voice")
        self.factory = factory
        self.engine = "rust"
        self.character = "fubuki"
        self.switch_lock = asyncio.Lock()
        self.disk_cache = disk_cache
        self.pool = VoicePool(max_resident=max_resident)
        self._warm_state: dict[tuple[str, str], tuple[dict, dict, int]] = {}
        self.cache = {}
        self._preferred_steps = preferred_steps
        self.default_steps = DEFAULT_STEPS
        self.cache_steps = DEFAULT_STEPS
        self.active = None
        self.phase = "loading"
        self.info = {}
        self.error = None
        self.progress = None
        self.expiry = None
        self.recent = deque(maxlen=5)
        self.trim_handle = None
        self.release_task = None
        self._prewarm_task: asyncio.Task | None = None
        self._prewarm_cancel: threading.Event | None = None
        self._prewarmed_done: set[tuple[str, str]] = set()
        self.voice = None

    @staticmethod
    def _close_voices(voices) -> None:
        seen = set()
        for voice in voices:
            if voice is None or id(voice) in seen:
                continue
            seen.add(id(voice))
            close = getattr(voice, "close", None)
            if close:
                try:
                    close()
                except Exception:
                    LOG.exception("Error closing voice instance")

    def _cacheable_phrases(self) -> set[str]:
        spec = get_character(self.character)
        sources = list(spec.canned_phrases)
        if spec.greeting_ja:
            sources.append(spec.greeting_ja)
        sources.extend(spec.welcome_back_ja)
        phrases: set[str] = set()
        for text in sources:
            if not text:
                continue
            phrases.add(text)
            for piece in canonical_tts_pieces(text):
                if piece:
                    phrases.add(piece)
        return phrases

    def _cancel_prewarm(self) -> None:
        cancel_ev = self._prewarm_cancel
        self._prewarm_cancel = None
        if cancel_ev is not None:
            cancel_ev.set()
        task = self._prewarm_task
        self._prewarm_task = None
        if task and not task.done():
            task.cancel()

    def _start_prewarm(self) -> None:
        self._cancel_prewarm()
        if self.disk_cache is None or self.phase != "ready":
            return
        if (self.engine, self.character) in self._prewarmed_done:
            return
        cancel_ev = threading.Event()
        self._prewarm_cancel = cancel_ev
        self._prewarm_task = asyncio.create_task(
            self._prewarm_greetings(self.character, self.engine, cancel_ev)
        )

    def _synthesize_idle(
        self,
        piece: str,
        steps: int,
        char_id: str,
        engine: str,
        cancel_ev: threading.Event,
    ):
        if (
            cancel_ev.is_set()
            or self.phase != "ready"
            or self.active is not None
            or self.character != char_id
            or self.engine != engine
            or self.voice is None
        ):
            return None
        try:
            return self.voice.synthesize(piece, steps=steps, seed=3000, cancel=cancel_ev)[0]
        except Interrupted:
            return None

    async def _prewarm_greetings(
        self,
        char_id: str,
        engine: str,
        cancel_ev: threading.Event,
    ) -> None:
        try:
            await asyncio.sleep(self.PREWARM_IDLE_DELAY_S)
            if (
                cancel_ev.is_set()
                or self.phase != "ready"
                or self.active is not None
                or self.character != char_id
                or self.engine != engine
                or self.voice is None
                or self.disk_cache is None
            ):
                return
            spec = get_character(char_id)
            raw_lines: list[str] = []
            if spec.greeting_ja:
                raw_lines.append(spec.greeting_ja)
            raw_lines.extend(spec.welcome_back_ja)
            pieces: list[str] = []
            seen: set[str] = set()
            for line in raw_lines:
                for piece in canonical_tts_pieces(line):
                    if piece and piece not in seen:
                        seen.add(piece)
                        pieces.append(piece)
            loop = asyncio.get_running_loop()
            for piece in pieces:
                if (
                    cancel_ev.is_set()
                    or self.phase != "ready"
                    or self.active is not None
                    or self.character != char_id
                    or self.engine != engine
                    or self.voice is None
                ):
                    return
                if piece in self.cache:
                    continue
                key = self._cache_key(piece, self.cache_steps, "neutral", None)
                if key is not None:
                    hit = self.disk_cache.get(key)
                    if hit is not None:
                        self.cache[piece] = hit
                        warm_entry = self._warm_state.get((engine, char_id))
                        if warm_entry is not None:
                            warm_entry[0][piece] = hit
                        continue
                clip = await loop.run_in_executor(
                    self.worker,
                    self._synthesize_idle,
                    piece,
                    self.cache_steps,
                    char_id,
                    engine,
                    cancel_ev,
                )
                if clip is None:
                    return
                if (
                    self.phase == "ready"
                    and self.character == char_id
                    and self.engine == engine
                ):
                    self.cache[piece] = clip
                    warm_entry = self._warm_state.get((engine, char_id))
                    if warm_entry is not None:
                        warm_entry[0][piece] = clip
                    if key is not None:
                        self.disk_cache.put(key, clip)
                if cancel_ev.is_set():
                    return
                if self.PREWARM_INTER_PIECE_DELAY_S > 0:
                    await asyncio.sleep(self.PREWARM_INTER_PIECE_DELAY_S)
                    if cancel_ev.is_set():
                        return
            if (
                not cancel_ev.is_set()
                and self.phase == "ready"
                and self.character == char_id
                and self.engine == engine
            ):
                self._prewarmed_done.add((engine, char_id))
        except asyncio.CancelledError:
            return
        except Exception:
            LOG.exception("Background greeting prewarm failed")

    def _model_mtime_ns(self) -> int:
        spec = get_character(self.character)
        for path in (spec.voice_model, spec.voice_model.parent / "compact.safetensors"):
            try:
                if path.is_file():
                    return path.stat().st_mtime_ns
            except OSError:
                continue
        return 0

    def _cache_key(
        self,
        text: str,
        steps: int,
        emotion: str = "neutral",
        seed: int | None = None,
    ) -> VoiceCacheKey | None:
        if self.disk_cache is None or self.voice is None:
            return None
        spec = get_character(self.character)
        return VoiceCacheKey(
            engine_revision=str(self.voice.info.get("engine_revision") or self.engine),
            character=self.character,
            adapter=str(self.voice.info.get("adapter") or spec.voice_adapter),
            model_mtime_ns=self._model_mtime_ns(),
            steps=steps,
            emotion=emotion,
            seed=seed,
            text=text,
        )

    def _trim(self):
        if self.voice and hasattr(self.voice, "trim"):
            self.info.update(self.voice.trim() or {})

    def _trim_idle(self):
        self.trim_handle = None
        if not self.active and self.phase == "ready":
            self.worker.submit(self._trim)

    def _release(self):
        voices = self.pool.clear()
        if self.voice is not None:
            voices.append(self.voice)
        self._close_voices(voices)
        self.voice = None
        self.cache.clear()
        self._warm_state.clear()
        self._prewarmed_done.clear()

    async def release(self):
        if self.phase == "idle":
            return
        if self.active or self.phase not in ("ready", "error"):
            raise HTTPException(409, "请等加载或合成结束后再释放模型。")
        self.phase = "releasing"
        self._cancel_prewarm()
        if self.trim_handle:
            self.trim_handle.cancel()
            self.trim_handle = None
        await asyncio.get_running_loop().run_in_executor(self.worker, self._release)
        self.info = {}
        self.error = None
        self.phase = "idle"

    def _selected_steps(self, fallback):
        allowed = CPU_STEPS if self.engine == "cpu" else RUST_STEPS
        return self._preferred_steps if self._preferred_steps in allowed else fallback

    def _load(self):
        start = time.perf_counter()
        # VRAM safety red line: when max_resident == 1, close any old instance BEFORE loading new.
        if self.pool.max_resident == 1:
            old_voices = self.pool.clear()
            if self.voice is not None:
                old_voices.append(self.voice)
            self._close_voices(old_voices)
            self.voice = None
            self._warm_state.clear()
        self.cache.clear()
        voice = self.factory()
        self.voice = voice
        self.phase = "warming"
        voice.warmup()
        self.default_steps = self._selected_steps(voice.info.get("default_steps", DEFAULT_STEPS))
        self.cache_steps = self.default_steps

        spec = get_character(self.character)
        cacheable = self._cacheable_phrases()
        if self.disk_cache is not None:
            for text in cacheable:
                key = self._cache_key(text, self.cache_steps, "neutral", None)
                if key is not None:
                    hit = self.disk_cache.get(key)
                    if hit is not None:
                        self.cache[text] = hit

        warmup_clip = getattr(voice, "warmup_clip", None)
        if isinstance(warmup_clip, tuple) and len(warmup_clip) == 3:
            w_text, w_steps, w_clip = warmup_clip
            if w_steps == self.cache_steps and w_text in cacheable and w_text not in self.cache:
                self.cache[w_text] = w_clip
                if self.disk_cache is not None:
                    key = self._cache_key(w_text, self.cache_steps, "neutral", None)
                    if key is not None:
                        self.disk_cache.put(key, w_clip)

        if spec.canned_phrases:
            first_phrase = spec.canned_phrases[0]
            if first_phrase not in self.cache:
                clip = voice.synthesize(first_phrase, self.cache_steps, 3000)[0]
                self.cache[first_phrase] = clip
                if self.disk_cache is not None:
                    key = self._cache_key(first_phrase, self.cache_steps, "neutral", None)
                    if key is not None:
                        self.disk_cache.put(key, clip)

        self.info = {**voice.info, "startup_s": round(time.perf_counter() - start, 2)}
        self._trim()
        pool_key = (self.engine, self.character)
        evicted = self.pool.put_warm(pool_key, voice)
        self._close_voices(evicted)
        self._warm_state[pool_key] = (dict(self.cache), dict(self.info), self.cache_steps)
        if len(self._warm_state) > self.pool.max_resident:
            valid_keys = set(self.pool._entries.keys())
            for stale_key in list(self._warm_state.keys()):
                if stale_key not in valid_keys:
                    self._warm_state.pop(stale_key, None)

    async def boot(self):
        try:
            await asyncio.get_running_loop().run_in_executor(self.worker, self._load)
            self.phase = "ready"
            LOG.info("Voice ready %s", self.info)
            self._start_prewarm()
        except Exception as exc:
            self.phase = "error"
            self.error = str(exc)
            LOG.exception("Could not initialize voice")

    def begin(self, data, *, single=False):
        if data.engine and data.engine != self.engine:
            raise HTTPException(409, "推理引擎已被切换，请重新选择。")
        if self.phase != "ready":
            raise HTTPException(503, "语音引擎尚未就绪，请查看 /health。")
        steps = self.default_steps if data.steps is None else data.steps
        turn = Turn(steps, data.seed, data.emotion)
        try:
            if single:
                validate_text(data.text)
                if not data.final or not any(c.isalnum() for c in data.text) or len(data.text) > 80:
                    raise ValueError("单次请求需要 1～80 字的完整台词。长文本请使用 /v1/turns。")
                turn.length, turn.received = len(data.text), 1
                turn.final = turn.attached = True
            else:
                turn.feed(data.text, data.final)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if self.active:
            self.finish(self.active)
        self._cancel_prewarm()
        self.active = turn
        if not single:
            # A browser can close between POST and opening the response stream.
            self.expiry = asyncio.get_running_loop().call_later(45, self._expire, turn)
        return turn

    def _expire(self, turn):
        if self.active is turn and not turn.attached:
            self.finish(turn)

    def find(self, uid):
        if not self.active or self.active.id != uid:
            raise HTTPException(404, "该轮已结束或被替换。")
        return self.active

    def finish(self, turn, result="interrupted"):
        turn.cancel()
        if self.active is turn:
            self.recent.appendleft(dict(turn.metrics(), result=result, ended_at=time.time()))
            if self.expiry:
                self.expiry.cancel()
                self.expiry = None
            self.active = None
            if getattr(self.voice, "accelerator", getattr(self.voice, "cuda", False)):
                if self.trim_handle:
                    self.trim_handle.cancel()
                self.trim_handle = asyncio.get_running_loop().call_later(8, self._trim_idle)
            if self.phase == "ready":
                self._start_prewarm()

    def _generate(self, turn, text, index):
        if turn.stop.is_set():
            raise Interrupted()

        def progress(done, total):
            self.progress = (turn.id, index, done, total)

        if turn.seed is None:
            if turn.base_seed is None:
                turn.base_seed = secrets.randbelow(2**31 - MAX_SEGMENTS)
            seed = turn.base_seed
        else:
            seed = turn.seed + index
        marked = EMOTIONS[turn.emotion] + text
        try:
            return self.voice.synthesize(
                marked, steps=turn.steps, seed=seed, cancel=turn.stop, progress=progress
            )[0]
        finally:
            self.progress = None

    async def clip(self, turn, text, index):
        can_cache = (
            turn.seed is None and turn.steps == self.cache_steps
            and turn.emotion == "neutral"
        )
        if can_cache and text in self.cache:
            clip = self.cache[text]
            cached = True
        else:
            cacheable = can_cache and text in self._cacheable_phrases()
            cache_key = None
            hit = None
            if cacheable and self.disk_cache is not None:
                cache_key = self._cache_key(text, self.cache_steps, "neutral", None)
                if cache_key is not None:
                    hit = self.disk_cache.get(cache_key)
            if hit is not None:
                self.cache[text] = hit
                clip = hit
                cached = True
            else:
                clip = await asyncio.get_running_loop().run_in_executor(
                    self.worker, self._generate, turn, text, index
                )
                cached = False
                if cacheable:
                    self.cache[text] = clip
                    if self.disk_cache is not None and cache_key is not None:
                        self.disk_cache.put(cache_key, clip)
        if turn.stop.is_set():
            raise Interrupted()
        return clip, cached

    async def events(self, turn):
        index = 0
        previous, trailing = "", 0
        target_rms = None
        result = "interrupted"
        try:
            async for text in turn.pieces():
                clip, cached = await self.clip(turn, text, index)
                pcm = clip.wav[44:]
                if index == 0:
                    target_rms = speech_rms(pcm, clip.sample_rate) or None
                polished = polish_pcm(pcm, clip.sample_rate, target_rms=target_rms if index else None)
                wav = wrap_wav(clip.wav, polished)
                if index:
                    wav = join_pause(previous, trailing, wav, clip.sample_rate)
                previous = text
                trailing = edge_silence(polished, clip.sample_rate, tail=True)
                seconds = (len(wav)-44)/(2*clip.sample_rate)
                turn.record_clip(clip, cached, seconds)
                yield encode_event(
                    "audio", index=index, text=text, emotion=turn.emotion, steps=turn.steps,
                    sample_rate=clip.sample_rate, seconds=seconds, seed=clip.seed,
                    synthesis_ms=0 if cached else clip.ms, cached=cached,
                    mouth_hz=50, mouth=mouth_track(wav),
                    wav_base64=base64.b64encode(wav).decode("ascii"),
                )
                index += 1
            result = "done"
            yield encode_event("done", count=index)
        except Interrupted:
            yield encode_event("interrupted")
        except TimeoutError:
            result = "timeout"
            yield encode_event("error", message="等待下一段文字超时。")
        except Exception:
            result = "error"
            LOG.exception("Synthesis failed")
            yield encode_event("error", message="合成失败，请查看服务窗口。")
        finally:
            self.finish(turn, result)


def encode_event(kind, **data):
    return (json.dumps({"type": kind, **data}, ensure_ascii=False) + "\n").encode()


def _open_local_browser(url: str) -> bool:
    try:
        opened = webbrowser.open(url)
    except Exception as exc:
        print(f"无法自动打开浏览器（{exc}）。请手动访问：{url}", file=sys.stderr, flush=True)
        return False
    if not opened:
        print(f"无法自动打开浏览器。请手动访问：{url}", file=sys.stderr, flush=True)
        return False
    return True


def _is_windows() -> bool:
    return os.name == "nt"


def _path_is_link(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        return bool(is_junction and is_junction())
    except OSError:
        return True


def _path_without_symlinks(path: Path) -> Path:
    """Resolve an existing path only after checking each component for links."""
    absolute = Path(path).absolute()
    for component in reversed((*absolute.parents, absolute)):
        if _path_is_link(component):
            raise RuntimeError(f"Refusing symlink or junction in TUI path: {component}")
    return absolute.resolve(strict=True)


def _checked_project_root(root: Path) -> Path:
    resolved = _path_without_symlinks(Path(root))
    if not stat.S_ISDIR(resolved.stat().st_mode):
        raise RuntimeError(f"TUI project root is not a directory: {resolved}")
    return resolved


def _checked_project_directory(root: Path, relative: str) -> Path:
    project_root = _checked_project_root(root)
    candidate = project_root / relative
    resolved = _path_without_symlinks(candidate)
    try:
        resolved.relative_to(project_root)
    except ValueError as exc:
        raise RuntimeError(f"TUI directory escapes project root: {candidate}") from exc
    if not stat.S_ISDIR(resolved.stat().st_mode):
        raise RuntimeError(f"TUI path is not a directory: {resolved}")
    return resolved


def _checked_project_file(root: Path, relative: str) -> Path:
    project_root = _checked_project_root(root)
    relative_path = Path(relative)
    if relative_path.is_absolute() or any(part in {"", ".", ".."} for part in relative_path.parts):
        raise RuntimeError(f"Invalid project-relative TUI file: {relative}")
    parent_rel = str(relative_path.parent)
    parent = project_root if parent_rel == "." else _checked_project_directory(project_root, parent_rel)
    candidate = parent / relative_path.name
    resolved = _path_without_symlinks(candidate)
    try:
        resolved.relative_to(project_root)
    except ValueError as exc:
        raise RuntimeError(f"TUI script escapes project root: {candidate}") from exc
    if not stat.S_ISREG(resolved.stat().st_mode):
        raise RuntimeError(f"TUI script is not a regular file: {resolved}")
    return resolved


def _checked_regular_file(path: Path) -> Path:
    resolved = _path_without_symlinks(Path(path))
    if not stat.S_ISREG(resolved.stat().st_mode):
        raise RuntimeError(f"TUI runtime is not a regular file: {resolved}")
    return resolved


def _linux_tui_environment(root: Path, port: int) -> dict[str, str]:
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
    resolved = {
        name: ensure_project_directory(root, path, create=True)
        for name, path in paths.items()
    }
    if any(path is None for path in resolved.values()):
        raise RuntimeError("Could not create project-local TUI directories")
    env = os.environ.copy()
    env.update(
        PYTHONUTF8="1",
        PYTHONPATH=str(root),
        PET_VOICE_SERVICE_URL=f"http://127.0.0.1:{port}",
        HOME=str(resolved["home"]),
        TMPDIR=str(resolved["tmp"]),
        TMP=str(resolved["tmp"]),
        TEMP=str(resolved["tmp"]),
        UV_CACHE_DIR=str(resolved["uv"]),
        PIP_CACHE_DIR=str(resolved["pip"]),
        XDG_CACHE_HOME=str(resolved["xdg_cache"]),
        XDG_CONFIG_HOME=str(resolved["xdg_config"]),
        XDG_DATA_HOME=str(resolved["xdg_data"]),
        XDG_STATE_HOME=str(resolved["xdg_state"]),
        PYTHONPYCACHEPREFIX=str(resolved["pycache"]),
    )
    return env


def _unix_socket_available(path: Path) -> bool:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(0.2)
            connection.connect(str(path))
        return True
    except OSError:
        return False


def _linux_graphical_session_available(env: dict[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    wayland = env.get("WAYLAND_DISPLAY", "").strip()
    runtime_dir = env.get("XDG_RUNTIME_DIR", "").strip()
    if wayland:
        path = Path(wayland)
        if not path.is_absolute() and runtime_dir:
            path = Path(runtime_dir) / path
        if path.is_absolute() and _unix_socket_available(path):
            return True

    display = env.get("DISPLAY", "").strip()
    if display.startswith(":") or display.startswith("unix:"):
        number = display.rsplit(":", 1)[-1].split(".", 1)[0]
        if number.isdecimal():
            socket_name = f"X{number}"
            if any(_unix_socket_available(path) for path in (
                Path("/tmp/.X11-unix") / socket_name,
                Path("/mnt/wslg/.X11-unix") / socket_name,
            )):
                return True
    return False


def _linux_tui_launch(root: Path, port: int):
    root = _checked_project_root(root)
    script = _checked_project_file(root, "tools/start_voice_tui.py")
    env = _linux_tui_environment(root, port)
    env_keys = (
        "HOME", "TMPDIR", "TMP", "TEMP", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
        "XDG_CACHE_HOME", "PIP_CACHE_DIR", "UV_CACHE_DIR", "PYTHONPYCACHEPREFIX",
        "PYTHONPATH", "PYTHONUTF8", "PET_VOICE_SERVICE_URL",
    )
    manual_argv = [
        "env",
        *(f"{key}={env[key]}" for key in env_keys),
        sys.executable,
        "-B",
        "-X",
        "utf8",
        "-u",
        str(script),
    ]
    manual = shlex.join(manual_argv)
    if not _linux_graphical_session_available():
        return None, None, manual, "no_graphical_session"

    terminal_prefixes = (
        ("x-terminal-emulator", ("-e",)),
        ("gnome-terminal", ("--",)),
        ("konsole", ("-e",)),
        ("xterm", ("-e",)),
        ("kitty", ("--",)),
        ("alacritty", ("-e",)),
        ("foot", ("-e",)),
        ("wezterm", ("start", "--")),
    )
    child = [sys.executable, "-B", "-X", "utf8", "-u", str(script)]
    for name, prefix in terminal_prefixes:
        executable = shutil.which(name)
        if executable:
            return [executable, *prefix, *child], env, manual, None
    return None, None, manual, "no_terminal"


def make_app(
    factory=RustVoice,
    *,
    open_url=None,
    chat_only=False,
    no_voice: bool = False,
    factories=None,
    initial="rust",
    initial_character: str = DEFAULT_CHARACTER,
    persist_prefs: bool = False,
    disk_cache: DiskVoiceCache | None = None,
    max_resident: int | None = None,
):
    @asynccontextmanager
    async def lifespan(app):
        app.state.prefs = load_prefs() if persist_prefs else RuntimePrefs(
            character=initial_character,
            engine=initial,
        )
        desk = app.state.desk = Desktop(
            factory,
            disk_cache=disk_cache,
            max_resident=max_resident,
            preferred_steps=app.state.prefs.voice_steps if persist_prefs else None,
        )
        desk.engine = initial
        desk.character = initial_character
        if no_voice:
            desk.phase = "idle"
            desk.loading = None
        else:
            desk.phase = "loading"
            desk.loading = asyncio.create_task(desk.boot())

        async def open_player():
            await asyncio.sleep(0.75)
            await asyncio.to_thread(_open_local_browser, open_url)

        browser = asyncio.create_task(open_player()) if open_url else None
        try:
            yield
        finally:
            if browser:
                browser.cancel()
            if desk.active:
                desk.finish(desk.active)
            desk._cancel_prewarm()
            if desk.loading:
                await desk.loading
            if desk.release_task and not desk.release_task.done():
                await desk.release_task
            if desk.trim_handle:
                desk.trim_handle.cancel()
            await asyncio.get_running_loop().run_in_executor(desk.worker, desk._release)
            desk.worker.shutdown(wait=True, cancel_futures=True)
            for spec in CHARACTERS.values():
                cleanup_compact_safetensors(spec.voice_model, session_exit=True)
            await close_chat_clients()

    app = FastAPI(title="桌宠语音", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.include_router(chat_router)
    app.include_router(update_router())
    app.mount("/live2d", StaticFiles(directory=STATIC / "live2d"), name="live2d")
    app.mount("/theme", StaticFiles(directory=STATIC / "theme"), name="theme")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        origin = request.headers.get("origin")
        if origin and origin != "http://" + request.headers.get("host", ""):
            return JSONResponse({"detail": "仅允许本机同源访问。"}, status_code=403)
        if ((request.method == "PUT" and request.url.path.startswith("/chat/history/"))
                or (request.method == "POST" and request.url.path == "/chat/memory/summarize")):
            length = request.headers.get("content-length", "")
            if not length.isdecimal() or len(length) > 7 or int(length) > MAX_TRANSCRIPT_BYTES:
                return JSONResponse({"detail": "对话内容过大。"}, status_code=413)
            if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
                return JSONResponse({"detail": "需要 application/json。"}, status_code=415)
        elif request.method == "POST":
            length = request.headers.get("content-length", "")
            if request.url.path == "/bgm/upload":
                if not length.isdecimal() or int(length) <= 0 or int(length) > MAX_BGM_BYTES:
                    return JSONResponse({"detail": "音频文件最大为 25 MB，请提供有效 Content-Length。"}, status_code=413)
                ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
                if not (ctype == "application/octet-stream" or ctype.startswith("audio/")):
                    return JSONResponse({"detail": "请使用 audio/* 或 application/octet-stream 上传音频。"}, status_code=415)
            else:
                if not length.isdecimal() or len(length) > 5 or int(length) > 16384:
                    return JSONResponse({"detail": "请求体最大为 16 KiB，请提供 Content-Length。"}, status_code=413)
                if request.headers.get("content-type", "").split(";")[0] != "application/json":
                    return JSONResponse({"detail": "需要 application/json。"}, status_code=415)
        response = await call_next(request)
        assets = request.url.path.startswith(("/avatar/", "/live2d/", "/theme/"))
        response.headers["Cache-Control"] = "private, no-cache" if assets else "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        wasm = "script-src 'self' 'wasm-unsafe-eval'; " if request.url.path == "/" else ""
        response.headers["Content-Security-Policy"] = wasm + (
            "default-src 'self'; media-src 'self' blob:; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    @app.get("/avatar/服装配置索引.json")
    async def outfits(character: str = "fubuki"):
        if not CHAR_ID_RE.fullmatch(character):
            raise HTTPException(400, "无效的角色标识。")
        models_root = AVATAR / character / "models"
        if not models_root.is_dir() and character == "fubuki":
            models_root = AVATAR / "models"
        files = sorted(models_root.glob("*/*.model3.json"), key=lambda p: p.name) if models_root.is_dir() else []
        items = []
        for p in files:
            stem = p.name.split(".")[0]
            label = get_outfit_label(character, stem)
            if not label:
                info_file = p.parent / "服装信息.json"
                if info_file.is_file():
                    try:
                        label = json.loads(info_file.read_text(encoding="utf-8")).get("服装名称")
                    except Exception:
                        label = None
            items.append({"服装": label or stem, "模型配置": p.relative_to(AVATAR).as_posix()})
        return items

    @app.get("/avatar/{asset:path}")
    async def avatar(asset: str):
        path = (AVATAR / asset).resolve()
        if (not path.is_relative_to(AVATAR.resolve()) or not path.is_file()
                or not path.name.endswith((".model3.json", ".moc3", ".png", ".physics3.json",
                                           ".motion3.json", ".exp3.json"))):
            raise HTTPException(404)
        return FileResponse(path)

    @app.get("/")
    async def home():
        return FileResponse(STATIC / "chat.html")

    @app.get("/chat.js")
    async def chat_script():
        return FileResponse(STATIC / "chat.js", media_type="text/javascript")

    @app.get("/chat.css")
    async def chat_css():
        return FileResponse(STATIC / "chat.css", media_type="text/css")

    @app.post("/v1/open-tui")
    async def open_tui(request: Request):
        if no_voice:
            raise HTTPException(409, "语音监控在 --no-voice 模式下不可用。")
        client_host = request.client.host if request.client else None
        if client_host not in (None, "127.0.0.1", "::1", "localhost"):
            raise HTTPException(403, "仅允许本机请求打开监控 TUI。")
        port = request.url.port or 8876
        try:
            root = _checked_project_root(ROOT)
        except (OSError, RuntimeError) as exc:
            raise HTTPException(409, f"TUI 项目目录不安全或不可用：{exc}") from None

        if _is_windows():
            try:
                portable = _checked_project_file(root, "portable_monitor.py")
            except FileNotFoundError:
                portable = None
            try:
                dev_tui = _checked_project_file(root, "tools/start_voice_tui.py")
            except FileNotFoundError:
                dev_tui = None
            try:
                state_dir = ensure_project_directory(root, ".cache/xdg-state", create=True)
                if state_dir is None:
                    raise RuntimeError("Could not create project-local XDG_STATE_HOME")
            except (OSError, RuntimeError) as exc:
                raise HTTPException(409, f"TUI XDG_STATE_HOME 路径不安全或不可用：{exc}") from None
            env = dict(os.environ, XDG_STATE_HOME=str(state_dir))
            flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
            if portable is not None:
                portable_py = root.parent / "runtime" / "python.exe"
                try:
                    py_exe = str(_checked_regular_file(portable_py))
                except FileNotFoundError:
                    py_exe = sys.executable
                except (OSError, RuntimeError) as exc:
                    raise HTTPException(409, f"便携 Python 路径不安全或不可用：{exc}") from None
                cmd = [py_exe, "-E", "-s", "-B", "-X", "utf8", "-u", str(portable), str(port)]
            elif dev_tui is not None:
                env.update(
                    PYTHONUTF8="1",
                    PYTHONPATH=str(root),
                    PET_VOICE_SERVICE_URL=f"http://127.0.0.1:{port}",
                )
                cmd = [sys.executable, "-B", "-X", "utf8", "-u", str(dev_tui)]
            else:
                raise HTTPException(404, "未找到 TUI 监控启动脚本。")
            try:
                subprocess.Popen(cmd, cwd=root, env=env, creationflags=flags)
            except OSError as exc:
                raise HTTPException(500, f"无法启动监控 TUI：{exc}") from None
            return {"ok": True}

        try:
            cmd, env, manual, reason = _linux_tui_launch(root, port)
        except FileNotFoundError:
            raise HTTPException(404, "未找到 TUI 监控启动脚本。") from None
        except (OSError, RuntimeError, ValueError) as exc:
            raise HTTPException(409, f"TUI 启动路径不安全或不可用：{exc}") from None
        if cmd is None:
            messages = {
                "no_graphical_session": "未检测到可用的图形显示会话。",
                "no_terminal": "已检测到图形会话，但未找到可用的终端模拟器。",
            }
            return JSONResponse(status_code=409, content={
                "ok": False,
                "reason": reason,
                "message": messages.get(reason, "监控 TUI 无法自动启动。"),
                "manual_command": manual,
            })
        try:
            subprocess.Popen(cmd, cwd=root, env=env)
        except OSError as exc:
            return JSONResponse(status_code=500, content={
                "ok": False,
                "reason": "launch_failed",
                "message": f"无法发起监控 TUI 启动：{exc}",
                "manual_command": manual,
            })
        return {
            "ok": True,
            "mode": "launch-requested",
            "confirmed_open": False,
            "port": port,
            "manual_command": manual,
        }

    def _bind_factory(factory, character: str):
        try:
            sig = inspect.signature(factory)
        except (TypeError, ValueError):
            return factory
        params = list(sig.parameters.values())
        if any(p.name == "character" or p.kind is inspect.Parameter.VAR_KEYWORD for p in params):
            return lambda: factory(character=character)
        if not params:
            return factory
        positional = [
            p for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        if len(positional) == 1 and positional[0].name != "cpu":
            return lambda: factory(character)
        return factory

    @app.get("/v1/prefs")
    async def get_prefs():
        return asdict(app.state.prefs)

    @app.put("/v1/prefs")
    async def put_prefs(body: PrefsUpdate):
        updates = body.model_dump(exclude_none=True)
        if persist_prefs:
            try:
                app.state.prefs = save_prefs(strict=True, **updates)
            except OSError:
                raise HTTPException(500, "设置写入失败，请检查磁盘空间和写入权限。") from None
        else:
            app.state.prefs = merge_prefs(app.state.prefs, **updates)
        desk = app.state.desk
        desk._preferred_steps = app.state.prefs.voice_steps
        desk.default_steps = desk._selected_steps(desk.info.get("default_steps", DEFAULT_STEPS))
        return asdict(app.state.prefs)

    @app.get("/v1/characters")
    async def list_characters():
        return {
            "items": character_catalog(AVATAR),
            "default": DEFAULT_CHARACTER,
            "active": app.state.desk.character,
        }

    @app.post("/v1/prefetch")
    async def prefetch(character: CharacterId):
        """Warm OS file cache for an upcoming character switch."""
        queued = prefetch_character_assets(character)
        return {"queued": queued, "character": character}

    @app.post("/v1/wake")
    async def wake(
        engine: Literal["rust", "cpu"] | None = None,
        character: CharacterId | None = None,
    ):
        if no_voice:
            raise HTTPException(409, "语音合成已通过 --no-voice 禁用；请使用支持的语音运行环境。")
        desk = app.state.desk
        async with desk.switch_lock:
            desk._cancel_prewarm()
            if desk.release_task and not desk.release_task.done():
                await asyncio.shield(desk.release_task)
            target_engine = engine or desk.engine
            target_character = character or desk.character
            switched = target_engine != desk.engine or target_character != desk.character
            if switched:
                if not factories or target_engine not in factories:
                    if target_engine != desk.engine:
                        raise HTTPException(409, "此入口不支持切换，请使用主聊天入口。")
                if desk.loading and not desk.loading.done():
                    await asyncio.shield(desk.loading)
                if desk.active:
                    desk.finish(desk.active)
                desk._cancel_prewarm()
                pool_key = (target_engine, target_character)
                warm = desk.pool.get_warm(pool_key)
                if warm is not None:
                    desk.voice = warm
                    desk.engine = target_engine
                    desk.character = target_character
                    state = desk._warm_state.get(pool_key)
                    if state is not None:
                        cached_map, info_map, cache_steps = state
                        desk.cache = dict(cached_map)
                        desk.info = dict(info_map)
                        # Existing clips keep their original sampling count.
                        desk.default_steps = desk._selected_steps(info_map.get("default_steps", DEFAULT_STEPS))
                        desk.cache_steps = cache_steps
                    desk.error = None
                    desk.phase = "ready"
                    desk._start_prewarm()
                else:
                    if desk.pool.max_resident == 1:
                        desk.release_task = asyncio.create_task(desk.release())
                        await asyncio.shield(desk.release_task)
                    else:
                        if desk.trim_handle:
                            desk.trim_handle.cancel()
                            desk.trim_handle = None
                        desk.cache.clear()
                        desk.info = {}
                        desk.error = None
                        desk.phase = "idle"
                    desk.engine = target_engine
                    desk.character = target_character
                # A warm hit must also change what gets rebuilt after release.
                if factories and target_engine in factories:
                    desk.factory = _bind_factory(factories[target_engine], target_character)
            if desk.phase == "idle":
                desk.phase = "loading"
                desk.loading = asyncio.create_task(desk.boot())
            if switched:
                if persist_prefs:
                    app.state.prefs = save_prefs(character=desk.character, engine=desk.engine)
                else:
                    app.state.prefs = merge_prefs(app.state.prefs, character=desk.character, engine=desk.engine)
            return {"status": desk.phase, "engine": desk.engine, "character": desk.character}

    @app.post("/v1/release")
    async def release():
        desk = app.state.desk
        if desk.release_task is None or desk.release_task.done():
            desk.release_task = asyncio.create_task(desk.release())
        await asyncio.shield(desk.release_task)
        return {"status": desk.phase}

    @app.get("/studio")
    async def studio():
        return FileResponse(STATIC / "index.html")

    @app.get("/icon.svg")
    async def icon():
        return FileResponse(STATIC / "icon.svg", media_type="image/svg+xml")

    @app.get("/app.js")
    async def script():
        return FileResponse(STATIC / "app.js", media_type="text/javascript")

    @app.get("/steps.js")
    async def steps_script():
        return FileResponse(STATIC / "steps.js", media_type="text/javascript")

    @app.get("/ui_sfx.js")
    async def ui_sfx_script():
        return FileResponse(STATIC / "ui_sfx.js", media_type="text/javascript")

    @app.get("/bgm.js")
    async def bgm_script():
        return FileResponse(STATIC / "bgm.js", media_type="text/javascript")

    def _bgm_payload(items=None):
        themes = {}
        for spec in CHARACTERS.values():
            music = spec.theme_music(STATIC / "theme" / "bgm")
            themes[spec.id] = f"/theme/bgm/{music.name}" if music else None
        return {
            "theme_urls": themes,
            **{f"{key}_theme_url": url for key, url in themes.items()},
            "items": list_bgms() if items is None else items,
            "removed_builtins": list_hidden_builtins(),
            "hidden_builtins": count_hidden_builtins(),
        }

    @app.get("/bgm/list")
    async def bgm_list():
        return _bgm_payload()

    @app.put("/bgm/order")
    async def bgm_order(request: Request):
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "无效的 JSON 请求。") from None
        ids = body.get("ids") if isinstance(body, dict) else None
        if not isinstance(ids, list) or len(ids) > 100 or not all(isinstance(x, str) for x in ids):
            raise HTTPException(422, "排序参数格式不正确。")
        try:
            items = save_bgm_order(ids)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return _bgm_payload(items)

    @app.post("/bgm/add")
    async def bgm_add(request: Request):
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "无效的 JSON 请求。") from None
        bgm_id = body.get("id") if isinstance(body, dict) else None
        if not isinstance(bgm_id, str) or not bgm_id.strip():
            raise HTTPException(422, "请指定有效的曲目 ID。")
        try:
            items = add_builtin_bgm(bgm_id.strip())
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        return _bgm_payload(items)

    @app.post("/bgm/restore")
    async def bgm_restore():
        items = restore_builtin_bgms()
        return _bgm_payload(items)

    @app.post("/bgm/upload")
    async def bgm_upload(request: Request):
        raw_name = unquote(request.headers.get("x-bgm-name", ""))
        raw = await request.body()
        if not raw or len(raw) > MAX_BGM_BYTES:
            raise HTTPException(413, "音频文件大小需在 1 字节至 25 MB 之间。")
        try:
            return save_custom_bgm(raw_name, raw)
        except OverflowError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/bgm/file/{bgm_id}")
    async def bgm_file(bgm_id: str):
        found = get_custom_bgm(bgm_id)
        if not found:
            raise HTTPException(404)
        path, media_type = found
        return FileResponse(path, media_type=media_type)

    @app.delete("/bgm/{bgm_id}")
    async def bgm_delete(bgm_id: str):
        return {"deleted": delete_bgm(bgm_id)}

    @app.get("/style.css")
    async def css():
        return FileResponse(STATIC / "style.css", media_type="text/css")

    @app.get("/health")
    async def health(monitor: bool = False):
        desk = app.state.desk
        progress = desk.progress
        if progress and desk.active and progress[0] == desk.active.id:
            progress = dict(index=progress[1], step=progress[2], steps=progress[3])
        else:
            progress = None
        state = dict(
            service="pet-voice-v1", voice_enabled=not no_voice,
            status=desk.phase, error=desk.error, runtime=desk.info,
            engine=desk.engine, character=desk.character,
            default_steps=desk.default_steps, cache_steps=desk.cache_steps, cached_phrases=list(desk.cache),
            progress=progress, active=desk.active is not None, engines=VALID_ENGINES,
        )

        if monitor:
            state.update(current=desk.active.metrics() if desk.active else None, recent=list(desk.recent))
        return state

    @app.websocket("/v1/voice")
    async def voice(websocket: WebSocket):
        await voice_socket(websocket, app.state.desk, Input, Delta)

    @app.post("/local/shutdown")
    async def shutdown(request: Request):
        if request.headers.get("origin") or request.headers.get("x-pet-voice") != "stop":
            raise HTTPException(403, "请使用本机停止脚本。")
        desk = app.state.desk
        if desk.active:
            desk.finish(desk.active)
        app.state.server.should_exit = True
        return {"stopping": True}

    @app.post("/v1/turns")
    async def begin(data: Input):
        turn = app.state.desk.begin(data)
        return dict(id=turn.id, stream=f"/v1/turns/{turn.id}/stream")

    @app.post("/v1/turns/{uid}/text")
    async def append(uid: str, delta: Delta):
        turn = app.state.desk.find(uid)
        try:
            turn.feed(delta.text, delta.final)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return dict(accepted=turn.received, final=turn.final)

    @app.get("/v1/turns/{uid}/stream")
    async def stream(uid: str):
        desk = app.state.desk
        turn = desk.find(uid)
        if turn.attached:
            raise HTTPException(409, "此轮已有播放客户端。")
        turn.attached = True
        return StreamingResponse(desk.events(turn), media_type="application/x-ndjson")

    @app.delete("/v1/turns/{uid}")
    async def interrupt(uid: str):
        desk = app.state.desk
        if desk.active and desk.active.id == uid:
            desk.finish(desk.active)
        return Response(status_code=204)

    @app.post("/v1/speech")
    async def speech(data: Input, request: Request):
        desk = app.state.desk
        turn = desk.begin(data, single=True)
        task = asyncio.create_task(desk.clip(turn, data.text.strip(), 0))
        result = "interrupted"
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=0.08)
                if not task.done() and await request.is_disconnected():
                    turn.cancel()
            clip, cached = await task
            turn.record_clip(clip, cached, clip.seconds)
            result = "done"
            headers = {
                "X-Seed": str(clip.seed), "X-Duration-Seconds": str(clip.seconds),
                "X-Synthesis-Ms": str(0 if cached else clip.ms), "X-Cached": str(int(cached)),
            }
            return Response(clip.wav, media_type="audio/wav", headers=headers)
        except Interrupted as exc:
            raise HTTPException(409, "本轮已被打断。") from exc
        except Exception:
            result = "error"
            raise
        finally:
            desk.finish(turn, result)
            if not task.done():
                task.cancel()

    return app


def main():
    import http.client
    import importlib.util

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=8876, type=int)
    parser.add_argument("--chat", action="store_true", help="Open the chat page")
    parser.add_argument("--no-voice", action="store_true",
                        help="Serve web and chat routes without initializing voice inference")
    parser.add_argument("--eager", action="store_true", help="Do not capture CUDA graphs")
    parser.add_argument("--cpu-fast", action="store_true", help="CPU-only oneDNN INT8 inference")
    parser.add_argument("--threads", type=int, choices=range(1, 21), help="CPU inference threads")
    parser.add_argument("--legacy", action="store_true", help="Use the previous full model path (GPU backup only)")
    parser.add_argument("--gpu-backup", action="store_true", help="Use the isolated Python/CUDA backup engine")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--open", action=argparse.BooleanOptionalAction, default=False,
                      help="Open the local player on startup")
    mode.add_argument("--stop", action="store_true", help="Stop this local voice service")
    args = parser.parse_args()
    if args.cpu_fast and "cpu" not in VALID_ENGINES:
        parser.error("--cpu-fast is only available on Windows")
    url = f"http://127.0.0.1:{args.port}/"
    if not args.chat:
        url += "studio"
    conn = http.client.HTTPConnection("127.0.0.1", args.port, timeout=3)
    try:
        conn.request("GET", "/health")
        response = conn.getresponse()
        if response.status != 200 or json.loads(response.read(16384)).get("service") != "pet-voice-v1":
            raise SystemExit(f"Port {args.port} is occupied by another service")
        if args.stop:
            conn.request("POST", "/local/shutdown", body=b"{}",
                         headers={"Content-Type": "application/json", "X-Pet-Voice": "stop"})
            if conn.getresponse().status != 200:
                raise SystemExit("Shutdown failed")
        elif args.open:
            _open_local_browser(url)
        else:
            print(f"Voice service is already running at {url}")
        return
    except ConnectionRefusedError:
        if args.stop:
            print("Voice service is already stopped")
            return
    finally:
        conn.close()

    sys.path.insert(0, str(ROOT / ".petdeps"))
    if importlib.util.find_spec("websockets") is None:
        raise SystemExit("Missing .petdeps/websockets. See README.md for the install command.")
    from .worker import create_engine_instance
    import os

    prefs = load_prefs()

    def create_voice(cpu=False, character="fubuki"):
        return create_engine_instance(
            cpu=cpu,
            threads=args.threads or min(20, os.cpu_count() or 4),
            eager=args.eager,
            legacy=args.legacy,
            gpu_backup=args.gpu_backup,
            character=character,
        )

    initial = "cpu" if args.cpu_fast else prefs.engine
    initial_character = prefs.character
    factories = {
        "rust": lambda character="fubuki": create_voice(False, character),
        "cpu": lambda character="fubuki": create_voice(True, character),
    }
    factories = {name: factories[name] for name in VALID_ENGINES}
    app = make_app(
        lambda: factories[initial](character=initial_character),
        open_url=url if args.open else None,
        chat_only=args.chat,
        no_voice=args.no_voice,
        factories=None if args.gpu_backup else factories,
        initial=initial,
        initial_character=initial_character,
        persist_prefs=True,
        disk_cache=DiskVoiceCache(),
        max_resident=configured_max_resident(),
    )
    config = uvicorn.Config(
        app, host="127.0.0.1", port=args.port, ws="websockets-sansio",
        ws_max_size=16384, ws_per_message_deflate=False, access_log=False,
        proxy_headers=False, timeout_graceful_shutdown=2,
    )
    app.state.server = uvicorn.Server(config)
    app.state.server.run()


if __name__ == "__main__":
    main()

