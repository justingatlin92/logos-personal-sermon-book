"""Bible books, references, and the quotation check against a translation.

Translations: the KJV is built in (public domain). Others are read from an online service a chapter at a time,
only to check quotations; the text is never stored or written into the book:
  - the ESV, NASB 1995, NIV and NLT through the shared service (no key needed; daily and monthly limits)
  - the ESV with your own key from api.esv.org (free for non-commercial use)
  - any translation your own API.Bible key can read (rest.api.bible), including those four
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from functools import lru_cache
from importlib import resources

from . import __version__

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


ONE_CHAPTER = {"Obadiah", "Philemon", "2 John", "3 John", "Jude"}


def parse_ref(ref: str) -> tuple[str, int, int, int] | None:
    """"Hebrews 13:5", "Revelation 21:3-5", "Psalm 23" -> (book, chapter, from, to) or None. A book of one
    chapter is cited by verse: "Jude 24", "Jude 24-25" -> ("Jude", 1, 24, 25)."""
    m = re.match(r"^\s*((?:[123]\s*)?[A-Za-z][A-Za-z ]*?)\s+(\d+)(?::(\d+)(?:\s*[-–]\s*(?:\d+:)?(\d+))?"
                 r"|\s*[-–]\s*(\d+))?\s*$", ref)
    if not m:
        return None
    book = re.sub(r"\s+", " ", m.group(1).strip())
    book = _ALIASES.get(book, book)
    if book not in BOOKS:
        return None
    if book in ONE_CHAPTER and not m.group(3) and (m.group(2) != "1" or m.group(5)):
        frm = int(m.group(2))
        return book, 1, frm, max(frm, int(m.group(5) or frm))
    if m.group(5):   # "John 3-4": chapters, which the check doesn't take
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
    online = False
    source = ""                       # where the text comes from, for the log
    unavailable = ""                  # why some text couldn't be had this run ("" when it all could)

    def verses(self, book: str, chapter: int, frm: int, to: int) -> str | None:
        """The verses' text; None when it can't be had now (an online service is down or at its limit)."""
        k = kjv()
        return " ".join(k.get(f"{book} {chapter}:{v}", "") for v in range(frm, to + 1))


def numbered(text: str) -> dict[int, str]:
    """"[1] In the beginning ... [2] ..." -> {1: "In the beginning ...", 2: ...}"""
    parts = re.split(r"\[(\d+)\]", text)
    out = {}
    for i in range(1, len(parts) - 1, 2):
        v = re.sub(r"\s+", " ", parts[i + 1]).strip()
        if int(parts[i]) > 0 and v:
            out[int(parts[i])] = v
    return out


class _Online(Translation):
    """A translation read a chapter at a time from a web service: one request at a time, no faster than
    `per_minute`. Chapters are kept for this run only; nothing is written to disk."""
    online = True
    per_minute = 60

    def __init__(self):
        self._lock = threading.Lock()
        self._last = 0.0
        self._chapters: dict[tuple[str, int], dict[int, str] | None] = {}

    def _get(self, url: str, headers: dict) -> dict:
        with self._lock:
            wait = 60 / self.per_minute - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
        req = urllib.request.Request(url, headers={"User-Agent": f"sermon-book/{__version__}", **headers})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))

    def verses(self, book: str, chapter: int, frm: int, to: int) -> str | None:
        if (book, chapter) not in self._chapters:
            if self.unavailable and self.give_up:
                return None
            try:
                self._chapters[book, chapter] = self._chapter(book, chapter) or None
            except urllib.error.HTTPError as e:   # 404: no such chapter in this translation, so no such verses
                self._chapters[book, chapter] = {} if e.code == 404 else None
                if e.code != 404:
                    self._failed(e)
            except Exception as e:  # noqa: BLE001 - a quotation that can't be checked now is checked next time
                self._chapters[book, chapter] = None
                self.unavailable = f"{self.source} did not answer ({e})"
        ch = self._chapters[book, chapter]
        return None if ch is None else " ".join(ch.get(v, "") for v in range(frm, to + 1))

    give_up = False   # set when the service says no more today: later chapters aren't asked for

    def _failed(self, e: urllib.error.HTTPError) -> None:
        self.unavailable = f"{self.source} answered {e.code} {e.reason}"
        if e.code in (401, 403, 429):
            self.give_up = True

    def _chapter(self, book: str, chapter: int) -> dict[int, str]:
        raise NotImplementedError


class Esv(_Online):
    """The ESV with your own key from api.esv.org."""
    abbrev = "ESV"
    name = "English Standard Version"
    lowercase_deity_pronouns = True
    source = "the ESV API (your key)"

    def __init__(self, key: str):
        super().__init__()
        self.key = key

    def _chapter(self, book, chapter):
        q = urllib.parse.urlencode({   # "Obadiah 1" would be verse 1: a one-chapter book is asked for by name
            "q": book if book in ONE_CHAPTER else f"{book} {chapter}", "include-passage-references": "false",
            "include-verse-numbers": "true", "include-first-verse-numbers": "true", "include-footnotes": "false",
            "include-footnote-body": "false", "include-headings": "false", "include-short-copyright": "false",
            "include-copyright": "false"})
        data = self._get(f"https://api.esv.org/v3/passage/text/?{q}", {"Authorization": f"Token {self.key}"})
        return numbered(" ".join(data.get("passages") or []))


class ApiBible(_Online):
    """A translation from API.Bible with your own key. `bible_id` is the id from its list (see `list_bibles`)."""

    def __init__(self, key: str, bible_id: str, abbrev: str, name: str, lowercase_deity_pronouns: bool = True,
                 base: str = "https://rest.api.bible/v1"):
        super().__init__()
        self.key, self.bible_id, self.base = key, bible_id, base
        self.abbrev, self.name, self.lowercase_deity_pronouns = abbrev, name, lowercase_deity_pronouns
        self.source = "API.Bible (your key)"

    def _chapter(self, book, chapter):
        q = urllib.parse.urlencode({"content-type": "text", "include-notes": "false", "include-titles": "false",
                                    "include-chapter-numbers": "false", "include-verse-numbers": "true",
                                    "include-verse-spans": "false"})
        cid = f"{USFM[BOOKS.index(book)]}.{chapter}"
        data = self._get(f"{self.base}/bibles/{self.bible_id}/chapters/{cid}?{q}", {"api-key": self.key})
        return numbered((data.get("data") or {}).get("content", ""))


# Offered with no key of your own, through the shared service; with your own key, straight from the publisher's
# service. {abbrev: (name, he/him/his for God in lower case, API.Bible id)}
SHARED = {
    "ESV": ("English Standard Version", True, ""),
    "NASB": ("New American Standard Bible 1995", False, "b8ee27bcd1cae43a-01"),
    "NIV": ("New International Version", True, "78a9f6124f344018-01"),
    "NLT": ("New Living Translation", True, "d6e14a625393b4da-01"),
}
RELAY = "https://alvinmbc.com/study-bible/api/relay.php"


class Shared(_Online):
    """The ESV, NASB, NIV or NLT through the shared service (no key needed). It has daily and monthly limits;
    when one is reached, the quotations it couldn't check are checked at a later build."""
    per_minute = 40

    def __init__(self, abbrev: str, url: str = RELAY):
        super().__init__()
        self.abbrev, self.url = abbrev, url
        self.name, self.lowercase_deity_pronouns, _ = SHARED[abbrev]
        self.source = "the shared Bible service"

    def _chapter(self, book, chapter):
        q = urllib.parse.urlencode({"t": self.abbrev, "book": book, "chapter": chapter})
        for _ in range(3):
            try:
                data = self._get(f"{self.url}?{q}", {})
                return {int(k): v for k, v in (data.get("verses") or {}).items()}
            except urllib.error.HTTPError as e:
                wait = int(e.headers.get("Retry-After") or 0)
                if e.code != 429 or wait > 90:
                    if e.code == 429:   # a daily or monthly limit
                        try:
                            msg = json.loads(e.read().decode("utf-8")).get("error", "")
                        except Exception:  # noqa: BLE001
                            msg = ""
                        self.unavailable = msg or "the shared Bible service reached its limit"
                        self.give_up = True
                        return {}
                    raise
                time.sleep(wait)   # busy for a minute
        return {}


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

