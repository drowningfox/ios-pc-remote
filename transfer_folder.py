"""File-transfer boundary. API paths are virtual, rooted at /."""

from __future__ import annotations

import os
from pathlib import Path
import re
import stat
import tempfile

from fastapi import HTTPException, UploadFile


# Keep local settings, authentication material and their usual copies out of transfers.
_PRIVATE = {
    "config.json", "credentials", "credentials.json", "secrets.json",
    "certs", "logs", "cloudflared-config.yml", "cloudflared-config.yaml",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
}
_PRIVATE_SUFFIXES = (
    "token.txt", "zone-id.txt", ".key", ".pem", ".pfx", ".p12", ".crt",
    ".cer", ".ppk", ".jks", ".kdbx",
)
_DEVICE = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³])")
_TUNNEL_KEY = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\.json")


def _check_name(name: str) -> None:
    lower = name.casefold()
    if (
        not name or name.startswith(".") or name.endswith((" ", "."))
        or any(ord(c) < 32 or c in '\\/:*?"<>|' for c in name)
        or _DEVICE.fullmatch(lower.partition(".")[0].rstrip())
        or lower in _PRIVATE or lower.endswith(_PRIVATE_SUFFIXES)
        or (lower.startswith("login") and lower.endswith("qr.png"))
        or _TUNNEL_KEY.fullmatch(lower)
    ):
        raise HTTPException(403, "该名称不能用于文件传输")


def _inspect(path: Path):
    # lstat first: never walk through junctions, symlinks or other reparse points.
    info = path.lstat()
    if (
        stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))
        or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1)
        or path.resolve(strict=True) != path
    ):
        raise HTTPException(403, "仅支持传输目录中的普通文件和文件夹")
    return info


class TransferFolder:
    def __init__(self, app_dir: Path, folder_name: str):
        self.root = Path.home().resolve() / folder_name
        self._identity = None
        app_dir = app_dir.resolve()
        if app_dir.is_relative_to(self.root) or self.root.is_relative_to(app_dir):
            return
        try:
            try:
                self.root.mkdir(mode=0o700)
            except FileExistsError:
                pass
            info = _inspect(self.root)
            if stat.S_ISDIR(info.st_mode):
                self._identity = (info.st_dev, info.st_ino)
        except (OSError, RuntimeError, HTTPException):
            # A missing or unsafe folder disables only transfers, never widens access.
            pass

    def resolve(self, key: str, *, child: str | None = None) -> Path:
        """Only a new final component may be missing, never its parent."""
        if not key.startswith("/"):
            raise HTTPException(403, "仅可访问专用传输目录")
        parts = [] if key == "/" else key[1:].split("/")
        for part in parts:
            _check_name(part)
        if child is not None:
            _check_name(child)
        try:
            path = self.root
            info = _inspect(path)
            if self._identity != (info.st_dev, info.st_ino):
                raise HTTPException(403, "传输目录不可用，请检查后重启服务")
            for part in parts:
                path = path / part
                _inspect(path)
            if child is not None:
                if not path.is_dir():
                    raise HTTPException(404, "目标目录不存在")
                path = path / child
                try:
                    _inspect(path)
                except FileNotFoundError:
                    pass
            return path
        except (FileNotFoundError, NotADirectoryError):
            raise HTTPException(404, "文件或目录不存在") from None
        except (OSError, RuntimeError, ValueError):
            raise HTTPException(403, "无法访问传输目录中的该项") from None

    async def save_upload(self, directory: str, file: UploadFile, max_mb: int) -> tuple[Path, int]:
        """Publish complete uploads only, without replacing an existing name."""
        name = file.filename or "upload.bin"
        dest = self.resolve(directory, child=name)
        conflict = "已有同名文件或文件夹，请改名后再上传"
        if dest.exists():
            raise HTTPException(409, conflict)

        # Dot-prefixed staging files are inaccessible through the transfer API.
        written = 0
        pending = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=dest.parent, prefix=".pcr-", suffix=".part", delete=False
            ) as out:
                identity = os.fstat(out.fileno())
                pending = Path(out.name)
                while chunk := await file.read(1024 * 1024):
                    written += len(chunk)
                    if written > max_mb * 1024 * 1024:
                        raise HTTPException(413, f"超过上传大小上限 ({max_mb} MB)")
                    out.write(chunk)

            # The target directory or filename may have changed during an await.
            dest = self.resolve(directory, child=name)
            if not os.path.samestat(identity, _inspect(pending)):
                raise HTTPException(409, "上传临时文件已变更，请重新上传")
            try:
                if os.name == "nt":
                    # Windows rename fails if another upload won the same name.
                    pending.rename(dest)
                    pending = None
                else:
                    # POSIX rename would replace the target. Link only if absent.
                    os.link(pending, dest)
            except FileExistsError:
                raise HTTPException(409, conflict) from None
            return dest, written
        finally:
            if pending is not None:
                try:
                    if os.path.samestat(identity, pending.lstat()):
                        pending.unlink()
                except FileNotFoundError:
                    pass

    def key(self, path: Path) -> str:
        return "/" + "/".join(path.relative_to(self.root).parts)

    def entries(self, directory: Path):
        for item in directory.iterdir():
            try:
                _check_name(item.name)
                info = _inspect(item)
            except (OSError, RuntimeError, ValueError, HTTPException):
                continue
            yield item, info, stat.S_ISDIR(info.st_mode)
