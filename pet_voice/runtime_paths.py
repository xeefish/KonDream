"""Project-local paths and runtime identity helpers for Irodori-Rust."""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from .engine_types import ROOT

PROJECT_ROOT = ROOT
RUNTIME_ROOT = PROJECT_ROOT / "pet_voice" / "rust_runtime"
DATA_ROOT = PROJECT_ROOT / ".cache" / "irodori"
DEFAULT_RUNTIME_VERSION = "v0.2.0"
DEFAULT_RUNTIME_COMMIT = "9370067e990805fe9af3a9067979022bc5b71a3f"
DEFAULT_DECODER_MATH_WINDOWS = "fp16_acc32"
DEFAULT_DECODER_MATH_LINUX = "auto"
VALID_DECODER_MATH = frozenset(("auto", "fp32", "tf32", "fp16_acc32"))
MARKER_NAME = ".kondream-managed"
MARKER_CONTENT = "KonDream managed runtime artifacts v1\n"


@dataclass(frozen=True)
class RuntimeSession:
    root: Path
    cuda_cache: Path
    temporary: Path
    log: Path
    project_root: Path = PROJECT_ROOT


def _platform_name(value: str | None = None) -> str:
    value = (value or platform.system()).strip().lower()
    if value in {"nt", "windows", "win32"}:
        return "windows"
    if value in {"linux", "posix", "wsl"}:
        return "linux"
    return _slug(value or "unknown")


def _slug(value: object, fallback: str = "unknown") -> str:
    text = str(value).strip().lower()
    result = "".join(ch if ch.isalnum() or ch in ".-_" else "-" for ch in text)
    result = result.strip(".-_")
    return result or fallback


def _canonical_project_root(root: Path) -> Path:
    supplied = Path(root).expanduser()
    if supplied.is_symlink():
        raise RuntimeError(f"Project root must not be a symlink: {supplied}")
    try:
        resolved = supplied.resolve(strict=True)
    except OSError as exc:
        raise RuntimeError(f"Project root is unavailable: {supplied}: {exc}") from exc
    if not resolved.is_dir():
        raise RuntimeError(f"Project root is not a directory: {resolved}")
    return resolved


def resolve_project_path(
    path: Path | str, *, root: Path = PROJECT_ROOT, label: str = "Configured path"
) -> Path:
    """Resolve a path and reject values that escape the configured project root."""
    project_root = _canonical_project_root(root)
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = project_root / candidate
    try:
        resolved = candidate.resolve(strict=False)
        resolved.relative_to(project_root)
    except (OSError, RuntimeError, ValueError) as exc:
        try:
            resolved_text = str(candidate.resolve(strict=False))
        except (OSError, RuntimeError):
            resolved_text = str(candidate)
        raise ValueError(
            f"{label} must resolve within project root {project_root}; "
            f"configured path {candidate} resolves to {resolved_text}"
        ) from exc
    return resolved


def _ensure_project_directory(
    root: Path, path: Path | str, *, create: bool
) -> Path | None:
    """Validate each directory component, rejecting symlinks and root escapes."""
    project_root = _canonical_project_root(root)
    candidate = Path(path).expanduser()
    if candidate.is_absolute():
        try:
            relative = candidate.relative_to(project_root)
        except ValueError as exc:
            raise RuntimeError(
                f"Directory must be inside project root {project_root}: {candidate}"
            ) from exc
    else:
        relative = candidate
    if any(part in {"..", ""} for part in relative.parts):
        raise RuntimeError(f"Unsafe project-relative directory: {relative}")

    current = project_root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise RuntimeError(f"Refusing symlink in project directory path: {current}")
        if not current.exists():
            if not create:
                return None
            try:
                current.mkdir()
            except FileExistsError:
                # Re-check below so a racing symlink is rejected.
                pass
        if current.is_symlink():
            raise RuntimeError(f"Refusing symlink in project directory path: {current}")
        try:
            resolved = current.resolve(strict=True)
            resolved.relative_to(project_root)
        except (OSError, RuntimeError, ValueError) as exc:
            raise RuntimeError(
                f"Project directory escapes project root {project_root}: {current}"
            ) from exc
        if not resolved.is_dir():
            raise RuntimeError(f"Expected a directory in project path: {resolved}")
        current = resolved
    return current


