"""Regression & sanity checks for Windows Dictation. Run: python test_regression.py"""
import threading

import numpy as np

from settings import (
    DEFAULT_GROQ_CLEANUP,
    DEFAULT_OPENROUTER_CLEANUP,
    DEFAULT_OPENROUTER_STT,
    normalize_hotkey,
    to_groq_cleanup_model,
    to_groq_stt_model,
    to_openrouter_cleanup_model,
    to_openrouter_stt_model,
)
from ui import build_combo, keysym_part


def test_normalize_hotkey() -> None:
    assert normalize_hotkey("ctrl + space") == "ctrl+space"
    assert normalize_hotkey("Control + Space") == "ctrl+space"
    assert normalize_hotkey("space+ctrl") == "ctrl+space"
    assert normalize_hotkey("ctrl+space") == "ctrl+space"
    assert normalize_hotkey("") == "ctrl+alt+space"
    assert normalize_hotkey("alt+f2") == "alt+f2"


def test_model_mapping() -> None:
    from groq_client import _strip_reasoning_and_quotes
    from settings import CLEANUP_SYSTEM_PROMPT

    # Groq models strip prefix and auto-migrate deprecated Llama 3.x slugs
    assert to_groq_stt_model("groq/whisper-large-v3-turbo") == "whisper-large-v3-turbo"
    assert to_groq_stt_model("openai/whisper-large-v3") == "whisper-large-v3"
    assert to_groq_cleanup_model("groq/llama-3.1-8b") == DEFAULT_GROQ_CLEANUP
    assert to_groq_cleanup_model("groq/llama-3.1-8b-instant") == "openai/gpt-oss-20b"
    assert to_groq_cleanup_model("llama-3.3-70b-versatile") == "openai/gpt-oss-120b"
    assert to_groq_cleanup_model("meta-llama/llama-3.1-8b-instruct") == DEFAULT_GROQ_CLEANUP
    assert to_groq_cleanup_model("openai/gpt-oss-20b") == "openai/gpt-oss-20b"
    assert to_groq_cleanup_model("qwen/qwen3-32b") == "qwen/qwen3-32b"

    # Prompt explicitly covers self-corrections & reasoning tags are stripped
    assert "SELF-CORRECTIONS" in CLEANUP_SYSTEM_PROMPT
    assert _strip_reasoning_and_quotes("<think>fix date</think>\nToday is 22-12-2026.", "raw") == "Today is 22-12-2026."
    assert _strip_reasoning_and_quotes('"Hello world."', "hello world") == "Hello world."

    # OpenRouter NEVER receives invalid "groq/..." model slugs
    assert to_openrouter_stt_model("groq/whisper-large-v3-turbo") == DEFAULT_OPENROUTER_STT
    assert to_openrouter_stt_model("whisper-large-v3") == "openai/whisper-large-v3"
    assert to_openrouter_cleanup_model("groq/llama-3.1-8b-instant") == DEFAULT_OPENROUTER_CLEANUP
    assert to_openrouter_cleanup_model("groq/llama-3.1-8b") == DEFAULT_OPENROUTER_CLEANUP
    assert to_openrouter_cleanup_model("llama-3.3-70b-versatile") == "meta-llama/llama-3.3-70b-instruct"
    assert to_openrouter_cleanup_model("google/gemini-2.0-flash-001") == "google/gemini-2.0-flash-001"


def test_capture_mapping() -> None:
    assert keysym_part("Control_L") == ("mod", "ctrl")
    assert keysym_part("Control_R") == ("mod", "ctrl")
    assert keysym_part("Alt_L") == ("mod", "alt")
    assert keysym_part("Shift_L") == ("mod", "shift")
    assert keysym_part("space") == ("key", "space")
    assert keysym_part("Escape") == ("key", "escape")
    assert keysym_part("a") == ("key", "a")
    assert keysym_part("F2") == ("key", "f2")
    assert keysym_part("Caps_Lock") == (None, None)
    assert build_combo({"ctrl"}, "space") == "ctrl+space"
    assert build_combo({"shift", "ctrl"}, "a") == "ctrl+shift+a"
    assert build_combo(set(), "f2") == "f2"


