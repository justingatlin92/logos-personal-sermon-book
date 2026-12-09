"""sermonbook: build a Logos Personal Book from a church's sermons.

    sermonbook init D:\\MyBook --church "First Baptist Church" --pastor "John Smith" --title "Sermons of John Smith"
    sermonbook add feed https://.../feed            (or: audio FOLDER | transcripts FOLDER | youtube URL [--captions])
    sermonbook key anthropic                        paste your Anthropic API key (kept in Windows Credential Manager)
    sermonbook run --budget 5                       scan, transcribe, pre-pass, edit, build, captions

Run inside the book's folder, or give -p FOLDER. Each step can also be run on its own: scan, transcribe,
prepass, review, edit, build, captions, status.
"""
from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from . import __version__, pipeline, sources, transcribe
from .project import DEFAULTS, KEYS, Project, get_key, set_key


def _project(args) -> Project:
    p = Project(args.project)
    if not (p.root / "settings.json").exists():
        raise SystemExit(f"No settings.json in {p.root}. Start with: sermonbook init FOLDER")
    return p


def _budget(p: Project, args) -> float:
    b = args.budget if getattr(args, "budget", None) is not None else p.settings.get("budget", 5.0)
    return float(b)


def cmd_init(args):
    root = Path(args.folder).resolve()
    root.mkdir(parents=True, exist_ok=True)
    p = Project(root)
    if (root / "settings.json").exists():
        raise SystemExit(f"{root} already has a settings.json")
    s = {k: v for k, v in DEFAULTS.items()}
    s.update({"book_title": args.title or (f"Sermons of {args.pastor}" if args.pastor else "Sermons"),
              "church": args.church or "", "pastor": args.pastor or "", "translation": args.translation, "budget": 5.0})
    p.save_settings(s)
    print(f"Created {root / 'settings.json'}. Next: sermonbook -p \"{root}\" add feed|audio|transcripts|youtube ...")


def cmd_add(args):
    p = _project(args)
    s = p.settings
    src = {"type": args.type}
    if args.type in ("feed", "youtube"):
        src["url"] = args.where
    else:
        if not Path(args.where).is_dir():
            raise SystemExit(f"Not a folder: {args.where}")
        src["path"] = str(Path(args.where).resolve())
    if args.type == "youtube":
        src["mode"] = "captions" if args.captions else "audio"
    if args.church:
        src["church"] = args.church
    s["sources"] = [x for x in s["sources"] if x != src] + [src]
    p.save_settings(s)
    print(f"Added {args.type}: {args.where}")
    if args.type == "youtube" and args.captions:
        print("Note: YouTube's automatic captions drop and mishear words; most caption parts fail the word check "
              "and stay as transcribed. Whisper (the default) gives a much better book. See the README.")


def cmd_key(args):
    if args.name not in KEYS:
        raise SystemExit(f"Keys: {', '.join(KEYS)}")
    value = args.value or getpass.getpass(f"Paste your {args.name} key (it won't show): ").strip()
    if not value:
        raise SystemExit("No key given")
    set_key(args.name, value)
    print(f"Saved the {args.name} key in the system's credential store.")


def cmd_bibles(args):
    from .bible import list_bibles
    key = get_key("api.bible")
    if not key:
        raise SystemExit("Save your API.Bible key first: sermonbook key api.bible")
    for b in list_bibles(key, args.language):
        print(f"{b['id']}  {b['abbreviation']:<10} {b['name']}")


def cmd_setup(args):
    from . import whisper_setup
    from .project import DEFAULTS
    p = Path(args.project)
    w = Project(p).settings["whisper"] if (p / "settings.json").exists() else dict(DEFAULTS["whisper"])
    if args.cpu:
        w["device"] = "cpu"
    if w["engine"] == "whisper.cpp":
        exe, model = whisper_setup.ensure_cpp(w)
        print(f"whisper.cpp is ready:\n  {exe}\n  {model}")
        return
    transcribe._fw_model(w.get("model") or whisper_setup.FW_MODEL, w, print, cpu=args.cpu)
    dev = "the graphics card" if any(k[1] == "cuda" for k in transcribe._FW) else "the CPU"
    print(f"Whisper is ready, on {dev}. Downloads are in {whisper_setup.tools_dir()}")


