"""Screen capture: low-resolution frames for Claude, plus the mapping back to real screen pixels."""

import base64
import ctypes
import ctypes.wintypes
import io
import math
import threading
import time

import mss
import mss.windows.gdi as _mss_gdi
import numpy as np
from PIL import Image

# mss captures with SRCCOPY | CAPTUREBLT. CAPTUREBLT makes every layered window on screen (Glide's
# orb, cards and edge glow) flicker on each grab, and on Windows 8+ the DWM-composed desktop already
# includes layered windows without it.
_mss_gdi.CAPTUREBLT = 0

# Limits for Claude 4.7+ models (every model that supports computer_toolset_20260801).
MAX_EDGE = 2576
MAX_VISUAL_TOKENS = 4784


def make_dpi_aware() -> None:
    """Make the process use physical pixels, so capture, cursor and clicks share one space."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def resized_size(width, height, max_edge, max_tokens):
    """Largest aspect-preserving size that fits the model's image limits (from Anthropic's docs)."""
    def fits(w, h):
        return (math.ceil(w / 28) * 28 <= max_edge and math.ceil(h / 28) * 28 <= max_edge
                and math.ceil(w / 28) * math.ceil(h / 28) <= max_tokens)
    if fits(width, height):
        return width, height
    if height > width:
        h, w = resized_size(height, width, max_edge, max_tokens)
        return w, h
    aspect = width / height
    lo, hi = 1, width
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if fits(mid, max(round(mid / aspect), 1)):
            lo = mid
        else:
            hi = mid
    return lo, max(round(lo / aspect), 1)


def get_cursor_pos():
    pt = ctypes.wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def encode_jpeg(img: Image.Image) -> dict:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.standard_b64encode(buf.getvalue()).decode()}}


class Screen:
    """The primary monitor, as Claude sees it (scaled frame) and as Windows sees it (physical pixels)."""

    def __init__(self, frame_edge: int = 1280):
        with mss.mss() as sct:
            mons = sct.monitors[1:]
            primary = next((m for m in mons if m["left"] == 0 and m["top"] == 0), mons[0])
        self.left, self.top = primary["left"], primary["top"]
        self.width, self.height = primary["width"], primary["height"]
        self.region = {"left": self.left, "top": self.top, "width": self.width, "height": self.height}
        # Exact 16:9 sizes like 1280x720 land on 28-px padding boundaries, so allow the padded edge.
        edge = min(int(frame_edge) + 27, MAX_EDGE)
        w, h = resized_size(self.width, self.height, edge, MAX_VISUAL_TOKENS)
        if w > frame_edge or h > frame_edge:  # keep the requested edge as a hard cap
            scale = frame_edge / max(w, h)
            w, h = round(w * scale), round(h * scale)
        self.shot_w, self.shot_h = w, h

    def to_screen(self, x, y):
        """Frame pixel -> physical screen pixel."""
        x = min(max(float(x), 0), self.shot_w - 1)
        y = min(max(float(y), 0), self.shot_h - 1)
        return (self.left + round(x * self.width / self.shot_w),
                self.top + round(y * self.height / self.shot_h))

    def to_shot(self, px, py):
        """Physical screen pixel -> frame pixel."""
        return (round((px - self.left) * self.shot_w / self.width),
                round((py - self.top) * self.shot_h / self.height))

    def grab(self, sct=None, box=None) -> Image.Image:
        region = box or self.region
        if sct is None:
            with mss.mss() as s:
                raw = s.grab(region)
        else:
            raw = sct.grab(region)
        return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

    def scale_frame(self, img: Image.Image) -> Image.Image:
        if img.size == (self.shot_w, self.shot_h):
            return img
        return img.resize((self.shot_w, self.shot_h), Image.BILINEAR, reducing_gap=2.0)

    def frame_block(self) -> dict:
        return encode_jpeg(self.scale_frame(self.grab()))

    def zoom_block(self, region) -> dict:
        """Full-resolution crop of a frame region, scaled to fit the usual frame size."""
        x0, y0, x1, y1 = [float(v) for v in region]
        x0, x1 = sorted((x0, x1))
        y0, y1 = sorted((y0, y1))
        px0, py0 = self.to_screen(x0, y0)
        px1, py1 = self.to_screen(x1, y1)
        w, h = max(px1 - px0, 8), max(py1 - py0, 8)
        img = self.grab(box={"left": px0, "top": py0, "width": w, "height": h})
        scale = min(self.shot_w / w, self.shot_h / h)
        img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)
        return encode_jpeg(img)


class FrameGrabber:
    """Captures low-res frames in the background while the agent works, so a current frame is
    always ready, and so we can tell when the screen has stopped changing after an action."""

    def __init__(self, screen: Screen, fps: float = 5):
        self.screen = screen
        self.period = 1.0 / max(fps, 1)
        self.active = False
        self._lock = threading.Lock()
        self._frame = None
        self._frame_t = 0.0
        self._change_t = 0.0
        self._prev = None
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        with mss.mss() as sct:
            while True:
                if not self.active:
                    self._prev = None
                    time.sleep(0.05)
                    continue
                t0 = time.time()
                try:
                    img = self.screen.scale_frame(self.screen.grab(sct))
                except Exception:
                    time.sleep(0.2)
                    continue
                thumb = np.asarray(img.resize((96, 54), Image.BILINEAR).convert("L"), dtype=np.int16)
                now = time.time()
                with self._lock:
                    if self._prev is None or np.abs(thumb - self._prev).mean() > 1.2:
                        self._change_t = now
                    self._prev = thumb
                    self._frame, self._frame_t = img, now
                time.sleep(max(0.0, self.period - (time.time() - t0)))

    def settled_block(self, since: float, max_wait: float = 1.5, quiet: float = 0.3) -> dict:
        """A frame captured after `since`, once the screen has been still for `quiet` seconds
        (or after max_wait, for pages that keep animating)."""
        deadline = since + max_wait
        while time.time() < deadline:
            with self._lock:
                fresh = self._frame is not None and self._frame_t > since + 0.05
                still = time.time() - self._change_t >= quiet
            if fresh and still:
                break
            time.sleep(0.03)
        with self._lock:
            img = self._frame if self._frame is not None and self._frame_t > since else None
        if img is None:
            img = self.screen.scale_frame(self.screen.grab())
        return encode_jpeg(img)
