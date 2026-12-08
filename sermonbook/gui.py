"""The Sermon Book window: everything the command line does, without the command line or settings.json.

Tabs follow the work: Book (title, church, translation, budget), Sources (where the recordings are), API keys,
Run (find and transcribe; then edit and build), Review (what goes in the book), Advanced (Whisper, series).
Long steps run in a background thread; their output goes to the log on the Run tab, and Stop is always safe.
"""
from __future__ import annotations

import io
import os
import queue
import subprocess
import sys
import threading
import traceback
import webbrowser
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import __version__, control, pipeline, sources, transcribe, whisper_setup
from .project import DEFAULTS, DEFAULT_OCCASIONS, Project, get_key, read_json, set_key, write_json

PAD = 8
TRANSLATIONS = {"KJV": "King James Version (built in)", "ESV": "English Standard Version",
                "NASB": "New American Standard Bible 1995", "NIV": "New International Version",
                "NLT": "New Living Translation",
                "API.Bible": "Another translation from API.Bible (needs your own free key)"}
# Where the text for the quotation check comes from (API.Bible's terms ask apps to say so, with a link)
CREDITS = {"ESV": ("Scripture text for checking quotations: the ESV API from Crossway", "https://api.esv.org/"),
           "API.Bible": ("Scripture text for checking quotations: API.Bible", "https://api.bible/")}
TIMEZONES = ["America/New_York", "America/Chicago", "America/Denver", "America/Phoenix", "America/Los_Angeles",
             "America/Anchorage", "Pacific/Honolulu", "America/Toronto", "America/Winnipeg", "America/Edmonton",
             "America/Vancouver", "Europe/London", "Europe/Dublin", "Africa/Johannesburg", "Asia/Manila",
             "Australia/Sydney", "Pacific/Auckland"]
KEY_INFO = {
    "anthropic": ("Anthropic (Claude)", "Required. Pays for the editing: about 2 cents a sermon.",
                  "https://console.anthropic.com/settings/keys"),
    "esv": ("ESV", "Optional. Without one, the ESV comes through a shared service with daily limits.",
            "https://api.esv.org/account/create-application/"),
    "api.bible": ("API.Bible", "Optional for the NASB, NIV and NLT (a shared service has monthly limits); needed "
                  "for any other API.Bible translation.", "https://api.bible/"),
}


def open_path(target: str) -> None:
    """A folder, file or web link, in whatever the computer opens it with."""
    if target.startswith("http"):
        webbrowser.open(target)
    elif os.name == "nt":
        os.startfile(target)  # noqa: S606 - the user's own file
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", target])


def prefs_file() -> Path:
    return whisper_setup.tools_dir() / "gui.json"


