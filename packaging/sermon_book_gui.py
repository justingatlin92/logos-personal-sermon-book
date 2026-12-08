"""Entry point of Sermon Book.exe, the window."""
import multiprocessing
import sys

from sermonbook.gui import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
