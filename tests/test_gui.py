"""Headless GUI tests (needs tkinter and a display, e.g. xvfb-run).

    xvfb-run -a python3 -m unittest tests.test_gui -v
"""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

try:
    import tkinter as tk
except ImportError:                                           # pragma: no cover
    raise unittest.SkipTest("tkinter not available")

import test_ipoddb as base                                    # noqa: E402
from test_sync import FFMPEG, make_audio                      # noqa: E402
import app_classic as appmod                                          # noqa: E402
import ipod_sync                                              # noqa: E402

setUpModule = base.setUpModule
tearDownModule = base.tearDownModule


def pump(root, cond, timeout=40.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            root.update()
        except tk.TclError:
            return cond()
        if cond():
            return True
        time.sleep(0.02)
    return False


class FakeDrop:
    def __init__(self, data):
        self.data = data


@unittest.skipUnless(FFMPEG, "ffmpeg not installed")
class GuiTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = appmod.TkinterDnD.Tk() if appmod.HAVE_DND else tk.Tk()
        except tk.TclError:
            self.skipTest("no display available (use xvfb-run)")
        self.root.withdraw()
        self.src = tempfile.mkdtemp(prefix="gui-songs-", dir=base.TMP)
        os.makedirs(os.path.join(self.src, "with space"))
        make_audio(os.path.join(self.src, "with space", "a one.mp3"), ["-c:a", "libmp3lame"],
                   dict(title="Gui One", artist="Tester"), freq=300)
        make_audio(os.path.join(self.src, "b.wav"), ["-c:a", "pcm_s16le"], freq=400)
        self.mp = base.libgpod_write(4)
        for i in range(5):
            os.makedirs(os.path.join(self.mp, "iPod_Control", "Music", f"F{i:02d}"), exist_ok=True)
        self.dbfile = base.dbfile(self.mp)
        patcher = mock.patch.object(appmod.messagebox, "showerror")
        self.showerror = patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def make_app(self, ipods=True, polling=False):
        finder = (lambda: [ipod_sync.open_ipod(self.mp, check_database=False)]) if ipods else (lambda: [])
        a = appmod.App(self.root, finder=finder, start_polling=polling)
        return a

    def refresh(self, a):
        a._apply_status(*a._snapshot())

    def log_text(self, a):
        return a.log.get("1.0", "end")

    def test_status_when_ipod_present(self):
        a = self.make_app()
        self.refresh(a)
        self.assertIsNotNone(a.ipod)
        self.assertIn("iPod ready", a.status_title.cget("text"))
        self.assertIn("4 songs", a.status_detail.cget("text"))
        self.assertEqual(str(a.btn_files.cget("state")), "normal")

    def test_status_when_no_ipod(self):
        a = self.make_app(ipods=False)
        self.refresh(a)
        self.assertIsNone(a.ipod)
        self.assertEqual(a.status_title.cget("text"), "No iPod found")
        self.assertIn("Connect your iPod first", a.zone_label.cget("text"))
        self.assertEqual(str(a.btn_files.cget("state")), "disabled")
        a.start([self.src])                                           # must refuse politely
        self.assertFalse(a.busy)
        self.assertIn("Connect your iPod first", self.log_text(a))

    def test_unusable_ipod_is_explained(self):
        raw = bytearray(base.read_db(self.mp))
        raw[0x30] = 2                                                  # signed database
        with open(self.dbfile, "wb") as f:
            f.write(raw)
        a = self.make_app()
        self.refresh(a)
        self.assertIsNone(a.ipod)
        self.assertEqual(a.status_title.cget("text"), "This iPod can't be used yet")
        self.assertIn("signed", a.status_detail.cget("text"))
        self.assertEqual(str(a.btn_files.cget("state")), "disabled")

    def test_drop_adds_songs_and_updates_ui(self):
        a = self.make_app()
        self.refresh(a)
        data = "{%s} %s" % (os.path.join(self.src, "with space"), os.path.join(self.src, "b.wav"))
        a._on_drop(FakeDrop(data))                                     # braces = Tk's quoting for spaces
        self.assertTrue(a.busy)
        self.assertIn("Working", a.zone_label.cget("text"))
        self.assertTrue(pump(self.root, lambda: not a.busy), "work never finished")
        text = self.log_text(a)
        self.assertIn("Done: 2 added", text)
        self.assertIn("Eject the iPod", text)
        tracks, _ = base.libgpod_dump(self.mp)
        self.assertEqual(len(tracks), 6)
        self.assertEqual(sorted(t[2] for t in tracks[4:]), ["Gui One", "b"])
        self.assertEqual(a.progress_label.cget("text"), "")
        self.assertFalse(a.btn_cancel.winfo_ismapped())
        self.showerror.assert_not_called()

    def test_dropping_again_reports_duplicates(self):
        a = self.make_app()
        self.refresh(a)
        for _ in range(2):
            a._on_drop(FakeDrop(self.src))
            self.assertTrue(pump(self.root, lambda: not a.busy))
        self.assertIn("2 already on the iPod", self.log_text(a))
        self.assertEqual(len(base.libgpod_dump(self.mp)[0]), 6)

    def test_polling_thread_finds_ipod(self):
        a = self.make_app(polling=True)
        self.assertTrue(pump(self.root, lambda: a.ipod is not None, timeout=10))
        self.assertIn("iPod ready", a.status_title.cget("text"))
        a._stop.set()

    def test_fatal_error_is_shown_and_ui_recovers(self):
        a = self.make_app()
        self.refresh(a)
        with mock.patch.object(ipod_sync, "_write_database_atomically", side_effect=OSError("disk gone")):
            a._on_drop(FakeDrop(self.src))
            self.assertTrue(pump(self.root, lambda: not a.busy))
        self.showerror.assert_called_once()
        self.assertIn("unchanged", self.log_text(a))
        self.assertEqual(len(base.libgpod_dump(self.mp)[0]), 4)
        self.assertEqual(str(a.btn_files.cget("state")), "normal")

    def test_status_survives_the_ipod_failing_mid_poll(self):
        a = self.make_app()
        err = OSError(22, "The request could not be performed because of an I/O device error")
        err.winerror = 1117
        with mock.patch.object(ipod_sync.IPod, "free_bytes", side_effect=err):
            self.refresh(a)                                           # must not raise
        self.assertIsNone(a.ipod)
        self.assertEqual(a.status_title.cget("text"), "This iPod can't be used yet")
        self.assertIn("1117", a.status_detail.cget("text"))
        self.refresh(a)                                               # and recovers once the iPod answers
        self.assertIsNotNone(a.ipod)

    def test_dying_ipod_shows_help_and_leaves_window_usable(self):
        a = self.make_app()
        self.refresh(a)
        err = OSError(22, "The request could not be performed because of an I/O device error")
        err.winerror = 1117

        def broken(fd):
            raise err
        with mock.patch.object(ipod_sync, "_RETRY_PAUSE", 0), mock.patch.object(ipod_sync.os, "fsync", broken):
            a._on_drop(FakeDrop(self.src))
            self.assertTrue(pump(self.root, lambda: not a.busy))
        self.showerror.assert_called_once()
        self.assertIn("lost contact", self.showerror.call_args[0][1])
        self.assertIn("Unplug the iPod", self.log_text(a))
        self.assertNotIn("Unexpected error", self.log_text(a))
        self.assertEqual(len(base.libgpod_dump(self.mp)[0]), 4)       # untouched
        self.assertEqual(str(a.btn_files.cget("state")), "normal")

    def test_bad_message_does_not_kill_the_event_pump(self):
        a = self.make_app()
        a.q.put(("progress", 1))                                      # malformed: would raise on unpacking
        a.q.put(("log", "info", "still alive"))
        with mock.patch.object(appmod, "write_crash_log") as crash:
            a._drain()
        crash.assert_called_once()
        self.assertIn("still alive", self.log_text(a))
        self.assertTrue(pump(self.root, lambda: False, timeout=0.5) is False)   # pump is rescheduled and running
        a.q.put(("log", "info", "second round"))
        self.assertTrue(pump(self.root, lambda: "second round" in self.log_text(a), timeout=5))

    def test_a_broken_done_message_does_not_lock_the_window(self):
        a = self.make_app()
        self.refresh(a)
        a.busy = True
        a.q.put(("done", object()))                                   # _on_done will blow up on this
        with mock.patch.object(appmod, "write_crash_log"):
            a._drain()
        self.assertFalse(a.busy)

    def test_closing_during_work_finishes_cleanly(self):
        a = self.make_app()
        self.refresh(a)
        with mock.patch.object(appmod.messagebox, "askyesno", return_value=True):
            a._on_drop(FakeDrop(self.src))
            a._on_close()                                              # user closes the window mid-copy
            self.assertTrue(a.closing)
            pump(self.root, lambda: False, timeout=8)                  # window destroys itself when done
        with self.assertRaises(tk.TclError):
            self.root.winfo_exists()
            self.root.update()
        tracks, _ = base.libgpod_dump(self.mp)                         # DB still valid, files match
        added = len(tracks) - 4
        files = [f for _, _, fs in os.walk(os.path.join(self.mp, "iPod_Control", "Music")) for f in fs]
        self.assertEqual(len(files), added)


if __name__ == "__main__":
    unittest.main()
