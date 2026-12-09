"""The steps after transcription: pre-pass, review sheet, edits and metadata (paid), the book, captions.

Every paid step shows its estimate first and stops before total spending (spend.json) would pass the budget.
"""
from __future__ import annotations

import csv
import re
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import bible, book, captions, control, llm, printbook, prompts, textutil
from .project import Project, read_json, write_json

BOOKS = ("logos", "print")   # what build can write: the Logos Personal Book, the print book
DIRECT_MAX = 20   # this many requests or fewer are sent straight away; more go through the Batch API (half price)


# --- What goes in the book ------------------------------------------------------------------------------------------

REVIEW_COLS = ["include", "date", "title", "passage", "service_type", "minutes", "source", "speaker", "tags", "gap",
               "note", "id", "given_title"]


def read_review(project: Project) -> dict[str, dict]:
    f = project.root / "review.csv"
    if not f.exists():
        return {}
    with open(f, encoding="utf-8-sig", newline="") as fh:
        return {r["id"]: r for r in csv.DictReader(fh) if r.get("id")}


def _passage_key(pre: dict) -> str:
    ps = book.primary_passages(pre)
    return f"{ps[0]['book']} {ps[0]['chapter']}" if ps else ""


def write_review(project: Project, log=print) -> dict[str, dict]:
    """review.csv: one row per transcribed recording with a pre-pass. New rows are filled in from the pre-pass
    (include = yes for an ordinary sermon); rows already there keep what the user wrote."""
    s, catalog, old = project.settings, project.catalog, read_review(project)
    rows, by_day = {}, defaultdict(list)
    for sid, item in catalog.items():
        pre, t = project.pre(sid), project.transcript(sid)
        if item.get("skip") or not pre or not t:
            continue
        day = book.service_date(item, s)
        auto = {"include": "yes" if pre["service_type"] == "sermon" else "no", "date": day.isoformat(), "title": "",
                "passage": "; ".join(book.passages(pre)), "service_type": pre["service_type"],
                "minutes": str(item.get("minutes") or ""), "source": t["kind"], "speaker": "", "tags": "", "gap": "",
                "note": "", "id": sid, "given_title": item["title"]}
        keep = {k: v for k, v in old.get(sid, {}).items() if k in ("include", "title", "speaker", "tags", "gap", "note")}
        rows[sid] = {**auto, **keep}
        if sid not in old:
            by_day[(day, _passage_key(pre))].append(sid)
    # The same sermon from two sources (the feed and YouTube): keep the better transcript
    rank = {"whisper": 3, "caption file": 2, "text file": 2, "youtube captions": 1}
    dups = 0
    for (day, passage), ids in by_day.items():
        if len(ids) < 2 or not passage:
            continue
        ids.sort(key=lambda i: (rank.get(rows[i]["source"], 0), len(project.transcript(i)["text"])), reverse=True)
        for other in ids[1:]:
            rows[other]["include"] = "no"
            rows[other]["note"] = f"same day and passage as {ids[0]}"
            dups += 1
    out = sorted(rows.values(), key=lambda r: (r["date"], r["id"]))
    with open(project.root / "review.csv", "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=REVIEW_COLS)
        w.writeheader()
        w.writerows(out)
    inc = sum(1 for r in out if r["include"].strip().lower() in ("yes", "y", "1", "x"))
    log(f"review.csv: {len(out)} recordings, {inc} included" + (f", {dups} duplicates left out" if dups else "")
        + ". Change include, title, speaker, tags or gap there and run again.")
    return {r["id"]: r for r in out}


def included(project: Project) -> dict[str, dict]:
    review = read_review(project) or write_review(project, log=lambda *_: None)
    return {sid: r for sid, r in review.items() if r["include"].strip().lower() in ("yes", "y", "1", "x")}


# --- Shared request pieces --------------------------------------------------------------------------------------------

def _php_passages(pre: dict) -> list[str]:
    """As the original prompts wrote them: "Luke 1:57-57"."""
    return [f"{p['book']} {p['chapter']}:{p['verse_start']}-{p['verse_end']}" for p in book.primary_passages(pre)]


def sermon_text(project: Project, sid: str, row: dict) -> tuple[str, dict] | None:
    r = book.sermon_text(project, sid)
    if not r:
        return None
    text, trim = r
    gap = (row.get("gap") or "").strip().lower()
    if gap == "start":
        text = f"{book.GAP_NOTE}\n\n{text}"
    elif gap == "end":
        text = f"{text}\n\n{book.GAP_NOTE}"
    return text, trim


def _budget_ok(project: Project, est: float, budget: float, log) -> bool:
    spent = llm.Spend(project).total
    if spent + est > budget:
        log(f"Stopping: ~${est:.2f} more would pass the ${budget:.2f} budget (spent so far ${spent:.2f}). "
            "Raise it with --budget or \"budget\" in settings.json.")
        return False
    return True


def _send(project: Project, reqs: list[llm.Req], handle, direct: bool | None, log) -> None:
    if direct is None:
        direct = len(reqs) <= DIRECT_MAX
    if direct:
        llm.run_direct(project, reqs, handle)
    else:
        llm.submit_batches(project, reqs, log)
        llm.collect_batches(project, handle, log)


# --- Pre-pass ---------------------------------------------------------------------------------------------------------

def _pre_requests(project: Project) -> tuple[list[llm.Req], float]:
    """Pre-pass requests for every transcript that has none yet, and their cost at batch prices. A book with a
    print book also gets its biography notes here, in the same batch (see _bio_requests)."""
    s, reqs, est = project.settings, [], 0.0
    for sid, item in project.catalog.items():
        t = project.transcript(sid)
        if item.get("skip") or not t or not t.get("text") or project.pre(sid):
            continue
        user = prompts.pre_user(item, t["text"], s["church"])
        reqs.append(llm.Req(f"p{len(reqs)}", prompts.PRE_SYSTEM, user, s["model"], "low", 4000, prompts.pre_schema(),
                            {"kind": "pre", "id": sid}))
        est += llm.estimate(s["model"], len(user) + len(prompts.PRE_SYSTEM), 400)
    if "print" in (s.get("books") or []):
        bio, bio_est = _bio_requests(project)
        reqs, est = reqs + bio, est + bio_est
    return reqs, est


def _bio_requests(project: Project) -> tuple[list[llm.Req], float]:
    """Biography notes: for every transcript without them, the facts it states about the preacher's life and the
    church (prompts.bio_system). A request of its own, so the pre-pass prompt is unchanged."""
    s, reqs, est = project.settings, [], 0.0
    system = prompts.bio_system(s["pastor"], s["church"])
    for sid, item in project.catalog.items():
        t = project.transcript(sid)
        if item.get("skip") or not t or not t.get("text") or (project.root / "bio" / f"{sid}.json").exists():
            continue
        user = prompts.bio_user(item, t["text"])
        reqs.append(llm.Req(f"b{len(reqs)}", system, user, s["model"], "low", 6000, prompts.bio_schema(),
                            {"kind": "bio", "id": sid}))
        est += llm.estimate(s["model"], len(user) + len(system), 500)
    return reqs, est


def money(x: float) -> str:
    return "under $0.01" if 0 < x < 0.005 else f"${x:.2f}"


def _price(n: int, est: float, direct: bool | None) -> tuple[bool, float]:
    send_direct = direct if direct is not None else n <= DIRECT_MAX
    return send_direct, est * (2 if send_direct else 1)


def prepass(project: Project, budget: float, estimate_only: bool = False, direct: bool | None = None, log=print) -> None:
    handle = results(project, log)
    if not estimate_only:
        llm.collect_batches(project, handle, log)   # batches left open by an interrupted run
    reqs, est = _pre_requests(project)
    if not reqs:
        log("Pre-pass: nothing to do")
        return
    send_direct, cost = _price(len(reqs), est, direct)
    log(f"Pre-pass: {len(reqs)} transcripts, about {money(cost)}" + (" (sent directly)" if send_direct else " at batch prices"))
    if estimate_only or not _budget_ok(project, cost, budget, log):
        return
    control.check()
    _send(project, reqs, handle, send_direct, log)
    write_review(project, log)


# --- Edits and metadata ----------------------------------------------------------------------------------------------

def _meta_user(project: Project, item: dict, pre: dict, text: str) -> str:
    s = project.settings
    day = book.service_date(item, s)
    when = f"Preached: {day.strftime('%A')}, {day.strftime('%B')} {day.day}, {day.year}"
    if item.get("source") == "youtube" and "T" in item.get("date", ""):
        up = datetime.fromisoformat(item["date"].replace("Z", "+00:00")).astimezone(ZoneInfo(s["timezone"]))
        when += (f" (YouTube upload {up.strftime('%A')} {up.strftime('%I:%M %p').lstrip('0')} local time; "
                 "livestreams start with the service)")
    return prompts.meta_user(item["title"], when, _php_passages(pre), item.get("church") or s["church"], text)


def _store_meta(project: Project, sid: str, data: dict) -> None:
    keep = ("title", "series", "speaker", "topics", "service", "occasions")
    write_json(project.path("meta", f"{sid}.json"), {k: data[k] for k in keep if k in data})


def results(project: Project, log=print):
    """One handler for every kind of result (pre, edit, meta), so a batch collected by any step is stored."""
    texts: dict[str, str | None] = {}
    review: dict[str, dict] = {}

    def text_of(sid: str) -> str | None:
        if sid not in texts:
            if not review:
                review.update(read_review(project))
            st = sermon_text(project, sid, review.get(sid, {})) if project.pre(sid) else None
            texts[sid] = st[0] if st else None
        return texts[sid]

    def handle(tag: dict, res) -> None:
        if res is None:
            return   # asked again next round
        kind, sid = tag.get("kind"), tag.get("id", "")
        if kind == "edit":
            text = text_of(sid)
            pieces = book.piece_map(text) if text else {}
            if tag.get("md5") not in pieces:
                return   # the transcript changed since the request was made
            path = project.path("edits", f"{sid}.json")
            cache = read_json(path, {})
            book.store_attempt(cache, pieces[tag["md5"]], res.text.strip(), res.stop)
            write_json(path, cache)
            return
        try:
            data = res.json()
        except ValueError:
            log(f"  {sid}: the {kind} answer was not JSON; asked again next run")
            return
        if kind == "pre" and isinstance(data, dict) and "service_type" in data:
            write_json(project.path("pre", f"{sid}.json"), data)
        elif kind == "meta" and isinstance(data, dict) and "title" in data:
            _store_meta(project, sid, data)
        elif kind == "bio" and isinstance(data, dict) and isinstance(data.get("facts"), list):
            write_json(project.path("bio", f"{sid}.json"), data)

    return handle


def _edit_work(project: Project) -> dict:
    """sid -> (item, pre, sermon text) for every included sermon that can be edited."""
    catalog, work = project.catalog, {}
    for sid, row in included(project).items():
        item, pre = catalog.get(sid), project.pre(sid)
        st = sermon_text(project, sid, row) if item and pre else None
        if st:
            work[sid] = (item, pre, st[0])
    return work


def _edit_requests(project: Project, work: dict) -> tuple[list[llm.Req], float, int, int]:
    """The requests still needed (edits of parts, metadata), their cost at batch prices, and how many of each."""
    s = project.settings
    tr = project.translation()
    sys_edit, sys_meta = prompts.edit_system(tr), prompts.meta_system(s["services"])
    meta_schema = prompts.meta_schema(s["services"], s["occasions"])
    avg_out = llm.Spend(project).average_out("edit", 7000)
    reqs, est, n_edit, n_meta = [], 0.0, 0, 0
    for sid, (item, pre, text) in work.items():
        if not project.meta(sid):
            user = _meta_user(project, item, pre, text)
            reqs.append(llm.Req(f"m{len(reqs)}", sys_meta, user, s["model"], "low", 4000, meta_schema,
                                {"kind": "meta", "id": sid}))
            est += llm.estimate(s["model"], len(user) + len(sys_meta), 300)
            n_meta += 1
        for piece, before in book.edit_walk(project, sid, text)["pending"]:
            user = prompts.edit_user(item["title"], _php_passages(pre), piece, before)
            reqs.append(llm.Req(f"e{len(reqs)}", sys_edit, user, s["model"], s["edit_effort"], 16000, None,
                                {"kind": "edit", "id": sid, "md5": textutil.md5(piece)}))
            est += llm.estimate(s["model"], len(user) + len(sys_edit), avg_out * textutil.blen(piece) / textutil.CHUNK)
            n_edit += 1
    return reqs, est, n_edit, n_meta


def estimate(project: Project, direct: bool | None = None) -> dict:
    """What the paid steps would cost now (no calls made): pre-pass and edit, with requests and dollars.
    The edit figure includes about 15% for parts asked again after failing the word check."""
    pre_reqs, pre_est = _pre_requests(project)
    _, pre_cost = _price(len(pre_reqs), pre_est, direct)
    reqs, est, n_edit, n_meta = _edit_requests(project, _edit_work(project))
    _, cost = _price(len(reqs), est, direct)
    return {"pre": len(pre_reqs), "pre_cost": pre_cost, "edit_parts": n_edit, "meta": n_meta,
            "sermons": len({r.tag["id"] for r in reqs}),
            "edit_cost": cost * 1.15, "spent": llm.Spend(project).total}


def edit(project: Project, budget: float, estimate_only: bool = False, direct: bool | None = None,
         rounds: int = 4, log=print) -> bool:
    """Edit every included sermon and get its metadata, in rounds (a part that fails the word check is asked
    again, then in halves). Returns True when everything is done."""
    handle = results(project, log)
    work = _edit_work(project)
    if not estimate_only:
        llm.collect_batches(project, handle, log)   # batches left open by an interrupted run
    for rnd in range(1, rounds + 1):
        control.check()
        reqs, est, n_edit, n_meta = _edit_requests(project, work)
        if not reqs:
            log("Everything is edited.")
            return True
        send_direct, cost = _price(len(reqs), est, direct)
        log(f"Round {rnd}: {n_edit} parts to edit, {n_meta} metadata requests: about {money(cost)}"
            + (" (sent directly)" if send_direct else " at batch prices"))
        if estimate_only:
            log(f"Allow about 15% more for parts redone after failing the word check (~${cost * 1.15:.2f} in all).")
            return False
        if not _budget_ok(project, cost, budget, log):
            return False
        _send(project, reqs, handle, send_direct, log)
    log(f"Stopped after {rounds} rounds; run again to finish what is left.")
    return False


# --- The book ---------------------------------------------------------------------------------------------------------

def _tag_list(s: str) -> list[str]:
    return [t.strip() for t in re.split(r"[;,]", s or "") if t.strip()]


def collect(project: Project, log=print) -> dict | None:
    """Every included sermon that is edited, ready for a book: {built, groups, report}; None when there are none.
    Quotations are checked here (answers kept in quote-checks.json). Shared by the Logos book and the print book."""
    s, catalog = project.settings, project.catalog
    tr, rules = project.translation(), book.series_rules(project)
    built, report, not_ready, unchecked = [], f"# {s['book_title']}\n\n", 0, 0
    checks = project.root / "quote-checks.json"   # yes/no answers only, never Bible text
    verdicts = (read_json(checks) or {}) if tr.online else None
    if tr.online:
        log(f"Checking quotations against the {tr.abbrev} ({tr.source}); answers from earlier builds are reused.")
    for sid, row in included(project).items():
        item, pre = catalog.get(sid), project.pre(sid)
        st = sermon_text(project, sid, row) if item and pre else None
        meta = project.meta(sid)
        w = book.edit_walk(project, sid, st[0]) if st else None
        if not w or w["text"] is None or not meta:
            not_ready += 1
            continue
        text = st[0]
        paras, quotes = book.paragraphs(w["text"], tr, verdicts)
        day = book.service_date(item, s)
        series = book.series(rules, pre, day, meta.get("series", ""), item, meta)
        passages = book.passages(pre)
        title = (row.get("title") or "").strip() or meta.get("title", "").strip() \
            or textutil.display_title(book.sermon_title(item, pre))
        speaker = (row.get("speaker") or "").strip() or book.speaker(meta.get("speaker", ""), s["pastor"])
        tags = [x for x in [meta.get("service", "")] if x not in ("", "Other")] + list(meta.get("occasions") or [])
        tags = list(dict.fromkeys(tags + _tag_list(row.get("tags", ""))))
        if series and series not in bible.BOOKS:
            tags.append(series)
        built.append({"id": sid, "item": item, "title": title, "date": day, "series": series or "Other sermons",
                      "passages": passages, "topics": meta.get("topics") or [], "speaker": speaker,
                      "venue": item.get("church") or s["church"], "paras": paras, "tags": tags,
                      "service": meta.get("service", ""), "occasions": list(meta.get("occasions") or []),
                      "quotes": quotes})
        t = project.transcript(sid)
        report += (f"## {title}\n\n- **Id:** {sid}; given title \"{item['title']}\"\n"
                   f"- **Date:** {day.isoformat()}; **Series:** {series or '—'}; **Speaker:** {speaker}\n"
                   f"- **Passages:** {'; '.join(passages)}; **Topics:** {'; '.join(meta.get('topics') or [])}"
                   f"; **Tags:** {'; '.join(tags) or '—'}\n"
                   f"- **Text:** {t['kind']}, {textutil.blen(text):,} chars, {len(paras)} paragraphs\n"
                   "- **Word check per part** (words kept / words new):\n")
        for p in w["rows"]:
            report += (f"  - part {p['part']}: {100 * p['kept']:.1f}% kept, {100 * p['added']:.1f}% new, longest run "
                       f"dropped {p['drop_run']} / added {p['add_run']} words"
                       + (" (second try)" if p.get("tries", 0) > 1 else "")
                       + (f" (split in two; {p['halves_ok']} of 2 halves passed)" if p.get("split") else "")
                       + ("" if p["ok"] else " — **some text left as transcribed**") + "\n")
        report += (f"- **Quotations** (✓ checked against the {tr.abbrev} and set apart; ✗ not confirmed, left in the "
                   "text; ? not checked yet, left in the text):\n")
        for q in quotes:
            bare = len(q["text"].split()) >= 25 and not re.search(r"[,.;:!?]", q["text"][:-2])
            short = q["text"] if len(q["text"]) <= 110 else q["text"][:109] + "…"
            mark = "?" if q["ok"] is None else "✓" if q["ok"] else "✗"
            unchecked += q["ok"] is None
            report += f"  - {mark} {q['ref']}: {short}" + (" — **unpunctuated**" if bare else "") + "\n"
        report += "\n"
    if verdicts is not None:
        write_json(checks, verdicts)
    if unchecked:
        log(f"{unchecked} quotation(s) couldn't be checked against the {tr.abbrev}: {tr.unavailable or 'no answer'}. "
            "They stay in the text for now. Build again later (it costs nothing) to check them.")
    if not_ready:
        log(f"{not_ready} included sermon(s) not edited yet (run edit first); left out of this build")
    if not built:
        log("Nothing to build.")
        return None

    count = Counter(b["series"] for b in built)
    for b in built:   # a series with one sermon in the book is no series
        if b["series"] != "Other sermons" and count[b["series"]] == 1:
            b["tags"] = [x for x in b["tags"] if x != b["series"]]
            b["series"] = "Other sermons"
    built.sort(key=lambda b: (b["date"], b["id"]))
    groups: dict[str, list[dict]] = {}
    for b in built:
        groups.setdefault(b["series"], []).append(b)
    return {"built": built, "groups": groups, "report": report}


def fmt(d: date) -> str:
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def build(project: Project, log=print, books: list[str] | None = None, sample: int = 0,
          use_word: bool = True) -> Path | None:
    """The books chosen ("books" in settings.json, unless given), from one pass over the sermons, and report.md.
    Returns the first book written. sample and use_word are for the print book (printbook.build_print)."""
    books = list(books or project.settings.get("books") or ["logos"])
    bad = [b for b in books if b not in BOOKS]
    if bad:
        raise SystemExit(f'Unknown book "{bad[0]}": "books" in settings.json takes {" and ".join(BOOKS)}')
    c = collect(project, log)
    if not c:
        return None
    project.path("output", "report.md").write_text(c["report"], encoding="utf-8")
    outs = []
    if "logos" in books:
        outs.append(logos_book(project, c, log))
    if "print" in books:
        outs.append(printbook.build_print(project, c, use_word=use_word, sample=sample, log=log))
        if "logos" not in books:
            log(f"  report: {project.root / 'output' / 'report.md'}")
    return next((o for o in outs if o), None)


def logos_book(project: Project, c: dict, log=print) -> Path:
    """The Logos Personal Book (.docx) and preview.md."""
    s, built, groups = project.settings, c["built"], c["groups"]
    doc, preview = book.Docx(), ""
    for name, lst in groups.items():
        span = lst[0]["date"].strftime("%B %Y") + (f" – {lst[-1]['date'].strftime('%B %Y')}" if len(lst) > 1 else "")
        doc.heading(f"{name} ({span})", 1)
        preview += f"# {name} ({span})\n\n"
        for b in lst:
            doc.heading(b["title"], 2, f"[[@Bible:{b['passages'][0]}]]" if b["passages"] else "")
            doc.table([("Sermon File Type", "Sermon"), ("Passages", "; ".join(b["passages"])),
                       ("Topics", "; ".join(b["topics"])), ("Tags", "; ".join(b["tags"])), ("Date", fmt(b["date"])),
                       ("Speakers", b["speaker"]), ("Venues", b["venue"])])
            item, links = b["item"], []
            if item.get("video"):
                doc.link("Video: ", item["video"], item["video"])
                links.append(f"**Video:** {item['video']}")
            audio = item.get("link") or item.get("url")
            if audio and item.get("source") == "feed":
                doc.link("Audio: ", "Listen to the sermon", audio)
                links.append(f"**Audio:** [Listen to the sermon]({audio})")
            preview += (f"## {b['title']}\n\n*{fmt(b['date'])} · {'; '.join(b['passages'])} · Topics: {'; '.join(b['topics'])}"
                        f" · Tags: {'; '.join(b['tags'])}*\n\n" + ("  \n".join(links) + "\n\n" if links else ""))
            for p in b["paras"]:
                if p["type"] == "quote":
                    doc.quote(p["text"], p["ref"])
                    preview += f"> {p['text']} **[{p['ref']}]**\n\n"
                else:
                    doc.para(p["text"])
                    preview += f"{p['text']}\n\n"
    name = re.sub(r'[<>:"/\\|?*]+', "", s["book_title"]).strip() or "Sermons"
    out = project.path("output", f"{name}.docx")
    size = doc.save(out)
    project.path("output", "preview.md").write_text(preview, encoding="utf-8")
    log(f"{out.name}: {len(built)} sermons in {len(groups)} series, {size // 1024:,} KB\n"
        f"  {out}\n  preview: {project.root / 'output' / 'preview.md'}\n  report:  {project.root / 'output' / 'report.md'}\n"
        f"Spending so far: ${llm.Spend(project).total:.2f}")
    return out


# --- Biography (print books) ------------------------------------------------------------------------------------------

BIO_HEADS = {"upbringing": "Upbringing", "family": "Family", "faith": "Coming to faith",
             "calling_and_training": "Call and training", "work_and_ministry": "Work and ministry",
             "church_history": "The church: its history", "church_today": "The church today", "other": "Other"}


def bio_facts(project: Project) -> list[dict]:
    """Every fact collected, in date order, with its sermon: {sid, date, title, category, statement, quote, when,
    speaker, sensitive}. Facts about the preacher's life come only from his own sermons (not a guest's);
    facts about the church come from any service."""
    s, catalog, rows = project.settings, project.catalog, read_review(project)
    out = []
    for f in sorted((project.root / "bio").glob("*.json")):
        sid = f.stem
        item, pre, meta = catalog.get(sid), project.pre(sid) or {}, project.meta(sid) or {}
        if not item or item.get("skip"):
            continue
        row = rows.get(sid, {})
        heard = (row.get("speaker") or "").strip() or meta.get("speaker", "")
        his = (pre.get("service_type") != "guest_or_missionary" and book.speaker(heard, s["pastor"]) == s["pastor"])
        title = (row.get("title") or "").strip() or meta.get("title") or textutil.display_title(book.sermon_title(item, pre))
        for x in (read_json(f) or {}).get("facts") or []:
            if x.get("category", "").startswith("church") or his:
                out.append({"sid": sid, "date": book.service_date(item, s), "title": title, **x})
    out.sort(key=lambda x: (list(BIO_HEADS).index(x.get("category", "other")) if x.get("category") in BIO_HEADS else 99,
                            x["date"], x["sid"]))
    return out


def bio_notes(project: Project, facts: list[dict]) -> Path:
    """output/biography-notes.md: every fact, under its heading, with the sermon and the words it came from."""
    s = project.settings
    md = (f"# Biography notes: {s['pastor']}" + (f" and {s['church']}" if s["church"] else "") + "\n\n"
          f"{len(facts)} facts from {len({x['sid'] for x in facts})} sermons, for writing the book's opening chapter. "
          "Each gives the sermon it came from and the words it is based on (speech-to-text, so names and numbers may "
          "be misheard). ⚠ marks what a family might not want printed; the draft leaves those out. "
          "\"Said by someone else\" is an introduction or a testimony, not the preacher himself.\n")
    head = None
    for x in facts:
        if x.get("category") != head:
            head = x.get("category")
            md += f"\n## {BIO_HEADS.get(head, head)}\n\n"
        md += (f"- {'⚠ ' if x.get('sensitive') else ''}{x['statement']}" + (f" *({x['when']})*" if x.get("when") else "")
               + f"  \n  “{x['quote']}”" + (" (said by someone else)" if x.get("speaker") == "someone_else" else "")
               + f" — *{x['title']}*, {fmt(x['date'])}\n")
    out = project.path("output", "biography-notes.md")
    out.write_text(md, encoding="utf-8")
    return out


def biography(project: Project, budget: float, draft: bool = False, estimate_only: bool = False,
              direct: bool | None = None, log=print) -> None:
    """Collect the biography notes (paid, about as much as the pre-pass) for transcripts that lack them, write
    output/biography-notes.md, and with draft, have the model write output/biography-draft.md from them (one
    call). The book prints biography.md in the book's folder: a copy of the draft that you have edited."""
    handle = results(project, log)
    reqs, est = _bio_requests(project)
    if reqs:
        send_direct, cost = _price(len(reqs), est, direct)
        log(f"Biography notes: {len(reqs)} transcripts, about {money(cost)}" + (" (sent directly)" if send_direct else " at batch prices"))
        if estimate_only or not _budget_ok(project, cost, budget, log):
            return
        _send(project, reqs, handle, send_direct, log)
    facts = bio_facts(project)
    notes = bio_notes(project, facts)
    log(f"{notes.name}: {len(facts)} facts ({sum(bool(x.get('sensitive')) for x in facts)} marked private)\n  {notes}")
    if not draft:
        return
    keep = [x for x in facts if not x.get("sensitive")]
    if not keep:
        log("Nothing to draft from.")
        return
    s = project.settings
    system = prompts.bio_draft_system(s["pastor"], s["church"])
    user = "\n".join(f"[{x['date'].isoformat()}] ({BIO_HEADS.get(x.get('category'), 'Other')}) {x['statement']}"
                     + (f" (when: {x['when']})" if x.get("when") else "")
                     + (" (said by someone else)" if x.get("speaker") == "someone_else" else "") for x in keep)
    cost = llm.estimate(s["model"], len(system) + len(user), 2500, batch=False)
    log(f"Drafting the biography from {len(keep)} facts: about {money(cost)}")
    if estimate_only or not _budget_ok(project, cost, budget, log):
        return
    out = project.path("output", "biography-draft.md")

    def store(tag, res):
        if res is not None and res.text.strip():
            out.write_text(res.text.strip() + "\n", encoding="utf-8")

    llm.run_direct(project, [llm.Req("bio-draft", system, user, s["model"], "medium", 6000, None, {"kind": "bio-draft"})], store)
    if out.exists():
        log(f"{out.name}: {out}\n  Edit it and save it as biography.md in the book's folder ({project.root}); "
            "the print book opens with biography.md. [check] marks what to verify.")


# --- Captions ---------------------------------------------------------------------------------------------------------

def make_captions(project: Project, log=print) -> int:
    """captions/{id}.srt and .vtt for every edited sermon whose transcript has timings."""
    n = skipped = 0
    for sid, row in included(project).items():
        t = project.transcript(sid)
        st = sermon_text(project, sid, row) if project.pre(sid) else None
        if not t or not st or not t.get("segments"):
            skipped += 1
            continue
        w = book.edit_walk(project, sid, st[0])
        if w["text"] is None:
            skipped += 1
            continue
        toks = captions.timed_tokens(t, st[1], w["segments"])
        cs = captions.cues(toks, t["segments"][-1]["end"])
        project.path("captions", f"{sid}.srt").write_text(captions.srt(cs), encoding="utf-8")
        project.path("captions", f"{sid}.vtt").write_text(captions.vtt(cs), encoding="utf-8")
        n += 1
    log(f"Captions: {n} written to {project.root / 'captions'}" + (f"; {skipped} without timings or edits" if skipped else ""))
    return n


# --- Status -----------------------------------------------------------------------------------------------------------

def counts(project: Project) -> dict:
    c = project.catalog
    live = [i for i in c.values() if not i.get("skip")]
    tx = [i for i in live if (project.root / "transcripts" / f"{i['id']}.json").exists()]
    pre = [i for i in tx if (project.root / "pre" / f"{i['id']}.json").exists()]
    inc = included(project) if pre else {}
    edited = 0
    for sid, row in inc.items():
        st = sermon_text(project, sid, row) if project.meta(sid) else None
        if st and book.edit_walk(project, sid, st[0])["text"] is not None:
            edited += 1
    return {"found": len(c), "skipped": len(c) - len(live), "transcribed": len(tx), "prepass": len(pre),
            "included": len(inc), "edited": edited, "spent": llm.Spend(project).total}


def status(project: Project, log=print) -> None:
    n = counts(project)
    log(f"Catalog: {n['found']} recordings ({n['skipped']} skipped)\nTranscribed: {n['transcribed']}\n"
        f"Pre-pass: {n['prepass']}\nIn the book (review.csv): {n['included']}\nEdited: {n['edited']}\n"
        f"Spent: ${n['spent']:.2f}")


def save_review(project: Project, rows: list[dict]) -> None:
    """Write review.csv as edited in the window."""
    with open(project.root / "review.csv", "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=REVIEW_COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: (r["date"], r["id"])))
