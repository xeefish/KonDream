import asyncio
import base64
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from . import keystore

def project_tempdir():
    # Respect TMPDIR/TMP/TEMP so both native platforms clean up in their own temp root.
    return tempfile.TemporaryDirectory(prefix="kondream-keystore-")


@contextmanager
def simulated_keystore_platform(os_name, sys_platform):
    """Patch only keystore's platform references, never process-global os.name."""
    platform_os = SimpleNamespace(name=os_name, environ=os.environ, getenv=os.getenv)
    platform_sys = SimpleNamespace(platform=sys_platform, executable=sys.executable)
    with patch.object(keystore, "os", platform_os), patch.object(keystore, "sys", platform_sys):
        yield


def fake_keyring(*, module="keyring.backends.SecretService", class_name="Keyring", value=None, get_error=None):
    class Backend:
        priority = 1

        def get_password(self, *_args):
            raise AssertionError("backend methods must not be called through package __getattr__")

        def set_password(self, *_args):
            raise AssertionError("backend methods must not be called through package __getattr__")

        def delete_password(self, *_args):
            raise AssertionError("backend methods must not be called through package __getattr__")

    Backend.__module__ = module
    Backend.__name__ = class_name
    backend = Backend()
    backend_module = types.ModuleType(module)
    setattr(backend_module, class_name, Backend)
    values = {} if value is None else dict(value)

    def get_secret(service, account):
        if get_error:
            raise get_error
        return values.get((service, account))

    def set_secret(service, account, secret):
        values[(service, account)] = secret

    def delete_secret(service, account):
        values.pop((service, account), None)

    core = types.ModuleType("keyring.core")
    core.get_keyring = lambda: backend
    core.get_password = get_secret
    core.set_password = set_secret
    core.delete_password = delete_secret
    core.__backend_module__ = backend_module
    package = types.ModuleType("keyring")
    package.__getattr__ = lambda name: getattr(backend, name)
    return core, package, values


def keyring_importer(core, *backend_modules):
    modules = {"keyring.core": core}
    default_module = getattr(core, "__backend_module__", None)
    if default_module is not None:
        modules[default_module.__name__] = default_module
    modules.update({module.__name__: module for module in backend_modules})

    def load_module(name):
        try:
            return modules[name]
        except KeyError:
            raise ModuleNotFoundError(name) from None

    return load_module


