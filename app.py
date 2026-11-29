"""iPod Dropper - drop songs onto your iPod, build playlists, put them in order.

    python app.py                 open the window
    python app.py --demo          try it with a pretend iPod (nothing real is touched)
    python app.py --demo --model MA127
    python app.py --classic       the old, plain window (app_classic.py)

How it works: this program starts a tiny web server that listens only on this computer
(server.py) and opens the page in an app-style window of Microsoft Edge or Google Chrome, which
every Windows 10/11 PC already has.  Close the window and the program ends by itself.
"""
from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import traceback
import webbrowser
from typing import List, Optional

import server
from version import __version__

APP_NAME = "iPod Dropper"
LOCK_PORT = 47653           # only one copy at a time may change the iPod


def say(text: str) -> None:
    """print() that survives a --windowed build, where there is no console."""
    if sys.stdout is not None:
        try:
            print(text, flush=True)
        except Exception:
            pass


def alert(text: str) -> None:
    """Show a message even without a console (Windows message box), else print it."""
    say(text)
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x10)
        except Exception:
            pass


def single_instance() -> Optional[socket.socket]:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        s.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        s.close()
        return None
    return s


def browser_candidates() -> List[str]:
    """Browsers that can show a page as an app window, best first."""
    found: List[str] = []
    if sys.platform == "win32":
        roots = [os.environ.get(k) for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
        for root in filter(None, roots):
            found.append(os.path.join(root, "Microsoft", "Edge", "Application", "msedge.exe"))
        for root in filter(None, roots):
            found.append(os.path.join(root, "Google", "Chrome", "Application", "chrome.exe"))
        for root in filter(None, roots):
            found.append(os.path.join(root, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"))
    elif sys.platform == "darwin":
        for app in ("Microsoft Edge", "Google Chrome", "Brave Browser", "Chromium"):
            found.append(f"/Applications/{app}.app/Contents/MacOS/{app}")
    for name in ("microsoft-edge", "microsoft-edge-stable", "google-chrome", "google-chrome-stable",
                 "chromium", "chromium-browser", "brave-browser", "msedge", "chrome"):
        path = shutil.which(name)
        if path:
            found.append(path)
    return [p for p in found if os.path.isfile(p)]


def profile_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    path = os.path.join(base, "iPodDropper", "profile")
    os.makedirs(path, exist_ok=True)
    return path


def open_window(url: str, browser: Optional[str] = None, size=(1180, 780)) -> bool:
    """Open `url` as an app window.  Falls back to the default browser's normal tab."""
    for exe in ([browser] if browser else browser_candidates()):
        try:
            args = [exe, f"--app={url}", f"--user-data-dir={profile_dir()}",
                    f"--window-size={size[0]},{size[1]}", "--no-first-run",
                    "--no-default-browser-check", "--disable-features=Translate,msEdgeSidebarV2"]
            if sys.platform == "linux" and os.geteuid() == 0:        # containers / CI
                args.append("--no-sandbox")
            subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, close_fds=True)
            return True
        except OSError:
            continue
    try:
        return bool(webbrowser.open(url))
    except Exception:
        return False


def parse(argv: Optional[List[str]]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="app.py", description="Put songs on a click-wheel iPod.")
    p.add_argument("--demo", action="store_true", help="use a pretend iPod instead of a real one")
    p.add_argument("--model", default="M9282", help="model number of the pretend iPod (default M9282)")
    p.add_argument("--classic", action="store_true", help="open the old plain window")
    p.add_argument("--no-window", action="store_true", help="only start the server and print the address")
    p.add_argument("--browser", help="path of the browser to use for the window")
    p.add_argument("--port", type=int, default=0, help=argparse.SUPPRESS)
    p.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    return p.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse(argv)
    if args.classic:
        try:
            import app_classic
        except ImportError:
            alert("The classic window is not part of this build.")
            return 1
        app_classic.main()
        return 0

    lock = None
    if not args.demo and not args.no_window:
        lock = single_instance()
        if lock is None:
            alert(f"{APP_NAME} is already open.\nLook for its window (or in the taskbar).")
            return 1

    demo = None
    core = None
    try:
        if args.demo:
            import demo as demo_mod
            demo = demo_mod.Demo(model=args.model)
            core = server.Core(finder=demo.finder, opener=demo.opener)
        else:
            core = server.Core()
        httpd, base = server.make_server(core, args.port)
        url = f"{base}/?t={core.token}"
        if args.no_window:
            say(url)
        elif not open_window(url, args.browser):
            alert(f"Could not open a window.\nOpen this address in a browser:\n{url}")
        server.serve(core, httpd)
        return 0
    except Exception:
        text = traceback.format_exc()
        server.write_log(text)
        alert(f"{APP_NAME} could not start.\n\n{text.strip().splitlines()[-1]}\n\n"
              f"Details: {server.log_file_path()}")
        return 1
    finally:
        if core is not None:
            core.close()
        if demo is not None:
            demo.close()
        if lock is not None:
            lock.close()


if __name__ == "__main__":
    sys.exit(main())
