"""server - the small local web server behind the iPod Dropper window.

The window is an ordinary web page (web/) served from 127.0.0.1; this module is the other
half: a JSON API on top of ipod_sync / ipoddb.  Nothing here is reachable from outside the
computer, and every API call needs the random token that was handed to the window at start-up
(so a web page you happen to have open in a browser cannot talk to your iPod).

Everything that changes the iPod goes through ipod_sync.edit_database() / add_songs(), i.e.
the same "back up, verify, replace atomically" path as the command line tool.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, List, Optional

import ipod_sync
from ipod_sync import IPodError
from ipoddb import MH_GENRE
from version import __version__

WEB_DIR = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "web")
MAX_JSON = 1024 * 1024
MAX_UPLOAD = 4 * 1024 * 1024 * 1024
IDLE_TIMEOUT = 150           # seconds without a heartbeat from the window -> quit
START_TIMEOUT = 120          # ... if the window never showed up at all
BYE_GRACE = 4                # the window said goodbye; quit unless it comes back (page reload)
POLL_SECONDS = 2.0

CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml",
                 ".png": "image/png", ".ico": "image/x-icon", ".json": "application/json",
                 ".woff2": "font/woff2", ".txt": "text/plain; charset=utf-8"}


def log_file_path() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "iPodDropper", "ipoddropper.log")


def write_log(text: str) -> None:
    try:
        path = log_file_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} (v{__version__})\n{text}\n")
    except OSError:
        pass


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


class Busy(ApiError):
    def __init__(self, message="The iPod is busy (songs are being copied). Wait until that finishes."):
        super().__init__(409, message)


def _safe_name(name: str) -> str:
    name = os.path.basename((name or "").replace("\\", "/"))
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    stem, ext = os.path.splitext(name)
    if len(name) > 150:
        name = stem[:150 - len(ext)] + ext
    return name or "song"


def _pid(text: str) -> int:
    try:
        return int(text)
    except (TypeError, ValueError):
        raise ApiError(400, "bad playlist id") from None


def _int_list(value, what="track_ids") -> List[int]:
    if not isinstance(value, list) or not all(isinstance(v, int) and not isinstance(v, bool) for v in value):
        raise ApiError(400, f"{what} must be a list of numbers")
    return value


class Job:
    """One 'copy these songs onto the iPod' run, as seen by the window."""

    def __init__(self, number: int):
        self.number = number
        self.state = "running"
        self.i = self.n = 0
        self.label = ""
        self.log: List[dict] = []
        self.result: Optional[dict] = None
        self.error: Optional[str] = None
        self.cancel = threading.Event()
        self.stage = ""                       # what is happening inside the current file
        self.done = self.total = 0            # bytes copied / size of the current file
        self.touched = time.time()            # last sign of life

    def to_dict(self) -> dict:
        return {"id": self.number, "state": self.state, "i": self.i, "n": self.n,
                "label": self.label, "log": self.log[-200:], "result": self.result,
                "error": self.error, "stage": self.stage, "done": self.done, "total": self.total,
                "idle": round(time.time() - self.touched, 1)}


class Core:
    """All the logic, independent of HTTP (so it can be tested directly)."""

    def __init__(self, finder: Callable = None, opener: Callable = None, poll: bool = True):
        self.finder = finder or ipod_sync.find_ipods
        self.opener = opener or ipod_sync.open_ipod
        self.token = secrets.token_urlsafe(24)
        self.started = time.time()
        self.last_ping = 0.0
        self.bye_at = 0.0
        self.lock = threading.Lock()          # held while the iPod is being changed
        self.uploads_dir = tempfile.mkdtemp(prefix="ipoddropper-uploads-")
        self._uploads: Dict[str, str] = {}
        self._upload_n = 0
        self._state_lock = threading.Lock()
        self._snapshot: dict = {"state": "none", "devices": []}
        self._ipod: Optional[ipod_sync.IPod] = None
        self._db_cache: Optional[tuple] = None
        self._selected: Optional[str] = None
        self.job: Optional[Job] = None
        self._job_n = 0
        self._stop = threading.Event()
        self._poll_wake = threading.Event()
        self._poller: Optional[threading.Thread] = None
        self.keep_alive = False               # True when a native window owns the program's lifetime
        if poll:
            self._poller = threading.Thread(target=self._poll_loop, daemon=True, name="ipod-poll")
            self._poller.start()
        else:
            self.refresh()

    # ---- lifecycle ----------------------------------------------------------------------
    def close(self) -> None:
        self._stop.set()
        self._poll_wake.set()
        shutil.rmtree(self.uploads_dir, ignore_errors=True)

    def ping(self) -> None:
        self.last_ping, self.bye_at = time.time(), 0.0

    def bye(self) -> None:
        self.bye_at = time.time()

    @property
    def job_running(self) -> bool:
        return self.job is not None and self.job.state == "running"

    def should_exit(self) -> bool:
        if self.keep_alive:
            return False                       # the window decides when the program ends
        if self.job_running:
            return False                       # never walk away from a copy in progress
        now = time.time()
        if self.bye_at and now - self.bye_at > BYE_GRACE:
            return True
        if self.last_ping and now - self.last_ping > IDLE_TIMEOUT:
            return True
        return not self.last_ping and now - self.started > START_TIMEOUT

    # ---- watching the iPod --------------------------------------------------------------
    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.refresh()
            except Exception:                  # the poller must never die
                write_log(traceback.format_exc())
            self._poll_wake.wait(POLL_SECONDS)
            self._poll_wake.clear()

    def refresh(self) -> None:
        snap, ipod = self._take_snapshot()
        with self._state_lock:
            self._snapshot, self._ipod = snap, ipod

    def _take_snapshot(self):
        try:
            found = self.finder()
        except Exception:
            found = []
        devices = [{"root": p.root, "label": p.label} for p in found]
        if not found:
            return {"state": "none", "devices": []}, None
        pick = next((p for p in found if p.root == self._selected), found[0])
        try:
            ipod = self.opener(pick.root)
            db = self._database(ipod)
            total, free = ipod.usage()
            info = ipod.model_info
            master = next((p for p in db.playlists if p.is_master), None)
            snap = {
                "state": "ready", "devices": devices, "root": ipod.root,
                "name": master.name if master and master.name else "iPod",
                "model_number": ipod.model, "model": info.to_dict(),
                "total": total, "free": free, "songs": len(db.tracks),
                "music_bytes": sum(t.size for t in db.tracks),
                "duration_ms": sum(t.length_ms for t in db.tracks),
                "playlists": sum(1 for p in db.playlists if not p.is_master),
                "stamp": self._stamp(ipod),
            }
            return snap, ipod
        except IPodError as e:
            return {"state": "problem", "devices": devices, "root": pick.root,
                    "problem": str(e), "model": pick.model_info.to_dict()}, None
        except OSError as e:
            hint = (" " + ipod_sync.DEVICE_HELP) if ipod_sync.is_device_error(e) else ""
            return {"state": "problem", "devices": devices, "root": pick.root,
                    "problem": f"Could not read the iPod ({ipod_sync.os_error_text(e)}).{hint}",
                    "model": pick.model_info.to_dict()}, None

    @staticmethod
    def _stamp(ipod) -> str:
        st = os.stat(ipod.db_path)
        return f"{st.st_mtime_ns}-{st.st_size}"

    def _database(self, ipod):
        """Parsed database, re-read only when the file changed.  Treat as read-only."""
        key = (ipod.root, self._stamp(ipod))
        if self._db_cache and self._db_cache[0] == key:
            return self._db_cache[1]
        db = ipod_sync.load_database(ipod)
        self._db_cache = (key, db)
        return db

    def _require_ipod(self) -> ipod_sync.IPod:
        with self._state_lock:
            ipod = self._ipod
        if ipod is None:
            raise ApiError(409, "No iPod is connected (or it can't be used). Connect it and try again.")
        return ipod

    # ---- reading ------------------------------------------------------------------------
    def status(self) -> dict:
        with self._state_lock:
            snap = dict(self._snapshot)
        snap["version"] = __version__
        snap["busy"] = self.job_running
        snap["extensions"] = sorted(ipod_sync.SUPPORTED_EXTS)
        return snap

    def library(self) -> dict:
        ipod = self._require_ipod()
        db = self._database(ipod)
        tracks = [{"id": t.id, "title": t.title, "artist": t.artist, "album": t.album,
                   "genre": t.strings.get(MH_GENRE, ""), "year": t.year, "ms": t.length_ms,
                   "size": t.size, "br": t.bitrate, "trk": t.track_nr} for t in db.tracks]
        by_id = {t.id: t for t in db.tracks}
        playlists = []
        for p in db.playlists:
            kind = "master" if p.is_master else "smart" if p.is_smart else \
                "podcasts" if p.is_podcasts else "user"
            ids = [i for i in p.track_ids if i in by_id]
            playlists.append({"id": str(p.id), "name": p.name, "kind": kind,
                              "editable": kind == "user", "count": len(ids),
                              "ms": sum(by_id[i].length_ms for i in ids),
                              "track_ids": [] if p.is_master else ids})
        return {"stamp": self._stamp(ipod), "tracks": tracks, "playlists": playlists}

    # ---- changing the database ----------------------------------------------------------
    def _edit(self, mutate):
        if not self.lock.acquire(blocking=False):
            raise Busy()
        try:
            ipod = self._require_ipod()
            try:
                return ipod_sync.edit_database(ipod, mutate)
            except IPodError as e:
                raise ApiError(409, str(e)) from e
        finally:
            self.lock.release()
            self._poll_wake.set()
            try:
                self.refresh()
            except Exception:
                write_log(traceback.format_exc())

    def create_playlist(self, name: str, track_ids=()) -> str:
        name = (name or "").strip()
        if not name:
            raise ApiError(400, "Give the playlist a name.")
        return str(self._edit(lambda db: db.create_playlist(name, list(track_ids))))

    def rename_playlist(self, pid: int, name: str) -> None:
        name = (name or "").strip()
        if not name:
            raise ApiError(400, "Give the playlist a name.")
        self._edit(lambda db: db.rename_playlist(pid, name))

    def delete_playlist(self, pid: int) -> None:
        self._edit(lambda db: db.delete_playlist(pid))

    def set_playlist_tracks(self, pid: int, track_ids: List[int]) -> None:
        self._edit(lambda db: db.set_playlist_tracks(pid, track_ids))

    def add_to_playlist(self, pid: int, track_ids: List[int]) -> int:
        return self._edit(lambda db: db.add_to_playlist(pid, track_ids))

    def move_playlist(self, pid: int, index: int) -> None:
        self._edit(lambda db: db.move_playlist(pid, index))

    # ---- getting songs in ---------------------------------------------------------------
    def save_upload(self, name: str, stream, length: int) -> str:
        if length <= 0:
            raise ApiError(400, "empty file")
        if length > MAX_UPLOAD:
            raise ApiError(413, "file too large")
        self._upload_n += 1
        uid = f"u{self._upload_n}"
        folder = os.path.join(self.uploads_dir, uid)
        os.makedirs(folder)
        path = os.path.join(folder, _safe_name(name))
        try:
            left = length
            with open(path, "wb") as f:
                while left > 0:
                    block = stream.read(min(left, 1024 * 1024))
                    if not block:
                        raise ApiError(400, "upload was cut off")
                    f.write(block)
                    left -= len(block)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        self._uploads[uid] = path
        return uid

    def start_import(self, ids: List[str], playlist: Optional[int], new_playlist: Optional[str]) -> int:
        paths = [self._uploads[i] for i in ids if i in self._uploads]
        if not paths:
            raise ApiError(400, "Nothing to add.")
        if not self.lock.acquire(blocking=False):
            raise Busy()
        try:
            ipod = self._require_ipod()
        except BaseException:
            self.lock.release()
            raise
        self._job_n += 1
        job = self.job = Job(self._job_n)
        job.n = len(paths)
        threading.Thread(target=self._run_import, args=(job, ipod, paths, list(ids), playlist, new_playlist),
                         daemon=True, name="ipod-import").start()
        return job.number

    def _run_import(self, job: Job, ipod, paths, ids, playlist, new_playlist) -> None:
        def progress(i, n, label):
            job.i, job.n, job.label = i, n, label
            job.stage, job.done, job.total, job.touched = "", 0, 0, time.time()

        def log(level, text):
            job.log.append({"level": level, "text": text})
            write_log(f"import {job.number} [{level}] {text}")      # so a stall can be diagnosed afterwards

        def activity(stage, done, total):
            job.stage, job.done, job.total, job.touched = stage, done, total, time.time()

        write_log(f"import {job.number} started: {len(paths)} file(s)")
        try:
            res = ipod_sync.add_songs(ipod, paths, progress=progress, log=log, cancel=job.cancel,
                                      playlist=playlist, new_playlist=new_playlist, activity=activity)
            job.result = {
                "added": len(res.added), "skipped": len(res.skipped), "ignored": len(res.ignored),
                "failed": [{"name": os.path.basename(p), "why": why} for p, why in res.failed],
                "cancelled": res.cancelled, "device_trouble": res.device_trouble,
                "playlist_added": res.playlist_added,
                "playlist_id": str(res.playlist_id) if res.playlist_id is not None else None,
                "track_ids": res.track_ids,
            }
            job.state = "done"
        except IPodError as e:
            job.error, job.state = str(e), "error"
        except OSError as e:
            write_log(traceback.format_exc())
            hint = (" " + ipod_sync.DEVICE_HELP) if ipod_sync.is_device_error(e) else ""
            job.error, job.state = f"Windows reported a disk error: {ipod_sync.os_error_text(e)}.{hint}", "error"
        except Exception as e:                                   # a bug: keep a trace
            write_log(traceback.format_exc())
            job.error, job.state = f"Unexpected error: {e} (details in {log_file_path()})", "error"
        finally:
            for uid in ids:
                self._uploads.pop(uid, None)
                shutil.rmtree(os.path.join(self.uploads_dir, uid), ignore_errors=True)
            self.lock.release()
            self._poll_wake.set()

    def cancel_job(self) -> None:
        if self.job_running:
            self.job.cancel.set()

    def select(self, root: str) -> None:
        self._selected = root
        self.refresh()


# ---------------------------------------------------------------------------------------
# HTTP plumbing
# ---------------------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "iPodDropper"
    protocol_version = "HTTP/1.1"
    core: Core = None            # set by make_server
    allowed_hosts: tuple = ()

    def log_message(self, *args):          # no console under PyInstaller --windowed
        pass

    # -- helpers
    def _send(self, status: int, body: bytes, ctype: str, extra: Optional[dict] = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, obj) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        return (self.headers.get("Host") or "").lower() in self.allowed_hosts

    def _body_json(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "bad Content-Length") from None
        if n > MAX_JSON:
            raise ApiError(413, "request too large")
        raw = self.rfile.read(n) if n else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "bad JSON") from None
        if not isinstance(data, dict):
            raise ApiError(400, "JSON object expected")
        return data

    # -- verbs
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_HEAD(self):
        self._dispatch("HEAD")

    def _dispatch(self, method: str):
        try:
            if not self._host_ok():
                raise ApiError(403, "forbidden")
            url = urllib.parse.urlsplit(self.path)
            path = urllib.parse.unquote(url.path)
            if path.startswith("/api/"):
                query = urllib.parse.parse_qs(url.query)
                token = self.headers.get("X-Token") or (query.get("t") or [""])[0]   # beacons can't set headers
                if not secrets.compare_digest(token, self.core.token):
                    raise ApiError(403, "forbidden")
                if method == "HEAD":
                    raise ApiError(405, "method not allowed")
                self._api(method, path[len("/api/"):], query)
            elif method in ("GET", "HEAD"):
                self._static(path)
            else:
                raise ApiError(405, "method not allowed")
        except ApiError as e:
            self._json(e.status, {"error": e.message})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            write_log(traceback.format_exc())
            try:
                self._json(500, {"error": f"Unexpected error: {e} (details in {log_file_path()})"})
            except OSError:
                pass

    def _static(self, path: str):
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        full = os.path.normpath(os.path.join(WEB_DIR, rel))
        if not (full == WEB_DIR or full.startswith(WEB_DIR + os.sep)) or not os.path.isfile(full):
            raise ApiError(404, "not found")
        with open(full, "rb") as f:
            body = f.read()
        ctype = CONTENT_TYPES.get(os.path.splitext(full)[1].lower(), "application/octet-stream")
        csp = ("default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
               "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self._send(200, body, ctype, {"Content-Security-Policy": csp})

    # -- the API
    def _api(self, method: str, route: str, query: dict):
        core = self.core
        parts = route.strip("/").split("/")

        if method == "GET":
            if route == "status":
                return self._json(200, core.status())
            if route == "library":
                return self._json(200, core.library())
            if route == "job":
                return self._json(200, core.job.to_dict() if core.job else {"state": "idle"})
            raise ApiError(404, "unknown request")

        if route == "ping":
            core.ping()
            return self._json(200, {"ok": True})
        if route == "bye":
            core.bye()
            return self._json(200, {"ok": True})
        if route == "upload":
            name = (query.get("name") or [""])[0]
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ApiError(400, "bad Content-Length") from None
            if not self.headers.get("Content-Length"):
                raise ApiError(411, "length required")
            return self._json(200, {"id": core.save_upload(name, self.rfile, length)})

        body = self._body_json()
        if route == "select":
            core.select(str(body.get("root", "")))
            return self._json(200, {"ok": True})
        if route == "import":
            ids = body.get("ids")
            if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                raise ApiError(400, "ids must be a list")
            pl = body.get("playlist")
            new = body.get("new_playlist")
            if pl is not None and new:
                raise ApiError(400, "give either playlist or new_playlist")
            job = core.start_import(ids, _pid(pl) if pl is not None else None,
                                    str(new) if new else None)
            return self._json(200, {"job": job})
        if route == "job/cancel":
            core.cancel_job()
            return self._json(200, {"ok": True})
        if route == "playlists":
            ids = _int_list(body["track_ids"]) if "track_ids" in body else []
            return self._json(200, {"id": core.create_playlist(str(body.get("name", "")), ids)})
        if len(parts) == 3 and parts[0] == "playlists":
            pid, action = _pid(parts[1]), parts[2]
            if action == "rename":
                core.rename_playlist(pid, str(body.get("name", "")))
            elif action == "delete":
                core.delete_playlist(pid)
            elif action == "tracks":
                core.set_playlist_tracks(pid, _int_list(body.get("track_ids")))
            elif action == "add":
                return self._json(200, {"added": core.add_to_playlist(pid, _int_list(body.get("track_ids")))})
            elif action == "move":
                index = body.get("index")
                if not isinstance(index, int) or isinstance(index, bool):
                    raise ApiError(400, "index must be a number")
                core.move_playlist(pid, index)
            else:
                raise ApiError(404, "unknown request")
            return self._json(200, {"ok": True})
        raise ApiError(404, "unknown request")


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


def make_server(core: Core, port: int = 0):
    """Bind to 127.0.0.1 (never anything else).  Returns (httpd, base_url)."""
    httpd = _Server(("127.0.0.1", port), Handler)
    real = httpd.server_address[1]
    handler = type("BoundHandler", (Handler,), {
        "core": core, "allowed_hosts": (f"127.0.0.1:{real}", f"localhost:{real}")})
    httpd.RequestHandlerClass = handler
    return httpd, f"http://127.0.0.1:{real}"


def serve(core: Core, httpd) -> None:
    """Run until the window has gone away (see Core.should_exit)."""
    def watchdog():
        while not core._stop.is_set():
            if core.should_exit():
                httpd.shutdown()
                return
            time.sleep(0.5)
    threading.Thread(target=watchdog, daemon=True, name="watchdog").start()
    try:
        httpd.serve_forever(poll_interval=0.25)
    finally:
        core.close()
        httpd.server_close()