def test_hotkey_tokens_and_vk_normalization() -> None:
    from main import _normalize_key_token, parse_hotkey_keys, parse_hotkey_tokens
    from pynput import keyboard

    for text in ("ctrl+space", "ctrl + space"):
        mods, regular = parse_hotkey_keys(text)
        assert mods == {"ctrl"}, text
        assert keyboard.Key.space in regular, text

    mods_t, reg_t = parse_hotkey_tokens("ctrl+alt+space")
    assert mods_t == {"ctrl", "alt"} and reg_t == {"space"}
    # Ctrl+A produces vk=0x41 even when char is '\x01' on Windows
    fake_ctrl_a = keyboard.KeyCode(vk=0x41, char="\x01")
    assert _normalize_key_token(fake_ctrl_a) == "a"
    assert _normalize_key_token(keyboard.Key.alt_gr) == "alt"
    # Raw modifier VKs also normalize cleanly
    assert _normalize_key_token(keyboard.KeyCode.from_vk(0xA2)) == "ctrl"
    assert _normalize_key_token(keyboard.KeyCode.from_vk(0xA3)) == "ctrl"
    assert _normalize_key_token(keyboard.KeyCode.from_vk(0x11)) == "ctrl"
    assert _normalize_key_token(keyboard.KeyCode.from_vk(0x20)) == "space"


def test_smart_spacing() -> None:
    from main import apply_smart_spacing

    assert apply_smart_spacing("second part.", True, True, 4.0, ".") == " second part."
    assert apply_smart_spacing("world", True, True, 2.0, "hello") == " world"
    assert apply_smart_spacing("!", True, True, 2.0, "hello") == "!"
    assert apply_smart_spacing("next", True, True, 2.0, " ") == "next"
    assert apply_smart_spacing("next", True, False, 2.0, ".") == "next"
    assert apply_smart_spacing("next", True, True, 999.0, ".") == "next"
    assert apply_smart_spacing("next", False, True, 2.0, ".") == "next"


def test_groq_model_prefix() -> None:
    from main import _groq_model

    assert _groq_model("groq/whisper-large-v3-turbo") == "whisper-large-v3-turbo"
    assert _groq_model("whisper-large-v3-turbo") == "whisper-large-v3-turbo"


def test_recorder_stop_and_level() -> None:
    from audio_recorder import AudioRecorder

    rec = AudioRecorder()
    rec._callback(np.zeros((128, 1), dtype=np.float32), 128, None, "")
    assert rec.level == 0.0
    assert rec.duration_seconds > 0
    rec._callback(np.full((128, 1), 0.5, dtype=np.float32), 128, None, "")
    assert rec.level > 0.5
    loud = rec.level
    rec._callback(np.zeros((128, 1), dtype=np.float32), 128, None, "")
    assert 0 < rec.level < loud
    path = rec.stop()
    try:
        assert path.exists() and path.stat().st_size > 0
        assert rec.level == 0.0
        assert rec.duration_seconds == 0.0
    finally:
        path.unlink(missing_ok=True)


def test_toggle_does_not_deadlock() -> None:
    from main import DictationApp

    app = object.__new__(DictationApp)
    app.lock = threading.RLock()
    app.recording = False
    app.paused = False
    app.recorder = type(
        "R", (), {"start": lambda self: None, "stop": lambda self: None, "duration_seconds": 1.0}
    )()
    app.notch = type(
        "N",
        (),
        {
            "set_state": lambda self, s="idle", msg="": None,
            "start": lambda self: None,
            "close": lambda self: None,
        },
    )()
    app.icon = None

    errors = []

    def run() -> None:
        try:
            app._handle_press("toggle")
            assert app.recording
            app._handle_press("toggle")
            assert not app.recording
            app._handle_release()
        except Exception as e:
            errors.append(e)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout=5)
    assert not t.is_alive(), "toggle path deadlocked"
    assert not errors, errors


def test_notch_helpers_and_render() -> None:
    from notch import (
        STATES,
        approach_size,
        breath_factor,
        click_or_drag,
        lerp_color,
        notch_polygon,
        render_notch_image,
        wave_heights,
    )

    assert set(STATES) == {"idle", "hover", "listening", "processing", "done", "error", "paused"}
    assert lerp_color("#000000", "#ffffff", 0.0) == "#000000"
    assert lerp_color("#000000", "#ffffff", 1.0) == "#ffffff"
    poly = notch_polygon(120, 0, 150, 34, 14, 10)
    assert len(poly) >= 20
    assert poly[0][1] == 0.0 and poly[-1][1] == 0.0  # flush top-edge ears

    silent = wave_heights(0.0, 1.0)
    assert len(silent) == 9 and all(1.8 <= h <= 4.0 for h in silent)
    loud = wave_heights(1.0, 1.0)
    assert len(loud) == 9 and all(1.8 <= h <= 14.0 for h in loud) and len(set(round(h, 1) for h in loud)) > 3
    assert 0.0 <= breath_factor(0.0) <= 1.0 and breath_factor(0.0) != breath_factor(1.0)

    cur = (92.0, 16.0)
    for _ in range(40):
        cur = approach_size(cur, (204.0, 38.0), dt=0.016)
    assert cur == (204.0, 38.0)

    assert click_or_drag((0, 0), (2, 2), 0.1) == "click"
    assert click_or_drag((0, 0), (30, 0), 0.1) == "drag"
    assert click_or_drag((0, 0), (1, 1), 1.5) == "drag"

    # Smoke-test RGBA rendering for every state
    for state in ("idle", "listening", "processing", "done", "error", "paused"):
        spec = STATES[state]
        img = render_notch_image(
            260, 66, spec["size"][0], spec["size"][1], spec["radius"], spec["ear"],
            state, 1.2, 0.7 if state == "listening" else 0.0, 1.0 if state == "idle" else 0.0, 1.0,
            error_text="No API key" if state == "error" else "",
        )
        assert img.mode == "RGBA" and img.size == (260, 66)
        assert img.getchannel("A").getextrema()[1] > 200  # opaque notch body present


