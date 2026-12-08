"""The word check: an edited part must keep the preacher's words.

Each edited part is compared word for word with the transcript (longest common subsequence). It fails if
it drops a run of more than MAX_DROP_RUN words, adds a run of more than MAX_ADD_RUN, or drops or adds
more than MAX_DRIFT of the words overall. A failed edit is first repaired: every stretch the model
reworded is put back as transcribed, and the rest of the edit (punctuation, paragraphs) is kept.
"""
from __future__ import annotations

import re
from array import array

MAX_DRIFT = 0.08     # share of words a part may drop or add overall
MAX_DROP_RUN = 15    # longest run of dropped words allowed (stutters like "it is a it is a")
MAX_ADD_RUN = 8      # longest run of added words ("an hundred and forty and four thousand" is 7)
REPAIR_VERSION = 1

_IGNORED = {"um", "uh", "chapter", "verse", "verses"}


def rule() -> str:
    """The limits a verdict was reached under; cached verdicts under other limits are checked again."""
    return f"{MAX_DRIFT:g}/{MAX_DROP_RUN}/{MAX_ADD_RUN}"


def compare_words(text: str) -> list[str]:
    """Lowercased words for comparing an edit with the transcript; tags, fillers and reference words dropped."""
    text = re.sub(r"<q\b[^>]*>|</q>", " ", text)
    return [w for w in re.findall(r"[^\W_]+", text.lower()) if w not in _IGNORED]


def _lcs_rows(a: list[str], b: list[str]) -> list[array]:
    """rows[i][j] = length of the LCS of a[i:] and b[j:]."""
    n, m = len(a), len(b)
    rows: list[array] = [array("I")] * (n + 1)
    nxt = array("I", [0]) * (m + 1)
    rows[n] = nxt
    for i in range(n - 1, -1, -1):
        cur = array("I", [0]) * (m + 1)
        ai = a[i]
        for j in range(m - 1, -1, -1):
            if ai == b[j]:
                cur[j] = nxt[j + 1] + 1
            else:
                x, y = nxt[j], cur[j + 1]
                cur[j] = x if x > y else y
        rows[i] = cur
        nxt = cur
    return rows


def word_diff(a: list[str], b: list[str]) -> tuple[int, int, int]:
    """[common words, longest run of dropped words, longest run of added words]."""
    n, m = len(a), len(b)
    rows = _lcs_rows(a, b)
    i = j = 0
    drop = add = max_drop = max_add = 0
    while i < n and j < m:
        if a[i] == b[j]:
            drop = add = 0
            i += 1
            j += 1
        elif rows[i + 1][j] >= rows[i][j + 1]:
            drop += 1
            max_drop = max(max_drop, drop)
            add = 0
            i += 1
        else:
            add += 1
            max_add = max(max_add, add)
            drop = 0
            j += 1
    max_drop = max(max_drop, drop + (n - i))
    max_add = max(max_add, add + (m - j))
    return rows[0][0] if n else 0, max_drop, max_add


def word_align(a: list[str], b: list[str]) -> list[tuple[int | None, int | None]]:
    """(i, j) word i of a matches word j of b; (i, None) dropped; (None, j) added; in order."""
    n, m = len(a), len(b)
    rows = _lcs_rows(a, b)
    ops: list[tuple[int | None, int | None]] = []
    i = j = 0
    while i < n and j < m:
        if a[i] == b[j]:
            ops.append((i, j))
            i += 1
            j += 1
        elif rows[i + 1][j] >= rows[i][j + 1]:
            ops.append((i, None))
            i += 1
        else:
            ops.append((None, j))
            j += 1
    ops.extend((k, None) for k in range(i, n))
    ops.extend((None, k) for k in range(j, m))
    return ops


def drift(original: str, edited: str) -> dict:
    """kept: share of transcript words kept; added: share of edited words that are new; the longest runs."""
    a, b = compare_words(original), compare_words(edited)
    if not a or not b:
        return {"kept": 0.0, "added": 1.0, "drop_run": len(a), "add_run": len(b)}
    common, drop_run, add_run = word_diff(a, b)
    return {"kept": common / len(a), "added": (len(b) - common) / len(b), "drop_run": drop_run, "add_run": add_run}


