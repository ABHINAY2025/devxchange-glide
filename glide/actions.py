"""Runs the computer toolset's member actions on the real mouse and keyboard."""

import ctypes
import math
import re
import threading
import time

from pynput.keyboard import Controller as KeyboardController, Key, KeyCode
from pynput.mouse import Button, Controller as MouseController

from .screen import Screen, get_cursor_pos


# --- real mouse movement ------------------------------------------------------
# pynput moves the cursor with SetCursorPos, which teleports it without producing input events.
# Pointer-based apps (Windows 11 Paint, browsers' canvas, many drawing tools) then never see the
# drag: shapes don't draw and sliders don't move. SendInput produces genuine mouse-move input.

class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("_pad", ctypes.c_byte * 32)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("u", _INPUTUNION)]


_MOVE, _ABSOLUTE, _VIRTUALDESK = 0x0001, 0x8000, 0x4000
_user32 = ctypes.windll.user32


def send_mouse_move(x, y):
    """Move the cursor to physical screen pixel (x, y) with a real input event."""
    vx, vy = _user32.GetSystemMetrics(76), _user32.GetSystemMetrics(77)   # virtual screen origin
    vw, vh = _user32.GetSystemMetrics(78), _user32.GetSystemMetrics(79)   # virtual screen size
    nx = int(round((x - vx) * 65535 / max(1, vw - 1)))
    ny = int(round((y - vy) * 65535 / max(1, vh - 1)))
    inp = _INPUT(type=0)
    inp.u.mi = _MOUSEINPUT(nx, ny, 0, _MOVE | _ABSOLUTE | _VIRTUALDESK, 0, 0)
    _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


# --- clipboard (for pasting long text instantly) --------------------------------
_k32 = ctypes.windll.kernel32
_user32.OpenClipboard.argtypes = [ctypes.c_void_p]
_user32.GetClipboardData.restype = ctypes.c_void_p
_user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
_user32.SetClipboardData.restype = ctypes.c_void_p
_k32.GlobalAlloc.restype = ctypes.c_void_p
_k32.GlobalLock.argtypes = [ctypes.c_void_p]
_k32.GlobalLock.restype = ctypes.c_void_p
_k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
_k32.GlobalFree.argtypes = [ctypes.c_void_p]
CF_UNICODETEXT = 13


def _open_clipboard():
    for _ in range(20):  # another app may hold it for a moment
        if _user32.OpenClipboard(None):
            return True
        time.sleep(0.02)
    return False


def get_clipboard_text():
    if not _open_clipboard():
        return None
    try:
        h = _user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        ptr = _k32.GlobalLock(h)
        try:
            return ctypes.wstring_at(ptr)
        finally:
            _k32.GlobalUnlock(h)
    finally:
        _user32.CloseClipboard()


_k32.GlobalSize.argtypes = [ctypes.c_void_p]
_k32.GlobalSize.restype = ctypes.c_size_t
# Formats held as GDI handles rather than memory; Windows re-creates them from the DIB/text formats.
_GDI_FORMATS = {2, 3, 9, 14}  # CF_BITMAP, CF_METAFILEPICT, CF_PALETTE, CF_ENHMETAFILE


def snapshot_clipboard():
    """Copy every memory-based format on the clipboard (text, HTML, images, files...)."""
    if not _open_clipboard():
        return None
    saved = []
    try:
        fmt = 0
        while True:
            fmt = _user32.EnumClipboardFormats(fmt)
            if not fmt:
                break
            if fmt in _GDI_FORMATS:
                continue
            h = _user32.GetClipboardData(fmt)
            if not h:
                continue
            size = _k32.GlobalSize(h)
            ptr = _k32.GlobalLock(h)
            if not ptr:
                continue
            try:
                saved.append((fmt, ctypes.string_at(ptr, size)))
            finally:
                _k32.GlobalUnlock(h)
    finally:
        _user32.CloseClipboard()
    return saved


def restore_clipboard(saved):
    if saved is None or not _open_clipboard():
        return
    try:
        _user32.EmptyClipboard()
        for fmt, data in saved:
            h = _k32.GlobalAlloc(0x0002, max(1, len(data)))
            ptr = _k32.GlobalLock(h)
            ctypes.memmove(ptr, data, len(data))
            _k32.GlobalUnlock(h)
            if not _user32.SetClipboardData(fmt, h):
                _k32.GlobalFree(h)
    finally:
        _user32.CloseClipboard()


def set_clipboard_text(text):
    data = ctypes.create_unicode_buffer(text)
    size = ctypes.sizeof(data)
    if not _open_clipboard():
        raise OSError("the clipboard is busy")
    try:
        _user32.EmptyClipboard()
        h = _k32.GlobalAlloc(0x0002, size)  # GMEM_MOVEABLE
        ptr = _k32.GlobalLock(h)
        ctypes.memmove(ptr, data, size)
        _k32.GlobalUnlock(h)
        if not _user32.SetClipboardData(CF_UNICODETEXT, h):
            _k32.GlobalFree(h)
            raise OSError("couldn't set the clipboard")
    finally:
        _user32.CloseClipboard()


