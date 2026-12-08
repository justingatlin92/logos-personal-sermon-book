"""Edited text, metadata and the Logos Personal Book (.docx).

Logos's format ("Sermon and Illustration Support" on the Logos wiki): per sermon, a heading, then a two-column
table whose top-left cell is "Sermon File Type" / "Sermon" with rows Passages, Topics, Tags, Date, Speakers,
Venues (several values separated by semicolons), then the text. Anything else in the table is dropped by the
compiler, so links go in the text. Compile as a Monograph. Here: a Heading 1 per series, a Heading 2 per sermon
that starts with a Bible milestone ([[@Bible:Luke 1:57-66]]).
"""
from __future__ import annotations

import re
import zlib
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from . import bible, textutil, wordcheck
from .project import Project, read_json, write_json

MIN_PARA = 250
GAP_NOTE = "[This section of the transcript is missing.]"


# --- Passages, dates, titles, speakers -------------------------------------------------------------------

def primary_book(pre: dict) -> str | None:
    books = Counter(p["book"] for p in pre.get("main_passages") or [])
    return books.most_common(1)[0][0] if books else None


def primary_passages(pre: dict) -> list[dict]:
    """Main passages in the sermon's primary book only (a second "main" passage is often a cross-reference)."""
    book = primary_book(pre)
    return [p for p in pre.get("main_passages") or [] if p["book"] == book]


def passages(pre: dict) -> list[str]:
    return [bible.format_passage(p) for p in primary_passages(pre)]


_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def service_date(item: dict, settings: dict) -> date:
    """The day the sermon was preached. Feed and file dates are service dates. A YouTube date is an upload, in
    local time; an upload the day after a service day (and not itself one) belongs to that service. A date in
    the title ("2/7") wins."""
    raw = item.get("date") or "1970-01-01"
    if item.get("source") == "youtube" and "T" in raw:
        d = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(ZoneInfo(settings["timezone"])).date()
        days = {s.split()[0] for s in settings["services"] if s.split() and s.split()[0] in _DAYS}
        if _DAYS[d.weekday()] not in days and _DAYS[(d.weekday() - 1) % 7] in days:
            d -= timedelta(days=1)
    else:
        d = date.fromisoformat(raw[:10])
    m = re.search(r"\b(\d{1,2})/(\d{1,2})\b", item.get("title", ""))
    if m:
        mo, dy = int(m.group(1)), int(m.group(2))
        year = d.year - (1 if mo > d.month else 0)
        try:
            d = date(year, mo, dy)
        except ValueError:
            pass
    return d


def sermon_title(item: dict, pre: dict | None) -> str:
    announced = ((pre or {}).get("sermon_title") or "").strip()
    return announced if textutil.generic_title(item["title"]) and announced else item["title"]


def speaker(heard: str, pastor: str) -> str:
    """The speaker the metadata heard, with the pastor's own name normalised (empty means the pastor)."""
    heard = heard.strip()
    if not pastor:
        return heard
    p, h = pastor.lower().split(), heard.lower().split()
    if heard == "" or (h and h[0] == p[0] and h[-1] == p[-1]) or (len(h) == 1 and h[0] in p):
        return pastor
    return heard


# --- Series (optional series.txt in the project; see the README) ---------------------------------------------

def series_rules(project: Project) -> dict:
    r = {"rules": [], "alias": {}}
    f = project.root / "series.txt"
    if not f.exists():
        return r
    for line in f.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^rule:\s*(.+?)\s*\|\s*(\S+)\s*\|\s*(\S+)\s*\|\s*([^|]+?)\s*\|\s*(.*)$", line)
        if m:
            conds = []
            for c in [x.strip() for x in m.group(5).split("; ") if x.strip()]:
                cm = re.match(r"^(!?)(service|day|title|heard)(=|~)(.*)$", c)
                if not cm:
                    raise SystemExit(f'series.txt: bad condition "{c}"')
                conds.append({"not": cm.group(1) == "!", "what": cm.group(2), "op": cm.group(3), "value": cm.group(4)})
            r["rules"].append({"name": m.group(1), "from": m.group(2), "to": m.group(3),
                               "books": [b.strip() for b in m.group(4).split(",")], "conds": conds})
            continue
        m = re.match(r"^alias:\s*(.+?)\s*=>\s*(.+?)\s*$", line)
        if m:
            r["alias"][m.group(1).lower()] = m.group(2)
    return r


