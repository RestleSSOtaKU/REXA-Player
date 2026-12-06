"""
General helper functions for REXA player.
Lazy-load heavy modules (pyfar, scipy.signal.resample_poly, mutagen) on first use.
"""

import sys
import threading
import numpy as np

# Global caches for lazy-loaded modules
_pf = None
_resample_poly = None
_mutagen_mods = None
_mutagen_lock = threading.Lock()


def _get_pyfar():
    """Lazy-load pyfar on first use."""
    global _pf
    if _pf is None:
        import pyfar as pf
        _pf = pf
    return _pf


def _get_resample_poly():
    """Lazy-load scipy.signal.resample_poly on first use."""
    global _resample_poly
    if _resample_poly is None:
        from scipy.signal import resample_poly
        _resample_poly = resample_poly
    return _resample_poly


def _get_mutagen():
    """Lazy-load mutagen modules on first use."""
    global _mutagen_mods
    if _mutagen_mods is None:
        with _mutagen_lock:
            if _mutagen_mods is None:
                import mutagen
                from mutagen.flac import FLAC
                from mutagen.id3 import ID3
                from mutagen.mp3 import MP3
                from mutagen.mp4 import MP4
                _mutagen_mods = (mutagen, FLAC, ID3, MP3, MP4)
    return _mutagen_mods


# Theme and graph FPS constants (moved from main.py)
GLASS_THEMES = ("liquid_glass", "macos27_glass")
THEME_ORDER = ("classic", "light", "liquid_glass", "macos27_glass")
THEME_LABELS = {
    "classic": "Classic",
    "light": "Light",
    "liquid_glass": "Glass",
    "macos27_glass": "Glass 2.0",
}

_DEFAULT_WINDOW_WIDTH = 1160
_DEFAULT_WINDOW_HEIGHT = 880
_LIBRARY_BASE_HEIGHT = 760
_PEAK_LABEL_WIDTH = 224

_SCRIM_SLIDER_MIN = 50
_SCRIM_SLIDER_MAX = 100

GRAPH_FPS_TARGETS = (10, 30, 60, 120)
GRAPH_FPS_INTERVALS_MS = (100, 33, 16, 8)
GRAPH_FPS_DEFAULT_INDEX = 2
_GRAPH_PERF_WINDOW_SEC = 0.7
_GRAPH_PERF_SMOOTHING = 0.4


def _scrim_slider_to_alpha(value):
    """Convert Panel Scrim slider value (50-100) to alpha (0-255)."""
    value = max(_SCRIM_SLIDER_MIN, min(_SCRIM_SLIDER_MAX, int(value)))
    return int(round(255.0 * (value - _SCRIM_SLIDER_MIN) /
                     (_SCRIM_SLIDER_MAX - _SCRIM_SLIDER_MIN)))


def _alpha_to_scrim_slider(alpha):
    """Convert alpha (0-255) to Panel Scrim slider value (50-100)."""
    alpha = max(0, min(255, int(alpha)))
    return _SCRIM_SLIDER_MIN + int(round(
        50.0 * alpha / 255.0
    ))


def graph_fps_target(index):
    """Get target FPS from Graph FPS combo index."""
    if 0 <= index < len(GRAPH_FPS_TARGETS):
        return GRAPH_FPS_TARGETS[index]
    return GRAPH_FPS_TARGETS[-1]


def graph_fps_interval(index):
    """Get timer interval (ms) from Graph FPS combo index."""
    if 0 <= index < len(GRAPH_FPS_INTERVALS_MS):
        return GRAPH_FPS_INTERVALS_MS[index]
    return GRAPH_FPS_INTERVALS_MS[-1]


def is_light_surface(theme, appearance="dark"):
    """True for any bright surface, including the Glass 2.0 Light stage."""
    return theme == "light" or (theme == "macos27_glass" and appearance == "light")


def muted_text_color(theme, appearance="dark"):
    """Readable secondary text on light glass; old grey on dark themes."""
    return "#3c3c43" if is_light_surface(theme, appearance) else "#8e8e93"


def is_glass_theme(theme):
    """Check if theme is a glass theme."""
    return theme in GLASS_THEMES