"""app.py's choice of browser for the window (no browser or iPod needed)."""
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import app                                                    # noqa: E402

EDGE = os.path.join(r"C:\Program Files (x86)", "Microsoft", "Edge", "Application", "msedge.exe")
CHROME = os.path.join(r"C:\Program Files", "Google", "Chrome", "Application", "chrome.exe")


def pretend_windows(existing, env=None):
    stack = mock.patch.multiple(app.sys, platform="win32")
    envp = mock.patch.dict(os.environ, env or {}, clear=True)
    isfile = mock.patch.object(app.os.path, "isfile", lambda p: p in existing)
    which = mock.patch.object(app.shutil, "which", lambda n: None)
    reg = mock.patch.object(app, "_windows_registry_path", lambda exe: None)
    return stack, envp, isfile, which, reg


class BrowserChoice(unittest.TestCase):
    def found(self, existing, env=None):
        patches = pretend_windows(existing, env)
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return app.browser_candidates()

    def test_edge_is_found_even_when_the_environment_has_no_program_files_variables(self):
        # what Git Bash can do to a Windows program's environment
        self.assertEqual(self.found({EDGE}), [EDGE])

    def test_edge_is_preferred_over_chrome(self):
        self.assertEqual(self.found({CHROME, EDGE}), [EDGE, CHROME])

    def test_chrome_alone_is_used(self):
        self.assertEqual(self.found({CHROME}), [CHROME])

    def test_the_registry_answer_is_used_for_unusual_install_folders(self):
        odd = r"D:\Apps\Edge\msedge.exe"
        for p in pretend_windows({odd}):
            p.start()
            self.addCleanup(p.stop)
        with mock.patch.object(app, "_windows_registry_path", lambda exe: odd if exe == "msedge.exe" else None):
            self.assertEqual(app.browser_candidates(), [odd])

    def test_nothing_found_means_no_window_and_never_a_browser_tab(self):
        for p in pretend_windows(set()):
            p.start()
            self.addCleanup(p.stop)
        self.assertFalse(hasattr(app, "webbrowser"))
        with mock.patch.object(app.server, "write_log"):
            self.assertFalse(app.open_window("http://127.0.0.1:1/?t=x"))

    def test_the_window_is_opened_as_an_app_with_its_own_profile(self):
        with mock.patch.object(app.subprocess, "Popen") as popen, mock.patch.object(app.server, "write_log"), \
                mock.patch.object(app, "profile_dir", return_value="/tmp/profile"):
            self.assertTrue(app.open_window("http://127.0.0.1:1/?t=x", browser="/bin/true"))
        args = popen.call_args[0][0]
        self.assertEqual(args[0], "/bin/true")
        self.assertIn("--app=http://127.0.0.1:1/?t=x", args)
        self.assertIn("--user-data-dir=/tmp/profile", args)

    def test_a_browser_that_will_not_start_falls_through_to_the_next_one(self):
        calls = []

        def popen(args, **kw):
            calls.append(args[0])
            if args[0] == "/first":
                raise OSError("nope")

        with mock.patch.object(app.subprocess, "Popen", popen), mock.patch.object(app.server, "write_log"), \
                mock.patch.object(app, "browser_candidates", return_value=["/first", "/second"]), \
                mock.patch.object(app, "profile_dir", return_value="/tmp/p"):
            self.assertTrue(app.open_window("http://x/"))
        self.assertEqual(calls, ["/first", "/second"])


class FakeEvent:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, f):
        self.handlers.append(f)
        return self


class FakeWindow:
    def __init__(self, confirm=True):
        self.events = mock.Mock(closing=FakeEvent())
        self.confirm = confirm
        self.asked = []

    def create_confirmation_dialog(self, title, message):
        self.asked.append(message)
        return self.confirm


class FakeWebview:
    """Just enough of pywebview to run app.run_native."""

    def __init__(self, confirm=True, fail=False, on_start=None):
        self.window = FakeWindow(confirm)
        self.fail, self.on_start = fail, on_start
        self.created, self.started = None, None

    def create_window(self, title, url, **kw):
        self.created = (title, url, kw)
        return self.window

    def start(self, **kw):
        self.started = kw
        if self.fail:
            raise RuntimeError("no WebView2 runtime")
        if self.on_start:
            self.on_start(self)


class FakeCore:
    def __init__(self, running=False):
        self.job_running = running
        self.keep_alive = False
        self.cancelled = False

    def cancel_job(self):
        self.cancelled = True
        self.job_running = False


class FakeHttpd:
    def __init__(self):
        self.stopped = False

    def shutdown(self):
        self.stopped = True


class FakeThread:
    def join(self, timeout=None):
        pass


class NativeWindow(unittest.TestCase):
    def run_native(self, wv, core=None):
        core = core or FakeCore()
        httpd = FakeHttpd()
        with mock.patch.object(app.server, "write_log"):
            ok = app.run_native(wv, core, httpd, FakeThread(), "http://127.0.0.1:5/?t=k")
        return ok, core, httpd

    def test_a_window_of_its_own_is_created(self):
        wv = FakeWebview()
        ok, core, httpd = self.run_native(wv)
        self.assertTrue(ok)
        title, url, kw = wv.created
        self.assertEqual((title, url), ("iPod Dropper", "http://127.0.0.1:5/?t=k"))
        self.assertEqual((kw["width"], kw["height"]), (1180, 780))
        self.assertTrue(httpd.stopped, "the server should stop when the window closes")
        self.assertTrue(core.keep_alive, "the window, not a timer, decides when the program ends")

    def test_windows_uses_the_edge_web_view(self):
        wv = FakeWebview()
        with mock.patch.object(app.sys, "platform", "win32"):
            self.run_native(wv)
        self.assertEqual(wv.started.get("gui"), "edgechromium")

    def test_a_window_that_cannot_start_hands_back_to_the_caller(self):
        ok, core, httpd = self.run_native(FakeWebview(fail=True))
        self.assertFalse(ok)
        self.assertFalse(core.keep_alive)
        self.assertFalse(httpd.stopped, "the server must keep running for the fallback window")

    def test_closing_while_songs_are_copying_asks_first(self):
        wv = FakeWebview(confirm=False)
        core = FakeCore(running=True)
        seen = []

        def on_start(w):
            seen.append(w.window.events.closing.handlers[0]())
            core.job_running = False                  # (a real window would simply stay open until the copy ends)
        wv.on_start = on_start
        self.run_native(wv, core)
        self.assertEqual(seen, [False], "answering No keeps the window open")
        self.assertFalse(core.cancelled)
        self.assertIn("still being copied", wv.window.asked[0])

    def test_closing_while_copying_and_confirming_stops_after_the_current_song(self):
        wv = FakeWebview(confirm=True)
        core = FakeCore(running=True)
        seen = []
        wv.on_start = lambda w: seen.append(w.window.events.closing.handlers[0]())
        ok, core, httpd = self.run_native(wv, core)
        self.assertEqual(seen, [True])
        self.assertTrue(core.cancelled)
        self.assertTrue(httpd.stopped)

    def test_closing_when_idle_just_closes(self):
        wv = FakeWebview()
        seen = []
        wv.on_start = lambda w: seen.append(w.window.events.closing.handlers[0]())
        self.run_native(wv)
        self.assertEqual(seen, [True])
        self.assertEqual(wv.window.asked, [])


if __name__ == "__main__":
    unittest.main()
