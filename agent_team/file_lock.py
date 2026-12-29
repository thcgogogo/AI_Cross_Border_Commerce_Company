"""
file_lock.py — one at a time over all processes of the app, for work on files.

A server runs four web processes and the worker of the timed jobs. A lock of Python holds inside
one of them only; this one is a lock on a file, so it holds over all of them. It ends with the
process that has it, so a crash never leaves one behind.
"""
import os
import time
from contextlib import contextmanager

from . import config
from .fusion_runtime import _try_lock


def path(name):
    """Where the lock `name` of the whole server is."""
    return os.path.join(config.data_path("DATA_DIR", "data"), "locks", name + ".lock")


def take(path, wait=0.0):
    """An open file that holds the lock `path`, or None when another one still has it after `wait`
    seconds. Closing the file gives the lock back."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    held, until = open(path, "a+b"), time.monotonic() + wait
    while not _try_lock(held):
        if time.monotonic() >= until:
            held.close()
            return None
        time.sleep(0.02)
    return held


@contextmanager
def alone(name, wait, busy):
    """The body runs while no other process of the server does work of the same `name`. `busy` is
    raised when they still do after `wait` seconds."""
    held = take(path(name), wait)
    if held is None:
        raise busy
    with held:
        yield
