"""Glide's on-screen presence: the mascot orb, a stack of glass message cards that
slide in and fade, a label that rides along with the agent's cursor, a soft glow around the
screen edge while Glide is in control, and an annotation layer. All of it is hidden from the
frames Claude sees, and everything except the orb lets clicks pass straight through."""

import ctypes
import ctypes.wintypes
import logging
import math
import os
import queue
import time
import tkinter as tk

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from .layered import (LayeredWindow, fade, font, glow_disc, hex_rgba, hide_from_capture, hwnd_of,
                      round_corners, rounded_panel, set_exstyle, WS_EX_TOOLWINDOW, wrap)

STATES = {  # light, dark
    "idle": ("#60a5fa", "#1d4ed8"), "listening": ("#fb7185", "#be123c"),
    "transcribing": ("#f0abfc", "#a21caf"), "thinking": ("#c4b5fd", "#6d28d9"),
    "acting": ("#7dd3fc", "#0369a1"), "waiting": ("#fcd34d", "#b45309"),
    "done": ("#6ee7b7", "#047857"), "stopped": ("#fcd34d", "#b45309"), "error": ("#fca5a5", "#b91c1c"),
}
BUSY = {"listening", "transcribing", "thinking", "acting", "waiting"}
user32 = ctypes.windll.user32
log = logging.getLogger("glide.ui")
FPS_MS = 33
ORB_FPS = 24
# Seconds per animation loop for each state; frames within a loop are cached.
ORB_PERIODS = {"idle": 4.5, "done": 4.5, "stopped": 4.5, "error": 4.5, "listening": 1.15,
               "transcribing": 1.4, "thinking": 1.4, "acting": 1.1, "waiting": 1.2}


# =============================================================================
# Orb
# =============================================================================

