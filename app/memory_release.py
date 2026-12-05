"""Return freed heap pages to the OS after a large transient allocation.

Measured on the VPS (glibc): a Target Companies run peaks about 100-130 MiB
above baseline (mostly the Greenhouse job-board JSON). Python frees those
objects, but glibc keeps the freed pages, so the service stayed at the peak
level between runs. ``malloc_trim(0)`` hands free pages back; it does not
collect garbage or touch live objects. No-op where glibc is unavailable.
"""
from __future__ import annotations

import ctypes
import sys
from pathlib import Path


def current_rss_mib() -> int | None:
    try:
        for line in Path("/proc/self/status").read_text(encoding="ascii").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def release_freed_heap(*, loader=ctypes.CDLL, platform: str = sys.platform) -> bool:
    """True when glibc malloc_trim ran; False on other platforms or any failure."""
    if not platform.startswith("linux"):
        return False
    try:
        trim = loader("libc.so.6").malloc_trim
        trim.argtypes = [ctypes.c_size_t]
        trim.restype = ctypes.c_int
        trim(0)
    except (OSError, AttributeError, TypeError):
        return False
    return True
