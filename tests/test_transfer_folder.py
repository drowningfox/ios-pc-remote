"""Run from the project directory with python -m unittest discover -s tests."""

import asyncio
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from fastapi import HTTPException, Request, UploadFile


SOURCE = Path(__file__).resolve().parents[1]


class AppFixture(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.app = self.home / "app"
        (self.app / "static").mkdir(parents=True)
        shutil.copyfile(SOURCE / "server.py", self.app / "server.py")
        self.old = self.home / "old-share"
        self.old.mkdir()
        self.private = self.old / "private.txt"
        self.private.write_bytes(b"unchanged")
        self.config = self.app / "config.json"
        self.config.write_text(json.dumps({
            "allowed_file_roots": [str(self.home), str(self.old), str(self.app)],
            "max_upload_mb": 1,
        }), encoding="utf-8")
        self.request = Request({"type": "http", "headers": []})
        spec = importlib.util.spec_from_file_location("test_app", self.app / "server.py")
        self.server = server = importlib.util.module_from_spec(spec)
        # Only the file handlers run. No desktop control or live server is involved.
        with patch.object(Path, "home", return_value=self.home), patch.dict(
            sys.modules, {"win_control": types.ModuleType("win_control"), spec.name: server}
        ):
            spec.loader.exec_module(server)
        self.addCleanup(server.SESSIONS.db.close)
        self.root = server.TRANSFER.root


class TransferTests(AppFixture):
    def setUp(self):
        super().setUp()
        self.server.require_auth = lambda request: "test"

    async def test_new_and_existing_config(self):
        s = self.server
        self.assertEqual(self.root.parent, self.home)
        self.assertEqual(self.root.name, "PCRemote-LAN-Transfer")
        self.assertTrue(self.root.is_dir())
        self.assertEqual(s.CONFIG["allowed_file_roots"], [str(self.root)])
        self.assertEqual(self.private.read_bytes(), b"unchanged")
        self.assertEqual(list(self.root.iterdir()), [])
        # Even a stale in-memory list cannot extend the boundary.
        s.CONFIG["allowed_file_roots"] = [str(self.old)]
        self.assertEqual(await s.file_roots(self.request),
                         {"roots": [{"label": self.root.name, "path": "/"}]})
        with self.assertRaises(HTTPException):
            await s.list_files(self.request, str(self.old))
        self.config.unlink()
        with patch.object(s, "_detect_quick_apps", return_value=[]):
            fresh = s.load_or_create_config()
        self.assertEqual(fresh["allowed_file_roots"], [str(self.root)])
        self.assertTrue(s.TOKEN_FILE.is_file())
        self.assertFalse(s.TOKEN_FILE.is_relative_to(self.root))
        self.assertFalse(s.CONFIG_PATH.is_relative_to(self.root))

    async def test_normal_transfer_and_parent(self):
        s = self.server
        created = await s.mkdir_api(s.MkdirBody(parent="/", name="手机资料"), self.request)
        self.assertEqual(created["path"], "/手机资料")
        upload = UploadFile(io.BytesIO(b"test content"), filename="notes 1.txt")
        await s.upload_file(self.request, created["path"], upload)
        parent = await s.list_files(self.request, "/")
        self.assertEqual(parent["parent"], "")
        self.assertEqual(parent["entries"][0]["path"], created["path"])
        listing = await s.list_files(self.request, created["path"])
        self.assertEqual(listing["parent"], "/")
        self.assertNotIn(str(self.home), str(listing))
        self.assertEqual(listing["entries"][0]["path"], "/手机资料/notes 1.txt")
        download = await s.download_file(self.request, listing["entries"][0]["path"])
        self.assertEqual(Path(download.path).read_bytes(), b"test content")

    async def test_conflicts_keep_existing_files_and_folders(self):
        original = self.root / "报告.txt"
        original.write_bytes(b"original")
        folder = self.root / "folder"
        folder.mkdir()
        for name, content in [(original.name, b"new"), (original.name, b"x" * 1048577),
                              (folder.name, b"new")]:
            upload = UploadFile(io.BytesIO(content), filename=name)
            with self.subTest(name=name, size=len(content)), self.assertRaises(HTTPException) as err:
                await self.server.upload_file(self.request, "/", upload)
            self.assertEqual(err.exception.status_code, 409)
            self.assertTrue(upload.file.closed)
            self.assertEqual(original.read_bytes(), b"original")
            self.assertTrue(folder.is_dir())
        self.assertCountEqual(self.root.iterdir(), [folder, original])

    async def test_overlapping_uploads_only_publish_one_complete_file(self):
        s = self.server
        name = "photo.jpg"
        slow = UploadFile(io.BytesIO(b"partial"), filename=name)
        fast = UploadFile(io.BytesIO(b"finished"), filename=name)
        read = slow.read

        async def interleave(size):
            chunk = await read(size)
            if not chunk:
                # The first request is still open while a second upload finishes.
                self.assertEqual((await s.list_files(self.request, "/"))["entries"], [])
                staged, = self.root.iterdir()
                with self.assertRaises(HTTPException):
                    await s.download_file(self.request, "/" + staged.name)
                result = await s.upload_file(self.request, "/", fast)
                self.assertEqual(result, {"ok": True, "name": name, "size": 8})
            return chunk

        with patch.object(slow, "read", interleave), self.assertRaises(HTTPException) as err:
            await s.upload_file(self.request, "/", slow)
        self.assertEqual(err.exception.status_code, 409)
        self.assertEqual(list(self.root.iterdir()), [self.root / name])
        self.assertEqual((self.root / name).read_bytes(), b"finished")

    async def test_oversize_upload_leaves_no_file(self):
        upload = UploadFile(io.BytesIO(b"x" * 1048577), filename="large.bin")
        with self.assertRaises(HTTPException) as err:
            await self.server.upload_file(self.request, "/", upload)
        self.assertEqual(err.exception.status_code, 413)
        self.assertTrue(upload.file.closed)
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_interrupted_upload_cleans_only_its_staging_file(self):
        other = self.root / ".pcr-other.part"
        other.write_bytes(b"keep")
        for error in (ConnectionError, asyncio.CancelledError):
            upload = UploadFile(io.BytesIO(), filename="interrupted.txt")
            with patch.object(upload, "read", side_effect=[b"partial", error]):
                with self.assertRaises(error):
                    await self.server.upload_file(self.request, "/", upload)
            self.assertTrue(upload.file.closed)
            self.assertEqual(list(self.root.iterdir()), [other])
            self.assertEqual(other.read_bytes(), b"keep")

    async def test_other_locations_and_protected_names(self):
        s = self.server
        for key in ("", str(self.app), str(self.old), "/..", "/child/../old-share",
                    "//server/share", "/C:/data", "/a\\b", "/notes:stream", "/NUL"):
            with self.subTest(key=key), self.assertRaises(HTTPException):
                await s.list_files(self.request, key)
        for name in ("config.json", "ACCESS-TOKEN.txt", "login-qr.png", "client.key",
                     "secret.pem", ".env", "credentials.json", "certs", "logs"):
            item = self.root / name
            item.write_bytes(b"local")
            with self.subTest(name=name), self.assertRaises(HTTPException):
                await s.download_file(self.request, "/" + name)
            with self.assertRaises(HTTPException):
                await s.upload_file(self.request, "/", UploadFile(io.BytesIO(), filename=name))
            self.assertEqual(item.read_bytes(), b"local")
        self.assertEqual((await s.list_files(self.request, "/"))["entries"], [])
        with self.assertRaises(HTTPException):
            await s.mkdir_api(s.MkdirBody(parent="/", name="../outside"), self.request)
        with self.assertRaises(HTTPException):
            await s.upload_file(self.request, str(self.old), UploadFile(io.BytesIO(), filename="new.txt"))
        self.assertFalse((self.old / "new.txt").exists())

    async def test_nested_children_stay_in_their_parent(self):
        s = self.server
        child = await s.mkdir_api(s.MkdirBody(parent="/", name="folder"), self.request)
        for name in ("../outside", "two/parts", "my:file", ".env", "login-remote-qr.png",
                     "dns-token.txt", "zone-id.txt", "cloudflared-config.yml"):
            with self.subTest(name=name), self.assertRaises(HTTPException):
                await s.upload_file(self.request, child["path"], UploadFile(io.BytesIO(), filename=name))
            with self.assertRaises(HTTPException):
                await s.mkdir_api(s.MkdirBody(parent=child["path"], name=name), self.request)
        self.assertEqual((await s.list_files(self.request, child["path"]))["entries"], [])
        self.assertEqual((await s.list_files(self.request, "/"))["entries"][0]["name"], "folder")
        self.assertEqual(self.private.read_bytes(), b"unchanged")

    def link_directory(self, source, target):
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(source), str(target))
        else:
            target.symlink_to(source, target_is_directory=True)

    async def test_links_are_hidden_and_inaccessible(self):
        s = self.server
        self.link_directory(self.old, self.root / "folder")
        os.link(self.private, self.root / "alias.txt")
        self.assertEqual((await s.list_files(self.request, "/"))["entries"], [])
        for name in ("/folder/private.txt", "/alias.txt"):
            with self.assertRaises(HTTPException):
                await s.download_file(self.request, name)
        for directory, name in (("/folder", "private.txt"), ("/", "alias.txt")):
            with self.assertRaises(HTTPException):
                await s.upload_file(self.request, directory, UploadFile(io.BytesIO(), filename=name))
        with self.assertRaises(HTTPException):
            await s.mkdir_api(s.MkdirBody(parent="/folder", name="new"), self.request)
        self.assertEqual(self.private.read_bytes(), b"unchanged")
        self.assertFalse((self.old / "new").exists())

    async def test_replaced_root_and_app_overlap(self):
        s = self.server
        self.root.rename(self.home / "moved")
        self.root.mkdir()
        with self.assertRaises(HTTPException):
            await s.file_roots(self.request)
        self.root.rmdir()
        self.link_directory(self.old, self.root)
        with self.assertRaises(HTTPException):
            await s.file_roots(self.request)
        with patch.object(Path, "home", return_value=self.home):
            for name in (self.root.name, self.app.name):
                invalid = s.TransferFolder(self.app, name)
                with self.assertRaises(HTTPException):
                    invalid.resolve("/")


if __name__ == "__main__":
    unittest.main()