def test_injector_safety() -> None:
    import text_injector

    # Ensure no Ctrl+C or Esc blind send helpers exist
    assert not hasattr(text_injector, "_is_browser")
    # Ensure full 64-bit safe GlobalFree signature is set
    assert text_injector.kernel32.GlobalFree.argtypes is not None
    assert text_injector.kernel32.GlobalSize.argtypes is not None
    # Terminal detection sanity
    assert text_injector.is_terminal_window(0, "Command Prompt")
    assert text_injector.is_terminal_window(0, "Windows PowerShell")
    assert text_injector.is_terminal_window(0, "opencode - project")
    assert not text_injector.is_terminal_window(0, "Notepad")


def test_pynput_listener_survives_ctypes_isolation() -> None:
    import time
    from main import DictationApp

    app = object.__new__(DictationApp)
    app.settings = {"hotkey": "ctrl+space", "trigger_mode": "toggle"}
    app.paused = False
    app.recording = False
    app.listener = None
    app._pressed_tokens = set()
    app.lock = threading.RLock()
    app.start_listener()
    try:
        time.sleep(0.25)
        assert app.listener is not None and app.listener.is_alive(), (
            "pynput keyboard listener died (likely ctypes.windll argtypes collision)"
        )
    finally:
        app.stop_listener()


def test_vocabulary_styles_and_history() -> None:
    from collections import deque
    from main import DictationApp
    from settings import (
        build_cleanup_prompt,
        normalize_vocabulary,
        vocabulary_prompt,
    )

    terms = normalize_vocabulary("NotchVoice, Nirav Panchal\nnotchvoice; OpenCode, ")
    assert terms == ["NotchVoice", "Nirav Panchal", "OpenCode"]
    vp = vocabulary_prompt("NotchVoice, OpenCode")
    assert "NotchVoice" in vp and "OpenCode" in vp

    p_concise = build_cleanup_prompt("concise", "NotchVoice")
    assert "crisp" in p_concise.lower() and "NotchVoice" in p_concise
    p_formal = build_cleanup_prompt("formal", "")
    assert "professional" in p_formal.lower()

    # History keeps only the last 3 unique consecutive dictations
    app = object.__new__(DictationApp)
    app.lock = threading.RLock()
    app._history = deque(maxlen=3)
    app.record_history("one")
    app.record_history("one")  # duplicate ignored
    app.record_history("two")
    app.record_history("three")
    app.record_history("four")
    assert app.get_history() == ["four", "three", "two"]


def test_settings_ui_tabs_and_controls() -> None:
    from ui import SettingsUI, ToggleSwitch

    ui = SettingsUI(lambda s: None, history=["First sample", "Second sample", "Third sample"])
    try:
        ui.root.withdraw()
        ui.root.update_idletasks()
        found = []

        def walk(node):
            if isinstance(node, ToggleSwitch):
                found.append(node)
            for ch in node.winfo_children():
                walk(ch)

        walk(ui.root)
        assert len(found) == 4, len(found)
        for tab in ("general", "models", "dictionary"):
            ui._switch_tab(tab)
            ui.root.update_idletasks()
        # Ensure window stays compact and balanced
        assert ui.root.winfo_reqwidth() <= 680 and ui.root.winfo_reqheight() <= 620, (
            ui.root.winfo_reqwidth(),
            ui.root.winfo_reqheight(),
        )
        ui.vocab_text.insert("1.0", "NotchVoice, OpenCode")
        ui._update_vocab_count()
        assert ui.vocab_count.cget("text") == "2 terms"
    finally:
        ui.root.destroy()


if __name__ == "__main__":
    test_normalize_hotkey()
    test_model_mapping()
    test_capture_mapping()
    test_hotkey_tokens_and_vk_normalization()
    test_smart_spacing()
    test_groq_model_prefix()
    test_recorder_stop_and_level()
    test_toggle_does_not_deadlock()
    test_notch_helpers_and_render()
    test_injector_safety()
    test_pynput_listener_survives_ctypes_isolation()
    test_vocabulary_styles_and_history()
    test_settings_ui_tabs_and_controls()
    print("test_regression: all checks passed")