def cmd_check(args):
    """What the program can see on this computer, for setting up and for asking for help (no key is shown)."""
    import keyring

    from . import bible, whisper_setup
    print(f"Sermon Book {__version__}{' (Windows program)' if getattr(sys, 'frozen', False) else ''}, "
          f"Python {sys.version.split()[0]}")
    print(f"Key store: {type(keyring.get_keyring()).__name__}")
    for name in KEYS:
        print(f"  {name} key: {'saved' if get_key(name) else 'not saved'}")
    print(f"NVIDIA graphics card: {'yes' if whisper_setup.has_nvidia() else 'no'}")
    print(f"Whisper model downloaded: {'yes' if whisper_setup.model_present() else 'no'}")
    try:
        ok = bible.quote_verified("For God so loved the world that he gave his one and only Son", "John 3:16",
                                  bible.Shared("NIV"), None)
        print(f"Shared Bible service: {'working' if ok else 'answered, but the check failed'}")
    except Exception as e:  # noqa: BLE001
        print(f"Shared Bible service: not reachable ({e})")
    import av
    import ctranslate2
    import faster_whisper
    print(f"Whisper parts: faster-whisper {faster_whisper.__version__}, CTranslate2 {ctranslate2.__version__}, "
          f"PyAV {av.__version__}")


def cmd_cleanup(args):
    from . import whisper_setup
    items = whisper_setup.downloads()
    audio = Path(args.project) / "audio"
    kept = [f for f in audio.glob("*") if f.is_file()] if audio.is_dir() else []
    if not items and not kept:
        print("Nothing to clean up.")
        return
    for what, path, size in items:
        print(f"  {what}: {size / 1e9:.1f} GB  ({path})")
    if kept:
        print(f"  Downloaded audio in this book: {sum(f.stat().st_size for f in kept) / 1e9:.1f} GB  ({audio})")
    if not args.yes:
        print("Run again with --yes to remove these. Transcripts and the book are kept; a later transcription "
              "downloads Whisper again.")
        return
    freed = whisper_setup.cleanup()
    for f in kept:
        freed += f.stat().st_size
        f.unlink()
    print(f"Freed {freed / 1e9:.1f} GB.")


def cmd_scan(args):
    sources.scan(_project(args))


def cmd_transcribe(args):
    transcribe.transcribe(_project(args), args.ids.split(",") if args.ids else None)


def cmd_prepass(args):
    p = _project(args)
    pipeline.prepass(p, _budget(p, args), args.estimate, _direct(args))


def cmd_review(args):
    pipeline.write_review(_project(args))


def cmd_edit(args):
    p = _project(args)
    pipeline.edit(p, _budget(p, args), args.estimate, _direct(args))


def cmd_build(args):
    books = [b for b in pipeline.BOOKS if getattr(args, b)] or None   # none named: "books" in settings.json
    pipeline.build(_project(args), books=books, sample=args.sample, use_word=not args.no_word)


def cmd_print(args):
    pipeline.build(_project(args), books=["print"], sample=args.sample, use_word=not args.no_word)


def cmd_bio(args):
    p = _project(args)
    pipeline.biography(p, _budget(p, args), draft=args.draft, estimate_only=args.estimate, direct=_direct(args))


def cmd_captions(args):
    pipeline.make_captions(_project(args))


def cmd_status(args):
    pipeline.status(_project(args))


def cmd_run(args):
    p = _project(args)
    budget = _budget(p, args)
    if not get_key("anthropic"):
        raise SystemExit("No Anthropic API key. Run: sermonbook key anthropic")
    sources.scan(p)
    transcribe.transcribe(p)
    pipeline.prepass(p, budget, False, _direct(args))
    pipeline.write_review(p)
    if pipeline.edit(p, budget, False, _direct(args)):
        pipeline.build(p)
        pipeline.make_captions(p)


def _direct(args):
    return True if getattr(args, "direct", False) else (False if getattr(args, "batch", False) else None)


