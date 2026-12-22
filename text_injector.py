import ctypes
import ctypes.wintypes as wt
import time
from contextlib import contextmanager
from typing import Iterator, List, Tuple

# Use private WinDLL instances so our argtypes never collide with pynput/pystray.
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# --- Win32 clipboard constants ---
CF_TEXT = 1
CF_UNICODETEXT = 13
CF_DIB = 8
CF_DIBV5 = 17
CF_HDROP = 15
GMEM_MOVEABLE = 0x0002

# Formats safe to snapshot/restore as raw HGLOBAL bytes.
# Excludes GDI handle formats (CF_BITMAP, CF_ENHMETAFILE, CF_PALETTE, etc.)
# and auto-synthesized formats (CF_OEMTEXT, CF_LOCALE).
_SAFE_STANDARD_FORMATS = (CF_UNICODETEXT, CF_TEXT, CF_DIB, CF_DIBV5, CF_HDROP)

# --- Win32 virtual key constants ---
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LMENU = 0xA4
VK_RMENU = 0xA5
VK_V = 0x56
VK_RETURN = 0x0D

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

# Configure full 64-bit-safe ctypes signatures once at import time.
user32.OpenClipboard.argtypes = [wt.HWND]
user32.OpenClipboard.restype = wt.BOOL
user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wt.BOOL
user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = wt.BOOL
user32.GetClipboardData.argtypes = [wt.UINT]
user32.GetClipboardData.restype = wt.HANDLE
user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
user32.SetClipboardData.restype = wt.HANDLE
user32.EnumClipboardFormats.argtypes = [wt.UINT]
user32.EnumClipboardFormats.restype = wt.UINT
user32.GetClipboardFormatNameW.argtypes = [wt.UINT, wt.LPWSTR, ctypes.c_int]
user32.GetClipboardFormatNameW.restype = ctypes.c_int
user32.IsClipboardFormatAvailable.argtypes = [wt.UINT]
user32.IsClipboardFormatAvailable.restype = wt.BOOL

user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wt.HWND
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short

kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wt.HGLOBAL
kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
kernel32.GlobalUnlock.restype = wt.BOOL
kernel32.GlobalFree.argtypes = [wt.HGLOBAL]
kernel32.GlobalFree.restype = wt.HGLOBAL
kernel32.GlobalSize.argtypes = [wt.HGLOBAL]
kernel32.GlobalSize.restype = ctypes.c_size_t

_TERMINAL_CLASSES = {
    "ConsoleWindowClass",
    "CASCADIA_HOSTING_WINDOW_CLASS",
    "VirtualConsoleClass",
    "mintty",
    "PuTTY",
}

_PRESERVED_REGISTERED_FORMATS = {
    "PNG",
    "image/png",
    "JFIF",
    "HTML Format",
    "Rich Text Format",
    "Preferred DropEffect",
}

# --- SendInput structs ---
ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wt.DWORD),
        ("wParamL", wt.WORD),
        ("wParamH", wt.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("ki", _KEYBDINPUT),
        ("mi", _MOUSEINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wt.DWORD),
        ("u", _INPUT_UNION),
    ]


user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
user32.SendInput.restype = wt.UINT


def _make_key_input(vk: int = 0, scan: int = 0, flags: int = 0) -> _INPUT:
    inp = _INPUT()
    inp.type = INPUT_KEYBOARD
    inp.u.ki = _KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def _send_inputs(inputs: List[_INPUT]) -> int:
    if not inputs:
        return 0
    arr = (_INPUT * len(inputs))(*inputs)
    return int(user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT)))


@contextmanager
def _open_clipboard(retries: int = 12, delay: float = 0.015) -> Iterator[bool]:
    opened = False
    for _ in range(retries):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(delay)
    try:
        yield opened
    finally:
        if opened:
            user32.CloseClipboard()


def _format_name(fmt: int) -> str:
    if fmt < 0xC000:
        return ""
    buf = ctypes.create_unicode_buffer(256)
    n = user32.GetClipboardFormatNameW(fmt, buf, 256)
    return buf.value if n > 0 else ""


