"""Settings. Defaults live here; override any of them in config.json next to run.py."""

import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "config.json")
LOG_PATH = os.path.join(ROOT, "glide.log")

# Speed modes, switchable from the orb's right-click menu.
MODES = {
    "fast":    {"label": "Fast · Sonnet 5.5",    "model": "claude-sonnet-5-5", "effort": "low"},
    "fastest": {"label": "Fastest · Haiku 5.5",  "model": "claude-haiku-5-5",  "effort": "low"},
    "smart":   {"label": "Smart · Opus 5.5",     "model": "claude-opus-5-5",   "effort": "medium"},
}

DEFAULTS = {
    "mode": "fast",
    "max_turns": 80,               # safety cap on model round-trips per instruction
    # Vision
    "frame_edge": 1280,            # long edge of frames sent to Claude (1280 -> 720p on a 16:9 screen)
    "capture_fps": 5,              # background capture rate, used to spot when the screen has settled
    "settle_max_s": 1.5,           # longest wait for the screen to stop changing after actions
    # Cursor
    "glide_ms": 160,               # how long the cursor takes to glide to a target
    "takeover_px": 24,             # move the mouse more than this and the agent stops
    # Sensitive actions: announce, then go ahead unless cancelled within this many seconds
    "review_seconds": 2,
    "card_seconds": 2,
    "confirm_posts": False,        # True: show posts/emails Glide wrote and wait for Enter before sending             # message cards fade out after this many seconds; only the logo stays
    # Voice: hold Space to talk, release to send
    "ptt_enabled": True,
    "ptt_hold_ms": 220,            # a Space press shorter than this is a normal space
    "whisper_model": "small.en",    # tiny.en | base.en | small.en | (multilingual: base, small ...)
    "whisper_language": "en",      # null for auto-detect with a multilingual model
    # Global hotkeys (pynput syntax)
    "hotkey_text": "<ctrl>+<alt>+<space>",
    "hotkey_stop": "<ctrl>+<alt>+x",
    "hotkey_ptt_toggle": "<ctrl>+<alt>+p",
}


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    if cfg["mode"] not in MODES:
        cfg["mode"] = DEFAULTS["mode"]
    return cfg


def save_config(cfg: dict) -> None:
    changed = {k: v for k, v in cfg.items() if DEFAULTS.get(k) != v}
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(changed, f, indent=2)
