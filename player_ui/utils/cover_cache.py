"""
Cover art extraction and caching for REXA player.

Lazy, stamp-based LRU caches make repeated rows instant, and a content-keyed
thumbnail cache avoids decoding the same large cover art once per track in an album.
"""

import os
import hashlib
import threading
from collections import OrderedDict

from .helpers import _get_mutagen

# Cover cache configuration
_COVER_CACHE_LOCK = threading.Lock()
_COVER_MISS = object()
_COVER_CACHE_LIMIT = 512
_COVER_PATH_CACHE = OrderedDict()    # audio path -> (size, mtime_ns, embedded bytes or None)
_COVER_IMAGE_CACHE = OrderedDict()   # image path -> (size, mtime_ns, bytes)
_COVER_FOLDER_CACHE = OrderedDict()  # folder -> (dir_mtime_ns, chosen image path or None)

_MINI_THUMB_SIZE = 88
_MINI_THUMB_CACHE_LIMIT = 768
_MINI_THUMB_CACHE = OrderedDict()    # cover bytes digest -> 88x88 QImage


def _thumb_cache_get(key):
    """Get cached mini thumbnail by content hash."""
    if not key:
        return None
    from PySide6.QtGui import QImage
    with _COVER_CACHE_LOCK:
        img = _MINI_THUMB_CACHE.get(key)
        if img is None:
            return None
        _MINI_THUMB_CACHE.move_to_end(key)
        return QImage(img)


def _thumb_cache_set(key, img):
    """Set cached mini thumbnail by content hash."""
    if not key or img is None or img.isNull():
        return
    from PySide6.QtGui import QImage
    with _COVER_CACHE_LOCK:
        if key in _MINI_THUMB_CACHE:
            _MINI_THUMB_CACHE.move_to_end(key)
        elif len(_MINI_THUMB_CACHE) >= _MINI_THUMB_CACHE_LIMIT:
            _MINI_THUMB_CACHE.popitem(last=False)
        _MINI_THUMB_CACHE[key] = QImage(img)


def _decode_mini_thumb(raw):
    """Decode cover bytes straight to an 88x88 thumbnail, cached by content."""
    if not raw:
        return None
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize
    from PySide6.QtGui import QImage, QImageReader

    key = hashlib.blake2b(raw, digest_size=16).digest()
    cached = _thumb_cache_get(key)
    if cached is not None and not cached.isNull():
        return cached

    data = QByteArray(raw)  # keep the buffer alive for the whole decode
    buf = QBuffer(data)
    buf.open(QIODevice.ReadOnly)
    reader = QImageReader(buf)
    original = reader.size()
    if original.isValid() and original.width() > 0 and original.height() > 0:
        if original.width() >= original.height():
            target = QSize(
                _MINI_THUMB_SIZE,
                max(1, int(round(_MINI_THUMB_SIZE * original.height() / original.width()))),
            )
        else:
            target = QSize(
                max(1, int(round(_MINI_THUMB_SIZE * original.width() / original.height()))),
                _MINI_THUMB_SIZE,
            )
    else:
        target = QSize(_MINI_THUMB_SIZE, _MINI_THUMB_SIZE)
    reader.setScaledSize(target)
    img = reader.read()
    if img.isNull():
        src = QImage()
        if src.loadFromData(raw) and not src.isNull():
            img = src.scaled(_MINI_THUMB_SIZE, _MINI_THUMB_SIZE,
                             Qt.KeepAspectRatioByExpanding, Qt.FastTransformation)
    elif img.size() != QSize(_MINI_THUMB_SIZE, _MINI_THUMB_SIZE):
        img = img.scaled(_MINI_THUMB_SIZE, _MINI_THUMB_SIZE,
                         Qt.KeepAspectRatioByExpanding, Qt.FastTransformation)
    if not img.isNull():
        _thumb_cache_set(key, img)
        return img
    return None


def _cover_stamp(path):
    """Get (size, mtime_ns) tuple for a path, or None if not accessible."""
    try:
        st = os.stat(path)
        return (st.st_size, st.st_mtime_ns)
    except OSError:
        return None


def _cover_cache_get(cache, key, stamp):
    """Get value from cache if stamp matches, else return _COVER_MISS."""
    if stamp is None:
        return _COVER_MISS
    with _COVER_CACHE_LOCK:
        hit = cache.get(key, _COVER_MISS)
        if hit is _COVER_MISS or hit[0] != stamp:
            return _COVER_MISS
        cache.move_to_end(key)
        return hit[1]


