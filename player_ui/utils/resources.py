"""
Resource path resolution for REXA player.
Handles frozen (PyInstaller) and development environments.
"""

import sys
import os


SUBPROCESS_FLAGS = {"creationflags": 0x08000000} if sys.platform == "win32" else {}


if getattr(sys, 'frozen', False):
    class DummyWriter:
        def write(self, *args, **kwargs):
            pass
        def flush(self, *args, **kwargs):
            pass
    sys.stdout = DummyWriter()
    sys.stderr = DummyWriter()


def get_binary_path(bin_name):
    """Get path to a bundled or system binary."""
    exe_name = f"{bin_name}.exe" if sys.platform == "win32" else bin_name
    if getattr(sys, 'frozen', False):
        bundle_dir = getattr(sys, '_MEIPASS', os.path.dirname(sys.executable))
        bundled = os.path.join(bundle_dir, "bin", exe_name)
        if os.path.exists(bundled):
            return bundled
    if sys.platform == "darwin":
        for prefix in ("/opt/homebrew/bin", "/usr/local/bin"):
            cand = os.path.join(prefix, exe_name)
            if os.path.exists(cand):
                return cand
    return bin_name


def get_resource_path(filename):
    """Get path to a bundled resource file."""
    if getattr(sys, 'frozen', False):
        bundle_dir = getattr(sys, '_MEIPASS', os.path.dirname(sys.executable))
        return os.path.join(bundle_dir, filename)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", filename)