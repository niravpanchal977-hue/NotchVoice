"""NotchVoice — modern obsidian Settings control center matching the screen notch."""

import threading
import tkinter as tk
from tkinter import ttk
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from autostart import configure_autostart
from groq_client import GroqClient
from openrouter_client import OpenRouterClient
from settings import (
    APP_NAME,
    APP_VERSION,
    CLEANUP_STYLES,
    DEFAULTS,
    GROQ_CLEANUP_MODELS,
    GROQ_STT_MODELS,
    OPENROUTER_CLEANUP_MODELS,
    OPENROUTER_STT_MODELS,
    STYLE_LABELS,
    load_settings,
    normalize_hotkey,
    normalize_vocabulary,
    save_settings,
    to_groq_cleanup_model,
    to_groq_stt_model,
    to_openrouter_cleanup_model,
    to_openrouter_stt_model,
)
from text_injector import _set_clipboard_text

MOD_ORDER = ("ctrl", "alt", "shift", "win")

# Cohesive obsidian palette matching the native top-bezel notch
BG = "#090A0D"
SURFACE = "#111319"
FIELD = "#181B24"
FIELD_FOCUS = "#1D212D"
BORDER = "#222634"
BORDER_HI = "#32384B"
TEXT = "#F4F5F7"
TEXT_DIM = "#C3C8D4"
MUTED = "#81889B"
ACCENT = "#6EA8FE"
ACCENT_HOVER = "#8BB9FE"
ACCENT_SOFT = "#192438"
OK_COLOR = "#4ADE80"
ERR_COLOR = "#F87171"


def keysym_part(keysym: str):
    """Tk keysym -> ("mod"|"key"|None, normalized name). Pure, testable."""
    ks = keysym.lower()
    if ks.startswith("control"):
        return "mod", "ctrl"
    if ks.startswith("alt"):
        return "mod", "alt"
    if ks.startswith("shift"):
        return "mod", "shift"
    if ks.startswith(("super", "win")):
        return "mod", "win"
    if ks == "space":
        return "key", "space"
    if ks == "escape":
        return "key", "escape"
    if len(ks) == 1:
        return "key", ks
    if ks.startswith("f") and ks[1:].isdigit() and 1 <= int(ks[1:]) <= 12:
        return "key", ks
    return None, None


def build_combo(mods, main_key: str) -> str:
    ordered = [m for m in MOD_ORDER if m in mods]
    return "+".join(ordered + [main_key])


class ToggleSwitch(tk.Frame):
    """Crisp pill toggle switch with clickable label."""

    def __init__(
        self,
        parent: tk.Widget,
        text: str,
        variable: tk.BooleanVar,
        bg: str = SURFACE,
        fg: str = TEXT,
    ) -> None:
        super().__init__(parent, bg=bg, cursor="hand2")
        self._var = variable
        self._bg = bg
        self._fg = fg
        self._hover = False
        self._sw = 34
        self._sh = 18

        self._canvas = tk.Canvas(
            self,
            width=self._sw,
            height=self._sh,
            bg=bg,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )
        self._canvas.pack(side="left", padx=(0, 9))

        self._label = tk.Label(
            self,
            text=text,
            bg=bg,
            fg=fg,
            font=("Segoe UI", 9),
            cursor="hand2",
        )
        self._label.pack(side="left")

        for widget in (self, self._canvas, self._label):
            widget.bind("<Button-1>", self._toggle)
            widget.bind("<Enter>", self._on_enter)
            widget.bind("<Leave>", self._on_leave)

        self._trace_id = self._var.trace_add("write", lambda *_: self._draw())
        self.bind("<Destroy>", self._on_destroy)
        self._draw()

    def _on_destroy(self, _event=None) -> None:
        try:
            self._var.trace_remove("write", self._trace_id)
        except Exception:
            pass

    def _toggle(self, _event=None) -> str:
        self._var.set(not bool(self._var.get()))
        self._draw()
        return "break"

    def _on_enter(self, _event=None) -> None:
        self._hover = True
        self._draw()

    def _on_leave(self, _event=None) -> None:
        self._hover = False
        self._draw()

    def _draw(self) -> None:
        c = self._canvas
        c.delete("all")
        on = bool(self._var.get())
        w, h = self._sw, self._sh
        r = h // 2
        if on:
            track = ACCENT_HOVER if self._hover else ACCENT
            outline = track
            knob_x = w - r
            knob = "#090A0D"
        else:
            track = "#313647" if self._hover else "#232735"
            outline = "#464D64" if self._hover else "#353B4E"
            knob_x = r
            knob = "#D4D7E0" if self._hover else "#9AA1B5"

        c.create_oval(1, 1, h - 1, h - 1, fill=track, outline=outline, width=1)
        c.create_oval(w - h + 1, 1, w - 1, h - 1, fill=track, outline=outline, width=1)
        c.create_rectangle(r, 1, w - r, h - 1, fill=track, outline=track)
        c.create_line(r, 1, w - r, 1, fill=outline, width=1)
        c.create_line(r, h - 1, w - r, h - 1, fill=outline, width=1)

        kr = r - 3
        c.create_oval(knob_x - kr, r - kr, knob_x + kr, r + kr, fill=knob, outline="")
        self._label.configure(fg=TEXT if on or self._hover else TEXT_DIM)


