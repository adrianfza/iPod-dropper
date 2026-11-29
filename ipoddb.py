"""ipoddb - a small, dependency-free iTunesDB editor.

It *appends* tracks to an iTunesDB that already exists on an iPod and leaves
every byte it does not need to change exactly as it found it.  The layout
knowledge was taken from libgpod's reader and writer (itdb_itunesdb.c) and the
output is tested against libgpod itself (see tests/).

Scope (on purpose):
  * click-wheel iPods whose database is not signed (iPod 4th gen, Photo,
    Mini, 5th gen ...).  Signed databases (nano 3G+/classic/touch) are refused.
  * adding tracks, and creating / renaming / deleting / re-ordering playlists and
    changing what is in them.  Removing / editing tracks is not implemented.
"""
from __future__ import annotations

import base64
import functools
import random
import struct
import time
import unicodedata
import zlib
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional

MAC_EPOCH = 2082844800          # seconds between 1904-01-01 and 1970-01-01
FIRST_IPOD_ID = 52              # libgpod starts numbering tracks here

# mhod (string / data record) types
MH_TITLE, MH_PATH, MH_ALBUM, MH_ARTIST, MH_GENRE, MH_FILETYPE = 1, 2, 3, 4, 5, 6
MH_COMMENT, MH_COMPOSER, MH_GROUPING = 8, 12, 13
MH_ALBUMARTIST = 22
MH_SORT_ARTIST, MH_SORT_TITLE, MH_SORT_ALBUM = 23, 27, 28
MH_SORT_ALBUMARTIST, MH_SORT_COMPOSER = 29, 30
MH_INDEX, MH_JUMPTABLE, MH_PLAYLIST_POS = 52, 53, 100
MH_PLAYLIST_PREFS = 100          # same number, but as a playlist's own (header-level) mhod
MH_ALBUM_ALBUM, MH_ALBUM_ARTIST, MH_ALBUM_SORT_ARTIST, MH_ARTIST_NAME = 200, 201, 202, 300

# mhods that hold a UTF-16 / UTF-8 string in the standard layout
_STRING_MHODS = {1, 2, 3, 4, 5, 6, 8, 9, 12, 13, 14, 18, 19, 20, 21, 22, 23,
                 24, 27, 28, 29, 30, 31, 200, 201, 202, 300}

# mhod 52 sort types, in the order libgpod writes them
_SORT_TITLE, _SORT_ALBUM, _SORT_ARTIST, _SORT_GENRE, _SORT_COMPOSER = 0x03, 0x04, 0x05, 0x07, 0x12
_INDEX_ORDER = (_SORT_TITLE, _SORT_ARTIST, _SORT_ALBUM, _SORT_GENRE, _SORT_COMPOSER)

# mhsd section type -> (list header tag, item tag)
_LISTS = {1: (b"mhlt", b"mhit"), 2: (b"mhlp", b"mhyp"), 3: (b"mhlp", b"mhyp"),
          4: (b"mhla", b"mhia"), 5: (b"mhlp", b"mhyp"), 6: (b"mhlt", b"mhit"),
          8: (b"mhli", b"mhii"), 10: (b"mhlt", b"mhit")}


class ITunesDBError(Exception):
    """Base class."""


class CorruptDatabase(ITunesDBError):
    """The file does not look like a valid iTunesDB."""


class UnsupportedDatabase(ITunesDBError):
    """A valid iTunesDB that this module must not modify (e.g. signed)."""


# --------------------------------------------------------------------------
# tiny binary helpers
# --------------------------------------------------------------------------
def _u16(b, o): return struct.unpack_from("<H", b, o)[0]
def _u32(b, o): return struct.unpack_from("<I", b, o)[0]
def _u64(b, o): return struct.unpack_from("<Q", b, o)[0]
def _p32(v): return struct.pack("<I", v & 0xFFFFFFFF)
def _put32(buf: bytearray, off: int, v: int): buf[off:off + 4] = _p32(v)


def _chunk_len(data: bytes, off: int, what: str = "chunk") -> int:
    """Total length of a chunk whose total length lives at +8."""
    if off + 12 > len(data):
        raise CorruptDatabase(f"{what} at {off:#x} runs past end of file")
    n = _u32(data, off + 8)
    if n < 12 or off + n > len(data):
        raise CorruptDatabase(f"{what} at {off:#x} has bad length {n}")
    return n


class _W:
    """Sequential little-endian writer with position checkpoints."""

    def __init__(self): self.b = bytearray()
    def u8(self, v): self.b += struct.pack("<B", v & 0xFF)
    def u16(self, v): self.b += struct.pack("<H", v & 0xFFFF)
    def u32(self, v): self.b += _p32(v)
    def u64(self, v): self.b += struct.pack("<Q", v & 0xFFFFFFFFFFFFFFFF)
    def f32(self, v): self.b += struct.pack("<f", v)
    def z32(self, n): self.b += b"\0" * (4 * n)
    def raw(self, d): self.b += d

    def at(self, off: int):
        assert len(self.b) == off, f"layout drift: at {len(self.b):#x}, expected {off:#x}"


# --------------------------------------------------------------------------
# strings
# --------------------------------------------------------------------------
def default_collate(s: str) -> str:
    """Case/accent-insensitive sort key (approximates iTunes ordering)."""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.casefold()


def _decode_mhod_string(raw: bytes, enc: int) -> str:
    if enc == 2:
        return raw.decode("utf-8", "replace")
    return raw.decode("utf-16-le", "replace")


def _mk_string_mhod(mtype: int, text: str) -> bytes:
    data = text.encode("utf-16-le", "surrogatepass")
    w = _W()
    w.raw(b"mhod"); w.u32(24); w.u32(40 + len(data)); w.u32(mtype); w.z32(2)
    w.u32(1)                 # string type: UTF-16LE
    w.u32(len(data))
    w.u32(1); w.u32(0)
    w.raw(data)
    return bytes(w.b)


def _mk_position_mhod(pos: int) -> bytes:
    w = _W()
    w.raw(b"mhod"); w.u32(24); w.u32(44); w.u32(MH_PLAYLIST_POS); w.z32(2)
    w.u32(pos); w.z32(4)
    return bytes(w.b)


