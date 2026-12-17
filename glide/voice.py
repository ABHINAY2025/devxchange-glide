"""Voice input: microphone recording (hold Space) and local Whisper transcription."""

import logging
import threading

import numpy as np
import sounddevice as sd

log = logging.getLogger("glide.voice")

RATE = 16000


class Recorder:
    """Records from the default mic between start() and stop() (push-to-talk). Caps at max_s."""

    def __init__(self, max_s=90.0):
        self.max_blocks = int(max_s / 0.05)
        self.recording = False
        self.level = 0.0
        self._chunks = []
        self._stream = None
        self._lock = threading.Lock()

    def start(self):
        with self._lock:
            if self.recording:
                return
            self._chunks = []
            self._stream = sd.InputStream(samplerate=RATE, channels=1, dtype="float32",
                                          blocksize=int(RATE * 0.05), callback=self._cb)
            self._stream.start()
            self.recording = True

    def _cb(self, indata, frames, t, status):
        block = indata[:, 0].copy()
        self.level = float(np.sqrt(np.mean(block ** 2)))  # drives the orb's listening ring
        if len(self._chunks) < self.max_blocks:
            self._chunks.append(block)

    def stop(self):
        with self._lock:
            if not self.recording:
                return None
            self.recording = False
            self.level = 0.0
            try:
                self._stream.stop()
                self._stream.close()
            finally:
                self._stream = None
            if not self._chunks:
                return None
            return np.concatenate(self._chunks)


VOCAB = ("Instructions for a computer assistant: open Teams, WhatsApp, Chrome, CapCut, Paint, Notepad, "
         "File Explorer, Settings, YouTube, Gmail, Excel, Word, PowerPoint, Outlook. Send a message, reply, "
         "trim the video, play 2048, close the window.")


class Transcriber:
    def __init__(self, model_name="base.en", language="en"):
        self.model_name = model_name
        self.language = language
        self._model = None
        self._lock = threading.Lock()

    def load(self):
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel  # heavy import, keep it lazy
                log.info("loading whisper model %s", self.model_name)
                self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
        return self._model

    def transcribe(self, audio, context="") -> str:
        if audio is None or len(audio) < RATE * 0.3:
            return ""
        model = self.load()
        # Biasing whisper with likely words (app names, the user's recent instructions) fixes most
        # mishearings of names like "CapCut" or a contact the user just mentioned.
        prompt = f"{VOCAB} {context}".strip()[-800:]
        segments, _ = model.transcribe(audio, language=self.language, beam_size=1, vad_filter=True,
                                       initial_prompt=prompt, condition_on_previous_text=False)
        return " ".join(s.text.strip() for s in segments).strip()