_BOOK_RE = "|".join(re.escape(b) for b in bible.BOOKS + ["Second Corinthians", "First Corinthians"])
_REF_ONLY = re.compile(rf"^({_BOOK_RE})([\s\d:,\-–]|and|$)*(({_BOOK_RE})[\s\d:,\-–]*)*$", re.I)


def series(rules: dict, pre: dict, day: date, heard: str, item: dict, meta: dict) -> str:
    """The first series rule that matches, else the series the metadata heard (through the aliases). A heard name
    that is only a Bible book or reference is no series."""
    iso = day.isoformat()
    books = {p["book"] for p in primary_passages(pre)}
    values = {"service": meta.get("service", ""), "day": day.strftime("%a"), "title": item.get("title", ""),
              "heard": heard.strip()}
    for rule in rules["rules"]:
        if iso < rule["from"] or iso > rule["to"]:
            continue
        if "*" not in rule["books"]:
            want = set(rule["books"]) | (set(bible.BOOKS[:39]) if "OT" in rule["books"] else set())
            if not books & want:
                continue
        hit_all = True
        for c in rule["conds"]:
            v = values[c["what"]]
            hit = v.lower() == c["value"].lower() if c["op"] == "=" else bool(re.search(c["value"], v, re.I))
            if hit == c["not"]:
                hit_all = False
                break
        if hit_all:
            return rule["name"]
    heard = rules["alias"].get(heard.strip().lower(), heard.strip())
    return "" if _REF_ONLY.match(heard) else heard


# --- The text being edited -------------------------------------------------------------------------------------

def sermon_text(project: Project, sid: str) -> tuple[str, dict] | None:
    """The transcript trimmed to the sermon, and the trim (start and end transcript token)."""
    t, pre = project.transcript(sid), project.pre(sid)
    if not t or not pre or not t.get("text"):
        return None
    tr = textutil.trim_to_sermon(t["text"], pre)
    return tr["text"], tr


def piece_status(cache: dict, piece: str) -> str:
    """'ok', 'need' (not tried, or failed once) or 'failed' (failed twice). Cached verdicts are re-checked."""
    key = textutil.md5(piece)
    c = cache.get(key)
    if not c:
        return "need"
    if c.get("rule") != wordcheck.rule():
        d = wordcheck.drift(piece, c["text"])
        c = {**c, **d, "rule": wordcheck.rule()}
        c["ok"] = c.get("stop", "end_turn") == "end_turn" and wordcheck.edit_ok(c)
        cache[key] = c
    if not c.get("ok") and c.get("repair", 0) < wordcheck.REPAIR_VERSION:
        c = cache[key] = wordcheck.repaired(piece, c)
    return "ok" if c.get("ok") else ("failed" if c.get("tries", 1) >= 2 else "need")


def store_attempt(cache: dict, piece: str, text: str, stop: str) -> dict:
    """Record one attempt; keeps the better of the old and the new."""
    key = textutil.md5(piece)
    old = cache.get(key)
    new = wordcheck.judge(piece, text, stop)
    best = new if (not old or new["ok"] or (not old.get("ok") and new["kept"] > old.get("kept", 0))) else old
    best = dict(best, tries=(old or {}).get("tries", 0) + 1)
    cache[key] = best
    return best


def piece_map(text: str) -> dict[str, str]:
    """md5 -> text for every piece a sermon can be edited in: its parts and their halves."""
    out = {}
    for c in textutil.chunks(text):
        out[textutil.md5(c)] = c
        for h in textutil.halves(c):
            out[textutil.md5(h)] = h
    return out


