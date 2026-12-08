"""Text helpers: sentences, parts, halves, anchors and trimming a service to the sermon.

Lengths are measured in UTF-8 bytes, as the original PHP did, so a transcript is cut into exactly the
same parts and a part's cache key (md5 of its bytes) is stable across versions.
"""
from __future__ import annotations

import hashlib
import re

CHUNK = 7000  # bytes of transcript per edit request

_WS = "[ \t\n\r\f\v]"  # ASCII whitespace, as PCRE's \s without the UCP flag
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def blen(s: str) -> int:
    return len(s.encode("utf-8"))


def md5(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def php_trim(s: str) -> str:
    return s.strip(" \t\n\r\0\x0b")


def sentences(text: str) -> list[str]:
    """Split into sentences, keeping every character (joined back with single spaces)."""
    text = php_trim(re.sub(_WS + "+", " ", text))
    out, start = [], 0
    for m in re.finditer(r"[.!?…][\"”’]?(" + _WS + r"+)(?=[\"“‘(]?[A-Z0-9])", text):
        out.append(text[start:m.start(1)])
        start = m.end(1)
    out.append(text[start:])
    return out


def _bcut(s: str, limit: int) -> tuple[str, str]:
    """PHP: $cut = strrpos(substr($s, 0, limit), ' ') ?: limit; [substr(0, cut), ltrim(substr(cut))]."""
    b = s.encode("utf-8")
    cut = b[:limit].rfind(b" ")
    if cut <= 0:
        cut = limit
    return b[:cut].decode("utf-8", "replace"), b[cut:].decode("utf-8", "replace").lstrip(" \t\n\r\0\x0b")


def chunks(text: str, size: int = CHUNK) -> list[str]:
    """Parts of about `size` bytes, cut at sentence ends (or at a space inside a run-on)."""
    pieces = []
    for s in sentences(text):
        while blen(s) > size:
            head, s = _bcut(s, size)
            pieces.append(head)
        pieces.append(s)
    out, cur = [], ""
    for p in pieces:
        if cur != "" and blen(cur) + blen(p) + 1 > size:
            out.append(cur)
            cur = ""
        cur = p if cur == "" else f"{cur} {p}"
    if cur != "":
        out.append(cur)
    if len(out) > 1 and blen(out[-1]) < size / 4:  # avoid a tiny last part
        last = out.pop()
        out[-1] += f" {last}"
    return out


def halves(text: str) -> tuple[str, str]:
    """Cut a part into two halves at the sentence end (or space) nearest the middle."""
    b = text.encode("utf-8")
    mid = len(b) // 2
    best = None
    for m in re.finditer(rb"[.!?](?:\"|\xe2\x80\x9d|\xe2\x80\x99)?[ \t\n\r\f\v]", b):
        cut = m.end()
        if best is None or abs(cut - mid) < abs(best - mid):
            best = cut
    if best is None or abs(best - mid) > len(b) / 4:
        best = b[:mid].rfind(b" ")
        if best <= 0:
            best = mid
    dec = lambda x: php_trim(x.decode("utf-8", "replace"))  # noqa: E731
    return dec(b[:best]), dec(b[best:])


# --- Anchors: finding where the sermon starts and ends in a service ---------------------------------

_NUMS = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8",
         "nine": "9", "ten": "10", "eleven": "11", "twelve": "12", "first": "1", "second": "2", "third": "3"}


def norm_word(w: str) -> str:
    """Lowercase alphanumeric word; spelled-out numbers become digits ("nine" -> "9"), as captions vary."""
    w = re.sub(r"[^a-z0-9]", "", w.translate(_ASCII_LOWER))
    return _NUMS.get(w, w)


def norm_words(s: str) -> list[str]:
    return [w for w in (norm_word(x) for x in re.split(_WS + "+", s)) if w != ""]


def find_anchor(hay: list[str], anchor: str, after: bool = False) -> int | None:
    """Locate a quoted anchor in a word list: the first/last 6 words, then any run of 5 or 4 words of it.
    Returns the word index where the anchor starts (or, with `after`, just after it ends), or None."""
    words = norm_words(anchor)
    n = len(words)
    grams = []
    if n >= 3:
        k = min(6, n)
        grams.append((words[-k:], n - k) if after else (words[:k], 0))
    for k in (5, 4):
        for i in range(0, n - k + 1):
            grams.append((words[i:i + k], i))
    hay_str = " " + " ".join(hay) + " "
    for gram, offset in grams:
        needle = " " + " ".join(gram) + " "
        pos = hay_str.rfind(needle) if after else hay_str.find(needle)
        if pos < 0:
            continue
        index = hay_str[:pos].count(" ")
        return index + (n - offset) if after else max(0, index - offset)
    return None


def trim_to_sermon(text: str, pre: dict) -> dict:
    """Cut a service transcript to the sermon with the pre-pass anchors; the full text when unsure.
    Returns text, trimmed, and the sermon's first and last+1 whitespace-token index in the transcript."""
    words = re.split(_WS + "+", php_trim(text)) if php_trim(text) else []
    norm = [norm_word(w) for w in words]
    keep = [i for i, w in enumerate(norm) if w != ""]
    hay = [norm[i] for i in keep]
    total = len(hay)
    s = find_anchor(hay, pre.get("sermon_start") or "")
    if s is not None and s > 0.7 * total:  # only trust a start in the first 70% of the service
        s = None
    e = find_anchor(hay, pre.get("sermon_end") or "", True)
    if e is not None and (e < 0.7 * total or (s is not None and e <= s)):  # an end in the last 30% only
        e = None
    start = keep[s] if s is not None else 0
    end = keep[max(0, min(e, total) - 1)] + 1 if e is not None else len(words)
    trimmed = " ".join(words[start:max(start, end)])
    ok = end > start and blen(trimmed) >= 3000 and blen(trimmed) >= 0.25 * blen(text)
    if not ok:
        return {"text": text, "trimmed": False, "start": 0, "end": len(words)}
    return {"text": trimmed, "trimmed": s is not None or e is not None, "start": start, "end": end}


# --- Titles ---------------------------------------------------------------------------------------------

def generic_title(title: str) -> bool:
    """A title that is only a date or "Sunday Service" / "Morning Service" (common in podcast feeds)."""
    t = re.sub(r"[^A-Za-z0-9 ]", " ", title).lower()
    rest = re.sub(r"\b(sun(day)?|mon(day)?|tue(sday)?|wed(nesday)?|thu(rsday)?|fri(day)?|sat(urday)?|service|worship|"
                  r"morning|evening|am|pm|take|part|jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|june?|july?|aug(ust)?|"
                  r"sept?(ember)?|oct(ober)?|nov(ember)?|dec(ember)?|\d+)\b", "", t)
    return len(rest.replace(" ", "")) < 4


def display_title(raw: str) -> str:
    """Drop service boilerplate: "Chasing the Wrong Goal | ACTS | Sunday Morning Worship", "... 2/7 AM Worship"."""
    title = raw.split("|")[0].strip()
    title = re.sub(r"\s*[-–,]\s*(Sunday|Wednesday|SUN|WED)\b.*$", "", title, flags=re.I).strip() or raw.strip()
    title = re.sub(r"\s*[-–,]\s*(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}\b.*$", "",
                   title, flags=re.I).strip() or title
    title = re.sub(r"\s*\(\s*\d{1,2}/\d{1,2}(/\d{2,4})?[^)]*\)\s*$", "", title).strip() or title
    return re.sub(r"\s+\d{1,2}/\d{1,2}(/\d{2,4})?\b.*$", "", title).strip() or title
