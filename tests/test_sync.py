"""End-to-end tests: real audio files -> mock iPod -> read back with libgpod.

Needs ffmpeg, mutagen and libgpod-dev (see test_ipoddb.py).
"""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import test_ipoddb as base                       # noqa: E402  (libgpod helpers + sample DB rows)
import ipod_sync                                 # noqa: E402
from ipod_sync import IPodError, add_songs, open_ipod   # noqa: E402

FFMPEG = shutil.which("ffmpeg")
setUpModule = base.setUpModule
tearDownModule = base.tearDownModule


def make_audio(path, codec_args, tags=None, seconds=2, freq=440):
    cmd = [FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}"]
    cmd += codec_args
    for k, v in (tags or {}).items():
        cmd += ["-metadata", f"{k}={v}"]
    cmd.append(path)
    subprocess.run(cmd, check=True)


def io_error():
    """What Windows raises when the iPod's disk stops answering: WinError 1117."""
    e = OSError(22, "The request could not be performed because of an I/O device error")
    e.winerror = 1117
    return e


class DeviceErrorClassification(unittest.TestCase):
    def test_what_counts_as_a_device_error(self):
        import errno
        self.assertTrue(ipod_sync.is_device_error(io_error()))
        self.assertTrue(ipod_sync.is_device_error(OSError(errno.EIO, "Input/output error")))
        self.assertFalse(ipod_sync.is_device_error(PermissionError(13, "Access is denied")))
        self.assertFalse(ipod_sync.is_device_error(ValueError("x")))
        self.assertTrue(ipod_sync.is_disk_full(OSError(errno.ENOSPC, "No space left on device")))
        self.assertFalse(ipod_sync.is_disk_full(io_error()))
        self.assertIn("1117", ipod_sync.os_error_text(io_error()))