PASTE_OVER = 60  # characters


class StopRequested(Exception):
    """Raised inside an action when the user stops the agent."""


_NAMED = {
    "return": Key.enter, "enter": Key.enter, "kp_enter": Key.enter,
    "tab": Key.tab, "escape": Key.esc, "esc": Key.esc,
    "backspace": Key.backspace, "delete": Key.delete, "del": Key.delete, "insert": Key.insert,
    "space": Key.space,
    "up": Key.up, "down": Key.down, "left": Key.left, "right": Key.right,
    "home": Key.home, "end": Key.end,
    "page_up": Key.page_up, "pageup": Key.page_up, "prior": Key.page_up,
    "page_down": Key.page_down, "pagedown": Key.page_down, "next": Key.page_down,
    "ctrl": Key.ctrl, "control": Key.ctrl, "control_l": Key.ctrl_l, "control_r": Key.ctrl_r,
    "alt": Key.alt, "alt_l": Key.alt_l, "alt_r": Key.alt_r,
    "shift": Key.shift, "shift_l": Key.shift_l, "shift_r": Key.shift_r,
    "super": Key.cmd, "super_l": Key.cmd, "super_r": Key.cmd_r, "win": Key.cmd, "windows": Key.cmd,
    "cmd": Key.cmd, "meta": Key.cmd,
    "caps_lock": Key.caps_lock, "num_lock": Key.num_lock, "scroll_lock": Key.scroll_lock,
    "print": Key.print_screen, "print_screen": Key.print_screen, "menu": Key.menu, "pause": Key.pause,
    "minus": "-", "plus": "+", "equal": "=", "comma": ",", "period": ".", "slash": "/",
    "backslash": "\\", "semicolon": ";", "apostrophe": "'", "grave": "`",
    "bracketleft": "[", "bracketright": "]",
}
for _i in range(1, 21):
    _NAMED[f"f{_i}"] = getattr(Key, f"f{_i}")
_MODIFIERS = {Key.ctrl, Key.ctrl_l, Key.ctrl_r, Key.alt, Key.alt_l, Key.alt_r,
              Key.shift, Key.shift_l, Key.shift_r, Key.cmd, Key.cmd_r}


def parse_combo(text: str):
    """'ctrl+shift+t' -> [Key.ctrl, Key.shift, KeyCode('t')]. A trailing '+' is the plus key."""
    parts = [p for p in re.split(r"\+(?=.)", text.strip()) if p != ""]
    if not parts:
        raise ValueError(f"empty key: {text!r}")
    keys = []
    has_mod = False
    for p in parts:
        k = _NAMED.get(p.lower())
        if k is None:
            if len(p) != 1:
                raise ValueError(f"unknown key name: {p!r}")
            k = p
        if isinstance(k, str):
            k = KeyCode.from_char(k.lower() if has_mod else k)
        if k in _MODIFIERS:
            has_mod = True
        keys.append(k)
    return keys


