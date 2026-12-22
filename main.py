import ctypes
import sys
import threading
import time
import traceback
from collections import deque
from pathlib import Path
from typing import Deque, Dict, List, Optional, Set, Tuple

import pystray
from PIL import Image, ImageDraw
from pynput import keyboard

from audio_recorder import AudioRecorder
from groq_client import GroqClient
from notch import StatusNotch
from openrouter_client import OpenRouterClient
from settings import (
    APP_NAME,
    CLEANUP_STYLES,
    DEFAULTS,
    DEFAULT_OPENROUTER_CLEANUP,
    DEFAULT_OPENROUTER_STT,
    STYLE_LABELS,
    load_settings,
    save_settings,
    to_groq_cleanup_model,
    to_groq_stt_model,
    to_openrouter_cleanup_model,
    to_openrouter_stt_model,
    vocabulary_prompt,
)
from text_injector import (
    _set_clipboard_text,
    get_foreground_hwnd,
    get_foreground_title,
    get_selected_text,
    inject,
    is_terminal_window,
)
from ui import SettingsUI

_NOTIFY_COOLDOWN_S = 300.0
_MULTI_PART_WINDOW_S = 180.0
_MIN_AUDIO_SECONDS = 0.12
_NO_SPACE_BEFORE = set(".,!?;:)]}\"'’”")
_HISTORY_MAX = 3

_MOD_MAP = {
    keyboard.Key.ctrl: "ctrl",
    keyboard.Key.ctrl_l: "ctrl",
    keyboard.Key.ctrl_r: "ctrl",
    keyboard.Key.alt: "alt",
    keyboard.Key.alt_l: "alt",
    keyboard.Key.alt_r: "alt",
    keyboard.Key.alt_gr: "alt",
    keyboard.Key.shift: "shift",
    keyboard.Key.shift_l: "shift",
    keyboard.Key.shift_r: "shift",
    keyboard.Key.cmd: "win",
    keyboard.Key.cmd_l: "win",
    keyboard.Key.cmd_r: "win",
}

_MOD_VK_MAP = {
    0x11: "ctrl",
    0xA2: "ctrl",
    0xA3: "ctrl",
    0x12: "alt",
    0xA4: "alt",
    0xA5: "alt",
    0x10: "shift",
    0xA0: "shift",
    0xA1: "shift",
    0x5B: "win",
    0x5C: "win",
}

_MOD_LIVE_VKS = {
    "ctrl": (0x11, 0xA2, 0xA3),
    "alt": (0x12, 0xA4, 0xA5),
    "shift": (0x10, 0xA0, 0xA1),
    "win": (0x5B, 0x5C),
}

_NAMED_KEYS = {
    "space": keyboard.Key.space,
    "enter": keyboard.Key.enter,
    "tab": keyboard.Key.tab,
    "esc": keyboard.Key.esc,
    "escape": keyboard.Key.esc,
}
for _i in range(1, 13):
    _NAMED_KEYS[f"f{_i}"] = getattr(keyboard.Key, f"f{_i}")


def _enable_dpi_awareness() -> None:
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _acquire_single_instance() -> bool:
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        handle = kernel32.CreateMutexW(None, False, "Local\\NotchVoiceSingleInstance")
        if not handle:
            return True
        if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            return False
        global _INSTANCE_MUTEX
        _INSTANCE_MUTEX = handle
        return True
    except Exception:
        return True


_INSTANCE_MUTEX = None


def load_env() -> Dict[str, str]:
    env_path: Optional[Path] = None
    if getattr(sys, "frozen", False):
        candidate = Path(sys.executable).with_suffix(".env")
        if candidate.exists():
            env_path = candidate
        else:
            sibling = Path(sys.executable).resolve().parent / ".env"
            if sibling.exists():
                env_path = sibling
    if env_path is None:
        env_path = Path(__file__).resolve().parent / ".env"
    env: Dict[str, str] = {}
    if not env_path.exists():
        return env
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return env