def quote_verified(quote: str, ref: str, tr: Translation, verdicts: dict | None = None) -> bool | None:
    """True when the quoted words are found in the cited verses (one verse of slack each side): at least 60%
    of its words of three or more letters, 75% for a quotation shorter than eight such words. None when the
    verses can't be had now (an online service is down or at its limit).

    `verdicts` remembers the answers for an online translation, so a later build asks only about the
    quotations it couldn't check: {key: true|false}, the key a hash of translation, reference and quotation.
    Bible text is never kept."""
    p = parse_ref(ref)
    if not p:
        return False
    book, ch, frm, to = p
    last = chapter_length(book, ch)
    if not last:
        return False
    key = hashlib.sha1(f"{tr.abbrev}|{ref.strip()}|{quote}".encode("utf-8")).hexdigest()[:20]
    if verdicts is not None and key in verdicts:
        return verdicts[key]
    text = tr.verses(book, ch, min(last, max(1, frm - 1)), min(last, to + 1))
    if text is None:
        return None
    pool = set(re.findall(r"[^\W\d_]+", text.lower()))
    words = [w for w in re.findall(r"[^\W\d_]+", quote.lower()) if len(w.encode("utf-8")) >= 3]
    ok = bool(len(words) >= 3 and pool
              and sum(1 for w in words if w in pool) / len(words) >= (0.75 if len(words) < 8 else 0.6))
    if verdicts is not None and tr.online:
        verdicts[key] = ok
    return ok