def _read_mhod(data: bytes, off: int):
    """-> (type, text-or-None, total_length)"""
    if data[off:off + 4] != b"mhod":
        raise CorruptDatabase(f"expected mhod at {off:#x}")
    total = _chunk_len(data, off, "mhod")
    mtype = _u32(data, off + 12)
    text = None
    if mtype in _STRING_MHODS and total >= 40:
        enc, slen = _u32(data, off + 24), _u32(data, off + 28)
        if 40 + slen <= total:
            text = _decode_mhod_string(data[off + 40: off + 40 + slen], enc)
    return mtype, text, total


# --------------------------------------------------------------------------
# existing tracks (read-only view)
# --------------------------------------------------------------------------
@dataclass
class TrackInfo:
    id: int
    dbid: int
    header_len: int
    track_nr: int
    cd_nr: int
    mediatype: int
    album_id: int
    artist_id: int
    composer_id: int
    strings: Dict[int, str] = field(default_factory=dict)
    size: int = 0              # bytes
    length_ms: int = 0
    year: int = 0
    bitrate: int = 0           # kbit/s

    @property
    def title(self): return self.strings.get(MH_TITLE, "")
    @property
    def artist(self): return self.strings.get(MH_ARTIST, "")
    @property
    def album(self): return self.strings.get(MH_ALBUM, "")
    @property
    def path(self): return self.strings.get(MH_PATH, "")


def _parse_mhit(chunk: bytes) -> TrackInfo:
    if chunk[:4] != b"mhit":
        raise CorruptDatabase("expected mhit")
    hlen = _u32(chunk, 4)
    if hlen < 0x9C or hlen > len(chunk):
        raise CorruptDatabase(f"mhit header length {hlen} is implausible")
    nmhod = _u32(chunk, 12)

    def opt32(off):
        return _u32(chunk, off) if hlen >= off + 4 else 0

    t = TrackInfo(id=_u32(chunk, 16), dbid=_u64(chunk, 0x70), header_len=hlen,
                  track_nr=_u32(chunk, 0x2C), cd_nr=_u32(chunk, 0x5C),
                  mediatype=opt32(0xD0), album_id=opt32(0x120),
                  artist_id=opt32(0x1E0), composer_id=opt32(0x1F4),
                  size=opt32(0x24), length_ms=opt32(0x28), year=opt32(0x34), bitrate=opt32(0x38))
    pos = hlen
    for _ in range(nmhod):
        mtype, text, total = _read_mhod(chunk, pos)
        if text is not None and mtype not in t.strings:
            t.strings[mtype] = text
        pos += total
    return t


# --------------------------------------------------------------------------
# new tracks
# --------------------------------------------------------------------------
@dataclass
class NewTrack:
    title: str
    ipod_path: str                 # ":iPod_Control:Music:F03:ABCD.mp3"
    kind: str                      # "mp3" | "aac" | "wav" | "aiff"
    size: int
    tracklen_ms: int
    artist: str = ""
    album: str = ""
    albumartist: str = ""
    genre: str = ""
    composer: str = ""
    comment: str = ""
    track_nr: int = 0
    tracks: int = 0
    cd_nr: int = 0
    cds: int = 0
    year: int = 0
    bitrate: int = 0               # kbps
    samplerate: int = 44100
    vbr: bool = False
    compilation: bool = False
    bpm: int = 0
    time_modified: int = 0         # unix seconds
    time_added: int = 0            # unix seconds
    dbid: int = 0                  # 0 = pick a random one
    tz_shift: Optional[int] = None  # seconds added to timestamps; None = this PC's offset

    @property
    def ext(self) -> str:
        return self.ipod_path.rsplit(".", 1)[-1] if "." in self.ipod_path else ""

    @property
    def filetype_text(self) -> str:
        return {"mp3": "MPEG audio file", "aac": "AAC audio file",
                "wav": "WAV audio file", "aiff": "AIFF audio file"}[self.kind]


def local_utc_offset(unix: Optional[int] = None) -> int:
    """Seconds this computer's clock is ahead of UTC (iTunesDB stores local time)."""
    import datetime
    try:
        ts = unix if unix else datetime.datetime.now().timestamp()
        return int(datetime.datetime.fromtimestamp(ts).astimezone().utcoffset().total_seconds())
    except (OverflowError, OSError, ValueError):
        return 0


def _mac(unix: int, shift: int = 0) -> int:
    return unix + MAC_EPOCH + shift if unix else 0


def _filetype_marker(ext: str) -> int:
    v = 0
    for i in range(4):
        v <<= 8
        v |= ord(ext[i].upper()) if i < len(ext) and ord(ext[i]) < 128 else 0x20
    return v