class SegmentedControl(tk.Frame):
    """Sleek pill segmented control replacing clunky native dropdowns."""

    def __init__(
        self,
        parent: tk.Widget,
        options: Iterable[Tuple[str, str]],
        variable: tk.StringVar,
        bg: str = SURFACE,
    ) -> None:
        super().__init__(
            parent,
            bg=FIELD,
            highlightbackground=BORDER,
            highlightthickness=1,
            padx=3,
            pady=3,
        )
        self._var = variable
        self._choices = list(options)
        self._buttons: Dict[str, tk.Label] = {}
        self._hover_key: Optional[str] = None

        for key, label in self._choices:
            lbl = tk.Label(
                self,
                text=label,
                font=("Segoe UI", 9),
                padx=12,
                pady=4,
                cursor="hand2",
                bg=FIELD,
                fg=MUTED,
            )
            lbl.pack(side="left", padx=1)
            lbl.bind("<Button-1>", lambda _e, k=key: self._select(k))
            lbl.bind("<Enter>", lambda _e, k=key: self._set_hover(k))
            lbl.bind("<Leave>", lambda _e: self._set_hover(None))
            self._buttons[key] = lbl

        self._trace_id = self._var.trace_add("write", lambda *_: self._refresh())
        self.bind("<Destroy>", self._on_destroy)
        self._refresh()

    def _on_destroy(self, _event=None) -> None:
        try:
            self._var.trace_remove("write", self._trace_id)
        except Exception:
            pass

    def _select(self, key: str) -> None:
        self._var.set(key)
        self._refresh()

    def _set_hover(self, key: Optional[str]) -> None:
        self._hover_key = key
        self._refresh()

    def _refresh(self) -> None:
        active = self._var.get()
        for key, lbl in self._buttons.items():
            if key == active:
                lbl.configure(bg=ACCENT_SOFT, fg=ACCENT, font=("Segoe UI", 9, "bold"))
            elif key == self._hover_key:
                lbl.configure(bg="#232836", fg=TEXT, font=("Segoe UI", 9))
            else:
                lbl.configure(bg=FIELD, fg=MUTED, font=("Segoe UI", 9))


class PillButton(tk.Label):
    """Flat modern button with smooth hover contrast."""

    def __init__(
        self,
        parent: tk.Widget,
        text: str,
        command: Callable[[], None],
        primary: bool = False,
        small: bool = False,
        width: int = 0,
    ) -> None:
        self._primary = primary
        self._command = command
        self._enabled = True
        px = 10 if small else 16
        py = 4 if small else 7
        font = ("Segoe UI", 8 if small else 9, "bold" if primary else "normal")
        self._bg_norm = ACCENT if primary else "#1C202B"
        self._bg_hov = ACCENT_HOVER if primary else "#272C3B"
        self._fg_norm = "#090A0D" if primary else TEXT_DIM
        self._fg_hov = "#090A0D" if primary else TEXT
        self._border_norm = ACCENT if primary else BORDER_HI
        super().__init__(
            parent,
            text=text,
            font=font,
            bg=self._bg_norm,
            fg=self._fg_norm,
            padx=px,
            pady=py,
            width=width,
            cursor="hand2",
            highlightbackground=self._border_norm,
            highlightthickness=1,
        )
        self.bind("<Button-1>", self._on_click)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        self.configure(cursor="hand2" if enabled else "arrow", fg=self._fg_norm if enabled else MUTED)

    def _on_click(self, _event=None) -> None:
        if self._enabled:
            self._command()

    def _on_enter(self, _event=None) -> None:
        if self._enabled:
            self.configure(bg=self._bg_hov, fg=self._fg_hov)

    def _on_leave(self, _event=None) -> None:
        self.configure(bg=self._bg_norm, fg=self._fg_norm if self._enabled else MUTED)


