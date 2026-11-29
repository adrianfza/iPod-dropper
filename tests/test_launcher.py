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

    def test_nothing_found_means_the_default_browser_is_used(self):
        for p in pretend_windows(set()):
            p.start()
            self.addCleanup(p.stop)
        with mock.patch.object(app.webbrowser, "open", return_value=True) as opened, \
                mock.patch.object(app.server, "write_log"), mock.patch.object(app, "say"):
            self.assertTrue(app.open_window("http://127.0.0.1:1/?t=x"))
        opened.assert_called_once()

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


if __name__ == "__main__":
    unittest.main()
