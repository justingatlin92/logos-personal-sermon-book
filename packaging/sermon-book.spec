# PyInstaller spec: one folder holding "Sermon Book.exe" (the window) and sermonbook.exe (the command line).
#   .venv\Scripts\pyinstaller packaging\sermon-book.spec --noconfirm
# Whisper models and the NVIDIA libraries are not bundled: the program downloads them on first use, as it
# does when run from source.
import os
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

ROOT = os.path.dirname(SPECPATH)
datas = (collect_data_files("sermonbook") + collect_data_files("faster_whisper")
         + copy_metadata("keyring") + copy_metadata("sermon-book"))
hidden = ["keyring.backends.Windows", "keyring.backends.macOS", "keyring.backends.SecretService",
          "keyring.backends.chainer", "keyring.backends.fail", "keyring.backends.null"]
excludes = ["pytest", "IPython", "matplotlib", "torch", "tensorflow", "pandas", "scipy"]


def analysis(script):
    return Analysis([os.path.join(SPECPATH, script)], pathex=[ROOT], datas=datas, hiddenimports=hidden,
                    excludes=excludes, noarchive=False)


gui, cli = analysis("sermon_book_gui.py"), analysis("sermonbook_cli.py")


def exe(a, name, console):
    return EXE(PYZ(a.pure), a.scripts, [], exclude_binaries=True, name=name, console=console, upx=False,
               icon=None)


COLLECT(exe(gui, "Sermon Book", False), gui.binaries, gui.datas,
        exe(cli, "sermonbook", True), cli.binaries, cli.datas,
        name="Sermon Book", upx=False)