def _build_mhit(t: NewTrack, track_id: int, header_len: int, *, album_id: int,
                artist_id: int, composer_id: int, mediatype: int,
                db_id_0x24: int) -> bytes:
    """Port of libgpod's mk_mhit (iTunesDB 'mhit' record, 0x248-byte header),
    truncated/padded to *header_len* so it matches the tracks already in the DB."""
    mp3, aac = t.kind == "mp3", t.kind == "aac"
    shift = t.tz_shift if t.tz_shift is not None else local_utc_offset(t.time_added)
    w = _W()
    w.raw(b"mhit"); w.u32(0x248); w.u32(0); w.u32(0)           # len/total/nmhod patched
    w.u32(track_id)
    w.u32(1)                                                    # visible
    w.u32(_filetype_marker(t.ext))
    w.u8(1 if (mp3 and t.vbr) else 0)                           # type1
    w.u8(1 if mp3 else 0)                                       # type2
    w.u8(1 if t.compilation else 0)
    w.u8(0)                                                     # rating
    w.at(0x20)
    w.u32(_mac(t.time_modified, shift)); w.u32(t.size); w.u32(t.tracklen_ms)
    w.u32(t.track_nr)
    w.at(0x30)
    w.u32(t.tracks); w.u32(t.year); w.u32(t.bitrate); w.u32((t.samplerate & 0xFFFF) << 16)
    w.at(0x40)
    w.u32(0); w.u32(0); w.u32(0); w.u32(0)                      # volume start stop soundcheck
    w.at(0x50)
    w.u32(0); w.u32(0); w.u32(0); w.u32(t.cd_nr)                # plays plays2 last-played cd
    w.at(0x60)
    w.u32(t.cds); w.u32(0); w.u32(_mac(t.time_added, shift)); w.u32(0)
    w.at(0x70)
    w.u64(t.dbid)
    w.u8(0); w.u8(0); w.u16(t.bpm); w.u16(0)                    # checked rating bpm artwork_count
    w.u16(0xFFFF if (mp3 or aac) else 0)                        # unk126
    w.at(0x80)
    w.u32(0); w.u32(0); w.f32(float(t.samplerate)); w.u32(0)
    w.at(0x90)
    w.u16(0x000C if mp3 else (0x0033 if aac else 0)); w.u16(0)  # unk144, explicit
    w.u32(0); w.u32(0); w.u32(0)                                # unk148 unk152 skipcount
    w.at(0xA0)
    w.u32(0)                                                    # last skipped
    w.u8(2)                                                     # has_artwork: 2 = none
    w.u8(0); w.u8(0); w.u8(0)
    w.u64(t.dbid)                                               # dbid2
    w.at(0xB0)
    w.u8(0); w.u8(0); w.u8(1); w.u8(0)                          # lyrics movie mark_unplayed unk179
    w.u32(0); w.u32(0); w.u64(0); w.u32(0); w.u32(0); w.u32(0)
    w.at(0xD0)
    w.u32(mediatype); w.z32(3)
    w.at(0xE0)
    w.z32(4)
    w.at(0xF0)
    w.z32(4)
    w.at(0x100)
    w.u16(0); w.u16(0); w.z32(7)
    w.at(0x120)
    w.u32(album_id); w.u64(db_id_0x24); w.u32(t.size)
    w.at(0x130)
    w.u32(0); w.u64(0x808080808080); w.u32(0)
    w.at(0x140)
    w.z32(8)
    w.at(0x160)
    w.u32(0); w.u32(0); w.u32(1); w.u32(0)
    w.at(0x170)
    w.z32(28)
    w.at(0x1E0)
    w.u32(artist_id); w.z32(4)
    w.at(0x1F4)
    w.u32(composer_id); w.z32(20)
    w.at(0x248)

    head = bytes(w.b)
    if header_len <= len(head):
        head = head[:header_len]
    else:
        head = head + b"\0" * (header_len - len(head))

    # same order libgpod writes them in
    strings = [(MH_TITLE, t.title), (MH_ARTIST, t.artist), (MH_ALBUM, t.album),
               (MH_FILETYPE, t.filetype_text), (MH_COMMENT, t.comment),
               (MH_PATH, t.ipod_path), (MH_GENRE, t.genre),
               (MH_COMPOSER, t.composer), (MH_ALBUMARTIST, t.albumartist)]
    mhods = [_mk_string_mhod(k, v) for k, v in strings if v]
    out = bytearray(head) + b"".join(mhods)
    _put32(out, 4, header_len)
    _put32(out, 8, len(out))
    _put32(out, 12, len(mhods))
    return bytes(out)


# --------------------------------------------------------------------------
# master playlist: members + sorted index mhods (52 / 53)
# --------------------------------------------------------------------------
def _jump_letter(s: str) -> int:
    """First alphanumeric char upper-cased (UTF-16 unit); '0' for digits/none."""
    for ch in s:
        if ch.isalnum():
            if ch.isalpha():
                up = ch.upper()
                return struct.unpack("<H", up.encode("utf-16-le")[:2])[0] if len(up) == 1 else ord(ch) & 0xFFFF
            return 0x30
    return 0x30


def _sort_artist(strings: Dict[int, str]) -> Optional[str]:
    if strings.get(MH_SORT_ARTIST):
        return strings[MH_SORT_ARTIST]
    artist = strings.get(MH_ARTIST, "")
    if not artist:
        return None
    if artist[:4].lower() == "the ":
        return f"{artist[4:]}, The" + "\x01" * 5
    return None


def _first(strings: Dict[int, str], sort_type: int, plain_type: int):
    s = strings.get(sort_type)
    if s:
        return s
    return strings.get(plain_type, "")


@dataclass
class _Key:
    index: int
    title: str; album: str; artist: str; genre: str; composer: str
    l_title: int; l_album: int; l_artist: int; l_genre: int; l_composer: int
    cd_nr: int; track_nr: int


def _make_keys(members: List[TrackInfo], collate) -> List[_Key]:
    keys = []
    for i, tr in enumerate(members):
        s = tr.strings
        title = _first(s, MH_SORT_TITLE, MH_TITLE)
        album = _first(s, MH_SORT_ALBUM, MH_ALBUM)
        artist = _sort_artist(s) or s.get(MH_ARTIST, "")
        genre = s.get(MH_GENRE, "")
        composer = _first(s, MH_SORT_COMPOSER, MH_COMPOSER)
        keys.append(_Key(i, collate(title), collate(album), collate(artist),
                         collate(genre), collate(composer),
                         _jump_letter(title) if title else 0x30,
                         _jump_letter(album) if album else 0x30,
                         _jump_letter(artist) if artist else 0x30,
                         _jump_letter(genre) if genre else 0x30,
                         _jump_letter(composer) if composer else 0x30,
                         tr.cd_nr, tr.track_nr))
    return keys


def _cmp(a, b):
    return (a > b) - (a < b)


def _sorter(sort_type: int):
    def chain(*pairs):
        for x, y in pairs:
            r = _cmp(x, y)
            if r:
                return r
        return 0

    def title(a, b): return chain((a.title, b.title))
    def album(a, b): return chain((a.album, b.album), (a.cd_nr, b.cd_nr), (a.track_nr, b.track_nr), (a.title, b.title))
    def artist(a, b): return chain((a.artist, b.artist), (a.album, b.album), (a.cd_nr, b.cd_nr), (a.track_nr, b.track_nr), (a.title, b.title))
    def genre(a, b): return chain((a.genre, b.genre), (a.artist, b.artist), (a.album, b.album), (a.cd_nr, b.cd_nr), (a.track_nr, b.track_nr), (a.title, b.title))
    def composer(a, b): return chain((a.composer, b.composer), (a.album, b.album), (a.cd_nr, b.cd_nr), (a.track_nr, b.track_nr), (a.title, b.title))
    return {_SORT_TITLE: title, _SORT_ALBUM: album, _SORT_ARTIST: artist,
            _SORT_GENRE: genre, _SORT_COMPOSER: composer}[sort_type]


