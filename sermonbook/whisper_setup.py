"""Whisper without setup: what the first transcription downloads, once, for every book, and how to remove it.

Everything goes in one folder, %LOCALAPPDATA%\\sermon-book (Windows) or ~/.local/share/sermon-book:

    models\\        the Whisper model (faster-whisper's large-v3-turbo, about 1.6 GB)
    cuda\\          NVIDIA's cuBLAS, cuDNN and NVRTC libraries, only on a computer with an NVIDIA card (about 1 GB
                   to download, 2 GB unpacked), taken from NVIDIA's packages on PyPI
    whisper.cpp\\   only when settings choose the whisper.cpp engine
    deno\\          only for YouTube, when no JavaScript runtime yt-dlp can use is installed (about 40 MB)
    installed.json what is there, and whether the graphics card failed (then the CPU is used from then on)

`cleanup()` removes it all; the next transcription downloads it again.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

from .project import read_json, write_json

UA = {"User-Agent": "sermon-book"}

# faster-whisper's model, by name (downloaded from Hugging Face by faster-whisper itself)
FW_MODEL = "large-v3-turbo"
# The CUDA libraries ctranslate2 4.x needs on Windows (CUDA 12, cuDNN 9), pinned to versions known to work
CUDA_WHEELS = {"nvidia-cublas-cu12": "12.9.2.10", "nvidia-cudnn-cu12": "9.28.1.4", "nvidia-cuda-nvrtc-cu12": "12.9.86"}
# whisper.cpp (optional engine)
GGML_MODEL = "ggml-large-v3-turbo-q5_0.bin"
GGML_URL = f"https://huggingface.co/ggerganov/whisper.cpp/resolve/main/{GGML_MODEL}"
RELEASES = "https://api.github.com/repos/ggml-org/whisper.cpp/releases?per_page=10"
# Deno, for YouTube: yt-dlp's solver for YouTube's JavaScript puzzle runs in it
DENO_URL = "https://github.com/denoland/deno/releases/latest/download/"


def tools_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else None
    d = Path(base) / "sermon-book" if base else Path.home() / ".local" / "share" / "sermon-book"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _state() -> dict:
    return read_json(tools_dir() / "installed.json", {})


def _set_state(**kv) -> None:
    write_json(tools_dir() / "installed.json", {**_state(), **kv})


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
            if total and done * 10 // total != shown:
                shown = done * 10 // total
                log(f"  {what}: {done * 100 // total}% of {total // 1048576} MB")
    os.replace(tmp, dst)
    return dst


# --- faster-whisper (the default engine) ------------------------------------------------------------------------------

def model_dir() -> Path:
    d = tools_dir() / "models"
    d.mkdir(exist_ok=True)
    return d


def _wheel_url(package: str, version: str) -> str:
    with urllib.request.urlopen(urllib.request.Request(f"https://pypi.org/pypi/{package}/{version}/json", headers=UA),
                                timeout=60) as r:
        files = json.loads(r.read().decode("utf-8"))["urls"]
    for f in files:
        if f["filename"].endswith("win_amd64.whl"):
            return f["url"]
    raise RuntimeError(f"no Windows build of {package} {version}")


def cuda_libs(log=print) -> Path:
    """The folder of CUDA DLLs, downloaded the first time (Windows with an NVIDIA card)."""
    d = tools_dir() / "cuda"
    if _state().get("cuda_libs") == CUDA_WHEELS and d.is_dir():
        return d
    log("Downloading NVIDIA's CUDA libraries for the graphics card (about 1 GB); this happens once")
    d.mkdir(exist_ok=True)
    for package, version in CUDA_WHEELS.items():
        whl = _download(_wheel_url(package, version), d / f"{package}.whl", package, log)
        with zipfile.ZipFile(whl) as z:
            for name in z.namelist():
                if name.lower().endswith(".dll") and "/bin/" in name:
                    (d / Path(name).name).write_bytes(z.read(name))
        whl.unlink()
    _set_state(cuda_libs=CUDA_WHEELS)
    return d


def use_cuda_libs(d: Path) -> None:
    os.add_dll_directory(str(d))
    os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")


def device(w: dict, log=print) -> tuple[str, str]:
    """(device, compute type) for faster-whisper. With an NVIDIA card: "cuda" and int8 weights with float16 math
    (several times faster than float16 on consumer cards), after making sure the CUDA libraries are there.
    Otherwise, or once the card has failed here, the CPU with int8."""
    want = w.get("device") or "auto"
    if want == "cpu" or (want == "auto" and (_state().get("cuda_failed") or not has_nvidia())):
        return "cpu", w.get("compute_type") or "int8"
    if os.name == "nt" and not w.get("own_cuda"):
        use_cuda_libs(cuda_libs(log))
    return "cuda", w.get("compute_type") or "int8_float16"


def gpu_failed() -> None:
    """Remember that the graphics card doesn't work here, so later runs go straight to the CPU."""
    _set_state(cuda_failed=True)


def model_present(name: str = FW_MODEL) -> bool:
    return any(model_dir().glob(f"models--*faster-whisper-{name}"))


# --- whisper.cpp (optional engine) --------------------------------------------------------------------------------------

