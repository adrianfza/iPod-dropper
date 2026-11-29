"""ipod_sync - find an iPod, copy songs onto it and register them in its database.

Safety rules this module follows:
  * song files are copied first, the database is rewritten last, atomically;
  * the first time it touches an iPod it keeps the untouched original database
    (iTunesDB.original-before-ipoddropper) and it keeps the last 3 backups after;
  * if anything goes wrong before the database is replaced, the copied files are
    removed again and the iPod is left exactly as it was;
  * databases it cannot edit safely (signed / unknown layout) are refused.

Command line:
    python ipod_sync.py list
    python ipod_sync.py info  [--ipod E:\\]
    python ipod_sync.py add   [--ipod E:\\] song.mp3 "C:\\Music\\Album" ...
"""
from __future__ import annotations

import argparse
import errno
import glob
import os
import random
import shutil
import string
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable, List, Optional, Tuple

import mutagen
import mutagen.id3
import mutagen.mp4

try:
    from mutagen.mp3 import BitrateMode as _BitrateMode
except ImportError:                                   # very old mutagen
    _BitrateMode = None

import ipod_models
from ipoddb import (ITunesDB, ITunesDBError, NewTrack, UnsupportedDatabase)

# ---- what the iPod can play as-is, and what we convert ---------------------
DIRECT_EXTS = {".mp3": "mp3", ".m4a": "aac", ".wav": "wav", ".aif": "aiff", ".aiff": "aiff"}
CONVERT_EXTS = {".flac", ".ogg", ".oga", ".opus", ".wma", ".ape", ".wv", ".aac", ".mp2"}
SUPPORTED_EXTS = set(DIRECT_EXTS) | CONVERT_EXTS

ORIGINAL_BACKUP = "iTunesDB.original-before-ipoddropper"
BACKUP_PREFIX = "iTunesDB.ipoddropper-backup-"
KEEP_BACKUPS = 3


class SongError(Exception):
    """A single song can't be added (the batch carries on)."""


class DeviceIOError(SongError):
    """Windows could not write to / talk to the iPod while handling one song.

    A single one is treated like any other per-song failure (the batch carries on),
    but several in a row mean the connection or the iPod's disk is failing, and
    add_songs() then stops and puts everything back (see MAX_DEVICE_FAILURES)."""


class IPodError(Exception):
    """The iPod itself can't be used (nothing is changed)."""


# Windows error codes that mean "the device itself misbehaved" (not "this file is bad"):
#   21 not ready, 23 CRC error, 55 device no longer exists, 121 semaphore timeout,
#   483 device not connected, 1006 volume changed, 1117 I/O device error,
#   1167 device not connected, 1392 corrupt file, 1393 corrupt disk
_DEVICE_WINERRORS = {21, 23, 55, 121, 483, 1006, 1117, 1167, 1392, 1393}
_FULL_WINERRORS = {39, 112}                           # disk full
MAX_DEVICE_FAILURES = 2                               # in a row, then give up and roll back
_RETRY_PAUSE = 1.5                                    # seconds before the one retry of a copy
_FREE_MARGIN = 8 * 1024 * 1024                        # keep this much free on the iPod
_CHUNK = 1024 * 1024

DEVICE_HELP = (
    "Windows could not reliably talk to the iPod (I/O error). Unplug the iPod and plug it "
    "straight into a USB port on the laptop - no hub, try another port or cable - and make sure "
    "it is charged. Wait until the drive shows up in File Explorer, then try again. If it keeps "
    "happening: right-click the iPod drive > Properties > Tools > Check, or run "
    "'chkdsk E: /f' (use your iPod's drive letter) in a Command Prompt.")


def is_device_error(e: BaseException) -> bool:
    """True when an OSError looks like the device/connection failing."""
    if not isinstance(e, OSError):
        return False
    return (getattr(e, "winerror", None) in _DEVICE_WINERRORS
            or e.errno in (errno.EIO, errno.ENODEV, errno.ENXIO))


def is_disk_full(e: BaseException) -> bool:
    return isinstance(e, OSError) and (e.errno == errno.ENOSPC
                                       or getattr(e, "winerror", None) in _FULL_WINERRORS)


def os_error_text(e: OSError) -> str:
    code = getattr(e, "winerror", None)
    text = (e.strerror or str(e)).strip().rstrip(".")
    return f"Windows error {code}: {text}" if code else text


def _silent_remove(path: str) -> bool:
    """Remove *path* if it exists; True when it is gone (a dying disk may refuse)."""
    try:
        if os.path.exists(path):
            os.remove(path)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# finding the iPod
