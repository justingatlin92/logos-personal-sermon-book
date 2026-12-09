"""Transcripts with timings: Whisper on the machine, YouTube captions, or transcript and caption files.

transcripts/{id}.json: {"kind": "whisper" | "youtube captions" | "caption file" | "text file",
                         "text": the whole transcript, "segments": [{"start": s, "end": s, "text": ...}]}
The text is the segments' text joined with single spaces, so each word of it has a time (see token_times).
A plain-text or Word transcript has no segments.
"""
from __future__ import annotations

import html
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.request
import wave
import zipfile
from pathlib import Path

from . import control
from .project import Project, read_json, write_json
from .textutil import php_trim

_WS = re.compile(r"[ \t\n\r\f\v]+")


# --- Segments and times ---------------------------------------------------------------------------------------------

def joined(segments: list[dict]) -> str:
    return " ".join(t for t in (php_trim(_WS.sub(" ", s["text"])) for s in segments) if t)


def token_times(segments: list[dict]) -> list[float]:
    """The start time of every whitespace token of joined(segments), spread evenly through its segment by
    character position."""
    out = []
    for s in segments:
        t = php_trim(_WS.sub(" ", s["text"]))
        if not t:
            continue
        span, pos = max(0.0, s["end"] - s["start"]), 0
        for w in t.split(" "):
            out.append(s["start"] + span * pos / max(1, len(t)))
            pos += len(w) + 1
    return out


def _clock(s: str) -> float:
    """"01:02:03,456", "02:03.456" or "1:02:03.4" -> seconds."""
    parts = s.strip().replace(",", ".").split(":")
    total = 0.0
    for p in parts:
        total = total * 60 + float(p)
    return total


def parse_captions(raw: str) -> list[dict]:
    """SRT or WebVTT cues -> segments. YouTube's automatic captions repeat each line in the next cue (a
    rolling two-line display) and carry word timings in tags: both are removed, as is a line repeated
    from the cue before."""
    segs, last = [], None
    for block in re.split(r"\n\s*\n", raw.replace("\r", "")):
        lines = [ln for ln in block.split("\n") if ln.strip()]
        k = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if k is None:
            continue
        m = re.match(r"\s*([\d:.,]+)\s*-->\s*([\d:.,]+)", lines[k])
        if not m:
            continue
        start, end = _clock(m.group(1)), _clock(m.group(2))
        new = []
        for ln in lines[k + 1:]:
            ln = html.unescape(re.sub(r"<[^>]*>", "", ln))
            ln = php_trim(_WS.sub(" ", ln))
            if ln == "" or ln == last:
                continue
            new.append(ln)
            last = ln
        if new:
            segs.append({"start": round(start, 3), "end": round(end, 3), "text": " ".join(new)})
    return segs


def docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8")
    paras = []
    for p in re.findall(r"<w:p[ >].*?</w:p>", xml, re.S):
        t = "".join(re.findall(r"<w:t(?: [^>]*)?>([^<]*)</w:t>", p))
        if t.strip():
            paras.append(html.unescape(t))
    return "\n\n".join(paras)


def read_file(path: Path) -> dict:
    """A transcript or caption file -> transcript."""
    ext = path.suffix.lower()
    if ext == ".docx":
        return {"kind": "text file", "text": docx_text(path), "segments": []}
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    if ext in (".srt", ".vtt"):
        segs = parse_captions(raw)
        return {"kind": "caption file", "text": joined(segs), "segments": segs}
    if ext == ".json":
        data = json.loads(raw)
        if "transcription" in data:   # whisper.cpp -oj
            segs = [{"start": x["offsets"]["from"] / 1000, "end": x["offsets"]["to"] / 1000, "text": x["text"]} for x in data["transcription"]]
        else:                         # openai-whisper / faster-whisper style
            segs = [{"start": x["start"], "end": x["end"], "text": x["text"]} for x in data.get("segments", [])]
        return {"kind": "caption file", "text": joined(segs), "segments": segs}
    return {"kind": "text file", "text": raw.strip(), "segments": []}


