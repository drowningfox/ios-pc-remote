"""Local pairing and revocable sessions for a single PC Remote installation."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import secrets
import sqlite3
import time

PAIR_SECONDS = 300
MAX_HOURS = 24


def state_directory(base: Path) -> Path:
    # Keep the database and TLS material out of the checkout and transfer folder.
    install = hashlib.sha256(os.path.normcase(str(base.resolve())).encode()).hexdigest()[:24]
    directory = Path.home() / ".pc-remote" / install
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def device_name(agent: str) -> str:
    for name in ("iPhone", "iPad", "Android", "Windows", "Macintosh", "Linux"):
        if name in agent:
            return name
    return "浏览器"


class Sessions:
    """Only token digests are stored. Public device IDs are not credentials."""

    def __init__(self, directory: Path, hours: int, clock=time.time):
        self.clock = clock
        self.lifetime = max(1, min(int(hours), MAX_HOURS)) * 3600
        self.db = sqlite3.connect(directory / "sessions.sqlite3")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS pairing (
                slot INTEGER PRIMARY KEY CHECK(slot = 1), digest BLOB NOT NULL, expires INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, digest BLOB UNIQUE NOT NULL, device TEXT NOT NULL,
                issued INTEGER NOT NULL, expires INTEGER NOT NULL
            );
        """)
        with self.db:
            now = int(self.clock())
            self.db.execute("DELETE FROM pairing WHERE expires <= ?", (now,))
            self.db.execute("UPDATE sessions SET expires = min(expires, issued + ?)", (self.lifetime,))
            self.db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))

    def issue_pair(self) -> str:
        """Called by the local launcher only. Refreshing invalidates any older QR."""
        code = secrets.token_urlsafe(32)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO pairing VALUES (1, ?, ?)",
                            (_digest(code), int(self.clock()) + PAIR_SECONDS))
        return code

    def create(self, agent: str, previous: str | None, *, pair: str | None = None) -> str | None:
        """A manual key must be verified by the caller when no pair is provided."""
        cookie = secrets.token_urlsafe(32)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            now = int(self.clock())
            if pair is not None:
                used = self.db.execute("DELETE FROM pairing WHERE digest = ? AND expires > ?",
                                       (_digest(pair), now))
                if used.rowcount != 1:
                    return None
            self.db.execute("DELETE FROM sessions WHERE expires <= ? OR digest = ?",
                            (now, _digest(previous or "")))
            self.db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?)",
                            (secrets.token_hex(12), _digest(cookie), device_name(agent),
                             now, now + self.lifetime))
        return cookie

    def valid(self, cookie: str | None) -> bool:
        if not cookie or len(cookie) != 43:
            return False
        return self.db.execute("SELECT 1 FROM sessions WHERE digest = ? AND expires > ?",
                               (_digest(cookie), int(self.clock()))).fetchone() is not None

    def devices(self, cookie: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT id, device, issued, expires, digest = ? FROM sessions "
            "WHERE expires > ? ORDER BY 5 DESC, issued DESC", (_digest(cookie), int(self.clock()))
        )
        return [{"id": sid, "device": name, "issued": issued, "expires": expires, "current": bool(current)}
                for sid, name, issued, expires, current in rows]

    def logout(self, cookie: str | None) -> None:
        with self.db:
            self.db.execute("DELETE FROM sessions WHERE digest = ?", (_digest(cookie or ""),))

    def revoke_other(self, sid: str, cookie: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM sessions WHERE id = ? AND digest != ?", (sid, _digest(cookie)))

    def revoke_all(self) -> None:
        with self.db:
            self.db.execute("DELETE FROM sessions")
            self.db.execute("DELETE FROM pairing")


def write_pairing_images(sessions: Sessions, links: dict[Path, str]) -> None:
    """All images in the batch share ONE redemption. No code on the command line."""
    from urllib.parse import urlsplit
    import qrcode

    for origin in links.values():
        url = urlsplit(origin)
        if (url.scheme != "https" or not url.hostname or url.username or url.password
                or url.path or url.query or url.fragment):
            raise ValueError("需要有效的 HTTPS 配对地址")
    code = sessions.issue_pair()
    for image, origin in links.items():
        qrcode.make(f"{origin}/#pair={code}").save(image)
    print("配对二维码 5 分钟内有效，只能使用一次。重新生成后旧码失效。")