class SettingsUI:
    def __init__(
        self,
        on_save: Callable[[Dict], None],
        history: Optional[List[str]] = None,
    ) -> None:
        self.on_save = on_save
        self.history = list(history or [])[:3]
        self.settings = load_settings()

        self.root = tk.Tk()
        self.root.title(f"{APP_NAME} — Settings")
        self.root.resizable(False, False)
        self.root.configure(bg=BG)
        self.root.attributes("-topmost", True)
        self._apply_dark_titlebar()
        self._configure_ttk_styles()

        self._active_tab = "general"
        self._tab_frames: Dict[str, tk.Frame] = {}
        self._tab_btns: Dict[str, tk.Label] = {}

        # Variables bound across tabs
        self._hotkey_value = normalize_hotkey(self.settings.get("hotkey", DEFAULTS["hotkey"]))
        self._capturing = False
        self._cap_mods = set()
        self.trigger_var = tk.StringVar(
            master=self.root, value=self.settings.get("trigger_mode", "hold")
        )
        self.paste_var = tk.StringVar(
            master=self.root, value=self.settings.get("paste_method", "clipboard")
        )
        self.style_var = tk.StringVar(
            master=self.root, value=self.settings.get("cleanup_style", "natural")
        )
        self.notif_var = tk.StringVar(
            master=self.root, value=self.settings.get("notifications", "errors_only")
        )
        self.smart_spacing = tk.BooleanVar(
            master=self.root, value=bool(self.settings.get("smart_spacing", True))
        )
        self.context_enabled = tk.BooleanVar(
            master=self.root, value=bool(self.settings.get("context_enabled", True))
        )
        self.cleanup_enabled = tk.BooleanVar(
            master=self.root, value=bool(self.settings.get("cleanup_enabled", True))
        )
        self.start_with_windows = tk.BooleanVar(
            master=self.root, value=bool(self.settings.get("start_with_windows", False))
        )

        self._build()
        self._load_into_fields()
        self._switch_tab("general")
        self._center_window()

    def _apply_dark_titlebar(self) -> None:
        try:
            import ctypes

            self.root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            val = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 20, ctypes.byref(val), ctypes.sizeof(val)
            )
            # Windows 11 border tint matching obsidian theme (optional)
            border_col = ctypes.c_int(0x00241A16)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 34, ctypes.byref(border_col), ctypes.sizeof(border_col)
            )
        except Exception:
            pass

    def _center_window(self) -> None:
        max_w, max_h = 560, 590
        for key in self._tab_frames:
            self._switch_tab(key)
            self.root.update_idletasks()
            max_w = max(max_w, self.root.winfo_reqwidth())
            max_h = max(max_h, self.root.winfo_reqheight())
        self._switch_tab("general")
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.root.geometry(f"{max_w}x{max_h}+{(sw - max_w) // 2}+{max(48, (sh - max_h) // 3)}")

    def _configure_ttk_styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(
            "Dark.TCombobox",
            fieldbackground=FIELD,
            foreground=TEXT,
            background=FIELD,
            arrowcolor=MUTED,
            bordercolor=BORDER,
            lightcolor=BORDER,
            darkcolor=BORDER,
            padding=(8, 5),
            font=("Segoe UI", 9),
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("focus", FIELD_FOCUS), ("readonly", FIELD)],
            bordercolor=[("focus", ACCENT)],
            arrowcolor=[("active", TEXT)],
        )
        # Theme the popup listbox inside ttk.Combobox
        self.root.option_add("*TCombobox*Listbox.background", SURFACE)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT_SOFT)
        self.root.option_add("*TCombobox*Listbox.selectForeground", ACCENT)
        self.root.option_add("*TCombobox*Listbox.font", ("Segoe UI", 9))

    def _styled_entry(self, parent: tk.Widget, width: int = 32, show: str = "", readonly: bool = False) -> tk.Entry:
        entry = tk.Entry(
            parent,
            width=width,
            show=show,
            bg=FIELD,
            fg=TEXT,
            insertbackground=ACCENT,
            relief="flat",
            bd=0,
            font=("Segoe UI", 9),
            highlightbackground=BORDER,
            highlightcolor=ACCENT,
            highlightthickness=1,
            readonlybackground=FIELD,
            disabledforeground=MUTED,
        )
        if readonly:
            entry.configure(state="readonly")
        # Add clean inner padding using ipady at pack/grid time
        return entry

    def _card(self, parent: tk.Widget, title: str, subtitle: str = "") -> tk.Frame:
        outer = tk.Frame(parent, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        outer.pack(fill="x", pady=(0, 8))
        inner = tk.Frame(outer, bg=SURFACE, padx=14, pady=10)
        inner.pack(fill="x")
        head = tk.Frame(inner, bg=SURFACE)
        head.pack(fill="x", pady=(0, 7))
        tk.Label(
            head,
            text=title.upper(),
            bg=SURFACE,
            fg=ACCENT,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="left")
        if subtitle:
            tk.Label(
                head,
                text=subtitle,
                bg=SURFACE,
                fg=MUTED,
                font=("Segoe UI", 8),
            ).pack(side="right")
        body = tk.Frame(inner, bg=SURFACE)
        body.pack(fill="x")
        return body

    def _row(self, parent: tk.Widget, label: str, pady: int = 3) -> tk.Frame:
        row = tk.Frame(parent, bg=SURFACE)
        row.pack(fill="x", pady=pady)
        tk.Label(
            row,
            text=label,
            bg=SURFACE,
            fg=TEXT_DIM,
            font=("Segoe UI", 9),
            width=14,
            anchor="w",
        ).pack(side="left")
        return row

    def _build(self) -> None:
        root_frame = tk.Frame(self.root, bg=BG, padx=22, pady=18)
        root_frame.pack(fill="both", expand=True)

        # --- Header ---
        header = tk.Frame(root_frame, bg=BG)
        header.pack(fill="x", pady=(0, 14))

        badge = tk.Canvas(header, width=36, height=36, bg=BG, highlightthickness=0, bd=0)
        badge.pack(side="left", padx=(0, 11))
        badge.create_oval(2, 2, 34, 34, fill=ACCENT_SOFT, outline="#2A3E63", width=1)
        badge.create_oval(14, 9, 22, 21, fill=ACCENT, outline="")
        badge.create_arc(11, 13, 25, 25, start=180, extent=180, style="arc", outline="#C4E0FF", width=2)
        badge.create_line(18, 25, 18, 28, fill="#C4E0FF", width=2)

        title_col = tk.Frame(header, bg=BG)
        title_col.pack(side="left")
        tk.Label(
            title_col,
            text=APP_NAME,
            bg=BG,
            fg=TEXT,
            font=("Segoe UI", 14, "bold"),
        ).pack(anchor="w")
        tk.Label(
            title_col,
            text="Voice dictation with lossless paste & smart self-correction",
            bg=BG,
            fg=MUTED,
            font=("Segoe UI", 8),
        ).pack(anchor="w")

        chip_bg = "#131722"
        tk.Label(
            header,
            text=f"v{APP_VERSION}",
            bg=chip_bg,
            fg=MUTED,
            font=("Segoe UI", 8, "bold"),
            padx=8,
            pady=3,
            highlightbackground=BORDER,
            highlightthickness=1,
        ).pack(side="right", anchor="n", pady=(4, 0))

        # --- Sleek Pill Tab Bar ---
        tab_bar = tk.Frame(
            root_frame,
            bg=SURFACE,
            highlightbackground=BORDER,
            highlightthickness=1,
            padx=4,
            pady=4,
        )
        tab_bar.pack(fill="x", pady=(0, 14))
        for key, label in (
            ("general", "General"),
            ("models", "AI & Models"),
            ("dictionary", "Dictionary & Recent"),
        ):
            btn = tk.Label(
                tab_bar,
                text=label,
                font=("Segoe UI", 9, "bold"),
                bg=SURFACE,
                fg=MUTED,
                padx=14,
                pady=6,
                cursor="hand2",
            )
            btn.pack(side="left", expand=True, fill="x", padx=2)
            btn.bind("<Button-1>", lambda _e, k=key: self._switch_tab(k))
            self._tab_btns[key] = btn

        # --- Fixed-width Tab Container ---
        self._tab_host = tk.Frame(root_frame, bg=BG, width=540)
        self._tab_host.pack(fill="both", expand=True)

        self._build_general_tab()
        self._build_models_tab()
        self._build_dictionary_tab()

        # --- Divider & Footer ---
        tk.Frame(root_frame, bg=BORDER, height=1).pack(fill="x", pady=(4, 12))
        footer = tk.Frame(root_frame, bg=BG)
        footer.pack(fill="x")

        self.status_lbl = tk.Label(
            footer,
            text="Press Esc while recording to cancel",
            bg=BG,
            fg=MUTED,
            font=("Segoe UI", 8),
        )
        self.status_lbl.pack(side="left")

        PillButton(footer, text="Save Changes", command=self._save, primary=True).pack(
            side="right", padx=(8, 0)
        )
        PillButton(footer, text="Cancel", command=self.root.destroy).pack(side="right")

    def _build_general_tab(self) -> None:
        tab = tk.Frame(self._tab_host, bg=BG)
        self._tab_frames["general"] = tab

        hk_card = self._card(tab, "Hotkey & Input", "click field & press combo")
        r1 = self._row(hk_card, "Hotkey")
        self.hotkey = self._styled_entry(r1, width=22, readonly=True)
        self.hotkey.pack(side="left", ipady=5)
        self.hotkey.bind("<FocusIn>", self._capture_start)
        self.hotkey.bind("<KeyPress>", self._capture_key)
        self.hotkey.bind("<FocusOut>", self._capture_stop)
        tk.Label(
            r1,
            text="Esc cancels capture",
            bg=SURFACE,
            fg=MUTED,
            font=("Segoe UI", 8),
        ).pack(side="left", padx=(10, 0))

        r2 = self._row(hk_card, "Trigger Mode")
        SegmentedControl(
            r2, [("hold", "Hold"), ("toggle", "Toggle")], self.trigger_var
        ).pack(side="left")

        r3 = self._row(hk_card, "Paste Method")
        SegmentedControl(
            r3, [("clipboard", "Clipboard"), ("direct", "Direct")], self.paste_var
        ).pack(side="left")
        tk.Label(
            r3,
            text="preserves images",
            bg=SURFACE,
            fg=MUTED,
            font=("Segoe UI", 8),
        ).pack(side="left", padx=(10, 0))

        toggles = tk.Frame(hk_card, bg=SURFACE)
        toggles.pack(fill="x", pady=(10, 2))
        ToggleSwitch(
            toggles, text="Smart space in multi-part dictation", variable=self.smart_spacing
        ).pack(anchor="w", pady=3)
        ToggleSwitch(
            toggles, text="Use app context (never sends Ctrl+C)", variable=self.context_enabled
        ).pack(anchor="w", pady=3)

        sys_card = self._card(tab, "System & Alerts")
        r4 = self._row(sys_card, "Notifications")
        SegmentedControl(
            r4,
            [("errors_only", "Errors Only"), ("all", "All"), ("off", "Off")],
            self.notif_var,
        ).pack(side="left")

        autostart_row = tk.Frame(sys_card, bg=SURFACE)
        autostart_row.pack(fill="x", pady=(10, 2))
        ToggleSwitch(
            autostart_row,
            text="Launch automatically with Windows",
            variable=self.start_with_windows,
        ).pack(anchor="w")

    def _build_models_tab(self) -> None:
        tab = tk.Frame(self._tab_host, bg=BG)
        self._tab_frames["models"] = tab

        # Combine cleanup style & model selectors tightly in one sleek card
        keys_card = self._card(tab, "API Keys", "stored locally")
        kr1 = self._row(keys_card, "Groq Key")
        self.groq_key = self._styled_entry(kr1, width=36, show="•")
        self.groq_key.pack(side="left", fill="x", expand=True, ipady=4)
        self._groq_shown = False
        self._groq_toggle = PillButton(
            kr1, text="Show", command=self._toggle_groq, small=True, width=5
        )
        self._groq_toggle.pack(side="left", padx=(8, 0))

        kr2 = self._row(keys_card, "OpenRouter Key")
        self.or_key = self._styled_entry(kr2, width=36, show="•")
        self.or_key.pack(side="left", fill="x", expand=True, ipady=4)
        self._or_shown = False
        self._or_toggle = PillButton(
            kr2, text="Show", command=self._toggle_or, small=True, width=5
        )
        self._or_toggle.pack(side="left", padx=(8, 0))

        test_row = tk.Frame(keys_card, bg=SURFACE)
        test_row.pack(fill="x", pady=(6, 0))
        self.test_btn = PillButton(test_row, text="Test API Keys", command=self._test_keys, small=True)
        self.test_btn.pack(side="left")
        self.test_status = tk.Label(
            test_row, text="", bg=SURFACE, fg=MUTED, font=("Segoe UI", 8)
        )
        self.test_status.pack(side="left", padx=(10, 0))

        style_card = self._card(tab, "Cleanup & Models", "self-correction enabled")
        sr = self._row(style_card, "Style Preset")
        SegmentedControl(
            sr,
            [(k, STYLE_LABELS[k]) for k in CLEANUP_STYLES],
            self.style_var,
        ).pack(side="left")
        ToggleSwitch(
            style_card,
            text="Enable AI grammar, filler & self-correction cleanup",
            variable=self.cleanup_enabled,
        ).pack(anchor="w", pady=(7, 8))

        grid = tk.Frame(style_card, bg=SURFACE)
        grid.pack(fill="x")
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)

        tk.Label(grid, text="Groq STT", bg=SURFACE, fg=MUTED, font=("Segoe UI", 8)).grid(
            row=0, column=0, sticky="w", padx=(0, 8), pady=(0, 2)
        )
        tk.Label(grid, text="Groq Cleanup", bg=SURFACE, fg=MUTED, font=("Segoe UI", 8)).grid(
            row=0, column=1, sticky="w", padx=(8, 0), pady=(0, 2)
        )
        self.stt_model = ttk.Combobox(grid, values=list(GROQ_STT_MODELS), style="Dark.TCombobox")
        self.stt_model.grid(row=1, column=0, sticky="ew", padx=(0, 8), pady=(0, 6))
        self.cleanup_model = ttk.Combobox(
            grid, values=list(GROQ_CLEANUP_MODELS), style="Dark.TCombobox"
        )
        self.cleanup_model.grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=(0, 6))

        tk.Label(grid, text="OpenRouter STT (Fallback)", bg=SURFACE, fg=MUTED, font=("Segoe UI", 8)).grid(
            row=2, column=0, sticky="w", padx=(0, 8), pady=(0, 2)
        )
        tk.Label(grid, text="OpenRouter Cleanup (Fallback)", bg=SURFACE, fg=MUTED, font=("Segoe UI", 8)).grid(
            row=2, column=1, sticky="w", padx=(8, 0), pady=(0, 2)
        )
        self.or_stt_model = ttk.Combobox(
            grid, values=list(OPENROUTER_STT_MODELS), style="Dark.TCombobox"
        )
        self.or_stt_model.grid(row=3, column=0, sticky="ew", padx=(0, 8))
        self.or_cleanup_model = ttk.Combobox(
            grid, values=list(OPENROUTER_CLEANUP_MODELS), style="Dark.TCombobox"
        )
        self.or_cleanup_model.grid(row=3, column=1, sticky="ew", padx=(8, 0))

    def _build_dictionary_tab(self) -> None:
        tab = tk.Frame(self._tab_host, bg=BG)
        self._tab_frames["dictionary"] = tab

        vocab_card = self._card(tab, "Custom Vocabulary", "comma or newline separated")
        tk.Label(
            vocab_card,
            text="Names, brands, or technical terms spelled exactly as you want them:",
            bg=SURFACE,
            fg=MUTED,
            font=("Segoe UI", 8),
        ).pack(anchor="w", pady=(0, 6))

        self.vocab_text = tk.Text(
            vocab_card,
            height=4,
            bg=FIELD,
            fg=TEXT,
            insertbackground=ACCENT,
            relief="flat",
            bd=0,
            wrap="word",
            font=("Segoe UI", 9),
            highlightbackground=BORDER,
            highlightcolor=ACCENT,
            highlightthickness=1,
            padx=8,
            pady=6,
        )
        self.vocab_text.pack(fill="x")
        self.vocab_count = tk.Label(
            vocab_card, text="0 terms", bg=SURFACE, fg=MUTED, font=("Segoe UI", 8)
        )
        self.vocab_count.pack(anchor="e", pady=(4, 0))
        self.vocab_text.bind("<KeyRelease>", lambda _e: self._update_vocab_count())

        hist_card = self._card(tab, "Recent Dictations", "last 3 · click Copy")
        if self.history:
            for item in self.history:
                row = tk.Frame(
                    hist_card,
                    bg=FIELD,
                    highlightbackground=BORDER,
                    highlightthickness=1,
                    padx=10,
                    pady=7,
                )
                row.pack(fill="x", pady=3)
                preview = " ".join(item.split())
                if len(preview) > 64:
                    preview = preview[:63] + "…"
                tk.Label(
                    row,
                    text=preview,
                    bg=FIELD,
                    fg=TEXT_DIM,
                    font=("Segoe UI", 9),
                    anchor="w",
                ).pack(side="left", fill="x", expand=True)
                PillButton(
                    row,
                    text="Copy",
                    small=True,
                    command=lambda text=item: self._copy_history(text),
                ).pack(side="right", padx=(8, 0))
        else:
            tk.Label(
                hist_card,
                text="No dictations yet in this session. Your last 3 transcripts appear here and in the notch right-click menu.",
                bg=SURFACE,
                fg=MUTED,
                font=("Segoe UI", 8),
                wraplength=470,
                justify="left",
            ).pack(anchor="w", pady=4)

    def _copy_history(self, text: str) -> None:
        if _set_clipboard_text(text):
            self.status_lbl.configure(text="Copied recent dictation to clipboard", fg=OK_COLOR)

    def _update_vocab_count(self) -> None:
        count = len(normalize_vocabulary(self.vocab_text.get("1.0", "end")))
        self.vocab_count.configure(text=f"{count} term" if count == 1 else f"{count} terms")

    def _switch_tab(self, name: str) -> None:
        self._active_tab = name
        for key, frame in self._tab_frames.items():
            if key == name:
                frame.pack(fill="both", expand=True)
                self._tab_btns[key].configure(bg=ACCENT_SOFT, fg=ACCENT)
            else:
                frame.pack_forget()
                self._tab_btns[key].configure(bg=SURFACE, fg=MUTED)

    def _toggle_groq(self) -> None:
        self._groq_shown = not self._groq_shown
        self.groq_key.configure(show="" if self._groq_shown else "•")
        self._groq_toggle.configure(text="Hide" if self._groq_shown else "Show")

    def _toggle_or(self) -> None:
        self._or_shown = not self._or_shown
        self.or_key.configure(show="" if self._or_shown else "•")
        self._or_toggle.configure(text="Hide" if self._or_shown else "Show")

    def _test_keys(self) -> None:
        gk = self.groq_key.get().strip()
        ok_key = self.or_key.get().strip()
        if not gk and not ok_key:
            self.test_status.configure(text="Enter at least one key first", fg=ERR_COLOR)
            return
        self.test_btn.set_enabled(False)
        self.test_status.configure(text="Checking…", fg=MUTED)

        def worker() -> None:
            parts = []
            all_ok = True
            if gk:
                ok, msg = GroqClient(gk).verify_key()
                parts.append(f"Groq: {'OK' if ok else msg}")
                all_ok = all_ok and ok
            if ok_key:
                ok, msg = OpenRouterClient(ok_key).verify_key()
                parts.append(f"OpenRouter: {'OK' if ok else msg}")
                all_ok = all_ok and ok
            summary = "  ·  ".join(parts)

            def update() -> None:
                try:
                    self.test_btn.set_enabled(True)
                    self.test_status.configure(
                        text=summary[:88], fg=OK_COLOR if all_ok else ERR_COLOR
                    )
                except tk.TclError:
                    pass

            try:
                self.root.after(0, update)
            except tk.TclError:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _set_hotkey_text(self, text: str) -> None:
        self.hotkey.configure(state="normal")
        self.hotkey.delete(0, "end")
        self.hotkey.insert(0, text)
        self.hotkey.configure(state="readonly")

    def _capture_start(self, _event=None) -> None:
        self._capturing = True
        self._cap_mods = set()
        self._set_hotkey_text("Press keys...")

    def _capture_stop(self, _event=None) -> None:
        if self._capturing:
            self._capturing = False
            self._set_hotkey_text(self._hotkey_value)

    def _capture_key(self, event) -> str:
        if not self._capturing:
            return "break"
        kind, part = keysym_part(event.keysym)
        if kind is None:
            return "break"
        if part == "escape":
            self._capturing = False
            self._set_hotkey_text(self._hotkey_value)
            return "break"
        if kind == "mod":
            self._cap_mods.add(part)
            shown = "+".join(m for m in MOD_ORDER if m in self._cap_mods)
            self._set_hotkey_text(shown + "+")
            return "break"
        self._hotkey_value = build_combo(self._cap_mods, part)
        self._capturing = False
        self._set_hotkey_text(self._hotkey_value)
        return "break"

    def _load_into_fields(self) -> None:
        self.groq_key.insert(0, self.settings.get("groq_api_key", ""))
        self.or_key.insert(0, self.settings.get("openrouter_api_key", ""))
        self._set_hotkey_text(self._hotkey_value)
        self.stt_model.set(self.settings.get("stt_model", DEFAULTS["stt_model"]))
        self.cleanup_model.set(self.settings.get("cleanup_model", DEFAULTS["cleanup_model"]))
        self.or_stt_model.set(
            self.settings.get("openrouter_stt_model", DEFAULTS["openrouter_stt_model"])
        )
        self.or_cleanup_model.set(
            self.settings.get("openrouter_cleanup_model", DEFAULTS["openrouter_cleanup_model"])
        )
        vocab = self.settings.get("custom_vocabulary", "")
        if vocab:
            self.vocab_text.insert("1.0", vocab)
        self._update_vocab_count()

    def _save(self) -> None:
        start_win = bool(self.start_with_windows.get())
        terms = normalize_vocabulary(self.vocab_text.get("1.0", "end"))
        settings = {
            "groq_api_key": self.groq_key.get().strip(),
            "openrouter_api_key": self.or_key.get().strip(),
            "hotkey": normalize_hotkey(self._hotkey_value),
            "trigger_mode": self.trigger_var.get() or "hold",
            "stt_model": to_groq_stt_model(self.stt_model.get()),
            "cleanup_model": to_groq_cleanup_model(self.cleanup_model.get()),
            "openrouter_stt_model": to_openrouter_stt_model(self.or_stt_model.get()),
            "openrouter_cleanup_model": to_openrouter_cleanup_model(self.or_cleanup_model.get()),
            "cleanup_enabled": bool(self.cleanup_enabled.get()),
            "cleanup_style": self.style_var.get() if self.style_var.get() in CLEANUP_STYLES else "natural",
            "custom_vocabulary": ", ".join(terms),
            "paste_method": self.paste_var.get() or "clipboard",
            "smart_spacing": bool(self.smart_spacing.get()),
            "context_enabled": bool(self.context_enabled.get()),
            "notifications": self.notif_var.get() or "errors_only",
            "start_with_windows": start_win,
        }
        save_settings(settings)
        configure_autostart(start_win)
        self.settings = settings
        self.on_save(settings)
        self.status_lbl.configure(text="Saved", fg=OK_COLOR)
        self.root.after(260, self.root.destroy)

    def run(self) -> None:
        self.root.mainloop()
