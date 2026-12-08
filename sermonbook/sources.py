"""Where sermons come from: a podcast feed, a folder of audio, a folder of transcripts, or a YouTube channel.

`scan(project)` reads every source in settings.json and adds what it finds to the catalog (sermons.json).
A catalog item: id, source (feed | audio | transcripts | youtube), title, date (ISO; a YouTube date is the
upload time in UTC), minutes, church, and where to get it: url (audio to download), path (a local file),
video (a YouTube watch link) and link (an episode page), which go in the book as links.

A source in settings.json:
    {"type": "feed", "url": "https://.../feed"}
    {"type": "audio", "path": "D:/Sermons/audio"}
    {"type": "transcripts", "path": "D:/Sermons/text"}
    {"type": "youtube", "url": "https://www.youtube.com/@church", "mode": "audio" | "captions"}
"""
from __future__ import annotations

import hashlib
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from .project import Project

AUDIO_EXT = {".mp3", ".m4a", ".mp4", ".wav", ".ogg", ".oga", ".opus", ".flac", ".aac", ".wma", ".webm", ".m4v", ".mov"}
TEXT_EXT = {".txt", ".srt", ".vtt", ".docx", ".json"}
NS = {"itunes": "http://www.itunes.com/dtds/podcast-1.0.dtd", "atom": "http://www.w3.org/2005/Atom"}
UA = {"User-Agent": "Mozilla/5.0 (sermon-book podcast reader)"}


def _id(prefix: str, key: str) -> str:
    return f"{prefix}-{hashlib.md5(key.encode('utf-8')).hexdigest()[:10]}"


# --- Podcast feeds ----------------------------------------------------------------------------------------------

def _seconds(s: str | None) -> int:
    """itunes:duration: "3725", "62:05" or "1:02:05"."""
    if not s:
        return 0
    try:
        parts = [int(float(x)) for x in s.strip().split(":")]
    except ValueError:
        return 0
    total = 0
    for p in parts:
        total = total * 60 + p
    return total


def read_feed(url: str, log=print) -> list[dict]:
    """Every episode of a feed. Pages are followed through rel="next"; a Logos Sermons feed (whose next link
    is malformed after page 2) is paged as ?next=2/{offset}."""
    logos = "sermons.logos.com" in url
    items, guids, page, offset = [], set(), url, 0
    while page and offset < 20000:
        req = urllib.request.Request(page, headers=UA)
        root = ET.fromstring(urllib.request.urlopen(req, timeout=60).read())
        channel = root.find("channel")
        if channel is None:
            raise SystemExit(f"Not an RSS feed: {url}")
        church = (channel.findtext("title") or "").strip()
        new = 0
        for it in channel.findall("item"):
            enc = it.find("enclosure")
            guid = (it.findtext("guid") or (enc.get("url") if enc is not None else "") or "").strip()
            if not guid or guid in guids or enc is None:
                continue
            guids.add(guid)
            new += 1
            when = it.findtext("pubDate")
            try:
                d = parsedate_to_datetime(when).date().isoformat() if when else ""
            except (TypeError, ValueError):
                d = ""
            items.append({
                "id": _id("f", guid), "source": "feed", "title": (it.findtext("title") or "").strip(), "date": d,
                "minutes": round(_seconds(it.findtext("itunes:duration", namespaces=NS)) / 60, 1),
                "url": enc.get("url"), "link": (it.findtext("link") or "").strip(), "church": church, "feed": url,
            })
        if not new:
            break
        offset += len(channel.findall("item"))
        if logos:
            page = f"{url}{'&' if '?' in url else '?'}next=2/{offset}"
        else:
            nxt = [a.get("href") for a in channel.findall("atom:link", NS) if a.get("rel") == "next"]
            page = nxt[0] if nxt and nxt[0] != page else None
    log(f"  feed: {len(items)} episodes")
    return items


# --- Local files --------------------------------------------------------------------------------------------------

_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def date_from_name(name: str) -> str:
    """A date in a file name: 2024-03-17, 20240317, 03-17-2024, 3.17.24, "March 17 2024"."""
    def ok(y, m, d):
        try:
            y = int(y)
            y = y + 2000 if y < 100 else y
            return date(y, int(m), int(d)).isoformat() if 1950 < y < 2100 else ""
        except ValueError:
            return ""
    for pat, order in ((r"(?<!\d)(\d{4})[-_. ]?(\d{2})[-_. ]?(\d{2})(?!\d)", "ymd"),
                       (r"(?<!\d)(\d{1,2})[-_.](\d{1,2})[-_.](\d{2}|\d{4})(?!\d)", "mdy")):
        for m in re.finditer(pat, name):
            g = m.groups()
            d = ok(g[0], g[1], g[2]) if order == "ymd" else ok(g[2], g[0], g[1])
            if d:
                return d
    m = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})\b", name, re.I)
    if m:
        return ok(m.group(3), _MONTHS[m.group(1).lower()], m.group(2))
    return ""


