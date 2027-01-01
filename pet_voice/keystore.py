"""OS-backed local API key storage (Windows DPAPI or a Linux system keyring)."""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Literal

Provider = Literal["deepseek", "gemini"]
VALID_PROVIDERS = ("deepseek", "gemini")
STORE_PATH = Path.home() / ".kondream_keys.json"
_LEGACY_PATH = Path.home() / ".yinqi_pet_keys.json"
_KEYRING_SERVICE = "KonDream"
_KEYRING_APP_ID = "Python keyring library"
_KEYRING_UNSUPPORTED = "未检测到受支持的系统安全密钥库。"
_KEYRING_UNAVAILABLE = "系统安全密钥库不可用或已锁定。"

SavedState = Literal["present", "absent", "unknown"]


class KeyStorageUnavailable(RuntimeError):
    """No usable protected key store is available on this platform/session."""


def _migrate_legacy() -> None:
    # The legacy JSON file contains Windows DPAPI blobs and is Windows-only.
    if os.name != "nt":
        return
    if not STORE_PATH.exists() and _LEGACY_PATH.is_file():
        try:
            _LEGACY_PATH.replace(STORE_PATH)
        except OSError:
            pass


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _protect(raw: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("DPAPI encryption is only supported on Windows.")
    buf = ctypes.create_string_buffer(raw, len(raw))
    inp = _DataBlob(len(raw), buf)
    out = _DataBlob()
    if not ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(inp), None, None, None, None, 0, ctypes.byref(out)
    ):
        raise OSError("Windows DPAPI CryptProtectData failed.")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def _unprotect(blob: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("DPAPI decryption is only supported on Windows.")
    buf = ctypes.create_string_buffer(blob, len(blob))
    inp = _DataBlob(len(blob), buf)
    out = _DataBlob()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(inp), None, None, None, None, 0, ctypes.byref(out)
    ):
        raise OSError("Windows DPAPI CryptUnprotectData failed.")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def _keyring_call(keyring_core, operation: str, *args):
    method_names = {
        "get": "get_password",
        "set": "set_password",
        "delete": "delete_password",
    }
    method_name = method_names.get(operation)
    if method_name is None:
        raise ValueError("Unsupported keyring operation")
    return getattr(keyring_core, method_name)(*args)


def _linux_backend_kind(backend) -> str | None:
    """Identify an exact class exported by keyring's native Linux backends.

    Do not trust a backend's reported priority, module name, or class name on
    their own: custom implementations and ChainerBackend can all report a
    positive priority. Exact class identity rejects subclasses and plugins.
    """
    backend_type = type(backend)
    approved = (
        ("secretservice", "keyring.backends.SecretService", ("Keyring",)),
        ("kwallet", "keyring.backends.kwallet", ("DBusKeyring", "DBusKeyringKWallet4")),
        ("libsecret", "keyring.backends.libsecret", ("Keyring",)),
    )
    for kind, module_name, class_names in approved:
        try:
            module = importlib.import_module(module_name)
        except Exception:
            continue
        if any(getattr(module, name, None) is backend_type for name in class_names):
            return kind
    return None


