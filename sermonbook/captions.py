"""Caption files from the edited text, timed by the transcript.

Each word of the edited sermon is matched to the transcript word it came from (the same longest-common-
subsequence alignment as the word check) and takes that word's time; a word the edit added ("Luke 1:57"
for "Luke chapter one verse fifty-seven") takes a time between its neighbours. Before and after the sermon
(songs, announcements, the invitation) the captions are the transcript as it is, so the file covers the
whole recording and can replace the captions of the video or of a Logos Sermons upload.
"""
from __future__ import annotations

import re

from .book import GAP_NOTE
from .transcribe import token_times
from .wordcheck import word_align

MAX_CHARS = 84      # two lines of 42
MAX_SECONDS = 7.0


def _key(tok: str, n: int) -> str:
    k = "".join(re.findall(r"[^\W_]+", tok.lower()))
    return k or f"\0{n}"   # punctuation never matches


def _plain(text: str) -> list[str]:
    text = re.sub(r"<q\b[^>]*>|</q>", " ", text.replace(GAP_NOTE, " "))
    return [t for t in re.split(r"[ \t\n\r\f\v]+", text) if t]


def timed_tokens(transcript: dict, trim: dict, segments: list[list[str]]) -> list[tuple[str, float | None]]:
    """(word, time) for the whole recording: transcript words outside the sermon, edited words inside."""
    raw = _plain(transcript["text"])
    times = token_times(transcript["segments"])
    if len(times) != len(raw):
        raise ValueError("transcript text and segments disagree")
    out: list[tuple[str, float | None]] = [(raw[i], times[i]) for i in range(trim["start"])]
    pos = trim["start"]
    for piece, used in segments:
        p, u = _plain(piece), _plain(used)
        pt = times[pos:pos + len(p)]
        got: list[float | None] = [None] * len(u)
        for i, j in word_align([_key(t, n) for n, t in enumerate(p)], [_key(t, -1 - n) for n, t in enumerate(u)]):
            if i is not None and j is not None and i < len(pt):
                got[j] = pt[i]
        out += list(zip(u, got))
        pos += len(p)
    out += [(raw[i], times[i]) for i in range(max(pos, trim["end"]), len(raw))]
    # words with no time of their own: between the neighbours that have one
    known = [k for k, (_, t) in enumerate(out) if t is not None]
    if not known:
        return []
    for a, b in zip([None] + known, known + [None]):
        lo = out[a][1] if a is not None else out[b][1]
        hi = out[b][1] if b is not None else out[a][1]
        first, last = (a + 1 if a is not None else 0), (b if b is not None else len(out))
        gap = last - first
        for k in range(first, last):
            out[k] = (out[k][0], lo + (hi - lo) * (k - first + 1) / (gap + 1))
    # never go backwards (a word moved by the edit)
    t = 0.0
    for k, (w, tm) in enumerate(out):
        t = max(t, tm)
        out[k] = (w, t)
    return out


def cues(tokens: list[tuple[str, float]], last_end: float) -> list[tuple[float, float, str]]:
    out, cur, start = [], [], 0.0

    def flush(next_start: float):
        nonlocal cur
        if cur:
            text = " ".join(cur)
            end = min(next_start, start + MAX_SECONDS)
            out.append((start, max(end, start + 0.8), text))
            cur = []

    for k, (w, t) in enumerate(tokens):
        if not cur:
            start = t
        elif (len(" ".join(cur)) + 1 + len(w) > MAX_CHARS) or (t - start > MAX_SECONDS):
            flush(t)
            start = t
        cur.append(w)
        size = len(" ".join(cur))
        if (size >= 30 and re.search(r"[.?!][\"”’)]?$", w)) or (size >= 60 and w.endswith((",", ";", ":"))):
            flush(tokens[k + 1][1] if k + 1 < len(tokens) else last_end)
    flush(last_end)
    return out


def _lines(text: str) -> str:
    if len(text) <= 42:
        return text
    words, best = text.split(" "), None
    for i in range(1, len(text.split(" "))):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        score = max(len(a), len(b))
        if best is None or score < best[0]:
            best = (score, a, b)
    return f"{best[1]}\n{best[2]}"


def _stamp(t: float, sep: str) -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}{sep}{ms % 1000:03d}"


def srt(cs: list[tuple[float, float, str]]) -> str:
    return "".join(f"{n}\n{_stamp(a, ',')} --> {_stamp(b, ',')}\n{_lines(t)}\n\n" for n, (a, b, t) in enumerate(cs, 1))


def vtt(cs: list[tuple[float, float, str]]) -> str:
    return "WEBVTT\n\n" + "".join(f"{_stamp(a, '.')} --> {_stamp(b, '.')}\n{_lines(t)}\n\n" for a, b, t in cs)
