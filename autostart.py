import os
import subprocess
import sys
from pathlib import Path


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def configure_autostart(enable: bool) -> None:
    appdata = os.environ.get("APPDATA", "")
    if not appdata:
        return
    startup_dir = (
        Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    )
    shortcut_path = startup_dir / "NotchVoice.lnk"
    legacy_shortcut = startup_dir / "WindowsDictation.lnk"
    if legacy_shortcut.exists():
        try:
            legacy_shortcut.unlink()
        except OSError:
            pass

    if enable:
        if getattr(sys, "frozen", False):
            target = Path(sys.executable)
            args = ""
            work_dir = str(target.parent)
        else:
            py_exe = Path(sys.executable)
            pyw_exe = py_exe.with_name("pythonw.exe")
            target = pyw_exe if pyw_exe.exists() else py_exe
            main_py = Path(__file__).resolve().parent / "main.py"
            args = f'"{main_py}"'
            work_dir = str(main_py.parent)

        lines = [
            "$ws = New-Object -ComObject WScript.Shell",
            f"$sc = $ws.CreateShortcut({_ps_quote(str(shortcut_path))})",
            f"$sc.TargetPath = {_ps_quote(str(target))}",
            f"$sc.WorkingDirectory = {_ps_quote(work_dir)}",
        ]
        if args:
            lines.append(f"$sc.Arguments = {_ps_quote(args)}")
        lines.append("$sc.Save()")
        script = "; ".join(lines)
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", script],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except Exception:
            pass
    else:
        if shortcut_path.exists():
            try:
                shortcut_path.unlink()
            except OSError:
                pass
