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
_MINI_THUMB_CACHE_LIMIT = 1024
_MINI_THUMB_CACHE = OrderedDict()    # cover bytes digest -> 88x88 QImage
_MINI_THUMB_DISK_VERSION = "2"
_PATH_THUMB_DISK_VERSION = "1"
_MINI_THUMB_DISK_DIR = os.path.join(
    os.path.expanduser("~"), ".hrtf_audio_player", "cover_thumbs")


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


def _content_key(raw):
    return hashlib.blake2b(raw + b"|" + _MINI_THUMB_DISK_VERSION.encode(),
                           digest_size=16).digest()


def _thumb_disk_path(key_hex):
    return os.path.join(_MINI_THUMB_DISK_DIR, key_hex[:2], key_hex + ".png")


def _thumb_disk_get(key_hex):
    """Load a previously decoded thumbnail from disk (cheap small PNG)."""
    path = _thumb_disk_path(key_hex)
    try:
        if not os.path.exists(path):
            return None
        from PySide6.QtGui import QImage
        img = QImage(path)
        if img.isNull() or img.width() != _MINI_THUMB_SIZE or img.height() != _MINI_THUMB_SIZE:
            return None
        return img
    except Exception:
        return None


def _thumb_disk_set(key_hex, img):
    """Persist a thumbnail so the next launch skips tag reading and decoding."""
    path = _thumb_disk_path(key_hex)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if img.save(tmp, "PNG"):
            os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _square_thumb(img):
    """Center-crop to an exact square so rows never stretch the art."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage
    if img is None or img.isNull():
        return None
    size = _MINI_THUMB_SIZE
    if img.width() == size and img.height() == size:
        return img
    scaled = img.scaled(size, size, Qt.KeepAspectRatioByExpanding,
                        Qt.SmoothTransformation)
    if scaled.isNull():
        return None
    x = max(0, (scaled.width() - size) // 2)
    y = max(0, (scaled.height() - size) // 2)
    return scaled.copy(x, y, size, size)


def _decode_mini_thumb(raw):
    """Decode cover bytes straight to an 88x88 thumbnail.

    Lookup order is memory -> disk -> decode.  The disk tier makes repeat
    launches nearly free: no tag parsing and no 4 MB artwork decode, just an
    ~10 KB PNG per album.
    """
    if not raw:
        return None
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize
    from PySide6.QtGui import QImage, QImageReader

    digest = _content_key(raw)
    key_hex = digest.hex()
    cached = _thumb_cache_get(digest)
    if cached is not None and not cached.isNull():
        return cached

    disk = _thumb_disk_get(key_hex)
    if disk is not None and not disk.isNull():
        _thumb_cache_set(digest, disk)
        return disk

    size = _MINI_THUMB_SIZE
    data = QByteArray(raw)  # keep the buffer alive for the whole decode
    buf = QBuffer(data)
    buf.open(QIODevice.ReadOnly)
    reader = QImageReader(buf)
    original = reader.size()
    if original.isValid() and original.width() > 0 and original.height() > 0:
        # Scale the shorter side to 88 and let the longer side overflow, then
        # center-crop. This never upscales and never distorts the aspect.
        ow, oh = original.width(), original.height()
        if ow >= oh:
            target = QSize(max(size, int(round(size * ow / oh))), size)
        else:
            target = QSize(size, max(size, int(round(size * oh / ow))))
    else:
        target = QSize(size, size)
    reader.setScaledSize(target)
    img = reader.read()
    if img.isNull():
        src = QImage()
        if src.loadFromData(raw) and not src.isNull():
            img = src
    img = _square_thumb(img)
    if img is not None and not img.isNull():
        _thumb_cache_set(digest, img)
        _thumb_disk_set(key_hex, img)
        return img
    return None


def _path_map_path(key_hex):
    return os.path.join(_MINI_THUMB_DISK_DIR, "paths", key_hex[:2],
                        key_hex + ".txt")


def _mini_thumb_for_path(path):
    """Fast path-aware thumbnail lookup.

    The content thumbnail still needs the raw tag bytes, which means parsing
    every audio file on every launch. This node keeps a tiny mapping from
    (absolute path, file stamp, folder mtime) -> content digest, so an
    unchanged library resolves a cover with two stats and one ~10 KB PNG read,
    with no mutagen parse at all.
    """
    if not path:
        return None
    try:
        abs_path = os.path.abspath(path)
        st = os.stat(abs_path)
        folder = os.path.dirname(abs_path)
        fst = os.stat(folder)
    except OSError:
        return None

    sig = (f"{abs_path}|{st.st_size}|{st.st_mtime_ns}|"
           f"{fst.st_mtime_ns}|{_PATH_THUMB_DISK_VERSION}")
    map_key = hashlib.blake2b(sig.encode("utf-8"), digest_size=16).hexdigest()
    map_path = _path_map_path(map_key)

    content_hex = None
    try:
        with open(map_path, "r", encoding="ascii") as f:
            content_hex = f.read().strip() or None
    except OSError:
        content_hex = None

    if content_hex:
        try:
            digest = bytes.fromhex(content_hex)
        except ValueError:
            digest = None
        if digest is not None:
            cached = _thumb_cache_get(digest)
            if cached is not None and not cached.isNull():
                return cached
            disk = _thumb_disk_get(content_hex)
            if disk is not None and not disk.isNull():
                _thumb_cache_set(digest, disk)
                return disk

    raw = _extract_cover_bytes(path)
    img = _decode_mini_thumb(raw) if raw else None
    if img is not None and not img.isNull():
        content_hex = _content_key(raw).hex()
        tmp = f"{map_path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            os.makedirs(os.path.dirname(map_path), exist_ok=True)
            with open(tmp, "w", encoding="ascii") as f:
                f.write(content_hex)
            os.replace(tmp, map_path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass
    return img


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