# --- Audio ----------------------------------------------------------------------------------------------------------

def to_wav(src: Path, dst: Path) -> float:
    """Decode any audio or video file to 16 kHz mono WAV (what whisper.cpp reads). Returns its length in seconds."""
    import av
    frames = 0
    with av.open(str(src)) as c, wave.open(str(dst), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        res = av.AudioResampler(format="s16", layout="mono", rate=16000)
        for frame in c.decode(audio=0):
            for f in res.resample(frame):
                w.writeframes(bytes(f.planes[0])[: f.samples * 2])
                frames += f.samples
        for f in res.resample(None):
            w.writeframes(bytes(f.planes[0])[: f.samples * 2])
            frames += f.samples
    return frames / 16000


def _download(url: str, dst: Path) -> Path:
    tmp = dst.with_name(dst.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (sermon-book podcast reader)"})
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            f.write(b)
    os.replace(tmp, dst)
    return dst


def _ydl_opts(project: Project, **more) -> dict:
    """YouTube keeps a video's audio behind a JavaScript puzzle: always for a signed-in session (cookies_from_browser),
    and for more videos over time without one. yt-dlp's solver (yt-dlp-ejs, which yt-dlp[default] installs) runs in
    a JavaScript runtime: the computer's own, or Deno downloaded once (whisper_setup.js_runtimes)."""
    from . import whisper_setup
    yt = project.settings.get("youtube") or {}
    o = {"quiet": True, "no_warnings": True, "js_runtimes": whisper_setup.js_runtimes(), **more}
    if yt.get("cookies_from_browser"):
        o["cookiesfrombrowser"] = (yt["cookies_from_browser"],)
    return o


def youtube_info(project: Project, vid: str, fresh: bool = False) -> dict:
    """What YouTube says about a video: kept in youtube/{id}.json when the audio was downloaded, else asked now.
    fresh: always ask (the caption links aren't kept)."""
    kept = None if fresh else read_json(project.root / "youtube" / f"{vid}.json")
    if kept:
        return kept
    import yt_dlp
    with yt_dlp.YoutubeDL(_ydl_opts(project, skip_download=True)) as y:
        return y.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)


_YT_KEEP = ("id", "title", "description", "upload_date", "timestamp", "release_timestamp", "duration", "channel",
            "uploader", "webpage_url", "chapters", "tags", "live_status")


def _keep_youtube_info(project: Project, info: dict) -> None:
    """Keep the download's own answer (title, description, upload time, chapters), so it is never asked again."""
    write_json(project.path("youtube", f"{info['id']}.json"),
               {k: info[k] for k in _YT_KEEP if info.get(k) is not None})


def audio_file(project: Project, item: dict) -> Path:
    """The recording on disk: a local file, or a download into audio/ (a YouTube video's details into youtube/)."""
    if item.get("path"):
        return Path(item["path"])
    have = list((project.root / "audio").glob(f"{item['id']}.*"))
    have = [p for p in have if not p.name.endswith(".part")]
    if have:
        return have[0]
    folder = project.path("audio", "x").parent
    if item["source"] == "youtube":
        import yt_dlp
        opts = _ydl_opts(project, format="bestaudio[ext=m4a]/bestaudio", outtmpl=str(folder / f"{item['id']}.%(ext)s"))
        with yt_dlp.YoutubeDL(opts) as y:
            try:
                info = y.extract_info(item["video"], download=True)
            except yt_dlp.utils.DownloadError as e:
                if "Requested format is not available" not in str(e):
                    raise
                # the puzzle went unsolved: YouTube has changed it since this yt-dlp was released
                raise RuntimeError("YouTube didn't offer this video's audio, which usually means YouTube has changed "
                                   "since this version was made. Update the program (from source: pip install -U "
                                   "\"yt-dlp[default]\") and try again.") from None
            _keep_youtube_info(project, y.sanitize_info(info))
            return Path(y.prepare_filename(info))
    ext = Path(urllib.request.urlparse(item["url"]).path).suffix or ".mp3"
    return _download(item["url"], folder / f"{item['id']}{ext}")


# --- Whisper --------------------------------------------------------------------------------------------------------

def whisper_cpp(audio: Path, w: dict, log=print) -> list[dict]:
    """whisper.cpp, downloaded on first use when settings don't name one. If the NVIDIA build fails (an old
    driver), the CPU build is used from then on."""
    from . import whisper_setup
    exe, model = whisper_setup.ensure_cpp(w, log)
    try:
        return _run_whisper_cpp(exe, model, audio, w)
    except RuntimeError as e:
        if not whisper_setup.is_auto_gpu_cpp(exe):
            raise
        log(f"  The NVIDIA build of whisper.cpp failed ({str(e)[:200]}); switching to the CPU build")
        whisper_setup.gpu_failed()
        exe, model = whisper_setup.ensure_cpp(w, log)
        return _run_whisper_cpp(exe, model, audio, w)


def _run_whisper_cpp(exe: str, model: str, audio: Path, w: dict) -> list[dict]:
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "audio.wav"
        to_wav(audio, wav)
        cmd = [exe, "-m", model, "-f", str(wav), "-l", "en", "-oj", "-of", str(Path(tmp) / "out"), "-np"]
        if w.get("prompt"):
            cmd += ["--prompt", w["prompt"]]
        if w.get("threads"):
            cmd += ["-t", str(w["threads"])]
        cmd += [str(a) for a in w.get("extra_args") or []]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        out = Path(tmp) / "out.json"
        if r.returncode != 0 or not out.exists():
            raise RuntimeError(f"whisper.cpp failed ({r.returncode}): {(r.stderr or '').strip()[-500:]}")
        data = json.loads(out.read_bytes().decode("utf-8", errors="replace"))
    return [{"start": x["offsets"]["from"] / 1000, "end": x["offsets"]["to"] / 1000, "text": x["text"]}
            for x in data.get("transcription", [])]


_FW: dict = {}


def _fw_model(name: str, w: dict, log, cpu: bool = False):
    from faster_whisper import WhisperModel
    from . import whisper_setup
    dev, compute = ("cpu", "int8") if cpu else whisper_setup.device(w, log)
    key = (name, dev)
    if key not in _FW:
        if not whisper_setup.model_present(name):
            log(f"Downloading the Whisper model {name} (about 1.6 GB); this happens once")
        kw = {"cpu_threads": os.cpu_count() or 4} if dev == "cpu" else {}
        try:
            _FW[key] = WhisperModel(name, device=dev, compute_type=compute, download_root=str(whisper_setup.model_dir()), **kw)
        except ValueError:   # a compute type this device can't do
            _FW[key] = WhisperModel(name, device=dev, compute_type="default", download_root=str(whisper_setup.model_dir()), **kw)
    return _FW[key]


def faster_whisper(audio: Path, w: dict, log=print) -> list[dict]:
    """faster-whisper: on the NVIDIA card when there is one (its libraries downloaded on first use), else the CPU.
    If the card fails, the CPU is used from then on."""
    from . import whisper_setup
    name = w.get("model") or whisper_setup.FW_MODEL

    def run(model):
        segments, _ = model.transcribe(str(audio), language="en", beam_size=5, vad_filter=True,
                                       condition_on_previous_text=False, initial_prompt=w.get("prompt") or None)
        out = []
        for s in segments:   # transcribed as they are read: Stop takes effect within a few seconds
            control.check()
            out.append({"start": round(s.start, 3), "end": round(s.end, 3), "text": s.text})
        return out

    model = _fw_model(name, w, log)
    try:
        return run(model)
    except RuntimeError as e:   # CUDA libraries that won't load, an old driver, too little graphics memory
        if model.model.device != "cuda":
            raise
        log(f"  The graphics card failed ({str(e)[:200]}); using the CPU from now on (slower)")
        whisper_setup.gpu_failed()
        return run(_fw_model(name, w, log, cpu=True))


# --- The step -------------------------------------------------------------------------------------------------------

def transcribe_one(project: Project, item: dict) -> dict:
    s = project.settings
    if item["source"] == "transcripts":
        return read_file(Path(item["path"]))
    if item["source"] == "youtube" and item.get("mode") == "captions":
        info = youtube_info(project, item["id"], fresh=True)
        subs = info.get("subtitles") or {}
        auto = info.get("automatic_captions") or {}
        pick = next((subs[k] for k in subs if k.startswith("en")), None) or auto.get("en-orig") or auto.get("en")
        vtt = next((f for f in pick or [] if f.get("ext") == "vtt"), None)
        if not vtt:
            raise RuntimeError("no English captions")
        with urllib.request.urlopen(vtt["url"], timeout=60) as r:
            segs = parse_captions(r.read().decode("utf-8", errors="replace"))
        return {"kind": "youtube captions", "text": joined(segs), "segments": segs, "info": _yt_meta(info)}
    w = s["whisper"]
    if w["engine"] == "none":
        raise RuntimeError("whisper is turned off (whisper.engine = none)")
    audio = audio_file(project, item)   # a YouTube download keeps the video's details too: one request, not two
    info = youtube_info(project, item["id"]) if item["source"] == "youtube" else None
    t0 = time.time()
    segs = whisper_cpp(audio, w) if w["engine"] == "whisper.cpp" else faster_whisper(audio, w)
    out = {"kind": "whisper", "engine": w["engine"], "model": Path(w.get("model") or "").name,
           "seconds": round(time.time() - t0), "text": joined(segs), "segments": segs}
    if info:
        out["info"] = _yt_meta(info)
    if not w.get("keep_audio") and not item.get("path"):
        audio.unlink(missing_ok=True)
    return out


def _yt_meta(info: dict) -> dict:
    ts = info.get("release_timestamp") or info.get("timestamp")
    from datetime import datetime, timezone
    return {"date": datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z") if ts else "",
            "minutes": round((info.get("duration") or 0) / 60, 1)}


def transcribe(project: Project, ids: list[str] | None = None, log=print) -> None:
    catalog = project.catalog
    s = project.settings
    # dates compare as text; a YouTube date has a time after it ("2024-03-17T15:00Z"), so the end is the day's last
    lo, hi = (s.get("date_from") or "0000"), (s.get("date_to") or "9999") + "~"
    todo = [i for i in catalog.values() if not i.get("skip") and (ids is None or i["id"] in ids)
            and (ids is not None or lo <= (i.get("date") or "") <= hi)
            and not (project.root / "transcripts" / f"{i['id']}.json").exists()]
    pause = (project.settings.get("youtube") or {}).get("pause", 20)
    log(f"Transcribing {len(todo)} recording(s)")
    for n, item in enumerate(todo, 1):
        control.check()
        if n > 1 and item["source"] == "youtube" and pause:
            control.sleep(pause)   # YouTube asks for a sign-in after many quick downloads
        try:
            t = transcribe_one(project, item)
        except SystemExit:
            raise
        except Exception as e:  # noqa: BLE001 - one bad file mustn't stop the run
            log(f"[{n}/{len(todo)}] {item['id']} {item['title'][:50]}: FAILED {type(e).__name__}: {e}")
            continue
        info = t.pop("info", None)
        if info:   # a YouTube video's exact upload time and length
            catalog = project.catalog
            catalog[item["id"]].update({k: v for k, v in info.items() if v})
            project.save_catalog(catalog)
        write_json(project.path("transcripts", f"{item['id']}.json"), t)
        log(f"[{n}/{len(todo)}] {item['id']} {item['title'][:50]}: {t['kind']}, {len(t['text']):,} chars"
            + (f" in {t['seconds'] / 60:.1f} min" if "seconds" in t else ""))
