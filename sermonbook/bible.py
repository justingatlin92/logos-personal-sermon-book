"""Bible books, references, and the quotation check against a translation.

Translations: the KJV is built in (public domain). Others come from an online service with the user's
own key, fetched only to check a quotation and never stored or written into the book:
  - ESV: api.esv.org (free for non-commercial use; register a key at api.esv.org)
  - API.Bible: rest.api.bible (which translations a key can read depends on each publisher's licence)
"""
from __future__ import annotations

import gzip
import json
import re
import threading
import time
import urllib.parse
import urllib.request
from functools import lru_cache
from importlib import resources

BOOKS = ["Genesis", "Exodus", "Leviticus", "Numbers", "Deuteronomy", "Joshua", "Judges", "Ruth", "1 Samuel", "2 Samuel",
         "1 Kings", "2 Kings", "1 Chronicles", "2 Chronicles", "Ezra", "Nehemiah", "Esther", "Job", "Psalms", "Proverbs",
         "Ecclesiastes", "Song of Solomon", "Isaiah", "Jeremiah", "Lamentations", "Ezekiel", "Daniel", "Hosea", "Joel",
         "Amos", "Obadiah", "Jonah", "Micah", "Nahum", "Habakkuk", "Zephaniah", "Haggai", "Zechariah", "Malachi",
         "Matthew", "Mark", "Luke", "John", "Acts", "Romans", "1 Corinthians", "2 Corinthians", "Galatians", "Ephesians",
         "Philippians", "Colossians", "1 Thessalonians", "2 Thessalonians", "1 Timothy", "2 Timothy", "Titus", "Philemon",
         "Hebrews", "James", "1 Peter", "2 Peter", "1 John", "2 John", "3 John", "Jude", "Revelation"]

# USFM codes, for API.Bible passage ids ("JHN.3.16-JHN.3.18")
USFM = ["GEN", "EXO", "LEV", "NUM", "DEU", "JOS", "JDG", "RUT", "1SA", "2SA", "1KI", "2KI", "1CH", "2CH", "EZR", "NEH",
        "EST", "JOB", "PSA", "PRO", "ECC", "SNG", "ISA", "JER", "LAM", "EZK", "DAN", "HOS", "JOL", "AMO", "OBA", "JON",
        "MIC", "NAM", "HAB", "ZEP", "HAG", "ZEC", "MAL", "MAT", "MRK", "LUK", "JHN", "ACT", "ROM", "1CO", "2CO", "GAL",
        "EPH", "PHP", "COL", "1TH", "2TH", "1TI", "2TI", "TIT", "PHM", "HEB", "JAS", "1PE", "2PE", "1JN", "2JN", "3JN",
        "JUD", "REV"]

_ALIASES = {"Psalm": "Psalms", "Song of Songs": "Song of Solomon", "Revelations": "Revelation"}


def parse_ref(ref: str) -> tuple[str, int, int, int] | None:
    """"Hebrews 13:5", "Revelation 21:3-5", "Psalm 23" -> (book, chapter, from, to) or None."""
    m = re.match(r"^\s*((?:[123]\s*)?[A-Za-z][A-Za-z ]*?)\s+(\d+)(?::(\d+)(?:\s*[-–]\s*(?:\d+:)?(\d+))?)?\s*$", ref)
    if not m:
        return None
    book = re.sub(r"\s+", " ", m.group(1).strip())
    book = _ALIASES.get(book, book)
    if book not in BOOKS:
        return None
    frm = int(m.group(3)) if m.group(3) else 1
    to = int(m.group(4)) if m.group(4) else (frm if m.group(3) else 200)
    return book, int(m.group(2)), frm, max(frm, to)


def format_passage(p: dict) -> str:
    s = int(p["verse_start"])
    e = max(s, int(p["verse_end"]))
    return f"{p['book']} {p['chapter']}:{s}" + (f"-{e}" if e > s else "")


# --- Translations ---------------------------------------------------------------------------------------

@lru_cache(maxsize=1)
def kjv() -> dict[str, str]:
    with resources.files("sermonbook.data").joinpath("kjv.json.gz").open("rb") as f:
        return json.loads(gzip.decompress(f.read()).decode("utf-8"))


class Translation:
    """Verse text for the quotation check. `name` is how the prompts name it ("King James Version")."""
    abbrev = "KJV"
    name = "King James Version"
    lowercase_deity_pronouns = True   # "he, him, his" for God, as the KJV prints them

    def verses(self, book: str, chapter: int, frm: int, to: int) -> str:
        k = kjv()
        return " ".join(k.get(f"{book} {chapter}:{v}", "") for v in range(frm, to + 1))


