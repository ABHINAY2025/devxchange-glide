<p align="center">
  <img src="docs/mascot.png" width="120" alt="devXchange Glide mascot">
</p>

<h1 align="center">devXchange Glide</h1>

<p align="center">
  A voice-driven desktop agent for Windows. Hold <b>Space</b>, say what you want, let go,
  and Claude drives your real mouse and keyboard to do it while you watch.
</p>

<p align="center">
  <img src="docs/preview.png" alt="Glide's mascot orb, message cards and states">
</p>

Glide lives as a small floating mascot at the top of your screen. Tell it "open Teams and text Priya hello",
"make a portfolio site from my resume" or "trim this clip to 4 seconds in CapCut", and it does the work
in your real apps. Move the mouse or start talking and it stops at once.

## Features

- **Hold Space to talk:** speech-to-text runs locally with Whisper, and a quick tap still types a space.
- **Live screen loop:** it watches the screen at 1280×720, acts, and looks again as soon as the screen settles.
- **Direct routes instead of clicking around:**
  - `open_app` launches any installed app, website, file, folder or Settings page instantly.
  - `focus_window` jumps to an open window by name.
  - Claude has a keyboard-shortcut cheat sheet and is told to prefer shortcuts.
- **File work without the screen:** `find_files`, `read_file` (PDF, Word, Excel, PowerPoint, text and code) and `write_file`. Building a web page from your resume takes seconds, not minutes of scrolling and typing.
- **Fast typing:** long text is pasted instantly, and your clipboard is restored afterwards.
- **Shows you things:** ask "where's the export button?" and it circles it on screen.
- **You stay in control:** moving the mouse takes over, holding Space interrupts, and destructive steps get a short countdown you can cancel.

## Requirements

