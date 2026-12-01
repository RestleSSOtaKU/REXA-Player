"""
macOS system audio tap loader for REXA player.
Loads libhuq_tap.dylib on demand (user-space CoreAudio Process Tap).
"""

import sys
import os
import ctypes

_mac_tap_lib = None


def _get_mac_tap():
    """Lazy-load the macOS system audio tap library."""
    global _mac_tap_lib
    if _mac_tap_lib is None and sys.platform == "darwin":
        dylib = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "macos_tap", "libhuq_tap.dylib")
        if not os.path.exists(dylib):
            from .resources import get_resource_path
            dylib = get_resource_path("libhuq_tap.dylib")
        if os.path.exists(dylib):
            lib = ctypes.CDLL(dylib)
            lib.huq_tap_start.restype = ctypes.c_double
            lib.huq_tap_stop.restype = None
            lib.huq_tap_read.argtypes = [ctypes.POINTER(ctypes.c_float), ctypes.c_uint32]
            lib.huq_tap_read.restype = ctypes.c_uint32
            _mac_tap_lib = lib
    return _mac_tap_lib