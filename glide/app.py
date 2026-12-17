"""Wires the orb, voice, keyboard hook and agent together."""

import logging
import os
import queue
import sys
import threading
import time

from pynput import keyboard

from .actions import Executor
from .agent import SPOKEN_PREFIX, Agent, redact
from .config import LOG_PATH, MODES, load_config, save_config
from .keys import KeyHook
from .screen import Screen, make_dpi_aware
from .ui import GlideUI
from .voice import Recorder, Transcriber

log = logging.getLogger("glide")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")


class App:
    def __init__(self):
        make_dpi_aware()
        logging.basicConfig(filename=LOG_PATH, level=logging.INFO,
                            format="%(asctime)s %(name)s %(levelname)s %(message)s")
        self.cfg = load_config()
        self.screen = Screen(self.cfg["frame_edge"])
        log.info("screen %sx%s -> frames %sx%s, mode %s", self.screen.width, self.screen.height,
                 self.screen.shot_w, self.screen.shot_h, self.cfg["mode"])

        self.recorder = Recorder()
        self.ui = GlideUI(self.screen, {
            "submit": self.submit, "stop": self.stop, "new_chat": self.new_chat,
            "set_mode": self.set_mode, "toggle_ptt": self.toggle_ptt,
            "quit": self.quit,
        }, self.cfg, MODES, level_fn=lambda: self.recorder.level)

        self.executor = Executor(self.screen, glide_ms=self.cfg["glide_ms"],
                                 on_cursor=lambda x, y, label: self.ui.post(self.ui.ring_move, x, y))
        self.agent = Agent(self.cfg, self.screen, self.executor, emit=self._on_agent,
                           review=self._review, draw=lambda *a: self.ui.post(self.ui.draw, *a),
                           approve=self._approve)
        self.transcriber = Transcriber(self.cfg["whisper_model"], self.cfg["whisper_language"])
        self.review_cancel = threading.Event()
        self.recent = []  # the last few instructions, as hints for speech recognition
        self.reviewing = False
        self.approving = False
        self.approve_event = threading.Event()

        # Voice work runs on one thread, in order: start -> finish.
        self.voice_q = queue.Queue()
        threading.Thread(target=self._voice_worker, daemon=True).start()
        threading.Thread(target=self._preload_whisper, daemon=True).start()

        self.keys = KeyHook(
            self.cfg["ptt_hold_ms"],
            on_hold=self._on_hold,
            on_release=lambda: self.voice_q.put("finish"),
            on_esc=self._on_esc,
            on_double_esc=lambda: self.ui.post(self.stop),
            enabled=lambda: self.cfg["ptt_enabled"],
            swallow_esc=lambda: self.reviewing or self.approving,
            on_enter=self.approve_event.set,
            swallow_enter=lambda: self.approving,
        )
        self.keys.start()
        self.hotkeys = keyboard.GlobalHotKeys({
            self.cfg["hotkey_text"]: lambda: self.ui.post(self.ui.toggle_textbox),
            self.cfg["hotkey_stop"]: lambda: self.ui.post(self.stop),
            self.cfg["hotkey_ptt_toggle"]: lambda: self.ui.post(self.toggle_ptt),
        })
        self.hotkeys.start()

        hint = "Hold Space and talk, or click me to type." if self.cfg["ptt_enabled"] else "Click me to type."
        self.ui.notice(f"Glide is ready · {MODES[self.cfg['mode']]['label']}. {hint}", 7)

    def _preload_whisper(self):
        try:
            self.transcriber.load()
        except Exception:
            log.exception("whisper preload failed")

    # --- instructions --------------------------------------------------------
    def submit(self, text, spoken=False):
        self.ui.user_message(text)
        self.recent.append(text)
        del self.recent[:-3]
        if spoken:
            text = SPOKEN_PREFIX + text
        if self.agent.running:
            self.agent.stop("Switching to your new instruction.")
            threading.Thread(target=self._start_after_stop, args=(text,), daemon=True).start()
        else:
            self.agent.start(text)

    def _start_after_stop(self, text):
        self.agent.join()
        self.ui.post(self.agent.start, text)

    def stop(self):
        self.review_cancel.set()
        self.agent.stop("Stopped.")
        self.ui.post(self.ui.clear_drawings)

    def new_chat(self):
        self.stop()
        self.agent.join()
        self.agent.reset()
        self.ui.status("idle")
        self.ui.notice("New conversation. Hold Space and tell me what to do.", 5)

    # --- voice ---------------------------------------------------------------
    def _on_hold(self):
        """Space is being held: interrupt whatever is happening and listen."""
        self.voice_q.put("start")
        if self.agent.running:
            self.agent.stop("Listening to you.")
        self.ui.post(self.ui.status, "listening", "Listening… release Space to send")

    def _voice_worker(self):
        while True:
            op = self.voice_q.get()
            try:
                if op == "start":
                    self.recorder.start()
                elif op == "finish":
                    self._finish_listening()
            except Exception as e:
                log.exception("voice %s failed", op)
                self.ui.post(self.ui.error, f"Microphone problem: {e}")

    def _finish_listening(self):
        audio = self.recorder.stop()
        self.ui.post(self.ui.status, "transcribing", "Got it…")
        t0 = time.time()
        text = self.transcriber.transcribe(audio, context=" ".join(self.recent))
        log.info("heard %.1fs of audio in %.1fs: %r", 0 if audio is None else len(audio) / 16000,
                 time.time() - t0, redact(text))
        if text:
            self.ui.post(self.submit, text, True)
        else:
            self.ui.post(self.ui.status, "idle")
            self.ui.post(self.ui.notice, "Didn't catch that. Hold Space while you talk.", 4)

    def _on_esc(self):
        if self.reviewing or self.approving:
            self.review_cancel.set()

    def toggle_ptt(self):
        self.cfg["ptt_enabled"] = not self.cfg["ptt_enabled"]
        save_config(self.cfg)
        self.ui.set_ptt(self.cfg["ptt_enabled"])
        self.ui.notice("Hold Space to talk: on." if self.cfg["ptt_enabled"]
                       else "Hold Space to talk: off. Click the orb to type.", 4)

    def set_mode(self, key):
        self.cfg["mode"] = key
        save_config(self.cfg)
        self.ui.notice(f"Mode: {MODES[key]['label']}", 3)

    # --- agent callbacks (worker thread) -------------------------------------
    def _on_agent(self, kind, *data):
        ui = self.ui
        if kind == "status":
            state, text = data
            ui.post(ui.status, state, text)
            if state == "stopped":
                ui.post(ui.notice, text or "Stopped.", 6)
        elif kind == "progress":
            ui.post(ui.progress, data[0])
        elif kind == "reply":
            ui.post(ui.reply, data[0])
        elif kind == "error":
            ui.post(ui.error, data[0])
        elif kind == "running":
            ui.post(ui.set_running, data[0])

    def _review(self, action, seconds, stop_event):
        """Announce a sensitive action and wait; going ahead unless the user cancels."""
        self.review_cancel.clear()
        self.reviewing = True
        try:
            self.ui.post(self.ui.show_review, action, seconds)
            end = time.time() + seconds
            while time.time() < end:
                if stop_event.is_set() or self.review_cancel.is_set():
                    return False
                time.sleep(0.05)
            return True
        finally:
            self.reviewing = False
            self.ui.post(self.ui.hide_review)

    def _approve(self, title, draft, stop_event, timeout=180):
        """Show a draft and wait for Enter (approve) or Esc (reject). No answer within 3 minutes means no."""
        self.review_cancel.clear()
        self.approve_event.clear()
        self.approving = True
        try:
            self.ui.post(self.ui.show_approval, title, draft)
            end = time.time() + timeout
            while time.time() < end:
                if stop_event.is_set() or self.review_cancel.is_set():
                    return False
                if self.approve_event.is_set():
                    return True
                time.sleep(0.05)
            return False
        finally:
            self.approving = False
            self.ui.post(self.ui.hide_review)

    def quit(self):
        self.stop()
        self.keys.stop()
        self.hotkeys.stop()
        self.ui.close()
        sys.exit(0)

    def run(self):
        self.ui.run()


def main():
    App().run()