def _letter_of(k: _Key, sort_type: int) -> int:
    return {_SORT_TITLE: k.l_title, _SORT_ALBUM: k.l_album, _SORT_ARTIST: k.l_artist,
            _SORT_GENRE: k.l_genre, _SORT_COMPOSER: k.l_composer}[sort_type]


def _build_index_mhods(members: List[TrackInfo], collate) -> List[bytes]:
    """The ten mhods (52,53 x five sort orders) libgpod puts in the master playlist."""
    keys = _make_keys(members, collate)
    n = len(keys)
    out = []
    for sort_type in _INDEX_ORDER:
        # libgpod prepends while building its list, then runs a stable sort
        ordered = sorted(reversed(keys), key=functools.cmp_to_key(_sorter(sort_type)))
        w = _W()
        w.raw(b"mhod"); w.u32(24); w.u32(4 * n + 72); w.u32(MH_INDEX); w.z32(2)
        w.u32(sort_type); w.u32(n); w.z32(10)
        entries, last, start = [], None, 0
        for pos, k in enumerate(ordered):
            w.u32(k.index)
            letter = _letter_of(k, sort_type)
            if letter != last:
                entries.append([letter, pos, 0])
                last = letter
            entries[-1][2] += 1
        out.append(bytes(w.b))
        j = _W()
        j.raw(b"mhod"); j.u32(24); j.u32(12 * len(entries) + 40); j.u32(MH_JUMPTABLE); j.z32(2)
        j.u32(sort_type); j.u32(len(entries)); j.z32(2)
        for letter, st, cnt in entries:
            j.u16(letter); j.u16(0); j.u32(st); j.u32(cnt)
        out.append(bytes(j.b))
    return out


def _mk_mhip(track_id: int, position: int, separate_mhod: bool) -> bytes:
    pos_mhod = _mk_position_mhod(position)
    w = _W()
    w.raw(b"mhip"); w.u32(76)
    w.u32(76 if separate_mhod else 76 + len(pos_mhod))
    w.u32(1); w.u32(0); w.u32(0); w.u32(track_id); w.u32(0); w.u32(0); w.z32(10)
    return bytes(w.b) + pos_mhod


# --------------------------------------------------------------------------
# playlists (mhyp) - reading and rebuilding
# --------------------------------------------------------------------------
# libgpod writes every playlist with a 648-byte "playlist preferences" mhod (type 100)
# right behind the title.  Normally we copy the one from the master playlist; this is
# libgpod's default (zlib+base64), used only if the master has none.
_DEFAULT_PLAYLIST_PREFS = zlib.decompress(base64.b64decode(
    "eNrLzchPkWBgYOhgYmBIYcANWhgYGViBNCcQMwMxI4MQijwTwwkUPi+DDQqfhaEWhc+Mxu"
    "dAs10cyGdE4oswBKDwRYH6GRlGwXABAFjMB0w="))
_MHYP_HEADER_LEN = 108          # libgpod's playlist header size
_MHYP_MIN_HEADER = 0x2C         # type, timestamp, id, string count, podcast flag
_MHOD_SPL_PREF, _MHOD_SPL_RULES = 50, 51


@dataclass
class PlaylistInfo:
    id: int                      # unsigned 64-bit playlist id
    name: str
    is_master: bool
    is_smart: bool               # has smart-playlist rules (mhod 50/51): members are rule-driven
    is_podcasts: bool            # podcast flag in the header (best effort)
    track_ids: List[int] = field(default_factory=list)


def _is_master_item(item: bytes) -> bool:
    return item[:4] == b"mhyp" and len(item) > 20 and item[20] == 1


def _pid_of(item: bytes) -> int:
    return _u64(item, 28) if _u32(item, 4) >= 36 and len(item) >= 36 else 0


def _split_playlist(item: bytes):
    """Take an mhyp apart -> (header bytes, [header-level mhod chunks],
    [member units: an mhip plus its position mhod], separate?).

    *separate* tells whether the position mhod of a member is its own chunk behind the
    mhip (True) or counted inside the mhip's total length (False, what libgpod writes)."""
    if item[:4] != b"mhyp":
        raise CorruptDatabase("expected a playlist (mhyp)")
    hlen, nmhod, nmhip = _u32(item, 4), _u32(item, 12), _u32(item, 16)
    if hlen < _MHYP_MIN_HEADER or hlen > len(item):
        raise CorruptDatabase(f"playlist header length {hlen} is implausible")
    pos, mhods = hlen, []
    for _ in range(nmhod):
        if item[pos:pos + 4] != b"mhod":
            raise CorruptDatabase(f"expected mhod in playlist at {pos:#x}")
        total = _chunk_len(item, pos, "playlist mhod")
        mhods.append(item[pos:pos + total])
        pos += total
    units: List[bytes] = []
    separate = False
    while pos < len(item):
        tag, total = item[pos:pos + 4], _chunk_len(item, pos, "playlist item")
        chunk = item[pos:pos + total]
        if tag == b"mhip":
            if _u32(chunk, 4) < 28:
                raise CorruptDatabase("playlist member header is too short")
            if not units:
                separate = total == _u32(chunk, 4)
            units.append(chunk)
        elif tag == b"mhod" and units and separate:
            units[-1] += chunk
        else:
            raise CorruptDatabase(f"unexpected {tag!r} inside a playlist")
        pos += total
    if len(units) != nmhip:
        raise CorruptDatabase(f"playlist says {nmhip} items but holds {len(units)}")
    return item[:hlen], mhods, units, separate


def _unit_track_id(unit: bytes) -> int:
    return _u32(unit, 24)


def _unit_is_group(unit: bytes) -> bool:
    return _u32(unit, 16) == 0x100         # podcast group header, not a song


def _set_unit_position(unit: bytes, pos: int) -> bytes:
    """Return *unit* with its position mhod (type 100) set to *pos* (unchanged if equal)."""
    off = _u32(unit, 4)                   # the position mhod follows the 76-byte mhip header
    if off + 28 <= len(unit) and unit[off:off + 4] == b"mhod" and _u32(unit, off + 12) == MH_PLAYLIST_POS:
        if _u32(unit, off + 24) != pos:
            b = bytearray(unit)
            _put32(b, off + 24, pos)
            return bytes(b)
    return unit


