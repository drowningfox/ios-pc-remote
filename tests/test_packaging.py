"""Regression tests for reproducible installs and private runtime files."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PackagingTests(unittest.TestCase):
    def test_requirements_pin_versions_and_wheel_hashes(self):
        text = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        entries = [line.strip() for line in text.replace("\\\n", " ").splitlines()
                   if line.strip() and not line.startswith("#")]
        self.assertIn("--require-hashes", entries)
        self.assertIn("--only-binary :all:", entries)
        packages = set()
        for entry in entries:
            if entry.startswith("--"):
                continue
            self.assertRegex(entry, r"^[\w.-]+(?:\[standard\])?==[\d.]+(?: +--hash=sha256:[a-f0-9]{64})+$")
            name = re.split(r"[\[=]", entry)[0]
            self.assertNotIn(name, packages)
            packages.add(name)
        self.assertTrue({"fastapi", "uvicorn", "python-multipart", "starlette", "pydantic",
                         "pycaw", "comtypes", "psutil", "pillow", "mss", "qrcode"} <= packages)
        self.assertEqual("cryptography" in packages, (ROOT / "local_tls.py").is_file())

    @unittest.skipUnless(shutil.which("git"), "Requires Git")
    def test_git_filters_private_files_but_keeps_project_assets(self):
        private = {
            ".env.local", ".venv/Scripts/python.exe", "config.json", "config.json.bak",
            "access-token.txt", "login-qr.png", "login-lan-qr.png", "login-remote-qr.png",
            "cf-zone-id.txt", "cf-dns-token.txt", "cloudflared-config.yml",
            "cloudflared-config.yaml", "current-tunnel-url.txt", ".cloudflared/config.yml",
            "12345678-1234-1234-1234-123456789abc.json", "certs/account.json",
            "backup/server.key", "backup/key.pem", "server.crt", "PC-Remote-LAN.cer",
            "client.pfx", "client.p12", "logs/runtime.txt", "PROJECT_PROGRESS.md",
            ".pc-remote/state/data", "pc-remote/server.py", "sessions.sqlite3", "sessions.sqlite3-wal",
            "sessions.sqlite3-shm", "sessions.sqlite3-journal", "sub/.pcr-file.part",
        }
        keep = {"server.py", "requirements.txt", "README.md", "scripts/ensure-dependencies.ps1",
                "static/manifest.json", "static/icon-192.png", "static/icon-512.png", "notes.txt"}
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copyfile(ROOT / ".gitignore", Path(tmp) / ".gitignore")
            subprocess.run(["git", "init", "--quiet"], cwd=tmp, env=env, check=True)
            result = subprocess.run(
                ["git", "-c", "core.excludesFile=" + os.devnull, "check-ignore", "--no-index", "--stdin", "-z"],
                input=("\0".join(sorted(private | keep)) + "\0").encode(), cwd=tmp, env=env,
                capture_output=True, check=True,
            )
            self.assertEqual(set(result.stdout.decode().rstrip("\0").split("\0")), private)
