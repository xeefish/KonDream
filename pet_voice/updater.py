"""GitHub stable releases. Install beside the running copy, never over user files."""
import asyncio
import hashlib
import http.client
import json
import logging
import os
import re
import shutil
import ssl
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path
from urllib.error import HTTPError, URLError

from fastapi import APIRouter, HTTPException, Request

from .versioning import installed, version

ROOT = Path(__file__).resolve().parents[1]
REPO = "xeefish/KonDream"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
LOG = logging.getLogger(__name__)
RANGE_SIZE = 8 * 1024 * 1024
RETRY_DELAYS = (1, 2, 4)
NETWORK_ERRORS = (TimeoutError, ConnectionError, URLError, http.client.IncompleteRead, ssl.SSLEOFError)


def choose(release, current, portable):
    tag = release["tag_name"]
    if release.get("draft") or release.get("prerelease") or version(tag) <= version(current):
        return []
    files = {a["name"]: a for a in release["assets"]}
    target = "v" + tag.lstrip("v")
    patch = f"KonDream-Lite-patch-{current}-to-{target}.zip"
    if portable and patch in files:
        return [files[patch]]
    for suffix in (target, "win64", target + "-win64"):
        name = f"KonDream-Lite-{suffix}.zip"
        if name in files:
            return [files[name]]
        parts = sorted(k for k in files if re.fullmatch(re.escape(name) + r"\.\d{3}", k))
        if parts and all(k == f"{name}.{i:03}" for i, k in enumerate(parts, 1)):
            return [files[k] for k in parts]
    if portable:
        for k in files:
            m = re.fullmatch(r"KonDream-Lite-patch-(v\d+\.\d+\.\d+)\+-to-" + re.escape(target) + r"\.zip", k)
            if m and version(m[1]) <= version(current):
                return [files[k]]
    raise ValueError("没有适配当前版本的安装包，请查看发布页")


def fetch(url, timeout, byte_range=None):
    headers = {"User-Agent": "KonDream-Updater", "Cache-Control": "no-cache"}
    if byte_range is not None:
        headers["Range"] = f"bytes={byte_range[0]}-{byte_range[1]}"
        headers["Accept-Encoding"] = "identity"
    req = urllib.request.Request(url, headers=headers)
    return urllib.request.urlopen(req, timeout=timeout)


def retry_network(exc, attempt, report):
    if isinstance(exc, HTTPError):
        exc.close()
        if exc.code not in (408, 429, 500, 502, 503, 504):
            raise exc
    if isinstance(getattr(exc, "reason", None), ssl.SSLCertVerificationError):
        raise exc
    if attempt >= len(RETRY_DELAYS):
        raise exc
    report(f"连接中断，正在重试（{attempt + 1}/{len(RETRY_DELAYS)}）")
    time.sleep(RETRY_DELAYS[attempt])


def read_release(report):
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            with fetch(API, 15) as response:
                return json.load(response)
        except NETWORK_ERRORS as exc:
            retry_network(exc, attempt, report)


def download(parts, tag, dest, report):
    total = sum(a["size"] for a in parts)
    done = 0
    with dest.open("xb") as out:
        for asset in parts:
            expected = asset.get("digest") or ""
            if not re.fullmatch("sha256:[0-9a-f]{64}", expected):
                raise ValueError("发布包缺少 SHA-256 校验信息")
            url = f"https://github.com/{REPO}/releases/download/{tag}/{asset['name']}"
            digest = hashlib.sha256()
            size = asset["size"]
            offset = retries = 0
            while offset < size:
                end = min(size, offset + RANGE_SIZE) - 1
                try:
                    with fetch(url, 60, (offset, end)) as response:
                        if not response.geturl().startswith("https://"):
                            raise ValueError("下载地址不安全")
                        if response.status == 206:
                            if response.headers.get("Content-Range") != f"bytes {offset}-{end}/{size}":
                                raise ValueError("下载分段不匹配，请重试")
                        elif response.status == 200:
                            # Some proxies ignore Range. Restart this asset only.
                            if offset:
                                out.seek(done)
                                out.truncate()
                                digest = hashlib.sha256()
                                offset = 0
                            end = size - 1
                        else:
                            raise ValueError("下载响应异常，请重试")
                        while offset <= end:
                            block = response.read(min(256 * 1024, end + 1 - offset))
                            if not block:
                                raise http.client.IncompleteRead(b"", end + 1 - offset)
                            out.write(block)
                            digest.update(block)
                            offset += len(block)
                            report(f"下载中 {(done + offset) * 100 // total}%")
                        if response.read(1):
                            raise ValueError("下载大小异常")
                except NETWORK_ERRORS as exc:
                    if offset == size:
                        break  # The final SHA-256 still authenticates all expected bytes.
                    retry_network(exc, retries, report)
                    retries += 1
            if size <= 0 or "sha256:" + digest.hexdigest() != expected:
                raise ValueError("下载不完整或校验失败")
            done += size