def _assemble_playlist(head: bytes, mhods: List[bytes], units: List[bytes]) -> bytes:
    h = bytearray(head)
    _put32(h, 12, len(mhods))
    _put32(h, 16, len(units))
    out = bytes(h) + b"".join(mhods) + b"".join(units)
    return out[:8] + _p32(len(out)) + out[12:]


def _playlist_info(item: bytes) -> PlaylistInfo:
    head, mhods, units, _sep = _split_playlist(item)
    name, smart = "", False
    for m in mhods:
        mtype, text, _total = _read_mhod(m, 0)
        if mtype == MH_TITLE and text is not None and not name:
            name = text
        elif mtype in (_MHOD_SPL_PREF, _MHOD_SPL_RULES):
            smart = True
    return PlaylistInfo(id=_pid_of(item), name=name, is_master=_is_master_item(item),
                        is_smart=smart,
                        is_podcasts=len(head) >= 44 and _u16(head, 42) != 0,
                        track_ids=[_unit_track_id(u) for u in units if not _unit_is_group(u)])


def _rebuild_playlist_members(item: bytes, ids: List[int], default_separate: bool) -> bytes:
    """*item* with exactly the members *ids*, in that order.  Existing member chunks are
    kept (only their position changes); new members are built from scratch."""
    head, mhods, units, separate = _split_playlist(item)
    if not units:
        separate = default_separate
    pool: Dict[int, List[bytes]] = {}
    for u in units:
        pool.setdefault(_unit_track_id(u), []).append(u)
    out = []
    for pos, tid in enumerate(ids):
        same = pool.get(tid)
        unit = same.pop(0) if same else _mk_mhip(tid, pos, separate)
        out.append(_set_unit_position(unit, pos))
    h = bytearray(head)
    if len(h) >= 48:
        _put32(h, 44, 1)                  # sort order: "manual" - the stored order is the play order
    return _assemble_playlist(bytes(h), mhods, out)


def _rename_playlist_item(item: bytes, name: str) -> bytes:
    head, mhods, units, _sep = _split_playlist(item)
    new_title = _mk_string_mhod(MH_TITLE, name)
    for i, m in enumerate(mhods):
        if _u32(m, 12) == MH_TITLE:
            mhods[i] = new_title
            break
    else:
        mhods.insert(0, new_title)
    return _assemble_playlist(head, mhods, units)


def _new_playlist_item(pid: int, name: str, mac_ts: int, ids: List[int], *, header_len: int,
                       prefs: Optional[bytes], separate: bool) -> bytes:
    """A user playlist exactly as libgpod writes one (header cut/padded to *header_len*)."""
    w = _W()
    w.raw(b"mhyp"); w.u32(_MHYP_HEADER_LEN); w.u32(0)          # total patched below
    w.u32(0); w.u32(0)                                          # mhod / mhip counts (patched)
    w.u32(0)                                                    # type 0 = normal, flags 0
    w.u32(mac_ts); w.u64(pid)
    w.u32(0)
    w.u16(1); w.u16(0)                                          # one string mhod; not podcasts
    w.u32(1)                                                    # sort order: manual
    w.z32(15)
    w.at(_MHYP_HEADER_LEN)
    head = bytes(w.b)
    if header_len < _MHYP_HEADER_LEN:
        head = head[:max(header_len, _MHYP_MIN_HEADER)]
    elif header_len > _MHYP_HEADER_LEN:
        head = head + b"\0" * (header_len - _MHYP_HEADER_LEN)
    head = head[:4] + _p32(len(head)) + head[8:]
    mhods = [_mk_string_mhod(MH_TITLE, name)]
    if prefs:
        mhods.append(prefs)
    units = [_mk_mhip(tid, i, separate) for i, tid in enumerate(ids)]
    return _assemble_playlist(head, mhods, units)


def _extend_master_playlist(mhyp: bytes, new_ids: List[int],
                            by_id: Dict[int, TrackInfo], *, add_index: bool,
                            collate) -> bytes:
    """Return *mhyp* with *new_ids* appended as members (and index mhods rebuilt)."""
    hlen, mhodnum, mhipnum = _u32(mhyp, 4), _u32(mhyp, 12), _u32(mhyp, 16)
    pos = hlen
    mhods: List[tuple] = []
    for _ in range(mhodnum):
        mtype, _text, total = _read_mhod(mhyp, pos)
        mhods.append((mtype, mhyp[pos:pos + total]))
        pos += total
    rest = mhyp[pos:]

    # walk the existing members
    ids: List[int] = []
    separate = False
    p = 0
    while p < len(rest):
        tag = rest[p:p + 4]
        total = _chunk_len(rest, p, "playlist item")
        if tag == b"mhip":
            ids.append(_u32(rest, p + 24))
            if len(ids) == 1:
                separate = total == _u32(rest, p + 4)
        elif tag != b"mhod":
            raise CorruptDatabase(f"unexpected {tag!r} inside master playlist")
        p += total
    if len(ids) != mhipnum:
        raise CorruptDatabase(f"master playlist says {mhipnum} items but holds {len(ids)}")

    keep = [chunk for mtype, chunk in mhods if mtype not in (MH_INDEX, MH_JUMPTABLE)]
    had_index = len(keep) != len(mhods)
    all_ids = ids + new_ids
    new_mhips = b"".join(_mk_mhip(tid, len(ids) + i, separate) for i, tid in enumerate(new_ids))
    index = []
    if had_index or add_index:
        members = [by_id.get(tid) or TrackInfo(tid, 0, 0, 0, 0, 0, 0, 0, 0) for tid in all_ids]
        index = _build_index_mhods(members, collate)

    body = b"".join(keep) + b"".join(index) + rest + new_mhips
    head = bytearray(mhyp[:hlen])
    _put32(head, 12, len(keep) + len(index))
    _put32(head, 16, len(all_ids))
    out = bytes(head) + body
    return out[:8] + _p32(len(out)) + out[12:]