def _is_mod_held_live(mod: str) -> bool:
    vks = _MOD_LIVE_VKS.get(mod)
    if not vks:
        return False
    try:
        get_key = ctypes.windll.user32.GetAsyncKeyState
        return any(get_key(vk) & 0x8000 for vk in vks)
    except Exception:
        return False


def _normalize_key_token(key) -> str:
    """Convert a pynput key event into a stable token (handles Ctrl+letter & mod VKs)."""
    mod = _MOD_MAP.get(key)
    if mod:
        return mod
    for name, special in _NAMED_KEYS.items():
        if key == special:
            return "escape" if name == "esc" else name
    vk = getattr(key, "vk", None)
    if vk is not None:
        if vk in _MOD_VK_MAP:
            return _MOD_VK_MAP[vk]
        if 0x41 <= vk <= 0x5A:
            return chr(vk).lower()
        if 0x30 <= vk <= 0x39:
            return chr(vk)
        if 0x70 <= vk <= 0x7B:
            return f"f{vk - 0x6F}"
        if vk == 0x20:
            return "space"
    ch = getattr(key, "char", None)
    if ch and len(ch) == 1 and ord(ch) >= 32:
        return ch.lower()
    return ""


def parse_hotkey_keys(hotkey_str: str) -> Tuple[Set[str], Set[object]]:
    modifiers: Set[str] = set()
    regular: Set[object] = set()
    for part in hotkey_str.lower().split("+"):
        part = part.strip()
        if not part:
            continue
        if part in ("ctrl", "control"):
            modifiers.add("ctrl")
        elif part == "alt":
            modifiers.add("alt")
        elif part == "shift":
            modifiers.add("shift")
        elif part in ("cmd", "win", "windows", "super"):
            modifiers.add("win")
        elif part in _NAMED_KEYS:
            regular.add(_NAMED_KEYS[part])
        elif len(part) == 1:
            regular.add(keyboard.KeyCode(char=part))
    return modifiers, regular


def parse_hotkey_tokens(hotkey_str: str) -> Tuple[Set[str], Set[str]]:
    modifiers: Set[str] = set()
    regular: Set[str] = set()
    for part in hotkey_str.lower().split("+"):
        part = part.strip()
        if not part:
            continue
        if part in ("ctrl", "control"):
            modifiers.add("ctrl")
        elif part == "alt":
            modifiers.add("alt")
        elif part == "shift":
            modifiers.add("shift")
        elif part in ("cmd", "win", "windows", "super"):
            modifiers.add("win")
        elif part == "esc":
            regular.add("escape")
        else:
            regular.add(part)
    return modifiers, regular


def _groq_model(model: str) -> str:
    return to_groq_stt_model(model)


def apply_smart_spacing(
    text: str,
    enabled: bool,
    same_window: bool,
    seconds_since_last: float,
    last_tail: str,
) -> str:
    if not text or not enabled or not same_window:
        return text
    if seconds_since_last > _MULTI_PART_WINDOW_S:
        return text
    if not last_tail or last_tail[-1].isspace():
        return text
    if text[0].isspace() or text[0] in _NO_SPACE_BEFORE:
        return text
    return " " + text


def create_icon_image(size: int = 64) -> Image.Image:
    ss = 3
    s = size * ss
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = 2 * ss
    d.rounded_rectangle(
        [pad, pad, s - pad, s - pad],
        radius=16 * ss,
        fill=(14, 15, 20, 255),
        outline=(48, 52, 66, 255),
        width=2 * ss,
    )
    cx = s / 2
    d.rounded_rectangle(
        [cx - 8 * ss, 13 * ss, cx + 8 * ss, 36 * ss], radius=8 * ss, fill=(110, 168, 254, 255)
    )
    d.arc(
        [cx - 14 * ss, 20 * ss, cx + 14 * ss, 44 * ss],
        start=0,
        end=180,
        fill=(214, 228, 255, 255),
        width=3 * ss,
    )
    d.line([cx, 44 * ss, cx, 51 * ss], fill=(214, 228, 255, 255), width=3 * ss)
    d.line([cx - 8 * ss, 51 * ss, cx + 8 * ss, 51 * ss], fill=(214, 228, 255, 255), width=3 * ss)
    return img.resize((size, size), Image.Resampling.LANCZOS)