def title_from_name(name: str) -> str:
    t = re.sub(r"(?<!\d)(\d{4})[-_. ]?(\d{2})[-_. ]?(\d{2})(?!\d)|(?<!\d)\d{1,2}[-_.]\d{1,2}[-_.](\d{4}|\d{2})(?!\d)", " ", name)
    t = re.sub(r"[_]+", " ", t)
    t = re.sub(r"\s*[-–]\s*$|^\s*[-–]\s*", "", re.sub(r"\s+", " ", t).strip())
    return t.strip(" -–") or name


def _tags(path: Path) -> dict:
    try:
        import mutagen
        f = mutagen.File(path, easy=True)
    except Exception:  # noqa: BLE001 - unreadable tags: the file name has to do
        return {}
    if f is None:
        return {}
    first = lambda k: (f.get(k) or [""])[0] if hasattr(f, "get") else ""  # noqa: E731
    return {"title": first("title"), "date": first("date"), "artist": first("artist"),
            "minutes": round(getattr(f.info, "length", 0) / 60, 1)}


def read_folder(folder: str, kind: str, log=print) -> list[dict]:
    root = Path(folder)
    if not root.is_dir():
        raise SystemExit(f"Not a folder: {folder}")
    exts = AUDIO_EXT if kind == "audio" else TEXT_EXT
    items = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in exts:
            continue
        rel = p.relative_to(root).as_posix()
        tags = _tags(p) if kind == "audio" else {}
        d = date_from_name(rel) or date_from_name(tags.get("date", "")) or (tags.get("date", "")[:10] if re.match(r"\d{4}-\d\d-\d\d", tags.get("date", "")) else "")
        if not d:
            d = datetime.fromtimestamp(p.stat().st_mtime).date().isoformat()
        items.append({"id": _id("a" if kind == "audio" else "t", rel), "source": kind,
                      "title": (tags.get("title") or "").strip() or title_from_name(p.stem), "date": d,
                      "minutes": tags.get("minutes", 0), "path": str(p), "church": "", "speaker_tag": tags.get("artist", "")})
    log(f"  {kind} folder: {len(items)} files")
    return items


# --- YouTube ------------------------------------------------------------------------------------------------------

def read_channel(url: str, mode: str, log=print) -> list[dict]:
    """The channel's videos and past livestreams (yt-dlp, without downloading anything)."""
    import yt_dlp
    base = url.rstrip("/")
    base = re.sub(r"/(videos|streams|live|featured)$", "", base)
    items, seen = [], set()
    opts = {"extract_flat": "in_playlist", "quiet": True, "skip_download": True, "ignoreerrors": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        for tab in ("streams", "videos"):
            info = ydl.extract_info(f"{base}/{tab}", download=False) or {}
            for e in info.get("entries") or []:
                if not e or not e.get("id") or e["id"] in seen:
                    continue
                seen.add(e["id"])
                ts = e.get("timestamp") or e.get("release_timestamp")
                d = datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z") if ts else ""
                if not d and e.get("upload_date"):
                    u = e["upload_date"]
                    d = f"{u[:4]}-{u[4:6]}-{u[6:8]}"
                items.append({"id": e["id"], "source": "youtube", "mode": mode, "title": (e.get("title") or "").strip(),
                              "date": d, "minutes": round((e.get("duration") or 0) / 60, 1),
                              "video": f"https://www.youtube.com/watch?v={e['id']}", "church": info.get("channel") or info.get("uploader") or ""})
    log(f"  YouTube: {len(items)} videos")
    return items


# --- Scan -----------------------------------------------------------------------------------------------------------

def scan(project: Project, log=print) -> dict:
    s = project.settings
    if not s["sources"]:
        raise SystemExit('No sources in settings.json. Add one with: sermonbook add feed|audio|transcripts|youtube ...')
    catalog = project.catalog
    found = 0
    for src in s["sources"]:
        t = src.get("type")
        log(f"Scanning {t}: {src.get('url') or src.get('path')}")
        if t == "feed":
            items = read_feed(src["url"], log)
        elif t in ("audio", "transcripts"):
            items = read_folder(src["path"], t, log)
        elif t == "youtube":
            items = read_channel(src["url"], src.get("mode", "audio"), log)
        else:
            raise SystemExit(f"Unknown source type: {t}")
        for it in items:
            # A source's own church (a guest pulpit, a sister church) > the book's church > the feed/channel name
            it["church"] = src.get("church") or s["church"] or it.get("church", "")
            short = it.get("minutes") and it["minutes"] < s["min_minutes"]
            old = catalog.get(it["id"], {})
            it["skip"] = old.get("skip", "too short" if short else "")
            if it["source"] == "youtube" and not it.get("date") and old.get("date"):
                it["date"] = old["date"]
            catalog[it["id"]] = {**old, **it}
            found += 0 if old else 1
    project.save_catalog(catalog)
    log(f"{len(catalog)} recordings in the catalog ({found} new); "
        f"{sum(1 for v in catalog.values() if v.get('skip'))} skipped as shorter than {s['min_minutes']} minutes")
    return catalog
