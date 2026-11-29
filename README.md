# iPod Dropper

Put songs on an old click-wheel iPod, make playlists and put them in order - no iTunes, no Rockbox,
stock firmware.

The iPod only plays songs that are listed in its own database (`iPod_Control\iTunes\iTunesDB`), so just
copying files does nothing. This program copies the songs **and** edits that database, the same way
iTunes would.

**Made for:** click-wheel iPods whose database is not signed - the iPod 4th generation (2004),
iPod Photo/Color, Mini, 5th gen. It **refuses** to touch iPod nano 3rd gen+, classic and touch
(their databases are cryptographically signed and cannot be edited safely this way).

## Run it

**The easy way:** take `iPodDropper.exe` from the [Releases](../../releases) page and double-click it.
No Python needed. (Or build it yourself: double-click `build_exe.bat`, result: `dist\iPodDropper.exe`.)

**From the source:**

1. Install Python 3.10 or newer from python.org (tick "Add python.exe to PATH").
2. In this folder: `pip install -r requirements.txt`
3. `python app.py`

### It is a real app, not a browser

The program opens a window of its own: its own title bar, taskbar button and icon, no tabs and no
address bar. The interface is drawn with web technology, using the web view that is already built
into Windows 10/11 (WebView2, the engine inside Edge) through the `pywebview` package, but it is not a
web site and nothing goes near the internet:

* the program never makes an outgoing connection; it does not even check for updates;
* the window talks to the program over a private connection that only exists inside your computer
  (`127.0.0.1`, with a random key that changes every run), and the page is locked so it may only talk to
  that one place.

If Windows 10 has no WebView2 (rare), install the "WebView2 Runtime" from Microsoft once. If the
window component is not installed, the program tries an app-style Edge/Chrome window instead (and says
so); `python app.py --browsers` shows which one it would use, `--web` forces it.

MP3, M4A (AAC) and WAV go onto the iPod untouched. FLAC, OGG, Opus, WMA etc. are converted to MP3
automatically **if `ffmpeg` is available** (`winget install ffmpeg`, or put `ffmpeg.exe` next to the
program).

## Using it

* **The iPod** is shown top left with its model (read from the iPod itself), name and storage: free space,
  total size and how much of it is music. Sizes are shown in the same units as File Explorer and the
  iPod's own *About* screen (1 GB = 1024 MB), so a "20 GB" iPod shows about 18.6 GB. Hover the storage
  bar for exact bytes; `python ipod_sync.py info` prints them too.
* **Add songs**: drag song files or whole folders from File Explorer into the window, or copy them in
  Explorer and press **Ctrl+V**, or use **Add Songs**.
  * Drop them on a playlist in the sidebar and they go into that playlist.
  * Drop them on the **+** button to make a new playlist (a dropped folder names it).
  * With a playlist open, anything you add goes into that playlist too.
* **Playlists**: **+** makes one; double-click a title or right-click a playlist to rename, move or
  delete it. Deleting a playlist never deletes songs. Drag playlists up and down to reorder them.
* **Add to a playlist**: drag songs from *Songs* onto a playlist, or right-click > *Add to playlist*.
* **Rearrange**: open a playlist and drag songs up or down (several at once with Ctrl/Shift-click),
  or use **Sort** to order it by title, artist, album or length. Every change has an **Undo**.
* Search with **Ctrl+F**. **Delete** removes the selected songs from the open playlist (not from the iPod).

Every change is written to the iPod straight away; when you are done, **eject the iPod in Windows**
before unplugging it.

### Try it without an iPod

    python app.py --demo
    python app.py --demo --model MA127        # any model number, to see its picture

This builds a throw-away "iPod" with made-up songs and playlists in a temporary folder and shows the
real window on it. Nothing real is touched, and the folder is deleted when you close the window.

The old plain window is still there: `python app.py --classic` (needs `pip install tkinterdnd2`).

## First time - do this carefully

1. Connect the iPod. It must show up as a **drive in File Explorer** (see below if it doesn't).
2. Start the program. The iPod appears top left.
3. Add **one or two songs** first.
4. **Eject the iPod from Windows** (tray icon > Safely Remove) and unplug it.
5. Check the songs are on the iPod and play. Then add the rest.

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

## A copy seems stuck

The progress box shows which song is being copied, how many MB are through, and "Waiting for the iPod's
disk" while the iPod confirms the write. If nothing moves for 20 seconds it says so. Old iPods can be
slow, but if it stays like that for over a minute: close the window (it stops after the current song, or
within a few seconds if the disk does not answer), unplug the iPod, plug it straight into the laptop and
try again. Every step is written to `%LOCALAPPDATA%\iPodDropper\ipoddropper.log` with timings - please
send the last lines of that file if it keeps happening.

If it says *"already open"* but you see no window, the previous run is still closing: wait 15 seconds, or
end `python` / `iPodDropper` in Task Manager.

## Safety net

* Songs are copied first; the database is replaced last, in one atomic step. Playlist edits are
  database-only and use the same atomic replace.
* Each song is flushed to the iPod's disk before it is listed, so a failing disk is noticed before
  the database is touched (one automatic retry per song).
* If anything fails before that, the songs it copied are deleted again and the iPod is unchanged.
* Before the first change it saves your original database as
  `iPod_Control\iTunes\iTunesDB.original-before-ipoddropper`, and it keeps the last 3 backups as
  `iTunesDB.ipoddropper-backup-<date>`. To undo everything, copy the original back over `iTunesDB`.
* It reads the database back and checks it before saving, and refuses to touch anything it doesn't
  recognise (including signed databases).
* The local web server only answers `127.0.0.1`, needs a random key that is different on every run,
  and rejects requests that don't carry it - so a web page you happen to have open elsewhere cannot
  talk to your iPod.

## What it does not do (yet)

Delete songs from the iPod, album artwork, album/artist views, rename the iPod, smart playlists
(they are shown but read-only), ratings/play-count sync. Songs already on the iPod are skipped if
title + artist + album match.

## For developers

* `ipoddb.py` - the iTunesDB editor (pure Python, no dependencies): tracks and playlists. Layout ported
  from libgpod.
* `ipod_sync.py` - iPod detection, tags (mutagen), ffmpeg conversion, safe copy and safe database
  edits; also a CLI: `python ipod_sync.py add --ipod E:\ "C:\Music\Album"`
* `ipod_models.py` - model number -> name/generation/capacity/picture family (generated from libgpod's
  table by `tools/make_models.py`).
* `server.py` - the local API; `web/` - the window (plain HTML/CSS/JavaScript, no build step).
* `app.py` - starts both and opens the window (pywebview; falls back to an Edge/Chrome app window); `demo.py` - the pretend iPod; `app_classic.py` - the old window.
* `tests/` - tests that use **libgpod** as the reference implementation (output is byte-for-byte
  identical to libgpod's own for the same tracks) and a real Chromium that drags, drops and pastes
  like a person. Needs `libgpod-dev`, gcc and ffmpeg, then
  `pip install -r requirements-dev.txt && python -m playwright install chromium`, then
  `python3 -I -m unittest discover -s tests` (and `xvfb-run -a python3 -m unittest discover -s tests -p test_gui.py`
  for the old window).

### Releasing a new version

1. Change the number in `version.py`, add a section to `CHANGELOG.md`.
2. Commit, then `git tag v2.1.0 && git push --tags`.
3. GitHub Actions (`.github/workflows/release.yml`) builds `iPodDropper.exe` and attaches it to a Release.
   `tests.yml` runs the whole test suite on every push.