def edit_ok(d: dict) -> bool:
    return (d["kept"] >= 1 - MAX_DRIFT and d["added"] <= MAX_DRIFT
            and d["drop_run"] <= MAX_DROP_RUN and d["add_run"] <= MAX_ADD_RUN)


# --- Repair ---------------------------------------------------------------------------------------------

def _tokens(text: str) -> list[dict]:
    """Tokens: tags, whitespace and words, each with its comparison words (none for tags and whitespace)."""
    out = []
    for s in re.findall(r"<q\b[^>]*>|</q>|\s+|[^\s<]+|<", text):
        out.append({"s": s, "w": [] if s[0] == "<" or s.strip() == "" else compare_words(s)})
    return out


_END = re.compile(r"[.?!][\"”’]?$")


def repair(piece: str, edited: str) -> tuple[str, int]:
    """Put back as transcribed every stretch where the edit adds more than MAX_ADD_RUN or drops more than
    MAX_DROP_RUN words (it fills in Scripture he only named, or repeats his phrasing). A stretch that touches
    a quotation takes the whole quotation. Returns (repaired text, stretches put back)."""
    pt, et = _tokens(piece), _tokens(edited)
    a, a_tok, b, b_tok = [], [], [], []
    for k, t in enumerate(pt):
        for w in t["w"]:
            a.append(w)
            a_tok.append(k)
    for k, t in enumerate(et):
        for w in t["w"]:
            b.append(w)
            b_tok.append(k)
    if not a or not b:
        return edited, 0

    # Stretches where edit and transcript part ways, as ranges of edit words [lo, hi] (hi = lo - 1: only
    # transcript words dropped). Stretches only one or two matched words apart are one.
    match_of: dict[int, int] = {}
    gaps, gap, held, last_j = [], None, 0, -1
    for i, j in word_align(a, b):
        if i is not None and j is not None:
            match_of[j] = i
            held += 1
            last_j = j
            continue
        if gap is None or held > 2:
            if gap is not None:
                gaps.append(gap)
            gap = {"lo": last_j + 1, "hi": last_j, "na": 0, "nd": 0}
        held = 0
        if j is not None:
            gap["hi"] = j
            gap["na"] += 1
        else:
            gap["nd"] += 1
    if gap is not None:
        gaps.append(gap)

    # The quotation each edit word is in
    quotes, q_of_word, open_q, word_at = [], {}, None, 0
    for k, t in enumerate(et):
        if re.match(r"^<q\b", t["s"]):
            open_q = {"first": word_at, "last": word_at - 1, "open": k, "close": None}
        elif t["s"] == "</q>" and open_q is not None:
            open_q["close"] = k
            quotes.append(open_q)
            open_q = None
        for _ in t["w"]:
            if open_q is not None:
                open_q["last"] = word_at
                q_of_word[word_at] = len(quotes)
            word_at += 1

    def in_quote(j):
        return j in q_of_word and q_of_word[j] < len(quotes)

    ranges = []
    for g in gaps:
        if g["na"] <= MAX_ADD_RUN and g["nd"] <= MAX_DROP_RUN:
            continue  # a small change: keep the edit
        if g["hi"] < g["lo"]:
            for j in (g["hi"], g["lo"]):
                if in_quote(j):
                    q = quotes[q_of_word[j]]
                    g["lo"], g["hi"] = min(g["lo"], q["first"]), max(g["hi"], q["last"])
        while True:
            before = (g["lo"], g["hi"])
            for j in range(g["lo"], g["hi"] + 1):
                if in_quote(j):
                    q = quotes[q_of_word[j]]
                    g["lo"], g["hi"] = min(g["lo"], q["first"]), max(g["hi"], q["last"])
            if before == (g["lo"], g["hi"]):
                break
        ranges.append([g["lo"], g["hi"]])
    if not ranges:
        return edited, 0
    ranges.sort(key=lambda r: r[0])
    merged: list[list[int]] = []
    for r in ranges:
        if merged and r[0] <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], r[1])
        else:
            merged.append(r)

    remove_tok: set[int] = set()
    insert_at: dict[int, str] = {}
    tok_words: dict[int, list[int]] = {}
    for j, k in enumerate(b_tok):
        tok_words.setdefault(k, []).append(j)
    for lo, hi in merged:
        i_prev = -1
        for j in range(lo - 1, -1, -1):
            if j in match_of:
                i_prev = match_of[j]
                break
        i_next = len(a)
        for j in range(hi + 1, len(b)):
            if j in match_of:
                i_next = match_of[j]
                break
        text = ""
        if i_next - i_prev > 1:
            frm = a_tok[i_prev] + 1 if i_prev >= 0 else 0
            to = a_tok[i_next] - 1 if i_next < len(a) else len(pt) - 1
            text = "".join(pt[k]["s"] for k in range(frm, to + 1)).strip()
        first_removed = last_removed = None
        if hi >= lo:
            for k in range(b_tok[lo], b_tok[hi] + 1):
                if et[k]["w"] and all(lo <= j <= hi for j in tok_words.get(k, [])):
                    remove_tok.add(k)
                    if first_removed is None:
                        first_removed = k
                    last_removed = k
            for q in quotes:  # tags of quotations taken out whole
                if q["first"] >= lo and q["last"] <= hi:
                    remove_tok.add(q["open"])
                    remove_tok.add(q["close"])
        # keep the sentence ending of the last token taken out ("...work out." leaves its ".")
        if last_removed is not None:
            pm = _END.search(et[last_removed]["s"])
            if pm and not _END.search(text):
                text += pm.group(0)
        if text != "":
            at = first_removed if first_removed is not None else (b_tok[hi] if hi >= 0 else -1)
            insert_at[at] = (insert_at.get(at, "") + " " + text).strip()

    out = insert_at[-1] + " " if -1 in insert_at else ""
    for k, t in enumerate(et):
        if k in remove_tok:
            out += f" {insert_at[k]} " if k in insert_at else ""
            continue
        out += t["s"]
        if k in insert_at:
            out += " " + insert_at[k]
    out = re.sub(r"[ \t]+", " ", out)
    out = re.sub(r" +([,.;:!?])", r"\1", out)
    out = re.sub(r"[ \t]*\n[ \t]*", "\n", out)
    # words put back from the transcript may start a sentence in lower case
    out = re.sub(r"(^|[.?!][\"”’]?\s+)([^\W\d_])", lambda m: m.group(1) + (m.group(2).upper() if m.group(2).islower() else m.group(2)), out)
    # a quotation left with almost nothing in it is no longer a quotation
    out = re.sub(r"<q\b[^>]*>(.*?)</q>", lambda m: m.group(1) if len(compare_words(m.group(1))) < 4 else m.group(0),
                 out, flags=re.S)
    return out.strip(), len(merged)


def judge(piece: str, text: str, stop: str) -> dict:
    """A verdict for one attempt, repaired when that makes it pass."""
    d = drift(piece, text)
    c = {"text": text, "stop": stop, "ok": stop == "end_turn" and edit_ok(d), "rule": rule(), **d}
    return repaired(piece, c)


def repaired(piece: str, c: dict) -> dict:
    """A failed attempt with its reworded stretches put back as transcribed, when that passes the check.
    The model's own text stays in 'raw'. Cut-off answers (max_tokens) are left alone."""
    if c.get("ok") or c.get("stop", "end_turn") != "end_turn" or c.get("repair", 0) >= REPAIR_VERSION:
        return c
    c = dict(c, repair=REPAIR_VERSION)
    raw = c.get("raw", c["text"])
    text, n = repair(piece, raw)
    if n:
        d = drift(piece, text)
        if edit_ok(d):
            return {**c, **d, "text": text, "raw": raw, "repaired": n, "ok": True}
    return c