class DictationApp:
    def __init__(self) -> None:
        self.env = load_env()
        self.settings = load_settings()
        self.groq_key = self._resolve_key("groq_api_key", "GROQ_API_KEY", self.settings)
        self.or_key = self._resolve_key("openrouter_api_key", "OPENROUTER_API_KEY", self.settings)
        self.recording = False
        self.paused = False
        self.lock = threading.RLock()
        self._settings_open = False
        self._last_notify: Dict[str, float] = {}
        self._last_inject_hwnd = 0
        self._last_inject_time = 0.0
        self._last_inject_tail = ""
        self._pressed_tokens: Set[str] = set()
        self._history: Deque[str] = deque(maxlen=_HISTORY_MAX)

        self.recorder = AudioRecorder()
        self.notch = StatusNotch(
            level_provider=lambda: self.recorder.level,
            on_click=self._on_settings,
            on_exit=self._on_exit,
            get_history=self.get_history,
            on_copy_history=self._copy_history,
            get_style=lambda: self.settings.get("cleanup_style", "natural"),
            on_set_style=self.set_style,
        )
        self.icon: Optional[pystray.Icon] = None
        self.listener: Optional[keyboard.Listener] = None

    def _resolve_key(self, setting_name: str, env_name: str, settings: Dict) -> str:
        val = (settings.get(setting_name) or "").strip()
        if val:
            return val
        return (self.env.get(env_name) or "").strip()

    # ---------- history & style ----------

    def record_history(self, text: str) -> None:
        clean = (text or "").strip()
        if not clean:
            return
        with self.lock:
            # Avoid pushing exact duplicate consecutively.
            if self._history and self._history[0] == clean:
                return
            self._history.appendleft(clean)

    def get_history(self) -> List[str]:
        with self.lock:
            return list(self._history)

    def _copy_history(self, text: str) -> None:
        try:
            _set_clipboard_text(text)
            self.notch.set_state("done")
        except Exception as e:
            _log_error(f"[History] Copy failed: {e}")

    def set_style(self, style: str) -> None:
        if style not in CLEANUP_STYLES:
            return
        with self.lock:
            self.settings["cleanup_style"] = style
            snapshot = dict(self.settings)
        try:
            save_settings(snapshot)
        except OSError:
            pass

    # ---------- tray ----------

    def _make_style_setter(self, style_key: str):
        def _handler(icon=None, item=None) -> None:
            self.set_style(style_key)
        return _handler

    def _make_style_checker(self, style_key: str):
        def _checked(item) -> bool:
            return self.settings.get("cleanup_style", "natural") == style_key
        return _checked

    def build_tray_icon(self) -> pystray.Icon:
        image = create_icon_image()
        style_items = [
            pystray.MenuItem(
                STYLE_LABELS[s],
                self._make_style_setter(s),
                checked=self._make_style_checker(s),
                radio=True,
            )
            for s in CLEANUP_STYLES
        ]
        menu = pystray.Menu(
            pystray.MenuItem("Settings…", self._on_settings, default=True),
            pystray.MenuItem("Style", pystray.Menu(*style_items)),
            pystray.MenuItem("Center Notch", lambda icon, item: self.notch.center()),
            pystray.MenuItem(
                "Pause Dictation",
                self._toggle_pause,
                checked=lambda item: self.paused,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Exit", self._on_exit),
        )
        self.icon = pystray.Icon(APP_NAME, image, APP_NAME, menu)
        return self.icon

    def _toggle_pause(self, icon=None, item=None) -> None:
        self.paused = not self.paused
        if self.paused and self.recording:
            self._stop_and_process(discard=True)
        self.notch.set_state("paused" if self.paused else "idle")

    def _notify(self, title: str, message: str, is_error: bool = True) -> None:
        _log_error(f"[{title}] {message}")
        mode = self.settings.get("notifications", "errors_only")
        if mode == "off":
            return
        if mode == "errors_only" and not is_error:
            return
        now = time.monotonic()
        key = f"{title}:{message[:80]}"
        last = self._last_notify.get(key, 0.0)
        if now - last < _NOTIFY_COOLDOWN_S:
            return
        self._last_notify[key] = now
        if self.icon is not None:
            try:
                self.icon.notify(message[:220], title)
            except Exception:
                pass

    def _on_settings(self, icon=None, item=None) -> None:
        with self.lock:
            if self._settings_open:
                return
            self._settings_open = True
        threading.Thread(target=self._run_settings, daemon=True, name="settings-ui").start()

    def _run_settings(self) -> None:
        def on_save(settings: Dict) -> None:
            self.settings = settings
            self.groq_key = self._resolve_key("groq_api_key", "GROQ_API_KEY", settings)
            self.or_key = self._resolve_key("openrouter_api_key", "OPENROUTER_API_KEY", settings)
            self._last_notify.clear()

        self.stop_listener()
        try:
            ui = SettingsUI(on_save, history=self.get_history())
            ui.run()
        except Exception:
            _log_error(traceback.format_exc())
        finally:
            with self.lock:
                self._settings_open = False
            self.start_listener()

    def _on_exit(self, icon=None, item=None) -> None:
        self.stop_listener()
        self.notch.close()
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass

    # ---------- hotkey ----------

    def start_listener(self) -> None:
        self.stop_listener()
        hotkey_str = self.settings.get("hotkey", DEFAULTS["hotkey"])
        modifiers, regular = parse_hotkey_tokens(hotkey_str)
        trigger_mode = self.settings.get("trigger_mode", "hold")
        combo_active = False
        self._pressed_tokens = set()

        def mods_held() -> bool:
            return all(
                (m in self._pressed_tokens or _is_mod_held_live(m)) for m in modifiers
            )

        def is_match() -> bool:
            if not modifiers and not regular:
                return False
            return mods_held() and regular.issubset(self._pressed_tokens)

        def dispatch(fn, *args) -> None:
            threading.Thread(target=fn, args=args, daemon=True, name="hotkey-action").start()

        def on_press(key) -> None:
            nonlocal combo_active
            if self.paused:
                return
            tok = _normalize_key_token(key)
            if not tok:
                return
            # Esc cancels an active recording without transcribing or pasting.
            if tok == "escape" and self.recording:
                combo_active = False
                dispatch(self._stop_and_process, True)
                return
            already_down = tok in self._pressed_tokens
            self._pressed_tokens.add(tok)
            if already_down:
                return
            if is_match():
                if not combo_active or tok in regular:
                    combo_active = True
                    dispatch(self._handle_press, trigger_mode)

        def on_release(key) -> None:
            nonlocal combo_active
            tok = _normalize_key_token(key)
            if tok:
                self._pressed_tokens.discard(tok)
            if combo_active and not is_match():
                combo_active = False
                if trigger_mode == "hold":
                    dispatch(self._handle_release)

        self.listener = keyboard.Listener(on_press=on_press, on_release=on_release)
        self.listener.daemon = True
        self.listener.start()
        _log_error(f"[Hotkey] Listening for '{hotkey_str}' ({trigger_mode})")

    def stop_listener(self) -> None:
        if self.listener is not None:
            try:
                self.listener.stop()
            except Exception:
                pass
            self.listener = None
        self._pressed_tokens.clear()

    def _handle_press(self, trigger_mode: str) -> None:
        if trigger_mode == "toggle":
            with self.lock:
                if self.recording:
                    self._stop_and_process()
                else:
                    self._start_recording()
        else:
            self._start_recording()

    def _handle_release(self) -> None:
        self._stop_and_process()

    def _start_recording(self) -> None:
        with self.lock:
            if self.recording:
                return
            self.recording = True
        self.notch.set_state("listening")
        try:
            self.recorder.start()
        except Exception as e:
            with self.lock:
                self.recording = False
            self.notch.set_state("error", "Mic error")
            self._notify("Audio", f"Failed to start recording: {e}")

    def _stop_and_process(self, discard: bool = False) -> None:
        with self.lock:
            if not self.recording:
                return
            self.recording = False
        duration = getattr(self.recorder, "duration_seconds", None)
        target_hwnd = get_foreground_hwnd()
        try:
            path = self.recorder.stop()
        except Exception as e:
            self.notch.set_state("error", "Mic error")
            self._notify("Audio", f"Failed to stop recording: {e}")
            return
        if path is None:
            self.notch.set_state("idle")
            return
        if discard or (isinstance(duration, (int, float)) and duration < _MIN_AUDIO_SECONDS):
            try:
                path.unlink(missing_ok=True)
            except Exception:
                pass
            self.notch.set_state("paused" if self.paused else "idle")
            return
        threading.Thread(
            target=self._pipeline,
            args=(path, target_hwnd),
            daemon=True,
            name="dictation-pipeline",
        ).start()

    # ---------- pipeline ----------

    def _pipeline(self, path: Path, target_hwnd: int = 0) -> None:
        self.notch.set_state("processing")
        outcome = "idle"
        err_msg = ""
        try:
            settings = load_settings()
            self.settings = settings
            self.groq_key = self._resolve_key("groq_api_key", "GROQ_API_KEY", settings)
            self.or_key = self._resolve_key("openrouter_api_key", "OPENROUTER_API_KEY", settings)

            stt_model = settings.get("stt_model", DEFAULTS["stt_model"])
            cleanup_model = settings.get("cleanup_model", DEFAULTS["cleanup_model"])
            or_stt_model = settings.get("openrouter_stt_model", DEFAULT_OPENROUTER_STT)
            or_cleanup_model = settings.get("openrouter_cleanup_model", DEFAULT_OPENROUTER_CLEANUP)
            cleanup_enabled = bool(settings.get("cleanup_enabled", True))
            cleanup_style = settings.get("cleanup_style", "natural")
            custom_vocab = settings.get("custom_vocabulary", "")
            stt_prompt = vocabulary_prompt(custom_vocab)
            paste_method = settings.get("paste_method", "clipboard")
            smart_spacing = bool(settings.get("smart_spacing", True))
            context_enabled = bool(settings.get("context_enabled", True))

            if not self.groq_key and not self.or_key:
                outcome = "error"
                err_msg = "No API key"
                self._notify("Setup", "No API key configured. Click the notch to open Settings.")
                return

            text = ""
            try:
                text = self._stt(path, stt_model, or_stt_model, prompt=stt_prompt)
            except Exception as e:
                outcome = "error"
                err_msg = "STT failed"
                self._notify("STT", f"Transcription failed: {e}")
            finally:
                try:
                    path.unlink(missing_ok=True)
                except Exception:
                    pass

            if not text:
                if outcome != "error":
                    outcome = "idle"
                return

            context = ""
            if context_enabled:
                try:
                    title = get_foreground_title(target_hwnd)
                    parts = []
                    if title:
                        parts.append(f"App: {title}")
                    if not is_terminal_window(target_hwnd, title):
                        selected = get_selected_text()
                        if selected:
                            parts.append(f"Selected text: {selected[:400]}")
                    context = "\n".join(parts)
                except Exception:
                    context = ""

            if cleanup_enabled and cleanup_style != "raw" and text:
                try:
                    text = self._cleanup(
                        text,
                        cleanup_model,
                        or_cleanup_model,
                        context=context,
                        style=cleanup_style,
                        vocabulary=custom_vocab,
                    )
                except Exception as e:
                    _log_error(f"[Cleanup] Fallback to raw text: {e}")

            # Save the final cleaned transcript in the last-3 in-memory history.
            self.record_history(text)

            now = time.monotonic()
            current_hwnd = target_hwnd or get_foreground_hwnd()
            inject_text = apply_smart_spacing(
                text=text,
                enabled=smart_spacing,
                same_window=bool(current_hwnd and current_hwnd == self._last_inject_hwnd),
                seconds_since_last=now - self._last_inject_time,
                last_tail=self._last_inject_tail,
            )

            try:
                inject(inject_text, paste_method)
                self._last_inject_hwnd = current_hwnd
                self._last_inject_time = time.monotonic()
                self._last_inject_tail = inject_text[-1:] if inject_text else ""
                outcome = "done"
            except Exception as e:
                outcome = "error"
                err_msg = "Paste failed"
                self._notify("Inject", f"Failed to inject text: {e}")
        finally:
            self.notch.set_state(outcome, err_msg)

    def _stt(
        self,
        path: Path,
        groq_model: str,
        or_model: str = DEFAULT_OPENROUTER_STT,
        prompt: str = "",
    ) -> str:
        errors = []
        if self.groq_key:
            try:
                return GroqClient(self.groq_key).transcribe(
                    path, to_groq_stt_model(groq_model), prompt=prompt
                )
            except Exception as e:
                errors.append(str(e))
                _log_error(f"[STT] Groq failed: {e}")
        if self.or_key:
            try:
                return OpenRouterClient(self.or_key).transcribe(
                    path, to_openrouter_stt_model(or_model), prompt=prompt
                )
            except Exception as e:
                errors.append(str(e))
                _log_error(f"[STT] OpenRouter failed: {e}")
        if errors:
            raise RuntimeError(" | ".join(errors))
        raise RuntimeError("No API keys configured for STT")

    def _cleanup(
        self,
        text: str,
        groq_model: str,
        or_model: str = DEFAULT_OPENROUTER_CLEANUP,
        context: str = "",
        style: str = "natural",
        vocabulary: str = "",
    ) -> str:
        errors = []
        if self.groq_key:
            try:
                return GroqClient(self.groq_key).cleanup(
                    text,
                    to_groq_cleanup_model(groq_model),
                    context=context,
                    style=style,
                    vocabulary=vocabulary,
                )
            except Exception as e:
                errors.append(str(e))
                _log_error(f"[Cleanup] Groq failed: {e}")
        if self.or_key:
            try:
                return OpenRouterClient(self.or_key).cleanup(
                    text,
                    to_openrouter_cleanup_model(or_model),
                    context=context,
                    style=style,
                    vocabulary=vocabulary,
                )
            except Exception as e:
                errors.append(str(e))
                _log_error(f"[Cleanup] OpenRouter failed: {e}")
        if errors:
            raise RuntimeError(" | ".join(errors))
        raise RuntimeError("No API keys configured for cleanup")


def _exe_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _log_error(message: str) -> None:
    try:
        log_path = _exe_dir() / "NotchVoice_error.log"
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        if log_path.exists() and log_path.stat().st_size > 512 * 1024:
            old_path = log_path.with_suffix(".old.log")
            try:
                log_path.replace(old_path)
            except OSError:
                pass
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"[{stamp}] {message}\n")
    except OSError:
        pass


def _show_error(title: str, message: str) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
    except Exception:
        pass


def main() -> None:
    _enable_dpi_awareness()
    if not _acquire_single_instance():
        return
    try:
        app = DictationApp()
        icon = app.build_tray_icon()
        app.start_listener()
        app.notch.start()
        if not app.groq_key and not app.or_key:
            app._notify("Setup", f"No API key found. Click the notch to open {APP_NAME} Settings.")
        icon.run()
    except Exception:
        _log_error(traceback.format_exc())
        _show_error(
            APP_NAME,
            "Failed to start. Check NotchVoice_error.log next to this EXE.",
        )


if __name__ == "__main__":
    main()
