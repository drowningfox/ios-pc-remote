"""Windows native input, Core Audio, screen capture, clipboard, and power controls."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import io
import os
import subprocess
import threading
import time
from typing import Any

# Enable per-monitor DPI awareness so mouse coordinates match mss capture pixels
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("u", _INPUT_UNION),
    ]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
user32.SetCursorPos.restype = wintypes.BOOL
user32.OpenClipboard.argtypes = (wintypes.HWND,)
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.argtypes = ()
user32.CloseClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.argtypes = ()
user32.EmptyClipboard.restype = wintypes.BOOL
user32.GetClipboardData.argtypes = (wintypes.UINT,)
user32.GetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = (wintypes.UINT, wintypes.HANDLE)
user32.SetClipboardData.restype = wintypes.HANDLE
user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
user32.MapVirtualKeyW.restype = wintypes.UINT

kernel32.GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalLock.argtypes = (wintypes.HGLOBAL,)
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = (wintypes.HGLOBAL,)
kernel32.GlobalUnlock.restype = wintypes.BOOL
kernel32.GlobalFree.argtypes = (wintypes.HGLOBAL,)
kernel32.GlobalFree.restype = wintypes.HGLOBAL

VK_MAP: dict[str, tuple[int, bool]] = {
    "backspace": (0x08, False),
    "tab": (0x09, False),
    "enter": (0x0D, False),
    "shift": (0x10, False),
    "ctrl": (0x11, False),
    "alt": (0x12, False),
    "pause": (0x13, False),
    "capslock": (0x14, False),
    "esc": (0x1B, False),
    "space": (0x20, False),
    "pageup": (0x21, True),
    "pagedown": (0x22, True),
    "end": (0x23, True),
    "home": (0x24, True),
    "left": (0x25, True),
    "up": (0x26, True),
    "right": (0x27, True),
    "down": (0x28, True),
    "printscreen": (0x2C, True),
    "insert": (0x2D, True),
    "delete": (0x2E, True),
    "win": (0x5B, True),
    "volume_mute": (0xAD, False),
    "volume_down": (0xAE, False),
    "volume_up": (0xAF, False),
    "media_next": (0xB0, True),
    "media_prev": (0xB1, True),
    "media_stop": (0xB2, True),
    "media_play_pause": (0xB3, True),
    "f1": (0x70, False),
    "f2": (0x71, False),
    "f3": (0x72, False),
    "f4": (0x73, False),
    "f5": (0x74, False),
    "f6": (0x75, False),
    "f7": (0x76, False),
    "f8": (0x77, False),
    "f9": (0x78, False),
    "f10": (0x79, False),
    "f11": (0x7A, False),
    "f12": (0x7B, False),
}
for _c in "abcdefghijklmnopqrstuvwxyz0123456789":
    VK_MAP[_c] = (ord(_c.upper()), False)

VK_MAP.update({
    "-": (0xBD, False),
    "=": (0xBB, False),
    "[": (0xDB, False),
    "]": (0xDD, False),
    ";": (0xBA, False),
    "'": (0xDE, False),
    ",": (0xBC, False),
    ".": (0xBE, False),
    "/": (0xBF, False),
    "\\": (0xDC, False),
    "`": (0xC0, False),
})

_clipboard_lock = threading.Lock()


def _send_inputs(inputs: list[INPUT]) -> None:
    if not inputs:
        return
    arr = (INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def _key_event(vk: int, extended: bool = False, up: bool = False) -> INPUT:
    flags = 0
    if extended:
        flags |= KEYEVENTF_EXTENDEDKEY
    if up:
        flags |= KEYEVENTF_KEYUP
    scan = user32.MapVirtualKeyW(vk, 0)
    return INPUT(
        type=INPUT_KEYBOARD,
        ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0),
    )


def tap_key(name: str, count: int = 1) -> bool:
    key = name.strip().lower()
    if key not in VK_MAP:
        return False
    vk, ext = VK_MAP[key]
    count = max(1, min(int(count), 10))
    seq: list[INPUT] = []
    for _ in range(count):
        seq.append(_key_event(vk, ext, False))
        seq.append(_key_event(vk, ext, True))
    _send_inputs(seq)
    return True


def press_hotkey(keys: list[str]) -> bool:
    parsed: list[tuple[int, bool]] = []
    for k in keys:
        kn = k.strip().lower()
        if kn not in VK_MAP:
            return False
        parsed.append(VK_MAP[kn])
    if not parsed:
        return False
    seq = [_key_event(vk, ext, False) for vk, ext in parsed]
    seq.extend(_key_event(vk, ext, True) for vk, ext in reversed(parsed))
    _send_inputs(seq)
    return True


def mouse_move(dx: float, dy: float) -> None:
    ix = int(round(dx))
    iy = int(round(dy))
    if ix == 0 and iy == 0:
        return
    _send_inputs([INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=ix, dy=iy, mouseData=0, dwFlags=MOUSEEVENTF_MOVE, time=0, dwExtraInfo=0))])


def mouse_button(button: str = "left", action: str = "click") -> None:
    btn = button.lower()
    act = action.lower()
    down_flag, up_flag = {
        "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
        "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    }.get(btn, (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP))

    seq: list[INPUT] = []
    if act == "down":
        seq.append(INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dwFlags=down_flag)))
    elif act == "up":
        seq.append(INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dwFlags=up_flag)))
    elif act == "double":
        seq.extend([
            INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dwFlags=down_flag)),
            INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dwFlags=up_flag)),
            INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dwFlags=down_flag)),
            INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dwFlags=up_flag)),
        ])
    else:
        seq.extend([
            INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dwFlags=down_flag)),
            INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dwFlags=up_flag)),
        ])
    _send_inputs(seq)


def mouse_scroll(dy: float = 0, dx: float = 0) -> None:
    seq: list[INPUT] = []
    iy = int(round(dy))
    ix = int(round(dx))
    if iy != 0:
        seq.append(INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(mouseData=ctypes.c_uint32(iy).value, dwFlags=MOUSEEVENTF_WHEEL)))
    if ix != 0:
        seq.append(INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(mouseData=ctypes.c_uint32(ix).value, dwFlags=MOUSEEVENTF_HWHEEL)))
    _send_inputs(seq)


def _get_clipboard_text() -> str | None:
    if not user32.OpenClipboard(None):
        return None
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _set_clipboard_text(text: str) -> bool:
    data = (text + "\x00").encode("utf-16-le")
    for _ in range(5):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        return False
    try:
        user32.EmptyClipboard()
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not hmem:
            return False
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            kernel32.GlobalFree(hmem)
            return False
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(hmem)
        if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
            kernel32.GlobalFree(hmem)
            return False
        return True
    finally:
        user32.CloseClipboard()


def type_unicode_text(text: str, press_enter: bool = False, preserve_clipboard: bool = True) -> bool:
    """Send arbitrary Unicode / Chinese / Emoji text safely via clipboard + Ctrl+V."""
    if not text:
        return False
    with _clipboard_lock:
        old_text = _get_clipboard_text() if preserve_clipboard else None
        if not _set_clipboard_text(text):
            return False
        time.sleep(0.02)
        press_hotkey(["ctrl", "v"])
        if press_enter:
            time.sleep(0.03)
            tap_key("enter")
        if preserve_clipboard and old_text is not None:
            def _restore(prev: str) -> None:
                time.sleep(0.25)
                with _clipboard_lock:
                    _set_clipboard_text(prev)
            threading.Thread(target=_restore, args=(old_text,), daemon=True).start()
        return True


def _unicode_events(ch: str) -> list[INPUT]:
    if ch == "\n" or ch == "\r":
        vk, ext = VK_MAP["enter"]
        return [_key_event(vk, ext, False), _key_event(vk, ext, True)]
    if ch == "\t":
        vk, ext = VK_MAP["tab"]
        return [_key_event(vk, ext, False), _key_event(vk, ext, True)]
    raw = ch.encode("utf-16-le")
    events: list[INPUT] = []
    for i in range(0, len(raw), 2):
        unit = raw[i] | (raw[i + 1] << 8)
        events.append(
            INPUT(
                type=INPUT_KEYBOARD,
                ki=KEYBDINPUT(wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0),
            )
        )
        events.append(
            INPUT(
                type=INPUT_KEYBOARD,
                ki=KEYBDINPUT(wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0),
            )
        )
    return events


def type_unicode_direct(text: str = "", backspaces: int = 0, enter: bool = False) -> bool:
    """Inject backspaces and Unicode characters directly via SendInput without touching clipboard."""
    bs = max(0, min(int(backspaces), 64))
    clean = text.replace("\r\n", "\n")[:512] if text else ""
    if bs == 0 and not clean and not enter:
        return False
    seq: list[INPUT] = []
    if bs > 0:
        vk_bs, ext_bs = VK_MAP["backspace"]
        for _ in range(bs):
            seq.append(_key_event(vk_bs, ext_bs, False))
            seq.append(_key_event(vk_bs, ext_bs, True))
    for ch in clean:
        seq.extend(_unicode_events(ch))
    if enter:
        vk_ret, ext_ret = VK_MAP["enter"]
        seq.append(_key_event(vk_ret, ext_ret, False))
        seq.append(_key_event(vk_ret, ext_ret, True))
    chunk_size = 64
    for start in range(0, len(seq), chunk_size):
        _send_inputs(seq[start : start + chunk_size])
        if start + chunk_size < len(seq):
            time.sleep(0.005)
    return True


def _with_com(fn):
    import comtypes

    comtypes.CoInitialize()
    try:
        return fn()
    finally:
        try:
            comtypes.CoUninitialize()
        except Exception:
            pass


def _get_endpoint_volume():
    from ctypes import POINTER, cast
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

    devices = AudioUtilities.GetSpeakers()
    if hasattr(devices, "EndpointVolume"):
        return devices.EndpointVolume
    interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(interface, POINTER(IAudioEndpointVolume))


def get_audio_state() -> dict[str, Any]:
    def _run() -> dict[str, Any]:
        from pycaw.pycaw import AudioUtilities

        vol = _get_endpoint_volume()
        master_level = int(round(vol.GetMasterVolumeLevelScalar() * 100))
        master_mute = bool(vol.GetMute())

        apps: list[dict[str, Any]] = []
        seen_pids: set[int] = set()
        for session in AudioUtilities.GetAllSessions():
            proc = session.Process
            if proc is None:
                continue
            pid = proc.pid
            if pid in seen_pids:
                continue
            seen_pids.add(pid)
            try:
                sv = session.SimpleAudioVolume
                apps.append({
                    "pid": pid,
                    "name": proc.name(),
                    "volume": int(round(sv.GetMasterVolume() * 100)),
                    "muted": bool(sv.GetMute()),
                })
            except Exception:
                continue
        apps.sort(key=lambda x: x["name"].lower())
        return {"volume": master_level, "muted": master_mute, "apps": apps}

    try:
        return _with_com(_run)
    except Exception as exc:
        return {"volume": 0, "muted": False, "apps": [], "error": str(exc)}


def set_master_volume(level: int) -> dict[str, Any]:
    clamped = max(0, min(100, int(level)))

    def _run() -> dict[str, Any]:
        vol = _get_endpoint_volume()
        vol.SetMasterVolumeLevelScalar(clamped / 100.0, None)
        return {"volume": clamped, "muted": bool(vol.GetMute())}

    return _with_com(_run)


def set_master_mute(muted: bool | None = None) -> dict[str, Any]:
    def _run() -> dict[str, Any]:
        vol = _get_endpoint_volume()
        new_val = (not bool(vol.GetMute())) if muted is None else bool(muted)
        vol.SetMute(int(new_val), None)
        return {"volume": int(round(vol.GetMasterVolumeLevelScalar() * 100)), "muted": new_val}

    return _with_com(_run)


def set_app_volume(pid: int, level: int | None = None, muted: bool | None = None) -> bool:
    def _run() -> bool:
        from pycaw.pycaw import AudioUtilities

        ok = False
        for session in AudioUtilities.GetAllSessions():
            proc = session.Process
            if proc is None or proc.pid != pid:
                continue
            sv = session.SimpleAudioVolume
            if level is not None:
                sv.SetMasterVolume(max(0, min(100, int(level))) / 100.0, None)
            if muted is not None:
                sv.SetMute(int(bool(muted)), None)
            ok = True
        return ok

    return _with_com(_run)


def list_monitors() -> list[dict[str, Any]]:
    import mss

    with mss.mss() as sct:
        out: list[dict[str, Any]] = []
        for idx, m in enumerate(sct.monitors):
            if idx == 0:
                continue
            out.append({
                "index": idx,
                "left": m["left"],
                "top": m["top"],
                "width": m["width"],
                "height": m["height"],
                "label": f"显示器 {idx} ({m['width']}×{m['height']})",
            })
        if not out and sct.monitors:
            m = sct.monitors[0]
            out.append({
                "index": 0,
                "left": m["left"],
                "top": m["top"],
                "width": m["width"],
                "height": m["height"],
                "label": f"主屏幕 ({m['width']}×{m['height']})",
            })
        return out


def capture_monitor_jpeg(monitor_index: int = 1, max_width: int = 1080, quality: int = 58) -> bytes:
    import mss
    from PIL import Image

    max_width = max(320, min(1920, int(max_width)))
    quality = max(25, min(90, int(quality)))
    with mss.mss() as sct:
        if monitor_index < 0 or monitor_index >= len(sct.monitors):
            monitor_index = 1 if len(sct.monitors) > 1 else 0
        shot = sct.grab(sct.monitors[monitor_index])
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        if img.width > max_width:
            ratio = max_width / float(img.width)
            img = img.resize((max_width, max(1, int(img.height * ratio))), Image.Resampling.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue()


def click_screen_normalized(monitor_index: int, nx: float, ny: float, button: str = "left", action: str = "click") -> bool:
    import mss

    nx = max(0.0, min(1.0, float(nx)))
    ny = max(0.0, min(1.0, float(ny)))
    with mss.mss() as sct:
        if monitor_index < 0 or monitor_index >= len(sct.monitors):
            monitor_index = 1 if len(sct.monitors) > 1 else 0
        mon = sct.monitors[monitor_index]
        abs_x = int(mon["left"] + nx * (mon["width"] - 1))
        abs_y = int(mon["top"] + ny * (mon["height"] - 1))
    user32.SetCursorPos(abs_x, abs_y)
    time.sleep(0.01)
    if action != "move":
        mouse_button(button=button, action=action)
    return True


def execute_power_action(action: str) -> tuple[bool, str]:
    act = action.lower()
    if act == "lock":
        ok = bool(user32.LockWorkStation())
        return ok, "已锁屏" if ok else "锁屏失败"
    if act == "monitor_off":
        user32.SendMessageW(0xFFFF, 0x0112, 0xF170, 2)
        return True, "已发送关闭显示器指令"
    if act == "sleep":
        powrprof = ctypes.WinDLL("powrprof", use_last_error=True)
        threading.Thread(target=lambda: (time.sleep(0.6), powrprof.SetSuspendState(0, 0, 0)), daemon=True).start()
        return True, "电脑将在 1 秒后进入睡眠"
    if act == "restart":
        res = subprocess.run(["shutdown", "/r", "/t", "10", "/c", "PC Remote LAN 发起重启"], capture_output=True)
        return res.returncode == 0, "将在 10 秒后重启（可点取消）"
    if act == "shutdown":
        res = subprocess.run(["shutdown", "/s", "/t", "10", "/c", "PC Remote LAN 发起关机"], capture_output=True)
        return res.returncode == 0, "将在 10 秒后关机（可点取消）"
    if act == "abort_shutdown":
        res = subprocess.run(["shutdown", "/a"], capture_output=True)
        return res.returncode == 0, "已取消关机/重启" if res.returncode == 0 else "当前没有待执行的关机任务"
    return False, f"不支持的电源指令: {action}"


def launch_whitelisted(target: str) -> tuple[bool, str]:
    """Launch a whitelisted executable from config.json."""
    try:
        if target.lower() in ("taskmgr", "taskmgr.exe"):
            subprocess.Popen(["taskmgr.exe"])
            return True, "已打开任务管理器"
        if target.lower() in ("explorer", "explorer.exe"):
            subprocess.Popen(["explorer.exe"])
            return True, "已打开文件资源管理器"
        if os.path.exists(target):
            os.startfile(target)  # noqa: S606 - whitelisted config entries only
            return True, "已启动"
        return False, "路径不存在"
    except Exception as exc:
        return False, str(exc)