# --------------------------------------------------------------------------
# albums / artists sections (only present on newer databases)
# --------------------------------------------------------------------------
def _mk_mhia(album_id: int, sql_id: int, album: str, artist: str) -> bytes:
    mhods = []
    if album:
        mhods.append(_mk_string_mhod(MH_ALBUM_ALBUM, album))
    if artist:
        mhods.append(_mk_string_mhod(MH_ALBUM_ARTIST, artist))
    w = _W()
    w.raw(b"mhia"); w.u32(88)
    w.u32(88 + sum(map(len, mhods))); w.u32(len(mhods))
    w.u32(album_id); w.u64(sql_id); w.u32(2); w.z32(14)
    return bytes(w.b) + b"".join(mhods)


def _mk_mhii(artist_id: int, sql_id: int, artist: str) -> bytes:
    mhods = [_mk_string_mhod(MH_ARTIST_NAME, artist)] if artist else []
    w = _W()
    w.raw(b"mhii"); w.u32(80)
    w.u32(80 + sum(map(len, mhods))); w.u32(len(mhods))
    w.u32(artist_id); w.u64(sql_id); w.u32(2); w.z32(12)
    return bytes(w.b) + b"".join(mhods)


# --------------------------------------------------------------------------
# the database
# --------------------------------------------------------------------------
class _Section:
    def __init__(self, stype: int, raw: bytes, mhsd_hdr=None, list_hdr=None, items=None):
        self.type = stype
        self.raw = raw                 # original bytes (emitted verbatim if untouched)
        self.mhsd_hdr = mhsd_hdr
        self.list_hdr = list_hdr
        self.items: Optional[List[bytes]] = items
        self.dirty = False

    @property
    def structured(self) -> bool:
        return self.items is not None

    def emit(self) -> bytes:
        if not self.dirty:
            return self.raw
        body = b"".join(self.items)
        lh = bytearray(self.list_hdr)
        _put32(lh, 8, len(self.items))
        mh = bytearray(self.mhsd_hdr)
        _put32(mh, 8, len(mh) + len(lh) + len(body))
        return bytes(mh) + bytes(lh) + body


