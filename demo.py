"""demo - a pretend iPod, so the window can be tried (and developed) without a real one.

    python app.py --demo
    python app.py --demo --model MA127        # any model number, e.g. MA127 = iPod photo U2

It builds a throw-away folder that looks like a mounted iPod (database, Music folders,
SysInfo), fills it with made-up songs and playlists, and points the window at it.  Songs you
add to it are really copied into that folder - handy for checking drag & drop and paste.
The folder is deleted when you close the window.
"""
from __future__ import annotations

import base64
import os
import random
import shutil
import tempfile
import time
import zlib
from typing import List, Optional

import ipod_sync
from ipoddb import ITunesDB, NewTrack, _rename_playlist_item

# an empty, valid iTunesDB (as libgpod writes one): master playlist only
_EMPTY_DB = zlib.decompress(base64.b64decode(
    "eNrLzUhK+cLAwCDDy8DACKQNgJgDiG8qy12pKTNnAYkRBnmpDleuMV29MmsLwxAAuRnFKQlAeg8DxM/UNz+nJIbGbn/AzMDATBu3F8TQLFwqC3KAtArQ4UxQMZA9DZMMnkfwzJw+0bMxEybGSLFd+SkS0PSMbBYjNH3DxDIZAhjyGVLg6juADkvBY24LUCcrkOZkgIQ/I4MQijwTwwkUPi+DDQqfhaEWhc+MxudAs10cyEd2vwjQvch8UaB+RoZRMFwAcv5mGs3fo/l7NH8Py/y9B5xWaJK/E2Po4HYO2rg9kx5uZxuibT6Q27mGsNtZaVif0QIAAF98WCs="))

# (artist, album, year, genre, [(title, seconds), ...])   -- all made up
_SONGS = [
    ("Neon Harbor", "Midnight Drive", 2019, "Synthwave", [
        ("Midnight Drive", 231), ("Glass Skyline", 254), ("Tail Lights", 198), ("Overpass", 275), ("After the Rain", 312)]),
    ("The Paper Lanterns", "Slow Light", 2016, "Indie", [
        ("Slow Light", 214), ("Lemonade Summer", 187), ("Porch Song", 243), ("Cartwheels", 169), ("Moth", 226), ("Evergreen", 281)]),
    ("Violet Arcade", "Static Bloom", 2021, "Electronic", [
        ("Static Bloom", 267), ("Hexagon", 245), ("Low Battery", 221), ("Signal", 302), ("Afterglow", 258)]),
    ("Marlowe & Finch", "Small Hours", 2012, "Folk", [
        ("Small Hours", 205), ("Kettle", 176), ("River Road", 238), ("Letters Home", 291), ("Lantern Street", 184)]),
    ("Aurelio Vega", "Tierra Dorada", 2008, "Latin", [
        ("Tierra Dorada", 247), ("Costa", 219), ("Madrugada", 262), ("Luna Llena", 233)]),
    ("Kestrel", "Wide Open", 2004, "Rock", [
        ("Wide Open", 196), ("Highway Hymn", 224), ("Rust", 208), ("Quarter Mile", 187), ("Ghost Town", 301)]),
]
_PLAYLISTS = {
    "Road Trip": ["Midnight Drive", "Highway Hymn", "Quarter Mile", "Tail Lights", "Wide Open", "Overpass", "Costa"],
    "Workout": ["Hexagon", "Signal", "Static Bloom", "Rust", "Low Battery", "Ghost Town"],
    "Sunday Morning": ["Kettle", "Small Hours", "Porch Song", "Lemonade Summer", "River Road", "Evergreen"],
}


class DemoIPod(ipod_sync.IPod):
    """Pretends to have the disk of the chosen model (the real folder lives on your computer)."""
    capacity_bytes: int = 20 * 10**9

    def usage(self):
        try:
            made_up = sum(t.size for t in ITunesDB.from_file(self.db_path).tracks)
        except Exception:
            made_up = 0
        total = self.capacity_bytes * 93 // 100            # a formatted disk shows less than the label
        return total, max(0, total - made_up - 180_000_000 - 3 * 10**9)    # + some other stuff on the disk

    def free_bytes(self) -> int:
        return self.usage()[1]


def build(root: str, model: str = "M9282", name: str = "Adrian's iPod") -> None:
    """Create the pretend iPod in the (empty) folder *root*."""
    control = os.path.join(root, "iPod_Control")
    os.makedirs(os.path.join(control, "iTunes"))
    os.makedirs(os.path.join(control, "Device"))
    for i in range(20):
        os.makedirs(os.path.join(control, "Music", f"F{i:02d}"))
    with open(os.path.join(control, "Device", "SysInfo"), "w", encoding="utf-8") as f:
        f.write(f"ModelNumStr: {model}\n")

    db = ITunesDB(_EMPTY_DB)
    rng = random.Random(7)
    now = int(time.time())
    tracks: List[NewTrack] = []
    for artist, album, year, genre, songs in _SONGS:
        for n, (title, seconds) in enumerate(songs, 1):
            tracks.append(NewTrack(
                title=title, artist=artist, album=album, genre=genre, year=year, track_nr=n,
                tracks=len(songs), kind="mp3", ipod_path=f":iPod_Control:Music:F{rng.randrange(20):02d}:"
                f"{''.join(rng.choice('ABCDEFGHJKLMNPQRSTUVWXYZ') for _ in range(4))}.mp3",
                size=seconds * 40000, tracklen_ms=seconds * 1000, bitrate=128, samplerate=44100,
                time_added=now - rng.randrange(40 * 86400), time_modified=now, tz_shift=0))
    ids = db.add_tracks(tracks)
    by_title = {t.title: i for t, i in zip(tracks, ids)}
    for pl, titles in _PLAYLISTS.items():
        db.create_playlist(pl, [by_title[t] for t in titles])
    # name the master playlist (it is what iTunes shows as the iPod's name)
    _rename_master(db, name)
    with open(os.path.join(control, "iTunes", "iTunesDB"), "wb") as f:
        f.write(db.to_bytes())


def _rename_master(db: ITunesDB, name: str) -> None:
    master = next(p for p in db.playlists if p.is_master)
    db._edit_playlist(master.id, lambda item: _rename_playlist_item(item, name))


class Demo:
    """Owns the throw-away folder; give finder/opener to server.Core."""

    def __init__(self, model: str = "M9282", name: str = "Adrian's iPod"):
        self.root = tempfile.mkdtemp(prefix="demo-ipod-")
        self.model = model
        build(self.root, model, name)
        info = ipod_sync.ipod_models.describe(model)
        self._capacity = int((info.capacity_gb or 20) * 10**9)

    def opener(self, root: str, check_database: bool = True):
        base = ipod_sync.open_ipod(root, check_database)
        demo = DemoIPod(root=base.root, db_path=base.db_path, model=base.model,
                        music_dirs=base.music_dirs)
        demo.capacity_bytes = self._capacity
        return demo

    def finder(self):
        return [self.opener(self.root, check_database=False)]

    def close(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
