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
                    UnsupportedDatabase, _u32, _put32, MH_INDEX, MH_JUMPTABLE)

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


if __name__ == "__main__":
    unittest.main()
