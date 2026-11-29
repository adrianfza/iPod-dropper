"""The local API (server.py) against a mock iPod, read back with libgpod.

Needs ffmpeg, mutagen and libgpod-dev (see test_ipoddb.py).
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import test_ipoddb as base                     # noqa: E402
import test_sync                               # noqa: E402
import ipod_sync                               # noqa: E402
import server                                  # noqa: E402

setUpModule = base.setUpModule
tearDownModule = base.tearDownModule


@unittest.skipUnless(test_sync.FFMPEG, "ffmpeg not installed")
class ServerCase(unittest.TestCase):
    def setUp(self):
        self.src = tempfile.mkdtemp(prefix="songs-", dir=base.TMP)
        test_sync.make_audio(f"{self.src}/one.mp3", ["-c:a", "libmp3lame"],
                             dict(title="One", artist="A", album="X"), freq=300)
        test_sync.make_audio(f"{self.src}/two.m4a", ["-c:a", "aac"],
                             dict(title="Two", artist="B", album="Y"), freq=400)
        test_sync.make_audio(f"{self.src}/three.mp3", ["-c:a", "libmp3lame"],
                             dict(title="Three", artist="C", album="Z"), freq=500)
        with open(f"{self.src}/readme.txt", "wb") as f:
            f.write(b"not audio")

        self.mp = base.libgpod_write(4)
        for i in range(10):
            os.makedirs(os.path.join(self.mp, "iPod_Control", "Music", f"F{i:02d}"), exist_ok=True)
        os.makedirs(os.path.join(self.mp, "iPod_Control", "Device"))
        with open(os.path.join(self.mp, "iPod_Control", "Device", "SysInfo"), "w") as f:
            f.write("ModelNumStr: xM9282\n")
        self.db_before = base.read_db(self.mp)

        self.core = server.Core(finder=lambda: [ipod_sync.open_ipod(self.mp, check_database=False)],
                                opener=ipod_sync.open_ipod, poll=False)
        self.httpd, self.url = server.make_server(self.core)
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05},
                                       daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.core.close()

    # ---- helpers ------------------------------------------------------------------------
    def call(self, method, path, body=None, raw=None, token=True, host=None, headers=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.url + path, data=data, method=method)
        if token is True:
            req.add_header("X-Token", self.core.token)
        elif token:
            req.add_header("X-Token", token)
        if host:
            req.add_header("Host", host)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        if data is not None and raw is None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                payload = r.read()
                status, ctype = r.status, r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            payload, status, ctype = e.read(), e.code, e.headers.get("Content-Type", "")
        if "json" in ctype:
            return status, json.loads(payload)
        return status, payload

    def upload(self, name):
        with open(os.path.join(self.src, name), "rb") as f:
            data = f.read()
        status, out = self.call("POST", "/api/upload?name=" + urllib.parse.quote(name), raw=data)
        self.assertEqual(status, 200, out)
        return out["id"]

    def wait_job(self, timeout=60):
        end = time.time() + timeout
        while time.time() < end:
            status, job = self.call("GET", "/api/job")
            if job["state"] in ("done", "error"):
                return job
            time.sleep(0.05)
        self.fail("job did not finish")

    def refresh(self):
        self.core.refresh()

    def user_playlists(self):
        return base.libgpod_dump(self.mp)[1]

    def pid_of(self, name):
        self.refresh()
        lib = self.call("GET", "/api/library")[1]
        return next(p["id"] for p in lib["playlists"] if p["name"] == name)

    # ---- security -----------------------------------------------------------------------
    def test_api_needs_the_token(self):
        self.assertEqual(self.call("GET", "/api/status", token=False)[0], 403)
        self.assertEqual(self.call("GET", "/api/status", token="wrong")[0], 403)
        self.assertEqual(self.call("POST", "/api/playlists", {"name": "x"}, token=False)[0], 403)
        self.assertEqual(self.call("GET", "/api/status")[0], 200)

    def test_foreign_host_header_is_refused(self):                  # DNS-rebinding protection
        self.assertEqual(self.call("GET", "/api/status", host="evil.example.com")[0], 403)
        self.assertEqual(self.call("GET", "/api/status", host=f"localhost:{self.port}")[0], 200)

    def test_static_files_cannot_escape_the_web_folder(self):
        for p in ("/../server.py", "/%2e%2e/server.py", "/..%2fserver.py", "/web/../../server.py",
                  "/nope.html"):
            status, _ = self.call("GET", p, token=False)
            self.assertEqual(status, 404, p)

    def test_server_only_listens_on_localhost(self):
        self.assertEqual(self.httpd.server_address[0], "127.0.0.1")

    # ---- reading ------------------------------------------------------------------------
    def test_status_describes_the_ipod(self):
        self.refresh()
        st = self.call("GET", "/api/status")[1]
        self.assertEqual(st["state"], "ready")
        self.assertEqual(st["root"], self.mp)
        self.assertEqual(st["songs"], 4)
        self.assertEqual(st["name"], "iPod")
        self.assertEqual(st["model_number"], "M9282")
        self.assertEqual(st["model"]["family"], "classic")
        self.assertIn("4th generation", st["model"]["summary"])
        self.assertTrue(0 < st["free"] <= st["total"])
        self.assertEqual(st["playlists"], 1)

    def test_status_when_no_ipod_or_unusable(self):
        self.core.finder = lambda: []
        self.refresh()
        self.assertEqual(self.call("GET", "/api/status")[1]["state"], "none")
        self.assertEqual(self.call("GET", "/api/library")[0], 409)
        self.core.finder = lambda: [ipod_sync.open_ipod(self.mp, check_database=False)]
        self.core.opener = mock.Mock(side_effect=ipod_sync.IPodError("This iPod is signed"))
        self.refresh()
        st = self.call("GET", "/api/status")[1]
        self.assertEqual((st["state"], st["problem"]), ("problem", "This iPod is signed"))

    def test_library_lists_tracks_and_playlists(self):
        self.refresh()
        lib = self.call("GET", "/api/library")[1]
        self.assertEqual(len(lib["tracks"]), 4)
        t = {x["id"]: x for x in lib["tracks"]}[52]
        self.assertEqual((t["title"], t["artist"], t["album"]), ("Hello World", "The Beatles", "Abbey Road"))
        self.assertEqual((t["ms"], t["size"], t["year"], t["br"]), (180000, 4000000, 1969, 192))
        kinds = {p["name"]: p for p in lib["playlists"]}
        self.assertEqual(kinds["iPod"]["kind"], "master")
        self.assertEqual(kinds["iPod"]["count"], 4)
        self.assertFalse(kinds["iPod"]["editable"])
        self.assertEqual(kinds["Faves"]["track_ids"], [52, 53])
        self.assertTrue(kinds["Faves"]["editable"])
        self.assertIsInstance(kinds["Faves"]["id"], str)               # 64-bit ids travel as text
        self.assertEqual(kinds["Faves"]["ms"], 380000)

    # ---- playlists ----------------------------------------------------------------------
    def test_playlist_lifecycle(self):
        status, out = self.call("POST", "/api/playlists", {"name": "  Gym  ", "track_ids": [55, 52]})
        self.assertEqual(status, 200, out)
        gym = out["id"]
        names = [p[0] for p in self.user_playlists()]
        self.assertEqual(names, ["iPod", "Faves", "Gym"])
        self.assertEqual(dict((p[0], p[2:]) for p in self.user_playlists())["Gym"], ["55", "52"])

        self.assertEqual(self.call("POST", f"/api/playlists/{gym}/rename", {"name": "Cardio"})[0], 200)
        self.assertEqual(self.call("POST", f"/api/playlists/{gym}/add", {"track_ids": [53, 55]})[1], {"added": 1})
        self.assertEqual(self.call("POST", f"/api/playlists/{gym}/tracks", {"track_ids": [53, 52, 55]})[0], 200)
        got = dict((p[0], p[2:]) for p in self.user_playlists())
        self.assertEqual(got["Cardio"], ["53", "52", "55"])               # libgpod reads our new order

        self.assertEqual(self.call("POST", f"/api/playlists/{gym}/move", {"index": 0})[0], 200)
        self.assertEqual([p[0] for p in self.user_playlists()], ["iPod", "Cardio", "Faves"])

        self.refresh()
        lib = self.call("GET", "/api/library")[1]
        self.assertEqual({p["name"]: p["track_ids"] for p in lib["playlists"]}["Cardio"], [53, 52, 55])

        self.assertEqual(self.call("POST", f"/api/playlists/{gym}/delete")[0], 200)
        self.assertEqual([p[0] for p in self.user_playlists()], ["iPod", "Faves"])

    def test_bad_playlist_requests_are_explained_and_change_nothing(self):
        faves = self.pid_of("Faves")
        master = self.pid_of("iPod")
        cases = [
            ("POST", "/api/playlists", {"name": "   "}),
            ("POST", "/api/playlists", {"name": "x", "track_ids": [999]}),
            ("POST", "/api/playlists", {"name": "x", "track_ids": "no"}),
            ("POST", f"/api/playlists/{faves}/tracks", {"track_ids": [1, 2]}),
            ("POST", f"/api/playlists/{faves}/tracks", {}),
            ("POST", "/api/playlists/123/rename", {"name": "x"}),
            ("POST", f"/api/playlists/{master}/delete", {}),
            ("POST", f"/api/playlists/{master}/tracks", {"track_ids": [52]}),
            ("POST", "/api/playlists/abc/delete", {}),
            ("POST", f"/api/playlists/{faves}/move", {"index": "first"}),
            ("POST", f"/api/playlists/{faves}/explode", {}),
        ]
        for method, path, body in cases:
            status, out = self.call(method, path, body)
            self.assertIn(status, (400, 404, 409), (path, body, status, out))
            self.assertTrue(out.get("error"), (path, body))
        self.assertEqual(base.read_db(self.mp), self.db_before)

    def test_every_change_keeps_a_backup_of_the_original(self):
        self.call("POST", "/api/playlists", {"name": "Backup me"})
        folder = os.path.join(self.mp, "iPod_Control", "iTunes")
        with open(os.path.join(folder, ipod_sync.ORIGINAL_BACKUP), "rb") as f:
            self.assertEqual(f.read(), self.db_before)

    def test_status_stamp_changes_after_an_edit(self):
        self.refresh()
        before = self.call("GET", "/api/status")[1]["stamp"]
        self.call("POST", "/api/playlists", {"name": "New"})
        self.assertNotEqual(self.call("GET", "/api/status")[1]["stamp"], before)

    # ---- getting songs in ---------------------------------------------------------------
    def test_upload_and_import_into_a_new_playlist(self):
        ids = [self.upload("one.mp3"), self.upload("two.m4a"), self.upload("readme.txt")]
        status, out = self.call("POST", "/api/import", {"ids": ids, "new_playlist": "Fresh"})
        self.assertEqual(status, 200, out)
        job = self.wait_job()
        self.assertEqual(job["state"], "done", job)
        r = job["result"]
        self.assertEqual((r["added"], r["ignored"], r["failed"], r["playlist_added"]), (2, 1, [], 2))
        self.assertTrue(r["playlist_id"])
        tracks, playlists = base.libgpod_dump(self.mp)
        self.assertEqual(len(tracks), 6)
        self.assertEqual(dict((p[0], p[2:]) for p in playlists)["Fresh"], [str(i) for i in r["track_ids"]])
        self.assertEqual(os.listdir(self.core.uploads_dir), [])            # temp copies are gone
        self.assertTrue(any(l["level"] == "ok" for l in job["log"]))

    def test_import_into_an_existing_playlist_and_duplicates(self):
        faves = self.pid_of("Faves")
        ids = [self.upload("one.mp3"), self.upload("three.mp3")]
        self.call("POST", "/api/import", {"ids": ids, "playlist": faves})
        self.assertEqual(self.wait_job()["result"]["added"], 2)
        again = [self.upload("one.mp3")]
        self.call("POST", "/api/import", {"ids": again, "playlist": self.pid_of("Faves")})
        r = self.wait_job()["result"]
        self.assertEqual((r["added"], r["skipped"], r["playlist_added"]), (0, 1, 0))
        got = dict((p[0], p[2:]) for p in self.user_playlists())["Faves"]
        self.assertEqual(len(got), 4)                                       # 2 old + 2 new, no repeats

    def test_import_without_a_playlist_just_adds_songs(self):
        self.call("POST", "/api/import", {"ids": [self.upload("two.m4a")]})
        r = self.wait_job()["result"]
        self.assertEqual((r["added"], r["playlist_id"]), (1, None))
        self.assertEqual(len(base.libgpod_dump(self.mp)[0]), 5)

    def test_import_error_is_reported_not_raised(self):
        with mock.patch.object(ipod_sync, "add_songs", side_effect=ipod_sync.IPodError("kaput")):
            self.call("POST", "/api/import", {"ids": [self.upload("one.mp3")]})
            job = self.wait_job()
        self.assertEqual((job["state"], job["error"]), ("error", "kaput"))
        self.assertEqual(os.listdir(self.core.uploads_dir), [])
        # and the iPod is usable again afterwards
        self.assertEqual(self.call("POST", "/api/playlists", {"name": "After"})[0], 200)

    def test_a_dying_disk_gives_help_not_a_crash(self):
        err = OSError(22, "The request could not be performed because of an I/O device error")
        err.winerror = 1117
        with mock.patch.object(ipod_sync, "add_songs", side_effect=err):
            self.call("POST", "/api/import", {"ids": [self.upload("one.mp3")]})
            job = self.wait_job()
        self.assertEqual(job["state"], "error")
        self.assertIn("1117", job["error"])
        self.assertIn("Unplug the iPod", job["error"])

    def test_editing_is_refused_while_songs_are_being_copied(self):
        gate, started = threading.Event(), threading.Event()
        real = ipod_sync.add_songs

        def slow(*a, **kw):
            started.set()
            gate.wait(20)
            return real(*a, **kw)

        with mock.patch.object(ipod_sync, "add_songs", slow):
            self.call("POST", "/api/import", {"ids": [self.upload("one.mp3")]})
            self.assertTrue(started.wait(10))
            self.assertTrue(self.call("GET", "/api/status")[1]["busy"])
            status, out = self.call("POST", "/api/playlists", {"name": "Too soon"})
            self.assertEqual(status, 409)
            self.assertIn("busy", out["error"].lower())
            self.assertEqual(self.call("POST", "/api/import", {"ids": [self.upload("two.m4a")]})[0], 409)
            gate.set()
            self.assertEqual(self.wait_job()["state"], "done")
        self.assertEqual(self.call("POST", "/api/playlists", {"name": "Now fine"})[0], 200)

    def test_cancel_stops_the_batch(self):
        started, go = threading.Event(), threading.Event()
        real = ipod_sync.read_song

        def slow_read(*a, **kw):
            started.set()
            go.wait(10)
            return real(*a, **kw)

        with mock.patch.object(ipod_sync, "read_song", slow_read):
            ids = [self.upload("one.mp3"), self.upload("two.m4a"), self.upload("three.mp3")]
            self.call("POST", "/api/import", {"ids": ids})
            self.assertTrue(started.wait(10))
            self.call("POST", "/api/job/cancel")
            go.set()
            job = self.wait_job()
        self.assertTrue(job["result"]["cancelled"])
        self.assertLess(job["result"]["added"], 3)

    def test_upload_names_cannot_escape_the_upload_folder(self):
        with open(os.path.join(self.src, "one.mp3"), "rb") as f:
            data = f.read()
        for bad in ("../../evil.mp3", "..\\..\\evil.mp3", "C:\\Windows\\evil.mp3", "a/b/c.mp3"):
            status, out = self.call("POST", "/api/upload?name=" + urllib.parse.quote(bad), raw=data)
            self.assertEqual(status, 200)
            path = self.core._uploads[out["id"]]
            self.assertTrue(os.path.abspath(path).startswith(os.path.abspath(self.core.uploads_dir) + os.sep), path)
            self.assertTrue(path.endswith(".mp3"))
        self.assertEqual(server._safe_name(""), "song")
        self.assertEqual(server._safe_name('a<b>:"c".mp3'), "a_b___c_.mp3")
        self.assertLessEqual(len(server._safe_name("x" * 400 + ".mp3")), 150)
        self.assertTrue(server._safe_name("x" * 400 + ".mp3").endswith(".mp3"))

    def test_upload_without_length_or_empty_is_refused(self):
        self.assertEqual(self.call("POST", "/api/upload?name=a.mp3", raw=b"")[0], 400)

    def test_import_needs_valid_ids(self):
        self.assertEqual(self.call("POST", "/api/import", {"ids": []})[0], 400)
        self.assertEqual(self.call("POST", "/api/import", {"ids": ["nope"]})[0], 400)
        self.assertEqual(self.call("POST", "/api/import", {"ids": "x"})[0], 400)
        self.assertEqual(self.call("POST", "/api/import", {"ids": ["u1"], "playlist": "1", "new_playlist": "x"})[0], 400)

    # ---- lifetime -----------------------------------------------------------------------
    def test_exit_rules(self):
        core = self.core
        self.assertFalse(core.should_exit())                              # just started
        core.started -= server.START_TIMEOUT + 1
        self.assertTrue(core.should_exit())                               # window never showed up
        core.ping()
        self.assertFalse(core.should_exit())
        core.bye()
        core.bye_at -= server.BYE_GRACE + 1
        self.assertTrue(core.should_exit())                               # said goodbye...
        core.ping()
        self.assertFalse(core.should_exit())                              # ...but came back (reload)
        core.last_ping -= server.IDLE_TIMEOUT + 1
        self.assertTrue(core.should_exit())                               # went silent
        core.job = server.Job(1)
        self.assertFalse(core.should_exit())                              # never quit mid-copy

    def test_job_reports_live_activity_and_idle_time(self):
        job = server.Job(1)
        job.stage, job.done, job.total = "Copying", 1048576, 5242880
        job.touched -= 42
        d = job.to_dict()
        self.assertEqual((d["stage"], d["done"], d["total"]), ("Copying", 1048576, 5242880))
        self.assertGreaterEqual(d["idle"], 42)

    def test_a_native_window_owns_the_lifetime(self):
        core = self.core
        core.keep_alive = True
        core.started -= server.START_TIMEOUT + 1
        core.bye()
        core.bye_at -= server.BYE_GRACE + 1
        self.assertFalse(core.should_exit())                              # only the window closing ends the program

    def test_token_may_travel_in_the_url_for_beacons(self):
        req = urllib.request.Request(f"{self.url}/api/bye?t={self.core.token}", data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertEqual(r.status, 200)
        self.assertGreater(self.core.bye_at, 0)
        bad = urllib.request.Request(f"{self.url}/api/bye?t=nope", data=b"", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(bad, timeout=10)
        self.assertEqual(cm.exception.code, 403)

    def test_ping_and_bye_endpoints(self):
        self.assertEqual(self.call("POST", "/api/ping")[0], 200)
        self.assertGreater(self.core.last_ping, 0)
        self.call("POST", "/api/bye")
        self.assertGreater(self.core.bye_at, 0)
        self.call("POST", "/api/ping")
        self.assertEqual(self.core.bye_at, 0)


if __name__ == "__main__":
    unittest.main()