def _release_asset(name: str) -> tuple[str, str]:
    """(release tag, download URL) of the newest release that carries this file."""
    with urllib.request.urlopen(urllib.request.Request(RELEASES, headers=UA), timeout=60) as r:
        for rel in json.loads(r.read().decode("utf-8")):
            for a in rel.get("assets") or []:
                if a["name"] == name:
                    return rel["tag_name"], a["browser_download_url"]
    raise SystemExit(f"Couldn't find {name} in the whisper.cpp releases. Download whisper.cpp yourself and set "
                     "whisper.binary in settings.json.")


def _install_build(gpu: bool, log) -> Path:
    d = tools_dir() / "whisper.cpp"
    d.mkdir(exist_ok=True)
    kind = "cpp_cuda" if gpu else "cpp_cpu"
    if kind in _state() and Path(_state()[kind]).exists():
        return Path(_state()[kind])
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
    _set_state(**{kind: str(exe)})
    return exe


def ggml_model(log=print) -> Path:
    m = model_dir() / GGML_MODEL
    if not m.exists():
        log(f"Downloading the Whisper model {GGML_MODEL} (about 575 MB); this happens once")
        _download(GGML_URL, m, "model", log)
    return m


def ensure_cpp(w: dict, log=print) -> tuple[str, str]:
    """(whisper-cli, model file) for the whisper.cpp engine: from settings when given, else downloaded."""
    model = w.get("model") or ""
    model = model if model.endswith(".bin") and Path(model).exists() else str(ggml_model(log))
    exe = w.get("binary") or ""
    if exe and (Path(exe).exists() or shutil.which(exe)):
        return exe, model
    if os.name == "nt":
        return str(_install_build(has_nvidia() and not _state().get("cuda_failed"), log)), model
    found = shutil.which("whisper-cli")
    if not found:
        hint = "brew install whisper-cpp" if sys.platform == "darwin" else "build it from github.com/ggml-org/whisper.cpp"
        raise SystemExit(f"whisper-cli not found. Install whisper.cpp ({hint}) or set whisper.binary in settings.json.")
    return found, model


def is_auto_gpu_cpp(exe: str) -> bool:
    return _state().get("cpp_cuda") == exe


# --- A JavaScript runtime, for YouTube ---------------------------------------------------------------------------------

def _deno_zip() -> str:
    arm = platform.machine().lower() in ("arm64", "aarch64")
    if os.name == "nt":
        return "deno-x86_64-pc-windows-msvc.zip"   # Windows on ARM runs it emulated
    if sys.platform == "darwin":
        return f"deno-{'aarch64' if arm else 'x86_64'}-apple-darwin.zip"
    return f"deno-{'aarch64' if arm else 'x86_64'}-unknown-linux-gnu.zip"


_JS: dict = {}


def js_runtimes(log=print) -> dict:
    """yt-dlp's js_runtimes option: where its solver for YouTube's JavaScript puzzle can run. A runtime already on
    the computer that yt-dlp accepts (Deno, Node, Bun or QuickJS, new enough) is used as it is; otherwise Deno is
    downloaded, once, into deno/ (and again if a later yt-dlp needs a newer one)."""
    if _JS:
        return _JS
    from yt_dlp.globals import supported_js_runtimes
    found = next((n for n, cls in supported_js_runtimes.value.items() if (i := cls().info) and i.supported), None)
    if found:
        _JS[found] = {}
        return _JS
    d = tools_dir() / "deno"
    exe = d / ("deno.exe" if os.name == "nt" else "deno")
    info = supported_js_runtimes.value["deno"](path=str(exe)).info if exe.exists() else None
    if not (info and info.supported):
        log("Downloading Deno (about 40 MB) for YouTube's JavaScript puzzle; this happens once")
        d.mkdir(exist_ok=True)
        z = _download(DENO_URL + _deno_zip(), d / "deno.zip", "Deno", log)
        with zipfile.ZipFile(z) as zf:
            zf.extract(exe.name, d)
        z.unlink()
        if os.name != "nt":
            exe.chmod(0o755)
    _JS["deno"] = {"path": str(exe)}
    return _JS


# --- Clean up ------------------------------------------------------------------------------------------------------------

def _size(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    # links (Hugging Face's cache points its snapshot files at shared blobs) are counted once, as the files they name
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file() and not f.is_symlink()) if p.exists() else 0


def downloads() -> list[tuple[str, Path, int]]:
    """(what, folder, bytes) for everything downloaded for transcription (and Deno, for YouTube)."""
    t = tools_dir()
    out = [("Whisper models", t / "models"), ("NVIDIA CUDA libraries", t / "cuda"), ("whisper.cpp", t / "whisper.cpp"),
           ("Deno (for YouTube)", t / "deno")]
    return [(what, p, _size(p)) for what, p in out if p.exists() and _size(p)]


def cleanup(log=print) -> int:
    """Remove every download; returns the bytes freed. The next transcription downloads what it needs again."""
    freed = 0
    _JS.clear()
    for what, p, size in downloads():
        shutil.rmtree(p, ignore_errors=True)
        freed += size
        log(f"  removed {what} ({size / 1e9:.1f} GB)")
    state = _state()
    for k in ("cuda_libs", "cpp_cuda", "cpp_cpu", "cuda_failed"):   # a fresh start: the card is tried again
        state.pop(k, None)
    write_json(tools_dir() / "installed.json", state)
    return freed
