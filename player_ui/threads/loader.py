"""
Audio loader thread for REXA player.
Loads audio files using ffmpeg/ffprobe.
"""

import json
import subprocess
import numpy as np
from PySide6.QtCore import QThread, Signal

from utils import get_binary_path, SUBPROCESS_FLAGS


class LoaderThread(QThread):
    """Thread that loads an audio file using ffmpeg."""
    finished_loading = Signal(bool, str)

    def __init__(self, filepath):
        super().__init__()
        self.filepath = filepath
        self.result_data = None
        self.result_fs = None

    def run(self):
        try:
            ffprobe_bin = get_binary_path('ffprobe')
            ffmpeg_bin = get_binary_path('ffmpeg')

            cmd = [ffprobe_bin, '-v', 'quiet', '-print_format', 'json', '-show_streams', self.filepath]
            result = subprocess.run(cmd, capture_output=True, text=True, **SUBPROCESS_FLAGS)
            info = json.loads(result.stdout)

            audio_stream = next((s for s in info.get('streams', []) if s.get('codec_type') == 'audio'), None)
            if not audio_stream:
                raise ValueError("No audio stream found in file.")

            fs = int(audio_stream.get('sample_rate', 48000))

            cmd = [ffmpeg_bin, '-nostdin', '-v', 'error', '-i', self.filepath, '-f', 'f32le', '-ac', '2', '-ar', str(fs), '-']
            process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **SUBPROCESS_FLAGS)
            raw_data, err = process.communicate()

            if process.returncode != 0 and not raw_data:
                self.finished_loading.emit(False, "")
                return

            data = np.frombuffer(raw_data, dtype=np.float32)
            self.result_data = np.ascontiguousarray(data.reshape(-1, 2))
            self.result_fs = fs

            self.finished_loading.emit(True, self.filepath)
        except Exception as e:
            print(f"LoaderThread error: {e}")
            self.finished_loading.emit(False, "")