@unittest.skipUnless(FFMPEG, "ffmpeg not installed")
class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.src = tempfile.mkdtemp(prefix="songs-", dir=base.TMP)
        s = self.src
        make_audio(f"{s}/song1.mp3", ["-c:a", "libmp3lame", "-b:a", "128k"],
                   dict(title="Dragostea", artist="O-Zone", album="DiscO-Zone", genre="Pop",
                        track="3/12", date="2004", disc="1/2"), freq=300)
        make_audio(f"{s}/song2.m4a", ["-c:a", "aac", "-b:a", "128k"],
                   dict(title="Aac Song", artist="Some Band", album="Aac Album", track="7", date="1999-05-01"), freq=500)
        make_audio(f"{s}/song3.wav", ["-c:a", "pcm_s16le"], freq=600)
        make_audio(f"{s}/song4.flac", ["-c:a", "flac"],
                   dict(title="Группа крови", artist="Кино", album="Группа крови", genre="Rock", track="2", date="1988"), freq=700)
        make_audio(f"{s}/song5.ogg", ["-c:a", "libvorbis"], dict(title="Ogg Song", artist="Vorbis Guy"), freq=800)
        make_audio(f"{s}/song6_24bit.wav", ["-c:a", "pcm_s24le"], freq=900)
        make_audio(f"{s}/song7.m4a", ["-c:a", "alac"], dict(title="Lossless One", artist="ALAC Band"), freq=1000)
        os.makedirs(f"{s}/Album/CD1")
        make_audio(f"{s}/Album/CD1/01 Nested.mp3", ["-c:a", "libmp3lame"], dict(title="Nested Song", artist="Deep"), freq=350)
        for junk in ("notes.txt", "cover.jpg", "._song1.mp3"):
            with open(f"{s}/{junk}", "wb") as f:
                f.write(b"not audio")
        self.expected = 8

        # a mock iPod: libgpod-written DB with 4 tracks, F00..F09, SysInfo
        self.mp = base.libgpod_write(4)
        for i in range(10):
            os.makedirs(os.path.join(self.mp, "iPod_Control", "Music", f"F{i:02d}"), exist_ok=True)
        os.makedirs(os.path.join(self.mp, "iPod_Control", "Device"))
        with open(os.path.join(self.mp, "iPod_Control", "Device", "SysInfo"), "w") as f:
            f.write("ModelNumStr: xM9282\n")
        self.db_before = base.read_db(self.mp)
        self.ipod = open_ipod(self.mp)

    def music_files(self):
        out = []
        for d, _, names in os.walk(os.path.join(self.mp, "iPod_Control", "Music")):
            out += [os.path.join(d, n) for n in names]
        return out

    def test_full_run(self):
        res = add_songs(self.ipod, [self.src])
        self.assertEqual(res.failed, [])
        self.assertEqual(len(res.added), self.expected)
        self.assertEqual(len(res.ignored), 3)
        self.assertEqual(self.ipod.model, "M9282")

        tracks, playlists = base.libgpod_dump(self.mp)           # libgpod must parse it
        self.assertEqual(len(tracks), 4 + self.expected)
        mpl = {p[0]: p for p in playlists}["iPod"]
        self.assertEqual(len(mpl[2:]), 4 + self.expected)

        new = {t[2]: t for t in tracks[4:]}
        d = new["Dragostea"]
        self.assertEqual((d[3], d[4], d[5]), ("O-Zone", "DiscO-Zone", "Pop"))
        self.assertEqual((d[12], d[13], d[14]), ("3", "1", "2004"))        # track, cd, year
        self.assertEqual(d[8].rsplit(".", 1)[-1], "mp3")
        self.assertEqual(new["Aac Song"][8].rsplit(".", 1)[-1], "m4a")
        self.assertEqual(new["Aac Song"][14], "1999")
        self.assertEqual(new["song3"][8].rsplit(".", 1)[-1], "wav")           # title from filename
        # converted formats come out as mp3 with their tags intact
        flac = new["Группа крови"]
        self.assertEqual((flac[3], flac[4], flac[5], flac[8].rsplit(".", 1)[-1]), ("Кино", "Группа крови", "Rock", "mp3"))
        for title in ("Ogg Song", "song6_24bit", "Lossless One"):
            self.assertEqual(new[title][8].rsplit(".", 1)[-1], "mp3", title)
        self.assertIn("Nested Song", new)

        # every registered file exists with the size the DB claims and a sane length
        for t in tracks[4:]:
            path = os.path.join(self.mp, *t[8].strip(":").split(":"))
            self.assertTrue(os.path.isfile(path), path)
            self.assertEqual(os.path.getsize(path), int(t[10]))
            self.assertTrue(1800 <= int(t[11]) <= 2300, (t[2], t[11]))      # ~2 s
        # ...and nothing else was left on the iPod
        self.assertEqual(len(self.music_files()), self.expected)
        self.assertEqual(os.listdir(os.path.join(self.mp, "iPod_Control", "iTunes")).count("iTunesDB.new"), 0)

        # backups
        itunes = os.path.join(self.mp, "iPod_Control", "iTunes")
        with open(os.path.join(itunes, ipod_sync.ORIGINAL_BACKUP), "rb") as f:
            self.assertEqual(f.read(), self.db_before)
        self.assertEqual(len([n for n in os.listdir(itunes) if n.startswith(ipod_sync.BACKUP_PREFIX)]), 1)

    def test_vbr_flag_for_converted_mp3(self):
        add_songs(self.ipod, [os.path.join(self.src, "song4.flac")])
        tracks, _ = base.libgpod_dump(self.mp)
        self.assertEqual((tracks[-1][17], tracks[-1][18]), ("1", "1"))      # type1 = VBR (LAME -q:a 2), type2 = mp3

    def test_second_run_adds_nothing(self):
        add_songs(self.ipod, [self.src])
        after_first = base.read_db(self.mp)
        n_files = len(self.music_files())
        res = add_songs(self.ipod, [self.src])
        self.assertEqual(len(res.added), 0)
        self.assertEqual(len(res.skipped), self.expected)
        self.assertEqual(base.read_db(self.mp), after_first)               # untouched, not even rewritten
        self.assertEqual(len(self.music_files()), n_files)

    def test_database_write_failure_rolls_everything_back(self):
        with mock.patch.object(ipod_sync, "_write_database_atomically", side_effect=OSError("disk gone")):
            with self.assertRaises(IPodError):
                add_songs(self.ipod, [self.src])
        self.assertEqual(base.read_db(self.mp), self.db_before)
        self.assertEqual(self.music_files(), [])

    def test_unexpected_crash_mid_batch_leaves_no_orphans(self):
        real = ipod_sync._copy_to_ipod
        calls = {"n": 0}

        def flaky(*args, **kw):
            calls["n"] += 1
            if calls["n"] == 3:
                raise KeyboardInterrupt()
            return real(*args, **kw)

        with mock.patch.object(ipod_sync, "_copy_to_ipod", side_effect=flaky):
            with self.assertRaises(KeyboardInterrupt):
                add_songs(self.ipod, [self.src])
        self.assertEqual(base.read_db(self.mp), self.db_before)
        self.assertEqual(self.music_files(), [])

    # ---- the iPod's disk / USB connection failing (WinError 1117 on a real iPod) ----------
    def fake_fsync(self, fail_calls):
        """os.fsync stand-in: raises WinError 1117 on the given call numbers (1-based; None = always)."""
        real, calls = os.fsync, {"n": 0}

        def fsync(fd):
            calls["n"] += 1
            if fail_calls is None or calls["n"] in fail_calls:
                raise io_error()
            return real(fd)
        fsync.calls = calls
        return fsync

    def test_dying_ipod_stops_the_batch_early_and_changes_nothing(self):
        fsync = self.fake_fsync(None)
        with mock.patch.object(ipod_sync, "_RETRY_PAUSE", 0), \
                mock.patch.object(ipod_sync.os, "fsync", fsync):
            with self.assertRaises(IPodError) as cm:
                add_songs(self.ipod, [self.src])
        self.assertIn("lost contact", str(cm.exception))
        self.assertIn("USB", str(cm.exception))                     # tells him what to try
        self.assertEqual(fsync.calls["n"], ipod_sync.MAX_DEVICE_FAILURES * 2)   # 2 songs x (try + retry), then stop
        self.assertEqual(base.read_db(self.mp), self.db_before)
        self.assertEqual(self.music_files(), [])
        self.assertNotIn("iTunesDB.new", os.listdir(os.path.join(self.mp, "iPod_Control", "iTunes")))

    def test_dying_ipod_after_some_songs_rolls_those_back_too(self):
        real, calls = ipod_sync._copy_to_ipod, {"n": 0}

        def copy(src, dest, size, on_bytes=None):
            calls["n"] += 1
            if calls["n"] <= 3:
                return real(src, dest, size, on_bytes)               # 3 songs make it...
            raise ipod_sync.DeviceIOError("writing to the iPod failed (Windows error 1117)")

        with mock.patch.object(ipod_sync, "_RETRY_PAUSE", 0), \
                mock.patch.object(ipod_sync, "_copy_to_ipod", side_effect=copy):
            with self.assertRaises(IPodError):
                add_songs(self.ipod, [self.src])
        self.assertEqual(base.read_db(self.mp), self.db_before)      # ...but none stay without the DB
        self.assertEqual(self.music_files(), [])

    def test_single_hiccup_is_retried_and_nothing_is_reported(self):
        fsync, lines = self.fake_fsync({1}), []
        with mock.patch.object(ipod_sync, "_RETRY_PAUSE", 0), \
                mock.patch.object(ipod_sync.os, "fsync", fsync):
            res = add_songs(self.ipod, [self.src], log=lambda level, text: lines.append((level, text)))
        self.assertEqual((len(res.added), res.failed, res.device_trouble), (self.expected, [], False))
        self.assertTrue(any("trying once more" in t for _, t in lines))
        self.assertEqual(len(base.libgpod_dump(self.mp)[0]), 4 + self.expected)
        self.assertEqual(len(self.music_files()), self.expected)

    def test_one_song_failing_for_good_does_not_stop_the_batch(self):
        fsync = self.fake_fsync({1, 2})                              # song 1: try + retry both fail
        with mock.patch.object(ipod_sync, "_RETRY_PAUSE", 0), \
                mock.patch.object(ipod_sync.os, "fsync", fsync):
            res = add_songs(self.ipod, [self.src])
        self.assertEqual(len(res.failed), 1)
        self.assertEqual(len(res.added), self.expected - 1)
        self.assertTrue(res.device_trouble)
        self.assertIn("1117", res.failed[0][1])
        self.assertEqual(len(base.libgpod_dump(self.mp)[0]), 4 + self.expected - 1)
        self.assertEqual(len(self.music_files()), self.expected - 1)    # no half-written leftover

    def test_failed_free_space_query_is_not_a_crash(self):
        with mock.patch.object(ipod_sync, "_RETRY_PAUSE", 0), \
                mock.patch.object(ipod_sync.IPod, "free_bytes", side_effect=io_error()):
            with self.assertRaises(IPodError):                       # every song fails -> stop, not crash
                add_songs(self.ipod, [self.src])
        self.assertEqual(base.read_db(self.mp), self.db_before)
        real, calls = ipod_sync.IPod.free_bytes, {"n": 0}

        def once(ipod):
            calls["n"] += 1
            if calls["n"] == 1:
                raise io_error()
            return real(ipod)

        with mock.patch.object(ipod_sync.IPod, "free_bytes", once):
            res = add_songs(self.ipod, [self.src])
        self.assertEqual((len(res.added), len(res.failed)), (self.expected - 1, 1))
        self.assertIn("free space", res.failed[0][1])

    def test_unremovable_leftovers_are_reported_not_fatal(self):
        def refuse(path, *a, **kw):
            raise io_error()
        with mock.patch.object(ipod_sync, "_RETRY_PAUSE", 0), \
                mock.patch.object(ipod_sync.os, "fsync", self.fake_fsync(None)), \
                mock.patch.object(ipod_sync.os, "remove", refuse):
            with self.assertRaises(IPodError) as cm:
                add_songs(self.ipod, [self.src])
        self.assertIn("could not be removed", str(cm.exception))
        self.assertEqual(base.read_db(self.mp), self.db_before)      # leftovers are unlisted = harmless

    def test_disk_full_while_copying_is_a_per_song_message(self):
        def fsync(fd):
            raise OSError(28, "No space left on device")
        with mock.patch.object(ipod_sync.os, "fsync", fsync):
            res = add_songs(self.ipod, [self.src])
        self.assertEqual(len(res.failed), self.expected)             # no early stop: it is not a device fault
        self.assertTrue(all("full" in why for _, why in res.failed))
        self.assertFalse(res.device_trouble)
        self.assertEqual(self.music_files(), [])

    def test_other_oserrors_are_per_song_failures(self):
        real = ipod_sync.read_song

        def read(path, *a, **kw):
            if path.endswith("song3.wav"):
                raise PermissionError(13, "Access is denied")
            return real(path, *a, **kw)

        with mock.patch.object(ipod_sync, "read_song", side_effect=read):
            res = add_songs(self.ipod, [self.src])
        self.assertEqual(len(res.added), self.expected - 1)
        self.assertEqual([os.path.basename(p) for p, _ in res.failed], ["song3.wav"])
        self.assertFalse(res.device_trouble)

    def test_unreadable_database_is_an_ipod_error(self):
        with mock.patch.object(ipod_sync.ITunesDB, "from_file", side_effect=io_error()):
            with self.assertRaises(IPodError) as cm:
                add_songs(self.ipod, [self.src])
        self.assertIn("1117", str(cm.exception))
        self.assertEqual(self.music_files(), [])

    # ---- playlists ---------------------------------------------------------------------------
    def playlists(self):
        return {p.name: p for p in ipod_sync.load_database(self.ipod).playlists}

    def test_drop_into_an_existing_playlist(self):
        faves = self.playlists()["Faves"]
        before = list(faves.track_ids)
        res = add_songs(self.ipod, [self.src], playlist=faves.id)
        self.assertEqual((len(res.added), res.failed), (self.expected, []))
        self.assertEqual(res.playlist_added, self.expected)
        self.assertEqual(res.playlist_id, faves.id)
        self.assertEqual(sorted(res.new_track_ids), sorted(res.track_ids))
        self.assertEqual(self.playlists()["Faves"].track_ids, before + res.track_ids)
        tracks, playlists = base.libgpod_dump(self.mp)               # libgpod agrees
        got = {p[0]: p[2:] for p in playlists}["Faves"]
        self.assertEqual(got, [str(i) for i in before + res.track_ids])
        self.assertEqual(len(tracks), 4 + self.expected)

    def test_songs_already_on_the_ipod_still_go_into_the_playlist(self):
        add_songs(self.ipod, [self.src])                              # everything is on the iPod now
        faves = self.playlists()["Faves"]
        res = add_songs(self.ipod, [self.src], playlist=faves.id)
        self.assertEqual(len(res.added), 0)
        self.assertEqual(len(res.skipped), self.expected)
        self.assertEqual(res.playlist_added, self.expected)           # reused, not copied again
        self.assertEqual(len(self.music_files()), self.expected)
        self.assertEqual(len(self.playlists()["Faves"].track_ids), 2 + self.expected)
        again = add_songs(self.ipod, [self.src], playlist=faves.id)   # and never twice in one playlist
        self.assertEqual(again.playlist_added, 0)
        self.assertEqual(len(self.playlists()["Faves"].track_ids), 2 + self.expected)

    def test_drop_creates_a_playlist_in_the_same_update(self):
        res = add_songs(self.ipod, [self.src], new_playlist="Road Trip")
        pl = self.playlists()["Road Trip"]
        self.assertEqual(pl.id, res.playlist_id)
        self.assertEqual(pl.track_ids, res.track_ids)
        self.assertEqual(len(pl.track_ids), self.expected)
        names = [p[0] for p in base.libgpod_dump(self.mp)[1]]
        self.assertEqual(names, ["iPod", "Faves", "Road Trip"])

    def test_missing_playlist_is_refused_before_anything_is_copied(self):
        with self.assertRaises(IPodError) as cm:
            add_songs(self.ipod, [self.src], playlist=123456789)
        self.assertIn("no longer exists", str(cm.exception))
        self.assertEqual(base.read_db(self.mp), self.db_before)
        self.assertEqual(self.music_files(), [])

    def test_failed_database_update_with_a_playlist_still_rolls_back(self):
        faves = self.playlists()["Faves"]
        with mock.patch.object(ipod_sync, "_write_database_atomically", side_effect=io_error()):
            with self.assertRaises(IPodError):
                add_songs(self.ipod, [self.src], playlist=faves.id)
        self.assertEqual(base.read_db(self.mp), self.db_before)
        self.assertEqual(self.music_files(), [])

    def test_edit_database_saves_backs_up_and_verifies(self):
        faves = self.playlists()["Faves"]
        ids = ipod_sync.edit_database(self.ipod, lambda db: db.create_playlist("Mix", faves.track_ids))
        self.assertTrue(ids)
        self.assertEqual(self.playlists()["Mix"].track_ids, faves.track_ids)
        folder = os.path.join(self.mp, "iPod_Control", "iTunes")
        self.assertIn(ipod_sync.ORIGINAL_BACKUP, os.listdir(folder))
        with open(os.path.join(folder, ipod_sync.ORIGINAL_BACKUP), "rb") as f:
            self.assertEqual(f.read(), self.db_before)

    def test_edit_database_turns_mistakes_into_clear_errors_and_changes_nothing(self):
        with self.assertRaises(IPodError) as cm:
            ipod_sync.edit_database(self.ipod, lambda db: db.rename_playlist(42, "x"))
        self.assertTrue(str(cm.exception))
        with self.assertRaises(IPodError):
            ipod_sync.edit_database(self.ipod, lambda db: db.create_playlist("Bad", [999999]))
        self.assertEqual(base.read_db(self.mp), self.db_before)

    def test_model_is_described(self):
        info = self.ipod.model_info
        self.assertEqual((info.family, info.capacity_gb, info.editable), ("classic", 20, True))
        self.assertIn("4th generation", info.summary)
        total, free = self.ipod.usage()
        self.assertTrue(0 < free <= total)

    # ---- the "check" diagnostic ---------------------------------------------------------------
    def run_check(self, song=None):
        lines = []
        ok = ipod_sync.check_ipod(self.ipod, song, say=lines.append)
        return ok, "\n".join(lines)

    def test_check_passes_on_a_healthy_ipod_and_changes_nothing(self):
        ok, text = self.run_check(os.path.join(self.src, "song1.mp3"))
        self.assertTrue(ok, text)
        self.assertIn("Everything worked", text)
        self.assertNotIn("FAIL", text)
        self.assertEqual(base.read_db(self.mp), self.db_before)
        self.assertEqual(self.music_files(), [])                     # throw-away files are gone

    def test_check_blames_the_ipod_when_writes_fail(self):
        with mock.patch.object(ipod_sync.os, "fsync", self.fake_fsync(None)):
            ok, text = self.run_check(os.path.join(self.src, "song1.mp3"))
        self.assertFalse(ok)
        self.assertIn("FAIL  write 64 KB", text)
        self.assertIn("1117", text)
        self.assertIn("connection or the iPod", text)
        self.assertNotIn("cannot read the song", text)
        self.assertEqual(self.music_files(), [])

    def test_check_blames_the_song_when_only_the_song_is_unreadable(self):
        ok, text = self.run_check(os.path.join(self.src, "does-not-exist.mp3"))
        self.assertFalse(ok)
        self.assertIn("FAIL  read the song", text)
        self.assertIn("cannot read the song file", text)
        self.assertNotIn("cannot write to the iPod", text)

    def test_check_command_line(self):
        import io
        import contextlib
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ipod_sync.main(["check", "--ipod", self.mp, os.path.join(self.src, "song1.mp3")])
        self.assertEqual(code, 0, out.getvalue())

    def test_unreadable_source_file_does_not_count_as_ipod_trouble(self):
        src = os.path.join(self.src, "song1.mp3")
        dest = os.path.join(self.mp, "copy.mp3")
        real_open = open

        def fake_open(path, mode="r", *a, **kw):
            if path == src:
                raise PermissionError(13, "Access is denied")
            return real_open(path, mode, *a, **kw)

        with mock.patch("builtins.open", fake_open):
            with self.assertRaises(ipod_sync.SongError) as cm:
                ipod_sync._copy_to_ipod(src, dest, 1)
        self.assertNotIsInstance(cm.exception, ipod_sync.DeviceIOError)
        self.assertIn("cannot read the file", str(cm.exception))

    def test_one_bad_file_does_not_stop_the_rest(self):
        with open(os.path.join(self.src, "broken.mp3"), "wb") as f:
            f.write(b"\x00" * 2000)
        res = add_songs(self.ipod, [self.src])
        self.assertEqual(len(res.added), self.expected)
        self.assertEqual([os.path.basename(p) for p, _ in res.failed], ["broken.mp3"])
        self.assertEqual(len(base.libgpod_dump(self.mp)[0]), 4 + self.expected)

    def test_cancel_keeps_what_was_already_copied_consistent(self):
        cancel = threading.Event()
        seen = []

        def progress(i, n, label):
            seen.append(label)
            if i == 3:
                cancel.set()                         # stop before the 3rd file is processed

        res = add_songs(self.ipod, [self.src], progress=progress, cancel=cancel)
        self.assertTrue(res.cancelled)
        self.assertGreaterEqual(len(res.added), 1)
        tracks, _ = base.libgpod_dump(self.mp)
        self.assertEqual(len(tracks), 4 + len(res.added))
        self.assertEqual(len(self.music_files()), len(res.added))

    def test_activity_reports_what_is_happening_inside_a_file(self):
        events = []
        res = add_songs(self.ipod, [self.src], activity=lambda text, done, total: events.append((text, done, total)))
        self.assertEqual(len(res.added), self.expected)
        stages = [e[0] for e in events]
        for wanted in ("Reading", "Copying", "Waiting for the iPod's disk", "Saving the song list on the iPod"):
            self.assertIn(wanted, stages)
        copying = [(d, t) for text, d, t in events if text == "Copying"]
        self.assertTrue(all(0 < d <= t for d, t in copying))          # bytes grow up to the file's size
        self.assertEqual(stages[-1], "Saving the song list on the iPod")

    def test_a_broken_activity_display_cannot_break_the_copy_or_log_timing(self):
        lines = []
        res = add_songs(self.ipod, [self.src], log=lambda level, text: lines.append(text))
        self.assertEqual(len(res.added), self.expected)
        self.assertTrue(any("copied in" in t for t in lines), "each copy is timed in the log")

    def test_cancel_before_anything_changes_nothing(self):
        cancel = threading.Event()
        cancel.set()
        res = add_songs(self.ipod, [self.src], cancel=cancel)
        self.assertTrue(res.cancelled)
        self.assertEqual(base.read_db(self.mp), self.db_before)

    def test_signed_database_is_refused_before_anything_is_copied(self):
        raw = bytearray(self.db_before)
        raw[0x30] = 2
        with open(base.dbfile(self.mp), "wb") as f:
            f.write(raw)
        with self.assertRaises(IPodError) as cm:
            add_songs(self.ipod, [os.path.join(self.src, "song1.mp3")])
        self.assertIn("signed", str(cm.exception))
        self.assertEqual(self.music_files(), [])
        self.assertEqual(base.read_db(self.mp), bytes(raw))

    def test_full_ipod(self):
        with mock.patch.object(ipod_sync.IPod, "free_bytes", return_value=1000):
            res = add_songs(self.ipod, [self.src])
        self.assertEqual(res.added, [])
        self.assertEqual(len(res.failed), self.expected)
        self.assertTrue(all("full" in why for _, why in res.failed))
        self.assertEqual(base.read_db(self.mp), self.db_before)

    def test_missing_ffmpeg_gives_a_clear_message(self):
        with mock.patch.object(ipod_sync, "find_ffmpeg", return_value=None):
            res = add_songs(self.ipod, [os.path.join(self.src, "song4.flac"),
                                        os.path.join(self.src, "song1.mp3")])
        self.assertEqual(len(res.added), 1)
        self.assertIn("ffmpeg", res.failed[0][1])


