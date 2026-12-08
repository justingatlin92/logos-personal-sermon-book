"""The port matches the original PHP pipeline: same prompts, same parts (md5 keys), same word-check verdicts.

Needs a checkout of the original project with its data (set WRAPPED_DIR; default d:/laragon/www/wrapped).
Skipped where that isn't there.
"""
import json
import os
import re
from pathlib import Path

import pytest

from sermonbook import book, prompts, textutil, wordcheck
from sermonbook.bible import Translation

WRAPPED = Path(os.environ.get("WRAPPED_DIR", "d:/laragon/www/wrapped"))
SAMPLE = int(os.environ.get("PORT_SAMPLE", "30"))   # every Nth pilot sermon (1 = all; slow)
need = pytest.mark.skipif(not (WRAPPED / "data" / "logos-book" / "text").is_dir(), reason="no pilot data")


def php_const(file: str, name: str) -> str:
    src = (WRAPPED / "lib" / file).read_text(encoding="utf-8")
    m = re.search(rf"const {name} = <<<'PROMPT'\n(.*?)\nPROMPT;", src, re.S)
    return m.group(1)


@need
def test_prompts_match_php():
    assert prompts.PRE_SYSTEM == php_const("notes.php", "PRE_SYSTEM")
    assert prompts.edit_system(Translation()) == php_const("logos.php", "LOGOS_EDIT_SYSTEM")
    assert prompts.meta_system(["Sunday Morning", "Sunday Evening", "Wednesday Evening"]) == php_const("logos.php", "LOGOS_META_SYSTEM")


def pilot():
    """(id, sermon text, cache) for every pilot sermon edited from a Whisper transcript."""
    gaps = {}
    gf = WRAPPED / "data" / "logos-book" / "book-gaps.txt"
    for line in gf.read_text(encoding="utf-8").splitlines() if gf.exists() else []:
        f = re.sub(r"#.*", "", line).split()
        if len(f) == 2 and f[1] in ("start", "end"):
            gaps[f[0]] = f[1]
    notes = WRAPPED / "data" / "study-notes"
    for cf in sorted((WRAPPED / "data" / "logos-book" / "text").glob("*.json"))[::SAMPLE]:
        sid = cf.stem
        wf = WRAPPED / "data" / "whisper" / f"{sid}.txt"
        pf = notes / "book-pre" / f"{sid}.json"
        if not pf.exists():
            pf = notes / "pre" / f"{sid}.json"
        if not wf.exists() or not pf.exists() or wf.stat().st_mtime > cf.stat().st_mtime:
            continue   # (edited from captions before the Whisper transcript existed)
        raw = textutil.php_trim(wf.read_text(encoding="utf-8"))
        if len(raw.encode()) < 100:
            continue
        text = textutil.trim_to_sermon(raw, json.loads(pf.read_text(encoding="utf-8")))["text"]
        if gaps.get(sid) == "start":
            text = f"{book.GAP_NOTE}\n\n{text}"
        elif gaps.get(sid) == "end":
            text = f"{text}\n\n{book.GAP_NOTE}"
        yield sid, text, json.loads(cf.read_text(encoding="utf-8"))


@need
def test_parts_and_verdicts_match_php():
    sermons = parts = missing = checked = 0
    bad = []
    for sid, text, cache in pilot():
        sermons += 1
        for chunk in textutil.chunks(text):
            parts += 1
            c = cache.get(textutil.md5(chunk))
            if c is None:
                missing += 1   # a sermon whose transcript or pre-pass changed after its edit (not edited again)
                continue
            if c.get("rule") != wordcheck.rule():
                continue
            d = wordcheck.drift(chunk, c["text"])
            checked += 1
            for k in ("kept", "added"):
                if abs(d[k] - c[k]) > 1e-9:
                    bad.append((sid, k, d[k], c[k]))
            for k in ("drop_run", "add_run"):
                if d[k] != c[k]:
                    bad.append((sid, k, d[k], c[k]))
            ok = c.get("stop", "end_turn") == "end_turn" and wordcheck.edit_ok(d)
            if not c.get("repaired") and ok != c["ok"]:
                bad.append((sid, "ok", ok, c["ok"]))
    print(f"{sermons} sermons, {parts} parts, {missing} not in the cache, {checked} verdicts compared")
    assert sermons >= 10
    assert missing / parts < 0.05, f"{missing} of {parts} parts have no cache entry: chunking differs"
    assert not bad, bad[:10]


@need
def test_repair_matches_php():
    """Entries the PHP repair fixed: the Python repair gives the same text."""
    n, bad = 0, []
    for sid, text, cache in pilot():
        pieces = book.piece_map(text)
        for key, c in cache.items():
            if c.get("repaired") and key in pieces:
                n += 1
                fixed, count = wordcheck.repair(pieces[key], c["raw"])
                if fixed != c["text"] or count != c["repaired"]:
                    bad.append(sid)
    print(f"{n} repaired entries compared")
    assert not bad, bad[:10]