def ensure_project_directory(
    root: Path, path: Path | str, *, create: bool = False
) -> Path | None:
    """Public wrapper for safely validating or creating a project-local directory."""
    return _ensure_project_directory(root, path, create=create)


def _configured_variant(env: Mapping[str, str], system: str) -> str:
    configured = env.get("KONDREAM_IRODORI_VARIANT", "").strip()
    if configured:
        return _slug(configured)
    if env.get("KONDREAM_IRODORI_BIN", "").strip():
        return "custom"
    if system == "linux":
        backend = env.get("IRODORI_BACKEND", "").strip().lower()
        return {"cuda": "cuda", "auto": "both"}.get(backend, "vulkan")
    return "both" if system == "windows" else "unknown"


def _configured_version(env: Mapping[str, str], *, custom: bool = False) -> str:
    configured = env.get("KONDREAM_IRODORI_VERSION", "").strip()
    return _slug(configured) if configured else ("custom" if custom else DEFAULT_RUNTIME_VERSION)


def _default_linux_runtime_dir(
    *, env: Mapping[str, str], root: Path, system: str
) -> Path:
    version = _configured_version(env, custom=False)
    variant = _configured_variant(env, system)
    machine = _slug(platform.machine() or "unknown")
    return Path(root) / ".cache" / "irodori" / "runtime" / f"{system}-{machine}-{version}-{variant}"


def select_runtime_binary(
    *, env: Mapping[str, str] | None = None, system: str | None = None, root: Path = PROJECT_ROOT
) -> Path:
    """Select the explicit override or the platform's project-local default."""
    env = os.environ if env is None else env
    system = _platform_name(system)
    override = env.get("KONDREAM_IRODORI_BIN", "").strip()
    if override:
        return resolve_project_path(override, root=root, label="KONDREAM_IRODORI_BIN")
    if system == "windows":
        selected = Path(root) / "pet_voice" / "rust_runtime" / "bin" / "irodori.exe"
    elif system == "linux":
        selected = _default_linux_runtime_dir(env=env, root=Path(root), system=system) / "irodori"
        # The upstream Vulkan launcher installs its binary under rust_runtime.
        # Keep the managed CUDA path and honor an explicitly chosen version/variant.
        if (
            env.get("IRODORI_BACKEND", "").strip().lower() != "cuda"
            and not env.get("KONDREAM_IRODORI_VERSION", "").strip()
            and not env.get("KONDREAM_IRODORI_VARIANT", "").strip()
            and (
                env.get("IRODORI_BACKEND", "").strip().lower() != "auto"
                or not selected.is_file()
            )
        ):
            bundled = Path(root) / "pet_voice" / "rust_runtime" / "bin" / "irodori"
            if bundled.is_file() or not selected.is_file():
                selected = bundled
    else:
        selected = Path(root) / "pet_voice" / "rust_runtime" / "bin" / "irodori"
    return resolve_project_path(selected, root=root, label="Irodori runtime binary")


def select_runtime_monitor_binary(
    *, env: Mapping[str, str] | None = None, system: str | None = None, root: Path = PROJECT_ROOT
) -> Path:
    """Select a project-local Irodori monitor executable, if callers need one."""
    env = os.environ if env is None else env
    system = _platform_name(system)
    override = (env.get("KONDREAM_IRODORI_MONITOR_BIN", "").strip()
                or env.get("KONDREAM_IRODORI_MONITOR", "").strip())
    if override:
        return resolve_project_path(override, root=root, label="Irodori monitor binary")
    binary = select_runtime_binary(env=env, system=system, root=root)
    name = "irodori-monitor.exe" if system == "windows" else "irodori-monitor"
    return resolve_project_path(binary.parent / name, root=root, label="Irodori monitor binary")


