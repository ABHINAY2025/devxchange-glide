"""Per-pixel-alpha overlay windows (Win32 UpdateLayeredWindow) and the drawing helpers behind
Glide's glass cards, glowing orb and screen annotations. Everything is rendered with Pillow
(anti-aliased by supersampling) and pushed to the screen as a premultiplied BGRA bitmap."""

import ctypes
import ctypes.wintypes as wt
import os
import tkinter as tk

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x80000
WS_EX_TRANSPARENT = 0x20
WS_EX_TOOLWINDOW = 0x80
WS_EX_NOACTIVATE = 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x11
ULW_ALPHA = 2

user32.GetDC.restype = ctypes.c_void_p
user32.GetDC.argtypes = [ctypes.c_void_p]
user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
gdi32.CreateDIBSection.restype = ctypes.c_void_p
gdi32.CreateDIBSection.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
                                   ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_uint]
gdi32.SelectObject.restype = ctypes.c_void_p
gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
user32.UpdateLayeredWindow.restype = wt.BOOL
user32.UpdateLayeredWindow.argtypes = [wt.HWND, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                       ctypes.c_void_p, ctypes.c_void_p, wt.COLORREF, ctypes.c_void_p,
                                       wt.DWORD]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


def hwnd_of(win: tk.Misc) -> int:
    win.update_idletasks()
    try:
        return int(win.wm_frame(), 16)
    except Exception:
        return user32.GetParent(win.winfo_id())


def set_exstyle(hwnd, add=0, remove=0):
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, (style | add) & ~remove)


def hide_from_capture(hwnd):
    """Keep Glide's own windows out of the frames Claude sees (Windows 10 2004+)."""
    if os.environ.get("GLIDE_SHOW_IN_CAPTURE") == "1":  # for screen recordings / debugging
        return
    try:
        user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
    except Exception:
        pass


def round_corners(hwnd):
    """Windows 11 rounded corners + dark border for normal (non-layered) popups."""
    try:
        dwm = ctypes.windll.dwmapi
        dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(ctypes.c_int(2)), 4)          # round corners
        dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(ctypes.c_uint(0x003a3330)), 4)  # border color
    except Exception:
        pass


class LayeredWindow:
    """A borderless topmost window whose pixels (with alpha) come from a Pillow RGBA image."""

    def __init__(self, root, click_through=True):
        self.top = tk.Toplevel(root)
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.geometry("1x1+-32000+-32000")
        self.top.protocol("WM_DELETE_WINDOW", lambda: None)  # Alt+F4 must never close Glide's overlays
        self.hwnd = hwnd_of(self.top)
        self.click_through = click_through
        set_exstyle(self.hwnd, add=WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE |
                    (WS_EX_TRANSPARENT if click_through else 0))
        hide_from_capture(self.hwnd)
        self.top.withdraw()
        self.visible = False
        self.pos = (0, 0)
        self.size = (1, 1)

    def _reset_layered(self):
        """Tk applies SetLayeredWindowAttributes when it maps a window, and a window in that mode
        rejects UpdateLayeredWindow (error 87). Dropping and re-adding WS_EX_LAYERED resets it."""
        self.top.update_idletasks()
        set_exstyle(self.hwnd, remove=WS_EX_LAYERED)
        set_exstyle(self.hwnd, add=WS_EX_LAYERED)

    def set_click_through(self, on):
        if on != self.click_through:
            self.click_through = on
            set_exstyle(self.hwnd, add=WS_EX_TRANSPARENT if on else 0, remove=0 if on else WS_EX_TRANSPARENT)

    def show(self, img: Image.Image, x: int, y: int, alpha: int = 255, sync_tk=False):
        if not self.visible:
            self.top.deiconify()
            self.visible = True
            self._reset_layered()
        w, h = img.size
        if sync_tk:  # keep Tk's idea of the window in step, so mouse events reach its bindings
            self.top.geometry(f"{w}x{h}+{x}+{y}")
        _update_layered(self.hwnd, img, x, y, alpha)
        self.pos, self.size = (x, y), (w, h)

    def move(self, x: int, y: int, alpha: int = 255):
        """Reposition / refade without re-uploading pixels."""
        if not self.visible:
            return
        pt = wt.POINT(int(x), int(y))
        blend = BLENDFUNCTION(0, 0, max(0, min(255, int(alpha))), 1)
        user32.UpdateLayeredWindow(self.hwnd, None, ctypes.byref(pt), None, None, None, 0,
                                   ctypes.byref(blend), ULW_ALPHA)
        self.pos = (int(x), int(y))

    def hide(self):
        if self.visible:
            self.top.withdraw()
            self.visible = False


