# Changelog

## 2.0.0
* The window finds Edge/Chrome more reliably (registry + fixed folders, also from Git Bash); `--browsers` shows what it found.
* New window: clean, Apple-style, light and dark. Shows the iPod's model, name and free space.
* Playlists: create, rename, delete, reorder; add songs by drag, right-click, paste or drop.
* Rearrange songs inside a playlist by dragging, or sort it; Undo for every change.
* Paste (Ctrl+V) and drag in files or whole folders; a folder can become a playlist.
* `python app.py --demo` for trying it without an iPod; `--classic` for the old window.
* Safer: all iPod edits go through one atomic database update; the local server needs a per-run key.
* Model recognition for every click-wheel iPod libgpod knows (199 model numbers).

## 1.x
* First version: drop songs on a window, they are copied to the iPod and listed in its database.
* Hardened against `WinError 1117` / `[Errno 22]` device errors (retry, circuit breaker, rollback).