class LinuxKeyringTests(unittest.TestCase):
    def setUp(self):
        # These cases exercise Linux branches even when the suite runs on Windows.
        self.enterContext(simulated_keystore_platform("posix", "linux"))

    def test_only_keyring_native_linux_backend_classes_are_approved(self):
        cases = (
            ("keyring.backends.SecretService", "Keyring", "secretservice"),
            ("keyring.backends.kwallet", "DBusKeyring", "kwallet"),
            ("keyring.backends.kwallet", "DBusKeyringKWallet4", "kwallet"),
            ("keyring.backends.libsecret", "Keyring", "libsecret"),
        )
        for module_name, class_name, kind in cases:
            core, _, _ = fake_keyring(module=module_name, class_name=class_name)
            with self.subTest(backend=f"{module_name}.{class_name}"), patch.object(
                keystore.importlib, "import_module", side_effect=keyring_importer(core)
            ):
                self.assertEqual(keystore._linux_backend_kind(core.get_keyring()), kind)

        core, _, _ = fake_keyring()
        approved_type = core.get_keyring().__class__

        class CustomSubclass(approved_type):
            pass

        core.get_keyring = lambda: CustomSubclass()
        with patch.object(
            keystore.importlib, "import_module", side_effect=keyring_importer(core)
        ):
            self.assertIsNone(keystore._linux_backend_kind(core.get_keyring()))

    def test_usable_backend_saves_only_to_keyring(self):
        core, _, values = fake_keyring()

        def probe_state(*_args, **_kwargs):
            return True, "", {
                provider: (
                    "present"
                    if (keystore._KEYRING_SERVICE, provider) in values
                    else "absent"
                )
                for provider in keystore.VALID_PROVIDERS
            }

        def delete_entry(provider):
            values.pop((keystore._KEYRING_SERVICE, provider), None)
            return True, ""

        with project_tempdir() as tmp:
            store = Path(tmp) / "windows-dpapi.json"
            legacy = Path(tmp) / "legacy-dpapi.json"
            with patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/test"}), \
                 patch.object(keystore, "_probe_secret_service_state", side_effect=probe_state), \
                 patch.object(keystore.importlib, "import_module", side_effect=keyring_importer(core)), \
                 patch.object(keystore, "STORE_PATH", store), \
                 patch.object(keystore, "_LEGACY_PATH", legacy), \
                 patch.object(keystore, "_delete_secret_service_entry", side_effect=delete_entry):
                self.assertTrue(keystore.storage_status()["available"])
                keystore.save_key("deepseek", "safe-test-key")
                self.assertEqual(keystore.load_key("deepseek"), "safe-test-key")
                self.assertTrue(keystore.has_key("deepseek"))
                self.assertEqual(values[(keystore._KEYRING_SERVICE, "deepseek")], "safe-test-key")
                keystore.delete_key("deepseek")
                self.assertNotIn((keystore._KEYRING_SERVICE, "deepseek"), values)
                self.assertFalse(store.exists())
                self.assertFalse(legacy.exists())

    def test_missing_backend_is_unavailable_and_never_writes_a_file(self):
        def missing(_name):
            raise ModuleNotFoundError("keyring unavailable")

        with project_tempdir() as tmp:
            store = Path(tmp) / "keys.json"
            with patch.object(keystore.importlib, "import_module", side_effect=missing),                  patch.object(keystore, "STORE_PATH", store):
                status = keystore.storage_status()
                self.assertFalse(status["available"])
                with self.assertRaises(keystore.KeyStorageUnavailable):
                    keystore.save_key("gemini", "safe-test-key")
                self.assertFalse(store.exists())

    def test_custom_plaintext_unknown_and_chained_backends_are_rejected(self):
        rejected = (
            ("custom.plaintext_backend", "PlaintextBackend"),
            ("keyrings.alt.file", "PlaintextKeyring"),
            ("keyrings.cryptfile.file", "PlaintextKeyring"),
            ("keyring.backends.file", "PlaintextKeyring"),
            ("keyring.backends.fail", "Keyring"),
            ("keyring.backends.null", "Keyring"),
        )
        for module_name, class_name in rejected:
            core, _, _ = fake_keyring(module=module_name, class_name=class_name)
            with self.subTest(backend=f"{module_name}.{class_name}"), patch.object(
                keystore.importlib, "import_module", side_effect=keyring_importer(core)
            ):
                self.assertFalse(keystore.storage_status()["available"])

        core, _, _ = fake_keyring(
            module="keyring.backends.chainer", class_name="ChainerBackend"
        )
        plain_core, _, _ = fake_keyring(
            module="custom.plaintext_backend", class_name="PlaintextBackend"
        )
        core.get_keyring().backends = [plain_core.get_keyring()]
        with patch.object(
            keystore.importlib,
            "import_module",
            side_effect=keyring_importer(core, plain_core.__backend_module__),
        ):
            self.assertFalse(keystore.storage_status()["available"])

    def test_custom_backend_save_fails_without_fallback_or_backend_calls(self):
        core, _, _ = fake_keyring(
            module="custom.plaintext_backend", class_name="PlaintextBackend"
        )
        get_secret = Mock()
        set_secret = Mock()
        delete_secret = Mock()
        core.get_password = get_secret
        core.set_password = set_secret
        core.delete_password = delete_secret
        with patch.object(
            keystore.importlib, "import_module", side_effect=keyring_importer(core)
        ), patch.object(keystore, "STORE_PATH") as store:
            with self.assertRaises(keystore.KeyStorageUnavailable):
                keystore.save_key("deepseek", "safe-test-key")
            with self.assertRaises(keystore.KeyStorageUnavailable):
                keystore.delete_key("deepseek")
        get_secret.assert_not_called()
        set_secret.assert_not_called()
        delete_secret.assert_not_called()
        store.write_text.assert_not_called()

    def test_locked_secret_service_is_unavailable_without_key_calls(self):
        core, _, _ = fake_keyring()
        get_secret, set_secret, delete_secret = Mock(), Mock(), Mock()
        core.get_password = get_secret
        core.set_password = set_secret
        core.delete_password = delete_secret
        with patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/test"}), \
             patch.object(keystore, "_probe_secret_service_state", return_value=(
                 False, "Secret Service 密钥库已锁定。",
                 {"deepseek": "unknown", "gemini": "unknown"},
             )), \
             patch.object(keystore, "_delete_secret_service_entry") as delete_entry, \
             patch.object(keystore.importlib, "import_module", side_effect=keyring_importer(core)):
            status = keystore.storage_status()
            self.assertFalse(status["available"])
            self.assertIn("锁定", status["message"])
            with self.assertRaises(keystore.KeyStorageUnavailable):
                keystore.delete_key("deepseek")
            delete_entry.assert_not_called()
            get_secret.assert_not_called()
            set_secret.assert_not_called()
            delete_secret.assert_not_called()

    def test_kwallet_unknown_state_fails_closed_without_probe_or_key_calls(self):
        core, _, _ = fake_keyring(
            module="keyring.backends.kwallet", class_name="DBusKeyring"
        )
        get_secret, set_secret, delete_secret = Mock(), Mock(), Mock()
        core.get_password = get_secret
        core.set_password = set_secret
        core.delete_password = delete_secret
        with patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/test"}), \
             patch.object(keystore, "_probe_secret_service_state") as probe, \
             patch.object(keystore.importlib, "import_module", side_effect=keyring_importer(core)):
            status, saved = keystore.storage_snapshot()
            self.assertFalse(status["available"])
            self.assertEqual(set(saved.values()), {"unknown"})
            with self.assertRaises(keystore.KeyStorageUnavailable):
                keystore.save_key("deepseek", "safe-test-key")
            with self.assertRaises(keystore.KeyStorageUnavailable):
                keystore.delete_key("deepseek")
            probe.assert_not_called()
        get_secret.assert_not_called()
        set_secret.assert_not_called()
        delete_secret.assert_not_called()

    def test_missing_dbus_is_unavailable(self):
        core, _, _ = fake_keyring()
        with patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": ""}), \
             patch.object(keystore, "_probe_secret_service_state") as probe, \
             patch.object(keystore.importlib, "import_module", side_effect=keyring_importer(core)):
            self.assertFalse(keystore.storage_status()["available"])
            probe.assert_not_called()

    def test_secret_service_probe_timeout_and_missing_collection(self):
        with patch.object(
            keystore.subprocess, "run", side_effect=subprocess.TimeoutExpired("secret-service-probe", 1.5)
        ) as run:
            available, message = keystore._probe_secret_service(timeout=1.5)
            self.assertFalse(available)
            self.assertIn("超时", message)
            self.assertEqual(run.call_args.kwargs["timeout"], 1.5)
        present = json.dumps({
            "locked": False,
            "saved": {"deepseek": "absent", "gemini": "present"},
        })
        with patch.object(
            keystore.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 0, stdout=present, stderr=""),
        ) as run:
            available, reason, saved = keystore._probe_secret_service_state(timeout=1.5)
            self.assertTrue(available)
            self.assertEqual(reason, "")
            self.assertEqual(saved, {"deepseek": "absent", "gemini": "present"})
            probe = run.call_args.args[0][3]
            self.assertIn("ReadAlias", probe)
            self.assertIn("SearchItems", probe)
            self.assertNotIn("get_default_collection", probe)
            self.assertNotIn("CreateCollection", probe)
            self.assertNotIn("CreateItem", probe)
            self.assertNotIn("Unlock", probe)
            self.assertNotIn("Prompt", probe)
            self.assertNotIn("GetSecret", probe)
            self.assertNotIn("SetSecret", probe)
            self.assertNotIn("Delete", probe)
            self.assertEqual(run.call_args.args[0][1:3], ["-B", "-c"])
            self.assertEqual(run.call_args.args[0][4], keystore._KEYRING_SERVICE)
            self.assertEqual(run.call_args.args[0][5], keystore._KEYRING_APP_ID)
        locked = json.dumps({
            "locked": True,
            "saved": {"deepseek": "unknown", "gemini": "unknown"},
        })
        with patch.object(
            keystore.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 0, stdout=locked, stderr=""),
        ):
            available, message, saved = keystore._probe_secret_service_state(timeout=1.5)
            self.assertFalse(available)
            self.assertIn("锁定", message)
            self.assertEqual(set(saved.values()), {"unknown"})

    def test_missing_default_collection_is_unknown_without_creation(self):
        response = json.dumps({
            "locked": None,
            "saved": {"deepseek": "unknown", "gemini": "unknown"},
        })
        with patch.object(
            keystore.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 0, stdout=response, stderr=""),
        ) as run:
            available, message, saved = keystore._probe_secret_service_state()
        self.assertFalse(available)
        self.assertIn("无法在不创建", message)
        self.assertEqual(set(saved.values()), {"unknown"})
        self.assertNotIn("get_default_collection", run.call_args.args[0][3])

    def test_configured_secret_service_is_accepted_without_desktop_variables(self):
        core, _, _ = fake_keyring()
        with patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/test", "DISPLAY": "", "WAYLAND_DISPLAY": ""}), \
             patch.object(keystore, "_probe_secret_service_state", return_value=(
                 True, "", {"deepseek": "absent", "gemini": "absent"},
             )), \
             patch.object(keystore.importlib, "import_module", side_effect=keyring_importer(core)):
            self.assertTrue(keystore.storage_status()["available"])

    def test_native_backend_with_unavailable_priority_fails_closed(self):
        core, _, _ = fake_keyring()
        core.get_keyring().priority = 0
        with patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/test"}), \
             patch.object(keystore, "_probe_secret_service_state") as probe, \
             patch.object(keystore.importlib, "import_module", side_effect=keyring_importer(core)):
            self.assertFalse(keystore.storage_status()["available"])
            probe.assert_not_called()

    def test_windows_storage_status_does_not_import_keyring(self):
        with project_tempdir() as tmp:
            store = Path(tmp) / "keys.json"
            with simulated_keystore_platform("nt", "win32"), \
                 patch.object(keystore, "STORE_PATH", store), \
                 patch.object(keystore.importlib, "import_module", side_effect=AssertionError("keyring import on Windows")):
                status = keystore.storage_status()
                self.assertTrue(status["available"])
                self.assertEqual(status["backend"], "dpapi")

    def test_windows_unreadable_dpapi_blob_is_unknown(self):
        with project_tempdir() as tmp:
            store = Path(tmp) / "keys.json"
            legacy = Path(tmp) / "legacy.json"
            store.write_text(json.dumps({
                "deepseek": base64.b64encode(b"unreadable-dpapi-blob").decode("ascii"),
            }), encoding="utf-8")
            with simulated_keystore_platform("nt", "win32"), \
                 patch.object(keystore, "STORE_PATH", store), \
                 patch.object(keystore, "_LEGACY_PATH", legacy), \
                 patch.object(keystore, "_unprotect", side_effect=OSError("DPAPI failed")):
                _storage, saved = keystore.storage_snapshot()
            self.assertEqual(saved, {"deepseek": "unknown", "gemini": "absent"})

    def test_linux_delete_uses_application_scoped_item_delete_without_secret_reads(self):
        response = json.dumps({"status": "deleted", "removed": 1})
        with patch.object(
            keystore.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 0, stdout=response, stderr=""),
        ) as run:
            deleted, reason = keystore._delete_secret_service_entry("deepseek")

        self.assertTrue(deleted)
        self.assertEqual(reason, "")
        argv = run.call_args.args[0]
        operation = argv[3]
        self.assertEqual(argv[4:], [
            keystore._KEYRING_SERVICE, keystore._KEYRING_APP_ID, "deepseek",
        ])
        self.assertIn('"service": service_name', operation)
        self.assertIn('"username": provider', operation)
        self.assertIn('"application": app_id', operation)
        self.assertIn('new_method_call(collection, "SearchItems", "a{ss}"', operation)
        self.assertIn('new_method_call(item, "Delete")', operation)
        self.assertIn("no_auto_start", operation)
        self.assertNotIn("GetSecret", operation)
        self.assertNotIn("get_password", operation)
        self.assertNotIn("get_secret", operation)
        self.assertNotIn('"Prompt"', operation)

    def test_linux_item_delete_probe_refuses_locked_collection_without_prompt(self):
        response = json.dumps({"status": "locked"})
        with patch.object(
            keystore.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 0, stdout=response, stderr=""),
        ) as run:
            deleted, reason = keystore._delete_secret_service_entry("deepseek")
        self.assertFalse(deleted)
        self.assertIn("锁定", reason)
        operation = run.call_args.args[0][3]
        self.assertLess(operation.index("if locked:"), operation.index("SearchItems"))
        self.assertNotIn('"Prompt"', operation)

    def test_linux_delete_does_not_call_keyring_get_or_backend_delete(self):
        core, _, _ = fake_keyring()
        get_secret, delete_secret = Mock(), Mock()
        core.get_password = get_secret
        core.delete_password = delete_secret
        with simulated_keystore_platform("posix", "linux"), \
             patch.object(keystore, "_inspect_linux_keyring", return_value=(
                 core, core.get_keyring(), "", {"deepseek": "present", "gemini": "absent"},
             )), patch.object(
                 keystore, "_delete_secret_service_entry", return_value=(True, "")
             ) as delete_entry, patch.object(keystore, "_keyring_call") as keyring_call:
            keystore.delete_key("deepseek")
        delete_entry.assert_called_once_with("deepseek")
        keyring_call.assert_not_called()
        get_secret.assert_not_called()
        delete_secret.assert_not_called()

    def test_dpapi_files_are_detected_but_never_read_moved_or_deleted(self):
        module_error = (None, None, "system keyring unavailable")
        with project_tempdir() as tmp:
            store = Path(tmp) / "windows.json"
            legacy = Path(tmp) / "legacy.json"
            original_store = b"not-readable-on-linux:dpapi-blob"
            original_legacy = b"legacy-dpapi-blob"
            store.write_bytes(original_store)
            legacy.write_bytes(original_legacy)
            with patch.object(keystore, "STORE_PATH", store), \
                 patch.object(keystore, "_LEGACY_PATH", legacy), \
                 patch.object(keystore, "storage_snapshot", return_value=(
                     {"available": False, "backend": None, "message": "unknown"},
                     {"deepseek": "unknown", "gemini": "unknown"},
                 )), \
                 patch.object(keystore, "_linux_keyring", return_value=module_error):
                self.assertTrue(keystore.migration_status()["required"])
                self.assertEqual(keystore.load_key("deepseek"), "")
                self.assertFalse(keystore.has_key("gemini"))
                with self.assertRaises(keystore.KeyStorageUnavailable):
                    keystore.delete_key("deepseek")
                self.assertEqual(store.read_bytes(), original_store)
                self.assertEqual(legacy.read_bytes(), original_legacy)

    def test_chat_config_survives_dpapi_files_and_key_operations_report_failure(self):
        try:
            import asyncio
            import httpx
            from fastapi import FastAPI
            from . import chat
        except ImportError as exc:
            self.skipTest(f"chat API dependencies are unavailable: {exc}")
        module_error = (None, None, "system keyring unavailable")
        app = FastAPI()
        app.include_router(chat.router)
        with project_tempdir() as tmp:
            store = Path(tmp) / "windows.json"
            legacy = Path(tmp) / "legacy.json"
            store.write_bytes(b"old windows dpapi data")
            legacy.write_bytes(b"old yinqi dpapi data")
            with patch.object(keystore, "STORE_PATH", store), \
                 patch.object(keystore, "_LEGACY_PATH", legacy), \
                 patch.object(chat, "storage_snapshot", return_value=(
                     {"available": False, "backend": None, "message": "unknown"},
                     {"deepseek": "unknown", "gemini": "unknown"},
                 )), \
                 patch.object(chat, "delete_key", side_effect=keystore.KeyStorageUnavailable("unknown")), \
                 patch.dict(os.environ, {"DEEPSEEK_API_KEY": "", "GEMINI_API_KEY": ""}):
                async def check_routes():
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
                    ) as client:
                        config = await client.get("/chat/config")
                        self.assertEqual(config.status_code, 200)
                        self.assertFalse(config.json()["key_storage"]["available"])
                        self.assertEqual(config.json()["saved_state"], {
                            "deepseek": "unknown", "gemini": "unknown",
                        })
                        self.assertTrue(config.json()["key_migration"]["required"])
                        saved = await client.post(
                            "/chat/key", json={"provider": "deepseek", "key": "sample-api-key"}
                        )
                        self.assertEqual(saved.status_code, 503)
                        removed = await client.delete("/chat/key/deepseek")
                        self.assertEqual(removed.status_code, 503)
                        self.assertIn("无法确认", removed.json()["detail"])
                asyncio.run(check_routes())
                self.assertEqual(store.read_bytes(), b"old windows dpapi data")
                self.assertEqual(legacy.read_bytes(), b"old yinqi dpapi data")

    def test_environment_key_precedes_saved_key_and_request_key_precedes_environment(self):
        try:
            from . import chat
        except ImportError as exc:
            self.skipTest(f"chat API dependencies are unavailable: {exc}")
        request = SimpleNamespace(headers={"x-deepseek-key": "request-key"})
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "environment-key"}),              patch.object(chat, "load_key", return_value="saved-key"):
            self.assertEqual(asyncio.run(chat._resolve_key("deepseek")), "environment-key")
            self.assertEqual(
                asyncio.run(chat._resolve_key("deepseek", request)), "request-key"
            )

    @unittest.skipUnless(os.name == "nt", "Real DPAPI requires native Windows; Windows branches are simulated in other tests")
    def test_windows_dpapi_format_legacy_migration_and_roundtrip(self):
        with project_tempdir() as tmp:
            store = Path(tmp) / ".kondream_keys.json"
            legacy = Path(tmp) / ".yinqi_pet_keys.json"
            with simulated_keystore_platform("nt", "win32"):
                legacy.write_text(
                    json.dumps({"deepseek": base64.b64encode(keystore._protect(b"legacy-key")).decode("ascii")}),
                    encoding="utf-8",
                )
                with patch.object(keystore, "STORE_PATH", store), patch.object(keystore, "_LEGACY_PATH", legacy):
                    self.assertEqual(keystore.load_key("deepseek"), "legacy-key")
                    self.assertFalse(legacy.exists())
                    keystore.save_key("gemini", "current-key")
                    data = json.loads(store.read_text(encoding="utf-8"))
                    self.assertEqual(set(data), {"deepseek", "gemini"})
                    self.assertEqual(keystore.load_key("gemini"), "current-key")
                    keystore.delete_key("gemini")
                    self.assertFalse(keystore.has_key("gemini"))


if __name__ == "__main__":
    unittest.main()
