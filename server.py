"""PC Remote LAN: lightweight FastAPI + WebSocket remote control server for Windows over local Wi-Fi."""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime
import hashlib
import hmac
import json
import mimetypes
import os
from pathlib import Path
import secrets
import socket
import sys
import time
import tempfile
from typing import Any
from urllib.parse import quote, urlparse

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response as RawResponse
from fastapi.staticfiles import StaticFiles
import psutil
from pydantic import BaseModel

import win_control
from access_control import MAX_HOURS, Sessions, state_directory, write_pairing_images
from transfer_folder import TransferFolder

BASE_DIR = Path(__file__).resolve().parent
TRANSFER = TransferFolder(BASE_DIR, "PCRemote-LAN-Transfer")
CONFIG_PATH = BASE_DIR / "config.json"
TOKEN_FILE = BASE_DIR / "access-token.txt"
STATIC_DIR = BASE_DIR / "static"
LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
AUDIT_LOG = LOG_DIR / "actions.log"

SESSION_COOKIE = "__Secure-pc_remote_session"
MAX_LOGIN_FAILS = 5
LOCKOUT_SECONDS = 900

_fail_tracker: dict[str, list[float]] = {}
_last_net = psutil.net_io_counters()
_last_net_time = time.monotonic()


def _hash_token(token: str, salt_hex: str) -> str:
    dk = hashlib.pbkdf2_hmac("sha256", token.encode("utf-8"), bytes.fromhex(salt_hex), 120_000)
    return dk.hex()