class Orb:
    def __init__(self, root, s, level_fn):
        self.s = s
        self.r = int(26 * s)
        self.size = int(self.r * 4.6)
        self.win = LayeredWindow(root, click_through=False)
        self.level_fn = level_fn
        self.state = "idle"
        self._core, self._glow = {}, {}
        self._frames = {}
        self._last_key = self._last_pos = None
        sw = root.winfo_screenwidth()
        self.cx, self.cy = sw // 2, int(48 * s)  # top centre of the screen

    @property
    def box(self):
        h = self.size // 2
        return self.cx - h, self.cy - h

    def _core_sprite(self, state):
        """The devXchange mascot (glide/assets/mascot.png), the same in every state; the glow says the state."""
        if "mascot" not in self._core:
            h = int(self.r * 2.15)
            try:
                img = Image.open(os.path.join(os.path.dirname(__file__), "assets", "mascot.png")).convert("RGBA")
                self._core["mascot"] = img.resize((int(img.width * h / img.height), h), Image.LANCZOS)
            except OSError:
                disc = Image.new("RGBA", (h, h), (0, 0, 0, 0))
                ImageDraw.Draw(disc).ellipse((0, 0, h - 1, h - 1), fill=hex_rgba("#60a5fa"))
                self._core["mascot"] = disc
        return self._core["mascot"]

    def _glow_sprite(self, state):
        if state not in self._glow:
            self._glow[state] = glow_disc(self.r * 1.1, hex_rgba(STATES[state][0], 170), self.r * 0.55)
        return self._glow[state]

    def render(self, t):
        """Animation frames are drawn once per (state, phase) and reused, so a frame costs ~1 ms."""
        st = self.state
        period = ORB_PERIODS.get(st, 4.5)
        n = max(1, int(period * ORB_FPS))
        k = int((t % period) / period * n)
        key = (st, k)
        pos = self.box
        if key == self._last_key and pos == self._last_pos and st != "listening":
            return
        img = self._frames.get(key)
        if img is None:
            img = self._frames[key] = self._draw(st, k / n)
        if st == "listening":
            img = self._with_level(img)
        self.win.show(img, pos[0], pos[1], sync_tk=pos != self._last_pos)
        self._last_key, self._last_pos = key, pos

    def _draw(self, st, phase):
        S, r, s = self.size, self.r, self.s
        busy = st in BUSY
        wave = math.sin(phase * 2 * math.pi)
        pulse = (wave + 1) / 2
        canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        c = S // 2

        # state-coloured glow behind the mascot
        g = self._glow_sprite(st)
        k = 1.0 + (0.16 if busy else 0.06) * pulse
        gw = int(g.width * k)
        gl = fade(g.resize((gw, gw), Image.BILINEAR), (0.6 + 0.4 * pulse) if busy else (0.45 + 0.15 * pulse))
        canvas.alpha_composite(gl, (c - gw // 2, c - gw // 2))

        # the logo's rainbow arcs: spinning while it thinks, still otherwise
        spin = phase * 360 if st in ("thinking", "transcribing") else 0
        canvas.alpha_composite(self._arcs(spin, 1.0 if busy else 0.75))

        ss = 3
        deco = Image.new("RGBA", (S * ss, S * ss), (0, 0, 0, 0))
        dd = ImageDraw.Draw(deco)
        C = c * ss
        light = hex_rgba(STATES[st][0])
        if st == "acting":
            for off in (0.0, 0.5):
                p = (phase + off) % 1.0
                rr = (r * 1.15 + p * 18 * s) * ss
                dd.ellipse((C - rr, C - rr, C + rr, C + rr), outline=light[:3] + (int(170 * (1 - p)),),
                           width=int(2 * s * ss))
        elif st == "waiting":
            rr = (r * 1.25) * ss
            dd.ellipse((C - rr, C - rr, C + rr, C + rr), outline=light[:3] + (int(140 + 100 * pulse),),
                       width=int(2.4 * s * ss))
        canvas.alpha_composite(deco.resize((S, S), Image.LANCZOS))

        # the mascot gently floats ("glides")
        m = self._core_sprite(st)
        bob = int(wave * (2.5 if busy else 1.5) * s)
        canvas.alpha_composite(m, (c - m.width // 2, c - m.height // 2 - bob))
        return canvas

    def _arcs(self, spin, strength):
        """Purple, orange, green and yellow arcs with little bubbles, after the devXchange logo."""
        key = ("arcs", int(spin) % 360, strength)
        if key in self._core:
            return self._core[key]
        S, r, s = self.size, self.r, self.s
        ss = 3
        img = Image.new("RGBA", (S * ss, S * ss), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        C = S * ss / 2
        R = r * 1.32 * ss
        w = max(2, int(3.2 * s * ss))
        a = int(235 * strength)
        arcs = [((196, 160, 245), 200, 290), ((255, 156, 112), 305, 25), ((196, 214, 120), 40, 110),
                ((250, 214, 110), 125, 190)]
        dots = [((205, 170, 250), 300), ((255, 160, 120), 15), ((252, 205, 110), 175)]
        for col, a0, a1 in arcs:
            d.arc((C - R, C - R, C + R, C + R), a0 + spin, a1 + spin, fill=col + (a,), width=w)
        for col, ang in dots:
            t = math.radians(ang + spin)
            x, y, dr = C + (R + 6 * s * ss) * math.cos(t), C + (R + 6 * s * ss) * math.sin(t), 3.2 * s * ss
            d.ellipse((x - dr, y - dr, x + dr, y + dr), fill=col + (a,))
        small = img.resize((S, S), Image.LANCZOS)
        glow = small.filter(ImageFilter.GaussianBlur(3 * s))
        out = Image.alpha_composite(glow, small)
        self._core[key] = out
        return out

    def _with_level(self, base):
        """The listening ring grows with the microphone level; drawn live on top of a cached frame."""
        S, r, s = self.size, self.r, self.s
        lvl = min(1.0, (self.level_fn() or 0) * 12)
        ss = 2
        ring = Image.new("RGBA", (S * ss, S * ss), (0, 0, 0, 0))
        C = S // 2 * ss
        rr = (r * 1.15 + lvl * 14 * s) * ss
        light = hex_rgba(STATES["listening"][0])
        ImageDraw.Draw(ring).ellipse((C - rr, C - rr, C + rr, C + rr), outline=light[:3] + (int(120 + 120 * lvl),),
                                     width=int(2.2 * s * ss))
        out = base.copy()
        out.alpha_composite(ring.resize((S, S), Image.BILINEAR))
        return out


# =============================================================================
# Message cards
# =============================================================================

class Card:
    def __init__(self, kind, title, text, ttl):
        self.kind, self.title, self.text = kind, title, text
        self.born = time.time()
        self.ttl = ttl
        self.dying = None
        self.sprite = None
        self.progress = 1.0
        self.bar = None


class Feed:
    def __init__(self, root, s):
        self.s = s
        self.win = LayeredWindow(root, click_through=True)
        self.cards = []
        self.status = None          # (state, text) for the live status pill
        self.review = None          # Card
        self.max_w = int(460 * s)
        self.dirty = True
        self._status_cache = None

    # --- content ----
    def add(self, kind, text, title=None, ttl=25.0, replace_old=False):
        now = time.time()
        if replace_old:
            for c in self.cards:
                if c.dying is None:
                    c.dying = now
        self.cards.append(Card(kind, title, text, ttl))
        live = [c for c in self.cards if c.dying is None]
        for c in live[:-3]:
            c.dying = now
        self.dirty = True

    def set_status(self, state, text):
        self.status = (state, text) if text else None
        self.dirty = True

    # --- rendering ----
    def _render_card(self, c: Card):
        s = self.s
        px, py = int(16 * s), int(12 * s)
        body_f, title_f = font(13.5 * s), font(11 * s, "semibold")
        inner = self.max_w - 2 * px
        if c.kind == "user":
            lines = wrap(c.text, body_f, inner, 2)
            fill, grad, border = None, ((70, 140, 250, 248), (37, 99, 235, 248)), (255, 255, 255, 40)
            title, title_col, text_col = "You", (255, 255, 255, 190), (255, 255, 255, 255)
        elif c.kind == "error":
            lines = wrap(c.text, body_f, inner, 2)
            fill, grad, border = (46, 14, 18, 242), None, (248, 113, 113, 110)
            title, title_col, text_col = c.title or "Something went wrong", (252, 165, 165, 255), (254, 226, 226, 255)
        elif c.kind == "review":
            lines = wrap(c.text, font(14 * s, "semibold"), inner, 2)
            fill, grad, border = (42, 30, 6, 244), None, (251, 191, 36, 140)
            title, title_col, text_col = "About to", (252, 211, 77, 255), (255, 251, 235, 255)
        elif c.kind == "approve":
            inner = int(560 * s) - 2 * px  # wider, and the whole draft (up to 16 lines) so it can be read
            lines = []
            shown = "".join(ch for ch in c.text if ord(ch) <= 0xFFFF)  # Segoe UI has no emoji; the post keeps them
            for para in shown.splitlines() or [""]:
                lines += wrap(para.strip(), body_f, inner, 16) if para.strip() else [""]
            while lines and not lines[-1]:
                lines.pop()
            if len(lines) > 16:
                lines = lines[:15] + ["…"]
            fill, grad, border = (14, 26, 44, 246), None, (96, 165, 250, 150)
            title, title_col, text_col = f"Approve {c.title}?", (147, 197, 253, 255), (236, 242, 252, 255)
        elif c.kind == "notice":
            lines = wrap(c.text, font(12.5 * s), inner, 2)
            fill, grad, border = (20, 22, 28, 225), None, (255, 255, 255, 20)
            title, title_col, text_col = None, None, (205, 210, 222, 255)
        else:  # agent
            lines = wrap(c.text, body_f, inner, 2)
            fill, grad, border = (20, 22, 28, 238), None, (255, 255, 255, 24)
            title, title_col, text_col = "abhinay.space · devXchange", (255, 255, 255, 150), (236, 238, 243, 255)

        lf = font(14 * s, "semibold") if c.kind == "review" else (font(12.5 * s) if c.kind == "notice" else body_f)
        lh = int(lf.size * 1.38)
        th = int(title_f.size * 1.5) if title else 0
        extra = int(30 * s) if c.kind == "review" else (int(26 * s) if c.kind == "approve" else 0)
        max_w = int(560 * s) if c.kind == "approve" else self.max_w
        text_w = max([lf.getlength(l) for l in lines] + [title_f.getlength(title) + 20 * s if title else 0]
                     + [190 * s if c.kind == "approve" else 0])
        w = int(min(max_w, text_w + 2 * px + 2))
        h = int(py * 2 + th + lh * len(lines) + extra)
        radius = int(16 * s) if c.kind != "notice" else int(h / 2)
        img, m = rounded_panel(w, h, radius, fill, border=border, gradient=grad)
        d = ImageDraw.Draw(img)
        x0, y = m + px, m + py
        if title:
            tx = x0
            if c.kind == "agent":
                dr = 4 * s
                d.ellipse((x0, y + th / 2 - dr - 1, x0 + 2 * dr, y + th / 2 + dr - 1), fill=(96, 165, 250, 255))
                tx = x0 + 2 * dr + 6 * s
            d.text((tx, y), title, font=title_f, fill=title_col)
            y += th
        for line in lines:
            d.text((x0, y), line, font=lf, fill=text_col)
            y += lh
        if c.kind == "approve":
            d.text((x0, y + 4 * s), "Enter approves  ·  Esc cancels", font=font(11.5 * s, "semibold"),
                   fill=(147, 197, 253, 235))
        if c.kind == "review":
            hint_f = font(11.5 * s)
            d.text((x0, y + 2 * s), "Esc cancels  ·  moving the mouse stops Glide", font=hint_f, fill=(232, 205, 150, 230))
            bh = max(3, int(4 * s))
            bar_y = int(m + h - py + 2 * s)
            bw = w - 2 * px
            d.rounded_rectangle((int(x0), bar_y, int(x0 + bw), bar_y + bh), bh // 2, fill=(255, 255, 255, 45))
            c.bar = (int(x0), bar_y, bw, bh)
        return img, m

    def _render_status(self, t):
        s = self.s
        state, text = self.status
        px = int(14 * s)
        dots_w = int(26 * s)
        h = int(36 * s)
        if self._status_cache is None or self._status_cache[0] != self.status:
            f = font(13.5 * s)
            line = wrap(text, f, self.max_w - 2 * px - dots_w, 1)[0]
            w = int(min(self.max_w, f.getlength(line) + 2 * px + dots_w + 4 * s))
            base, m = rounded_panel(w, h, h // 2, (20, 22, 28, 228), border=(255, 255, 255, 22))
            ImageDraw.Draw(base).text((m + px + dots_w, m + (h - f.size * 1.32) / 2), line, font=f,
                                      fill=(222, 226, 234, 255))
            self._status_cache = (self.status, base, m)
        _, base, m = self._status_cache
        img = base.copy()
        d = ImageDraw.Draw(img)
        light = hex_rgba(STATES.get(state, STATES["thinking"])[0])
        for i in range(3):
            a = (math.sin(t * 6 - i * 0.9) + 1) / 2
            cx, cy, rr = m + px + i * 8 * s + 2 * s, m + h / 2, 2.6 * s
            d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), fill=light[:3] + (int(90 + 165 * a),))
        return img, m

    def animating(self):
        now = time.time()
        return bool(self.status or self.review or any(
            now - c.born < 0.25 or c.dying is not None or (c.ttl and now - c.born > c.ttl)
            for c in self.cards))

    def render(self, t, center_x, anchor_top):
        now = time.time()
        for c in self.cards:
            if c.dying is None and c.ttl and now - c.born > c.ttl:
                c.dying = now
        self.cards = [c for c in self.cards if c.dying is None or now - c.dying < 0.35]

        items = []  # (image, shadow margin, alpha, slide-in offset)
        for c in self.cards:
            if c.sprite is None:
                c.sprite = self._render_card(c)
            a_in = min(1.0, (now - c.born) / 0.22)
            a_out = 1.0 if c.dying is None else max(0.0, 1 - (now - c.dying) / 0.35)
            items.append((*c.sprite, a_in * a_out, (1 - a_in) * 14 * self.s))
        if self.review:
            rv = self.review
            if rv.sprite is None:
                rv.sprite = self._render_card(rv)
            img = rv.sprite[0]
            if rv.bar:
                img = img.copy()
                bx, by, bw, bh = rv.bar
                fill_w = int(bw * rv.progress)
                if fill_w >= bh:
                    ImageDraw.Draw(img).rounded_rectangle((bx, by, bx + fill_w, by + bh), bh // 2,
                                                          fill=(251, 191, 36, 255))
            items.append((img, rv.sprite[1], min(1.0, (now - rv.born) / 0.2), 0))
        if self.status:
            items.append((*self._render_status(t), 1.0, 0))
        if not items:
            self.win.hide()
            return

        # Stack the cards' visible bodies top-down, centred under the orb; shadows spill into a shared margin.
        gap = int(8 * self.s)
        M = max(m for _, m, _, _ in items)
        W = max(img.width - 2 * m for img, m, _, _ in items) + 2 * M
        H = sum(img.height - 2 * m for img, m, _, _ in items) + gap * (len(items) - 1) + 2 * M
        canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        top = M
        for img, m, alpha, slide in items:
            body_w, body_h = img.width - 2 * m, img.height - 2 * m
            x = (W - body_w) // 2 - m
            y = int(top - m - slide)
            if alpha > 0.01:
                canvas.alpha_composite(fade(img, alpha), (max(0, x), max(0, y)))
            top += body_h + gap
        self.win.show(canvas, center_x - W // 2, anchor_top - M)


# =============================================================================
# Cursor tag, edge glow, drawings
# =============================================================================

class CursorTag:
    """The glowing ring at the agent's target, with a small label of what it's doing."""

    def __init__(self, root, s):
        self.s = s
        self.win = LayeredWindow(root, click_through=True)
        self.label = None
        self.ring = int(44 * s)
        self.pos = None
        self._sprite = None
        self._anim = None
        self.root = root

    def _render(self):
        s = self.s
        R = self.ring
        pad = int(14 * s)
        f = font(12.5 * s, "semibold")
        label_w = int(f.getlength(self.label) + 22 * s) if self.label else 0
        W = R + 2 * pad + (label_w + int(6 * s) if self.label else 0)
        H = R + 2 * pad
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        img.alpha_composite(glow_disc(R * 0.42, (96, 165, 250, 120), R * 0.18).resize((R + 2 * pad, R + 2 * pad)), (0, 0))
        ss = 3
        big = Image.new("RGBA", ((R + 2 * pad) * ss, H * ss), (0, 0, 0, 0))
        d = ImageDraw.Draw(big)
        c = (R / 2 + pad) * ss
        rr = (R / 2 - 3 * s) * ss
        d.ellipse((c - rr, c - rr, c + rr, c + rr), outline=(147, 197, 253, 255), width=int(2.6 * s * ss))
        d.ellipse((c - 3 * s * ss, c - 3 * s * ss, c + 3 * s * ss, c + 3 * s * ss), fill=(219, 234, 254, 255))
        img.alpha_composite(big.resize((R + 2 * pad, H), Image.LANCZOS), (0, 0))
        if self.label:
            ph = int(24 * s)
            pill, m = rounded_panel(label_w, ph, ph // 2, (17, 24, 39, 235), border=(147, 197, 253, 90), shadow=False)
            pd = ImageDraw.Draw(pill)
            pd.text((m + 11 * s, m + (ph - f.size * 1.32) / 2), self.label, font=f, fill=(224, 236, 255, 255))
            img.alpha_composite(pill, (R + pad + int(2 * s) - m, H // 2 - ph // 2 - m))
        self._sprite = img
        self._half = R // 2 + pad

    def set_label(self, label):
        label = (label or "").strip()
        if len(label) > 34:
            label = label[:33] + "…"
        if label != self.label:
            self.label = label or None
            self._sprite = None
            if self.pos and self.win.visible:
                self._render()
                self.win.show(self._sprite, self.pos[0] - self._half, self.pos[1] - self._half)

    def move(self, x, y):
        if self._sprite is None:
            self._render()
        start = self.pos or (x, y)
        if not self.win.visible:
            self.win.show(self._sprite, start[0] - self._half, start[1] - self._half)
        if self._anim:
            self.root.after_cancel(self._anim)

        def step(i=1, n=9):
            e = 1 - (1 - i / n) ** 3
            px, py = start[0] + (x - start[0]) * e, start[1] + (y - start[1]) * e
            self.win.move(px - self._half, py - self._half)
            self.pos = (int(px), int(py))
            if i < n:
                self._anim = self.root.after(14, step, i + 1)
        step()

    def hide(self):
        self.win.hide()
        self.pos = None


class EdgeGlow:
    """A soft gradient glow around the screen edge while Glide has control."""

    def __init__(self, root, screen, s):
        self.win = LayeredWindow(root, click_through=True)
        self.screen = screen
        self.s = s
        self._img = None
        self.on = False
        self.level = 0.0
        self._alpha = -1

    def _render(self):
        w, h = self.screen.width, self.screen.height
        T = 18 * self.s
        yy = np.arange(h)[:, None]
        xx = np.arange(w)[None, :]
        d = np.minimum(np.minimum(xx, w - 1 - xx), np.minimum(yy, h - 1 - yy)).astype(np.float32)
        a = (np.clip(1 - d / T, 0, 1) ** 2.2 * 200).astype(np.uint8)
        t = (xx / max(1, w - 1)).astype(np.float32)
        r = (59 * (1 - t) + 168 * t).astype(np.uint8)
        g = (130 * (1 - t) + 85 * t).astype(np.uint8)
        b = np.full_like(r, 246)
        rgba = np.dstack([np.broadcast_to(r, (h, w)), np.broadcast_to(g, (h, w)), np.broadcast_to(b, (h, w)), a])
        self._img = Image.fromarray(np.ascontiguousarray(rgba), "RGBA")

    def tick(self, t):
        target = 1.0 if self.on else 0.0
        self.level += (target - self.level) * 0.18
        if self.level < 0.02 and not self.on:
            if self.win.visible:
                self.win.hide()
                self._alpha = -1
            return
        if self._img is None:
            self._render()
        if abs(target - self.level) < 0.02:
            self.level = target
        alpha = int(235 * self.level)
        if alpha == self._alpha and self.win.visible:
            return
        self._alpha = alpha
        if not self.win.visible:
            self.win.show(self._img, self.screen.left, self.screen.top, alpha)
        else:
            self.win.move(self.screen.left, self.screen.top, alpha)


class Annotations:
    """draw_on_screen: circles, boxes, arrows and labels over the user's screen."""

    def __init__(self, root, screen, s):
        self.win = LayeredWindow(root, click_through=True)
        self.screen, self.s, self.root = screen, s, root
        self.shapes = []
        self._timer = None

    def draw(self, shapes, seconds, clear):
        if clear:
            self.shapes = []
        self.shapes += shapes
        s = self.s
        sx = self.screen.width / self.screen.shot_w
        W, H = self.screen.width, self.screen.height
        lines = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(lines)
        labels = []
        for sh in self.shapes:
            col = _color(sh.get("color"))
            x, y = sh["x"] * sx, sh["y"] * sx
            w = max(3, int(3.5 * s))
            kind, text = sh["type"], sh.get("text")
            if kind == "circle":
                r = float(sh.get("radius") or 30) * sx
                d.ellipse((x - r, y - r, x + r, y + r), outline=col, width=w)
                lx, ly = x + r + 10 * s, y - 14 * s
            elif kind == "box":
                x2, y2 = sh.get("x2", sh["x"] + 120) * sx, sh.get("y2", sh["y"] + 60) * sx
                d.rounded_rectangle((min(x, x2), min(y, y2), max(x, x2), max(y, y2)), int(8 * s), outline=col, width=w)
                lx, ly = min(x, x2), max(y, y2) + 8 * s
            elif kind == "arrow":
                x2, y2 = sh.get("x2", sh["x"] - 120) * sx, sh.get("y2", sh["y"] + 80) * sx
                ang = math.atan2(y - y2, x - x2)
                head = 16 * s
                bx, by = x - head * 0.8 * math.cos(ang), y - head * 0.8 * math.sin(ang)
                d.line((x2, y2, bx, by), fill=col, width=w)
                pts = [(x, y), (x - head * math.cos(ang - 0.45), y - head * math.sin(ang - 0.45)),
                       (x - head * math.cos(ang + 0.45), y - head * math.sin(ang + 0.45))]
                d.polygon(pts, fill=col)
                lx, ly = x2 - 20 * s, y2 + 8 * s
            else:
                lx, ly = x, y
                text = text or ""
            if text:
                labels.append((lx, ly, text, col))
        glow = lines.resize((W // 3, H // 3), Image.BILINEAR).filter(ImageFilter.GaussianBlur(4 * s)).resize((W, H))
        canvas = Image.alpha_composite(glow, lines)
        f = font(14.5 * s, "semibold")
        for lx, ly, text, col in labels:
            tw = int(min(f.getlength(text), 360 * s))
            ph = int(30 * s)
            pill, m = rounded_panel(tw + int(24 * s), ph, ph // 2, col, border=(255, 255, 255, 60))
            ImageDraw.Draw(pill).text((m + 12 * s, m + (ph - f.size * 1.32) / 2), text, font=f, fill=(255, 255, 255, 255))
            canvas.alpha_composite(pill, (int(max(0, min(W - pill.width, lx - m))), int(max(0, min(H - pill.height, ly - m)))))
        self.win.show(canvas, self.screen.left, self.screen.top)
        if self._timer:
            self.root.after_cancel(self._timer)
            self._timer = None
        if seconds and seconds > 0:
            self._timer = self.root.after(int(seconds * 1000), self.clear)

    def clear(self):
        self.shapes = []
        self.win.hide()


def _color(value, default=(59, 130, 246, 255)):
    if not value:
        return default
    try:
        r, g, b = tk._default_root.winfo_rgb(value)
        return (r // 256, g // 256, b // 256, 255)
    except Exception:
        return default


# =============================================================================
# The whole UI
# =============================================================================

class GlideUI:
    def __init__(self, screen, handlers: dict, cfg: dict, modes: dict, level_fn=lambda: 0.0):
        """handlers: submit(text), stop(), new_chat(), set_mode(key), toggle_ptt(), quit()"""
        self.h = handlers
        self.q = queue.Queue()
        self.root = root = tk.Tk()
        root.withdraw()
        root.protocol("WM_DELETE_WINDOW", lambda: None)
        self._prev_fg = None
        self.card_seconds = float(cfg.get("card_seconds", 2))  # messages fade out after this; only the logo stays
        self.s = s = root.winfo_fpixels("1i") / 96.0
        self.screen = screen
        self._running = False
        self._t0 = time.time()
        self._last_frame_error = None

        self.orb = Orb(root, s, level_fn)
        self.feed = Feed(root, s)
        self.tag = CursorTag(root, s)
        self.edge = EdgeGlow(root, screen, s)
        self.notes = Annotations(root, screen, s)
        self._build_textbox(cfg)
        self._build_menu(cfg, modes)

        ot = self.orb.win.top
        ot.bind("<ButtonPress-1>", self._orb_press)
        ot.bind("<B1-Motion>", self._orb_drag)
        ot.bind("<ButtonRelease-1>", self._orb_release)
        ot.bind("<Button-3>", lambda e: self.menu.tk_popup(e.x_root, e.y_root))

        root.after(30, self._pump)
        root.after(FPS_MS, self._frame)

    # --- plumbing ------------------------------------------------------------
    def post(self, fn, *args):
        """Thread-safe: run fn(*args) on the UI thread."""
        self.q.put((fn, args))

    def _pump(self):
        try:
            while True:
                fn, args = self.q.get_nowait()
                fn(*args)
        except queue.Empty:
            pass
        self.root.after(30, self._pump)

    def _frame(self):
        t = time.time() - self._t0
        try:
            self.orb.render(t)
            if self.feed.dirty or self.feed.animating():
                self.feed.render(t, *self._feed_anchor())
                self.feed.dirty = False
            self.edge.tick(t)
        except Exception as e:
            if repr(e) != self._last_frame_error:
                self._last_frame_error = repr(e)
                log.exception("frame failed")
        self.root.after(FPS_MS, self._frame)

    def _feed_anchor(self):
        """Top centre of the message stack: just below the orb, and below the text box if open."""
        top = self.orb.cy + self.orb.r + int(14 * self.s)
        if self.tb.winfo_viewable():
            top += self.tb.winfo_height() + int(10 * self.s)
        return self.orb.cx, top

    # --- orb interaction -----------------------------------------------------
    def _orb_press(self, e):
        self._drag = (e.x_root, e.y_root, self.orb.cx, self.orb.cy, False)

    def _orb_drag(self, e):
        fx, fy, ox, oy, _ = self._drag
        moved = abs(e.x_root - fx) + abs(e.y_root - fy) > 4
        self._drag = (fx, fy, ox, oy, moved or self._drag[4])
        self.orb.cx, self.orb.cy = ox + e.x_root - fx, oy + e.y_root - fy
        self.feed.dirty = True
        if self.tb.winfo_viewable():
            self.show_textbox()

    def _orb_release(self, e):
        if not self._drag[4]:
            self.toggle_textbox()

    # --- text box ------------------------------------------------------------
    def _build_textbox(self, cfg):
        s = self.s
        tb = self.tb = tk.Toplevel(self.root)
        tb.overrideredirect(True)
        tb.attributes("-topmost", True)
        tb.configure(bg="#15171d")
        tb.protocol("WM_DELETE_WINDOW", lambda: None)
        frame = tk.Frame(tb, bg="#15171d", padx=int(14 * s), pady=int(10 * s))
        frame.pack(fill="both")
        tk.Label(frame, text="abhinay.space · devXchange", bg="#15171d", fg="#8b93a7", font=("Segoe UI Semibold", 9)).pack(anchor="w")
        self.entry = tk.Entry(frame, bg="#15171d", fg="#eef0f5", insertbackground="#60a5fa", relief="flat",
                              font=("Segoe UI", 13), width=34, highlightthickness=0)
        self.entry.pack(fill="x", pady=(int(2 * s), int(4 * s)))
        tk.Label(frame, text="Enter to send  ·  Esc to close  ·  or hold Space and talk", bg="#15171d",
                 fg="#5d6475", font=("Segoe UI", 8)).pack(anchor="w")
        self.entry.bind("<Return>", self._submit_text)
        self.entry.bind("<Escape>", lambda e: self.hide_textbox())
        tb.withdraw()
        h = hwnd_of(tb)
        set_exstyle(h, add=WS_EX_TOOLWINDOW)
        round_corners(h)
        hide_from_capture(h)

    def show_textbox(self):
        fg = user32.GetForegroundWindow()
        if fg and not self._is_ours(fg):
            self._prev_fg = fg
        self.tb.update_idletasks()
        w = self.tb.winfo_reqwidth()
        x = self.orb.cx - w // 2
        y = self.orb.cy + self.orb.r + int(14 * self.s)
        self.tb.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.tb.deiconify()
        self.tb.lift()
        self.feed.dirty = True
        self.tb.after(30, lambda: (self.tb.focus_force(), self.entry.focus_set()))

    def hide_textbox(self):
        was_open = self.tb.winfo_viewable()
        self.tb.withdraw()
        self.feed.dirty = True
        if was_open:
            self.restore_focus()

    def _is_ours(self, hwnd):
        pid = ctypes.wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value == os.getpid()

    def restore_focus(self):
        """Hand keyboard focus back to the app the user was in, so the agent's keys go there and not
        to Glide (an Alt+F4 sent to a Glide window would otherwise close it)."""
        fg = user32.GetForegroundWindow()
        if fg and not self._is_ours(fg):
            return
        target = self._prev_fg if self._prev_fg and user32.IsWindow(self._prev_fg) else None
        if target is None:
            return
        user32.keybd_event(0x12, 0, 0, 0)  # Windows only lets the foreground app hand focus away; Alt unlocks it
        user32.keybd_event(0x12, 0, 2, 0)
        user32.SetForegroundWindow(target)

    def toggle_textbox(self):
        if self.tb.winfo_viewable():
            self.hide_textbox()
        else:
            self.show_textbox()

    def _submit_text(self, _e=None):
        text = self.entry.get().strip()
        self.entry.delete(0, "end")
        self.hide_textbox()
        if text:
            self.h["submit"](text)

    # --- menu ----------------------------------------------------------------
    def _build_menu(self, cfg, modes):
        self.mode_var = tk.StringVar(value=cfg["mode"])
        self.ptt_var = tk.BooleanVar(value=cfg["ptt_enabled"])
        m = self.menu = tk.Menu(self.root, tearoff=0, bg="#1b1e25", fg="#e6e8ee", activebackground="#2563eb",
                                activeforeground="#ffffff", bd=0, font=("Segoe UI", 10))
        m.add_command(label="Type a request…        Ctrl+Alt+Space", command=self.show_textbox)
        m.add_command(label="New conversation", command=lambda: self.h["new_chat"]())
        m.add_separator()
        for key, mode in modes.items():
            m.add_radiobutton(label=mode["label"], value=key, variable=self.mode_var,
                              command=lambda k=key: self.h["set_mode"](k))
        m.add_separator()
        m.add_checkbutton(label="Hold Space to talk        Ctrl+Alt+P", variable=self.ptt_var,
                          command=lambda: self.h["toggle_ptt"]())
        m.add_separator()
        m.add_command(label="Quit Glide", command=lambda: self.h["quit"]())

    # --- what the app calls --------------------------------------------------
    def status(self, state, text=None):
        self.orb.state = state if state in STATES else "idle"
        if state in BUSY and text:
            self.feed.set_status(state, text)
            if state == "acting":
                self.tag.set_label(text)
        elif state not in BUSY:
            self.feed.set_status(None, None)

    def progress(self, text):
        if self.feed.status and text:
            self.feed.set_status(self.feed.status[0], text.replace("\n", " "))

    def user_message(self, text):
        self.feed.add("user", text, ttl=self.card_seconds, replace_old=True)

    def reply(self, text):
        self.status("done")
        self.feed.add("agent", text, ttl=self.card_seconds)

    def error(self, text):
        self.status("error")
        self.feed.add("error", text, ttl=max(self.card_seconds, 4))

    def notice(self, text, seconds=5.0):
        self.feed.add("notice", text, ttl=min(seconds, self.card_seconds))

    def set_running(self, running):
        self._running = running
        self.edge.on = running
        if not running:
            self.feed.set_status(None, None)
        self.orb.win.set_click_through(running)  # never in the way of the agent's clicks
        if running:
            self.hide_textbox()
        else:
            self.tag.hide()

    def ring_move(self, x, y):
        self.tag.move(x, y)

    def draw(self, shapes, seconds, clear):
        self.notes.draw(shapes, seconds, clear)

    def clear_drawings(self):
        self.notes.clear()

    def show_review(self, action, seconds):
        self.status("waiting")
        self.feed.set_status(None, None)
        self.feed.review = Card("review", None, action[:1].upper() + action[1:], None)
        start = time.time()

        def tick():
            if self.feed.review is None:
                return
            self.feed.review.progress = max(0.0, 1 - (time.time() - start) / max(0.1, seconds))
            self.root.after(50, tick)
        tick()

    def show_approval(self, title, draft):
        """A draft the user approves with Enter or rejects with Esc; it stays until they answer."""
        self.status("waiting")
        self.feed.set_status(None, None)
        self.feed.review = Card("approve", title, draft, None)
        self.feed.dirty = True

    def hide_review(self):
        self.feed.review = None
        self.feed.dirty = True

    def set_ptt(self, on):
        self.ptt_var.set(on)

    def run(self):
        self.root.mainloop()

    def close(self):
        self.root.destroy()
