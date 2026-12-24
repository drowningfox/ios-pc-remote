"""Run from the project directory with python -m unittest discover -s tests."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from http.cookies import SimpleCookie
import json
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, Response
from test_transfer_folder import AppFixture
from access_control import PAIR_SECONDS, Sessions, write_pairing_images


class AccessTests(AppFixture):
    def setUp(self):
        super().setUp()
        self.now = 100000
        self.server.SESSIONS.clock = lambda: self.now
        self.key = self.server.TOKEN_FILE.read_text("utf-8").splitlines()[1]

    def request_for(self, cookie=None, scheme="https", host="localhost", origin=None):
        headers = [(b"host", host.encode()), (b"origin", (origin or "https://" + host).encode())]
        if cookie:
            headers.append((b"cookie", (self.server.SESSION_COOKIE + "=" + cookie).encode()))
        return Request({"type": "http", "scheme": scheme, "headers": headers,
                        "client": ("127.0.0.1", 10000), "server": ("127.0.0.1", 9520)})

    async def login(self, **kwargs):
        response = Response()
        await self.server.login(self.server.LoginBody(**kwargs), self.request_for(), response)
        cookie = SimpleCookie(response.headers["set-cookie"])[self.server.SESSION_COOKIE]
        self.assertTrue(cookie["secure"] and cookie["httponly"])
        self.assertEqual(cookie["samesite"].lower(), "lax")
        self.assertLessEqual(int(cookie["max-age"]), 86400)
        return cookie.value

    async def test_upgrade_rotates_once_and_disables_legacy_access(self):
        s = self.server
        old = "old-key"
        salt = "ab" * 16
        self.config.write_text(json.dumps({"token_salt": salt, "token_hash": s._hash_token(old, salt),
                                          "session_secret": "legacy", "session_ttl_hours": 720,
                                          "port": 9876}), encoding="utf-8")
        s.CONFIG = s.load_or_create_config()
        fresh = s.TOKEN_FILE.read_bytes()
        self.assertEqual(s.CONFIG["port"], 9876)
        self.assertEqual(s.CONFIG["session_ttl_hours"], 24)
        self.assertNotIn("session_secret", s.CONFIG)
        self.assertFalse(s.SESSIONS.valid("123.legacy.signature"))
        with self.assertRaises(HTTPException):
            await self.login(token=old)
        self.assertEqual(s.load_or_create_config(), s.CONFIG)
        self.assertTrue(s.TOKEN_FILE.read_bytes() == fresh)
        await self.login(token=fresh.decode().splitlines()[1])

    async def test_image_fragment_uses_no_permanent_credential(self):
        s = self.server
        with patch("qrcode.make") as make:
            write_pairing_images(s.SESSIONS, {self.app / "qr.png": "https://localhost:9443"})
        url = urlsplit(make.call_args.args[0])
        self.assertTrue(url.scheme == "https" and not url.query and url.fragment.startswith("pair="))
        self.assertNotIn(self.key, url.fragment)
        code = url.fragment.removeprefix("pair=")
        await self.login(pair=code)
        with self.assertRaises(HTTPException):
            await self.login(pair=code)
        self.assertFalse(any(code in f.read_text("utf-8") or self.key in f.read_text("utf-8")
                             for f in s.LOG_DIR.glob("*.log")))

    async def test_pair_expiry_and_refresh(self):
        store = self.server.SESSIONS
        old = store.issue_pair()
        new = store.issue_pair()
        with self.assertRaises(HTTPException):
            await self.login(pair=old)
        self.now += PAIR_SECONDS
        with self.assertRaises(HTTPException):
            await self.login(pair=new)
        with self.assertRaises(HTTPException):
            await self.login(pair=self.key)
        await self.login(token=self.key)

    async def test_concurrent_redemption_across_connections(self):
        s = self.server
        code = s.SESSIONS.issue_pair()

        def redeem():
            other = Sessions(s.STATE_DIR, 24, clock=lambda: self.now)
            try:
                return bool(other.create("test", None, pair=code))
            finally:
                other.db.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(lambda _: redeem(), range(2))), 1)

    async def test_logout_revocation_expiry_and_restart(self):
        s = self.server
        first = await self.login(token=self.key)
        second = await self.login(pair=s.SESSIONS.issue_pair())
        a, b = self.request_for(first), self.request_for(second)
        info = await s.list_sessions(a)
        self.assertNotIn(first, json.dumps(info))
        self.assertNotIn(second, json.dumps(info))
        current, other = info["devices"]
        self.assertTrue(current["current"])
        self.assertFalse(other["current"])
        await s.revoke_session(other["id"], a)
        with self.assertRaises(HTTPException):
            s.require_auth(b)
        self.assertTrue((await s.get_session(a))["authenticated"])
        await s.logout(a, Response())
        with self.assertRaises(HTTPException):
            s.require_auth(a)
        fresh = await self.login(token=self.key)
        new_process = Sessions(s.STATE_DIR, 24, clock=lambda: self.now)
        self.addCleanup(new_process.db.close)
        self.assertFalse(new_process.valid(first) or new_process.valid(second))
        self.assertTrue(new_process.valid(fresh))
        self.now += 86400
        self.assertFalse(s.SESSIONS.valid(fresh))

    async def test_cleartext_and_downgrade_denied(self):
        s = self.server
        request = self.request_for(scheme="http")
        next_handler = AsyncMock()
        response = await s.security_headers(request, next_handler)
        self.assertEqual(response.status_code, 403)
        next_handler.assert_not_called()
        self.assertFalse(s._same_origin_check(self.request_for(origin="http://localhost").headers))

    async def test_live_socket_revocation_and_idle_expiry(self):
        s = self.server
        for idle in (False, True):
            cookie = await self.login(token=self.key)
            request = self.request_for(cookie)
            ws = AsyncMock()
            ws.headers, ws.cookies = request.headers, request.cookies
            ws.scope, ws.client = {"scheme": "wss"}, request.client

            async def receive():
                if idle:
                    self.now += 86400
                    raise asyncio.TimeoutError
                await s.logout(request, Response())
                return '{"type":"ping"}'

            ws.receive_text.side_effect = receive
            await asyncio.wait_for(s.ws_endpoint(ws), timeout=3)
            ws.send_text.assert_not_called()
            ws.close.assert_awaited_once_with(code=1008)

    async def test_revocation_while_capturing_suppresses_frame(self):
        s = self.server
        cookie = await self.login(token=self.key)

        async def capture(*args):
            s.SESSIONS.logout(cookie)
            return b"test frame"

        with patch.object(s.win_control, "capture_monitor_jpeg", create=True), \
                patch.object(s.asyncio, "to_thread", capture), self.assertRaises(HTTPException) as err:
            await s.screenshot(self.request_for(cookie))
        self.assertEqual(err.exception.status_code, 401)

    async def test_local_revoke_all_invalidates_pending_pair(self):
        store = self.server.SESSIONS
        cookie = await self.login(token=self.key)
        code = store.issue_pair()
        store.revoke_all()
        self.assertFalse(store.valid(cookie))
        with self.assertRaises(HTTPException):
            await self.login(pair=code)

    async def test_verified_lan_certificate_matches_address(self):
        import ssl
        from local_tls import ensure_certificate

        directory = self.server.STATE_DIR
        cert, key = ensure_certificate(directory, "127.0.0.1")
        first = cert.read_bytes()
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_cert_chain(cert, key)
        client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        client.load_verify_locations(cadata=(directory / "PC-Remote-LAN.cer").read_bytes())

        async def accept(reader, writer):
            writer.close()

        endpoint = await asyncio.start_server(accept, "127.0.0.1", 0, ssl=server)
        async with endpoint:
            port = endpoint.sockets[0].getsockname()[1]
            _, writer = await asyncio.open_connection("127.0.0.1", port, ssl=client)
            self.assertIn(writer.get_extra_info("ssl_object").version(), ("TLSv1.2", "TLSv1.3"))
            writer.close()
            await writer.wait_closed()
        ensure_certificate(directory, "127.0.0.1")
        self.assertEqual(cert.read_bytes(), first)
        ensure_certificate(directory, "192.0.2.1")
        self.assertNotEqual(cert.read_bytes(), first)
