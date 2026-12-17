"""Low-level keyboard hook: hold Space to talk, double-tap Esc to stop.

A quick Space tap still types a normal space: Space is held back until we know whether it's a tap
(re-sent as a real space) or a hold (push-to-talk). Our own synthetic key events are ignored.
"""

import ctypes
import logging
import queue
import threading
import time

from pynput import keyboard

log = logging.getLogger("glide.keys")
user32 = ctypes.windll.user32

VK_SPACE = 0x20
VK_ESCAPE = 0x1B
VK_RETURN = 0x0D
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105
LLKHF_EXTENDED = 0x01
LLKHF_INJECTED = 0x10
KEYEVENTF_EXTENDEDKEY = 0x1
KEYEVENTF_KEYUP = 0x2
_MOD_VKS = (0x11, 0x12, 0x5B, 0x5C)  # ctrl, alt, left win, right win


def _modifier_down():
    return any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in _MOD_VKS)


class KeyHook:
    def __init__(self, hold_ms, on_hold, on_release, on_esc, on_double_esc,
                 enabled=lambda: True, swallow_esc=lambda: False, on_enter=lambda: None,
                 swallow_enter=lambda: False):
        """on_hold: Space is being held (start listening); on_release: hold ended (send it).
        swallow_esc(): when true, Esc goes to Glide only and not to the app in front."""
        self.hold_s = hold_ms / 1000.0
        self.cb = dict(hold=on_hold, release=on_release, esc=on_esc, double_esc=on_double_esc, enter=on_enter)
        self.swallow_enter = swallow_enter  # when true (a draft is waiting for approval), Enter approves it
        self.enabled = enabled
        self.swallow_esc = swallow_esc
        self.state = "idle"          # idle | pending | recording
        self._lock = threading.Lock()
        self._timer = None
        self._last_esc = 0.0
        self._inject_q = queue.Queue()
        self._calls = queue.Queue()
        threading.Thread(target=self._inject_worker, daemon=True).start()
        threading.Thread(target=self._call_worker, daemon=True).start()
        self.listener = keyboard.Listener(win32_event_filter=self._filter)

    def start(self):
        self.listener.start()

    def stop(self):
        self.listener.stop()

    # Callbacks run off the hook thread: Windows drops slow keyboard hooks.
    def _fire(self, name):
        self._calls.put(name)

    def _call_worker(self):
        while True:
            name = self._calls.get()
            try:
                self.cb[name]()
            except Exception:
                log.exception("key callback %s failed", name)

    def _inject_worker(self):
        while True:
            for vk, up, ext in self._inject_q.get():
                flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if ext else 0)
                user32.keybd_event(vk, user32.MapVirtualKeyW(vk, 0), flags, 0)

    def _promote(self):
        with self._lock:
            if self.state != "pending":
                return
            self.state = "recording"
        self._fire("hold")

    def _filter(self, msg, data):
        if data.flags & LLKHF_INJECTED:
            return True
        try:
            suppress = self._handle(msg, data)
        except Exception:
            log.exception("key filter failed")
            return True
        if suppress:
            self.listener.suppress_event()  # raises; the key never reaches other apps
        return True

    def _handle(self, msg, data):
        down = msg in (WM_KEYDOWN, WM_SYSKEYDOWN)
        vk = data.vkCode

        if vk == VK_RETURN and down and self.swallow_enter():
            self._fire("enter")
            return True

        if vk == VK_ESCAPE and down:
            now = time.time()
            if now - self._last_esc < 0.5:
                self._fire("double_esc")
                self._last_esc = 0.0
            else:
                self._last_esc = now
                self._fire("esc")
            return bool(self.swallow_esc())

        with self._lock:
            state = self.state
            if vk == VK_SPACE:
                if down:
                    if state == "idle":
                        if not self.enabled() or _modifier_down():
                            return False
                        self.state = "pending"
                        self._timer = threading.Timer(self.hold_s, self._promote)
                        self._timer.start()
                    return True  # the first press, and auto-repeats while held
                # Space released
                if state == "pending":
                    self.state = "idle"
                    self._timer.cancel()
                    self._inject_q.put([(VK_SPACE, False, False), (VK_SPACE, True, False)])
                    return True
                if state == "recording":
                    self.state = "idle"
                    self._fire("release")
                    return True
                return False

            if down and state == "pending":
                # Typing fast: the next key came before Space was released. It was a normal space.
                self.state = "idle"
                self._timer.cancel()
                ext = bool(data.flags & LLKHF_EXTENDED)
                self._inject_q.put([(VK_SPACE, False, False), (VK_SPACE, True, False), (vk, False, ext)])
                return True
        return False
