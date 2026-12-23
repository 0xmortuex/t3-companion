"""Tray icon: shows what T3 Code is doing, and keeps the PC awake while an AI works."""

import ctypes
import logging
import os
import sys
import threading
import webbrowser
import winreg
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pystray
from PIL import Image, ImageDraw

from . import t3data, web

LOCAL = Path(os.environ["LOCALAPPDATA"])
DATA = LOCAL / "t3-companion"
AWAKE_OFF = DATA / "keep-awake-off"  # exists = the user switched keep-awake off
T3_APP = LOCAL / "Programs" / "t3code" / "T3 Code (Beta).exe"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "t3-companion"
POLL_SECONDS = 10
ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
COLORS = {"idle": "#8a8a8a", "working": "#3b82f6", "waiting": "#f59e0b", "error": "#dc2626"}


def describe(status: dict[str, list[dict]]) -> tuple[str, str]:
    working, waiting = len(status["working"]), len(status["waiting"])
    if waiting:
        return "waiting", f"T3: {waiting} waiting for you, {working} working"
    if working:
        return "working", f"T3: {working} working"
    return "idle", "T3: nothing running"


def draw(state: str) -> Image.Image:
    image = Image.new("RGBA", (64, 64))
    pen = ImageDraw.Draw(image)
    pen.rounded_rectangle((2, 2, 62, 62), 16, fill=COLORS[state])
    pen.rectangle((16, 18, 48, 26), fill="white")
    pen.rectangle((28, 18, 36, 48), fill="white")
    return image


def set_awake(on: bool) -> None:
    # Windows ties this to the calling thread, so only the poll thread may call it.
    flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0)
    if not ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags)):
        raise OSError("Windows refused the keep-awake request")


def poll(icon: pystray.Icon, stop: threading.Event) -> None:
    shown, awake = None, False
    while not stop.is_set():
        try:
            status = t3data.status()
            state, text = describe(status)
            # Waiting chats don't count: nothing runs until the user answers.
            want = bool(status["working"]) and not AWAKE_OFF.exists()
        except Exception as error:
            state, text, want = "error", f"Can't read T3 ({type(error).__name__})", False
            if shown != (state, text):
                logging.exception("could not read T3")
        if want != awake:
            set_awake(want)
            awake = want
        if shown != (state, text):
            icon.icon, icon.title = draw(state), text
            shown = (state, text)
        stop.wait(POLL_SECONDS)


def starts_with_windows() -> bool:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        try:
            winreg.QueryValueEx(key, NAME)
        except FileNotFoundError:
            return False
    return True


def toggle_startup() -> None:
    on = starts_with_windows()
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if on:
            winreg.DeleteValue(key, NAME)
        else:
            program = Path(sys.executable).with_name(f"{NAME}.exe")
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, f'"{program}"')


def toggle_awake() -> None:
    if AWAKE_OFF.exists():
        AWAKE_OFF.unlink()
    else:
        AWAKE_OFF.touch()


def main() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    log = RotatingFileHandler(DATA / "log.txt", maxBytes=500_000, backupCount=1, encoding="utf-8")
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(message)s", handlers=[log])
    url = f"http://127.0.0.1:{web.PORT}/"
    try:
        server = web.start()
    except OSError:
        webbrowser.open(url)  # already running: show it instead of adding a second icon
        return
    stop = threading.Event()

    def run(icon: pystray.Icon) -> None:
        icon.visible = True
        try:
            poll(icon, stop)
        except Exception:
            logging.exception("the tray icon stopped updating")
            icon.icon, icon.title = draw("error"), "T3 Companion stopped updating. See its log file."

    def leave(icon: pystray.Icon) -> None:
        stop.set()
        server.shutdown()
        icon.stop()

    item, line = pystray.MenuItem, pystray.Menu.SEPARATOR
    menu = pystray.Menu(
        item("Open dashboard", lambda: webbrowser.open(url), default=True),
        item("Open T3 Code", lambda: os.startfile(T3_APP), enabled=T3_APP.exists()),
        line,
        item(
            "Keep PC awake while AIs work",
            lambda: toggle_awake(),
            checked=lambda _: not AWAKE_OFF.exists(),
        ),
        item(
            "Start with Windows",
            lambda: toggle_startup(),
            checked=lambda _: starts_with_windows(),
        ),
        line,
        item("Quit", leave),
    )
    pystray.Icon(NAME, draw("idle"), "T3 Companion", menu).run(setup=run)


if __name__ == "__main__":
    main()
