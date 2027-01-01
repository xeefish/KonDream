import asyncio
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI

from . import updater as u

TEST_TMP = Path(__file__).resolve().parents[1] / ".cache" / "tmp" / "updater-tests"


def archive(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        for name, content in files.items():
            z.writestr(name, content)
    return data.getvalue()


def release(parts):
    return {"tag_name": "v9.0.0", "assets": [
        {"name": name, "size": len(data), "digest": "sha256:" + hashlib.sha256(data).hexdigest()}
        for name, data in parts.items()
    ]}


def fake_fetch(parts):
    def fetch(url, timeout, byte_range=None):
        data = json.dumps(release(parts)).encode() if url == u.API else parts[url.rsplit("/", 1)[1]]
        response = io.BytesIO(data)
        response.status = 200
        response.geturl = lambda: url
        return response
    return fetch


HTML = "app/pet_voice/web/chat.html"
NEW = b'<span id="appVersion">v9.0.0</span>'
FILES = {HTML: NEW, "KonDream.exe": b"stub", "runtime/python.exe": b"stub", "app/pet_voice/server.py": b""}


class UpdateTests(unittest.TestCase):
    def setUp(self):
        TEST_TMP.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.enterContext(patch.object(u.sys, "platform", "win32"))

    def test_stable_only(self):
        self.assertGreater(u.version("v1.10.0"), u.version("v1.9.2"))
        for tag in ("v1.0.1", "v1.1.0"):
            self.assertEqual(u.choose({"tag_name": tag}, "v1.1.0", True), [])
        self.assertEqual(u.choose({"tag_name":"v9.0.0-beta", "prerelease":True}, "v1.1.0", True), [])

    def test_patch_builder_preserves_version_for_online_install(self):
        from desktop import patch_tool
        from types import SimpleNamespace

        old, new = self.base / "old", self.base / "new"
        for folder, tag in ((old, "v8.0.0"), (new, "v9.0.0")):
            for name, content in FILES.items():
                file = folder / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(content.replace(b"v9.0.0", tag.encode()))
            (folder / ".patch_version").write_text(json.dumps({"version": tag}))
        baseline = {"version": "v8.0.0", "files": patch_tool.scan_dir(old)}
        args = SimpleNamespace(target=str(new), from_version="v8.0.0", to_version="v9.0.1", note="")
        with patch.object(patch_tool, "PATCH_DIR", self.base), \
             patch.object(patch_tool, "load_manifest", return_value=baseline), \
             patch.object(patch_tool, "save_snapshot"):
            with self.assertRaises(ValueError):
                patch_tool.cmd_build(args)
            args.to_version = "v9.0.0"
            (new / HTML).write_bytes(NEW.replace(b"v9.0.0", b"v8.0.0"))
            with self.assertRaises(ValueError):
                patch_tool.cmd_build(args)
            (new / HTML).write_bytes(NEW)
            self.assertEqual(patch_tool.cmd_build(args), 0)
        dest = self.base / "installed"
        u.unpack(next(self.base.glob("*.zip")), dest, old, "v8.0.0", "v9.0.0", True)
        self.assertEqual(json.loads((dest / ".patch_version").read_text())["version"], u.installed(dest / "app"))

    def test_patch_filters_runtime_files_for_every_character(self):
        from desktop.patch_tool import scan_dir
        out = self.base / "app/outputs"
        (out / ".voice_cache").mkdir(parents=True)
        (out / ".voice_cache/greeting.wav").touch()
        for who in ("fubuki", "mio", "sora", "guest"):
            folder = out / who / "model"
            folder.mkdir(parents=True)
            for name in ("model.safetensors", "compact.delta", "compact.restore.partial", "KonDream.partial"):
                (folder / name).touch()
        files = scan_dir(self.base)
        self.assertEqual(len(files), 4)
        self.assertTrue(all(k.endswith("/compact.delta") for k in files))

    def test_weight_delta_restore_is_atomic(self):
        from pet_voice.compact_model import restore_delta, xor_weights
        base = self.base / "base"
        base.write_bytes(b"abcd")
        target = self.base / "compact.safetensors"
        target.write_bytes(b"1234")
        delta = target.with_suffix(".delta")
        xor_weights(base, target, delta)
        target.write_bytes(b"prev")
        marker = target.with_suffix(".sha256")
        marker.write_text("bad")
        with self.assertRaises(ValueError):
            restore_delta(base, target)
        self.assertEqual(target.read_bytes(), b"prev")
        self.assertTrue(delta.exists())
        self.assertFalse(target.with_suffix(".restore.partial").exists())
        marker.write_text(hashlib.sha256(b"1234").hexdigest())
        restore_delta(base, target)
        self.assertEqual(target.read_bytes(), b"1234")
        self.assertFalse(delta.exists())

    def test_download_resumes_after_timeout_and_short_read(self):
        data = b"0123456789"
        calls = []
        progress = []

        def fetch(url, timeout, byte_range):
            calls.append(byte_range)
            start, end = byte_range
            if len(calls) == 1:
                raise TimeoutError()
            response = io.BytesIO(data[start:2 if len(calls) == 2 else end+1])
            response.geturl = lambda: url
            response.status = 206
            response.headers = {"Content-Range": f"bytes {start}-{end}/{len(data)}"}
            return response

        target = self.base / "download"
        with patch.object(u, "RANGE_SIZE", 4), patch.object(u, "fetch", fetch), patch.object(u.time, "sleep"):
            u.download(release({"p.zip":data})["assets"], "v9.0.0", target, progress.append)
        self.assertEqual(target.read_bytes(), data)
        self.assertEqual(calls, [(0, 3), (0, 3), (2, 5), (6, 9)])
        self.assertEqual(sum("重试" in m for m in progress), 2)
        self.assertEqual(progress[-1], "下载中 100%")

    def test_ignored_range_restarts_only_current_volume(self):
        parts = {"p.001": b"first", "p.002": b"second"}
        def fetch(url, timeout, byte_range):
            r = fake_fetch(parts)(url, timeout)
            if url.endswith("002") and byte_range[0] == 0:
                r.truncate(2)
            return r
        target = self.base / "download"
        with patch.object(u, "fetch", fetch), patch.object(u.time, "sleep"):
            u.download(release(parts)["assets"], "v9.0.0", target, lambda _: None)
        self.assertEqual(target.read_bytes(), b"firstsecond")

    def test_range_mismatch_is_rejected(self):
        parts = {"p.zip": b"abc"}
        r = fake_fetch(parts)("https://example.org/p.zip", 60)
        r.status = 206
        r.headers = {"Content-Range": "bytes 1-3/4"}
        with patch.object(u, "fetch", return_value=r), self.assertRaisesRegex(ValueError, "分段"):
            u.download(release(parts)["assets"], "v9.0.0", self.base / "bad", lambda _: None)

    def test_retry_limit_and_permanent_http_error(self):
        parts = release({"p.zip": b"test"})["assets"]
        with patch.object(u.time, "sleep") as sleep:
            for code, count in [(503, 4), (404, 1)]:
                err = u.HTTPError(u.API, code, "error", {}, None)
                with patch.object(u, "fetch", side_effect=err) as request, self.assertRaises(u.HTTPError):
                    u.download(parts, "v9.0.0", self.base / str(code), lambda _: None)
                self.assertEqual(request.call_count, count)
            self.assertEqual(sleep.call_count, 3)

    def test_split_full_and_no_overwrite(self):
        blob = archive({"KonDream-Lite/" + k: v for k, v in FILES.items()})
        parts = {"KonDream-Lite-v9.0.0.zip.001": blob[:40], "KonDream-Lite-v9.0.0.zip.002": blob[40:]}
        job = u.Updates()
        job.home = None
        with patch.object(u, "fetch", fake_fetch(parts)), patch.object(Path, "home", return_value=self.base):
            job.check()
            job.install()
            self.assertEqual(u.installed(job.folder / "app"), "v9.0.0")
            with self.assertRaises(ValueError):
                job.install()
            job.check()
            self.assertEqual(job.state["status"], "installed")

    def test_incremental_keeps_old(self):
        job = u.Updates()
        home = job.home = self.base / "old"
        for name, content in FILES.items():
            f = home / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(content.replace(b"v9.0.0", job.current.encode()))
        (home / "obsolete").touch()
        meta = {"from_version":job.current, "to_version":"v9.0.0", "added":{}, "deleted":["obsolete"],
                "modified":{HTML:{"sha256":hashlib.sha256(NEW).hexdigest()}}}
        parts = {f"KonDream-Lite-patch-{job.current}-to-v9.0.0.zip":
                 archive({"patch.json":json.dumps(meta), "payload/" + HTML: NEW})}
        with patch.object(u, "fetch", fake_fetch(parts)):
            job.check()
            job.install()
        self.assertEqual(u.installed(home / "app"), job.current)
        self.assertTrue((home / "obsolete").exists())
        self.assertFalse((job.folder / "obsolete").exists())
        self.assertEqual(u.installed(job.folder / "app"), "v9.0.0")

    def test_bad_digest_and_unsafe_paths(self):
        parts = {"KonDream-Lite-v9.0.0.zip": b"test"}
        job = u.Updates()
        job.home = None
        with patch.object(u, "fetch", fake_fetch(parts)), patch.object(Path, "home", return_value=self.base):
            job.check()
            parts["KonDream-Lite-v9.0.0.zip"] = b"oops"
            with self.assertRaises(ValueError):
                job.install()
        self.assertFalse(list((self.base / "KonDream").iterdir()))
        for name in ("../outside", "app/../../outside", "C:/bad", "/root", "a:b", "app\\bad"):
            with self.assertRaises(ValueError):
                u.safe_path(self.base, name)


class RouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_startup_check_retry_and_origin(self):
        app = FastAPI()
        app.include_router(u.update_router())
        headers = {"origin":"http://127.0.0.1", "x-kondream-update":"1"}
        with patch.object(u, "fetch", side_effect=TimeoutError()) as fetch, patch.object(u.time, "sleep"):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=headers["origin"]) as c:
                async def wait():
                    for _ in range(100):
                        if (await c.get("/v1/update")).json()["status"] == "error":
                            return
                        await asyncio.sleep(.01)
                    self.fail("update did not finish")
                await wait()
                await wait()
                self.assertEqual(fetch.call_count, 4)
                self.assertEqual((await c.post("/v1/update/install")).status_code, 403)
                await c.post("/v1/update/check", headers=headers)
                await wait()
                self.assertEqual(fetch.call_count, 8)