def safe_path(folder, name):
    if not name or any(c in name for c in ("\\", ":", "\0")) or any(
        not part or part in (".", "..") or part.endswith((" ", ".")) or Path(part).is_reserved()
        for part in name.split("/")
    ):
        raise ValueError("更新包路径异常")
    path = folder / name
    if not path.resolve().is_relative_to(folder.resolve()):
        raise ValueError("更新包路径越界")
    return path


def skip_cache(folder, names):
    excluded = {"__pycache__", ".voice_cache", "KonDream.partial", "compact.restore.partial"}
    if "compact.safetensors" in names:
        excluded.add("model.safetensors")
    for name in names:
        path = Path(folder) / name
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise ValueError("安装目录含链接，请使用完整包")
    return excluded


def unpack(archive, stage, home, current, target, patch):
    with zipfile.ZipFile(archive) as z:
        required = sum(i.file_size for i in z.infolist())
        if patch:
            for folder, dirs, files in os.walk(home):
                ignored = skip_cache(folder, dirs + files)
                required += sum((Path(folder) / f).stat().st_size for f in files if f not in ignored)
        if required > shutil.disk_usage(stage.parent).free:
            raise ValueError("安装空间不足，请释放磁盘空间后重试")
        if patch:
            meta = json.loads(z.read("patch.json"))
            if current not in meta.get("supported_from_versions", [meta["from_version"]]) or meta["to_version"] != target:
                raise ValueError("补丁版本不匹配")
            shutil.copytree(home, stage, ignore=skip_cache)
            for rel in meta["deleted"]:
                safe_path(stage, rel).unlink(missing_ok=True)
            changes = {**meta["added"], **meta["modified"]}
            entries = [(rel, "payload/" + rel) for rel in changes]
        else:
            prefix = next((x for x in ("", "KonDream-Lite/") if x + "KonDream.exe" in z.namelist()), None)
            if prefix is None:
                raise ValueError("无法识别便携包")
            entries = [(i.filename[len(prefix):], i.filename) for i in z.infolist()
                       if not i.is_dir() and i.filename.startswith(prefix)]
        for rel, member in entries:
            path = safe_path(stage, rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            with z.open(member) as src, path.open("wb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
            if patch:
                with path.open("rb") as src:
                    if hashlib.file_digest(src, "sha256").hexdigest() != changes[rel]["sha256"]:
                        raise ValueError("补丁文件校验失败")
    if not all((stage / f).is_file() for f in ("KonDream.exe", "runtime/python.exe", "app/pet_voice/server.py")):
        raise ValueError("安装包不完整")
    if installed(stage / "app") != target:
        raise ValueError("安装包版本不符")


class Updates:
    def __init__(self):
        self.current = installed(ROOT)
        launcher = Path(os.environ.get("KONDREAM_LAUNCHER", ""))
        self.home = ROOT.parent if launcher.is_file() and launcher.resolve() == ROOT.parent / "KonDream.exe" and ROOT.name == "app" else None
        self.state = {"status": "idle"}
        self.task = None
        self.folder = None

    def destination(self, version_tag):
        base = self.home.parent if self.home else Path.home() / "KonDream"
        return base / ("KonDream-Lite-" + version_tag)

    def check(self):
        release = read_release(lambda message: self.state.update(message=message))
        tag = release["tag_name"]
        if release.get("draft") or release.get("prerelease") or version(tag) <= version(self.current):
            self.state = {"status": "current"}
            return
        latest = "v" + tag.lstrip("v")
        if sys.platform.startswith("linux"):
            self.state = dict(
                status="manual",
                latest=latest,
                message="Linux 版仅提供手动更新，请从发布页下载适合当前发行版的版本。",
            )
            return
        dest = self.destination(latest)
        if (dest / "KonDream.exe").is_file() and (dest / "app/pet_voice/web/chat.html").is_file():
            if installed(dest / "app") == latest:
                self.folder = dest
                self.state = dict(status="installed", latest=latest, message=str(dest))
                return
        try:
            self.parts = choose(release, self.current, self.home is not None)
        except ValueError as exc:
            self.state = dict(status="manual", latest=latest, message=str(exc))
            return
        self.tag = tag
        self.state = dict(status="available", latest=latest,
                          size=sum(a["size"] for a in self.parts),
                          patch="-patch-" in self.parts[0]["name"])

    def install(self):
        target = self.state["latest"]
        dest = self.destination(target)
        base = dest.parent
        base.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            raise ValueError("目标目录已存在，未覆盖。请检查 " + str(dest))

        def report(message):
            self.state["message"] = message

        with tempfile.TemporaryDirectory(prefix=".updating-", dir=base) as tmp:
            archive, stage = Path(tmp) / "release.zip", Path(tmp) / "new"
            download(self.parts, self.tag, archive, report)
            report("正在安装并校验文件…")
            unpack(archive, stage, self.home, self.current, target, self.state["patch"])
            if dest.exists():
                raise ValueError("目标目录已存在，未覆盖")
            stage.rename(dest)
        self.folder = dest
        self.state.update(status="installed", message=str(dest))

    async def run(self, action):
        try:
            await asyncio.to_thread(action)
        except Exception as exc:
            LOG.warning("Update failed: %r", exc)
            msg = "请检查网络连接后重试"
            if isinstance(exc, HTTPError):
                msg = f"GitHub 暂不可用（{exc.code}），请稍后重试"
            elif isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError):
                msg = "连接 GitHub 超时，已自动重试，请稍后再试"
            elif isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError):
                msg = str(exc)
            elif getattr(exc, "errno", None) == 28:
                msg = "磁盘空间不足"
            elif isinstance(exc, PermissionError):
                msg = "无法写入安装目录"
            self.state.update(status="error", message=msg)

    def start(self, action):
        if sys.platform.startswith("linux") and action == "install":
            raise HTTPException(409, "Linux 版不支持自动安装更新，请从发布页手动获取适用版本。")
        if self.task and not self.task.done():
            return
        if action == "install":
            if self.state["status"] != "available":
                raise HTTPException(409)
            self.state.update(status="installing", message="正在连接 GitHub…")
            work = self.install
        else:
            self.state = {"status": "checking"}
            work = self.check
        self.task = asyncio.create_task(self.run(work))


def update_router():
    router = APIRouter()
    updates = Updates()

    def payload():
        result = updates.state.copy()
        result["platform"] = "linux" if sys.platform.startswith("linux") else "windows" if os.name == "nt" else sys.platform
        return result

    @router.get("/v1/update")
    async def status():
        if updates.state["status"] == "idle":
            updates.start("check")
        return payload()

    @router.post("/v1/update/{action}")
    async def update(action: str, request: Request):
        if request.headers.get("origin") != "http://" + request.headers["host"] or request.headers.get("x-kondream-update") != "1":
            raise HTTPException(403)
        if action == "open" and sys.platform.startswith("linux"):
            raise HTTPException(409, "Linux 版没有自动打开安装目录的操作，请从发布页手动更新。")
        if action == "open" and updates.folder:
            os.startfile(updates.folder)
        elif action in ("check", "install"):
            updates.start(action)
        else:
            raise HTTPException(400)
        return payload()

    return router