def _should_snapshot_format(fmt: int) -> bool:
    if fmt in _SAFE_STANDARD_FORMATS:
        return True
    if fmt >= 0xC000:
        return _format_name(fmt) in _PRESERVED_REGISTERED_FORMATS
    return False


def _snapshot_clipboard() -> List[Tuple[int, bytes]]:
    """Capture all safe text, image, and file clipboard formats as raw bytes."""
    items: List[Tuple[int, bytes]] = []
    with _open_clipboard() as ok:
        if not ok:
            return items
        fmt = 0
        while True:
            fmt = user32.EnumClipboardFormats(fmt)
            if fmt == 0:
                break
            if not _should_snapshot_format(fmt):
                continue
            handle = user32.GetClipboardData(fmt)
            if not handle:
                continue
            size = kernel32.GlobalSize(handle)
            if not size:
                continue
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                continue
            try:
                raw = ctypes.string_at(ptr, size)
                items.append((fmt, raw))
            finally:
                kernel32.GlobalUnlock(handle)
    return items


def _alloc_global(data: bytes) -> int:
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not handle:
        return 0
    ptr = kernel32.GlobalLock(handle)
    if not ptr:
        kernel32.GlobalFree(handle)
        return 0
    try:
        ctypes.memmove(ptr, data, len(data))
    finally:
        kernel32.GlobalUnlock(handle)
    return handle


def _restore_clipboard(items: List[Tuple[int, bytes]]) -> bool:
    with _open_clipboard() as ok:
        if not ok:
            return False
        user32.EmptyClipboard()
        for fmt, raw in items:
            if not raw:
                continue
            handle = _alloc_global(raw)
            if not handle:
                continue
            if not user32.SetClipboardData(fmt, handle):
                kernel32.GlobalFree(handle)
    return True


def _set_clipboard_text(text: str) -> bool:
    data = (text + "\0").encode("utf-16-le")
    with _open_clipboard() as ok:
        if not ok:
            return False
        user32.EmptyClipboard()
        handle = _alloc_global(data)
        if not handle:
            return False
        if not user32.SetClipboardData(CF_UNICODETEXT, handle):
            kernel32.GlobalFree(handle)
            return False
    return True


def _wait_modifiers_released(timeout: float = 0.35) -> None:
    """Wait briefly for user to lift hotkey modifiers so Ctrl+V stays Ctrl+V."""
    mod_vks = (
        VK_LCONTROL, VK_RCONTROL,
        VK_LMENU, VK_RMENU,
        VK_LSHIFT, VK_RSHIFT,
        VK_LWIN, VK_RWIN,
    )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in mod_vks):
            return
        time.sleep(0.01)

    # Ensure no stuck virtual modifier key modifies the synthetic paste.
    ups = [
        _make_key_input(vk=vk, flags=KEYEVENTF_KEYUP)
        for vk in mod_vks
        if user32.GetAsyncKeyState(vk) & 0x8000
    ]
    if ups:
        _send_inputs(ups)
        time.sleep(0.015)


def _send_ctrl_v() -> None:
    _send_inputs([
        _make_key_input(vk=VK_CONTROL),
        _make_key_input(vk=VK_V),
        _make_key_input(vk=VK_V, flags=KEYEVENTF_KEYUP),
        _make_key_input(vk=VK_CONTROL, flags=KEYEVENTF_KEYUP),
    ])


def _send_unicode_text(text: str) -> bool:
    """Type Unicode text directly via SendInput without touching the clipboard."""
    events: List[_INPUT] = []
    for ch in text:
        if ch == "\r":
            continue
        if ch == "\n":
            events.append(_make_key_input(vk=VK_RETURN))
            events.append(_make_key_input(vk=VK_RETURN, flags=KEYEVENTF_KEYUP))
            continue
        # Encode to UTF-16LE code units so surrogate pairs (emojis, etc.) work cleanly.
        units = ch.encode("utf-16-le")
        for i in range(0, len(units), 2):
            code = int.from_bytes(units[i:i + 2], "little")
            events.append(_make_key_input(scan=code, flags=KEYEVENTF_UNICODE))
            events.append(_make_key_input(scan=code, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))

    if not events:
        return True
    # Send in chunks so very long dictations don't exceed OS event queue limits.
    chunk_size = 128
    sent_total = 0
    for i in range(0, len(events), chunk_size):
        chunk = events[i:i + chunk_size]
        sent = _send_inputs(chunk)
        if sent == 0:
            return False
        sent_total += sent
        if i + chunk_size < len(events):
            time.sleep(0.005)
    return sent_total == len(events)