def edit_walk(project: Project, sid: str, text: str) -> dict:
    """Walk a sermon's parts against the cache. Returns text (edited, with <q> tags; None while edits are
    pending), rows (the word check per part), pending ([piece, before] still to send) and segments
    ([source piece, text used] in order, for captions). A part that fails twice is split in halves; whatever
    still fails stays as transcribed."""
    path = project.path("edits", f"{sid}.json")
    cache = read_json(path, {})
    original = {k: dict(v) for k, v in cache.items()}
    pending, out, rows, segs = [], [], [], []

    def resolve(piece, before):
        s = piece_status(cache, piece)
        if s == "need":
            pending.append([piece, before])
        return s

    before = ""
    for n, chunk in enumerate(textutil.chunks(text), 1):
        status = resolve(chunk, before)
        row = {"part": n, "chars": textutil.blen(chunk), **cache.get(textutil.md5(chunk), {})}
        if status == "failed" and textutil.blen(chunk) > textutil.CHUNK / 4:
            h1, h2 = textutil.halves(chunk)
            s1, s2 = resolve(h1, before), resolve(h2, h1.encode("utf-8")[-300:].decode("utf-8", "ignore"))
            c1, c2 = cache.get(textutil.md5(h1), {}), cache.get(textutil.md5(h2), {})
            t1, t2 = (c1["text"] if s1 == "ok" else h1), (c2["text"] if s2 == "ok" else h2)
            out.append(f"{t1}\n\n{t2}")
            segs += [[h1, t1], [h2, t2]]
            row = {**row, "split": True, "halves_ok": (s1 == "ok") + (s2 == "ok"), "ok": s1 == "ok" and s2 == "ok",
                   "kept": min(c1.get("kept", 0), c2.get("kept", 0)), "added": max(c1.get("added", 0), c2.get("added", 0)),
                   "drop_run": max(c1.get("drop_run", 0), c2.get("drop_run", 0)),
                   "add_run": max(c1.get("add_run", 0), c2.get("add_run", 0))}
        else:
            used = cache[textutil.md5(chunk)]["text"] if status == "ok" else chunk  # a failed part stays as transcribed
            out.append(used)
            segs.append([chunk, used])
        rows.append({"ok": False, "tries": 0, "kept": 0, "added": 0, "drop_run": 0, "add_run": 0, **row})
        before = chunk.encode("utf-8")[-300:].decode("utf-8", "ignore")
    if cache != original:
        write_json(path, cache)
    return {"text": None if pending else "\n\n".join(out), "rows": rows, "pending": pending, "segments": segs}


# --- Paragraphs and quotations --------------------------------------------------------------------------------

def _cap_first(s: str, lead: str) -> str:
    return re.sub(rf"^([{lead}]?)([^\W\d_])", lambda m: m.group(1) + m.group(2).upper(), s, count=1)


def paragraphs(edited: str, tr: bible.Translation, verdicts: dict | None = None) -> tuple[list[dict], list[dict]]:
    """Edited text -> paragraphs {type: text|quote, text, ref} and the quotations found {ref, text, ok}.
    A confirmed quotation becomes its own paragraph; an unconfirmed tag is dropped and its words stay in the
    text, as they do for one that couldn't be checked now (ok None; see bible.quote_verified). Very short
    text paragraphs are folded into the next."""
    paras, quotes = [], []
    for block in re.split(r"\n\s*\n", edited):
        text = ""
        for part in [p for p in re.split(r'(<q\s+ref="[^"]*">.*?</q>)', block.strip(), flags=re.S) if p]:
            m = re.match(r'^<q\s+ref="([^"]*)">(.*)</q>$', part, re.S)
            if m:
                q = re.sub(r"\s+", " ", m.group(2)).strip()
                ok = bible.quote_verified(q, m.group(1), tr, verdicts)
                quotes.append({"ref": m.group(1), "text": q, "ok": ok})
                if ok:
                    if text.strip():
                        paras.append({"type": "text", "text": text.strip()})
                    text = ""
                    paras.append({"type": "quote", "text": _cap_first(q, "\"“‘"), "ref": m.group(1).strip()})
                    continue
                part = q
            text += ("" if text == "" else " ") + part.strip()
        if text.strip():
            paras.append({"type": "text", "text": re.sub(r"\s+", " ", text).strip()})
    out: list[dict] = []
    for p in paras:
        prev = out[-1] if out else None
        if p["type"] == "text" and prev and prev["type"] == "text" and textutil.blen(prev["text"]) < MIN_PARA:
            prev["text"] += " " + p["text"]
        else:
            if p["type"] == "text" and prev and prev["type"] == "quote":
                p = dict(p, text=_cap_first(p["text"], "\"“‘("))
            out.append(p)
    return out, quotes


# --- .docx ----------------------------------------------------------------------------------------------------

def _esc(s: str) -> str:
    return escape(s, {'"': "&quot;", "'": "&apos;"})


def _run(text: str, bold: bool = False) -> str:
    return "<w:r>" + ("<w:rPr><w:b/></w:rPr>" if bold else "") + f'<w:t xml:space="preserve">{_esc(text)}</w:t></w:r>'


def _para(runs: str, style: str = "") -> str:
    return "<w:p>" + (f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else "") + runs + "</w:p>"


