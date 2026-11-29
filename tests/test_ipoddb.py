"""Tests for ipoddb, using libgpod (the reference implementation) as the oracle.

Needs: gcc, pkg-config and libgpod-dev  (apt install libgpod-dev).
Run:   python3 -m unittest discover -s tests -v
Without libgpod the tests are skipped.
"""
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from ipoddb import (CorruptDatabase, ITunesDB, ITunesDBError, NewTrack,  # noqa: E402
                    PlaylistInfo, UnsupportedDatabase, _u32, _u64, _put32, _split_playlist,
                    MH_INDEX, MH_JUMPTABLE, MH_PLAYLIST_POS)

ROWS = [
    # title artist album genre composer albumartist trk cd len size path kind year br sr vbr dbid added
    ("Hello World", "The Beatles", "Abbey Road", "Rock", "", "", 1, 1, 180000, 4000000, ":iPod_Control:Music:F00:AAAA.mp3", "mp3", 1969, 192, 44100, 0, 1001, 1700000000),
    ("apple", "Zed", "Zeta", "Pop", "Bach", "", 2, 1, 200000, 5000000, ":iPod_Control:Music:F01:BBBB.m4a", "aac", 2001, 256, 44100, 0, 1002, 1700000001),
    ("Мой друг", "Кино", "", "Rock", "", "", 0, 0, 210000, 6000000, ":iPod_Control:Music:F02:CCCC.mp3", "mp3", 0, 320, 48000, 1, 1003, 1700000002),
    ("9 to 5", "Dolly", "Nine", "Country", "", "Various", 3, 2, 170000, 3000000, ":iPod_Control:Music:F03:DDDD.wav", "wav", 1980, 1411, 44100, 0, 1004, 1700000003),
    ("Țară \U0001F600 song", "Alex", "Zeta", "Pop", "Bach", "", 5, 1, 190000, 4500000, ":iPod_Control:Music:F04:EEEE.mp3", "mp3", 2020, 128, 44100, 0, 1005, 1700000004),
    ("Zebra", "The Who", "Abbey Road", "Rock", "Mozart", "", 4, 1, 150000, 2500000, ":iPod_Control:Music:F05:FFFF.m4a", "aac", 1971, 160, 44100, 0, 1006, 1700000005),
]

TMP = None
BIN = {}
IDENT = lambda s: s  # libgpod under LC_ALL=C compares raw bytes


def setUpModule():
    global TMP
    TMP = tempfile.mkdtemp(prefix="ipoddb-test-")
    try:
        flags = subprocess.run(["pkg-config", "--cflags", "--libs", "libgpod-1.0"],
                               capture_output=True, text=True, check=True).stdout.split()
        for name in ("mkref", "dumpdb"):
            out = os.path.join(TMP, name)
            subprocess.run(["gcc", "-O1", os.path.join(HERE, name + ".c"), "-o", out] + flags,
                           check=True, capture_output=True)
            BIN[name] = out
    except (OSError, subprocess.CalledProcessError):
        raise unittest.SkipTest("libgpod development files / gcc not available")
    with open(os.path.join(TMP, "spec.tsv"), "w", encoding="utf-8") as f:
        for r in ROWS:
            f.write("\t".join(str(x) for x in r) + "\n")


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


_counter = [0]


def mkmount():
    _counter[0] += 1
    mp = os.path.join(TMP, f"ipod{_counter[0]}")
    os.makedirs(os.path.join(mp, "iPod_Control", "iTunes"))
    os.makedirs(os.path.join(mp, "iPod_Control", "Music", "F00"))
    return mp


def dbfile(mp):
    return os.path.join(mp, "iPod_Control", "iTunes", "iTunesDB")


