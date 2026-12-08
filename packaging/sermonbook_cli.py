"""Entry point of sermonbook.exe, the command line (with no command, it opens the window)."""
import multiprocessing
import sys

from sermonbook.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
