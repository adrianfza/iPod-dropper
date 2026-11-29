"""iPod Dropper - drag songs onto the window, they land on your iPod.

Run:  python app.py
"""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
import traceback
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Callable, List, Optional

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    HAVE_DND = True
except Exception:                                    # package missing or tkdnd failed to load
    HAVE_DND = False

import ipod_sync
from ipod_sync import IPod, IPodError

APP_NAME = "iPod Dropper"
AUDIO_FILETYPES = [("Audio files", "*.mp3 *.m4a *.wav *.aif *.aiff *.flac *.ogg *.opus *.wma *.ape *.wv"),
                   ("All files", "*.*")]


def log_file_path() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    folder = os.path.join(base, "iPodDropper") if os.environ.get("LOCALAPPDATA") else base
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "ipoddropper.log" if os.environ.get("LOCALAPPDATA") else ".ipoddropper.log")


def write_crash_log(text: str):
    try:
        with open(log_file_path(), "a", encoding="utf-8") as f:
            f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n{text}\n")
    except OSError:
        pass


def human_bytes(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


class App:
    POLL_SECONDS = 2.0

    def __init__(self, root: tk.Tk, finder: Callable[[], List[IPod]] = ipod_sync.find_ipods,
                 start_polling: bool = True):
        self.root = root
        self.finder = finder
        self.q: "queue.Queue[tuple]" = queue.Queue()
        self.busy = False
        self.closing = False
        self.cancel = threading.Event()
        self.ipod: Optional[IPod] = None
        self.selected_root: Optional[str] = None
        self._roots: List[str] = []
        self._snap_cache = {}
        self._stop = threading.Event()

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._after_id = self.root.after(100, self._drain)
        if start_polling:
            threading.Thread(target=self._poll_loop, daemon=True).start()
        if not HAVE_DND:
            self._log("info", "Drag & drop is unavailable (package tkinterdnd2 not found) - "
                              "use the buttons instead.")

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        r = self.root
        r.title(APP_NAME)
        r.geometry("640x600")
        r.minsize(520, 480)
        style = ttk.Style(r)
        style.theme_use("vista" if "vista" in style.theme_names() else "clam")
        self.font = ("Segoe UI", 10) if sys.platform == "win32" else ("TkDefaultFont", 10)
        self.bold = (self.font[0], 11, "bold")
        r.configure(padx=18, pady=16)
        r.columnconfigure(0, weight=1)
        r.rowconfigure(5, weight=1)

        # status
        top = ttk.Frame(r)
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(1, weight=1)
        self.dot = tk.Canvas(top, width=16, height=16, highlightthickness=0)
        self.dot.grid(row=0, column=0, rowspan=2, padx=(0, 10), sticky="n", pady=(3, 0))
        self.dot_id = self.dot.create_oval(2, 2, 14, 14, fill="#9aa0a6", outline="")
        self.status_title = ttk.Label(top, text="Looking for your iPod...", font=self.bold)
        self.status_title.grid(row=0, column=1, sticky="w")
        self.status_detail = ttk.Label(top, text="", foreground="#5f6368", wraplength=480, justify="left")
        self.status_detail.grid(row=1, column=1, sticky="w")
        self.refresh_btn = ttk.Button(top, text="Refresh", command=self._refresh_now)
        self.refresh_btn.grid(row=0, column=2, rowspan=2, padx=(10, 0))

        self.picker = ttk.Combobox(r, state="readonly", values=[])
        self.picker.bind("<<ComboboxSelected>>", self._on_pick)
        self.picker.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        self.picker.grid_remove()

        # drop zone
        self.zone = tk.Frame(r, highlightthickness=2, highlightbackground="#bdc1c6",
                             highlightcolor="#bdc1c6", bg="#f8f9fa", cursor="hand2")
        self.zone.grid(row=2, column=0, sticky="ew", pady=(14, 8), ipady=22)
        self.zone_label = tk.Label(self.zone, text="", bg="#f8f9fa", fg="#202124",
                                   font=(self.font[0], 12), justify="center")
        self.zone_label.pack(expand=True, fill="both")
        for w in (self.zone, self.zone_label):
            w.bind("<Button-1>", lambda e: self._choose_files())
        if HAVE_DND:
            for w in (self.zone, self.zone_label, self.root):
                w.drop_target_register(DND_FILES)
                w.dnd_bind("<<Drop>>", self._on_drop)
                w.dnd_bind("<<DropEnter>>", lambda e: self._zone_hover(True))
                w.dnd_bind("<<DropLeave>>", lambda e: self._zone_hover(False))

        buttons = ttk.Frame(r)
        buttons.grid(row=3, column=0, sticky="w")
        self.btn_files = ttk.Button(buttons, text="Choose songs...", command=self._choose_files)
        self.btn_files.pack(side="left")
        self.btn_folder = ttk.Button(buttons, text="Choose folder...", command=self._choose_folder)
        self.btn_folder.pack(side="left", padx=8)
        self.btn_cancel = ttk.Button(buttons, text="Stop", command=self._on_cancel)

        # progress
        prog = ttk.Frame(r)
        prog.grid(row=4, column=0, sticky="ew", pady=(12, 6))
        prog.columnconfigure(0, weight=1)
        self.bar = ttk.Progressbar(prog, mode="determinate", maximum=1, value=0)
        self.bar.grid(row=0, column=0, sticky="ew")
        self.progress_label = ttk.Label(prog, text="", foreground="#5f6368")
        self.progress_label.grid(row=1, column=0, sticky="w", pady=(4, 0))

        # log
        logf = ttk.Frame(r)
        logf.grid(row=5, column=0, sticky="nsew")
        logf.columnconfigure(0, weight=1)
        logf.rowconfigure(0, weight=1)
        self.log = tk.Text(logf, height=8, wrap="word", state="disabled", relief="solid", borderwidth=1,
                           font=(self.font[0], 9), bg="#ffffff", padx=8, pady=6)
        sb = ttk.Scrollbar(logf, command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        self.log.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        self.log.tag_configure("ok", foreground="#188038")
        self.log.tag_configure("skip", foreground="#80868b")
        self.log.tag_configure("error", foreground="#c5221f")
        self.log.tag_configure("info", foreground="#1a73e8")
        self.log.tag_configure("done", foreground="#202124", font=(self.font[0], 10, "bold"))

        ttk.Label(r, text="When it says Done, eject the iPod from Windows (tray icon > Safely Remove) "
                          "before unplugging it.", foreground="#5f6368", wraplength=560,
                  justify="left").grid(row=6, column=0, sticky="w", pady=(10, 0))
        r.bind("<Control-o>", lambda e: self._choose_files())
        self._set_zone_text()

    def _zone_hover(self, on: bool):
        color = "#1a73e8" if on and self._can_drop() else "#bdc1c6"
        self.zone.configure(highlightbackground=color, highlightcolor=color)

    def _can_drop(self) -> bool:
        return self.ipod is not None and not self.busy

    def _set_zone_text(self):
        if self.busy:
            text, fg = "Working...\nPlease don't unplug the iPod.", "#5f6368"
        elif self.ipod is None:
            text, fg = "Connect your iPod first", "#80868b"
        else:
            text = ("Drop songs or folders here\nor click to choose files" if HAVE_DND
                    else "Click to choose songs")
            fg = "#202124"
        self.zone_label.configure(text=text, fg=fg)
        state = "normal" if self._can_drop() else "disabled"
        self.btn_files.configure(state=state)
        self.btn_folder.configure(state=state)
        self.zone.configure(cursor="hand2" if self._can_drop() else "arrow")

    # -------------------------------------------------------------- logging
    def _log(self, level: str, text: str):
        mark = {"ok": "✓ ", "skip": "– ", "error": "✗ ", "info": "· ", "done": ""}[level]
        self.log.configure(state="normal")
        self.log.insert("end", mark + text + "\n", level)
        self.log.see("end")
        self.log.configure(state="disabled")

    # --------------------------------------------------------------- status
    def _set_status(self, color: str, title: str, detail: str = ""):
        self.dot.itemconfigure(self.dot_id, fill=color)
        self.status_title.configure(text=title)
        self.status_detail.configure(text=detail)

    def _snapshot(self):
        """Runs on the poll thread."""
        ipods = self.finder()
        roots = [i.root for i in ipods]
        if not ipods:
            return ("none", roots, None, "")
        root = self.selected_root if self.selected_root in roots else roots[0]
        try:
            ipod = ipod_sync.open_ipod(root)
            key = (root, os.path.getmtime(ipod.db_path), os.path.getsize(ipod.db_path))
            if key not in self._snap_cache:
                self._snap_cache = {key: len(ipod_sync.load_database(ipod))}
            # free space is asked here, on the poll thread: a struggling iPod can block or fail
            # that call, and it must never freeze or crash the window
            return ("ready", roots, ipod, (self._snap_cache[key], ipod.free_bytes()))
        except IPodError as e:
            return ("problem", roots, root, str(e))
        except OSError as e:
            why = ipod_sync.os_error_text(e)
            hint = (" " + ipod_sync.DEVICE_HELP) if ipod_sync.is_device_error(e) else ""
            return ("problem", roots, root, f"Could not read the iPod ({why}).{hint}")

    def _poll_loop(self):
        while not self._stop.is_set():
            if not self.busy and not self.closing:
                try:
                    self.q.put(("status",) + self._snapshot())
                except Exception as e:                       # never let the poller die
                    self.q.put(("status", "problem", [], None, f"Could not check the iPod ({e})"))
            self._stop.wait(self.POLL_SECONDS)

    def _refresh_now(self):
        threading.Thread(target=lambda: self.q.put(("status",) + self._snapshot()), daemon=True).start()

    def _apply_status(self, state, roots, subject, extra):
        if self.busy:
            return
        if roots != self._roots:
            self._roots = roots
            if len(roots) > 1:
                self.picker.configure(values=roots)
                self.picker.set(self.selected_root if self.selected_root in roots else roots[0])
                self.picker.grid()
            else:
                self.picker.grid_remove()
        if state == "none":
            self.ipod = None
            self._set_status("#9aa0a6", "No iPod found",
                             "Connect it with the USB cable. It has to show up as a drive in File Explorer.")
        elif state == "ready":
            self.ipod = subject
            self.selected_root = subject.root
            model = f" ({subject.model})" if subject.model else ""
            count, free_bytes = extra
            self._set_status("#34a853", f"iPod ready - {subject.root}{model}",
                             f"{count} songs on it · {human_bytes(free_bytes)} free")
        else:
            self.ipod = None
            self._set_status("#f9ab00", "This iPod can't be used yet", extra)
        self._set_zone_text()

    def _on_pick(self, _event=None):
        self.selected_root = self.picker.get()
        self._refresh_now()

    # ----------------------------------------------------------------- work
    def _on_drop(self, event):
        self._zone_hover(False)
        self.start(list(self.root.tk.splitlist(event.data)))

    def _choose_files(self):
        if not self._can_drop():
            return
        paths = filedialog.askopenfilenames(title="Choose songs", filetypes=AUDIO_FILETYPES)
        if paths:
            self.start(list(paths))

    def _choose_folder(self):
        if not self._can_drop():
            return
        folder = filedialog.askdirectory(title="Choose a folder with songs")
        if folder:
            self.start([folder])

    def start(self, paths: List[str]):
        if self.busy:
            return
        if self.ipod is None:
            self._log("error", "Connect your iPod first, then drop the songs again.")
            return
        ipod = self.ipod
        self.busy = True
        self.cancel.clear()
        self.bar.configure(value=0, maximum=1)
        self.progress_label.configure(text="Reading files...")
        self.btn_cancel.pack(side="left")
        self._set_zone_text()

        def work():
            try:
                res = ipod_sync.add_songs(
                    ipod, paths, cancel=self.cancel,
                    progress=lambda i, n, label: self.q.put(("progress", i, n, label)),
                    log=lambda level, text: self.q.put(("log", level, text)))
                self.q.put(("done", res))
            except IPodError as e:
                self.q.put(("fatal", str(e)))
            except OSError as e:                             # the disk/USB failing, not a bug
                write_crash_log(traceback.format_exc())
                hint = ("\n\n" + ipod_sync.DEVICE_HELP) if ipod_sync.is_device_error(e) else ""
                self.q.put(("fatal", f"Windows reported a disk error: {ipod_sync.os_error_text(e)}."
                                     f"{hint}\n\n(Details saved to {log_file_path()})"))
            except Exception as e:                           # genuine bug: keep a trace
                write_crash_log(traceback.format_exc())
                self.q.put(("fatal", f"Unexpected error: {e}\n(Details saved to {log_file_path()})"))

        threading.Thread(target=work, daemon=True).start()

    def _on_cancel(self):
        self.cancel.set()
        self.btn_cancel.configure(state="disabled")
        self.progress_label.configure(text="Stopping after the current song...")

    def _finish_work(self):
        self.busy = False
        self.btn_cancel.pack_forget()
        self.btn_cancel.configure(state="normal")
        self.bar.configure(value=0)
        self.progress_label.configure(text="")
        self._set_zone_text()
        if self.closing:
            self._destroy()
        else:
            self._refresh_now()

    # ---------------------------------------------------------- event pump
    def _handle(self, msg):
        kind = msg[0]
        if kind == "status":
            self._apply_status(*msg[1:])
        elif kind == "progress":
            _, i, n, label = msg
            self.bar.configure(maximum=max(n, 1), value=i - 1)
            self.progress_label.configure(text=f"{i} of {n} — {label}")
        elif kind == "log":
            self._log(msg[1], msg[2])
        elif kind == "done":
            self._on_done(msg[1])
        elif kind == "fatal":
            self._log("error", msg[1])
            messagebox.showerror(APP_NAME, msg[1])
            self._finish_work()

    def _drain(self):
        while True:
            try:
                msg = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle(msg)
            except Exception:                                # a bad message must not kill the pump
                write_crash_log(traceback.format_exc())
                if msg and msg[0] in ("done", "fatal") and self.busy:
                    try:
                        self._finish_work()                  # never leave the window locked
                    except Exception:
                        self.busy = False
        if not self._stop.is_set():
            self._after_id = self.root.after(100, self._drain)

    def _on_done(self, res):
        n_add, n_skip, n_fail = len(res.added), len(res.skipped), len(res.failed)
        if res.ignored:
            self._log("info", f"{len(res.ignored)} other file(s) ignored (not songs).")
        parts = [f"{n_add} added"]
        if n_skip:
            parts.append(f"{n_skip} already on the iPod")
        if n_fail:
            parts.append(f"{n_fail} failed")
        head = "Stopped" if res.cancelled else "Done"
        self._log("done", f"{head}: " + ", ".join(parts) + ".")
        if n_add:
            self._log("info", "Eject the iPod from Windows before unplugging it.")
        if getattr(res, "device_trouble", False):
            self._log("error", ipod_sync.DEVICE_HELP)
        self._finish_work()

    # ---------------------------------------------------------------- close
    def _on_close(self):
        if self.busy:
            if not messagebox.askyesno(APP_NAME, "Songs are still being copied. Stop and close?\n\n"
                                       "The current song will be finished first so the iPod stays consistent."):
                return
            self.closing = True
            self._on_cancel()
            return
        self._destroy()

    def _destroy(self):
        self._stop.set()
        try:
            self.root.after_cancel(self._after_id)
        except (tk.TclError, AttributeError):
            pass
        self.root.destroy()


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)      # crisp text on high-DPI screens
        except Exception:
            pass
    root = TkinterDnD.Tk() if HAVE_DND else tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
