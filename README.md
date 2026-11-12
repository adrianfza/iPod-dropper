# iPod Dropper

Drag songs onto a window and they end up on your iPod - no iTunes, no Rockbox, stock firmware.

The iPod only plays songs that are listed in its own database (`iPod_Control\iTunes\iTunesDB`),
so just copying files does nothing. This program copies the songs **and** adds them to that
database, the same way iTunes would.

**Made for:** click-wheel iPods whose database is not signed - the iPod 4th generation (2004),
iPod Photo/Color, Mini, 5th gen. It **refuses** to touch iPod nano 3rd gen+, classic and touch
(their databases are cryptographically signed and cannot be edited safely this way).

## Run it

1. Install Python 3.10 or newer from python.org (tick "Add python.exe to PATH").
2. In this folder: `pip install -r requirements.txt`
3. `python app.py`

Or double-click `build_exe.bat` once to get `dist\iPodDropper.exe`.

MP3, M4A (AAC) and WAV go onto the iPod untouched. FLAC, OGG, Opus, WMA etc. are converted
to MP3 automatically **if `ffmpeg` is available** (`winget install ffmpeg`, or put `ffmpeg.exe`
next to the program).

## First time - do this carefully

1. Connect the iPod. It must show up as a **drive in File Explorer** (see below if it doesn't).
2. Start the program. Wait for the green dot: *iPod ready*.
3. Drop **one or two songs** first.
4. When it says *Done*, **eject the iPod from Windows** (tray icon > Safely Remove) and unplug it.
5. Check the songs are on the iPod and play. Then drop the rest.

## If the iPod doesn't show up as a drive

* It has to be formatted for Windows (FAT32). A Mac-formatted iPod (HFS+) is invisible to Windows -
  restore it once with iTunes for Windows, which re-formats it.
* In iTunes tick *Enable disk use* for the iPod, or put it in disk mode by hand: reset it
  (hold Menu + Select ~8 s), and as soon as the Apple logo appears hold Select + Play until
  "Disk Mode" is shown.
* Don't leave iTunes open with automatic sync on while using this program - iTunes would
  replace what you added with its own library. Choose *Manually manage music* in iTunes.

## "I/O device error" / WinError 1117

That is Windows saying the iPod's disk stopped answering in the middle of a copy. It is a
problem with the connection or the iPod, not with your songs. The program stops after two
songs in a row fail this way, puts everything back, and leaves your iPod exactly as it was.

1. Unplug the iPod and plug it straight into the laptop (no hub, another USB port, another cable).
2. Charge the iPod. A low battery makes the old hard disk drop out.
3. Test without this program: copy any song by hand onto the iPod drive in File Explorer.
   If that also fails, it is the cable, port or iPod - not this program.
4. Run the built-in test - it changes nothing on the iPod and tells you whether the song file,
   the connection or the iPod's disk is the problem:
   `python ipod_sync.py check "C:\path\to\the\song\that\failed.mp3"`
5. Check the disk: right-click the iPod drive > Properties > Tools > Check
   (or `chkdsk E: /f` in a Command Prompt, using your drive letter).
6. The details of every crash are saved in `%LOCALAPPDATA%\iPodDropper\ipoddropper.log`.

## Safety net

* Songs are copied first; the database is replaced last, in one atomic step.
* Each song is flushed to the iPod's disk before it is listed, so a failing disk is noticed before
  the database is touched (one automatic retry per song).
* If anything fails before that, the songs it copied are deleted again and the iPod is unchanged.
* Before the first change it saves your original database as
  `iPod_Control\iTunes\iTunesDB.original-before-ipoddropper`, and it keeps the last 3 backups as
  `iTunesDB.ipoddropper-backup-<date>`. To undo everything, copy the original back over `iTunesDB`.
* It reads the database back and checks it before saving, and refuses to touch anything it doesn't
  recognise.

## What it does not do (yet)

Remove or rename songs, playlists, album artwork, ratings/play counts sync. Songs already on the
iPod are skipped if title + artist + album match.

## For developers

* `ipoddb.py` - the iTunesDB editor (pure Python, no dependencies). Layout ported from libgpod.
* `ipod_sync.py` - iPod detection, tags (mutagen), ffmpeg conversion, safe copy; also a CLI:
  `python ipod_sync.py add --ipod E:\ "C:\Music\Album"`
* `app.py` - the window.
* `tests/` - 30+ tests that use **libgpod** as the reference implementation (output is byte-for-byte
  identical to libgpod's own for the same tracks). Needs `libgpod-dev`, gcc and ffmpeg:
  `python3 -m unittest discover -s tests` and, for the window, `xvfb-run -a python3 -m unittest tests.test_gui`.
