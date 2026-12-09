"""A project: one folder holding a book's settings, catalog of sermons, and every intermediate result.

    settings.json     what the user chose (sources, preacher, translation, services, ...)
    sermons.json      the catalog: every recording or transcript found in the sources
    transcripts/      {id}.json: text, and timed segments where there are timings
    pre/              {id}.json: the pre-pass (sermon or not, start and end, passage, title)
    review.csv        what goes in the book; the user edits it
    edits/            {id}.json: edited parts, keyed by the md5 of each part
    meta/             {id}.json: title, series, speaker, topics, service, occasions
    captions/         {id}.srt / .vtt / .txt
    output/           the book (.docx), preview.md, report.md
    spend.json        every paid call; batches.json: batches not yet collected
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import bible

DEFAULT_OCCASIONS = ["Christmas", "Easter", "Palm Sunday", "Good Friday", "Communion", "Baptism", "Thanksgiving",
                     "Mother's Day", "Father's Day", "Memorial Day", "Independence Day", "Veterans Day", "New Year",
                     "Missions", "Revival", "Homecoming", "Funeral", "Wedding", "Graduation", "Ordination",
                     "Church Anniversary"]

DEFAULTS = {
    "book_title": "Sermons",
    "church": "",
    "pastor": "",
    "translation": "KJV",                  # KJV | ESV | API.Bible
    "api_bible": {"bible_id": "", "abbrev": "", "name": "", "lowercase_deity_pronouns": True},
    "services": ["Sunday Morning", "Sunday Evening", "Wednesday Evening"],
    "occasions": DEFAULT_OCCASIONS,
    "timezone": "America/Chicago",         # for YouTube upload times
    "min_minutes": 10,                     # shorter recordings are skipped when scanning
    "date_from": "",                       # only recordings from this date on (YYYY-MM-DD; blank = all)
    "date_to": "",                         # ... and up to this date
    "budget": 5.0,                         # US$: paid steps stop before total spending passes this
    "model": "claude-haiku-5-5",
    "edit_effort": "medium",
    "whisper": {
        "engine": "faster-whisper",        # faster-whisper | whisper.cpp | none
        "model": "large-v3-turbo",         # faster-whisper model name (whisper.cpp: a ggml file; blank = downloaded)
        "device": "auto",                  # auto (the NVIDIA card if there is one) | cuda | cpu
        "compute_type": "",                # blank: int8_float16 on the card, int8 on the CPU
        "binary": "",                      # whisper.cpp only: whisper-cli (blank = downloaded)
        "prompt": "A sermon at a church. Scripture readings such as Romans 8:28, 1 Corinthians 13:4-7, "
                  "Psalm 23, and John 3:16. Amen.",
        "keep_audio": False,
    },
    "sources": [],
    "books": ["logos"],                    # what build writes: "logos" (the Personal Book) and/or "print"
    "print": {                             # the print book (sermonbook print)
        "trim": "6x9",                     # inches: 5x8 | 5.25x8 | 5.5x8.5 | 6x9
        "font": "Palatino Linotype",       # installed, and allowed to be embedded in a PDF
        "size": 10.5,                      # points
        "copyright": "",                   # blank: "Copyright © {year} {pastor}. All rights reserved."
        "copyright_year": "",              # blank: the year of the last sermon
        "scripture_notice": "",            # blank: the translation's own notice
        "isbn": "",
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path: Path, data) -> None:
    """Write atomically, so an interrupted run never leaves half a file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# --- Keys: Windows Credential Manager (keyring), else environment variables ---------------------------

KEYS = {"anthropic": "ANTHROPIC_API_KEY", "esv": "ESV_API_KEY", "api.bible": "API_BIBLE_KEY"}


def get_key(name: str) -> str:
    env = os.environ.get(KEYS[name], "")
    if env:
        return env
    try:
        import keyring
        return keyring.get_password("sermon-book", name) or ""
    except Exception:  # noqa: BLE001 - no keyring backend: environment variables only
        return ""


def set_key(name: str, value: str) -> None:
    import keyring
    keyring.set_password("sermon-book", name, value)


@dataclass
class Project:
    root: Path

    def __post_init__(self):
        self.root = Path(self.root).resolve()

    def path(self, *parts: str) -> Path:
        p = self.root.joinpath(*parts)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def settings(self) -> dict:
        return _merge(DEFAULTS, read_json(self.root / "settings.json", {}))

    def save_settings(self, s: dict) -> None:
        write_json(self.root / "settings.json", s)

    @property
    def catalog(self) -> dict:
        return read_json(self.root / "sermons.json", {})

    def save_catalog(self, c: dict) -> None:
        write_json(self.root / "sermons.json", dict(sorted(c.items(), key=lambda kv: kv[1].get("date", ""))))

    def transcript(self, sid: str) -> dict | None:
        return read_json(self.root / "transcripts" / f"{sid}.json")

    def pre(self, sid: str) -> dict | None:
        return read_json(self.root / "pre" / f"{sid}.json")

    def meta(self, sid: str) -> dict | None:
        return read_json(self.root / "meta" / f"{sid}.json")

    def translation(self) -> bible.Translation:
        s = self.settings
        t = s["translation"].upper()
        if t in bible.SHARED:   # your own key if you saved one, else the shared service
            if t == "ESV" and get_key("esv"):
                return bible.Esv(get_key("esv"))
            name, lower, bible_id = bible.SHARED[t]
            if bible_id and get_key("api.bible"):
                return bible.ApiBible(get_key("api.bible"), bible_id, t, name, lower)
            return bible.Shared(t)
        if t in ("API.BIBLE", "APIBIBLE"):
            key, a = get_key("api.bible"), s["api_bible"]
            if not key or not a.get("bible_id"):
                raise SystemExit("API.Bible needs your key (sermonbook key api.bible) and a bible_id in settings.json "
                                 "(sermonbook bibles lists them)")
            return bible.ApiBible(key, a["bible_id"], a.get("abbrev") or "", a.get("name") or "",
                                  bool(a.get("lowercase_deity_pronouns", True)))
        return bible.Translation()