# ---------------------------------------------------------------------------
@dataclass
class IPod:
    root: str
    db_path: str
    model: str = ""
    music_dirs: List[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return f"{self.root}" + (f" ({self.model})" if self.model else "")

    @property
    def model_info(self):
        return ipod_models.describe(self.model)

    def free_bytes(self) -> int:
        return shutil.disk_usage(self.root).free

    def usage(self) -> Tuple[int, int]:
        """(total bytes, free bytes) of the iPod's disk."""
        u = shutil.disk_usage(self.root)
        return u.total, u.free


def _sysinfo_model(root: str) -> str:
    path = os.path.join(root, "iPod_Control", "Device", "SysInfo")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.lower().startswith("modelnumstr"):
                    return line.split(":", 1)[1].strip().lstrip("xX")
    except OSError:
        pass
    return ""


def _candidate_roots() -> List[str]:
    roots: List[str] = []
    if sys.platform == "win32":
        import ctypes
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for i, letter in enumerate(string.ascii_uppercase):
            if mask & (1 << i) and letter not in "AB":
                roots.append(f"{letter}:\\")
    else:
        for pattern in ("/media/*/*", "/run/media/*/*", "/mnt/*", "/Volumes/*"):
            roots += sorted(glob.glob(pattern))
    return roots


def find_ipods() -> List[IPod]:
    """Every mounted drive that has an iPod_Control folder."""
    found = []
    for root in _candidate_roots():
        try:
            if os.path.isdir(os.path.join(root, "iPod_Control")):
                found.append(open_ipod(root, check_database=False))
        except (OSError, IPodError):
            continue
    return found


def open_ipod(root: str, check_database: bool = True) -> IPod:
    """Validate *root* is a usable iPod.  Raises IPodError with a human message."""
    control = os.path.join(root, "iPod_Control")
    if not os.path.isdir(control):
        raise IPodError(f"{root} does not look like an iPod (no iPod_Control folder).")
    itunes = os.path.join(control, "iTunes")
    db_path = os.path.join(itunes, "iTunesDB")
    music = os.path.join(control, "Music")
    try:
        music_dirs = sorted(d for d in (os.listdir(music) if os.path.isdir(music) else [])
                            if len(d) == 3 and d[0] in "Ff" and d[1:].isdigit())
    except OSError as e:
        raise IPodError(f"Could not read the iPod ({os_error_text(e)}). " + DEVICE_HELP) from e
    ipod = IPod(root=root, db_path=db_path, model=_sysinfo_model(root),
                music_dirs=[os.path.join(music, d) for d in music_dirs])
    if not check_database:
        return ipod
    if not os.path.isfile(db_path):
        if os.path.isfile(os.path.join(itunes, "iTunesCDB")):
            raise IPodError("This iPod uses a compressed database (iTunesCDB) - a newer model "
                            "that this tool does not support.")
        raise IPodError("The iPod has no song database yet. Connect it to iTunes once "
                        "(or restore it) so it gets initialised, then try again.")
    if not ipod.music_dirs:
        raise IPodError("The iPod has no Music folders (iPod_Control\\Music\\F00...). "
                        "Restore it with iTunes once so they are created.")
    return ipod


def load_database(ipod: IPod) -> ITunesDB:
    try:
        return ITunesDB.from_file(ipod.db_path)
    except UnsupportedDatabase as e:
        raise IPodError(str(e)) from e
    except ITunesDBError as e:
        raise IPodError(f"The iPod database looks damaged ({e}). Nothing was changed.") from e
    except OSError as e:
        raise IPodError(f"Could not read the iPod database ({os_error_text(e)}). Nothing was "
                        "changed. " + (DEVICE_HELP if is_device_error(e) else "")) from e


# ---------------------------------------------------------------------------
# reading songs
# ---------------------------------------------------------------------------
@dataclass
class Song:
    path: str
    kind: str                      # mp3 | aac | wav | aiff
    title: str = ""
    artist: str = ""
    album: str = ""
    albumartist: str = ""
    genre: str = ""
    composer: str = ""
    track_nr: int = 0
    tracks: int = 0
    cd_nr: int = 0
    cds: int = 0
    year: int = 0
    length_ms: int = 0
    bitrate: int = 0
    samplerate: int = 44100
    vbr: bool = False

    @property
    def display(self) -> str:
        if self.artist and self.title:
            return f"{self.artist} - {self.title}"
        return self.title or os.path.basename(self.path)


def _num_pair(text: str) -> Tuple[int, int]:
    """'3/12' -> (3, 12);  '3' -> (3, 0)"""
    a, _, b = str(text).partition("/")
    def to_int(s):
        s = s.strip()
        return int(s) if s.isdigit() else 0
    return to_int(a), to_int(b)


def _first(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        v = v[0] if v else ""
    return str(v).strip()


def _extract_tags(tags) -> dict:
    out = dict(title="", artist="", album="", albumartist="", genre="", composer="",
               track="", disc="", date="")
    if tags is None:
        return out
    if isinstance(tags, mutagen.id3.ID3):
        def frame(name):
            f = tags.get(name)
            return _first(f.text) if f is not None and hasattr(f, "text") else ""
        out.update(title=frame("TIT2"), artist=frame("TPE1"), album=frame("TALB"),
                   albumartist=frame("TPE2"), composer=frame("TCOM"),
                   track=frame("TRCK"), disc=frame("TPOS"),
                   date=frame("TDRC") or frame("TYER"))
        tcon = tags.get("TCON")
        if tcon is not None:
            out["genre"] = _first(getattr(tcon, "genres", None) or tcon.text)
    elif isinstance(tags, mutagen.mp4.MP4Tags):
        def atom(k):
            return _first(tags.get(k))
        out.update(title=atom("\xa9nam"), artist=atom("\xa9ART"), album=atom("\xa9alb"),
                   albumartist=atom("aART"), genre=atom("\xa9gen"), composer=atom("\xa9wrt"),
                   date=atom("\xa9day"))
        trkn, disk = tags.get("trkn"), tags.get("disk")
        if trkn:
            out["track"] = f"{trkn[0][0]}/{trkn[0][1]}"
        if disk:
            out["disc"] = f"{disk[0][0]}/{disk[0][1]}"
    else:  # vorbis-comment style mapping (FLAC, Ogg, Opus) or similar
        def get(*keys):
            for k in keys:
                for variant in (k, k.lower(), k.upper()):
                    try:
                        v = tags.get(variant)
                    except Exception:
                        v = None
                    if v:
                        return _first(v)
            return ""
        out.update(title=get("title", "Title"), artist=get("artist", "Author"),
                   album=get("album", "WM/AlbumTitle"),
                   albumartist=get("albumartist", "album artist", "WM/AlbumArtist"),
                   genre=get("genre", "WM/Genre"), composer=get("composer", "WM/Composer"),
                   track=get("tracknumber", "track", "WM/TrackNumber"),
                   disc=get("discnumber", "disc", "WM/PartOfSet"),
                   date=get("date", "year", "WM/Year"))
    return out


def _tags_of(path: str) -> dict:
    """Tags of any file mutagen understands (FLAC/Ogg/Opus/WMA/... included); {} if none."""
    try:
        mf = mutagen.File(path)
        return _extract_tags(getattr(mf, "tags", None)) if mf is not None else _extract_tags(None)
    except Exception:
        return _extract_tags(None)


def read_song(path: str, tag_source: Optional[str] = None,
              fallback_title: Optional[str] = None) -> Song:
    """Read audio info from *path* (a file the iPod can play) and tags from *tag_source*
    (the original file, when *path* is a converted copy), falling back field by field to
    the tags inside *path*.  Raises SongError if *path* is not a readable audio file."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in DIRECT_EXTS:
        raise SongError(f"{ext or 'this'} files must be converted first")
    try:
        mf = mutagen.File(path)
    except Exception as e:                                  # mutagen raises many things
        raise SongError(f"cannot read it ({e.__class__.__name__}: {e})") from e
    if mf is None or getattr(mf, "info", None) is None:
        raise SongError("not a readable audio file")
    info = mf.info
    t = _extract_tags(mf.tags)
    if tag_source:
        preferred = _tags_of(tag_source)
        t = {k: (preferred.get(k) or t.get(k, "")) for k in t}
    track, tracks = _num_pair(t["track"])
    disc, discs = _num_pair(t["disc"])
    year = int(t["date"][:4]) if t["date"][:4].isdigit() else 0
    length_ms = int(round(float(getattr(info, "length", 0) or 0) * 1000))
    mode = getattr(info, "bitrate_mode", None)
    return Song(
        path=path, kind=DIRECT_EXTS[ext],
        title=t["title"] or fallback_title or os.path.splitext(os.path.basename(path))[0],
        artist=t["artist"], album=t["album"], albumartist=t["albumartist"],
        genre=t["genre"], composer=t["composer"],
        track_nr=track, tracks=tracks, cd_nr=disc, cds=discs, year=year,
        length_ms=length_ms,
        bitrate=int((getattr(info, "bitrate", 0) or 0) / 1000),
        samplerate=int(getattr(info, "sample_rate", 0) or 44100),
        vbr=bool(_BitrateMode is not None and mode in (_BitrateMode.VBR, _BitrateMode.ABR)))


def needs_conversion(path: str) -> Optional[str]:
    """None if the iPod can play this file as it is, else a short reason."""
    ext = os.path.splitext(path)[1].lower()
    if ext in CONVERT_EXTS:
        return f"{ext[1:].upper()} is not supported by the iPod"
    try:
        mf = mutagen.File(path)
    except Exception as e:
        raise SongError(f"cannot read it ({e.__class__.__name__}: {e})") from e
    if mf is None or getattr(mf, "info", None) is None:
        raise SongError("not a readable audio file")
    info = mf.info
    sr = int(getattr(info, "sample_rate", 0) or 0)
    if sr > 48000:
        return f"{sr} Hz is too high for the iPod"
    if ext == ".m4a":
        codec = str(getattr(info, "codec", "")).lower()
        if codec.startswith("drm") or "protected" in codec:
            raise SongError("copy-protected file (DRM) - the iPod only plays it if authorised by iTunes")
        if not codec.startswith("mp4a"):
            return f"{codec or 'this'} audio in .m4a needs converting"
    if ext in (".wav", ".aif", ".aiff"):
        if int(getattr(info, "bits_per_sample", 16) or 16) != 16:
            return "only 16-bit WAV/AIFF plays on the iPod"
    return None


# ---------------------------------------------------------------------------
# ffmpeg
# ---------------------------------------------------------------------------
def find_ffmpeg() -> Optional[str]:
    here = os.path.dirname(os.path.abspath(getattr(sys, "frozen", False) and sys.executable or __file__))
    for cand in (os.path.join(here, "ffmpeg.exe"), os.path.join(here, "ffmpeg"),
                 os.path.join(here, "ffmpeg", "ffmpeg.exe")):
        if os.path.isfile(cand):
            return cand
    return shutil.which("ffmpeg")


def convert_to_mp3(src: str, workdir: str, ffmpeg: str) -> str:
    out = os.path.join(workdir, f"{random.randrange(10**9)}.mp3")
    cmd = [ffmpeg, "-nostdin", "-y", "-v", "error", "-i", src, "-vn", "-map_metadata", "0",
           "-c:a", "libmp3lame", "-q:a", "2", "-id3v2_version", "3", "-ar", "44100", out]
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x08000000        # CREATE_NO_WINDOW
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800, **kwargs)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise SongError(f"conversion failed ({e})") from e
    if r.returncode != 0 or not os.path.isfile(out) or os.path.getsize(out) == 0:
        last = (r.stderr or "").strip().splitlines()[-1:] or ["unknown error"]
        raise SongError(f"conversion failed: {last[0]}")
    return out


# ---------------------------------------------------------------------------
# adding songs
# ---------------------------------------------------------------------------
@dataclass
class Result:
    added: List[str] = field(default_factory=list)
    skipped: List[Tuple[str, str]] = field(default_factory=list)   # duplicates
    failed: List[Tuple[str, str]] = field(default_factory=list)
    ignored: List[str] = field(default_factory=list)               # not audio (covers, .txt ...)
    cancelled: bool = False
    device_trouble: bool = False       # some failure was Windows/iPod I/O, not the song itself
    track_ids: List[int] = field(default_factory=list)   # iPod track id of every song now on it
    new_track_ids: List[int] = field(default_factory=list)   # ... of those, the ones just added
    playlist_added: int = 0            # how many songs were put into the requested playlist
    playlist_id: Optional[int] = None  # the playlist they went into (also when it was just created)


def _copy_to_ipod(src: str, dest: str, expected_size: int, on_bytes=None) -> None:
    """Copy *src* onto the iPod and make sure it is really there.

    Raises SongError when the *song file* can't be read or the iPod is full, and
    DeviceIOError when the iPod (or the USB connection) fails.  Data is flushed to the
    disk before returning, so a failing disk is noticed now and not after we have
    already listed the song in the database.
    """
    try:
        fin = open(src, "rb")
    except OSError as e:
        raise SongError(f"cannot read the file ({os_error_text(e)})") from e
    done = 0
    with fin:
        try:
            with open(dest, "wb") as fout:
                while True:
                    try:
                        block = fin.read(_CHUNK)
                    except OSError as e:
                        raise SongError(f"cannot read the file ({os_error_text(e)})") from e
                    if not block:
                        break
                    fout.write(block)
                    done += len(block)
                    if on_bytes:
                        on_bytes(done, False)
                if on_bytes:
                    on_bytes(done, True)              # now waiting for the iPod's disk to confirm
                fout.flush()
                os.fsync(fout.fileno())
            if os.path.getsize(dest) != expected_size:
                raise DeviceIOError("the copy on the iPod is incomplete (connection lost?)")
        except OSError as e:
            if is_disk_full(e):
                raise SongError("the iPod is full") from e
            raise DeviceIOError(f"writing to the iPod failed ({os_error_text(e)})") from e


def expand_inputs(paths: Iterable[str]) -> Tuple[List[str], List[str]]:
    """Files and folders -> (audio files, ignored files).  Folders are searched recursively."""
    files, ignored = [], []

    def is_audio(path: str) -> bool:
        name = os.path.basename(path)
        return (not name.startswith("._")                      # macOS resource-fork litter
                and os.path.splitext(name)[1].lower() in SUPPORTED_EXTS)

    for p in paths:
        p = os.path.abspath(p)
        if os.path.isdir(p):
            for dirpath, dirnames, filenames in os.walk(p):
                dirnames.sort()
                for name in sorted(filenames):
                    full = os.path.join(dirpath, name)
                    (files if is_audio(full) else ignored).append(full)
        elif os.path.isfile(p):
            (files if is_audio(p) else ignored).append(p)
        else:
            ignored.append(p)
    seen, unique = set(), []
    for f in files:
        key = os.path.normcase(f)
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique, ignored


def _pick_destination(ipod: IPod, ext: str) -> Tuple[str, str]:
    """-> (filesystem path, iPod-style path ':iPod_Control:Music:F07:ABCD.mp3')"""
    for _ in range(200):
        folder = random.choice(ipod.music_dirs)
        name = "".join(random.choices(string.ascii_uppercase, k=4)) + ext
        full = os.path.join(folder, name)
        if not os.path.exists(full):
            ipod_path = ":iPod_Control:Music:" + os.path.basename(folder) + ":" + name
            return full, ipod_path
    raise IPodError("could not find a free file name on the iPod")


def _backup_database(ipod: IPod):
    folder = os.path.dirname(ipod.db_path)
    original = os.path.join(folder, ORIGINAL_BACKUP)
    if not os.path.exists(original):
        shutil.copy2(ipod.db_path, original)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    shutil.copy2(ipod.db_path, os.path.join(folder, BACKUP_PREFIX + stamp))
    old = sorted(glob.glob(os.path.join(folder, BACKUP_PREFIX + "*")))
    for path in old[:-KEEP_BACKUPS]:
        try:
            os.remove(path)
        except OSError:
            pass


def _write_database_atomically(ipod: IPod, data: bytes):
    tmp = ipod.db_path + ".new"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, ipod.db_path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _commit_database(ipod: IPod, db: ITunesDB, expected_tracks: Optional[int] = None) -> None:
    """Re-read what we are about to write, back the old database up, replace it atomically."""
    data = db.to_bytes()
    check = ITunesDB(data)
    if expected_tracks is not None and len(check) != expected_tracks:
        raise ITunesDBError("track count mismatch after update")
    _backup_database(ipod)
    _write_database_atomically(ipod, data)


def edit_database(ipod: IPod, mutate: Callable[[ITunesDB], object]):
    """Load the iPod's database fresh, let *mutate(db)* change it, verify and save it.

    Used for everything that only touches the database (playlists, ordering).  Nothing is
    written unless the changed database re-parses cleanly; the old one is backed up first.
    Returns whatever *mutate* returns.  Raises IPodError with a message fit for the user.
    """
    db = load_database(ipod)
    try:
        out = mutate(db)
        _commit_database(ipod, db, len(db))
        return out
    except (KeyError, ValueError) as e:                  # e.g. "no such playlist"
        raise IPodError(str(e.args[0]) if e.args else str(e)) from e
    except (ITunesDBError, OSError) as e:
        why = os_error_text(e) if isinstance(e, OSError) else str(e)
        raise IPodError(f"Could not update the iPod database ({why}). The iPod is unchanged. "
                        + (DEVICE_HELP if is_device_error(e) else "")) from e


def add_songs(ipod: IPod, paths: Iterable[str],
              progress: Optional[Callable[[int, int, str], None]] = None,
              log: Optional[Callable[[str, str], None]] = None,
              cancel: Optional[threading.Event] = None,
              playlist: Optional[int] = None,
              new_playlist: Optional[str] = None,
              activity: Optional[Callable[[str, int, int], None]] = None) -> Result:
    """Copy songs onto the iPod and register them.  Returns what happened.

    progress(i, total, label) is called before each file; log(level, text) with
    level in {"ok", "skip", "error", "info"}.  With *playlist* (a playlist id) every song
    that is on the iPod afterwards - new ones and ones that were already there - is also
    put into that playlist, in one atomic database update.  *new_playlist* does the same
    for a playlist that is created (with that name) in that same update.  activity(text, done,
    total) says what is happening right now inside the current file (reading, converting,
    copying n of m bytes, waiting for the disk, saving the list) - for a live progress display.
    """
    result = Result()
    say = log or (lambda level, text: None)
    tick = progress or (lambda i, n, label: None)
    doing = activity or (lambda text, done, total: None)

    files, ignored = expand_inputs(paths)
    result.ignored = ignored
    if not files:
        return result

    db = load_database(ipod)
    existing_count = len(db)
    if playlist is not None:
        try:
            db.playlist(playlist)
        except KeyError:
            raise IPodError("That playlist no longer exists on the iPod. Nothing was changed.") from None
    seen = {}                         # (title, artist, album) -> index in new_tracks, within this batch
    refs: List[Tuple[str, int]] = []  # per song now on the iPod: ("new", index) | ("old", track id)
    new_tracks: List[NewTrack] = []
    copied: List[str] = []            # files we put on the iPod (for rollback)
    db_written = False
    ffmpeg = None
    workdir = tempfile.mkdtemp(prefix="ipoddropper-")
    total = len(files)

    def cleanup_copied() -> int:
        """Remove everything we copied; returns how many files the iPod would not let go."""
        stuck = sum(1 for p in copied if not _silent_remove(p))
        copied.clear()
        return stuck

    device_failures = 0               # in a row; reset by every song that gets through

    try:
        for i, src in enumerate(files, 1):
            if cancel is not None and cancel.is_set():
                result.cancelled = True
                break
            name = os.path.basename(src)
            tick(i, total, name)
            temp_converted = None
            try:
                doing("Reading", 0, 0)
                reason = needs_conversion(src)
                use = src
                if reason:
                    if ffmpeg is None:
                        ffmpeg = find_ffmpeg() or ""
                    if not ffmpeg:
                        raise SongError(f"{reason}, and ffmpeg was not found to convert it "
                                        "(put ffmpeg.exe next to this program, or install ffmpeg)")
                    say("info", f"Converting {name} to MP3 ({reason})")
                    doing("Converting to MP3", 0, 0)
                    use = temp_converted = convert_to_mp3(src, workdir, ffmpeg)
                song = read_song(use, tag_source=src if temp_converted else None,
                                 fallback_title=os.path.splitext(name)[0])
                if song.length_ms <= 0:
                    raise SongError("the file has no audio or is damaged")

                key = (song.title.strip().lower(), song.artist.strip().lower(), song.album.strip().lower())
                old_id = db.find_duplicate(song.title, song.artist, song.album)
                if key in seen or old_id is not None:
                    refs.append(("new", seen[key]) if key in seen else ("old", old_id))
                    result.skipped.append((src, "already on the iPod"))
                    say("skip", f"Already on the iPod: {song.display}")
                    continue

                size = os.path.getsize(use)
                try:
                    free = ipod.free_bytes()
                except OSError as e:
                    raise DeviceIOError("cannot ask the iPod for its free space "
                                        f"({os_error_text(e)})") from e
                if free < size + _FREE_MARGIN:
                    raise SongError("the iPod is full")

                ext = os.path.splitext(use)[1].lower()
                dest, ipod_path = _pick_destination(ipod, ext)
                copied.append(dest)               # from here on a rollback must remove it
                def on_bytes(done_bytes, flushing, _size=size):
                    doing("Waiting for the iPod's disk" if flushing else "Copying", done_bytes, _size)

                say("info", f"{name}: copying {size / 1e6:.1f} MB to {os.path.basename(os.path.dirname(dest))}")
                started = time.time()
                try:
                    for attempt in (1, 2):        # one retry: USB hiccups do happen
                        try:
                            _copy_to_ipod(use, dest, size, on_bytes)
                            say("info", f"{name}: copied in {time.time() - started:.1f} s")
                            break
                        except DeviceIOError as e:
                            if attempt == 2:
                                raise
                            say("info", f"{name}: {e} - trying once more")
                            time.sleep(_RETRY_PAUSE)
                except SongError:
                    if _silent_remove(dest):      # (if the iPod refuses, the final rollback retries)
                        copied.remove(dest)
                    raise
                device_failures = 0

                seen[key] = len(new_tracks)
                refs.append(("new", len(new_tracks)))
                new_tracks.append(NewTrack(
                    title=song.title, artist=song.artist, album=song.album,
                    albumartist=song.albumartist, genre=song.genre, composer=song.composer,
                    ipod_path=ipod_path, kind=song.kind, size=size, tracklen_ms=song.length_ms,
                    track_nr=song.track_nr, tracks=song.tracks, cd_nr=song.cd_nr, cds=song.cds,
                    year=song.year, bitrate=song.bitrate, samplerate=song.samplerate, vbr=song.vbr,
                    time_modified=int(os.path.getmtime(src)), time_added=int(time.time())))
                result.added.append(src)
                say("ok", f"Added: {song.display}")
            except (SongError, OSError) as err:
                if isinstance(err, OSError):      # anything we did not expect from the disk
                    err = (DeviceIOError if is_device_error(err) else SongError)(os_error_text(err))
                result.failed.append((src, str(err)))
                say("error", f"{name}: {err}")
                if isinstance(err, DeviceIOError):
                    result.device_trouble = True
                    device_failures += 1
                    if device_failures >= MAX_DEVICE_FAILURES:
                        raise IPodError(
                            "Windows lost contact with the iPod, so I stopped. Nothing was "
                            "changed on the iPod: songs copied during this run were removed "
                            "again. " + DEVICE_HELP) from err
            finally:
                if temp_converted and os.path.exists(temp_converted):
                    try:
                        os.remove(temp_converted)
                    except OSError:
                        pass

        if new_tracks or ((playlist is not None or new_playlist) and refs):
            doing("Saving the song list on the iPod", 0, 0)
            try:
                new_ids = db.add_tracks(new_tracks) if new_tracks else []
                ids = [new_ids[n] if kind == "new" else n for kind, n in refs]
                target = playlist
                if new_playlist and ids:
                    target = db.create_playlist(new_playlist.strip() or "New Playlist")
                added_to_playlist = db.add_to_playlist(target, ids) if target is not None else 0
                _commit_database(ipod, db, existing_count + len(new_tracks))
                db_written = True
                result.new_track_ids = new_ids
                result.track_ids = ids
                result.playlist_added = added_to_playlist
                result.playlist_id = target
            except (ITunesDBError, OSError, KeyError, ValueError) as e:
                why = os_error_text(e) if isinstance(e, OSError) else str(e.args[0] if e.args else e)
                raise IPodError(f"Could not update the iPod database ({why}). "
                                "The songs were removed again; the iPod is unchanged. "
                                + (DEVICE_HELP if is_device_error(e) else "")) from e
        else:
            result.track_ids = [n for kind, n in refs if kind == "old"]
    except BaseException as exc:
        if not db_written:
            stuck = cleanup_copied()  # never leave unregistered files behind
            if stuck and isinstance(exc, IPodError):
                exc.args = (f"{exc} ({stuck} copied file(s) could not be removed because the iPod "
                            "is not responding. They are not in the database, so they are "
                            "harmless - they only take up a little space.)",)
        raise
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return result


# ---------------------------------------------------------------------------
# command line
# ---------------------------------------------------------------------------
def _pick_ipod(arg: Optional[str]) -> IPod:
    if arg:
        return open_ipod(arg)
    found = find_ipods()
    if not found:
        raise IPodError("No iPod found. Connect it (it must show up as a drive) and try again.")
    if len(found) > 1:
        raise IPodError("More than one iPod found: " + ", ".join(i.root for i in found)
                        + ". Choose one with --ipod.")
    return open_ipod(found[0].root)


def _write_and_read_back(path: str, size: int) -> None:
    """Write *size* bytes of random data to *path*, flush to disk, read them back, compare."""
    import hashlib
    block = os.urandom(_CHUNK)
    want, left = hashlib.sha256(), size
    try:
        with open(path, "wb") as f:
            while left > 0:
                part = block[:min(left, _CHUNK)]
                f.write(part)
                want.update(part)
                left -= len(part)
            f.flush()
            os.fsync(f.fileno())
        got = hashlib.sha256()
        with open(path, "rb") as f:
            while True:
                part = f.read(_CHUNK)
                if not part:
                    break
                got.update(part)
    finally:
        _silent_remove(path)
    if got.digest() != want.digest():
        raise SongError("what was read back is not what was written (the disk corrupts data)")


def check_ipod(ipod: IPod, song: Optional[str] = None, say=print) -> bool:
    """Find out whether *Windows* can write to this iPod at all, without touching its database.

    Writes (and removes again) throw-away files of growing size next to the music, and, when
    a song is given, also reads that song and copies it onto the iPod exactly like add_songs()
    does.  The step that fails tells whether the problem is the song, the connection, or the disk."""
    folder = ipod.music_dirs[0] if ipod.music_dirs else os.path.join(ipod.root, "iPod_Control", "Music")
    tmp = os.path.join(folder, "IPODDROPPERTEST.tmp")
    results = {}

    def run(key: str, label: str, fn) -> None:
        try:
            fn()
            results[key] = True
            say(f"  ok    {label}")
        except (OSError, SongError) as e:
            results[key] = False
            why = os_error_text(e) if isinstance(e, OSError) else str(e)
            say(f"  FAIL  {label}: {why}")

    def read_whole_song():
        with open(song, "rb") as f:
            while f.read(_CHUNK):
                pass

    say(f"Testing {ipod.label}")
    if song:
        run("song", f"read the song from your computer ({os.path.basename(song)})", read_whole_song)
    for size in (64 * 1024, 1024 * 1024, 8 * 1024 * 1024, 32 * 1024 * 1024):
        pretty = f"{size // 1024} KB" if size < 1024 * 1024 else f"{size // (1024 * 1024)} MB"
        run(f"write{size}", f"write {pretty} to the iPod and read it back",
            lambda s=size: _write_and_read_back(tmp, s))
    if song and results.get("song"):
        def copy_it():
            try:
                _copy_to_ipod(song, tmp, os.path.getsize(song))
            finally:
                _silent_remove(tmp)
        run("copy", "copy that song onto the iPod the way the program does", copy_it)

    writes_ok = all(v for k, v in results.items() if k.startswith("write"))
    if results.get("song") is False:
        say("-> Windows cannot read the song file itself. Copy it to your Desktop first, or use "
            "another file; if it is in a OneDrive/cloud folder, make it 'Always keep on this device'.")
    if not writes_ok:
        say("-> Windows cannot write to the iPod's disk reliably. That is the connection or the iPod, "
            "not the program. " + DEVICE_HELP)
    elif results.get("copy") is False:
        say("-> Plain writes work but copying this song failed; please send me this whole output.")
    elif all(results.values()):
        say("-> Everything worked. The iPod and the song are fine.")
    return all(results.values())


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Put songs on an iPod without iTunes.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="show connected iPods")
    p_check = sub.add_parser("check", help="test whether Windows can write to the iPod (changes nothing)")
    p_check.add_argument("--ipod")
    p_check.add_argument("song", nargs="?", help="a song file that failed, to test it too")
    p_info = sub.add_parser("info", help="show what is on the iPod")
    p_info.add_argument("--ipod")
    p_add = sub.add_parser("add", help="add songs / folders")
    p_add.add_argument("--ipod")
    p_add.add_argument("paths", nargs="+")
    args = ap.parse_args(argv)

    try:
        if args.cmd == "list":
            ipods = find_ipods()
            for i in ipods:
                print(i.label)
            if not ipods:
                print("No iPod found.")
            return 0
        ipod = _pick_ipod(args.ipod)
        if args.cmd == "check":
            return 0 if check_ipod(ipod, args.song) else 1
        if args.cmd == "info":
            db = load_database(ipod)
            print(f"iPod:       {ipod.label}")
            print(f"Songs:      {len(db)}")
            print(f"DB version: {db.version:#x}")
            total, free = ipod.usage()
            print(f"Disk:       {total:,} bytes total, {free:,} bytes free (what Windows reports for {ipod.root})")
            print(f"            = {total / 1024 ** 3:.2f} GB total, {free / 1024 ** 3:.2f} GB free "
                  "(1 GB = 1024 MB, like File Explorer)")
            print(f"Music:      {sum(t.size for t in db.tracks) / 1024 ** 3:.2f} GB listed in the database")
            return 0
        res = add_songs(ipod, args.paths,
                        progress=lambda i, n, label: print(f"[{i}/{n}] {label}", flush=True),
                        log=lambda level, text: print(f"   {level}: {text}"))
        print(f"\nAdded {len(res.added)}, already there {len(res.skipped)}, failed {len(res.failed)}, "
              f"ignored (not songs) {len(res.ignored)}.")
        if res.added:
            print("Now eject the iPod from your computer before unplugging it.")
        if res.device_trouble:
            print(DEVICE_HELP)
        return 0 if not res.failed else 1
    except IPodError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
    except OSError as e:                      # e.g. the drive vanished during "info"
        print(f"Error: {os_error_text(e)}", file=sys.stderr)
        if is_device_error(e):
            print(DEVICE_HELP, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