def configured_decoder_math(
    *, env: Mapping[str, str] | None = None, system: str | None = None
) -> str:
    """Read the new KonDream setting and the previous Irodori setting."""
    env = os.environ if env is None else env
    system = _platform_name(system)
    value = env.get("KONDREAM_IRODORI_DECODER_MATH", "").strip()
    if not value:
        value = env.get("IRODORI_DECODER_MATH", "").strip()
    if not value:
        value = DEFAULT_DECODER_MATH_WINDOWS if system == "windows" else DEFAULT_DECODER_MATH_LINUX
    if value not in VALID_DECODER_MATH:
        choices = ", ".join(sorted(VALID_DECODER_MATH))
        raise ValueError(f"Invalid Irodori decoder math {value!r}; expected one of: {choices}")
    return value


def runtime_revision(
    binary: Path | None = None,
    *,
    backend: str = "cuda",
    dtype: str = "bf16-requested",
    codec_math: str = "unreported",
    env: Mapping[str, str] | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> str:
    """Build a stable cache revision even when the executable is unavailable."""
    env = os.environ if env is None else env
    system = _platform_name(system)
    custom_binary = bool(env.get("KONDREAM_IRODORI_BIN", "").strip())
    version = _configured_version(env, custom=custom_binary)
    configured_commit = env.get("KONDREAM_IRODORI_COMMIT", "").strip()
    if configured_commit:
        commit = _slug(configured_commit)
    elif custom_binary:
        if binary is not None and Path(binary).is_file():
            digest = hashlib.sha256()
            with Path(binary).open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            commit = f"sha256-{digest.hexdigest()}"
        else:
            commit = "missing"
    else:
        commit = DEFAULT_RUNTIME_COMMIT
    variant = _configured_variant(env, system)
    machine = _slug(machine or platform.machine() or "unknown")
    parts = (
        "irodori",
        system,
        machine,
        version,
        commit,
        variant,
        _slug(backend),
        _slug(dtype),
        _slug(codec_math),
    )
    if binary is not None and not Path(binary).is_file():
        parts += ("binary-missing",)
    return "-".join(parts)


def create_runtime_session(*, root: Path = PROJECT_ROOT) -> RuntimeSession:
    """Create isolated project-local cache, temporary and log paths."""
    project_root = _canonical_project_root(root)
    runs_root = _ensure_project_directory(
        project_root, Path(".cache") / "irodori" / "runs", create=True
    )
    assert runs_root is not None
    run_root = runs_root / f"run-{uuid.uuid4().hex}"
    if run_root.is_symlink():
        raise RuntimeError(f"Refusing symlink for runtime session path: {run_root}")
    if run_root.exists():
        raise FileExistsError(f"Refusing to reuse runtime session path: {run_root}")
    run_root.mkdir()
    run_root = _ensure_project_directory(
        project_root, run_root.relative_to(project_root), create=False
    )
    assert run_root is not None
    (run_root / MARKER_NAME).write_text(MARKER_CONTENT, encoding="utf-8")
    cuda_cache = _ensure_project_directory(project_root, run_root / "cuda", create=True)
    temporary = _ensure_project_directory(project_root, run_root / "tmp", create=True)
    logs = _ensure_project_directory(project_root, run_root / "logs", create=True)
    assert cuda_cache is not None and temporary is not None and logs is not None
    return RuntimeSession(
        run_root, cuda_cache, temporary, logs / "rust_tts_server.log", project_root
    )


def build_child_environment(
    binary: Path,
    *,
    decoder_math: str,
    session: RuntimeSession,
    env: Mapping[str, str] | None = None,
    system: str | None = None,
) -> dict[str, str]:
    """Prepare an offline child environment with all generated state in-project."""
    result = dict(os.environ if env is None else env)
    system = _platform_name(system)
    project_root = _canonical_project_root(session.project_root)
    binary_path = resolve_project_path(binary, root=project_root, label="Irodori runtime binary")
    session_root = _ensure_project_directory(project_root, session.root, create=True)
    assert session_root is not None
    cuda_cache = _ensure_project_directory(project_root, session.cuda_cache, create=True)
    temporary = _ensure_project_directory(project_root, session.temporary, create=True)
    log_parent = _ensure_project_directory(project_root, session.log.parent, create=True)
    home = _ensure_project_directory(project_root, session_root / "home", create=True)
    xdg_cache = _ensure_project_directory(project_root, session_root / "xdg-cache", create=True)
    xdg_config = _ensure_project_directory(project_root, session_root / "xdg-config", create=True)
    xdg_data = _ensure_project_directory(project_root, session_root / "xdg-data", create=True)
    assert cuda_cache is not None and temporary is not None and log_parent is not None
    assert home is not None and xdg_cache is not None
    assert xdg_config is not None and xdg_data is not None
    separator = ";" if system == "windows" else ":"
    binary_dir = str(binary_path.parent)
    old_path = result.get("PATH", "")
    result["PATH"] = binary_dir + (separator + old_path if old_path else "")
    if system == "linux":
        old_library_path = result.get("LD_LIBRARY_PATH", "")
        result["LD_LIBRARY_PATH"] = binary_dir + (
            separator + old_library_path if old_library_path else ""
        )
    result["HF_HUB_OFFLINE"] = "1"
    result["TRANSFORMERS_OFFLINE"] = "1"
    result.pop("IRODORI_MODELS", None)
    result.pop("IRO_CUDA_TF32", None)
    result["CUDA_CACHE_PATH"] = str(cuda_cache)
    result["TMPDIR"] = str(temporary)
    result["TMP"] = str(temporary)
    result["TEMP"] = str(temporary)
    result["KONDREAM_IRODORI_DECODER_MATH"] = decoder_math
    if system == "linux":
        result["HOME"] = str(home)
        result["XDG_CACHE_HOME"] = str(xdg_cache)
        result["XDG_CONFIG_HOME"] = str(xdg_config)
        result["XDG_DATA_HOME"] = str(xdg_data)
    return result


def _is_marked_directory(path: Path) -> bool:
    if path.is_symlink() or not path.is_dir():
        return False
    marker = path / MARKER_NAME
    if marker.is_symlink() or not marker.is_file():
        return False
    try:
        return marker.read_text(encoding="utf-8") == MARKER_CONTENT
    except OSError:
        return False


def prepare_runtime_directory(
    *, env: Mapping[str, str] | None = None, system: str | None = None, root: Path = PROJECT_ROOT
) -> Path:
    """Create a fresh, marked Linux runtime extraction directory; never claim existing data."""
    env = os.environ if env is None else env
    system = _platform_name(system)
    if system != "linux":
        raise RuntimeError("Managed runtime extraction directories are Linux-only")
    project_root = _canonical_project_root(root)
    relative = _default_linux_runtime_dir(
        env=env, root=project_root, system=system
    ).relative_to(project_root)
    runtime_parent = _ensure_project_directory(
        project_root, relative.parent, create=True
    )
    assert runtime_parent is not None
    target = runtime_parent / relative.name
    if target.is_symlink() or target.exists():
        raise FileExistsError(f"Refusing to claim existing runtime directory: {target}")
    target.mkdir()
    target = _ensure_project_directory(project_root, target, create=False)
    assert target is not None
    try:
        (target / MARKER_NAME).write_text(MARKER_CONTENT, encoding="utf-8")
    except BaseException:
        target.rmdir()
        raise
    return target


def _safe_to_remove(path: Path, *, allowed_parent: Path, project_root: Path) -> bool:
    if not _is_marked_directory(path):
        return False
    try:
        resolved_project = project_root.resolve()
        resolved_parent = allowed_parent.resolve()
        resolved_path = path.resolve(strict=True)
        resolved_parent.relative_to(resolved_project)
        resolved_path.relative_to(resolved_parent)
        resolved_path.relative_to(resolved_project)
    except (OSError, ValueError):
        return False
    return True


def clean_managed_artifacts(*, root: Path = PROJECT_ROOT) -> list[Path]:
    """Remove marked project-local cache/test sessions; runtime directories are preserved."""
    project_root = _canonical_project_root(root)
    data_root = _ensure_project_directory(
        project_root, Path(".cache") / "irodori", create=False
    )
    if data_root is None:
        return []

    removed: list[Path] = []
    for parent_name, prefix in (("runs", "run-"), ("test-runs", "test-")):
        parent = _ensure_project_directory(
            project_root, data_root / parent_name, create=False
        )
        if parent is None:
            continue
        for child in parent.iterdir():
            if not child.name.startswith(prefix):
                continue
            if not _safe_to_remove(child, allowed_parent=parent, project_root=project_root):
                continue
            shutil.rmtree(child)
            removed.append(child)
    return removed


def _runtime_cleanup_candidates(*, root: Path = PROJECT_ROOT) -> list[Path]:
    """List runtime directories under the project without trusting their markers."""
    project_root = _canonical_project_root(root)
    runtime_root = _ensure_project_directory(
        project_root, Path(".cache") / "irodori" / "runtime", create=False
    )
    if runtime_root is None:
        return []
    candidates: list[Path] = []
    for child in runtime_root.iterdir():
        if child.is_symlink() or not child.is_dir():
            continue
        try:
            child.resolve(strict=True).relative_to(runtime_root)
        except (OSError, RuntimeError, ValueError):
            continue
        candidates.append(child)
    return sorted(candidates)


def clean_runtime_artifacts(
    *, root: Path = PROJECT_ROOT, confirm: bool = False
) -> list[Path]:
    """Dry-run runtime directory cleanup unless the caller explicitly confirms."""
    candidates = _runtime_cleanup_candidates(root=root)
    if not confirm:
        return candidates
    removed: list[Path] = []
    for path in candidates:
        if path.is_symlink() or not path.is_dir():
            continue
        shutil.rmtree(path)
        removed.append(path)
    return removed


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--prepare-runtime-dir", action="store_true")
    actions.add_argument("--clean-managed", action="store_true")
    actions.add_argument("--clean-runtime", action="store_true")
    parser.add_argument(
        "--confirm-runtime-cleanup", action="store_true",
        help="Delete runtime directories listed by --clean-runtime (explicit, destructive).",
    )
    args = parser.parse_args(argv)
    if args.confirm_runtime_cleanup and not args.clean_runtime:
        parser.error("--confirm-runtime-cleanup requires --clean-runtime")
    if args.prepare_runtime_dir:
        print(prepare_runtime_directory())
        return 0
    if args.clean_runtime:
        candidates = clean_runtime_artifacts(confirm=args.confirm_runtime_cleanup)
        if args.confirm_runtime_cleanup:
            print("WARNING: removing runtime directories at the user's explicit request.")
            print(f"Removed {len(candidates)} explicitly confirmed runtime director{'y' if len(candidates) == 1 else 'ies'}.")
        else:
            print("DRY RUN: runtime directories may contain user-provided binaries, libraries, or other files.")
            print("No runtime directory was removed. Inspect this list before confirming cleanup.")
            print(f"Found {len(candidates)} runtime director{'y' if len(candidates) == 1 else 'ies'}.")
        for path in candidates:
            print(path)
        if candidates and not args.confirm_runtime_cleanup:
            print("To delete these directories, rerun with --clean-runtime --confirm-runtime-cleanup.")
        return 0
    removed = clean_managed_artifacts()
    print(f"Removed {len(removed)} managed cache session director{'y' if len(removed) == 1 else 'ies'}.")
    for path in removed:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