def _probe_secret_service_state(
    timeout: float = 1.5,
) -> tuple[bool, str, dict[str, SavedState]]:
    """Inspect an existing Secret Service collection without creating or unlocking it."""
    probe = r'''import json
import sys
from jeepney.bus_messages import DBus
from jeepney.io.blocking import open_dbus_connection
from jeepney.low_level import MessageFlag
from jeepney.wrappers import DBusAddress, Properties, new_method_call, unwrap_msg

SERVICE = "org.freedesktop.secrets"
SERVICE_PATH = "/org/freedesktop/secrets"
SERVICE_IFACE = "org.freedesktop.Secret.Service"
COLLECTION_IFACE = "org.freedesktop.Secret.Collection"

def call(connection, message):
    message.header.flags |= MessageFlag.no_auto_start
    return unwrap_msg(connection.send_and_get_reply(message, timeout=0.25))

states = {"deepseek": "unknown", "gemini": "unknown"}
with open_dbus_connection(auth_timeout=0.5) as connection:
    owner, = call(connection, DBus().GetNameOwner(SERVICE))
    service = DBusAddress(SERVICE_PATH, owner, SERVICE_IFACE)
    collection_path, = call(
        connection, new_method_call(service, "ReadAlias", "s", ("default",))
    )
    if collection_path == "/":
        print(json.dumps({"locked": None, "saved": states}))
        raise SystemExit(0)
    collection = DBusAddress(collection_path, owner, COLLECTION_IFACE)
    locked, = call(connection, Properties(collection).get("Locked"))
    if not locked:
        for provider in states:
            attributes = {
                "service": sys.argv[1],
                "username": provider,
                "application": sys.argv[2],
            }
            items, = call(
                connection,
                new_method_call(collection, "SearchItems", "a{ss}", (attributes,)),
            )
            states[provider] = "present" if items else "absent"
    print(json.dumps({"locked": bool(locked), "saved": states}))
'''
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    try:
        result = subprocess.run(
            [sys.executable, "-B", "-c", probe, _KEYRING_SERVICE, _KEYRING_APP_ID], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
            check=False, env=env,
        )
    except subprocess.TimeoutExpired:
        return False, "Secret Service 检测超时；请检查用户 D-Bus 会话。", {
            "deepseek": "unknown", "gemini": "unknown",
        }
    except OSError:
        return False, "Secret Service 会话不可用。", {
            "deepseek": "unknown", "gemini": "unknown",
        }
    unknown = {"deepseek": "unknown", "gemini": "unknown"}
    if result.returncode != 0:
        return False, "Secret Service 会话不可用或没有默认密钥库。", unknown
    try:
        state = json.loads(result.stdout)
        saved = state["saved"]
        if not isinstance(saved, dict) or any(
            saved.get(provider) not in ("present", "absent", "unknown")
            for provider in VALID_PROVIDERS
        ):
            raise ValueError("invalid saved-state response")
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return False, "Secret Service 状态无法在不解锁的情况下确认。", unknown
    if state.get("locked") is True:
        return False, "Secret Service 密钥库已锁定。", unknown
    if state.get("locked") is not False or "unknown" in saved.values():
        return False, "Secret Service 状态无法在不创建或解锁密钥库的情况下确认。", unknown
    return True, "", saved


def _probe_secret_service(timeout: float = 1.5) -> tuple[bool, str]:
    available, reason, _saved = _probe_secret_service_state(timeout)
    return available, reason