class Executor:
    def __init__(self, screen: Screen, on_cursor=None, glide_ms: int = 180):
        self.screen = screen
        self.mouse = MouseController()
        self._button_down = False
        self.kb = KeyboardController()
        self.on_cursor = on_cursor or (lambda x, y, label: None)
        self.glide_ms = glide_ms
        self.should_stop = lambda: False
        self.frame_fn = screen.frame_block  # replaced by the agent with a "settled frame" source
        self.acting = False                 # True while we are moving the mouse ourselves
        self.expected = None                # where we last left the cursor (physical px)
        self._last_action = 0.0
        self._lock = threading.Lock()

    # --- helpers -------------------------------------------------------------
    def _check(self):
        if self.should_stop():
            raise StopRequested()

    def _sleep(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            self._check()
            time.sleep(min(0.05, max(0.0, end - time.time())))

    def _glide(self, px, py, label="", dragging=False):
        """Move the cursor smoothly to (px, py) with real input events. While a button is held,
        move evenly and a little slower, so drawing apps get a continuous stroke."""
        self.on_cursor(px, py, label)
        sx, sy = get_cursor_pos()
        dist = math.hypot(px - sx, py - sy)
        if dragging:
            steps = max(6, min(60, int(dist / 8)))
        else:
            steps = 1 if dist < 4 else max(1, int(self.glide_ms / 12))
        for i in range(1, steps + 1):
            t = i / steps
            e = t if dragging else 1 - (1 - t) ** 3  # ease-out for travel, linear for strokes
            send_mouse_move(round(sx + (px - sx) * e), round(sy + (py - sy) * e))
            if steps > 1:
                time.sleep(0.008 if dragging else 0.012)
        if get_cursor_pos() != (px, py):
            send_mouse_move(px, py)

    def _target(self, inp, key="coordinate", label=""):
        c = inp.get(key)
        if c is None:
            return
        px, py = self.screen.to_screen(c[0], c[1])
        self._glide(px, py, label)

    def _with_modifiers(self, text, fn):
        mods = parse_combo(text) if text else []
        for m in mods:
            self.kb.press(m)
        try:
            fn()
        finally:
            for m in reversed(mods):
                self.kb.release(m)

    def _type(self, text: str):
        """Short text is typed key by key; long text (code, paragraphs, whole files) is pasted,
        which is instant. The user's clipboard is put back afterwards."""
        if len(text) > PASTE_OVER:
            try:
                self._paste(text)
                return
            except OSError:
                pass  # clipboard unavailable: fall back to typing
        for n, ch in enumerate(text):
            if n % 40 == 0:
                self._check()
            if ch == "\n":
                self.kb.press(Key.enter)
                self.kb.release(Key.enter)
            elif ch == "\t":
                self.kb.press(Key.tab)
                self.kb.release(Key.tab)
            else:
                self.kb.type(ch)
            time.sleep(0.012)  # faster than this, some apps (Windows 11 Notepad) drop keys

    def _paste(self, text):
        self._check()
        saved = snapshot_clipboard()  # everything the user had copied, in every format
        set_clipboard_text(text.replace("\r\n", "\n").replace("\n", "\r\n"))
        with self.kb.pressed(Key.ctrl):
            self.kb.press("v")
            self.kb.release("v")
        time.sleep(0.4)  # let the app read the clipboard before it's restored
        restore_clipboard(saved)

    # --- entry point ---------------------------------------------------------
    def run(self, name: str, inp: dict):
        """Run one member action. Returns tool_result content (str, or list with an image block)."""
        self._check()
        with self._lock:
            self.acting = True
            try:
                return self._run(name, inp or {})
            finally:
                self.expected = get_cursor_pos()
                self._last_action = time.time()
                self.acting = False

    def _run(self, name, inp):
        s = self.screen
        if name == "screenshot":
            return [self.frame_fn()]

        if name == "zoom":
            return [s.zoom_block(inp["region"])]

        if name in ("left_click", "right_click", "middle_click", "double_click", "triple_click"):
            button = {"right_click": Button.right, "middle_click": Button.middle}.get(name, Button.left)
            count = {"double_click": 2, "triple_click": 3}.get(name, 1)
            self._target(inp, label=name.replace("_", " "))
            self._with_modifiers(inp.get("text"), lambda: self.mouse.click(button, count))
            return "OK"

        if name == "left_click_drag":
            sx, sy = s.to_screen(*inp["start_coordinate"])
            ex, ey = s.to_screen(*inp["coordinate"])

            def drag():
                self._glide(sx, sy, "drag")
                self.mouse.press(Button.left)
                self._button_down = True
                time.sleep(0.06)
                try:
                    self._glide(ex, ey, "drag", dragging=True)
                    time.sleep(0.06)
                finally:
                    self.mouse.release(Button.left)
                    self._button_down = False
            self._with_modifiers(inp.get("text"), drag)
            return "OK"

        if name == "mouse_move":
            c = inp.get("coordinate")
            if c is not None:
                px, py = s.to_screen(c[0], c[1])
                self._glide(px, py, "move", dragging=self._button_down)
            return "OK"

        if name == "left_mouse_down":
            self.mouse.press(Button.left)
            self._button_down = True
            time.sleep(0.04)
            return "OK"

        if name == "left_mouse_up":
            time.sleep(0.04)
            self.mouse.release(Button.left)
            self._button_down = False
            return "OK"

        if name == "cursor_position":
            x, y = s.to_shot(*get_cursor_pos())
            return f"X={x}, Y={y}"

        if name == "scroll":
            amount = int(inp.get("scroll_amount", 3))
            direction = inp.get("scroll_direction", "down")
            dx, dy = {"up": (0, amount), "down": (0, -amount),
                      "left": (-amount, 0), "right": (amount, 0)}[direction]
            self._target(inp, label="scroll")
            self._with_modifiers(inp.get("text"), lambda: self.mouse.scroll(dx, dy))
            return "OK"

        if name == "type":
            self._type(inp["text"])
            return "OK"

        if name == "key":
            keys = parse_combo(inp["text"])
            for _ in range(max(1, min(int(inp.get("repeat", 1)), 100))):
                self._check()
                for k in keys:
                    self.kb.press(k)
                for k in reversed(keys):
                    self.kb.release(k)
                time.sleep(0.03)
            return "OK"

        if name == "hold_key":
            keys = parse_combo(inp["text"])
            for k in keys:
                self.kb.press(k)
            try:
                self._sleep(min(float(inp.get("duration", 1)), 300))
            finally:
                for k in reversed(keys):
                    self.kb.release(k)
            return "OK"

        if name == "wait":
            self._sleep(min(float(inp.get("duration", 1)), 300))
            return "OK"

        raise ValueError(f"unsupported computer action: {name}")