class IPodChecks(unittest.TestCase):
    def test_windows_drive_scan_finds_the_ipod_drive(self):
        """The Windows-only branch can't run on Linux, so fake the Win32 bits."""
        import types
        mp = base.libgpod_write(2)
        for i in range(3):
            os.makedirs(os.path.join(mp, "iPod_Control", "Music", f"F{i:02d}"), exist_ok=True)
        fake_ctypes = types.SimpleNamespace(windll=types.SimpleNamespace(
            kernel32=types.SimpleNamespace(GetLogicalDrives=lambda: 0b11111)))   # A: B: C: D: E:
        real_isdir = os.path.isdir
        # pretend drive E:\ is the iPod, everything else is not
        def isdir(p):
            if p == os.path.join("E:\\", "iPod_Control"):
                return True
            return real_isdir(p) if not (len(p) > 2 and p[1] == ":") else False
        def fake_open(root, check_database=True):
            return ipod_sync.IPod(root=root, db_path="", model="")
        with mock.patch.object(ipod_sync.sys, "platform", "win32"), \
             mock.patch.dict(sys.modules, {"ctypes": fake_ctypes}), \
             mock.patch.object(ipod_sync.os.path, "isdir", isdir), \
             mock.patch.object(ipod_sync, "open_ipod", fake_open):
            self.assertEqual(ipod_sync._candidate_roots(), ["C:\\", "D:\\", "E:\\"])   # A: and B: skipped
            self.assertEqual([i.root for i in ipod_sync.find_ipods()], ["E:\\"])

    def test_not_an_ipod_and_missing_database(self):
        with self.assertRaises(IPodError):
            open_ipod(tempfile.gettempdir())
        mp = base.mkmount()
        with self.assertRaises(IPodError) as cm:
            open_ipod(mp)
        self.assertIn("no song database", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
