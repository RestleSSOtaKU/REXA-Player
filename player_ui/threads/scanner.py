"""
Scanner thread for REXA player.
Scans a folder for audio files and extracts metadata.
"""

import os
from PySide6.QtCore import QThread, Signal

from .metadata import read_audio_tags


class ScannerThread(QThread):
    """Thread that scans a folder for audio files."""
    finished_scanning = Signal(list)

    def __init__(self, folder):
        super().__init__()
        self.folder = folder

    def run(self):
        tracks = []
        valid_exts = ('.flac', '.wav', '.mp3', '.m4a', '.ogg')

        for root, _, files in os.walk(self.folder):
            for file in files:
                if file.lower().endswith(valid_exts):
                    tracks.append(read_audio_tags(os.path.join(root, file)))
        self.finished_scanning.emit(tracks)