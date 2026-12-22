# NotchVoice

A sleek, lightweight **Windows voice dictation desktop app** featuring a native MacBook-style top screen notch, Groq Whisper speech-to-text, AI grammar & self-correction cleanup, OpenRouter fallback, and lossless clipboard pasting.

## Features

- **Native Top-Bezel Screen Notch** — True per-pixel alpha Win32 layered window (`UpdateLayeredWindow`) with concave ears, soft drop shadow, 60 fps spring transitions, 9-bar voice-reactive waveform, horizontal drag, hover reveal, and zero focus theft.
- **Lossless Multi-Part Dictation** — Never sends `Ctrl+C` or `Esc` into CMD, Windows Terminal, OpenCode, or browsers. Previously pasted images and typed text stay intact, with smart spacing between chunks.
- **Full Clipboard Preservation** — Snapshots and restores text, DIB/PNG images, dropped files, HTML, and RTF across `Ctrl+V` pastes using 64-bit-safe Win32 `ctypes` and `OpenClipboard` retries.
- **Self-Correction & Style Presets** — Automatically removes filler words and resolves mid-sentence corrections (`"no no"`, `"wait"`, `"actually"`, `"sorry"`). Choose between **Natural**, **Concise**, **Formal**, or **Raw** from Settings or the notch right-click menu.
- **Custom Vocabulary / Dictionary** — Add names, brands, or technical terms so both Whisper and the cleanup LLM spell them accurately every time.
- **Cancel with `Esc`** — Discard an active take instantly without transcribing or pasting.
- **Recent History (Last 3)** — Lightweight in-memory buffer accessible from the notch right-click menu and Settings to re-copy your last 3 dictations.
- **Resilient Cloud Pipeline** — Primary **Groq** (`whisper-large-v3-turbo` + `openai/gpt-oss-20b` with automatic live-model discovery on `404`), automatic **OpenRouter** fallback, retry/backoff, and deduplicated notifications (no toast spam).
- **Modern Dark Settings UI** — Three clean tabs (`General`, `AI & Models`, `Dictionary & Recent`), pill segmented controls, custom toggle switches, live hotkey capture, and built-in **Test API Keys** button.

## Quick Start

See **[SETUP.txt](SETUP.txt)** for the complete step-by-step guide.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python main.py
```

Click the top screen notch to open **Settings**, add your free [Groq API key](https://console.groq.com/keys) (and optional [OpenRouter key](https://openrouter.ai/keys)), press **Test API Keys**, and hit **Save Changes**.

## Build Standalone EXE

```powershell
pip install pyinstaller
python build_exe.py
```

Output: `dist/NotchVoice.exe`.

## Controls

| Action | Shortcut / Gesture |
|--------|--------------------|
| Dictate (default) | `Ctrl+Alt+Space` (configurable, Hold or Toggle) |
| Cancel recording | `Esc` while listening |
| Open Settings | Left-click notch or tray icon |
| Switch Style / Copy Recent | Right-click notch |
| Move notch | Drag horizontally along top screen edge |
| Re-center notch | Right-click notch → **Center Notch** |

## Project Structure

```text
NotchVoice/
├── main.py              # Entry point, tray icon, single-instance guard, hotkeys, pipeline
├── notch.py             # Native Win32 anti-aliased top-bezel screen notch
├── ui.py                # Dark obsidian tabbed Settings control center
├── audio_recorder.py    # Thread-safe 16 kHz mono WAV recorder + RMS/peak meter
├── groq_client.py       # Groq STT & cleanup client with 404 model auto-discovery
├── openrouter_client.py # OpenRouter STT & cleanup fallback client
├── text_injector.py     # Multi-format clipboard preservation + SendInput Unicode paste
├── settings.py          # Atomic JSON config, model migration, style/vocabulary prompts
├── autostart.py         # Windows Startup shortcut helper
├── build_exe.py         # PyInstaller standalone EXE builder
├── test_regression.py   # Regression & rendering test suite
├── requirements.txt
├── .env.example
├── SETUP.txt            # Beginner-friendly Windows setup guide
└── LICENSE              # MIT
```

## Run Checks

```powershell
python test_regression.py
```

## License

MIT — see [LICENSE](LICENSE).