def _delete_secret_service_entry(
    provider: str, timeout: float = 1.5
) -> tuple[bool, str]:
    """Delete only app-owned matching items, without unlocking or reading secrets."""
    operation = r'''import json
import sys
from jeepney.bus_messages import DBus
from jeepney.io.blocking import open_dbus_connection
from jeepney.low_level import MessageFlag
from jeepney.wrappers import DBusAddress, Properties, new_method_call, unwrap_msg

SERVICE = "org.freedesktop.secrets"
SERVICE_PATH = "/org/freedesktop/secrets"
SERVICE_IFACE = "org.freedesktop.Secret.Service"
COLLECTION_IFACE = "org.freedesktop.Secret.Collection"
ITEM_IFACE = "org.freedesktop.Secret.Item"

def call(connection, message):
    message.header.flags |= MessageFlag.no_auto_start
    return unwrap_msg(connection.send_and_get_reply(message, timeout=0.25))

service_name, app_id, provider = sys.argv[1:]
attributes = {
    "service": service_name,
    "username": provider,
    "application": app_id,
}
with open_dbus_connection(auth_timeout=0.5) as connection:
    owner, = call(connection, DBus().GetNameOwner(SERVICE))
    service = DBusAddress(SERVICE_PATH, owner, SERVICE_IFACE)
    collection_path, = call(
        connection, new_method_call(service, "ReadAlias", "s", ("default",))
    )
    if collection_path == "/":
        print(json.dumps({"status": "unknown"}))
        raise SystemExit(0)
    collection = DBusAddress(collection_path, owner, COLLECTION_IFACE)
    locked, = call(connection, Properties(collection).get("Locked"))
    if locked:
        print(json.dumps({"status": "locked"}))
        raise SystemExit(0)
    items, = call(
        connection,
        new_method_call(collection, "SearchItems", "a{ss}", (attributes,)),
    )
    removed = 0
    for item_path in items:
        item = DBusAddress(item_path, owner, ITEM_IFACE)
        prompt, = call(connection, new_method_call(item, "Delete"))
        if prompt != "/":
            print(json.dumps({"status": "prompt_required"}))
            raise SystemExit(0)
        removed += 1
    print(json.dumps({"status": "deleted" if removed else "absent", "removed": removed}))
'''
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    try:
        result = subprocess.run(
            [
                sys.executable, "-B", "-c", operation,
                _KEYRING_SERVICE, _KEYRING_APP_ID, provider,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return False, "Secret Service 删除检查超时；无法确认密钥状态。"
    except OSError:
        return False, "Secret Service 会话不可用；无法确认密钥状态。"
    if result.returncode != 0:
        return False, _KEYRING_UNAVAILABLE
    try:
        status = json.loads(result.stdout).get("status")
    except (ValueError, TypeError, AttributeError):
        return False, "Secret Service 删除结果无法确认。"
    if status in ("deleted", "absent"):
        return True, ""
    if status == "locked":
        return False, "Secret Service 密钥库已锁定。"
    if status == "prompt_required":
        return False, "删除需要交互提示；为避免弹窗，未确认密钥已清除。"
    return False, "Secret Service collection 不存在或状态无法确认。"


def _inspect_linux_keyring():
    """Return one verified backend probe and read-only saved-key states."""
    unknown = {"deepseek": "unknown", "gemini": "unknown"}
    try:
        keyring_core = importlib.import_module("keyring.core")
    except Exception:
        return None, None, "未检测到系统安全密钥库支持。", unknown

    try:
        backend = keyring_core.get_keyring()
    except Exception:
        return None, None, "系统安全密钥库不可用。", unknown

    kind = _linux_backend_kind(backend)
    if kind is None:
        return None, None, _KEYRING_UNSUPPORTED, unknown

    try:
        priority = backend.priority
        # Bind the documented public API directly from keyring.core. Do not
        # resolve methods through the top-level keyring module's __getattr__.
        for name in (
            "get_password",
            "set_password",
            "delete_password",
        ):
            if not callable(getattr(keyring_core, name)):
                raise AttributeError(name)
    except Exception:
        return None, None, "系统安全密钥库不可用。", unknown

    if not isinstance(priority, (int, float)) or not priority > 0:
        return None, None, _KEYRING_UNSUPPORTED, unknown

    if kind not in ("secretservice", "libsecret"):
        return None, None, "密钥库状态无法在不提示的情况下确认。", unknown
    if not os.getenv("DBUS_SESSION_BUS_ADDRESS"):
        return None, None, "Secret Service 会话不可用；请检查用户 D-Bus 会话。", unknown
    available, reason, saved = _probe_secret_service_state()
    if not available:
        return None, None, reason, unknown

    return keyring_core, backend, "", saved


def _linux_keyring():
    """Return (keyring.core API module, backend, error text) after health checks."""
    keyring, backend, reason, _saved = _inspect_linux_keyring()
    return keyring, backend, reason


def storage_snapshot() -> tuple[dict[str, object], dict[str, SavedState]]:
    """Return storage health and saved-key states from one non-interactive probe."""
    unknown: dict[str, SavedState] = {"deepseek": "unknown", "gemini": "unknown"}
    if os.name == "nt":
        data = _read_store()
        states: dict[str, SavedState] = {}
        for provider in VALID_PROVIDERS:
            encoded = data.get(provider)
            if not isinstance(encoded, str) or not encoded:
                states[provider] = "absent"
                continue
            try:
                value = _unprotect(base64.b64decode(encoded)).decode("utf-8")
            except (OSError, RuntimeError, ValueError, UnicodeDecodeError):
                states[provider] = "unknown"
                continue
            states[provider] = "present" if value else "absent"
        return (
            {"available": True, "backend": "dpapi", "message": "Windows DPAPI 可用。"},
            states,
        )
    if os.name == "posix" and sys.platform.startswith("linux"):
        keyring, backend, reason, states = _inspect_linux_keyring()
        if keyring is not None:
            return (
                {
                    "available": True,
                    "backend": type(backend).__name__,
                    "message": "系统安全密钥库可用。",
                },
                states,
            )
        return ({"available": False, "backend": None, "message": reason}, unknown)
    return (
        {"available": False, "backend": None, "message": "此平台没有受支持的安全密钥库。"},
        unknown,
    )


def storage_status() -> dict[str, object]:
    """Report whether protected key storage is currently usable."""
    return storage_snapshot()[0]


def migration_status() -> dict[str, object]:
    """Detect Windows DPAPI files on other platforms without reading or moving them."""
    if os.name == "nt":
        return {"required": False, "message": ""}
    try:
        found = STORE_PATH.is_file() or _LEGACY_PATH.is_file()
    except OSError:
        found = False
    return {
        "required": found,
        "message": (
            "检测到 Windows DPAPI 密钥文件。Linux 无法解密；原文件已保留。请重新输入密钥或配置环境变量。"
            if found else ""
        ),
    }


def _read_store() -> dict[str, str]:
    if os.name != "nt":
        return {}
    _migrate_legacy()
    try:
        data = json.loads(STORE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_store(data: dict[str, str]) -> None:
    if os.name != "nt":
        raise KeyStorageUnavailable("Linux 密钥不会写入明文文件。")
    if not data:
        try:
            STORE_PATH.unlink(missing_ok=True)
        except OSError:
            pass
        return
    tmp = STORE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=True), encoding="utf-8")
    tmp.replace(STORE_PATH)


def save_key(provider: str, key: str) -> None:
    if provider not in VALID_PROVIDERS:
        raise ValueError("Unsupported provider")
    if os.name == "nt":
        data = _read_store()
        data[provider] = base64.b64encode(_protect(key.encode("utf-8"))).decode("ascii")
        _write_store(data)
        return
    if not sys.platform.startswith("linux"):
        raise KeyStorageUnavailable("此平台没有受支持的安全密钥库。")
    keyring, _, reason = _linux_keyring()
    if keyring is None:
        raise KeyStorageUnavailable(reason)
    try:
        _keyring_call(keyring, "set", _KEYRING_SERVICE, provider, key)
    except Exception:
        raise KeyStorageUnavailable(_KEYRING_UNAVAILABLE) from None


def load_key(provider: str) -> str:
    if provider not in VALID_PROVIDERS:
        return ""
    if os.name == "nt":
        encoded = _read_store().get(provider)
        if not isinstance(encoded, str) or not encoded:
            return ""
        try:
            return _unprotect(base64.b64decode(encoded)).decode("utf-8")
        except (OSError, RuntimeError, ValueError, UnicodeDecodeError):
            return ""
    if not sys.platform.startswith("linux"):
        return ""
    keyring, _, _ = _linux_keyring()
    if keyring is None:
        return ""
    try:
        value = _keyring_call(keyring, "get", _KEYRING_SERVICE, provider)
        return value if isinstance(value, str) else ""
    except Exception:
        return ""


def delete_key(provider: str) -> None:
    if provider not in VALID_PROVIDERS:
        raise ValueError("Unsupported provider")
    if os.name == "nt":
        data = _read_store()
        if provider in data:
            del data[provider]
            _write_store(data)
        return
    if not sys.platform.startswith("linux"):
        raise KeyStorageUnavailable("此平台没有受支持的安全密钥库。")
    keyring, _, reason, saved = _inspect_linux_keyring()
    if keyring is None:
        raise KeyStorageUnavailable(reason)
    if saved[provider] == "absent":
        return
    if saved[provider] != "present":
        raise KeyStorageUnavailable("无法确认系统安全密钥库中的密钥状态。")
    deleted, reason = _delete_secret_service_entry(provider)
    if not deleted:
        raise KeyStorageUnavailable(reason or _KEYRING_UNAVAILABLE)


def has_key(provider: str) -> bool:
    if provider not in VALID_PROVIDERS:
        return False
    _status, saved = storage_snapshot()
    return saved[provider] == "present"