def libgpod_write(count, faves=True):
    mp = mkmount()
    env = dict(os.environ, LC_ALL="C", TZ="UTC")
    r = subprocess.run([BIN["mkref"], mp, os.path.join(TMP, "spec.tsv"), str(count)]
                       + (["faves"] if faves else []), capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    return mp


def libgpod_dump(mp):
    r = subprocess.run([BIN["dumpdb"], mp], capture_output=True, text=True,
                       env=dict(os.environ, LC_ALL="C", TZ="UTC"))
    assert r.returncode == 0, "libgpod could not parse the database: " + r.stderr
    tracks, playlists = [], []
    for line in r.stdout.splitlines():
        f = line.split("\t")
        (tracks if f[0] == "T" else playlists).append(f[1:])
    return tracks, playlists


def newtrack(r):
    return NewTrack(title=r[0], artist=r[1], album=r[2], genre=r[3], composer=r[4],
                    albumartist=r[5], track_nr=r[6], cd_nr=r[7], tracklen_ms=r[8],
                    size=r[9], ipod_path=r[10], kind=r[11], year=r[12], bitrate=r[13],
                    samplerate=r[14], vbr=bool(r[15]), dbid=r[16], time_added=r[17],
                    tz_shift=0)


def read_db(mp):
    with open(dbfile(mp), "rb") as f:
        return f.read()


def mask_playlist(item):
    b = bytearray(item)
    b[0x18:0x24] = b"\0" * 12          # timestamp + random playlist id
    return bytes(b)


def mask_sql(item):
    b = bytearray(item)
    b[20:28] = b"\0" * 8               # random sql id
    return bytes(b)


def assert_same_db(tc, got: ITunesDB, want: ITunesDB):
    """Everything must match libgpod except fields libgpod randomises."""
    h1, h2 = bytearray(got._mhbd_hdr), bytearray(want._mhbd_hdr)
    for h in (h1, h2):
        h[8:12] = b"\0" * 4
        h[0x18:0x20] = b"\0" * 8
        h[0x48:0x50] = b"\0" * 8
    tc.assertEqual(bytes(h1), bytes(h2), "mhbd header")
    tc.assertEqual([s.type for s in got._sections], [s.type for s in want._sections])
    for a, b in zip(got._sections, want._sections):
        tc.assertTrue(a.structured and b.structured, f"section {a.type} not parsed")
        if a.type in (2, 3, 5):
            tc.assertEqual([mask_playlist(i) for i in a.items], [mask_playlist(i) for i in b.items],
                           f"playlist section {a.type}")
        elif a.type in (4, 8):   # libgpod writes these from a hash table: order is arbitrary
            tc.assertEqual(sorted(mask_sql(i) for i in a.items), sorted(mask_sql(i) for i in b.items),
                           f"section {a.type}")
        else:
            tc.assertEqual(a.items, b.items, f"section {a.type}")


class AppendMatchesLibgpod(unittest.TestCase):
    def test_append_two_equals_libgpod_with_six(self):
        base = ITunesDB(read_db(libgpod_write(4)))
        self.assertEqual(len(base), 4)
        base.add_tracks([newtrack(r) for r in ROWS[4:]], collate=IDENT)
        assert_same_db(self, ITunesDB(base.to_bytes()), ITunesDB(read_db(libgpod_write(6))))

    def test_one_at_a_time_equals_libgpod(self):
        base = ITunesDB(read_db(libgpod_write(4)))
        for r in ROWS[4:]:
            base.add_tracks([newtrack(r)], collate=IDENT)
            base = ITunesDB(base.to_bytes())          # round-trip through bytes each time
        assert_same_db(self, base, ITunesDB(read_db(libgpod_write(6))))

    def test_into_empty_database(self):
        base = ITunesDB(read_db(libgpod_write(0, faves=False)))
        self.assertEqual(len(base), 0)
        base.add_tracks([newtrack(r) for r in ROWS[:3]], collate=IDENT)
        assert_same_db(self, ITunesDB(base.to_bytes()), ITunesDB(read_db(libgpod_write(3, faves=False))))

    def test_existing_data_is_untouched(self):
        mp = libgpod_write(4)
        before = ITunesDB(read_db(mp))
        old_mhits = list(before._section(1).items)
        faves = [i for i in before._section(2).items if i[:4] == b"mhyp" and i[20] != 1]
        after = ITunesDB(read_db(mp))
        after.add_tracks([newtrack(ROWS[4])], collate=IDENT)
        again = ITunesDB(after.to_bytes())
        self.assertEqual(again._section(1).items[:4], old_mhits)
        self.assertEqual([i for i in again._section(2).items if i[:4] == b"mhyp" and i[20] != 1], faves)
        for stype in (5, 6, 10):
            self.assertEqual(again._section(stype).raw, before._section(stype).raw)


class LibgpodReadsOurOutput(unittest.TestCase):
    def test_libgpod_parses_and_sees_every_field(self):
        mp = libgpod_write(4)
        db = ITunesDB(read_db(mp))
        ids = db.add_tracks([newtrack(r) for r in ROWS[4:]], collate=IDENT)
        self.assertEqual(ids, [56, 57])
        with open(dbfile(mp), "wb") as f:
            f.write(db.to_bytes())
        tracks, playlists = libgpod_dump(mp)
        self.assertEqual(len(tracks), 6)
        for row, t in zip(ROWS, tracks):
            (_id, dbid, title, artist, album, genre, composer, albumartist, path, filetype, size,
             tracklen, trk, cd, year, bitrate, srate, type1, type2, visible, unplayed, marker,
             _comp, _added) = t
            self.assertEqual((title, artist, album, genre, composer, albumartist),
                             (row[0], row[1], row[2], row[3], row[4], row[5]))
            self.assertEqual((path, int(size), int(tracklen), int(trk), int(cd), int(year),
                              int(bitrate), int(srate), int(dbid)),
                             (row[10], row[9], row[8], row[6], row[7], row[12], row[13], row[14], row[16]))
            self.assertEqual((visible, unplayed), ("1", "1"))
        by_name = {p[0]: p for p in playlists}
        self.assertEqual(by_name["iPod"][2:], [str(i) for i in range(52, 58)])
        self.assertEqual(by_name["Faves"][2:], ["52", "53"])

    def test_vbr_and_type_flags(self):
        mp = libgpod_write(2, faves=False)
        db = ITunesDB(read_db(mp))
        db.add_tracks([newtrack(ROWS[2]), newtrack(ROWS[5])], collate=IDENT)   # VBR mp3, aac
        with open(dbfile(mp), "wb") as f:
            f.write(db.to_bytes())
        tracks, _ = libgpod_dump(mp)
        vbr_mp3, aac = tracks[2], tracks[3]
        self.assertEqual((vbr_mp3[17], vbr_mp3[18]), ("1", "1"))     # type1, type2
        self.assertEqual((aac[17], aac[18]), ("0", "0"))
        self.assertEqual(int(vbr_mp3[21]), 0x4D503320)               # 'MP3 '
        self.assertEqual(int(aac[21]), 0x4D344120)                   # 'M4A '

    def test_default_collation_still_parses(self):
        mp = libgpod_write(4)
        db = ITunesDB(read_db(mp))
        db.add_tracks([newtrack(r) for r in ROWS[4:]])     # default case-insensitive collation
        with open(dbfile(mp), "wb") as f:
            f.write(db.to_bytes())
        self.assertEqual(len(libgpod_dump(mp)[0]), 6)


def make_legacy(raw: bytes, header_len=0xF4, version=0x0D) -> bytes:
    """Turn a libgpod DB into one shaped like an iTunes 4.x/5.x DB: only tracks +
    playlists sections, short mhit headers, no index mhods."""
    db = ITunesDB(raw)
    keep = [s for s in db._sections if s.type in (1, 2)]
    # tracks with a shorter header
    items = []
    for it in db._section(1).items:
        hl = _u32(it, 4)
        b = bytearray(it[:header_len]) + it[hl:]
        _put32(b, 4, header_len)
        _put32(b, 8, len(b))
        items.append(bytes(b))
    keep[0].items = items
    # playlists without 52/53
    new_pl = []
    for it in db._section(2).items:
        hl, nm = _u32(it, 4), _u32(it, 12)
        pos, mods = hl, []
        for _ in range(nm):
            n = _u32(it, pos + 8)
            if _u32(it, pos + 12) not in (MH_INDEX, MH_JUMPTABLE):
                mods.append(it[pos:pos + n])
            pos += n
        head = bytearray(it[:hl])
        body = b"".join(mods) + it[pos:]
        _put32(head, 12, len(mods))
        _put32(head, 8, len(head) + len(body))
        new_pl.append(bytes(head) + body)
    keep[1].items = new_pl
    for s in keep:
        s.dirty = True
    db._sections = keep
    head = bytearray(db._mhbd_hdr)
    _put32(head, 0x10, version)
    _put32(head, 0x14, len(keep))
    db._mhbd_hdr = bytes(head)
    return db.to_bytes()


class LegacyLayout(unittest.TestCase):
    def test_short_headers_and_no_index_mhods_are_preserved(self):
        mp = libgpod_write(4)
        legacy = make_legacy(read_db(mp))
        with open(dbfile(mp), "wb") as f:
            f.write(legacy)
        self.assertEqual(len(libgpod_dump(mp)[0]), 4)          # libgpod accepts our legacy file
        db = ITunesDB(legacy)
        self.assertEqual(db._header_len_for_new_tracks(), 0xF4)
        db.add_tracks([newtrack(r) for r in ROWS[4:]], collate=IDENT)
        out = db.to_bytes()
        with open(dbfile(mp), "wb") as f:
            f.write(out)
        tracks, playlists = libgpod_dump(mp)
        self.assertEqual([t[2] for t in tracks][4:], [ROWS[4][0], ROWS[5][0]])
        again = ITunesDB(out)
        self.assertEqual({t.header_len for t in again.tracks}, {0xF4})
        mpl = [i for i in again._section(2).items if i[20] == 1][0]
        self.assertNotIn(MH_INDEX, [_u32(mpl, p + 12) for p in self._mhod_offsets(mpl)])

    @staticmethod
    def _mhod_offsets(mhyp):
        pos, out = _u32(mhyp, 4), []
        for _ in range(_u32(mhyp, 12)):
            out.append(pos)
            pos += _u32(mhyp, pos + 8)
        return out


class Refusals(unittest.TestCase):
    def setUp(self):
        self.raw = read_db(libgpod_write(4))

    def test_signed_database_is_refused(self):
        for off, val in ((0x30, 1), (0x30, 2), (0x70, 4)):
            b = bytearray(self.raw)
            b[off] = val
            with self.assertRaises(UnsupportedDatabase):
                ITunesDB(bytes(b))
        b = bytearray(self.raw)
        b[0x58] = 0x7F                                  # hash58 bytes present
        with self.assertRaises(UnsupportedDatabase):
            ITunesDB(bytes(b))

    def test_wrong_magic(self):
        with self.assertRaises(UnsupportedDatabase):
            ITunesDB(b"dbhm" + self.raw[4:])
        with self.assertRaises(ITunesDBError):
            ITunesDB(b"")

    def test_truncated_or_damaged_files_never_crash_unexpectedly(self):
        rng = random.Random(7)
        for _ in range(300):
            cut = rng.randrange(0, len(self.raw))
            try:
                ITunesDB(self.raw[:cut])
            except ITunesDBError:
                pass
        for _ in range(300):
            b = bytearray(self.raw)
            for _ in range(rng.randrange(1, 6)):
                b[rng.randrange(len(b))] = rng.randrange(256)
            try:
                db = ITunesDB(bytes(b))
                db.add_tracks([newtrack(ROWS[4])])
                db.to_bytes()
            except ITunesDBError:
                pass


# ---------------------------------------------------------------------------
# playlists
# ---------------------------------------------------------------------------
def pl_items(db, stype=2):
    return [i for i in db._section(stype).items if i[:4] == b"mhyp"]


def user_item(db, name, stype=2):
    return next(i for i in pl_items(db, stype) if i[20] != 1 and db_name(i) == name)


def db_name(item):
    return ITunesDB._item_strings(item[:_u32(item, 4)] + b"".join(_split_playlist(item)[1])).get(1, "")


def save_and_dump(mp, db):
    with open(dbfile(mp), "wb") as f:
        f.write(db.to_bytes())
    tracks, playlists = libgpod_dump(mp)
    return tracks, {p[0]: [int(x) for x in p[2:]] for p in playlists}


def positions(item):
    """Position values (mhod 100) of a playlist's members, in file order."""
    out = []
    for unit in _split_playlist(item)[2]:
        off = _u32(unit, 4)
        assert unit[off:off + 4] == b"mhod" and _u32(unit, off + 12) == MH_PLAYLIST_POS
        out.append(_u32(unit, off + 24))
    return out


def make_smart(db, pid):
    """Turn playlist *pid* into a (fake) smart playlist: add a smart-rules mhod (type 51)."""
    mhod = b"mhod" + (24).to_bytes(4, "little") + (88).to_bytes(4, "little") + (51).to_bytes(4, "little") + b"\0" * 72
    for stype in (2, 3):
        sec = db._section(stype)
        for n, it in enumerate(sec.items):
            if it[:4] == b"mhyp" and _u64(it, 28) == pid:
                hl = _u32(it, 4)
                b = bytearray(it[:hl] + mhod + it[hl:])
                _put32(b, 12, _u32(it, 12) + 1)
                _put32(b, 8, len(b))
                sec.items[n] = bytes(b)
                sec.dirty = True
    db._pl_cache = None


class PlaylistReading(unittest.TestCase):
    def test_playlists_as_libgpod_wrote_them(self):
        raw = read_db(libgpod_write(6))
        db = ITunesDB(raw)
        pls = db.playlists
        self.assertEqual([(p.name, p.is_master, p.is_smart, p.is_podcasts) for p in pls],
                         [("iPod", True, False, False), ("Faves", False, False, False)])
        self.assertEqual(pls[0].track_ids, list(range(52, 58)))
        self.assertEqual(pls[1].track_ids, [52, 53])
        self.assertEqual(db.playlist(pls[1].id), pls[1])
        self.assertEqual(pls[1].id, _u64(user_item(db, "Faves"), 28))
        with self.assertRaises(KeyError):
            db.playlist(12345)
        self.assertEqual(db.to_bytes(), raw)             # reading never dirties anything

    def test_track_fields_match_libgpod(self):
        mp = libgpod_write(6)
        db = ITunesDB(read_db(mp))
        tracks, _ = libgpod_dump(mp)
        self.assertEqual(len(db.tracks), 6)
        for mine, theirs in zip(db.tracks, tracks):
            self.assertEqual((mine.id, mine.size, mine.length_ms, mine.year, mine.bitrate),
                             (int(theirs[0]), int(theirs[10]), int(theirs[11]),
                              int(theirs[14]), int(theirs[15])))
        self.assertEqual(db.tracks[0].size, ROWS[0][9])
        self.assertEqual(db.tracks[0].length_ms, ROWS[0][8])
        # ...and for tracks we add ourselves
        db.add_tracks([newtrack(ROWS[2])], collate=IDENT)
        self.assertEqual((db.tracks[-1].size, db.tracks[-1].length_ms, db.tracks[-1].bitrate),
                         (ROWS[2][9], ROWS[2][8], ROWS[2][13]))


class PlaylistEditing(unittest.TestCase):
    def test_create_is_byte_identical_to_libgpods_own_playlist(self):
        mine = ITunesDB(read_db(libgpod_write(4, faves=False)))
        pid = mine.create_playlist("Faves", [52, 53])
        out = ITunesDB(mine.to_bytes())
        ref = ITunesDB(read_db(libgpod_write(4, faves=True)))
        for stype in (2, 3):
            self.assertEqual(mask_playlist(user_item(out, "Faves", stype)),
                             mask_playlist(user_item(ref, "Faves", stype)), f"section {stype}")
        assert_same_db(self, out, ref)                    # nothing else moved either
        self.assertEqual(out.playlist(pid).track_ids, [52, 53])
        self.assertEqual(out.playlist(pid).name, "Faves")
        self.assertNotEqual(pid, 0)

    def test_every_operation_is_accepted_by_libgpod(self):
        mp = libgpod_write(6, faves=True)
        original = ITunesDB(read_db(mp))
        db = ITunesDB(read_db(mp))
        faves = db.playlists[1].id
        master_before = pl_items(original)[0]

        pid = db.create_playlist("Road trip", [52, 54, 56])
        _, pls = save_and_dump(mp, db)
        self.assertEqual(pls["Road trip"], [52, 54, 56])
        self.assertEqual(pls["Faves"], [52, 53])

        db.rename_playlist(pid, "Drive \U0001F697 \u0218")
        _, pls = save_and_dump(mp, db)
        self.assertNotIn("Road trip", pls)
        self.assertEqual(pls["Drive \U0001F697 \u0218"], [52, 54, 56])

        db.set_playlist_tracks(pid, [56, 53, 52])
        _, pls = save_and_dump(mp, db)
        self.assertEqual(pls["Drive \U0001F697 \u0218"], [56, 53, 52])

        self.assertEqual(db.add_to_playlist(pid, [54, 53, 55]), 2)       # 53 is already there
        _, pls = save_and_dump(mp, db)
        self.assertEqual(pls["Drive \U0001F697 \u0218"], [56, 53, 52, 54, 55])

        db.move_playlist(pid, 0)
        _, pls = save_and_dump(mp, db)
        self.assertEqual(list(pls), ["iPod", "Drive \U0001F697 \u0218", "Faves"])

        db.delete_playlist(faves)
        _, pls = save_and_dump(mp, db)
        self.assertEqual(list(pls), ["iPod", "Drive \U0001F697 \u0218"])

        # everything we never meant to touch is byte-for-byte what libgpod wrote
        again = ITunesDB(read_db(mp))
        for stype in (1, 4, 5, 6, 8, 10):
            self.assertEqual(again._section(stype).raw, original._section(stype).raw, f"section {stype}")
        for stype in (2, 3):
            self.assertEqual(pl_items(again, stype)[0], master_before)
        self.assertEqual(again._tail, original._tail)

    def test_reordering_only_changes_positions(self):
        db = ITunesDB(read_db(libgpod_write(6)))
        pid = db.create_playlist("P", [52, 53, 54, 55])
        db = ITunesDB(db.to_bytes())
        before = {_u32(u, 24): u for u in _split_playlist(user_item(db, "P"))[2]}
        db.set_playlist_tracks(pid, [55, 53, 54, 52])
        for stype in (2, 3):
            item = user_item(ITunesDB(db.to_bytes()), "P", stype)
            head, mhods, units, sep = _split_playlist(item)
            self.assertEqual([_u32(u, 24) for u in units], [55, 53, 54, 52])
            self.assertEqual(positions(item), [0, 1, 2, 3])
            self.assertEqual(_u32(item, 44), 1)                      # sort order: manual
            self.assertEqual(_u32(item, 16), 4)
            self.assertEqual(_u32(item, 8), len(item))
            for u in units:                                          # same chunk apart from the position
                old = bytearray(before[_u32(u, 24)])
                old_off = _u32(old, 4)
                new = bytearray(u)
                for b in (old, new):
                    b[old_off + 24:old_off + 28] = b"\0\0\0\0"
                self.assertEqual(bytes(old), bytes(new))
        # removing one and adding a new one: the survivors keep their chunks
        db.set_playlist_tracks(pid, [54, 56, 55])
        item = user_item(ITunesDB(db.to_bytes()), "P")
        self.assertEqual([_u32(u, 24) for u in _split_playlist(item)[2]], [54, 56, 55])
        self.assertEqual(positions(item), [0, 1, 2])
        self.assertEqual(db.playlist(pid).track_ids, [54, 56, 55])

    def test_reordering_switches_the_playlist_to_manual_order(self):
        db = ITunesDB(read_db(libgpod_write(6)))
        pid = db.create_playlist("Sorted", [52, 53])
        for stype in (2, 3):                       # as if iTunes had it sorted by title (3)
            sec = db._section(stype)
            for n, it in enumerate(sec.items):
                if _u64(it, 28) == pid:
                    b = bytearray(it)
                    _put32(b, 44, 3)
                    sec.items[n] = bytes(b)
        self.assertEqual(_u32(user_item(db, "Sorted"), 44), 3)
        db.set_playlist_tracks(pid, [53, 52])
        for stype in (2, 3):
            self.assertEqual(_u32(user_item(db, "Sorted", stype), 44), 1)

    def test_duplicates(self):
        mp = libgpod_write(6)
        db = ITunesDB(read_db(mp))
        pid = db.create_playlist("Dup", [52, 52, 53])               # explicit duplicates are kept
        self.assertEqual(db.playlist(pid).track_ids, [52, 52, 53])
        self.assertEqual(db.add_to_playlist(pid, [52, 53, 54, 54]), 1)    # no duplicates by default
        self.assertEqual(db.playlist(pid).track_ids, [52, 52, 53, 54])
        self.assertEqual(db.add_to_playlist(pid, [52, 54], allow_duplicates=True), 2)
        self.assertEqual(db.playlist(pid).track_ids, [52, 52, 53, 54, 52, 54])
        self.assertEqual(positions(user_item(db, "Dup")), list(range(6)))
        db.set_playlist_tracks(pid, [53, 52, 52])                   # re-ordering duplicates
        self.assertEqual(db.playlist(pid).track_ids, [53, 52, 52])
        self.assertEqual(positions(user_item(db, "Dup")), [0, 1, 2])
        _, pls = save_and_dump(mp, db)                              # libgpod sees the duplicates too
        self.assertEqual(pls["Dup"], [53, 52, 52])

    def test_move_playlist_keeps_both_sections_in_step(self):
        db = ITunesDB(read_db(libgpod_write(6)))
        a = db.create_playlist("A")
        b = db.create_playlist("B")
        c = db.create_playlist("C")
        names = lambda: [p.name for p in db.playlists]
        self.assertEqual(names(), ["iPod", "Faves", "A", "B", "C"])
        db.move_playlist(c, 0)
        self.assertEqual(names(), ["iPod", "C", "Faves", "A", "B"])
        db.move_playlist(c, 99)                                      # clamped to the end
        self.assertEqual(names(), ["iPod", "Faves", "A", "B", "C"])
        db.move_playlist(b, -5)                                      # clamped to the start
        self.assertEqual(names(), ["iPod", "B", "Faves", "A", "C"])
        db.move_playlist(a, 1)
        out = ITunesDB(db.to_bytes())
        for stype in (2, 3):
            self.assertEqual([db_name(i) for i in pl_items(out, stype)],
                             ["iPod", "B", "A", "Faves", "C"], f"section {stype}")
            self.assertTrue(_u32(pl_items(out, stype)[0], 20) == 1)      # master first, still

    def test_errors_change_nothing(self):
        db = ITunesDB(read_db(libgpod_write(6)))
        pid = db.create_playlist("P", [52])
        master = db.playlists[0].id
        snapshot = db.to_bytes()
        for call in (lambda: db.set_playlist_tracks(pid, [52, 9999]),      # unknown track
                     lambda: db.add_to_playlist(pid, [9999]),
                     lambda: db.create_playlist("X", [9999]),
                     lambda: db.create_playlist("   "),
                     lambda: db.rename_playlist(pid, ""),
                     lambda: db.set_playlist_tracks(master, [52]),         # master
                     lambda: db.add_to_playlist(master, [52]),
                     lambda: db.rename_playlist(master, "x"),
                     lambda: db.delete_playlist(master),
                     lambda: db.move_playlist(master, 1)):
            with self.assertRaises(ValueError):
                call()
        for call in (lambda: db.set_playlist_tracks(777, []), lambda: db.rename_playlist(777, "x"),
                     lambda: db.delete_playlist(777), lambda: db.move_playlist(777, 0),
                     lambda: db.add_to_playlist(777, [52]), lambda: db.playlist(777)):
            with self.assertRaises(KeyError):
                call()
        self.assertEqual(db.to_bytes(), snapshot)

    def test_smart_playlists_are_recognised_and_protected(self):
        mp = libgpod_write(6)
        db = ITunesDB(read_db(mp))
        pid = db.create_playlist("Smart", [52, 53])
        make_smart(db, pid)
        info = db.playlist(pid)
        self.assertTrue(info.is_smart)
        self.assertFalse(db.playlist(db.playlists[1].id).is_smart)
        with self.assertRaises(ValueError):
            db.set_playlist_tracks(pid, [53, 52])
        with self.assertRaises(ValueError):
            db.add_to_playlist(pid, [54])
        db.rename_playlist(pid, "Smarter")                           # allowed
        db.move_playlist(pid, 0)
        self.assertEqual(db.playlists[1].name, "Smarter")
        self.assertEqual(db.playlist(pid).track_ids, [52, 53])
        db.delete_playlist(pid)                                      # allowed
        self.assertEqual([p.name for p in db.playlists], ["iPod", "Faves"])

    def test_playlist_only_in_the_legacy_section_is_still_found(self):
        db = ITunesDB(read_db(libgpod_write(6)))
        pid = db.create_playlist("Only3", [52])
        sec2 = db._section(2)
        sec2.items = [i for i in sec2.items if _u64(i, 28) != pid]
        sec2.dirty = True
        db._pl_cache = None
        self.assertEqual(db.playlist(pid).track_ids, [52])
        db.add_to_playlist(pid, [53])
        db.rename_playlist(pid, "Renamed")
        self.assertEqual(db.playlist(pid).track_ids, [52, 53])
        self.assertEqual(db.playlist(pid).name, "Renamed")
        db.delete_playlist(pid)
        with self.assertRaises(KeyError):
            db.playlist(pid)

    def test_new_playlist_matches_the_masters_header_length_and_style(self):
        raw = read_db(libgpod_write(6))
        db = ITunesDB(raw)
        db.create_playlist("Same")
        item = user_item(db, "Same")
        self.assertEqual(_u32(item, 4), _u32(pl_items(db)[0], 4))
        # a database whose playlist headers are longer / shorter gets matching headers
        for new_len in (0x2C, 0x4C, 0x80):
            b = ITunesDB(raw)
            for stype in (2, 3):
                sec = b._section(stype)
                sec.items = [self._resize_header(i, new_len) for i in sec.items]
                sec.dirty = True
            b._pl_cache = None
            pid = b.create_playlist("Same", [52, 53])
            out = ITunesDB(b.to_bytes())
            made = user_item(out, "Same")
            self.assertEqual(_u32(made, 4), new_len)
            self.assertEqual(out.playlist(pid).track_ids, [52, 53])
            self.assertEqual(out.playlist(pid).name, "Same")
            b.set_playlist_tracks(pid, [53])                         # editing works on short headers too
            self.assertEqual(b.playlist(pid).track_ids, [53])
            self.assertEqual(_u32(user_item(ITunesDB(b.to_bytes()), "Same"), 44) if new_len >= 48 else 1, 1)
            if new_len >= 0x4C:      # (libgpod itself can't read the 0x2C variant, so only check the others)
                _, pls = save_and_dump(libgpod_write(6), b)
                self.assertEqual(pls["Same"], [53])

    @staticmethod
    def _resize_header(item, new_len):
        old = _u32(item, 4)
        head = item[:old][:new_len] + b"\0" * max(0, new_len - old)
        b = bytearray(head + item[old:])
        _put32(b, 4, new_len)
        _put32(b, 8, len(b))
        return bytes(b)

    def test_playlists_in_separate_mhod_style_databases(self):
        """Databases that store each member's position mhod as its own chunk."""
        db = ITunesDB(read_db(libgpod_write(6)))
        for stype in (2, 3):
            sec = db._section(stype)
            sec.items = [self._to_separate(i) for i in sec.items]
            sec.dirty = True
        db._pl_cache = None
        self.assertTrue(_split_playlist(pl_items(db)[0])[3])
        pid = db.create_playlist("Sep", [53, 52])
        self.assertTrue(_split_playlist(user_item(db, "Sep"))[3])
        db.add_to_playlist(pid, [55])
        db.set_playlist_tracks(pid, [55, 52, 53])
        out = ITunesDB(db.to_bytes())
        self.assertEqual(out.playlist(pid).track_ids, [55, 52, 53])
        self.assertEqual(positions(user_item(out, "Sep")), [0, 1, 2])
        self.assertEqual(out.playlist(db.playlists[0].id).track_ids, list(range(52, 58)))
        _, pls = save_and_dump(libgpod_write(6), db)                # libgpod reads this style too
        self.assertEqual(pls["Sep"], [55, 52, 53])

    @staticmethod
    def _to_separate(item):
        """Rewrite an mhyp so each mhip's total is 76 and its position mhod follows it."""
        head, mhods, units, _ = _split_playlist(item)
        chunks = []
        for u in units:
            hl = _u32(u, 4)
            m = bytearray(u[:hl])
            _put32(m, 8, hl)
            chunks.append(bytes(m) + u[hl:])
        out = bytearray(head + b"".join(mhods) + b"".join(chunks))
        _put32(out, 8, len(out))
        return bytes(out)


class PlaylistsInSpecialDatabases(unittest.TestCase):
    def test_empty_database(self):
        mp = libgpod_write(0, faves=False)
        db = ITunesDB(read_db(mp))
        self.assertEqual([p.name for p in db.playlists], ["iPod"])
        with self.assertRaises(ValueError):
            db.create_playlist("X", [52])                            # there are no tracks yet
        pid = db.create_playlist("Empty")
        _, pls = save_and_dump(mp, db)
        self.assertEqual(pls, {"iPod": [], "Empty": []})
        ids = db.add_tracks([newtrack(r) for r in ROWS[:3]], collate=IDENT)
        self.assertEqual(db.add_to_playlist(pid, ids[::-1]), 3)
        _, pls = save_and_dump(mp, db)
        self.assertEqual(pls["Empty"], ids[::-1])
        self.assertEqual(pls["iPod"], ids)

    def test_legacy_layout(self):
        mp = libgpod_write(4)
        legacy = make_legacy(read_db(mp))
        db = ITunesDB(legacy)
        self.assertEqual([s.type for s in db._sections], [1, 2])    # only one playlist section
        pid = db.create_playlist("Old school", [52, 55])
        db.add_to_playlist(pid, [53])
        db.rename_playlist(pid, "Old school 2")
        with open(dbfile(mp), "wb") as f:
            f.write(db.to_bytes())
        _, playlists = libgpod_dump(mp)
        by_name = {p[0]: [int(x) for x in p[2:]] for p in playlists}
        self.assertEqual(by_name["Old school 2"], [52, 55, 53])
        self.assertEqual(by_name["Faves"], [52, 53])
        self.assertEqual(len(by_name["iPod"]), 4)
        again = ITunesDB(db.to_bytes())
        self.assertNotIn(MH_INDEX, [_u32(m, 12) for m in _split_playlist(pl_items(again)[0])[1]])
        # and new songs still go into the master playlist of a database with extra playlists
        again.add_tracks([newtrack(ROWS[4])], collate=IDENT)
        self.assertEqual(again.playlists[0].track_ids, [52, 53, 54, 55, 56])
        self.assertEqual(again.playlist(pid).track_ids, [52, 55, 53])

    def test_add_tracks_keeps_playlists_consistent(self):
        db = ITunesDB(read_db(libgpod_write(4)))
        pid = db.create_playlist("Mix", [52])
        before = db.playlists
        ids = db.add_tracks([newtrack(ROWS[4])], collate=IDENT)
        after = db.playlists
        self.assertEqual(after[0].track_ids, before[0].track_ids + ids)
        self.assertEqual([p.track_ids for p in after[1:]], [p.track_ids for p in before[1:]])
        db.add_to_playlist(pid, ids)
        self.assertEqual(db.playlist(pid).track_ids, [52] + ids)


class PlaylistFuzz(unittest.TestCase):
    def test_playlist_operations_on_damaged_files_fail_cleanly(self):
        raw = read_db(libgpod_write(6))
        rng = random.Random(11)
        for n in range(400):
            b = bytearray(raw)
            if n % 2:
                for _ in range(rng.randrange(1, 6)):
                    b[rng.randrange(len(b))] = rng.randrange(256)
            else:
                b = b[:rng.randrange(0, len(b))]
            try:
                db = ITunesDB(bytes(b))
                user = [p for p in db.playlists if not p.is_master]
                if user:
                    pid = user[0].id
                    db.add_to_playlist(pid, [52, 53])
                    db.set_playlist_tracks(pid, list(reversed(db.playlist(pid).track_ids)))
                    db.rename_playlist(pid, "x")
                    db.move_playlist(pid, 0)
                db.create_playlist("n")
                db.delete_playlist(db.playlists[-1].id)
                db.to_bytes()
            except (ITunesDBError, KeyError, ValueError):
                pass                                   # refusing is fine; any other exception is a bug


if __name__ == "__main__":
    unittest.main()