def _update_layered(hwnd, img, x, y, alpha=255):
    img = img.convert("RGBA")
    w, h = img.size
    arr = np.asarray(img, dtype=np.uint16)
    a = arr[..., 3:4]
    bgra = np.empty((h, w, 4), dtype=np.uint8)
    bgra[..., 0] = (arr[..., 2] * a[..., 0] // 255)
    bgra[..., 1] = (arr[..., 1] * a[..., 0] // 255)
    bgra[..., 2] = (arr[..., 0] * a[..., 0] // 255)
    bgra[..., 3] = a[..., 0]
    hdc_screen = user32.GetDC(None)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    bmi = BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.biWidth, bmi.biHeight, bmi.biPlanes, bmi.biBitCount = w, -h, 1, 32
    bits = ctypes.c_void_p()
    hbmp = gdi32.CreateDIBSection(hdc_screen, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    try:
        ctypes.memmove(bits, bgra.ctypes.data, w * h * 4)
        old = gdi32.SelectObject(hdc_mem, hbmp)
        pt, size, src = wt.POINT(int(x), int(y)), wt.SIZE(w, h), wt.POINT(0, 0)
        blend = BLENDFUNCTION(0, 0, max(0, min(255, int(alpha))), 1)
        ok = user32.UpdateLayeredWindow(hwnd, hdc_screen, ctypes.byref(pt), ctypes.byref(size), hdc_mem,
                                        ctypes.byref(src), 0, ctypes.byref(blend), ULW_ALPHA)
        gdi32.SelectObject(hdc_mem, old)
        if not ok:
            raise OSError(f"UpdateLayeredWindow failed ({ctypes.GetLastError()})")
    finally:
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(None, hdc_screen)


# --- drawing helpers -----------------------------------------------------------

_FONT_DIR = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "Fonts")
_font_cache = {}


def font(size, weight="regular"):
    files = {"regular": "segoeui.ttf", "semibold": "seguisb.ttf", "bold": "segoeuib.ttf", "light": "segoeuil.ttf"}
    key = (round(size), weight)
    if key not in _font_cache:
        try:
            _font_cache[key] = ImageFont.truetype(os.path.join(_FONT_DIR, files[weight]), key[0])
        except OSError:
            _font_cache[key] = ImageFont.load_default()
    return _font_cache[key]


def wrap(text, fnt, max_w, max_lines=None):
    words, lines, cur = text.split(), [], ""
    for wd in words:
        trial = f"{cur} {wd}".strip()
        if fnt.getlength(trial) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = wd
    if cur:
        lines.append(cur)
    if max_lines and len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and fnt.getlength(last + "…") > max_w:
            last = last[:-1]
        lines[-1] = last.rstrip() + "…"
    return lines or [""]


def hex_rgba(color, a=255):
    color = color.lstrip("#")
    return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4)) + (a,)


def rounded_panel(w, h, radius, fill, border=None, shadow=True, gradient=None, ss=3):
    """A soft-shadowed rounded rectangle, anti-aliased by supersampling. Returns (image, margin)."""
    m = int(radius * 1.2) if shadow else 2
    W, H = w + 2 * m, h + 2 * m
    out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    if shadow:
        sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(sh).rounded_rectangle((m, m + radius * 0.35, m + w, m + h + radius * 0.35),
                                             radius, fill=(0, 0, 0, 110))
        out = Image.alpha_composite(out, sh.filter(ImageFilter.GaussianBlur(radius * 0.7)))
    big = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    mask = Image.new("L", (w * ss, h * ss), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * ss - 1, h * ss - 1), radius * ss, fill=255)
    if gradient:
        top, bottom = np.array(gradient[0], dtype=float), np.array(gradient[1], dtype=float)
        t = np.linspace(0, 1, h * ss)[:, None, None]
        grad = (top * (1 - t) + bottom * t).astype(np.uint8)
        body = Image.fromarray(np.repeat(grad, w * ss, axis=1), "RGBA")
    else:
        body = Image.new("RGBA", (w * ss, h * ss), fill)
    big.paste(body, (0, 0), mask)
    if border:
        ImageDraw.Draw(big).rounded_rectangle((0, 0, w * ss - 1, h * ss - 1), radius * ss,
                                              outline=border, width=max(1, ss))
    out.alpha_composite(big.resize((w, h), Image.LANCZOS), (m, m))
    return out, m


def glow_disc(radius, color, blur):
    size = int((radius + blur * 3) * 2)
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    c = size / 2
    ImageDraw.Draw(img).ellipse((c - radius, c - radius, c + radius, c + radius), fill=color)
    return img.filter(ImageFilter.GaussianBlur(blur))


def fade(img, f):
    """Multiply an RGBA image's alpha by f (0..1)."""
    if f >= 0.999:
        return img
    r, g, b, a = img.split()
    a = a.point(lambda v: int(v * max(0.0, f)))
    return Image.merge("RGBA", (r, g, b, a))