def main(argv=None) -> int:
    if not (sys.argv[1:] if argv is None else argv):   # no command: open the window
        from .gui import main as gui_main
        return gui_main()
    ap = argparse.ArgumentParser(prog="sermonbook", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-p", "--project", default=".", help="the book's folder (default: this folder)")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    x = sub.add_parser("init", help="start a book in a new folder")
    x.add_argument("folder")
    x.add_argument("--church")
    x.add_argument("--pastor")
    x.add_argument("--title", help="the book's title")
    x.add_argument("--translation", default="KJV", choices=["KJV", "ESV", "NASB", "NIV", "NLT", "API.Bible"],
                   help="KJV is built in; ESV, NASB (1995), NIV and NLT need no key; API.Bible needs your own key")
    x.set_defaults(fn=cmd_init)

    x = sub.add_parser("add", help="add a source of sermons")
    x.add_argument("type", choices=["feed", "audio", "transcripts", "youtube"])
    x.add_argument("where", help="feed or channel URL, or a folder")
    x.add_argument("--captions", action="store_true", help="YouTube: use the captions instead of Whisper (faster, worse)")
    x.add_argument("--church", help="the church these sermons were preached at, if not the book's church")
    x.set_defaults(fn=cmd_add)

    x = sub.add_parser("key", help="save an API key: anthropic, esv or api.bible")
    x.add_argument("name")
    x.add_argument("value", nargs="?")
    x.set_defaults(fn=cmd_key)

    x = sub.add_parser("setup", help="download Whisper now (otherwise the first transcription does it)")
    x.add_argument("--cpu", action="store_true", help="use the CPU even if there is an NVIDIA card")
    x.set_defaults(fn=cmd_setup)

    sub.add_parser("check", help="what the program can see: keys saved, graphics card, Whisper, the Bible service"
                   ).set_defaults(fn=cmd_check)

    x = sub.add_parser("cleanup",help="remove the Whisper downloads (and this book's downloaded audio) when finished")
    x.add_argument("--yes", action="store_true", help="remove them (without it, only lists them)")
    x.set_defaults(fn=cmd_cleanup)

    x = sub.add_parser("bibles", help="list the translations your API.Bible key can read")
    x.add_argument("--language", default="eng")
    x.set_defaults(fn=cmd_bibles)

    for name, fn, h in (("scan", cmd_scan, "find recordings in the sources"),
                        ("review", cmd_review, "write review.csv (what goes in the book)"),
                        ("captions", cmd_captions, "write caption files for the edited sermons"),
                        ("status", cmd_status, "how far along the book is")):
        sub.add_parser(name, help=h).set_defaults(fn=fn)

    x = sub.add_parser("build", help='build the books in "books" in settings.json (no API calls)')
    x.add_argument("--logos", action="store_true", help="the Logos Personal Book (with --print: both)")
    x.add_argument("--print", action="store_true", help="the print book")
    x.add_argument("--sample", type=int, default=0, help="print book: only the first N sermons, to try the layout")
    x.add_argument("--no-word", action="store_true", help="print book: don't open Word to fill in page numbers and make the PDF")
    x.set_defaults(fn=cmd_build)

    x = sub.add_parser("print", help="build the print book only (.docx, and its PDF through Word); same as build --print")
    x.add_argument("--sample", type=int, default=0, help="only the first N sermons, to try the layout")
    x.add_argument("--no-word", action="store_true", help="don't open Word to fill in page numbers and make the PDF")
    x.set_defaults(fn=cmd_print)

    x = sub.add_parser("transcribe", help="transcribe recordings with Whisper (or fetch captions)")
    x.add_argument("--ids", help="only these ids, comma-separated")
    x.set_defaults(fn=cmd_transcribe)

    for name, fn, h in (("prepass", cmd_prepass, "find each sermon's start, end and passage (paid)"),
                        ("bio", cmd_bio, "print book: collect what the sermons say about the preacher and the church "
                                         "into biography-notes.md; --draft writes a biography to edit (paid)"),
                        ("edit", cmd_edit, "edit the sermons and get their metadata (paid)"),
                        ("run", cmd_run, "every step, start to finish")):
        x = sub.add_parser(name, help=h)
        x.add_argument("--budget", type=float, help="stop before total spending passes this many US dollars")
        if name != "run":
            x.add_argument("--estimate", action="store_true", help="show the cost only")
        if name == "bio":
            x.add_argument("--draft", action="store_true", help="also write output/biography-draft.md from the notes")
        g = x.add_mutually_exclusive_group()
        g.add_argument("--direct", action="store_true", help="send requests now (full price)")
        g.add_argument("--batch", action="store_true", help="use the Batch API (half price, can take hours)")
        x.set_defaults(fn=fn)

    args = ap.parse_args(argv)
    try:
        args.fn(args)
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again to carry on where it left off.")
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
