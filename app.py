"""iPod Dropper - drop songs onto your iPod, build playlists, put them in order.

    python app.py                 open the window
    python app.py --demo          try it with a pretend iPod (nothing real is touched)
    python app.py --demo --model MA127
    python app.py --classic       the old, plain window (app_classic.py)

How it works: the window is drawn with web technology, but nothing goes near the internet.  This
program starts a tiny server that listens only on this computer (server.py) and shows its page in
a window of its own (the pywebview package, which uses the web view built into Windows) - or, if
that is not installed, in an app-style Microsoft Edge / Google Chrome window.  Close the window
and the program ends.
"""
from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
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


def _dedupe(paths: List[str]) -> List[str]:
    seen, out = set(), []
    for p in paths:
        if not p:
            continue
        key = os.path.normcase(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _windows_registry_path(exe: str) -> Optional[str]:
    """Where Windows says `exe` (msedge.exe, chrome.exe...) is installed ('App Paths' keys)."""
    try:
        import winreg
    except ImportError:
        return None
    sub = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (0, getattr(winreg, "KEY_WOW64_32KEY", 0), getattr(winreg, "KEY_WOW64_64KEY", 0)):
            try:
                with winreg.OpenKey(hive, sub, 0, winreg.KEY_READ | view) as key:
                    value = winreg.QueryValueEx(key, "")[0]
                if value:
                    return os.path.expandvars(str(value)).strip('"')
            except OSError:
                continue
    return None


def browser_candidates() -> List[str]:
    """Browsers that can show a page as an app window, best first (Edge, Chrome, Brave)."""
    found: List[str] = []
    if sys.platform == "win32":
        # Git Bash and some launchers drop variables with brackets in the name, so the usual
        # folders are also listed literally.
        roots = _dedupe([os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
                         os.environ.get("ProgramW6432"), os.environ.get("LOCALAPPDATA"),
                         r"C:\Program Files (x86)", r"C:\Program Files"])
        for exe, parts in (("msedge.exe", ("Microsoft", "Edge", "Application")),
                           ("chrome.exe", ("Google", "Chrome", "Application")),
                           ("brave.exe", ("BraveSoftware", "Brave-Browser", "Application"))):
            reg = _windows_registry_path(exe)
            if reg:
                found.append(reg)
            for root in roots:
                found.append(os.path.join(root, *parts, exe))
    elif sys.platform == "darwin":
        for app in ("Microsoft Edge", "Google Chrome", "Brave Browser", "Chromium"):
            found.append(f"/Applications/{app}.app/Contents/MacOS/{app}")
    for name in ("microsoft-edge", "microsoft-edge-stable", "google-chrome", "google-chrome-stable",
                 "chromium", "chromium-browser", "brave-browser", "msedge", "chrome"):
        path = shutil.which(name)
        if path:
            found.append(path)
    return [p for p in _dedupe(found) if os.path.isfile(p)]


def profile_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    path = os.path.join(base, "iPodDropper", "profile")
    os.makedirs(path, exist_ok=True)
    return path


def open_window(url: str, browser: Optional[str] = None, size=(1180, 780)) -> bool:
    """Open `url` as an app-style Edge/Chrome window (no tabs, no address bar).  False if there is none."""
    for exe in ([browser] if browser else browser_candidates()):
        try:
            server.write_log(f"opening the window with {exe}")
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
    server.write_log("no Edge/Chrome found for an app window")
    return False


def load_native():
    """pywebview (a real application window around the system's web view), if it is installed."""
    try:
        import webview
        return webview
    except Exception:
        return None


def run_native(webview, core, httpd, thread, url: str) -> bool:
    """Show the page in its own application window; returns when that window is closed.

    False means the window could not be created (the caller then tries something else).
    """
    core.keep_alive = True                    # closing the window, not a timer, ends the program
    try:
        window = webview.create_window(APP_NAME, url, width=1180, height=780, min_size=(760, 520))

        def on_closing():
            if core.job_running:
                try:
                    stop = window.create_confirmation_dialog(
                        APP_NAME, "Songs are still being copied to the iPod.\n\n"
                                  "Stop after the current song and close?")
                except Exception:
                    stop = True
                if not stop:
                    return False
                core.cancel_job()
            return True

        window.events.closing += on_closing
        webview.start(gui="edgechromium" if sys.platform == "win32" else None)
    except Exception:
        server.write_log("native window failed:\n" + traceback.format_exc())
        core.keep_alive = False
        return False
    # the window is gone: let a copy that is still finishing its current song write its database
    end = time.time() + 12                    # (a stuck disk must not keep the program alive for minutes)
    while core.job_running and time.time() < end:
        time.sleep(0.2)
    httpd.shutdown()
    thread.join(10)
    return True


def parse(argv: Optional[List[str]]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="app.py", description="Put songs on a click-wheel iPod.")
    p.add_argument("--demo", action="store_true", help="use a pretend iPod instead of a real one")
    p.add_argument("--model", default="M9282", help="model number of the pretend iPod (default M9282)")
    p.add_argument("--classic", action="store_true", help="open the old plain window")
    p.add_argument("--no-window", action="store_true", help="only start the server and print the address")
    p.add_argument("--browsers", action="store_true", help="show which browser would be used for the window")
    p.add_argument("--web", action="store_true", help="use an Edge/Chrome app window instead of the native window")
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

    if args.browsers:
        found = browser_candidates()
        say("Browsers that can show the app window (the first one is used):")
        for path in found:
            say("  " + path)
        if not found:
            say("  none found - the page would open in your default browser instead")
        return 0

    lock = None
    if not args.demo and not args.no_window:
        lock = single_instance()
        if lock is None:
            alert(f"{APP_NAME} is already open - or still closing.\n\n"
                  "Look for its window in the taskbar. If there is none, wait about 15 seconds and "
                  "start it again. (Still stuck? End \"python\" or \"iPodDropper\" in Task Manager.)")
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
            server.serve(core, httpd)
            return 0
        thread = threading.Thread(target=server.serve, args=(core, httpd), daemon=True, name="server")
        thread.start()
        webview = None if (args.web or args.browser) else load_native()
        if webview is not None and run_native(webview, core, httpd, thread, url):
            return 0
        if not open_window(url, args.browser):
            httpd.shutdown()
            alert(f"{APP_NAME} could not open its window.\n\n"
                  "Install the window component once:\n    python -m pip install pywebview\n\n"
                  "(or use the ready-made iPodDropper.exe from the Releases page).\n\n"
                  f"Details: {server.log_file_path()}")
            return 1
        say("The native window is not available here, so an Edge/Chrome app window was opened.")
        while thread.is_alive():              # the window sends a heartbeat; the server ends when it stops
            thread.join(0.5)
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
