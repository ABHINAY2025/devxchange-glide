"""Instant app launching and window switching, so the agent doesn't have to type into Start."""

import ctypes
import ctypes.wintypes as wt
import difflib
import json
import logging
import os
import re
import subprocess
import threading
import time

log = logging.getLogger("glide.apps")
user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

# Never launched directly: scripts and installers could run anything.
BLOCKED_EXT = {".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".msi", ".msp",
               ".scr", ".reg", ".hta", ".com", ".pif", ".cpl", ".inf"}
# .exe files only from these folders (installed programs), not from Downloads etc.
EXE_ROOTS = [os.environ.get(k, "") for k in ("ProgramFiles", "ProgramFiles(x86)", "SystemRoot")] + \
            [os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"),
             os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WindowsApps")]

ALIASES = {
    "calculator": "calc", "calc": "calc", "notepad": "notepad", "paint": "mspaint",
    "file explorer": "explorer", "explorer": "explorer", "files": "explorer",
    "settings": "ms-settings:", "control panel": "control", "task manager": "taskmgr",
    "snipping tool": "ms-screenclip:", "clock": "ms-clock:", "alarms": "ms-clock:",
    "camera": "microsoft.windows.camera:", "store": "ms-windows-store:", "microsoft store": "ms-windows-store:",
    "mail": "outlookmail:", "calendar": "outlookcal:", "photos": "ms-photos:",
    "chrome": "chrome", "google chrome": "chrome", "edge": "msedge", "microsoft edge": "msedge",
    "word": "winword", "excel": "excel", "powerpoint": "powerpnt", "outlook": "outlook",
    "vs code": "code", "vscode": "code", "visual studio code": "code",
    "terminal": "wt", "windows terminal": "wt",
}


class AppIndex:
    def __init__(self):
        self.apps = {}  # lower-case name -> ("lnk", path) | ("appid", id)
        self._ready = threading.Event()
        threading.Thread(target=self._build, daemon=True).start()

    def _build(self):
        try:
            for root in (os.path.join(os.environ.get("ProgramData", ""), r"Microsoft\Windows\Start Menu\Programs"),
                         os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs")):
                for d, _, files in os.walk(root):
                    for f in files:
                        if f.lower().endswith((".lnk", ".url")):
                            self.apps.setdefault(os.path.splitext(f)[0].lower(), ("lnk", os.path.join(d, f)))
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"],
                capture_output=True, text=True, timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            for item in json.loads(out or "[]"):
                name, appid = (item.get("Name") or "").strip(), item.get("AppID") or ""
                if name and appid and os.path.splitext(appid)[1].lower() not in BLOCKED_EXT:
                    self.apps.setdefault(name.lower(), ("appid", appid))
            log.info("indexed %d apps", len(self.apps))
        except Exception:
            log.exception("app index failed")
        finally:
            self._ready.set()

    def _match(self, name):
        self._ready.wait(5)
        key = name.lower().strip()
        if key in self.apps:
            return key
        starts = sorted((n for n in self.apps if n.startswith(key)), key=len)
        if starts:
            return starts[0]
        contains = sorted((n for n in self.apps if key in n), key=len)
        if contains:
            return contains[0]
        close = difflib.get_close_matches(key, list(self.apps), n=1, cutoff=0.75)
        return close[0] if close else None

    def suggestions(self, name, n=6):
        self._ready.wait(5)
        return difflib.get_close_matches(name.lower(), list(self.apps), n=n, cutoff=0.4)

    def open(self, target: str) -> str:
        t = os.path.expandvars(os.path.expanduser(target.strip().strip('"')))
        if not t:
            raise ValueError("empty target")

        # URLs and URI schemes (https:, mailto:, ms-settings:, spotify: ...), but not C:\ paths
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]{1,}:", t) and not re.match(r"^[a-zA-Z]:[\\/]", t):
            if t.lower().startswith(("file:", "javascript:", "vbscript:")):
                raise ValueError("that kind of link isn't allowed")
            os.startfile(t)
            return f"Opened {t}"

        if os.path.exists(t):
            self._check_path(t)
            os.startfile(t)
            return f"Opened {t}"

        alias = ALIASES.get(t.lower())
        if alias:
            try:
                os.startfile(alias)
                return f"Opened {target}"
            except OSError:
                pass  # e.g. Office not installed; fall through to the index

        key = self._match(t)
        if key:
            kind, value = self.apps[key]
            if kind == "lnk":
                os.startfile(value)
            else:
                subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{value}"])
            return f"Opened {key}"

        try:
            os.startfile(t)  # registered app names (App Paths), e.g. 'winword'
            return f"Opened {t}"
        except OSError:
            pass
        hint = ", ".join(self.suggestions(t)) or "none"
        raise ValueError(f"no app or file matches {target!r}. Close matches: {hint}")

    @staticmethod
    def _check_path(path):
        ext = os.path.splitext(path)[1].lower()
        if ext in BLOCKED_EXT:
            raise ValueError(f"won't run {ext} files directly; ask the user")
        if ext == ".exe":
            full = os.path.abspath(path).lower()
            if not any(r and full.startswith(os.path.abspath(r).lower()) for r in EXE_ROOTS):
                raise ValueError("won't run a program from outside the installed-programs folders; ask the user")


# --- windows -----------------------------------------------------------------

_EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
GW_OWNER = 4
WS_EX_TOOLWINDOW = 0x80


def _process_name(pid):
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(260)
        size = wt.DWORD(260)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.splitext(os.path.basename(buf.value))[0]
        return ""
    finally:
        kernel32.CloseHandle(h)


def list_windows():
    """Visible top-level app windows (not Glide's own): [(hwnd, title, process)]."""
    me = os.getpid()
    found = []

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, GW_OWNER):
            return True
        if user32.GetWindowLongW(hwnd, -20) & WS_EX_TOOLWINDOW:
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n == 0:
            return True
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == me:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value
        if title in ("Program Manager", "Windows Input Experience"):
            return True
        found.append((hwnd, title, _process_name(pid.value)))
        return True

    user32.EnumWindows(_EnumProc(cb), 0)
    return found


def focus_window(query: str) -> str:
    q = query.lower().strip()
    wins = list_windows()
    match = next((w for w in wins if q in w[1].lower()), None) or \
        next((w for w in wins if q in w[2].lower()), None)
    if not match:
        names = "; ".join(f"{t} ({p})" for _, t, p in wins[:15]) or "none"
        raise ValueError(f"no open window matches {query!r}. Open windows: {names}")
    hwnd, title, _ = match
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    # Windows only lets the foreground app hand focus away; a synthetic Alt press unlocks it.
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, 2, 0)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.15)
    return f"Focused {title!r}"


def foreground_window():
    return user32.GetForegroundWindow()


def is_own_window(hwnd):
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value == os.getpid()


def window_title(hwnd):
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value
