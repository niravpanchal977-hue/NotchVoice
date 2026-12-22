import os

from PyInstaller.__main__ import run as pyinstaller_run

HERE = os.path.dirname(os.path.abspath(__file__))
MAIN = os.path.join(HERE, "main.py")
DIST = os.path.join(HERE, "dist")
WORK = os.path.join(HERE, "build")


def build() -> None:
    args = [
        "--onefile",
        "--windowed",
        "--clean",
        "--noconfirm",
        "--name",
        "NotchVoice",
        "--distpath",
        DIST,
        "--workpath",
        WORK,
        "--specpath",
        WORK,
        "--hidden-import=PIL._tkinter_finder",
        "--hidden-import=pynput.keyboard._win32",
        "--hidden-import=pynput.mouse._win32",
        MAIN,
    ]
    pyinstaller_run(args)


if __name__ == "__main__":
    build()