- Windows 10 (version 2004 or later) or Windows 11
- Python 3.10 or later
- A microphone, for voice. Typing works without one.
- A Claude API account ([platform.claude.com](https://platform.claude.com))

## Setup

```powershell
git clone https://github.com/ABHINAY2025/devxchange-glide.git
cd devxchange-glide
pip install -r requirements.txt
```

Sign in to the Claude API. The browser sign-in needs no key:

```powershell
ant auth login            # Anthropic CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

Or use an API key instead:

```powershell
setx ANTHROPIC_API_KEY "your-key"    # then open a new terminal
```

The first time you talk, Glide downloads the Whisper `small.en` speech model (~480 MB).

## Run

`python run.py` shows errors in the terminal. `Glide.bat` starts it with no console window.

| Do this | To |
|---|---|
| **Hold Space**, talk, **release** | Give an instruction |
| Hold Space while it's working | Interrupt it and say something new |
| Move the mouse | Take over. It stops right away. |
| Esc twice, or `Ctrl+Alt+X` | Stop |
| Click the mascot, or `Ctrl+Alt+Space` | Type an instruction instead |
| Right-click the mascot | Speed mode, new conversation, Space-to-talk on/off, quit |
| `Ctrl+Alt+P` | Turn Space-to-talk off and on (for games or long typing) |

The conversation carries on ("now save it to the desktop") until you choose **New conversation**.

**What the mascot shows:**
- It floats while idle, its rainbow arcs spin while it thinks, and ripples spread while it clicks and types.
- Its glow is red while it listens, amber during a countdown, and green when it's done.
- Replies appear as small two-line cards under it and fade after 2 seconds.

## Speed modes

| Mode | Model | Use for |
|---|---|---|
| **Fast** (default) | Claude Sonnet 5.5, low effort | Everyday tasks |
| **Fastest** | Claude Haiku 5.5, low effort | Quick, simple steps; cheapest |
| **Smart** | Claude Opus 5.5, medium effort | Long or fiddly tasks where accuracy matters most |

## How it works

1. A background thread captures the primary monitor. Each step sends Claude one settled 1280×720 frame: about 1,200 image tokens, against about 2,700 at 1080p.
2. Claude replies with a batch of actions, through the [computer-use toolset](https://platform.claude.com/docs) plus Glide's own tools. Glide runs each action as soon as it arrives.
3. When the screen stops changing, the newest frame goes back with the results, so Claude never spends a turn just looking.
4. That repeats until the task is done, then a short reply appears under the mascot.

Glide's own windows are hidden from the frames it captures, and they let clicks pass through, so Claude never sees or clicks them.

## Safety and privacy

**Glide drives your real PC, not a sandbox.** It's meant to be watched. For unattended use, run it in a virtual machine.

- **Hands-free by design:** messages and social posts you ask for (LinkedIn, X and others) go straight out, with no key press needed, so people who can't type can use it. Glide writes the post, publishes it, and tells you what it posted. To review drafts first, set `"confirm_posts": true`, and Glide will wait for Enter (approve) or Esc (cancel).
- **Destructive steps get a countdown:** a 2-second "About to…" card comes first before deleting files, emptying the Recycle Bin, paying, installing, changing system settings, replacing a file. Esc cancels just that step.
- **Instant takeover:** moving the mouse more than 24 px stops it, even mid-thought.
- **File tools:** they can read any local folder.
  - Credential stores and app data (`.ssh`, `.aws`, AppData) and secret-looking files (`.env`, keys) are off limits.
  - Nothing is written into Windows or Program Files, and no executable or script is ever written.
- **Launching:** `open_app` won't run scripts or installers, or programs from outside Program Files and Windows.
- **Prompt injection:** on-screen text is treated as data, not instructions.
- **Privacy:**
  - While a task runs, screen frames and any files Claude reads go to the Claude API.
  - Audio never leaves your PC; only the transcribed text is sent.
  - `glide.log` stays local, with passwords masked. Don't share it: it records your instructions.

## Settings

Create `config.json` next to `run.py` with any of these (defaults shown):

```json
{
  "mode": "fast",
  "frame_edge": 1280,
  "capture_fps": 5,
  "settle_max_s": 1.5,
  "review_seconds": 2,
  "card_seconds": 2,
  "confirm_posts": false,
  "glide_ms": 160,
  "takeover_px": 24,
  "ptt_enabled": true,
  "ptt_hold_ms": 220,
  "whisper_model": "small.en",
  "whisper_language": "en",
  "max_turns": 80
}
```

- **`frame_edge`:** `1024` gives faster steps. Raise it to `1600` or more if it misclicks small targets.
- **`card_seconds`:** how long reply cards stay on screen.
- **`confirm_posts`:** show posts and emails Glide wrote, and wait for your approval before sending.
- **`whisper_model`:** `base.en` is faster but less accurate. For other languages, use `small` with `"whisper_language": null`.

## Limits

- Each step waits on a Claude response, about 2–4 s. Claude takes screen frames as images, not a live video stream.
- It only works on the primary monitor, and it can't click Windows admin (UAC) prompts.
- `GLIDE_SHOW_IN_CAPTURE=1` makes Glide visible to screen recorders, for demo videos.

## Project layout

```
run.py              entry point
glide/app.py        wires the UI, voice, hotkeys and agent together
glide/agent.py      the Claude loop, system prompt and tools
glide/actions.py    mouse and keyboard (SendInput), typing and pasting
glide/apps.py       instant app launching and window switching
glide/files.py      find_files / read_file / write_file
glide/screen.py     capture and the settle detector
glide/ui.py         mascot orb, message cards, cursor ring and overlays
glide/layered.py    per-pixel-alpha overlay windows
glide/keys.py       hold-Space push-to-talk hook
glide/voice.py      microphone and local Whisper
```

## Contributing

Issues and pull requests are welcome. Please include `glide.log` excerpts only after removing anything personal.

## License

[MIT](LICENSE). The devXchange mascot artwork in `docs/` and `glide/assets/` is part of the devXchange brand by [abhinay.space](https://abhinay.space).
