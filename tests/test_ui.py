"""The window, driven like a person would: a real Chromium, a pretend iPod, results read back
with libgpod.

Needs everything test_server.py needs plus `pip install playwright` and its Chromium.
"""
import base64
import os
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

try:
    from playwright.sync_api import sync_playwright
except ImportError:                                           # pragma: no cover
    raise unittest.SkipTest("playwright not installed")

import test_ipoddb as base                                    # noqa: E402
import test_sync                                              # noqa: E402
import demo as demo_mod                                       # noqa: E402
import server                                                 # noqa: E402

setUpModule = base.setUpModule
tearDownModule = base.tearDownModule

ROW = 36


def wait_for(cond, timeout=12.0, what="condition"):
    end = time.time() + timeout
    while time.time() < end:
        try:
            v = cond()
        except Exception:
            v = None
        if v:
            return v
        time.sleep(0.1)
    raise AssertionError("timed out waiting for " + what)


@unittest.skipUnless(test_sync.FFMPEG, "ffmpeg not installed")
class UiCase(unittest.TestCase):
    pw = None
    browser = None

    @classmethod
    def setUpClass(cls):
        try:
            cls.pw = sync_playwright().start()
            cls.browser = cls.pw.chromium.launch()
        except Exception as e:                                # pragma: no cover
            if cls.pw:
                cls.pw.stop()
            raise unittest.SkipTest(f"no Chromium available: {e}")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.demo = demo_mod.Demo(model="M9282", name="Test iPod")
        self.core = server.Core(finder=self.demo.finder, opener=self.demo.opener)
        self.httpd, base_url = server.make_server(self.core)
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.url = f"{base_url}/?t={self.core.token}"
        self.ctx = self.browser.new_context(viewport={"width": 1180, "height": 780}, accept_downloads=False)
        self.page = self.ctx.new_page()
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("console", lambda m: m.type == "error" and self.errors.append(m.text))
        self.src = tempfile.mkdtemp(prefix="ui-songs-", dir=base.TMP)

    def tearDown(self):
        self.ctx.close()
        self.httpd.shutdown()
        self.core.close()
        self.demo.close()
        self.assertEqual(self.errors, [], "the page logged errors")

    # ---- helpers -----------------------------------------------------------------------
    def open(self):
        self.page.goto(self.url)
        self.page.wait_for_selector(".row")
        return self.page

    def dump(self):
        tracks, pls = base.libgpod_dump(self.demo.root)
        titles = {t[0]: t[2] for t in tracks}                  # id -> title
        lists = {p[0]: [titles[i] for i in p[2:]] for p in pls}
        return titles, lists

    def playlist(self, name):
        return self.dump()[1][name]

    def titles(self):
        return self.page.locator(".row .c-title").all_text_contents()

    def nav(self, name):
        return self.page.locator(".nav-item[data-pl]", has=self.page.locator(".name", has_text=name)).first

    def go(self, name):
        self.nav(name).click()
        self.page.wait_for_function("document.querySelector('#title, .title').textContent === %r" % name)

    def center(self, loc):
        b = loc.bounding_box()
        return b["x"] + b["width"] / 2, b["y"] + b["height"] / 2

    def drag_to(self, start, end, release=True, steps=8):
        m = self.page.mouse
        m.move(*start)
        m.down()
        m.move(start[0] + 8, start[1] + 8, steps=2)
        m.move(*end, steps=steps)
        if release:
            m.up()

    def song(self, n=1, title="Brand New", artist="Tester", freq=300, ext="mp3"):
        path = os.path.join(self.src, f"{title}.{ext}")
        codec = ["-c:a", "libmp3lame"] if ext == "mp3" else ["-c:a", "aac"]
        test_sync.make_audio(path, codec, dict(title=title, artist=artist, album="Album"), freq=freq)
        return path

    @staticmethod
    def b64(path):
        with open(path, "rb") as f:
            return base64.b64encode(f.read()).decode()

    # ---- what you see ------------------------------------------------------------------
    def test_shows_the_ipod_and_its_music(self):
        p = self.open()
        self.assertEqual(p.locator(".device-name").inner_text(), "Test iPod")
        self.assertEqual(p.locator(".device-model").inner_text(), "iPod (4th generation) · 20 GB")
        self.assertEqual(p.locator(".device-art svg").count(), 1)
        self.assertEqual(p.locator(".row").count(), 30)
        names = p.locator(".nav-item .name").all_text_contents()
        self.assertEqual(names, ["Songs", "Road Trip", "Workout", "Sunday Morning"])
        self.assertEqual(p.locator(".nav-item.active .name").inner_text(), "Songs")
        self.assertIn("30 songs", p.locator(".subtitle").inner_text())

    def test_storage_matches_what_windows_reports(self):
        p = self.open()
        st = self.core.status()
        gib = lambda n: f"{n / 1024 ** 3:.1f} GB"                 # Explorer's units: 1 GB = 1024 MB
        self.assertEqual(p.locator(".storage-text b").text_content(), gib(st["free"]))
        self.assertEqual(p.locator(".storage-text span").nth(1).text_content(), "of " + gib(st["total"]))
        legend = p.locator(".storage-legend").text_content()
        used = st["total"] - st["free"]
        music = min(used, st["music_bytes"])
        self.assertIn("Music " + (gib(music) if music >= 1024 ** 3 else f"{round(music / 1024 ** 2)} MB"), legend)
        self.assertIn("Other", legend)
        # the three parts of the bar always add up to the whole drive
        widths = p.evaluate("[...document.querySelectorAll('.storage-bar i')].map(e => parseFloat(e.style.width))")
        free_pct = st["free"] / st["total"] * 100
        self.assertAlmostEqual(sum(widths) + free_pct, 100.0, delta=0.05)

    def test_storage_bar_never_claims_more_music_than_the_disk_holds(self):
        self.core._stop.set()                                           # stop the poller so it cannot undo the change below
        self.core._poll_wake.set()
        time.sleep(0.3)
        st = self.core.status()
        self.core._snapshot["music_bytes"] = st["total"] * 2            # a database listing more than fits
        p = self.open()
        widths = p.evaluate("[...document.querySelectorAll('.storage-bar i')].map(e => parseFloat(e.style.width))")
        self.assertAlmostEqual(sum(widths) + st["free"] / st["total"] * 100, 100.0, delta=0.05)
        self.assertEqual(p.locator(".storage-text b").text_content(), f"{st['free'] / 1024 ** 3:.1f} GB")

    def test_other_models_get_their_own_picture(self):
        self.demo.close()
        self.demo = demo_mod.Demo(model="MA127", name="U2")
        self.core.finder, self.core.opener = self.demo.finder, self.demo.opener
        self.core.refresh()
        p = self.open()
        self.assertIn("U2", p.locator(".device-model").inner_text())
        self.assertIn("iPod photo", p.locator(".device-model").inner_text().replace("iPod Photo", "iPod photo"))

    def test_dark_mode_follows_the_system(self):
        self.ctx.close()
        self.ctx = self.browser.new_context(viewport={"width": 1180, "height": 780}, color_scheme="dark")
        self.page = self.ctx.new_page()
        self.open()
        bg = self.page.evaluate("getComputedStyle(document.body).backgroundColor")
        r, g, b = [int(x) for x in bg.replace("rgb(", "").replace(")", "").split(",")[:3]]
        self.assertLess(r + g + b, 200)

    def test_search_filters_and_clears(self):
        p = self.open()
        p.fill("input[type=search]", "kestrel")
        wait_for(lambda: p.locator(".row").count() == 5, what="filtered rows")
        self.assertIn("5 matches", p.locator(".subtitle").inner_text())
        p.fill("input[type=search]", "zzzz")
        wait_for(lambda: p.locator(".empty h2").count() == 1)
        p.click(".search .clear")
        wait_for(lambda: p.locator(".row").count() == 30)

    def test_sorting_the_songs_list_by_clicking_a_column(self):
        p = self.open()
        first_artist = lambda: p.locator(".row .c-artist").first.text_content()
        p.click(".colhead .c-artist")
        self.assertEqual(first_artist(), "Aurelio Vega")
        p.click(".colhead .c-artist")
        self.assertEqual(first_artist(), "Violet Arcade")

    def test_no_ipod_connected(self):
        self.demo.close()
        self.core.finder = lambda: []
        self.core.refresh()
        self.page.goto(self.url)
        self.page.wait_for_selector(".empty h2")
        self.assertEqual(self.page.locator(".empty h2").inner_text(), "Connect your iPod")
        self.assertTrue(self.page.locator(".btn.primary").is_disabled())
        self.assertTrue(self.page.locator("#new-playlist-btn").is_disabled())

    def test_the_page_refuses_without_the_token(self):
        p = self.ctx.new_page()
        resp = p.goto(self.url.split("?")[0])
        self.assertEqual(resp.status, 200)                    # the page itself is public...
        r = p.evaluate("fetch('/api/status').then(r => r.status)")
        self.assertEqual(r, 403)                              # ...the data is not
        self.errors.clear()                                   # the 403 is logged as a console error

    # ---- reordering --------------------------------------------------------------------
    def test_drag_a_song_down_inside_a_playlist(self):
        p = self.open()
        self.go("Road Trip")
        before = self.playlist("Road Trip")
        top = p.locator("#rows").bounding_box()["y"]
        self.drag_to(self.center(p.locator(".row").nth(0)), (400, top + 4 * ROW))      # between rows 4 and 5
        wait_for(lambda: self.playlist("Road Trip") != before, what="the iPod to be rewritten")
        self.assertEqual(self.playlist("Road Trip"), before[1:4] + before[0:1] + before[4:])
        self.assertEqual(self.titles(), before[1:4] + before[0:1] + before[4:])
        self.assertEqual(p.locator(".row.sel .c-title").all_text_contents(), [before[0]])

    def test_drag_several_songs_up(self):
        p = self.open()
        self.go("Road Trip")
        before = self.playlist("Road Trip")
        p.locator(".row").nth(4).click()
        p.locator(".row").nth(6).click(modifiers=["Control"])
        top = p.locator("#rows").bounding_box()["y"]
        self.drag_to(self.center(p.locator(".row").nth(4)), (400, top + 1 * ROW))
        want = [before[0], before[4], before[6]] + [before[i] for i in (1, 2, 3, 5)]
        wait_for(lambda: self.playlist("Road Trip") == want, what="both songs to move up")

    def test_escape_cancels_a_drag(self):
        p = self.open()
        self.go("Road Trip")
        before = self.playlist("Road Trip")
        top = p.locator("#rows").bounding_box()["y"]
        self.drag_to(self.center(p.locator(".row").nth(0)), (400, top + 4 * ROW), release=False)
        p.keyboard.press("Escape")
        p.mouse.up()
        time.sleep(0.5)
        self.assertEqual(self.playlist("Road Trip"), before)
        self.assertEqual(p.locator(".ghost").count(), 0)

    def test_songs_view_cannot_be_reordered(self):
        p = self.open()
        before = self.titles()
        self.drag_to(self.center(p.locator(".row").nth(0)), (400, 400))
        time.sleep(0.4)
        self.assertEqual(self.titles(), before)

    def test_sort_menu_reorders_the_playlist(self):
        p = self.open()
        self.go("Road Trip")
        p.click("text=Sort")
        p.locator("#menu .item", has_text="Title").click()
        want = sorted(self.playlist("Road Trip"))
        wait_for(lambda: self.playlist("Road Trip") == want, what="sorted playlist")

    def test_undo_brings_the_old_order_back(self):
        p = self.open()
        self.go("Road Trip")
        before = self.playlist("Road Trip")
        p.locator(".row").nth(0).click()
        p.keyboard.press("Delete")
        wait_for(lambda: len(self.playlist("Road Trip")) == len(before) - 1)
        p.click(".toast .act")
        wait_for(lambda: self.playlist("Road Trip") == before, what="undo")
        self.assertEqual(self.titles(), before)

    # ---- adding to playlists -----------------------------------------------------------
    def test_drag_songs_onto_a_playlist_in_the_sidebar(self):
        p = self.open()
        before = self.playlist("Workout")
        title = next(t for t in self.dump()[0].values() if t not in before)
        row = p.locator(".row", has=p.locator(".c-title", has_text=title)).first
        self.drag_to(self.center(row), self.center(self.nav("Workout")))
        wait_for(lambda: title in self.playlist("Workout"), what="the song to be in the playlist")
        self.assertEqual(self.playlist("Workout"), before + [title])
        wait_for(lambda: self.nav("Workout").locator(".count").text_content() == str(len(before) + 1))

    def test_adding_a_song_that_is_already_there_does_nothing(self):
        p = self.open()
        before = self.playlist("Workout")
        row = p.locator(".row", has=p.locator(".c-title", has_text=before[0]))
        self.drag_to(self.center(row), self.center(self.nav("Workout")))
        p.wait_for_selector(".toast")
        self.assertIn("Already in", p.locator(".toast").inner_text())
        self.assertEqual(self.playlist("Workout"), before)

    def test_drag_onto_plus_makes_a_new_playlist_ready_to_be_named(self):
        p = self.open()
        p.locator(".row").nth(0).click()
        p.locator(".row").nth(1).click(modifiers=["Shift"])
        picked = [p.locator(".row").nth(i).locator(".c-title").text_content() for i in (0, 1)]
        self.drag_to(self.center(p.locator(".row").nth(0)), self.center(p.locator("#new-playlist-btn")))
        p.wait_for_selector(".nav-item input")
        p.keyboard.type("Road to Chisinau")
        p.keyboard.press("Enter")
        wait_for(lambda: "Road to Chisinau" in self.dump()[1], what="the new playlist")
        self.assertEqual(self.playlist("Road to Chisinau"), picked)
        wait_for(lambda: p.locator(".title").text_content() == "Road to Chisinau", what="the title to follow the rename")

    def test_context_menu_add_to_playlist(self):
        p = self.open()
        row = p.locator(".row", has=p.locator(".c-title", has_text="Moth"))
        row.click(button="right")
        p.click("#menu .item >> text=Sunday Morning")
        wait_for(lambda: "Moth" in self.playlist("Sunday Morning"))

    def test_context_menu_new_playlist_from_selection(self):
        p = self.open()
        p.locator(".row").nth(2).click(button="right")
        p.click("#menu .item >> text=New Playlist from Selection")
        p.wait_for_selector(".nav-item input")
        p.keyboard.press("Enter")                              # keep the suggested name
        wait_for(lambda: "untitled playlist" in self.dump()[1])
        self.assertEqual(len(self.playlist("untitled playlist")), 1)

    def test_remove_from_playlist_with_the_menu(self):
        p = self.open()
        self.go("Workout")
        before = self.playlist("Workout")
        p.locator(".row").nth(1).click(button="right")
        p.click("#menu .item >> text=Remove from Playlist")
        wait_for(lambda: self.playlist("Workout") == before[:1] + before[2:])
        self.assertEqual(len(self.titles()), len(before) - 1)

    # ---- playlists themselves ----------------------------------------------------------
    def test_rename_a_playlist_by_double_clicking_its_title(self):
        p = self.open()
        self.go("Workout")
        p.dblclick(".title")
        p.wait_for_selector(".title input:focus")
        p.keyboard.press("Control+A")
        p.keyboard.type("Gym")
        p.keyboard.press("Enter")
        wait_for(lambda: "Gym" in self.dump()[1] and "Workout" not in self.dump()[1])
        wait_for(lambda: p.locator(".nav-item.active .name").text_content() == "Gym")
        self.assertEqual(p.locator(".title").text_content(), "Gym")
        self.assertEqual(p.locator(".title input").count(), 0)

    def test_delete_a_playlist_keeps_the_songs(self):
        p = self.open()
        self.nav("Workout").click(button="right")
        p.click("#menu .item >> text=Delete Playlist")
        p.click("#dialog .btn.danger")
        wait_for(lambda: "Workout" not in self.dump()[1])
        self.assertEqual(len(self.dump()[0]), 30)
        wait_for(lambda: p.locator(".nav-item .name").all_text_contents() == ["Songs", "Road Trip", "Sunday Morning"],
                 what="the sidebar to drop the playlist")

    def test_cancelling_the_delete_dialog_changes_nothing(self):
        p = self.open()
        self.nav("Workout").click(button="right")
        p.click("#menu .item >> text=Delete Playlist")
        p.click("#dialog .btn >> text=Cancel")
        time.sleep(0.3)
        self.assertIn("Workout", self.dump()[1])

    def test_drag_a_playlist_to_reorder_the_sidebar(self):
        p = self.open()
        start = self.center(self.nav("Sunday Morning"))
        top = self.nav("Road Trip").bounding_box()
        self.drag_to(start, (start[0], top["y"] + 4))
        wait_for(lambda: list(self.dump()[1])[1:] == ["Sunday Morning", "Road Trip", "Workout"], what="playlist order")
        wait_for(lambda: p.locator(".nav-item .name").all_text_contents()[1:] == ["Sunday Morning", "Road Trip", "Workout"],
                 what="the sidebar to follow")

    def test_move_playlist_with_the_menu(self):
        p = self.open()
        self.nav("Road Trip").click(button="right")
        p.click("#menu .item >> text=Move Down")
        wait_for(lambda: list(self.dump()[1])[1:] == ["Workout", "Road Trip", "Sunday Morning"])

    # ---- getting songs in --------------------------------------------------------------
    def test_add_songs_with_the_file_picker(self):
        p = self.open()
        a, b = self.song(title="Alpha"), self.song(title="Bravo", ext="m4a", freq=500)
        p.set_input_files("#pick-files", [a, b])
        wait_for(lambda: len(self.dump()[0]) == 32, what="both songs on the iPod")
        wait_for(lambda: p.locator(".row").count() == 32)
        self.assertIn("2 songs added", p.locator(".toast").inner_text())
        self.assertEqual(sorted(p.locator(".row.sel .c-title").all_text_contents()), ["Alpha", "Bravo"])
        self.assertTrue(os.path.isfile(os.path.join(self.demo.root, "iPod_Control", "iTunes", "iTunesDB")))

    def test_songs_added_while_a_playlist_is_open_go_into_it(self):
        p = self.open()
        self.go("Sunday Morning")
        before = self.playlist("Sunday Morning")
        p.set_input_files("#pick-files", [self.song(title="Charlie")])
        wait_for(lambda: self.playlist("Sunday Morning") == before + ["Charlie"], what="song in the playlist")
        self.assertEqual(len(self.dump()[0]), 31)
        wait_for(lambda: p.locator(".row").count() == len(before) + 1, what="the playlist to show the new song")

    def make_folder(self, name="Summer 2026"):
        folder = os.path.join(self.src, name)
        os.makedirs(folder)
        for i, t in enumerate(("One More", "Two More")):
            test_sync.make_audio(os.path.join(folder, t + ".mp3"), ["-c:a", "libmp3lame"],
                                 dict(title=t, artist="Q"), freq=300 + 40 * i)
        return folder

    def test_a_folder_becomes_a_playlist(self):
        p = self.open()
        folder = self.make_folder()
        p.evaluate("document.querySelector('#pick-folder').dataset.mode = 'playlist'")
        p.set_input_files("#pick-folder", folder)
        wait_for(lambda: "Summer 2026" in self.dump()[1], what="the folder's playlist")
        self.assertEqual(self.playlist("Summer 2026"), ["One More", "Two More"])
        self.assertEqual(len(self.dump()[0]), 32)
        wait_for(lambda: p.locator(".title").text_content() == "Summer 2026", what="the window to open the new playlist")

    def test_a_folder_can_also_just_be_added_to_songs(self):
        p = self.open()
        folder = self.make_folder("Loose")
        p.evaluate("document.querySelector('#pick-folder').dataset.mode = 'plain'")
        p.set_input_files("#pick-folder", folder)
        wait_for(lambda: len(self.dump()[0]) == 32, what="songs imported")
        self.assertNotIn("Loose", self.dump()[1])
        self.assertEqual(len(self.dump()[1]), 4)

    def test_paste_files_with_ctrl_v(self):
        p = self.open()
        data = self.b64(self.song(title="Pasted"))
        p.evaluate("""b64 => {
            const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
            const dt = new DataTransfer();
            dt.items.add(new File([bytes], 'Pasted.mp3', {type: 'audio/mpeg'}));
            document.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true}));
        }""", data)
        wait_for(lambda: "Pasted" in [t for t in self.dump()[0].values()], what="the pasted song")

    def test_paste_into_an_open_playlist(self):
        p = self.open()
        self.go("Workout")
        before = self.playlist("Workout")
        data = self.b64(self.song(title="Pasted Two"))
        p.evaluate("""b64 => {
            const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
            const dt = new DataTransfer();
            dt.items.add(new File([bytes], 'Pasted Two.mp3', {type: 'audio/mpeg'}));
            document.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true}));
        }""", data)
        wait_for(lambda: self.playlist("Workout") == before + ["Pasted Two"], what="song pasted into the playlist")

    def test_drop_files_from_explorer_onto_a_sidebar_playlist(self):
        p = self.open()
        before = self.playlist("Road Trip")
        data = self.b64(self.song(title="Dropped"))
        x, y = self.center(self.nav("Road Trip"))
        p.evaluate("""([b64, x, y]) => {
            const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
            const dt = new DataTransfer();
            dt.items.add(new File([bytes], 'Dropped.mp3', {type: 'audio/mpeg'}));
            const target = document.elementFromPoint(x, y);
            for (const type of ['dragenter', 'dragover', 'drop'])
                target.dispatchEvent(new DragEvent(type, {dataTransfer: dt, bubbles: true, cancelable: true, clientX: x, clientY: y}));
        }""", [data, x, y])
        wait_for(lambda: self.playlist("Road Trip") == before + ["Dropped"], what="dropped song in the playlist")

    def test_non_songs_are_ignored_politely(self):
        p = self.open()
        txt = os.path.join(self.src, "notes.txt")
        with open(txt, "w") as f:
            f.write("hello")
        p.set_input_files("#pick-files", [txt])
        p.wait_for_selector(".toast")
        self.assertIn("No songs to add", p.locator(".toast").inner_text())
        self.assertEqual(len(self.dump()[0]), 30)

    def test_a_slow_ipod_shows_live_progress_and_then_a_warning(self):
        import ipod_sync
        gate = threading.Event()
        real = ipod_sync._copy_to_ipod

        def slow_copy(src, dest, expected, on_bytes=None):
            if on_bytes:
                on_bytes(2 * 1024 * 1024, False)          # 2 MB through, then the disk "stalls"
            gate.wait(20)
            return real(src, dest, expected, on_bytes)

        p = self.open()
        with unittest.mock.patch.object(ipod_sync, "_copy_to_ipod", slow_copy):
            p.set_input_files("#pick-files", [self.song(title="Slow One")])
            wait_for(lambda: p.locator("#sheet .detail").count() == 1 and "Copying" in p.locator("#sheet .detail").text_content(),
                     what="live copy progress")
            self.assertIn("2 MB of", p.locator("#sheet .detail").text_content())
            self.assertEqual(p.locator("#sheet .warn").count(), 0)
            self.core.job.touched -= 30                    # pretend nothing has moved for 30 s
            wait_for(lambda: p.locator("#sheet .warn").count() == 1, what="the stall warning")
            self.assertIn("has not answered", p.locator("#sheet .warn").text_content())
            gate.set()
            wait_for(lambda: len(self.dump()[0]) == 31, what="the song to arrive once the disk answers")
        wait_for(lambda: p.locator("#sheet.on").count() == 0)

    def test_a_broken_file_is_reported_and_the_good_song_still_goes_in(self):
        p = self.open()
        bad = os.path.join(self.src, "broken.mp3")
        with open(bad, "wb") as f:
            f.write(os.urandom(4000))
        good = self.song(title="Fine")
        p.set_input_files("#pick-files", [bad, good])
        wait_for(lambda: len(self.dump()[0]) == 31, what="the good song on the iPod")
        wait_for(lambda: p.locator(".toast .act").count() == 1, what="the Details button")
        self.assertIn("couldn", p.locator(".toast").last.text_content())
        p.click(".toast .act")
        p.wait_for_selector("#dialog.on")
        self.assertIn("broken.mp3", p.locator("#dialog .details").text_content())
        p.click("#dialog .btn")
        self.assertNotIn("broken", " ".join(self.dump()[0].values()))

    def test_adding_a_song_twice_says_it_is_already_there(self):
        p = self.open()
        song = self.song(title="Twice")
        p.set_input_files("#pick-files", [song])
        wait_for(lambda: len(self.dump()[0]) == 31)
        wait_for(lambda: p.locator("#sheet.on").count() == 0)
        p.set_input_files("#pick-files", [song])
        wait_for(lambda: "already on your iPod" in p.locator(".toast").last.inner_text(), what="duplicate notice")
        self.assertEqual(len(self.dump()[0]), 31)


if __name__ == "__main__":
    unittest.main()