def get_foreground_hwnd() -> int:
    try:
        return int(user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def get_foreground_class(hwnd: int = 0) -> str:
    try:
        h = hwnd or get_foreground_hwnd()
        if not h:
            return ""
        buf = ctypes.create_unicode_buffer(256)
        n = user32.GetClassNameW(h, buf, 256)
        return buf.value if n > 0 else ""
    except Exception:
        return ""


def get_foreground_title(hwnd: int = 0) -> str:
    try:
        h = hwnd or get_foreground_hwnd()
        if not h:
            return ""
        length = user32.GetWindowTextLengthW(h)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        n = user32.GetWindowTextW(h, buf, length + 1)
        return buf.value if n > 0 else ""
    except Exception:
        return ""


def is_terminal_window(hwnd: int = 0, title: str = "") -> bool:
    cls = get_foreground_class(hwnd)
    if cls in _TERMINAL_CLASSES:
        return True
    t = (title or get_foreground_title(hwnd)).lower()
    return any(tok in t for tok in ("windows powershell", "command prompt", "cmd.exe", "opencode", "windows terminal"))


def get_selected_text() -> str:
    """Read currently selected text safely via UI Automation only.

    NEVER sends Ctrl+C and NEVER touches the clipboard, so pasted images,
    terminal/OpenCode prompts, and clipboard contents are never disturbed.
    """
    hwnd = get_foreground_hwnd()
    if not hwnd or is_terminal_window(hwnd):
        return ""
    try:
        from pywinauto import Desktop

        win = Desktop(backend="uia").window(handle=hwnd)
        # Try focused control first, then window root if it supports TextPattern.
        try:
            focused = win.wrapper_object().descendants(control_type="Edit")
        except Exception:
            focused = []
        candidates = focused[:1] if focused else []
        for ctrl in candidates:
            try:
                if hasattr(ctrl, "iface_text") and ctrl.iface_text:
                    sel = ctrl.iface_text.GetSelection()
                    if sel and sel.Length > 0:
                        return sel.GetElement(0).GetText(500) or ""
            except Exception:
                continue
        try:
            wrap = win.wrapper_object()
            if hasattr(wrap, "iface_text") and wrap.iface_text:
                sel = wrap.iface_text.GetSelection()
                if sel and sel.Length > 0:
                    return sel.GetElement(0).GetText(500) or ""
        except Exception:
            pass
    except Exception:
        return ""
    return ""


def inject_clipboard(text: str, restore_delay: float = 0.25) -> None:
    """Insert text at the cursor via Ctrl+V while preserving the full clipboard.

    Snapshots all safe clipboard formats (text, DIB/PNG images, dropped files,
    HTML/RTF) before pasting and restores them afterward. Never sends Esc or Ctrl+C.
    """
    if not text:
        return
    _wait_modifiers_released()
    snapshot = _snapshot_clipboard()
    pasted = False
    try:
        if not _set_clipboard_text(text):
            raise RuntimeError("Could not access clipboard for paste")
        time.sleep(0.03)
        _send_ctrl_v()
        pasted = True
    finally:
        if pasted:
            time.sleep(restore_delay)
        if snapshot:
            _restore_clipboard(snapshot)
        elif pasted:
            # Clear our temporary dictation text only if clipboard was originally empty.
            with _open_clipboard() as ok:
                if ok:
                    user32.EmptyClipboard()


def inject_direct(text: str) -> None:
    """Insert text directly using Win32 SendInput Unicode (no clipboard touched)."""
    if not text:
        return
    _wait_modifiers_released()
    if not _send_unicode_text(text):
        inject_clipboard(text)


def inject(text: str, method: str = "clipboard") -> None:
    if not text:
        return
    if method == "direct":
        inject_direct(text)
    else:
        inject_clipboard(text)
