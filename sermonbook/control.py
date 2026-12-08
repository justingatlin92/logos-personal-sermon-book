"""Stopping a run from the window: the long loops call check() between items.

Stopping is always safe: every result is written as it arrives, open batches are recorded in batches.json and
collected next time, so a stopped run picks up where it left off.
"""
from __future__ import annotations

import threading

STOP = threading.Event()


class Stopped(BaseException):
    """Raised by check() once Stop was pressed (a BaseException, so per-item error handlers don't swallow it)."""


def check() -> None:
    if STOP.is_set():
        raise Stopped()


def sleep(seconds: float) -> None:
    """Wait, but wake up at once when Stop is pressed."""
    if STOP.wait(seconds):
        raise Stopped()