class QueueWriter(io.TextIOBase):
    """sys.stdout/stderr for the worker thread: text goes to the window's log."""

    def __init__(self, q: queue.Queue):
        self.q = q

    def write(self, s: str) -> int:
        if s:
            self.q.put(("log", s))
        return len(s)

    def flush(self):
        pass


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"Sermon Book {__version__}")
        self.geometry("1040x720")
        self.minsize(860, 560)
        self.project: Project | None = None
        self.q: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None
        self.review_rows: dict[str, dict] = {}
        self.vars: dict[str, tk.Variable] = {}

        top = ttk.Frame(self, padding=(PAD, PAD, PAD, 0))
        top.pack(fill="x")
        self.book_label = ttk.Label(top, text="No book open", font=("Segoe UI", 11, "bold"))
        self.book_label.pack(side="left")
        ttk.Button(top, text="Open a book…", command=self.open_book).pack(side="right")
        ttk.Button(top, text="New book…", command=self.new_book).pack(side="right", padx=(0, PAD))

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True, padx=PAD, pady=PAD)
        self.tab_book = self._book_tab()
        self.tab_sources = self._sources_tab()
        self.tab_keys = self._keys_tab()
        self.tab_run = self._run_tab()
        self.tab_review = self._review_tab()
        self.tab_advanced = self._advanced_tab()
        for frame, name in ((self.tab_book, "1  Book"), (self.tab_sources, "2  Recordings"), (self.tab_keys, "3  API keys"),
                            (self.tab_run, "4  Run"), (self.tab_review, "5  Review"), (self.tab_advanced, "Advanced")):
            self.tabs.add(frame, text=name)
        self.tabs.bind("<<NotebookTabChanged>>", self._tab_changed)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        # scrolling over a dropdown would quietly change its value (the translation, the engine): don't
        self.bind_class("TCombobox", "<MouseWheel>", lambda e: "break")
        self.after(100, self._poll)

        last = (read_json(prefs_file(), {}) or {}).get("last")
        if last and (Path(last) / "settings.json").exists():
            self.load_project(Path(last))
        else:
            self._enable(False)
            self.after(300, self._welcome)

    # --- helpers ------------------------------------------------------------------------------------------------

    def var(self, name: str, kind=tk.StringVar, value=None) -> tk.Variable:
        v = self.vars.get(name)
        if v is None:
            v = self.vars[name] = kind(value=value) if value is not None else kind()
        return v

    def _row(self, parent, r: int, label: str, widget, hint: str = ""):
        ttk.Label(parent, text=label).grid(row=r, column=0, sticky="nw", padx=(0, PAD), pady=4)
        widget.grid(row=r, column=1, sticky="ew", pady=4)
        if hint:
            ttk.Label(parent, text=hint, foreground="#666", wraplength=380, justify="left").grid(
                row=r, column=2, sticky="nw", padx=(PAD, 0), pady=4)

    def _enable(self, on: bool):
        for i in range(self.tabs.index("end")):
            self.tabs.tab(i, state="normal" if on else "disabled")

    def _welcome(self):
        if messagebox.askyesno("Sermon Book", "Welcome! Start a new book?\n\nChoose Yes to pick an empty folder for a "
                               "new book, or No to open a book you started before."):
            self.new_book()
        else:
            self.open_book()

    # --- books --------------------------------------------------------------------------------------------------

    def new_book(self):
        folder = filedialog.askdirectory(title="Choose an empty folder for the new book (make one if needed)",
                                         mustexist=False)
        if not folder:
            return
        root = Path(folder)
        if (root / "settings.json").exists():
            if messagebox.askyesno("Sermon Book", "That folder already holds a book. Open it?"):
                self.load_project(root)
            return
        root.mkdir(parents=True, exist_ok=True)
        s = dict(DEFAULTS)
        s["book_title"] = root.name if root.name.lower() not in ("", "new folder") else "Sermons"
        Project(root).save_settings(s)
        self.load_project(root)
        self.tabs.select(self.tab_book)
        messagebox.showinfo("Sermon Book", "Fill in the book's title, church and pastor, then add where the "
                            "recordings are on the Recordings tab.")

    def open_book(self):
        folder = filedialog.askdirectory(title="Open a book folder (the one with settings.json)")
        if not folder:
            return
        if not (Path(folder) / "settings.json").exists():
            messagebox.showerror("Sermon Book", "That folder isn't a book. Choose the folder you made the book in, or "
                                 "start a new book.")
            return
        self.load_project(Path(folder))

    def load_project(self, root: Path):
        self.project = Project(root)
        write_json(prefs_file(), {**(read_json(prefs_file(), {}) or {}), "last": str(self.project.root)})
        self.book_label.config(text=f"{self.project.settings['book_title']}   ({self.project.root})")
        self._enable(True)
        self.fill_settings()
        self.fill_sources()
        self.fill_keys()
        self.load_review()
        self.refresh_counts()

    # --- 1 Book -------------------------------------------------------------------------------------------------

    def _book_tab(self):
        f = ttk.Frame(self.tabs, padding=PAD * 2)
        f.columnconfigure(1, weight=1)
        self._row(f, 0, "Book title", ttk.Entry(f, textvariable=self.var("book_title")), "As it will show in Logos.")
        self._row(f, 1, "Church", ttk.Entry(f, textvariable=self.var("church")),
                  "The church the sermons were preached at (the Venues index).")
        self._row(f, 2, "Pastor", ttk.Entry(f, textvariable=self.var("pastor")),
                  "Full name. Sermons are his unless the recording names a guest.")
        tr = ttk.Combobox(f, state="readonly", values=list(TRANSLATIONS.values()))
        self.tr_box = tr
        tr.bind("<<ComboboxSelected>>", lambda e: self._show_apibible())
        self._row(f, 3, "Bible translation", tr, "Scripture is punctuated like it, and quotations are checked against "
                  "it. The text is never stored or put in the book. The ESV, NASB, NIV and NLT need no key: they come "
                  "through a free shared service, or through your own key if you save one on the API keys tab.")
        ab = ttk.Frame(f)
        self.apibible_frame = ab
        self.bible_box = ttk.Combobox(ab, state="readonly", width=50)
        self.bible_box.pack(side="left", fill="x", expand=True)
        ttk.Button(ab, text="Load the list", command=self.load_bibles).pack(side="left", padx=PAD)
        ttk.Checkbutton(ab, text="He, him, his for God in lower case", variable=self.var("lower_pronouns", tk.BooleanVar, True)
                        ).pack(side="left")
        self.credit = ttk.Label(f, foreground="#0645ad", cursor="hand2")
        self.credit.bind("<Button-1>", lambda e: open_path(self.credit.url) if getattr(self.credit, "url", "") else None)
        self._row(f, 4, "", ab)
        self.credit.grid(row=8, column=1, sticky="w")
        self.services_text = tk.Text(f, height=4, width=40, font=("Segoe UI", 10))
        self._row(f, 5, "Regular services", self.services_text, "One per line, e.g. Sunday Morning. Every sermon gets one "
                  "of these as a tag, or \"Other\".")
        self._row(f, 6, "Budget (US$)", ttk.Spinbox(f, from_=1, to=1000, increment=1, textvariable=self.var("budget"), width=8),
                  "Paid steps stop before total spending passes this. You can raise it at any time.")
        dates = ttk.Frame(f)
        ttk.Entry(dates, textvariable=self.var("date_from"), width=12).pack(side="left")
        ttk.Label(dates, text="  to  ").pack(side="left")
        ttk.Entry(dates, textvariable=self.var("date_to"), width=12).pack(side="left")
        self._row(f, 7, "Only recordings from", dates, "Optional, as 2024-01-01. Leave blank for all. Handy for "
                  "trying a year first.")
        ttk.Button(f, text="Save", command=self.save_settings).grid(row=9, column=1, sticky="w", pady=PAD * 2)
        return f

    def _show_apibible(self):
        choice = next((k for k, v in TRANSLATIONS.items() if v == self.tr_box.get()), "KJV")
        if choice == "API.Bible":
            self.apibible_frame.grid()
        else:
            self.apibible_frame.grid_remove()
        text, url = CREDITS.get("ESV" if choice == "ESV" else "API.Bible" if choice != "KJV" else "", ("", ""))
        self.credit.configure(text=text)
        self.credit.url = url

    def load_bibles(self):
        key = get_key("api.bible")
        if not key:
            messagebox.showinfo("API.Bible", "Save your API.Bible key on the API keys tab first.")
            return
        from .bible import list_bibles
        try:
            self.bibles = list_bibles(key)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("API.Bible", f"Couldn't load the list: {e}")
            return
        self.bible_box["values"] = [f"{b['abbreviation']} — {b['name']}" for b in self.bibles]
        if self.bibles:
            self.bible_box.current(0)

    def fill_settings(self):
        s = self.project.settings
        for k in ("book_title", "church", "pastor", "date_from", "date_to"):
            self.var(k).set(s.get(k, ""))
        self.var("budget").set(str(s.get("budget", 5.0)))
        self.tr_box.set(TRANSLATIONS.get(s["translation"] if s["translation"] in TRANSLATIONS else "KJV"))
        a = s["api_bible"]
        self.bibles = [{"id": a["bible_id"], "abbreviation": a["abbrev"], "name": a["name"]}] if a.get("bible_id") else []
        self.bible_box["values"] = [f"{b['abbreviation']} — {b['name']}" for b in self.bibles]
        if self.bibles:
            self.bible_box.current(0)
        self.var("lower_pronouns", tk.BooleanVar).set(bool(a.get("lowercase_deity_pronouns", True)))
        self._show_apibible()
        self.services_text.delete("1.0", "end")
        self.services_text.insert("1.0", "\n".join(s["services"]))
        w = s["whisper"]
        self.var("engine").set(w.get("engine", "faster-whisper"))
        self.var("device").set(w.get("device") or "auto")
        self.var("wmodel").set(w.get("model") or "large-v3-turbo")
        self.var("keep_audio", tk.BooleanVar).set(bool(w.get("keep_audio")))
        self.var("timezone").set(s["timezone"])
        self.var("min_minutes").set(str(s["min_minutes"]))
        self.occasions_text.delete("1.0", "end")
        self.occasions_text.insert("1.0", "\n".join(s["occasions"]))
        self.var("yt_cookies").set((s.get("youtube") or {}).get("cookies_from_browser", ""))

    def collect_settings(self) -> dict | None:
        """The window's values into settings.json. None (and a message) when something isn't valid."""
        s = self.project.settings
        for k in ("book_title", "church", "pastor"):
            s[k] = self.var(k).get().strip()
        for k in ("date_from", "date_to"):
            v = self.var(k).get().strip()
            if v and not (len(v) in (4, 7, 10) and v[:4].isdigit()):
                messagebox.showerror("Sermon Book", f"Write dates as 2024-01-01 (or just 2024): \"{v}\"")
                return None
            s[k] = v
        try:
            s["budget"] = float(self.var("budget").get())
            s["min_minutes"] = float(self.var("min_minutes").get())
        except ValueError:
            messagebox.showerror("Sermon Book", "The budget and the shortest recording must be numbers.")
            return None
        choice = next((k for k, v in TRANSLATIONS.items() if v == self.tr_box.get()), "KJV")
        s["translation"] = choice
        if choice == "API.Bible":
            i = self.bible_box.current()
            if i < 0 or not self.bibles:
                messagebox.showerror("Sermon Book", "Choose a translation from API.Bible (Load the list), or another "
                                     "translation.")
                return None
            b = self.bibles[i]
            s["api_bible"] = {"bible_id": b["id"], "abbrev": b["abbreviation"], "name": b["name"],
                              "lowercase_deity_pronouns": bool(self.var("lower_pronouns", tk.BooleanVar).get())}
        services = [x.strip() for x in self.services_text.get("1.0", "end").splitlines() if x.strip()]
        s["services"] = services or DEFAULTS["services"]
        occasions = [x.strip() for x in self.occasions_text.get("1.0", "end").splitlines() if x.strip()]
        s["occasions"] = occasions or DEFAULT_OCCASIONS
        s["timezone"] = self.var("timezone").get().strip() or "America/Chicago"
        w = s["whisper"]
        w["engine"] = self.var("engine").get()
        w["device"] = self.var("device").get()
        w["model"] = self.var("wmodel").get().strip() or "large-v3-turbo"
        w["keep_audio"] = bool(self.var("keep_audio", tk.BooleanVar).get())
        cookies = self.var("yt_cookies").get().strip()
        s["youtube"] = {**(s.get("youtube") or {}), "cookies_from_browser": cookies}
        self.project.save_settings(s)
        self.book_label.config(text=f"{s['book_title']}   ({self.project.root})")
        return s

    def save_settings(self):
        if self.project and self.collect_settings():
            messagebox.showinfo("Sermon Book", "Saved.")

    # --- 2 Recordings -------------------------------------------------------------------------------------------

    def _sources_tab(self):
        f = ttk.Frame(self.tabs, padding=PAD * 2)
        ttk.Label(f, text="Where are the sermons? Add one or more places. A podcast feed or the original audio gives "
                  "the best book.", wraplength=900).pack(anchor="w")
        cols = ("type", "where", "how", "church")
        t = ttk.Treeview(f, columns=cols, show="headings", height=8, selectmode="browse")
        for c, w, label in (("type", 140, "Kind"), ("where", 520, "Where"), ("how", 140, "Text from"), ("church", 180, "Church")):
            t.heading(c, text=label)
            t.column(c, width=w, stretch=c == "where")
        t.pack(fill="both", expand=True, pady=PAD)
        self.sources_tree = t
        b = ttk.Frame(f)
        b.pack(fill="x")
        ttk.Button(b, text="Add a podcast feed…", command=self.add_feed).pack(side="left")
        ttk.Button(b, text="Add a folder of audio…", command=lambda: self.add_folder("audio")).pack(side="left", padx=PAD)
        ttk.Button(b, text="Add a folder of transcripts…", command=lambda: self.add_folder("transcripts")).pack(side="left")
        ttk.Button(b, text="Add a YouTube channel…", command=self.add_youtube).pack(side="left", padx=PAD)
        ttk.Button(b, text="Remove", command=self.remove_source).pack(side="right")
        ttk.Button(b, text="Church…", command=self.source_church).pack(side="right", padx=PAD)
        ttk.Label(f, foreground="#666", wraplength=900, justify="left", text=(
            "Podcast feed: the RSS address from your sermon host (Logos Sermons, SermonAudio, Subsplash, Apple Podcasts…).\n"
            "Folder of audio: MP3, M4A, WAV and most other formats. A date in the file name (2024-03-17) is used as the "
            "sermon's date.\nFolder of transcripts: .txt, .docx, or caption files (.srt, .vtt), whose timings are kept "
            "for new captions.\nChurch: only when these sermons were preached somewhere other than the book's church."
        )).pack(anchor="w", pady=(PAD, 0))
        return f

    def fill_sources(self):
        t = self.sources_tree
        t.delete(*t.get_children())
        names = {"feed": "Podcast feed", "audio": "Folder of audio", "transcripts": "Folder of transcripts",
                 "youtube": "YouTube channel"}
        for i, src in enumerate(self.project.settings["sources"]):
            how = ("YouTube captions" if src.get("mode") == "captions" else "Whisper") if src["type"] == "youtube" else \
                ("the files" if src["type"] == "transcripts" else "Whisper")
            t.insert("", "end", iid=str(i), values=(names.get(src["type"], src["type"]), src.get("url") or src.get("path"),
                                                    how, src.get("church", "")))

    def _add_source(self, src: dict):
        s = self.project.settings
        if src in s["sources"]:
            return
        s["sources"].append(src)
        self.project.save_settings(s)
        self.fill_sources()

    def add_feed(self):
        url = simpledialog.askstring("Podcast feed", "The feed's address (starts with http):", parent=self)
        if url and url.strip().startswith("http"):
            self._add_source({"type": "feed", "url": url.strip()})

    def add_folder(self, kind: str):
        folder = filedialog.askdirectory(title="The folder of audio files" if kind == "audio" else "The folder of transcripts")
        if folder:
            self._add_source({"type": kind, "path": str(Path(folder).resolve())})

    def add_youtube(self):
        d = tk.Toplevel(self)
        d.title("YouTube channel")
        d.transient(self)
        d.grab_set()
        fr = ttk.Frame(d, padding=PAD * 2)
        fr.pack(fill="both", expand=True)
        ttk.Label(fr, text="The channel's address, e.g. https://www.youtube.com/@yourchurch").pack(anchor="w")
        url = tk.StringVar()
        ttk.Entry(fr, textvariable=url, width=60).pack(fill="x", pady=PAD)
        mode = tk.StringVar(value="audio")
        ttk.Radiobutton(fr, text="Download the audio and transcribe it with Whisper (recommended)", variable=mode,
                        value="audio").pack(anchor="w")
        ttk.Radiobutton(fr, text="Use YouTube's automatic captions (much faster, but a much worse book)",
                        variable=mode, value="captions").pack(anchor="w")
        ttk.Label(fr, foreground="#a33", wraplength=520, justify="left", text=(
            "YouTube's automatic captions drop and mishear words. In testing, only 49 of 397 caption-based sermons came "
            "through the checks complete, against nearly all from Whisper. Downloading from YouTube is also against its "
            "terms of service, and it asks for a sign-in after a few dozen downloads. A podcast feed or the original audio "
            "is better if you have one.")).pack(anchor="w", pady=PAD)

        def ok():
            u = url.get().strip()
            if u.startswith("http"):
                self._add_source({"type": "youtube", "url": u, "mode": mode.get()})
                d.destroy()
        b = ttk.Frame(fr)
        b.pack(fill="x")
        ttk.Button(b, text="Add", command=ok).pack(side="right")
        ttk.Button(b, text="Cancel", command=d.destroy).pack(side="right", padx=PAD)

    def _selected_source(self) -> int | None:
        sel = self.sources_tree.selection()
        return int(sel[0]) if sel else None

    def remove_source(self):
        i = self._selected_source()
        if i is None:
            return
        s = self.project.settings
        if messagebox.askyesno("Remove", "Remove this source? Sermons already transcribed from it are kept."):
            s["sources"].pop(i)
            self.project.save_settings(s)
            self.fill_sources()

    def source_church(self):
        i = self._selected_source()
        if i is None:
            return
        s = self.project.settings
        v = simpledialog.askstring("Church", "The church these sermons were preached at (blank = the book's church):",
                                   initialvalue=s["sources"][i].get("church", ""), parent=self)
        if v is not None:
            if v.strip():
                s["sources"][i]["church"] = v.strip()
            else:
                s["sources"][i].pop("church", None)
            self.project.save_settings(s)
            self.fill_sources()

    # --- 3 API keys ---------------------------------------------------------------------------------------------

    def _keys_tab(self):
        f = ttk.Frame(self.tabs, padding=PAD * 2)
        f.columnconfigure(2, weight=1)
        ttk.Label(f, wraplength=900, justify="left", text=(
            "Keys are kept in Windows Credential Manager (on a Mac, the Keychain), never in the book folder. "
            "Paste a key and press Save.")).grid(row=0, column=0, columnspan=5, sticky="w", pady=(0, PAD * 2))
        self.key_status = {}
        for r, (name, (label, hint, url)) in enumerate(KEY_INFO.items(), start=1):
            ttk.Label(f, text=label, font=("Segoe UI", 10, "bold")).grid(row=r * 2, column=0, sticky="w")
            st = ttk.Label(f, width=12)
            st.grid(row=r * 2, column=1, sticky="w")
            self.key_status[name] = st
            e = ttk.Entry(f, textvariable=self.var(f"key_{name}"), show="•")
            e.grid(row=r * 2, column=2, sticky="ew", padx=PAD)
            ttk.Button(f, text="Save", command=lambda n=name: self.save_key(n)).grid(row=r * 2, column=3)
            ttk.Button(f, text="Get a key", command=lambda u=url: webbrowser.open(u)).grid(row=r * 2, column=4, padx=(PAD, 0))
            ttk.Label(f, text=hint, foreground="#666").grid(row=r * 2 + 1, column=0, columnspan=5, sticky="w", pady=(0, PAD * 2))
        ttk.Label(f, foreground="#666", wraplength=900, justify="left", text=(
            "Anthropic: make an account at console.anthropic.com, add a few dollars of credit under Billing, then create "
            "a key under API keys. In testing, 690 sermons cost $13.24 in all.")).grid(row=9, column=0, columnspan=5, sticky="w")
        return f

    def fill_keys(self):
        for name, st in self.key_status.items():
            ok = bool(get_key(name))
            st.config(text="✓ saved" if ok else "not set", foreground="#2a7" if ok else "#a33")

    def save_key(self, name: str):
        v = self.var(f"key_{name}").get().strip()
        if not v:
            return
        try:
            set_key(name, v)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("API keys", f"Couldn't save the key: {e}")
            return
        self.var(f"key_{name}").set("")
        self.fill_keys()

    # --- 4 Run --------------------------------------------------------------------------------------------------

    def _run_tab(self):
        f = ttk.Frame(self.tabs, padding=PAD * 2)
        steps = ttk.Frame(f)
        steps.pack(fill="x")
        self.run_buttons = []
        for r, (title, text, cmd) in enumerate((
                ("Step 1", "Find the recordings, transcribe them with Whisper on this computer, and find where each "
                 "sermon starts and ends (about $0.001 a sermon).", self.step1),
                ("Step 2", "Check the Review tab: which recordings go in the book, titles, guest speakers.", self.goto_review),
                ("Step 3", "Edit the sermons (with the word and quotation checks), then build the book and caption "
                 "files. Shows the cost first.", self.step3))):
            btn = ttk.Button(steps, text=title, width=10, command=cmd)
            btn.grid(row=r, column=0, sticky="w", pady=3)
            ttk.Label(steps, text=text, wraplength=760).grid(row=r, column=1, sticky="w", padx=PAD)
            if cmd != self.goto_review:
                self.run_buttons.append(btn)
        bar = ttk.Frame(f)
        bar.pack(fill="x", pady=(PAD, 0))
        self.counts_label = ttk.Label(bar, text="")
        self.counts_label.pack(side="left")
        self.stop_btn = ttk.Button(bar, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side="right")
        ttk.Button(bar, text="Clean up downloads…", command=self.cleanup).pack(side="right", padx=PAD)
        ttk.Button(bar, text="Open the book folder", command=self.open_output).pack(side="right")
        self.progress = ttk.Progressbar(f, mode="determinate", value=0)
        self.progress.pack(fill="x", pady=PAD)
        logf = ttk.Frame(f)
        logf.pack(fill="both", expand=True)
        self.log = tk.Text(logf, height=16, wrap="word", font=("Consolas", 9), state="disabled", background="#fafafa")
        sb = ttk.Scrollbar(logf, command=self.log.yview)
        self.log.config(yscrollcommand=sb.set)
        self.log.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return f

    def write_log(self, s: str):
        self.log.config(state="normal")
        parts = s.split("\r")
        self.log.insert("end", parts[0])
        for p in parts[1:]:   # a progress bar redrawing its line
            self.log.delete("end-1c linestart", "end-1c")
            self.log.insert("end", p)
        if int(self.log.index("end-1c").split(".")[0]) > 5000:
            self.log.delete("1.0", "1000.0")
        self.log.see("end")
        self.log.config(state="disabled")

    def refresh_counts(self):
        p = self.project
        if not p:
            return

        def work():
            try:
                n = pipeline.counts(p)
            except Exception:  # noqa: BLE001 - counts are only a display
                return
            self.q.put(("counts", n))
        threading.Thread(target=work, daemon=True).start()

    def show_counts(self, n: dict):
        self.counts_label.config(text=(
            f"Recordings found: {n['found'] - n['skipped']}   Transcribed: {n['transcribed']}   "
            f"In the book: {n['included']}   Edited: {n['edited']}   Spent: ${n['spent']:.2f}"))

    def busy(self) -> bool:
        if self.worker and self.worker.is_alive():
            messagebox.showinfo("Sermon Book", "Something is already running. Wait for it, or press Stop.")
            return True
        return False

    def run(self, task, name: str):
        """Run task() in the background with its output in the log."""
        if not self.project or self.busy() or not self.collect_settings():
            return
        self.tabs.select(self.tab_run)
        control.STOP.clear()
        for b in self.run_buttons:
            b.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.progress.config(mode="indeterminate")
        self.progress.start(12)
        self.write_log(f"\n=== {name} ===\n")

        def body():
            out, err = sys.stdout, sys.stderr
            sys.stdout = sys.stderr = QueueWriter(self.q)
            try:
                task()
            except control.Stopped:
                print("\nStopped. Everything done so far is kept; press the same button to carry on.")
            except SystemExit as e:
                print(f"\n{e}")
                self.q.put(("error", str(e)))
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                self.q.put(("error", f"Something went wrong: {e}\n\nThe details are in the log."))
            finally:
                sys.stdout, sys.stderr = out, err
                self.q.put(("done", name))
        self.worker = threading.Thread(target=body, daemon=True)
        self.worker.start()

    def ask(self, question: str) -> bool:
        """Yes/no from the background thread (the dialog itself runs in the window's thread)."""
        box = {"event": threading.Event(), "answer": False}
        self.q.put(("ask", question, box))
        box["event"].wait()
        return box["answer"]

    def stop(self):
        control.STOP.set()
        self.write_log("\nStopping after the current step…\n")
        self.stop_btn.config(state="disabled")

    def _need_anthropic(self):
        if not get_key("anthropic"):
            self.q.put(("goto", "keys"))
            raise SystemExit("Add your Anthropic API key on the API keys tab, then press the button again. "
                             "Everything done so far is kept.")

    def step1(self):
        p = self.project

        def task():
            sources.scan(p)
            control.check()
            transcribe.transcribe(p)
            control.check()
            reqs, est = pipeline._pre_requests(p)
            if reqs:
                self._need_anthropic()
                _, cost = pipeline._price(len(reqs), est, None)
                if cost > 0.5 and not self.ask(f"Finding where each of {len(reqs)} sermons starts and ends will cost about "
                                               f"${cost:.2f}. Continue?"):
                    return
                pipeline.prepass(p, float(p.settings["budget"]))
            pipeline.write_review(p)
            print("\nStep 1 is done. Check the Review tab, then press Step 3.")
            self.q.put(("goto", "review"))
        self.run(task, "Step 1: find and transcribe")

    def step3(self):
        p = self.project

        def task():
            if not pipeline.read_review(p):
                raise SystemExit("Run Step 1 first: there is nothing to edit yet.")
            self._need_anthropic()
            if pipeline._pre_requests(p)[0]:   # transcripts that came in since step 1
                pipeline.prepass(p, float(p.settings["budget"]))
            e = pipeline.estimate(p)
            budget = float(p.settings["budget"])
            if e["edit_parts"] or e["meta"]:
                if e["spent"] + e["edit_cost"] > budget:
                    raise SystemExit(f"Editing what is left will cost about ${e['edit_cost']:.2f}, but the budget allows "
                                     f"${max(0, budget - e['spent']):.2f} more (${e['spent']:.2f} spent of ${budget:.2f}). "
                                     "Raise the budget on the Book tab and press Step 3 again.")
                big = e["edit_parts"] + e["meta"] > pipeline.DIRECT_MAX
                if not self.ask(
                        f"Editing {e['sermons']} sermon{'s' if e['sermons'] != 1 else ''} ({e['edit_parts']} parts) will "
                        f"cost about {pipeline.money(e['edit_cost'])}. So far ${e['spent']:.2f} has been spent.\n\n"
                        + ("This many go through Anthropic's Batch API at half price. Results can take a few hours; you "
                           "can close the window and press Step 3 again later to collect them.\n\n" if big else "")
                        + "Continue?"):
                    return
            if not pipeline.edit(p, budget):
                print("\nNot finished yet: press Step 3 again to carry on.")
                return
            out = pipeline.build(p)
            pipeline.make_captions(p)
            if out:
                self.q.put(("built", str(out)))
        self.run(task, "Step 3: edit and build")

    def open_output(self):
        if self.project:
            d = self.project.root / "output"
            open_path(str(d if d.exists() else self.project.root))

    def cleanup(self):
        if self.busy():
            return
        items = whisper_setup.downloads()
        audio = self.project.root / "audio" if self.project else None
        kept = [f for f in audio.glob("*") if f.is_file()] if audio and audio.is_dir() else []
        if not items and not kept:
            messagebox.showinfo("Clean up", "There is nothing to clean up.")
            return
        lines = [f"{what}: {size / 1e9:.1f} GB" for what, _, size in items]
        if kept:
            lines.append(f"Audio downloaded for this book: {sum(f.stat().st_size for f in kept) / 1e9:.1f} GB")
        if messagebox.askyesno("Clean up", "Remove these downloads?\n\n" + "\n".join(lines) + "\n\nTranscripts and the book "
                               "are kept. If you transcribe again later, Whisper is downloaded again."):
            freed = whisper_setup.cleanup(log=lambda *_: None)
            for f in kept:
                freed += f.stat().st_size
                f.unlink()
            messagebox.showinfo("Clean up", f"Freed {freed / 1e9:.1f} GB.")

    # --- 5 Review -----------------------------------------------------------------------------------------------

    def _review_tab(self):
        f = ttk.Frame(self.tabs, padding=PAD * 2)
        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Label(top, text="Show").pack(side="left")
        self.review_filter = ttk.Combobox(top, state="readonly", width=22,
                                          values=["Everything", "In the book", "Left out"])
        self.review_filter.current(0)
        self.review_filter.bind("<<ComboboxSelected>>", lambda e: self.fill_review())
        self.review_filter.pack(side="left", padx=PAD)
        self.review_count = ttk.Label(top, text="")
        self.review_count.pack(side="left")
        ttk.Button(top, text="Reload", command=self.load_review).pack(side="right")
        cols = ("inc", "date", "title", "passage", "type", "min", "source", "speaker", "tags", "gap", "note")
        mid = ttk.Frame(f)
        mid.pack(fill="both", expand=True, pady=PAD)
        t = ttk.Treeview(mid, columns=cols, show="headings", selectmode="browse")
        for c, w, label in (("inc", 40, "In"), ("date", 85, "Date"), ("title", 260, "Title"), ("passage", 140, "Passage"),
                            ("type", 120, "Kind"), ("min", 45, "Min"), ("source", 95, "Text"), ("speaker", 110, "Speaker"),
                            ("tags", 90, "Tags"), ("gap", 45, "Gap"), ("note", 150, "Note")):
            t.heading(c, text=label)
            t.column(c, width=w, stretch=c in ("title", "note"))
        t.tag_configure("out", foreground="#999")
        sb = ttk.Scrollbar(mid, command=t.yview)
        t.config(yscrollcommand=sb.set)
        t.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        t.bind("<<TreeviewSelect>>", lambda e: self.review_select())
        t.bind("<Double-1>", lambda e: self.toggle_include())
        self.review_tree = t

        ed = ttk.LabelFrame(f, text="The selected recording", padding=PAD)
        ed.pack(fill="x")
        ed.columnconfigure(1, weight=1)
        ed.columnconfigure(3, weight=1)
        ttk.Checkbutton(ed, text="In the book", variable=self.var("r_include", tk.BooleanVar, False)).grid(row=0, column=0, sticky="w")
        ttk.Button(ed, text="Open the recording", command=self.open_recording).grid(row=0, column=3, sticky="e")
        ttk.Label(ed, text="Title").grid(row=1, column=0, sticky="w")
        ttk.Entry(ed, textvariable=self.var("r_title")).grid(row=1, column=1, sticky="ew", padx=PAD, pady=2)
        ttk.Label(ed, text="Speaker").grid(row=1, column=2, sticky="w")
        ttk.Entry(ed, textvariable=self.var("r_speaker")).grid(row=1, column=3, sticky="ew", padx=PAD, pady=2)
        ttk.Label(ed, text="Extra tags").grid(row=2, column=0, sticky="w")
        ttk.Entry(ed, textvariable=self.var("r_tags")).grid(row=2, column=1, sticky="ew", padx=PAD, pady=2)
        ttk.Label(ed, text="Recording lost").grid(row=2, column=2, sticky="w")
        ttk.Combobox(ed, state="readonly", textvariable=self.var("r_gap"),
                     values=["", "the start of the sermon", "the end of the sermon"]).grid(row=2, column=3, sticky="ew", padx=PAD, pady=2)
        ttk.Button(ed, text="Apply", command=self.review_apply).grid(row=3, column=3, sticky="e", pady=(PAD, 0))
        ttk.Label(ed, foreground="#666", wraplength=640, justify="left", text=(
            "Title: blank for the title found automatically. Speaker: blank for the pastor; type a guest's name. "
            "Extra tags: separated by semicolons, e.g. Funeral; Revival. Double-click a row to put it in or leave it out."
        )).grid(row=3, column=0, columnspan=3, sticky="w", pady=(PAD, 0))
        return f

    GAPS = {"": "", "start": "the start of the sermon", "end": "the end of the sermon"}

    def load_review(self):
        if not self.project:
            return
        self.review_rows = pipeline.read_review(self.project)
        self.fill_review()

    def fill_review(self):
        t = self.review_tree
        t.delete(*t.get_children())
        show = self.review_filter.get()
        inc = 0
        for sid, r in self.review_rows.items():
            yes = r["include"].strip().lower() in ("yes", "y", "1", "x")
            inc += yes
            if (show == "In the book" and not yes) or (show == "Left out" and yes):
                continue
            kind = r["service_type"].replace("_or_", " / ").replace("_", " ")
            t.insert("", "end", iid=sid, tags=() if yes else ("out",), values=(
                "✓" if yes else "", r["date"], r["title"] or r["given_title"], r["passage"], kind, r["minutes"],
                r["source"], r["speaker"], r["tags"], r["gap"], r["note"]))
        self.review_count.config(text=f"{inc} of {len(self.review_rows)} recordings in the book" if self.review_rows
                                 else "Nothing yet: run Step 1 on the Run tab.")

    def _sel(self) -> dict | None:
        sel = self.review_tree.selection()
        return self.review_rows.get(sel[0]) if sel else None

    def review_select(self):
        r = self._sel()
        if not r:
            return
        self.var("r_include", tk.BooleanVar).set(r["include"].strip().lower() in ("yes", "y", "1", "x"))
        self.var("r_title").set(r["title"] or "")
        self.var("r_speaker").set(r["speaker"])
        self.var("r_tags").set(r["tags"])
        self.var("r_gap").set(self.GAPS.get(r["gap"].strip().lower(), ""))

    def _save_review(self, keep: str | None):
        pipeline.save_review(self.project, list(self.review_rows.values()))
        self.fill_review()
        if keep and self.review_tree.exists(keep):
            self.review_tree.selection_set(keep)
            self.review_tree.see(keep)

    def review_apply(self):
        r = self._sel()
        if not r:
            return
        r["include"] = "yes" if self.var("r_include", tk.BooleanVar).get() else "no"
        r["title"] = self.var("r_title").get().strip()
        r["speaker"] = self.var("r_speaker").get().strip()
        r["tags"] = self.var("r_tags").get().strip()
        r["gap"] = next((k for k, v in self.GAPS.items() if v == self.var("r_gap").get()), "")
        self._save_review(r["id"])

    def toggle_include(self):
        r = self._sel()
        if not r:
            return
        yes = r["include"].strip().lower() in ("yes", "y", "1", "x")
        r["include"] = "no" if yes else "yes"
        self._save_review(r["id"])
        self.review_select()

    def open_recording(self):
        r = self._sel()
        if not r:
            return
        item = self.project.catalog.get(r["id"], {})
        target = item.get("video") or item.get("link") or item.get("url") or item.get("path")
        if target:
            open_path(target)

    def goto_review(self):
        self.load_review()
        self.tabs.select(self.tab_review)

    # --- Advanced -----------------------------------------------------------------------------------------------

    def _advanced_tab(self):
        f = ttk.Frame(self.tabs, padding=PAD * 2)
        f.columnconfigure(1, weight=1)
        self._row(f, 0, "Whisper engine", ttk.Combobox(f, state="readonly", textvariable=self.var("engine"),
                                                       values=["faster-whisper", "whisper.cpp"]),
                  "faster-whisper unless you have a reason (whisper.cpp suits a Mac).")
        self._row(f, 1, "Run Whisper on", ttk.Combobox(f, state="readonly", textvariable=self.var("device"),
                                                       values=["auto", "cuda", "cpu"]),
                  "auto: the NVIDIA graphics card if there is one, else the processor.")
        self._row(f, 2, "Whisper model", ttk.Combobox(f, textvariable=self.var("wmodel"),
                                                      values=["large-v3-turbo", "medium.en", "small.en"]),
                  "large-v3-turbo is best. small.en is quicker on a slow computer but mishears more.")
        self._row(f, 3, "", ttk.Checkbutton(f, text="Keep downloaded audio", variable=self.var("keep_audio", tk.BooleanVar, False)))
        self._row(f, 4, "Time zone", ttk.Combobox(f, textvariable=self.var("timezone"), values=TIMEZONES),
                  "For YouTube upload times: a livestream after midnight belongs to the day before.")
        self._row(f, 5, "Skip recordings shorter than", ttk.Spinbox(f, from_=0, to=120, textvariable=self.var("min_minutes"), width=6),
                  "Minutes. Leaves out clips and announcements.")
        self.occasions_text = tk.Text(f, height=6, width=40, font=("Segoe UI", 10))
        self._row(f, 6, "Occasions", self.occasions_text, "One per line. Sermons preached for one of these get it as a tag.")
        self._row(f, 7, "YouTube sign-in from", ttk.Combobox(f, textvariable=self.var("yt_cookies"),
                                                             values=["", "firefox", "chrome", "edge", "brave"]),
                  "Only if YouTube asks for a sign-in: the browser you're signed in to YouTube with.")
        b = ttk.Frame(f)
        b.grid(row=8, column=1, sticky="w", pady=PAD * 2)
        ttk.Button(b, text="Save", command=self.save_settings).pack(side="left")
        ttk.Button(b, text="Series rules…", command=self.edit_series).pack(side="left", padx=PAD)
        ttk.Button(b, text="Download Whisper now", command=self.setup_whisper).pack(side="left")
        return f

    def edit_series(self):
        f = self.project.root / "series.txt"
        d = tk.Toplevel(self)
        d.title("Series rules")
        d.transient(self)
        ttk.Label(d, padding=PAD, wraplength=640, justify="left", text=(
            "Optional. Series are normally read from what the preacher says. To set them by date, add lines like:\n"
            "rule: Luke | 2019-01-06 | 2020-03-15 | Luke | service=Sunday Morning\n"
            "rule: The Fruit of the Spirit | 2025-01-05 | 2025-04-27 | * | title~fruit\n"
            "alias: Gospel of Luke => Luke\n"
            "(name | first date | last date | books of the main passage, OT, or * | conditions). See the README."
        )).pack(anchor="w")
        txt = tk.Text(d, width=90, height=16, font=("Consolas", 10))
        txt.pack(fill="both", expand=True, padx=PAD)
        if f.exists():
            txt.insert("1.0", f.read_text(encoding="utf-8"))

        def save():
            f.write_text(txt.get("1.0", "end").rstrip() + "\n", encoding="utf-8")
            d.destroy()
        ttk.Button(d, text="Save", command=save).pack(anchor="e", padx=PAD, pady=PAD)

    def setup_whisper(self):
        p = self.project

        def task():
            w = p.settings["whisper"]
            if w["engine"] == "whisper.cpp":
                print("whisper.cpp ready: {} {}".format(*whisper_setup.ensure_cpp(w)))
                return
            transcribe._fw_model(w.get("model") or whisper_setup.FW_MODEL, w, print)
            on = "the graphics card" if any(k[1] == "cuda" for k in transcribe._FW) else "the processor"
            print(f"Whisper is ready, on {on}.")
        self.run(task, "Download Whisper")

    # --- the event loop -----------------------------------------------------------------------------------------

    def _tab_changed(self, _e=None):
        if self.project and self.tabs.select() == str(self.tab_review):
            self.load_review()

    def _poll(self):
        try:
            while True:
                msg = self.q.get_nowait()
                kind = msg[0]
                if kind == "log":
                    self.write_log(msg[1])
                elif kind == "counts":
                    self.show_counts(msg[1])
                elif kind == "ask":
                    msg[2]["answer"] = messagebox.askyesno("Sermon Book", msg[1])
                    msg[2]["event"].set()
                elif kind == "error":
                    messagebox.showerror("Sermon Book", msg[1])
                elif kind == "goto":
                    {"review": self.goto_review, "keys": lambda: self.tabs.select(self.tab_keys)}[msg[1]]()
                elif kind == "built":
                    if messagebox.askyesno("Sermon Book", "Your book is ready:\n" + msg[1] + "\n\nIn Logos: Tools → Personal "
                                           "Books → Add book, type Monograph, add this file, then Build book.\n\n"
                                           "Open the folder now?"):
                        open_path(str(Path(msg[1]).parent))
                elif kind == "done":
                    self.progress.stop()
                    self.progress.config(mode="determinate", value=0)
                    self.stop_btn.config(state="disabled")
                    for b in self.run_buttons:
                        b.config(state="normal")
                    self.load_review()
                    self.refresh_counts()
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def on_close(self):
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno("Sermon Book", "Something is still running. Close anyway? Everything done so far "
                                       "is kept, and the same button carries on next time."):
                return
            control.STOP.set()
        self.destroy()


def main() -> int:
    # A windowed program (the .exe) has no console: stdout and stderr are None, and a library that writes a
    # progress bar or a warning to them would fail. Between runs their text goes nowhere; during a run, the log.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115 - for the life of the program
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if os.name == "nt":
        try:   # sharp text on high-DPI screens
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            pass
    App().mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