def _detect_quick_apps() -> list[dict[str, str]]:
    home = Path.home()
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    appdata = os.environ.get("APPDATA", str(home / "AppData" / "Roaming"))
    candidates = [
        {"id": "explorer", "label": "文件管理器", "target": "explorer.exe"},
        {"id": "taskmgr", "label": "任务管理器", "target": "taskmgr.exe"},
        {"id": "chrome", "label": "Chrome", "target": os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe")},
        {"id": "edge", "label": "Edge", "target": os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe")},
        {"id": "spotify", "label": "Spotify", "target": os.path.join(appdata, "Spotify", "Spotify.exe")},
        {"id": "steam", "label": "Steam", "target": os.path.join(pf86, "Steam", "steam.exe")},
        {"id": "wechat", "label": "微信", "target": os.path.join(pf, "Tencent", "WeChat", "WeChat.exe")},
        {"id": "potplayer", "label": "PotPlayer", "target": os.path.join(pf, "DAUM", "PotPlayer", "PotPlayerMini64.exe")},
        {"id": "vlc", "label": "VLC", "target": os.path.join(pf, "VideoLAN", "VLC", "vlc.exe")},
    ]
    return [
        c for c in candidates
        if c["target"].endswith(("explorer.exe", "taskmgr.exe")) or os.path.exists(c["target"])
    ]


def _write_local(path: Path, content: str) -> None:
    # Use the ignored log directory on the same volume while replacing credentials.
    with tempfile.NamedTemporaryFile("w", dir=LOG_DIR, encoding="utf-8", delete=False) as f:
        temp = Path(f.name)
        f.write(content)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def load_or_create_config() -> dict[str, Any]:
    if CONFIG_PATH.exists():
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    else:
        cfg = {
            "host": "0.0.0.0",
            "port": 9520,
            "max_upload_mb": 200,
            "protected_processes": [
                "system", "system idle process", "registry", "smss.exe", "csrss.exe",
                "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "svchost.exe",
                "dwm.exe", "fontdrvhost.exe", "sihost.exe", "explorer.exe", "msmpeng.exe",
            ],
            "quick_apps": _detect_quick_apps(),
        }
    cfg["allowed_file_roots"] = [str(TRANSFER.root)]
    cfg["session_ttl_hours"] = max(1, min(MAX_HOURS, int(cfg.get("session_ttl_hours", MAX_HOURS))))
    # Legacy QR codes contained the permanent key. Retire it exactly once.
    if cfg.get("auth_version") != 2:
        if __name__ == "__main__" and len(sys.argv) > 1:
            raise SystemExit("旧版服务尚未升级，请先停止旧服务，再重新启动新版。")
        plain_token = secrets.token_urlsafe(32)
        cfg["token_salt"] = secrets.token_hex(16)
        cfg["token_hash"] = _hash_token(plain_token, cfg["token_salt"])
        cfg.pop("session_secret", None)
        cfg["auth_version"] = 2
        _write_local(TOKEN_FILE, "PC Remote 手动登录密钥，请勿分享或拼入网址。\n"
                     f"{plain_token}\n\n仅在自己的 HTTPS 登录页输入。\n")
        _write_local(CONFIG_PATH, json.dumps(cfg, ensure_ascii=False, indent=2))
    return cfg


CONFIG = load_or_create_config()
STATE_DIR = state_directory(BASE_DIR)
SESSIONS = Sessions(STATE_DIR, CONFIG["session_ttl_hours"])


def audit(action: str, detail: str, ip: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | {ip} | {action} | {detail}\n"
    try:
        with AUDIT_LOG.open("a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception:
        pass


def _is_locked_out(ip: str) -> int:
    now = time.time()
    recent = [t for t in _fail_tracker.get(ip, []) if now - t < LOCKOUT_SECONDS]
    _fail_tracker[ip] = recent
    if len(recent) >= MAX_LOGIN_FAILS:
        return int(LOCKOUT_SECONDS - (now - recent[0]))
    return 0


def _record_fail(ip: str) -> None:
    _fail_tracker.setdefault(ip, []).append(time.time())


def _clear_fail(ip: str) -> None:
    _fail_tracker.pop(ip, None)


def verify_token(candidate: str) -> bool:
    if not candidate or len(candidate) > 200:
        return False
    calc = _hash_token(candidate.strip(), CONFIG["token_salt"])
    return hmac.compare_digest(calc, CONFIG["token_hash"])


def _secure(conn: Request | WebSocket) -> bool:
    return conn.scope["scheme"] in {"https", "wss"}


def _same_origin_check(headers) -> bool:
    origin = headers.get("origin")
    if not origin:
        return True
    host = headers.get("host", "")
    return bool(host) and origin.lower() == "https://" + host.lower()


def require_auth(request: Request) -> str:
    if not SESSIONS.valid(request.cookies.get(SESSION_COOKIE)):
        raise HTTPException(status_code=401, detail="未登录或会话已过期")
    return request.client.host if request.client else "unknown"


def collect_metrics() -> dict[str, Any]:
    global _last_net, _last_net_time
    now = time.monotonic()
    dt = max(0.2, now - _last_net_time)
    cur_net = psutil.net_io_counters()
    up_bps = max(0.0, (cur_net.bytes_sent - _last_net.bytes_sent) / dt)
    down_bps = max(0.0, (cur_net.bytes_recv - _last_net.bytes_recv) / dt)
    _last_net = cur_net
    _last_net_time = now

    vm = psutil.virtual_memory()
    disks: list[dict[str, Any]] = []
    for part in psutil.disk_partitions(all=False):
        if "cdrom" in part.opts.lower() or not part.fstype:
            continue
        try:
            du = psutil.disk_usage(part.mountpoint)
            disks.append({
                "mount": part.mountpoint,
                "percent": round(du.percent, 1),
                "free_gb": round(du.free / (1024 ** 3), 1),
                "total_gb": round(du.total / (1024 ** 3), 1),
            })
        except Exception:
            continue
    return {
        "hostname": socket.gethostname(),
        "cpu_percent": round(psutil.cpu_percent(interval=None), 1),
        "ram_percent": round(vm.percent, 1),
        "ram_used_gb": round(vm.used / (1024 ** 3), 1),
        "ram_total_gb": round(vm.total / (1024 ** 3), 1),
        "net_up_kbps": round(up_bps / 1024, 1),
        "net_down_kbps": round(down_bps / 1024, 1),
        "uptime_hours": round((time.time() - psutil.boot_time()) / 3600, 1),
        "disks": disks,
    }


def list_processes(search: str = "", sort_by: str = "mem", limit: int = 60) -> list[dict[str, Any]]:
    protected = {p.lower() for p in CONFIG.get("protected_processes", [])}
    my_pid = os.getpid()
    q = search.strip().lower()
    rows: list[dict[str, Any]] = []
    for p in psutil.process_iter(["pid", "name", "memory_info", "cpu_percent"]):
        try:
            info = p.info
            name = info["name"] or ""
            if q and q not in name.lower() and q not in str(info["pid"]):
                continue
            mem_mb = round((info["memory_info"].rss if info["memory_info"] else 0) / (1024 ** 2), 1)
            cpu = round(info["cpu_percent"] or 0.0, 1)
            is_prot = name.lower() in protected or info["pid"] in (0, 4, my_pid)
            rows.append({
                "pid": info["pid"],
                "name": name,
                "mem_mb": mem_mb,
                "cpu": cpu,
                "protected": is_prot,
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    if sort_by == "cpu":
        rows.sort(key=lambda r: (r["cpu"], r["mem_mb"]), reverse=True)
    elif sort_by == "name":
        rows.sort(key=lambda r: r["name"].lower())
    else:
        rows.sort(key=lambda r: (r["mem_mb"], r["cpu"]), reverse=True)
    return rows[: max(10, min(200, limit))]


app = FastAPI(title="PC Remote LAN", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    if not _secure(request):
        return JSONResponse({"detail": "仅支持 HTTPS 连接"}, status_code=403)
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; "
        "script-src 'self'; connect-src 'self' wss:; base-uri 'none'; frame-ancestors 'none'"
    )
    if request.url.path == "/" or request.url.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


class LoginBody(BaseModel):
    token: str = ""
    pair: str = ""


class VolumeBody(BaseModel):
    level: int


class MuteBody(BaseModel):
    muted: bool | None = None


class AppVolumeBody(BaseModel):
    level: int | None = None
    muted: bool | None = None


class PowerBody(BaseModel):
    action: str


class LaunchBody(BaseModel):
    id: str


class MkdirBody(BaseModel):
    parent: str
    name: str


class ActionBody(BaseModel):
    type: str
    key: str | None = None
    keys: list[str] | None = None
    text: str | None = None
    backspaces: int = 0
    enter: bool = False
    preserve_clipboard: bool = True
    count: int = 1


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/manifest.json")
async def manifest():
    return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
async def sw():
    return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")


@app.get("/api/session")
async def get_session(request: Request):
    authed = SESSIONS.valid(request.cookies.get(SESSION_COOKIE))
    return {"authenticated": authed, "hostname": socket.gethostname() if authed else ""}


@app.post("/api/login")
async def login(body: LoginBody, request: Request, response: Response):
    if not _same_origin_check(request.headers):
        raise HTTPException(status_code=403, detail="非法的请求来源")
    ip = request.client.host if request.client else "unknown"
    lock_rem = _is_locked_out(ip)
    if lock_rem > 0:
        audit("LOGIN_LOCKED", f"remaining={lock_rem}s", ip)
        raise HTTPException(status_code=429, detail=f"失败次数过多，请 {lock_rem} 秒后重试")
    previous = request.cookies.get(SESSION_COOKIE)
    agent = request.headers.get("user-agent", "")
    cookie = None
    if body.pair and not body.token and len(body.pair) == 43:
        cookie = SESSIONS.create(agent, previous, pair=body.pair)
    elif body.token and not body.pair and verify_token(body.token):
        cookie = SESSIONS.create(agent, previous)
    if cookie is None:
        _record_fail(ip)
        audit("LOGIN_FAIL", "invalid credential", ip)
        message = "二维码已失效，请在电脑端重新生成" if body.pair else "手动登录密钥错误"
        raise HTTPException(status_code=401, detail=message)
    _clear_fail(ip)
    response.set_cookie(
        key=SESSION_COOKIE, value=cookie, max_age=SESSIONS.lifetime, path="/",
        httponly=True, samesite="lax", secure=True,
    )
    audit("LOGIN_OK", "session issued", ip)
    return {"ok": True, "hostname": socket.gethostname()}


@app.post("/api/logout")
async def logout(request: Request, response: Response):
    if not _same_origin_check(request.headers):
        raise HTTPException(403, "非法的请求来源")
    SESSIONS.logout(request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True)
    return {"ok": True}


@app.get("/api/sessions")
async def list_sessions(request: Request):
    require_auth(request)
    return {"devices": SESSIONS.devices(request.cookies[SESSION_COOKIE])}


@app.post("/api/sessions/{sid}/revoke")
async def revoke_session(sid: str, request: Request):
    require_auth(request)
    if not _same_origin_check(request.headers):
        raise HTTPException(403, "非法的请求来源")
    SESSIONS.revoke_other(sid, request.cookies[SESSION_COOKIE])
    return {"ok": True}


@app.get("/api/status")
async def status(request: Request):
    require_auth(request)
    return {
        "metrics": collect_metrics(),
        "audio": await asyncio.to_thread(win_control.get_audio_state),
        "quick_apps": [{"id": a["id"], "label": a["label"]} for a in CONFIG.get("quick_apps", [])],
        "monitors": await asyncio.to_thread(win_control.list_monitors),
    }


@app.get("/api/audio")
async def audio_state(request: Request):
    require_auth(request)
    return await asyncio.to_thread(win_control.get_audio_state)


@app.post("/api/audio/master")
async def audio_master(body: VolumeBody, request: Request):
    require_auth(request)
    return await asyncio.to_thread(win_control.set_master_volume, body.level)


@app.post("/api/audio/mute")
async def audio_mute(body: MuteBody, request: Request):
    require_auth(request)
    return await asyncio.to_thread(win_control.set_master_mute, body.muted)


@app.post("/api/audio/app/{pid}")
async def audio_app(pid: int, body: AppVolumeBody, request: Request):
    require_auth(request)
    ok = await asyncio.to_thread(win_control.set_app_volume, pid, body.level, body.muted)
    if not ok:
        raise HTTPException(status_code=404, detail="未找到对应音频会话")
    return {"ok": True}


@app.post("/api/action")
async def api_action(body: ActionBody, request: Request):
    require_auth(request)
    t = body.type
    if t == "key" and body.key:
        ok = await asyncio.to_thread(win_control.tap_key, body.key, body.count)
        return {"ok": ok}
    if t == "hotkey" and body.keys:
        ok = await asyncio.to_thread(win_control.press_hotkey, body.keys)
        return {"ok": ok}
    if t == "text" and body.text is not None:
        ok = await asyncio.to_thread(win_control.type_unicode_text, body.text, body.enter, body.preserve_clipboard)
        return {"ok": ok}
    if t == "live_edit":
        ok = await asyncio.to_thread(win_control.type_unicode_direct, body.text or "", body.backspaces, body.enter)
        return {"ok": ok}
    raise HTTPException(status_code=400, detail="未知操作")


@app.get("/api/processes")
async def get_processes(request: Request, search: str = "", sort: str = "mem", limit: int = 60):
    require_auth(request)
    return {"metrics": collect_metrics(), "processes": list_processes(search=search, sort_by=sort, limit=limit)}


@app.post("/api/processes/{pid}/kill")
async def kill_process(pid: int, request: Request):
    ip = require_auth(request)
    if not _same_origin_check(request.headers):
        raise HTTPException(status_code=403, detail="非法的请求来源")
    protected = {p.lower() for p in CONFIG.get("protected_processes", [])}
    if pid in (0, 4, os.getpid()):
        raise HTTPException(status_code=403, detail="受保护的系统或自身进程禁止结束")
    try:
        proc = psutil.Process(pid)
        pname = proc.name()
        if pname.lower() in protected:
            raise HTTPException(status_code=403, detail=f"受保护的系统进程 {pname} 禁止结束")
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except psutil.TimeoutExpired:
            proc.kill()
        audit("KILL_PROC", f"pid={pid} name={pname}", ip)
        return {"ok": True, "name": pname}
    except psutil.NoSuchProcess:
        raise HTTPException(status_code=404, detail="进程已退出")
    except psutil.AccessDenied:
        raise HTTPException(status_code=403, detail="权限不足，无法结束该进程")


@app.get("/api/monitors")
async def monitors(request: Request):
    require_auth(request)
    return {"monitors": await asyncio.to_thread(win_control.list_monitors)}


@app.get("/api/screenshot")
async def screenshot(request: Request, monitor: int = 1, width: int = 1080, quality: int = 58):
    require_auth(request)
    data = await asyncio.to_thread(win_control.capture_monitor_jpeg, monitor, width, quality)
    require_auth(request)
    return RawResponse(content=data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/api/power")
async def power(body: PowerBody, request: Request):
    ip = require_auth(request)
    if not _same_origin_check(request.headers):
        raise HTTPException(status_code=403, detail="非法的请求来源")
    ok, msg = await asyncio.to_thread(win_control.execute_power_action, body.action)
    audit("POWER", f"action={body.action} ok={ok}", ip)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


@app.post("/api/launch")
async def launch(body: LaunchBody, request: Request):
    ip = require_auth(request)
    if not _same_origin_check(request.headers):
        raise HTTPException(status_code=403, detail="非法的请求来源")
    match = next((a for a in CONFIG.get("quick_apps", []) if a["id"] == body.id), None)
    if not match:
        raise HTTPException(status_code=404, detail="未配置该快捷程序")
    ok, msg = await asyncio.to_thread(win_control.launch_whitelisted, match["target"])
    audit("LAUNCH", f"id={body.id} ok={ok}", ip)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


@app.get("/api/files/roots")
async def file_roots(request: Request):
    require_auth(request)
    root = TRANSFER.resolve("/")
    return {"roots": [{"label": root.name, "path": "/"}]}


@app.get("/api/files")
async def list_files(request: Request, path: str = Query(...)):
    require_auth(request)
    target = TRANSFER.resolve(path)
    if not target.is_dir():
        raise HTTPException(status_code=404, detail="目录不存在")
    entries: list[dict[str, Any]] = []
    try:
        for item, st, is_dir in TRANSFER.entries(target):
            entries.append({
                "name": item.name,
                "path": TRANSFER.key(item),
                "is_dir": is_dir,
                "size": 0 if is_dir else st.st_size,
                "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
            })
    except OSError:
        raise HTTPException(status_code=403, detail="无权读取此目录") from None
    entries.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
    return {
        "path": TRANSFER.key(target),
        "parent": "" if target == TRANSFER.root else TRANSFER.key(target.parent),
        "entries": entries[:500],
    }


@app.get("/api/files/download")
async def download_file(request: Request, path: str = Query(...)):
    ip = require_auth(request)
    target = TRANSFER.resolve(path)
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    audit("FILE_DL", str(target), ip)
    mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return FileResponse(
        path=target,
        media_type=mime,
        filename=target.name,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(target.name)}"},
    )


@app.post("/api/files/upload")
async def upload_file(request: Request, directory: str = Form(...), file: UploadFile = File(...)):
    ip = require_auth(request)
    if not _same_origin_check(request.headers):
        raise HTTPException(status_code=403, detail="非法的请求来源")
    try:
        dest, written = await TRANSFER.save_upload(
            directory, file, int(CONFIG.get("max_upload_mb", 200))
        )
    finally:
        await file.close()
    audit("FILE_UP", f"{dest} ({written} bytes)", ip)
    return {"ok": True, "name": dest.name, "size": written}


@app.post("/api/files/mkdir")
async def mkdir_api(body: MkdirBody, request: Request):
    ip = require_auth(request)
    if not _same_origin_check(request.headers):
        raise HTTPException(status_code=403, detail="非法的请求来源")
    new_dir = TRANSFER.resolve(body.parent, child=body.name.strip())
    new_dir.mkdir(parents=False, exist_ok=True)
    audit("FILE_MKDIR", str(new_dir), ip)
    return {"ok": True, "path": TRANSFER.key(new_dir)}


@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket):
    if not _secure(websocket) or not _same_origin_check(websocket.headers):
        await websocket.close(code=1008)
        return
    cookie = websocket.cookies.get(SESSION_COOKIE)
    if not SESSIONS.valid(cookie):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    ip = websocket.client.host if websocket.client else "unknown"
    try:
        while SESSIONS.valid(cookie):
            try:
                raw = await asyncio.wait_for(websocket.receive_text(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            if not SESSIONS.valid(cookie):
                break
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            mtype = msg.get("type")
            if mtype == "ping":
                await websocket.send_text(json.dumps({"type": "pong", "ts": msg.get("ts")}))
            elif mtype == "move":
                win_control.mouse_move(float(msg.get("dx", 0)), float(msg.get("dy", 0)))
            elif mtype == "click":
                win_control.mouse_button(str(msg.get("button", "left")), str(msg.get("action", "click")))
            elif mtype == "scroll":
                win_control.mouse_scroll(float(msg.get("dy", 0)), float(msg.get("dx", 0)))
            elif mtype == "screen_click":
                await asyncio.to_thread(
                    win_control.click_screen_normalized,
                    int(msg.get("monitor", 1)),
                    float(msg.get("x", 0)),
                    float(msg.get("y", 0)),
                    str(msg.get("button", "left")),
                    str(msg.get("action", "click")),
                )
            elif mtype == "key":
                win_control.tap_key(str(msg.get("key", "")), int(msg.get("count", 1)))
            elif mtype == "hotkey":
                keys = msg.get("keys")
                if isinstance(keys, list):
                    win_control.press_hotkey([str(k) for k in keys])
            elif mtype == "text":
                await asyncio.to_thread(
                    win_control.type_unicode_text,
                    str(msg.get("text", "")),
                    bool(msg.get("enter", False)),
                    bool(msg.get("preserve_clipboard", True)),
                )
            elif mtype == "live_edit":
                win_control.type_unicode_direct(
                    str(msg.get("text", "")),
                    int(msg.get("backspaces", 0)),
                    bool(msg.get("enter", False)),
                )
            elif mtype == "master_vol":
                res = await asyncio.to_thread(win_control.set_master_volume, int(msg.get("level", 50)))
                if not SESSIONS.valid(cookie):
                    break
                await websocket.send_text(json.dumps({"type": "audio", "data": res}))
            elif mtype == "master_mute":
                val = msg.get("muted")
                res = await asyncio.to_thread(win_control.set_master_mute, None if val is None else bool(val))
                if not SESSIONS.valid(cookie):
                    break
                await websocket.send_text(json.dumps({"type": "audio", "data": res}))
            elif mtype == "screenshot":
                data = await asyncio.to_thread(
                    win_control.capture_monitor_jpeg,
                    int(msg.get("monitor", 1)),
                    int(msg.get("width", 960)),
                    int(msg.get("quality", 50)),
                )
                if not SESSIONS.valid(cookie):
                    break
                b64 = base64.b64encode(data).decode("ascii")
                await websocket.send_text(json.dumps({"type": "frame", "data": b64}))
            elif mtype == "metrics":
                await websocket.send_text(json.dumps({"type": "metrics", "data": collect_metrics()}))
        await websocket.close(code=1008)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        audit("WS_ERR", str(exc), ip)


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def main() -> None:
    import uvicorn

    if sys.stdout is None or sys.stderr is None:
        log_fh = (LOG_DIR / "server.log").open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_fh
        if sys.stderr is None:
            sys.stderr = log_fh

    from local_tls import ensure_certificate, lan_address

    psutil.cpu_percent(interval=None)
    host = str(CONFIG.get("host", "0.0.0.0"))
    address = lan_address(host)
    # Login tasks may start before Wi-Fi. Do not issue a loopback-only certificate.
    for _ in range(30):
        if host != "0.0.0.0" or address != "127.0.0.1":
            break
        time.sleep(2)
        address = lan_address(host)
    if host == "0.0.0.0" and address == "127.0.0.1":
        raise SystemExit("未找到局域网地址，请连接网络后重新启动。")
    cert, key = ensure_certificate(STATE_DIR, address)
    uvicorn.run(
        app,
        host=host, ssl_certfile=str(cert), ssl_keyfile=str(key), proxy_headers=False,
        port=int(CONFIG.get("port", 9520)),
        log_level="warning",
        use_colors=False,
        ws_ping_interval=20,
        ws_ping_timeout=20,
    )


if __name__ == "__main__":
    if sys.argv[1:] == ["--pair"]:
        from local_tls import pairing_origin

        origin = pairing_origin(STATE_DIR, str(CONFIG.get("host", "0.0.0.0")), int(CONFIG["port"]))
        print("手机访问地址", origin)
        write_pairing_images(SESSIONS, {BASE_DIR / "login-qr.png": origin})
    elif sys.argv[1:] == ["--revoke-all"]:
        SESSIONS.revoke_all()
        print("所有设备已退出，未使用的二维码已作废。")
    elif len(sys.argv) == 1:
        main()
    else:
        raise SystemExit("不支持的启动参数")
