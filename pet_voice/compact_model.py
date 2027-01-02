"""Portable BF16-compact safetensors expansion and cleanup helpers."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

from .engine_types import ROOT

_CHUNK_BYTES = 8 * 1024 * 1024
_EXPANSION_MARKER_SUFFIX = ".kondream-expanded"
_PARTIAL_MARKER_SUFFIX = ".kondream-managed"
_EXPANSION_MARKER_PENDING = "KonDream compact model expansion pending v1\n"
_DEFAULT_FUBUKI_MODEL = (
    ROOT / "outputs" / "fubuki_rust_lora_3000_merged" / "Irodori-TTS-v5-Small" / "model.safetensors"
)


def _ownership_record(path: Path, *, kind: str) -> str:
    stat = path.stat()
    return json.dumps({
        "kind": kind,
        "device": stat.st_dev,
        "inode": stat.st_ino,
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }, sort_keys=True) + "\n"


def _marker_owns(marker: Path, target: Path, *, kind: str) -> bool:
    if marker.is_symlink() or not marker.is_file() or not target.is_file():
        return False
    try:
        return json.loads(marker.read_text(encoding="utf-8")) == json.loads(
            _ownership_record(target, kind=kind)
        )
    except (OSError, ValueError, json.JSONDecodeError):
        return False


def _remove_orphaned_expansion_marker(model_path: Path, marker: Path) -> bool:
    if model_path.exists() or model_path.is_symlink() or marker.is_symlink() or not marker.is_file():
        return False
    try:
        record = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    if (
        not isinstance(record, dict)
        or record.get("kind") != "expanded"
        or any(type(record.get(key)) is not int for key in ("device", "inode", "size", "mtime_ns"))
    ):
        return False
    try:
        marker.unlink()
    except OSError:
        return False
    return True


def _windows_launcher_requested(launcher: str) -> bool:
    return os.name == "nt" and bool(launcher) and Path(launcher).is_file()


def xor_weights(base: Path, other: Path, output: Path) -> str:
    """Stream a reversible difference and return the hash of the output."""
    import numpy as np

    if base.stat().st_size != other.stat().st_size:
        raise ValueError(f"Weight sizes differ: {other}")
    digest = hashlib.sha256()
    with base.open("rb") as a, other.open("rb") as b, output.open("wb") as dst:
        while chunk := a.read(_CHUNK_BYTES):
            diff = np.bitwise_xor(np.frombuffer(chunk, "u1"), np.frombuffer(b.read(len(chunk)), "u1"))
            dst.write(diff)
            digest.update(diff)
    return digest.hexdigest()


def restore_delta(base: Path, target: Path) -> None:
    delta = target.with_suffix(".delta")
    if not delta.is_file():
        return
    expected = target.with_suffix(".sha256").read_text(encoding="ascii").strip()
    temp = target.with_suffix(".restore.partial")
    try:
        if xor_weights(base, delta, temp) != expected:
            raise ValueError(f"语音模型还原校验失败，请检查安装包：{target}")
        temp.replace(target)
        delta.unlink()
    finally:
        temp.unlink(missing_ok=True)


def restore_portable_weights():
    from .characters import CHARACTERS, DEFAULT_CHARACTER

    base = CHARACTERS[DEFAULT_CHARACTER].voice_model.with_name("compact.safetensors")
    for spec in CHARACTERS.values():
        if spec.id != DEFAULT_CHARACTER:
            restore_delta(base, spec.voice_model.with_name("compact.safetensors"))


def expand_compact_safetensors(model_path: Path) -> bool:
    """Expand compact.safetensors + header.bin into model_path if missing.

    Returns True when expansion was performed, False when not needed or unavailable.
    """
    if model_path.is_file():
        return False
    if model_path.is_symlink():
        raise FileExistsError(f"Refusing symlink at compact model destination: {model_path}")
    compact_path = model_path.parent / "compact.safetensors"
    header_path = model_path.parent / "header.bin"
    if not compact_path.is_file() or not header_path.is_file():
        return False

    expansion_marker = Path(str(model_path) + _EXPANSION_MARKER_SUFFIX)
    partial_path = model_path.parent / "KonDream.partial"
    partial_marker = Path(str(partial_path) + _PARTIAL_MARKER_SUFFIX)
    if expansion_marker.exists() and not model_path.exists():
        _remove_orphaned_expansion_marker(model_path, expansion_marker)
    if any(path.exists() or path.is_symlink() for path in (
        partial_path, partial_marker, expansion_marker,
    )):
        raise FileExistsError(f"Refusing to overwrite existing compact expansion data beside {model_path}")

    launcher = os.environ.get("KONDREAM_LAUNCHER", "").strip()
    if _windows_launcher_requested(launcher):
        try:
            is_default_fubuki = model_path.resolve() == _DEFAULT_FUBUKI_MODEL.resolve()
        except OSError:
            is_default_fubuki = False
        if is_default_fubuki:
            subprocess.run(
                [launcher, "--expand"],
                check=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if model_path.is_file():
                with expansion_marker.open("x", encoding="utf-8") as marker:
                    marker.write(_ownership_record(model_path, kind="expanded"))
                return True

    import numpy as np

    header_bytes = header_path.read_bytes()
    if len(header_bytes) < 8:
        raise ValueError(f"Invalid header.bin: {header_path}")
    orig_hlen = int.from_bytes(header_bytes[:8], "little")
    if len(header_bytes) != 8 + orig_hlen:
        raise ValueError(f"Corrupted header.bin length: {header_path}")
    orig_header = json.loads(header_bytes[8 : 8 + orig_hlen].decode("utf-8"))

    partial_created = False
    partial_marker_created = False
    try:
        with compact_path.open("rb") as src:
            comp_hlen = int.from_bytes(src.read(8), "little")
            comp_header = json.loads(src.read(comp_hlen).decode("utf-8"))
            comp_data_start = 8 + comp_hlen

            orig_items = sorted(
                ((k, v) for k, v in orig_header.items() if k != "__metadata__"),
                key=lambda kv: kv[1]["data_offsets"][0],
            )
            expected_end = orig_items[-1][1]["data_offsets"][1] if orig_items else 0

            with partial_marker.open("x", encoding="utf-8") as marker:
                marker.write(_EXPANSION_MARKER_PENDING)
            partial_marker_created = True
            with partial_path.open("xb") as dst:
                partial_created = True
                dst.write(header_bytes)
                for key, orig_meta in orig_items:
                    if key not in comp_header:
                        raise ValueError(f"Missing tensor in compact.safetensors: {key}")
                    comp_meta = comp_header[key]
                    c_start, c_end = comp_meta["data_offsets"]
                    o_start, o_end = orig_meta["data_offsets"]
                    comp_size = c_end - c_start
                    orig_size = o_end - o_start
                    expand_bf16 = orig_meta["dtype"] == "F32" and comp_meta["dtype"] == "BF16"
                    if expand_bf16 and comp_size * 2 != orig_size:
                        raise ValueError(f"Tensor size mismatch for BF16->F32 expansion: {key}")
                    if not expand_bf16 and comp_size != orig_size:
                        raise ValueError(f"Tensor size mismatch: {key}")

                    src.seek(comp_data_start + c_start)
                    remaining = comp_size
                    while remaining > 0:
                        chunk = src.read(min(remaining, _CHUNK_BYTES))
                        if not chunk:
                            raise EOFError(f"Unexpected EOF reading tensor {key}")
                        if expand_bf16:
                            if len(chunk) % 2 != 0:
                                raise ValueError(f"Unaligned BF16 chunk for {key}")
                            u16 = np.frombuffer(chunk, dtype="<u2")
                            dst.write((u16.astype("<u4") << 16).tobytes())
                        else:
                            dst.write(chunk)
                        remaining -= len(chunk)

                if dst.tell() != len(header_bytes) + expected_end:
                    raise ValueError(
                        f"Expanded size mismatch: got {dst.tell()}, expected {len(header_bytes) + expected_end}"
                    )

        partial_marker.write_text(_ownership_record(partial_path, kind="partial"), encoding="utf-8")
        if model_path.exists() or model_path.is_symlink():
            raise FileExistsError(f"Refusing to overwrite existing model: {model_path}")
        partial_path.replace(model_path)
        partial_created = False
        partial_marker.unlink(missing_ok=True)
        partial_marker_created = False
        with expansion_marker.open("x", encoding="utf-8") as marker:
            marker.write(_ownership_record(model_path, kind="expanded"))
    except BaseException:
        if partial_created:
            partial_path.unlink(missing_ok=True)
        if partial_marker_created:
            partial_marker.unlink(missing_ok=True)
        raise
    return True


def cleanup_compact_safetensors(model_path: Path, *, session_exit: bool = True) -> None:
    """Remove temporarily expanded model.safetensors only in compact portable mode.

    Pass session_exit=False during character switches so A<->B<->A does not
    repeatedly expand weights to SSD, and session_exit=True on app exit.
    """
    if not session_exit:
        return
    if not (model_path.parent / "compact.safetensors").is_file():
        return
    expansion_marker = Path(str(model_path) + _EXPANSION_MARKER_SUFFIX)
    partial_path = model_path.parent / "KonDream.partial"
    partial_marker = Path(str(partial_path) + _PARTIAL_MARKER_SUFFIX)
    for target, marker in ((model_path, expansion_marker), (partial_path, partial_marker)):
        try:
            kind = "expanded" if target == model_path else "partial"
            if not _marker_owns(marker, target, kind=kind):
                continue
            target.unlink(missing_ok=True)
            marker.unlink(missing_ok=True)
        except OSError:
            pass