class ITunesDB:
    def __init__(self, data: bytes):
        self._dup_ids: Optional[Dict[tuple, int]] = None
        self._pl_cache: Optional[List[PlaylistInfo]] = None
        self._parse(bytes(data))

    @classmethod
    def from_file(cls, path: str) -> "ITunesDB":
        with open(path, "rb") as f:
            return cls(f.read())

    # ---- parsing ----------------------------------------------------------
    def _parse(self, data: bytes):
        if data[:4] != b"mhbd":
            raise UnsupportedDatabase("not a little-endian iTunesDB (missing 'mhbd' header)")
        if len(data) < 0x18:
            raise CorruptDatabase("file is too short")
        hlen, total = _u32(data, 4), _u32(data, 8)
        if hlen < 0x20 or hlen > len(data) or total > len(data) or total < hlen:
            raise CorruptDatabase("bad iTunesDB header")
        self.version = _u32(data, 0x10)
        self._check_signature(data, hlen)
        self._mhbd_hdr = data[:hlen]
        self._tail = data[total:]
        self.db_id_0x24 = _u64(data, 0x24) if hlen >= 0x2C else 0
        nsec = _u32(data, 0x14)

        self._sections: List[_Section] = []
        off = hlen
        for _ in range(nsec):
            if data[off:off + 4] != b"mhsd":
                raise CorruptDatabase(f"expected mhsd at {off:#x}")
            slen = _chunk_len(data, off, "mhsd")
            self._sections.append(self._parse_section(data, off, slen))
            off += slen
        if off != total:
            raise CorruptDatabase("sections do not add up to the database size")

        sec1 = self._section(1)
        if sec1 is None or not sec1.structured:
            raise CorruptDatabase("database has no track list")
        self.tracks: List[TrackInfo] = [_parse_mhit(c) for c in sec1.items]
        if self._section(2) is None or not self._section(2).structured:
            raise CorruptDatabase("database has no playlist list")

    @staticmethod
    def _check_signature(data: bytes, hlen: int):
        scheme = _u16(data, 0x30) if hlen >= 0x32 else 0
        scheme2 = _u16(data, 0x70) if hlen >= 0x72 else 0
        hash58 = any(data[0x58:0x6C]) if hlen >= 0x6C else False
        if scheme or scheme2 or hash58:
            raise UnsupportedDatabase(
                "this iPod's database is cryptographically signed (nano 3rd gen or newer, "
                "classic, touch). Only unsigned click-wheel databases can be edited safely.")

    @staticmethod
    def _parse_section(data: bytes, off: int, slen: int) -> _Section:
        raw = data[off:off + slen]
        stype = _u32(data, off + 12)
        if stype not in _LISTS:
            return _Section(stype, raw)
        list_tag, item_tag = _LISTS[stype]
        shlen = _u32(data, off + 4)
        lo = off + shlen
        if lo + 12 > off + slen or data[lo:lo + 4] != list_tag:
            return _Section(stype, raw)
        lhlen, count = _u32(data, lo + 4), _u32(data, lo + 8)
        p, end, items = lo + lhlen, off + slen, []
        try:
            for _ in range(count):
                if data[p:p + 4] != item_tag:
                    return _Section(stype, raw)
                n = _chunk_len(data, p, "list item")
                items.append(data[p:p + n])
                p += n
        except CorruptDatabase:
            return _Section(stype, raw)
        if p != end:
            return _Section(stype, raw)
        return _Section(stype, raw, data[off:off + shlen], data[lo:lo + lhlen], items)

    def _section(self, stype: int) -> Optional[_Section]:
        for s in self._sections:
            if s.type == stype:
                return s
        return None

    # ---- queries ----------------------------------------------------------
    def __len__(self):
        return len(self.tracks)

    @staticmethod
    def _dup_key(title: str, artist: str, album: str):
        return (title.strip().lower(), artist.strip().lower(), album.strip().lower())

    def has_duplicate(self, title: str, artist: str, album: str) -> bool:
        return self.find_duplicate(title, artist, album) is not None

    def find_duplicate(self, title: str, artist: str, album: str) -> Optional[int]:
        """Track id of a song with the same title + artist + album, or None."""
        if self._dup_ids is None:
            ids: Dict[tuple, int] = {}
            for t in self.tracks:
                ids.setdefault(self._dup_key(t.title, t.artist, t.album), t.id)
            self._dup_ids = ids
        return self._dup_ids.get(self._dup_key(title, artist, album))

    def _header_len_for_new_tracks(self) -> int:
        if self.tracks:
            counts = Counter(t.header_len for t in self.tracks).most_common()
            top = counts[0][1]
            return max(h for h, c in counts if c == top)
        if self._section(4) is not None or self._section(8) is not None:
            return 0x248
        return 0xF4 if self.version >= 0x0C else 0x9C

    # ---- editing ----------------------------------------------------------
    def add_tracks(self, new: List[NewTrack], collate: Callable[[str], str] = default_collate) -> List[int]:
        """Append *new* tracks.  Returns the iPod track ids assigned."""
        if not new:
            return []
        hdr_len = self._header_len_for_new_tracks()
        sec1 = self._section(1)
        sec2 = self._section(2)
        next_id = max([t.id for t in self.tracks], default=FIRST_IPOD_ID - 1) + 1
        used_dbids = {t.dbid for t in self.tracks}
        media = 1 if any(t.mediatype == 1 for t in self.tracks) else 0
        rng = random.SystemRandom()

        # id maps for the albums / artists / composers
        albums: Dict[tuple, int] = {}
        artists: Dict[str, int] = {}
        composers: Dict[str, int] = {}
        for t in self.tracks:
            s = t.strings
            if t.album_id and s.get(MH_ALBUM):
                albums.setdefault((s[MH_ALBUM], s.get(MH_ALBUMARTIST) or s.get(MH_ARTIST, "")), t.album_id)
            if t.artist_id and s.get(MH_ARTIST):
                artists.setdefault(s[MH_ARTIST], t.artist_id)
            if t.composer_id and s.get(MH_COMPOSER):
                composers.setdefault(s[MH_COMPOSER], t.composer_id)
        sec4, sec8 = self._section(4), self._section(8)
        if sec4 is not None and sec4.structured:
            for item in sec4.items:
                strs, aid = self._item_strings(item), _u32(item, 16)
                albums.setdefault((strs.get(MH_ALBUM_ALBUM, ""), strs.get(MH_ALBUM_ARTIST, "")), aid)
        if sec8 is not None and sec8.structured:
            for item in sec8.items:
                strs, aid = self._item_strings(item), _u32(item, 16)
                artists.setdefault(strs.get(MH_ARTIST_NAME, ""), aid)
        next_album = max(albums.values(), default=0) + 1
        next_artist = max(artists.values(), default=0) + 1
        next_composer = max(composers.values(), default=0) + 1

        new_mhits, new_infos, new_ids = [], [], []
        new_albums, new_artists = [], []
        for t in new:
            if not t.dbid:
                t.dbid = rng.getrandbits(64)
                while t.dbid in used_dbids or t.dbid == 0:
                    t.dbid = rng.getrandbits(64)
            used_dbids.add(t.dbid)

            album_id = artist_id = composer_id = 0
            if t.album:
                akey = (t.album, t.albumartist or t.artist)
                if akey not in albums:
                    albums[akey] = next_album
                    new_albums.append(_mk_mhia(next_album, rng.getrandbits(64), t.album, t.albumartist or t.artist))
                    next_album += 1
                album_id = albums[akey]
            if t.artist:
                if t.artist not in artists:
                    artists[t.artist] = next_artist
                    new_artists.append(_mk_mhii(next_artist, rng.getrandbits(64), t.artist))
                    next_artist += 1
                artist_id = artists[t.artist]
            if t.composer:
                if t.composer not in composers:
                    composers[t.composer] = next_composer
                    next_composer += 1
                composer_id = composers[t.composer]

            mhit = _build_mhit(t, next_id, hdr_len, album_id=album_id, artist_id=artist_id,
                               composer_id=composer_id, mediatype=media,
                               db_id_0x24=self.db_id_0x24)
            new_mhits.append(mhit)
            new_infos.append(_parse_mhit(mhit))
            new_ids.append(next_id)
            next_id += 1

        # master playlist(s) first: they need the *old* member list
        had_tracks = bool(self.tracks)
        by_id = {t.id: t for t in self.tracks + new_infos}
        updated = []
        for stype in (2, 3):
            sec = self._section(stype)
            if sec is None or not sec.structured:
                continue
            items, found = [], False
            for item in sec.items:
                if item[:4] == b"mhyp" and item[20] == 1 and not found:
                    found = True
                    item = _extend_master_playlist(item, new_ids, by_id,
                                                   add_index=not had_tracks, collate=collate)
                items.append(item)
            if stype == 2 and not found:
                raise CorruptDatabase("no master playlist in the database")
            updated.append((sec, items))
        for sec, items in updated:
            sec.items, sec.dirty = items, True

        sec1.items = sec1.items + new_mhits
        sec1.dirty = True
        if new_albums and sec4 is not None and sec4.structured:
            sec4.items, sec4.dirty = sec4.items + new_albums, True
        if new_artists and sec8 is not None and sec8.structured:
            sec8.items, sec8.dirty = sec8.items + new_artists, True

        self.tracks = self.tracks + new_infos
        self._dup_ids = None
        self._pl_cache = None
        return new_ids

    # ---- playlists --------------------------------------------------------
    def _pl_sections(self) -> List[_Section]:
        """The sections that hold playlists and that we can edit (2, then the legacy copy 3)."""
        return [s for s in (self._section(2), self._section(3)) if s is not None and s.structured]

    @property
    def playlists(self) -> List[PlaylistInfo]:
        """Every playlist, in iPod menu order (the master playlist first)."""
        if self._pl_cache is None:
            out: List[PlaylistInfo] = []
            seen = set()
            for sec in self._pl_sections():          # section 2 first; 3 only adds what 2 lacks
                for item in sec.items:
                    if item[:4] != b"mhyp":
                        continue
                    info = _playlist_info(item)
                    if info.id not in seen:
                        seen.add(info.id)
                        out.append(info)
            self._pl_cache = out
        return list(self._pl_cache)

    def playlist(self, pid: int) -> PlaylistInfo:
        for p in self.playlists:
            if p.id == pid:
                return p
        raise KeyError(pid)

    def _edit_playlist(self, pid: int, fn) -> None:
        """Apply fn(item) -> new bytes (or None to delete) to *pid* in every playlist section.
        All-or-nothing: nothing is changed if *fn* raises."""
        pending, found = [], False
        for sec in self._pl_sections():
            items, changed = [], False
            for item in sec.items:
                if item[:4] == b"mhyp" and _pid_of(item) == pid:
                    found = changed = True
                    new = fn(item)
                    if new is not None:
                        items.append(new)
                else:
                    items.append(item)
            if changed:
                pending.append((sec, items))
        if not found:
            raise KeyError(pid)
        for sec, items in pending:
            sec.items, sec.dirty = items, True
        self._pl_cache = None

    def _master_item(self) -> Optional[bytes]:
        for sec in self._pl_sections():
            for item in sec.items:
                if _is_master_item(item):
                    return item
        return None

    def _check_known(self, ids: List[int], already: Iterable[int] = ()) -> None:
        known = {t.id for t in self.tracks} | set(already)
        bad = [i for i in ids if i not in known]
        if bad:
            raise ValueError("unknown track id(s): " + ", ".join(map(str, bad[:5])))

    def _mhips_are_separate(self) -> bool:
        """Does this database store member position mhods as separate chunks?"""
        item = self._master_item()
        if item is not None:
            try:
                return _split_playlist(item)[3]
            except CorruptDatabase:
                pass
        return False

    def _editable_members(self, pid: int) -> PlaylistInfo:
        info = self.playlist(pid)
        if info.is_master:
            raise ValueError("the master playlist lists every song on the iPod (it follows add_tracks)")
        if info.is_smart:
            raise ValueError("smart playlists are filled by rules, their songs can't be set by hand")
        if info.is_podcasts:
            raise ValueError("podcast playlists can't be edited")
        return info

    def create_playlist(self, name: str, track_ids=(), *, timestamp: Optional[int] = None) -> int:
        """Add a new playlist (after the existing ones) and return its id."""
        name = (name or "").strip()
        if not name:
            raise ValueError("a playlist needs a name")
        ids = [int(i) for i in track_ids]
        self._check_known(ids)
        master = self._master_item()
        if master is None:
            raise CorruptDatabase("no master playlist in the database")
        _head, mhods, _units, separate = _split_playlist(master)
        prefs = next((m for m in mhods if _u32(m, 12) == MH_PLAYLIST_PREFS), _DEFAULT_PLAYLIST_PREFS)
        rng = random.SystemRandom()
        used = {_pid_of(i) for s in self._pl_sections() for i in s.items if i[:4] == b"mhyp"}
        sec5 = self._section(5)
        if sec5 is not None and sec5.structured:
            used |= {_pid_of(i) for i in sec5.items if i[:4] == b"mhyp"}
        pid = rng.getrandbits(64)
        while pid == 0 or pid in used:
            pid = rng.getrandbits(64)
        unix = int(time.time()) if timestamp is None else int(timestamp)
        item = _new_playlist_item(pid, name, _mac(unix, local_utc_offset(unix)), ids,
                                  header_len=_u32(master, 4), prefs=prefs, separate=separate)
        for sec in self._pl_sections():
            sec.items, sec.dirty = sec.items + [item], True
        self._pl_cache = None
        return pid

    def rename_playlist(self, pid: int, name: str) -> None:
        name = (name or "").strip()
        if not name:
            raise ValueError("a playlist needs a name")
        if self.playlist(pid).is_master:
            raise ValueError("the master playlist can't be renamed")
        self._edit_playlist(pid, lambda item: _rename_playlist_item(item, name))

    def delete_playlist(self, pid: int) -> None:
        if self.playlist(pid).is_master:
            raise ValueError("the master playlist can't be deleted")
        self._edit_playlist(pid, lambda item: None)

    def set_playlist_tracks(self, pid: int, track_ids) -> None:
        """Replace what is in a playlist (add, remove and re-order in one go)."""
        info = self._editable_members(pid)
        ids = [int(i) for i in track_ids]
        self._check_known(ids, info.track_ids)
        sep = self._mhips_are_separate()
        self._edit_playlist(pid, lambda item: _rebuild_playlist_members(item, ids, sep))

    def add_to_playlist(self, pid: int, track_ids, *, allow_duplicates: bool = False) -> int:
        """Append songs to a playlist; returns how many were added."""
        info = self._editable_members(pid)
        have = set(info.track_ids)
        new: List[int] = []
        for tid in (int(i) for i in track_ids):
            if not allow_duplicates and tid in have:
                continue
            have.add(tid)
            new.append(tid)
        if new:
            self._check_known(new)
            self.set_playlist_tracks(pid, info.track_ids + new)
        return len(new)

    def move_playlist(self, pid: int, index: int) -> None:
        """Put playlist *pid* at *index* among the user playlists (0 = first one shown;
        out-of-range values are clamped).  The master playlist always keeps its place."""
        if self.playlist(pid).is_master:
            raise ValueError("the master playlist can't be moved")
        secs = [s for s in self._pl_sections()
                if any(i[:4] == b"mhyp" and _pid_of(i) == pid for i in s.items)]
        order: List[int] = []
        results = []
        for n, sec in enumerate(secs):
            items = list(sec.items)
            slots = [i for i, it in enumerate(items) if not _is_master_item(it)]
            user = [items[i] for i in slots]
            if n == 0:                                   # the first section decides the order
                k = next(j for j, it in enumerate(user) if _pid_of(it) == pid)
                moved = user.pop(k)
                user.insert(max(0, min(int(index), len(user))), moved)
                order = [_pid_of(it) for it in user]
            else:                                        # the others follow it
                rank = {p: r for r, p in enumerate(order)}
                user.sort(key=lambda it: rank.get(_pid_of(it), len(rank)))
            for i, it in zip(slots, user):
                items[i] = it
            results.append((sec, items))
        for sec, items in results:
            sec.items, sec.dirty = items, True
        self._pl_cache = None

    # ---- output -----------------------------------------------------------
    def to_bytes(self) -> bytes:
        body = b"".join(s.emit() for s in self._sections)
        head = bytearray(self._mhbd_hdr)
        _put32(head, 8, len(head) + len(body))
        return bytes(head) + body + self._tail

    @staticmethod
    def _item_strings(item: bytes) -> Dict[int, str]:
        hlen, n = _u32(item, 4), _u32(item, 12)
        out, pos = {}, hlen
        for _ in range(n):
            mtype, text, total = _read_mhod(item, pos)
            if text is not None:
                out.setdefault(mtype, text)
            pos += total
        return out