class Docx:
    def __init__(self):
        self.body: list[str] = []
        self.links: dict[str, str] = {}

    def heading(self, text: str, level: int, milestone: str = ""):
        self.body.append(_para((_run(milestone) if milestone else "") + _run(text), f"Heading{level}"))

    def para(self, text: str):
        self.body.append(_para(_run(text)))

    def quote(self, text: str, ref: str):
        self.body.append('<w:p><w:pPr><w:ind w:left="567" w:right="567"/></w:pPr>' + _run(text + " ") + _run(f"[{ref}]", True) + "</w:p>")

    def link(self, label: str, text: str, url: str):
        rid = f"rIdL{len(self.links) + 1}"
        self.links[rid] = url
        self.body.append(_para(_run(label, True) + f'<w:hyperlink r:id="{rid}"><w:r><w:rPr><w:rStyle w:val="Hyperlink"/></w:rPr>'
                               f'<w:t xml:space="preserve">{_esc(text)}</w:t></w:r></w:hyperlink>'))

    def table(self, rows: list[tuple[str, str]]):
        x = ('<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/><w:tblW w:w="0" w:type="auto"/></w:tblPr>'
             '<w:tblGrid><w:gridCol w:w="2400"/><w:gridCol w:w="6960"/></w:tblGrid>')
        for k, v in rows:
            x += (f'<w:tr><w:tc><w:tcPr><w:tcW w:w="2400" w:type="dxa"/></w:tcPr>{_para(_run(k))}</w:tc>'
                  f'<w:tc><w:tcPr><w:tcW w:w="6960" w:type="dxa"/></w:tcPr>{_para(_run(v))}</w:tc></w:tr>')
        self.body.append(x + "</w:tbl>")

    def save(self, path: Path) -> int:
        ns = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
              'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
        doc = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:document {ns}><w:body>' + "".join(self.body)
               + '<w:sectPr><w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
               'w:header="720" w:footer="720" w:gutter="0"/></w:sectPr></w:body></w:document>')
        rels = "".join(f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
                       f'Target="{_esc(url)}" TargetMode="External"/>' for rid, url in self.links.items())
        hdr = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        files = {
            "[Content_Types].xml": hdr + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            "</Types>",
            "_rels/.rels": hdr + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>",
            "word/_rels/document.xml.rels": hdr + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rIdS" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            + rels + "</Relationships>",
            "word/styles.xml": _styles(),
            "word/document.xml": doc,
        }
        data = _zip({k: v.encode("utf-8") for k, v in files.items()})
        Path(path).write_bytes(data)
        return len(data)


def _styles() -> str:
    def h(n, size):
        return (f'<w:style w:type="paragraph" w:styleId="Heading{n}"><w:name w:val="heading {n}"/>'
                '<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/><w:spacing w:before="360" w:after="120"/>'
                f'<w:outlineLvl w:val="{n - 1}"/></w:pPr><w:rPr><w:b/><w:sz w:val="{size}"/></w:rPr></w:style>')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/><w:sz w:val="22"/>'
            '<w:lang w:val="en-US"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="160" w:line="264" w:lineRule="auto"/>'
            '</w:pPr></w:pPrDefault></w:docDefaults>'
            '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>'
            + h(1, 32) + h(2, 28)
            + '<w:style w:type="character" w:styleId="Hyperlink"><w:name w:val="Hyperlink"/><w:rPr><w:color w:val="0563C1"/><w:u w:val="single"/></w:rPr></w:style>'
            '<w:style w:type="table" w:styleId="TableGrid"><w:name w:val="Table Grid"/><w:tblPr><w:tblBorders>'
            '<w:top w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:left w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
            '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:right w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
            '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:insideV w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
            "</w:tblBorders></w:tblPr></w:style></w:styles>")


def _zip(files: dict[str, bytes]) -> bytes:
    """A deflated zip with a fixed date (1980-01-01), so the same book always gives the same bytes."""
    import struct
    out, central = b"", b""
    dosdate, dostime = (1 << 5) | 1, 0
    for name, data in files.items():
        nm = name.encode("utf-8")
        crc = zlib.crc32(data) & 0xFFFFFFFF
        co = zlib.compressobj(6, zlib.DEFLATED, -15)
        body = co.compress(data) + co.flush()
        offset = len(out)
        out += struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, 0x0800, 8, dostime, dosdate, crc, len(body), len(data), len(nm), 0) + nm + body
        central += struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 20, 20, 0x0800, 8, dostime, dosdate, crc, len(body), len(data),
                               len(nm), 0, 0, 0, 0, 0, offset) + nm
    return out + central + struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(files), len(files), len(central), len(out), 0)