def _cover_cache_set(cache, key, stamp, value):
    """Set value in cache with stamp, enforcing LRU limit."""
    if stamp is None:
        return
    with _COVER_CACHE_LOCK:
        if key in cache:
            cache.move_to_end(key)
        elif len(cache) >= _COVER_CACHE_LIMIT:
            cache.popitem(last=False)
        cache[key] = (stamp, value)


def _cached_image_bytes(path):
    """Read image file bytes with caching."""
    stamp = _cover_stamp(path)
    hit = _cover_cache_get(_COVER_IMAGE_CACHE, path, stamp)
    if hit is not _COVER_MISS:
        return hit
    with open(path, "rb") as f:
        data = f.read()
    _cover_cache_set(_COVER_IMAGE_CACHE, path, stamp, data)
    return data


def _folder_cover_image(folder, priority_names, img_exts):
    """Find cover image in folder, cached by directory mtime."""
    stamp = _cover_stamp(folder)
    hit = _cover_cache_get(_COVER_FOLDER_CACHE, folder, stamp)
    if hit is not _COVER_MISS:
        return hit
    chosen = None
    try:
        entries = [e for e in os.listdir(folder)
                   if e.lower().endswith(img_exts) and not e.startswith(".")]
        if entries:
            for p_name in priority_names:
                for e in entries:
                    stem = os.path.splitext(e)[0].lower()
                    if stem == p_name or stem.startswith(p_name):
                        chosen = os.path.join(folder, e)
                        break
                if chosen:
                    break
            if not chosen:
                entries.sort(key=lambda e: os.path.getsize(os.path.join(folder, e)),
                             reverse=True)
                chosen = os.path.join(folder, entries[0])
    except OSError:
        chosen = None
    _cover_cache_set(_COVER_FOLDER_CACHE, folder, stamp, chosen)
    return chosen


def _extract_cover_bytes(path):
    """Extract cover art bytes from audio file (embedded or external)."""
    stamp = _cover_stamp(path)
    embedded = _cover_cache_get(_COVER_PATH_CACHE, path, stamp)
    if embedded is not _COVER_MISS and embedded:
        return embedded

    # Only the embedded-tag result is keyed by the audio file stamp. External
    # art is rechecked every time because adding/replacing cover.jpg does not
    # touch the track's mtime; folder/image caches keep that lookup cheap.
    # 1. Check embedded tags (FLAC, MP3/ID3, MP4/M4A, Ogg/Opus)
    if embedded is _COVER_MISS:
        embedded = None
        try:
            mutagen, FLAC, ID3, MP3, MP4 = _get_mutagen()
            audio = mutagen.File(path)
            if audio:
                if isinstance(audio, FLAC) and audio.pictures:
                    embedded = audio.pictures[0].data
                elif getattr(audio, "tags", None):
                    if isinstance(audio.tags, ID3) or hasattr(audio.tags, "getall"):
                        for tag in audio.tags.values():
                            if getattr(tag, "FrameID", "") in ("APIC", "PIC"):
                                embedded = tag.data
                                break
                    if not embedded and "covr" in audio.tags:
                        embedded = bytes(audio.tags["covr"][0])
                    if not embedded and "metadata_block_picture" in audio.tags:
                        import base64
                        from mutagen.flac import Picture
                        pic = Picture(base64.b64decode(audio.tags["metadata_block_picture"][0]))
                        embedded = pic.data
        except Exception:
            embedded = None
        _cover_cache_set(_COVER_PATH_CACHE, path, stamp, embedded)
    if embedded:
        return embedded

    # 2. Fallback to external cover art in the track's folder (and the parent
    #    folder for CD1/Disc1). Folder scans are cached by directory mtime.
    try:
        folder = os.path.dirname(os.path.abspath(path))
        search_dirs = [folder]
        parent = os.path.dirname(folder)
        if os.path.basename(folder).lower().startswith(("cd", "disc", "disk")) and parent != folder:
            search_dirs.append(parent)

        img_exts = (".jpg", ".jpeg", ".png", ".webp", ".bmp")
        priority_names = ("cover", "folder", "front", "album", "albumart", "artwork", "scan")
        for d in search_dirs:
            image_path = _folder_cover_image(d, priority_names, img_exts)
            if image_path:
                return _cached_image_bytes(image_path)
    except Exception:
        pass
    return None