class _Throttled(Translation):
    """An online translation: one request at a time, no faster than `per_minute`."""
    per_minute = 60

    def __init__(self):
        self._lock = threading.Lock()
        self._last = 0.0
        self._memo: dict[str, str] = {}   # this run only; never written to disk

    def _get(self, url: str, headers: dict) -> dict:
        with self._lock:
            wait = 60 / self.per_minute - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
        req = urllib.request.Request(url, headers={"User-Agent": "sermon-book", **headers})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))

    def verses(self, book: str, chapter: int, frm: int, to: int) -> str:
        key = f"{book} {chapter}:{frm}-{to}"
        if key not in self._memo:
            try:
                self._memo[key] = self._fetch(book, chapter, frm, to)
            except Exception:  # noqa: BLE001 - a quotation that can't be checked is left unconfirmed
                self._memo[key] = ""
        return self._memo[key]

    def _fetch(self, book: str, chapter: int, frm: int, to: int) -> str:
        raise NotImplementedError


class Esv(_Throttled):
    abbrev = "ESV"
    name = "English Standard Version"
    lowercase_deity_pronouns = True

    def __init__(self, key: str):
        super().__init__()
        self.key = key

    def _fetch(self, book, chapter, frm, to):
        q = urllib.parse.urlencode({
            "q": f"{book} {chapter}:{frm}-{to}", "include-passage-references": "false",
            "include-verse-numbers": "false", "include-first-verse-numbers": "false", "include-footnotes": "false",
            "include-footnote-body": "false", "include-headings": "false", "include-short-copyright": "false",
            "include-copyright": "false"})
        data = self._get(f"https://api.esv.org/v3/passage/text/?{q}", {"Authorization": f"Token {self.key}"})
        return " ".join(data.get("passages") or [])


class ApiBible(_Throttled):
    """A translation from API.Bible. `bible_id` is the id from its list of Bibles (see `list_bibles`)."""

    def __init__(self, key: str, bible_id: str, abbrev: str, name: str, lowercase_deity_pronouns: bool = True,
                 base: str = "https://rest.api.bible/v1"):
        super().__init__()
        self.key, self.bible_id, self.base = key, bible_id, base
        self.abbrev, self.name, self.lowercase_deity_pronouns = abbrev, name, lowercase_deity_pronouns

    def _fetch(self, book, chapter, frm, to):
        code = USFM[BOOKS.index(book)]
        pid = f"{code}.{chapter}.{frm}-{code}.{chapter}.{to}"
        q = urllib.parse.urlencode({"content-type": "text", "include-notes": "false", "include-titles": "false",
                                    "include-chapter-numbers": "false", "include-verse-numbers": "false"})
        data = self._get(f"{self.base}/bibles/{self.bible_id}/passages/{pid}?{q}", {"api-key": self.key})
        return (data.get("data") or {}).get("content", "")


def list_bibles(key: str, language: str = "eng", base: str = "https://rest.api.bible/v1") -> list[dict]:
    """The Bibles an API.Bible key can read: [{id, abbreviation, name}]."""
    req = urllib.request.Request(f"{base}/bibles?language={language}", headers={"api-key": key, "User-Agent": "sermon-book"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read().decode("utf-8")).get("data", [])
    return [{"id": b["id"], "abbreviation": b.get("abbreviationLocal") or b.get("abbreviation"), "name": b.get("nameLocal") or b.get("name")}
            for b in data]


@lru_cache(maxsize=None)
def chapter_length(book: str, chapter: int) -> int:
    """Verses in a chapter (KJV versification); 0 for a chapter that doesn't exist."""
    k, v = kjv(), 0
    while f"{book} {chapter}:{v + 1}" in k:
        v += 1
    return v


# --- The quotation check -------------------------------------------------------------------------------

def quote_verified(quote: str, ref: str, tr: Translation) -> bool:
    """True when the quoted words are found in the cited verses (one verse of slack each side): at least 60%
    of its words of three or more letters, 75% for a quotation shorter than eight such words."""
    p = parse_ref(ref)
    if not p:
        return False
    book, ch, frm, to = p
    last = chapter_length(book, ch)
    if not last:
        return False
    text = tr.verses(book, ch, min(last, max(1, frm - 1)), min(last, to + 1))
    pool = set(re.findall(r"[^\W\d_]+", text.lower()))
    words = [w for w in re.findall(r"[^\W\d_]+", quote.lower()) if len(w.encode("utf-8")) >= 3]
    if len(words) < 3 or not pool:
        return False
    hits = sum(1 for w in words if w in pool)
    return hits / len(words) >= (0.75 if len(words) < 8 else 0.6)