class LinuxUpdateTests(unittest.IsolatedAsyncioTestCase):
    def test_linux_check_is_manual_and_never_selects_windows_assets(self):
        job = u.Updates()
        windows_assets = {"KonDream-Lite-v9.0.0.zip": b"windows-only"}
        with patch.object(u.sys, "platform", "linux"), \
             patch.object(u, "fetch", fake_fetch(windows_assets)), \
             patch.object(u, "choose", side_effect=AssertionError("must not select a Windows package")), \
             patch.object(job, "destination", side_effect=AssertionError("must not create a destination")):
            job.check()
        self.assertEqual(job.state["status"], "manual")
        self.assertEqual(job.state["latest"], "v9.0.0")
        self.assertIn("Linux", job.state["message"])

    async def test_linux_update_routes_reject_install_and_open(self):
        app = FastAPI()
        app.include_router(u.update_router())
        headers = {"origin": "http://127.0.0.1", "x-kondream-update": "1"}
        with patch.object(u.sys, "platform", "linux"):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=headers["origin"]
            ) as client:
                install = await client.post("/v1/update/install", headers=headers, json={})
                open_folder = await client.post("/v1/update/open", headers=headers, json={})
        self.assertEqual(install.status_code, 409)
        self.assertEqual(open_folder.status_code, 409)
        self.assertIn("Linux", install.json()["detail"])
        self.assertIn("Linux", open_folder.json()["detail"])
