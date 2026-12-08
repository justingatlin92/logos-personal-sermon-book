"""Whisper without setup: the first transcription downloads whisper.cpp and a model, once, for every book.

Windows: the whisper.cpp release build for an NVIDIA card (about 700 MB, CUDA included) when the computer has one,
else the CPU build (8 MB); plus the model ggml-large-v3-turbo-q5_0.bin (about 575 MB). They go in
%LOCALAPPDATA%\\sermon-book\\whisper. On a Mac or Linux, whisper-cli comes from the system (Homebrew:
`brew install whisper-cpp`); the model is downloaded the same way.
Settings whisper.binary and whisper.model, when filled in, are used instead.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

from .project import read_json, write_json

MODEL = "ggml-large-v3-turbo-q5_0.bin"
MODEL_URL = f"https://huggingface.co/ggerganov/whisper.cpp/resolve/main/{MODEL}"
RELEASES = "https://api.github.com/repos/ggml-org/whisper.cpp/releases?per_page=10"
UA = {"User-Agent": "sermon-book"}


def tools_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else None
    d = Path(base) / "sermon-book" / "whisper" if base else Path.home() / ".local" / "share" / "sermon-book" / "whisper"
    d.mkdir(parents=True, exist_ok=True)
    return d


def has_nvidia() -> bool:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return False
    try:
        return subprocess.run([smi, "-L"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _download(url: str, dst: Path, what: str, log) -> Path:
    tmp = dst.with_name(dst.name + ".part")
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done, shown = 0, -1
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            f.write(b)
            done += len(b)
            if total:
                pct = done * 100 // total
                if pct // 10 != shown:
                    shown = pct // 10
                    log(f"  {what}: {pct}% of {total // 1048576} MB")
    os.replace(tmp, dst)
    return dst


def _release_asset(name: str) -> tuple[str, str]:
    """(release tag, download URL) of the newest release that carries this file."""
    with urllib.request.urlopen(urllib.request.Request(RELEASES, headers=UA), timeout=60) as r:
        for rel in json.loads(r.read().decode("utf-8")):
            for a in rel.get("assets") or []:
                if a["name"] == name:
                    return rel["tag_name"], a["browser_download_url"]
    raise SystemExit(f"Couldn't find {name} in the whisper.cpp releases. Download whisper.cpp yourself and set "
                     "whisper.binary in settings.json (see the README).")


def _install_build(gpu: bool, log) -> Path:
    d = tools_dir()
    kind = "cuda" if gpu else "cpu"
    state = read_json(d / "installed.json", {})
    if kind in state and Path(state[kind]).exists():
        return Path(state[kind])
    name = "whisper-bin-win-cuda-12.4.0-x64.zip" if gpu else "whisper-bin-x64.zip"
    tag, url = _release_asset(name)
    log(f"Downloading whisper.cpp {tag} ({'for the NVIDIA card' if gpu else 'for the CPU'}); this happens once")
    z = _download(url, d / name, "whisper.cpp", log)
    target = d / f"{kind}-{tag}"
    with zipfile.ZipFile(z) as zf:
        zf.extractall(target)
    z.unlink()
    exe = next(target.rglob("whisper-cli.exe"), None)
    if not exe:
        raise SystemExit(f"whisper-cli.exe not found in {name}")
    state[kind] = str(exe)
    write_json(d / "installed.json", state)
    return exe


def model_file(log=print) -> Path:
    m = tools_dir() / MODEL
    if not m.exists():
        log(f"Downloading the Whisper model {MODEL} (about 575 MB); this happens once")
        _download(MODEL_URL, m, "model", log)
    return m


def ensure(w: dict, log=print, cpu_only: bool = False) -> tuple[str, str]:
    """(whisper-cli, model file): from settings when given, else installed (downloaded the first time)."""
    model = w.get("model") or ""
    model = model if model and Path(model).exists() else str(model_file(log))
    exe = w.get("binary") or ""
    if exe and (Path(exe).exists() or shutil.which(exe)):
        return exe, model
    if os.name == "nt":
        gpu = has_nvidia() and not cpu_only and not read_json(tools_dir() / "installed.json", {}).get("cuda_failed")
        return str(_install_build(gpu, log)), model
    found = shutil.which("whisper-cli")
    if not found:
        hint = "brew install whisper-cpp" if sys.platform == "darwin" else "build it from github.com/ggml-org/whisper.cpp"
        raise SystemExit(f"whisper-cli not found. Install whisper.cpp ({hint}) or set whisper.binary in settings.json.")
    return found, model


def gpu_failed() -> None:
    """Remember that the NVIDIA build doesn't run here, so later runs go straight to the CPU build."""
    f = tools_dir() / "installed.json"
    write_json(f, {**read_json(f, {}), "cuda_failed": True})


def is_auto_gpu(exe: str) -> bool:
    return read_json(tools_dir() / "installed.json", {}).get("cuda") == exe
