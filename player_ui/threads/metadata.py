"""Metadata reading/repair thread for REXA player."""
import os
from PySide6.QtCore import QThread, Signal

from utils import _get_mutagen


def read_audio_tags(path):
    file = os.path.basename(path)
    title, artist, album, track_no, disc_no = file, "Unknown Artist", "Unknown Album", 0, 1

    def _first(val, default):
        if isinstance(val, (list, tuple)):
            return val[0] if val else default
        return val if val else default

    def _parse_num(val, default=0):
        try:
            s = str(_first(val, default)).split("/")[0]
            digits = "".join(c for c in s if c.isdigit())
            return int(digits) if digits else default
        except Exception:
            return default

    try:
        mutagen, FLAC, ID3, MP3, MP4 = _get_mutagen()
        audio = mutagen.File(path)
        if audio:
            if isinstance(audio, FLAC):
                title = _first(audio.get('title'), file)
                artist = _first(audio.get('artist'), "Unknown Artist")
                album = _first(audio.get('album'), "Unknown Album")
                track_no = _parse_num(audio.get('tracknumber'), 0)
                disc_no = _parse_num(audio.get('discnumber'), 1)
            elif isinstance(audio, (MP3, MP4)) and audio.tags:
                if isinstance(audio.tags, ID3):
                    title = str(audio.tags.get('TIT2', file)) or file
                    artist = str(audio.tags.get('TPE1', "Unknown Artist")) or "Unknown Artist"
                    album = str(audio.tags.get('TALB', "Unknown Album")) or "Unknown Album"
                    track_no = _parse_num(audio.tags.get('TRCK', 0), 0)
                    disc_no = _parse_num(audio.tags.get('TPOS', 1), 1)
                else:
                    title = _first(audio.tags.get('©nam'), file)
                    artist = _first(audio.tags.get('©ART'), "Unknown Artist")
                    album = _first(audio.tags.get('©alb'), "Unknown Album")
                    trkn = _first(audio.tags.get('trkn'), (0, 0))
                    disk = _first(audio.tags.get('disk'), (1, 0))
                    track_no = int(trkn[0]) if isinstance(trkn, (list, tuple)) and trkn else 0
                    disc_no = int(disk[0]) if isinstance(disk, (list, tuple)) and disk else 1
    except Exception:
        pass
    return {'path': path, 'title': title, 'artist': artist, 'album': album, 'track_no': track_no, 'disc_no': disc_no}


class MetadataRepairThread(QThread):
    finished_repair = Signal()

    def __init__(self, tracks):
        super().__init__()
        self.tracks = tracks

    def run(self):
        for t in self.tracks:
            if os.path.exists(t.get('path', '')):
                info = read_audio_tags(t['path'])
                t['album'] = info['album']
                t['track_no'] = info['track_no']
                t['disc_no'] = info['disc_no']
        self.finished_repair.emit()
