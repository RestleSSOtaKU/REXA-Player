"""Best-effort detection of the active output stream format.

macOS CoreAudio exposes each output device's current stream format.  If the
stream is float, samples above 0 dBFS are representable and are not clipped by
the HAL; if it is integer, CoreAudio (or the DAC) truncates them at full scale.

This is used only for the peak scope's visual language: a hard ceiling is
drawn only when the output path cannot carry float headroom.  Detection is
best-effort and cached; on failure we assume float-capable so we never raise a
false clipping warning.
"""

from __future__ import annotations

import ctypes
import sys

_FOURCC = lambda s: int.from_bytes(s.encode("ascii"), "big")

_kAudioObjectSystemObject = 1
_kAudioObjectPropertyScopeGlobal = _FOURCC("glob")
_kAudioObjectPropertyScopeOutput = _FOURCC("outp")
_kAudioObjectPropertyElementMain = 0
_kAudioHardwarePropertyDefaultOutputDevice = _FOURCC("dOut")
_kAudioHardwarePropertyDevices = _FOURCC("dev#")
_kAudioDevicePropertyStreamFormat = _FOURCC("sfmt")
_kAudioDevicePropertyDeviceNameCFString = _FOURCC("lnam")
_kAudioFormatFlagIsFloat = 1
_kCFStringEncodingUTF8 = 0x08000100


class _PropertyAddress(ctypes.Structure):
    _fields_ = [
        ("mSelector", ctypes.c_uint32),
        ("mScope", ctypes.c_uint32),
        ("mElement", ctypes.c_uint32),
    ]


class _StreamFormat(ctypes.Structure):
    _fields_ = [
        ("mSampleRate", ctypes.c_double),
        ("mFormatID", ctypes.c_uint32),
        ("mFormatFlags", ctypes.c_uint32),
        ("mBytesPerPacket", ctypes.c_uint32),
        ("mFramesPerPacket", ctypes.c_uint32),
        ("mBytesPerFrame", ctypes.c_uint32),
        ("mChannelsPerFrame", ctypes.c_uint32),
        ("mBitsPerChannel", ctypes.c_uint32),
        ("mReserved", ctypes.c_uint32),
    ]


def _load():
    if sys.platform != "darwin":
        return None, None
    try:
        ca = ctypes.CDLL(
            "/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
        cf = ctypes.CDLL(
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    except OSError:
        return None, None
    ca.AudioObjectGetPropertyData.argtypes = [
        ctypes.c_uint32, ctypes.POINTER(_PropertyAddress), ctypes.c_uint32,
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
    ca.AudioObjectGetPropertyData.restype = ctypes.c_int32
    ca.AudioObjectGetPropertyDataSize.argtypes = [
        ctypes.c_uint32, ctypes.POINTER(_PropertyAddress), ctypes.c_uint32,
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    ca.AudioObjectGetPropertyDataSize.restype = ctypes.c_int32
    cf.CFStringGetCString.argtypes = [
        ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    cf.CFStringGetCString.restype = ctypes.c_bool
    return ca, cf


_CA, _CF = _load()


def _get_u32(obj, selector, scope=_kAudioObjectPropertyScopeGlobal):
    addr = _PropertyAddress(selector, scope, _kAudioObjectPropertyElementMain)
    size = ctypes.c_uint32(4)
    out = ctypes.c_uint32(0)
    status = _CA.AudioObjectGetPropertyData(
        obj, ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(out))
    if status != 0:
        return None
    return out.value


def _get_name(obj):
    addr = _PropertyAddress(
        _kAudioDevicePropertyDeviceNameCFString,
        _kAudioObjectPropertyScopeGlobal,
        _kAudioObjectPropertyElementMain)
    size = ctypes.c_uint32(ctypes.sizeof(ctypes.c_void_p))
    ref = ctypes.c_void_p()
    status = _CA.AudioObjectGetPropertyData(
        obj, ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(ref))
    if status != 0 or not ref.value:
        return ""
    buf = ctypes.create_string_buffer(512)
    if not _CF.CFStringGetCString(ref.value, buf, len(buf), _kCFStringEncodingUTF8):
        return ""
    return buf.value.decode("utf-8", "replace")


def _get_format(obj):
    addr = _PropertyAddress(
        _kAudioDevicePropertyStreamFormat,
        _kAudioObjectPropertyScopeOutput,
        _kAudioObjectPropertyElementMain)
    size = ctypes.c_uint32(ctypes.sizeof(_StreamFormat))
    fmt = _StreamFormat()
    status = _CA.AudioObjectGetPropertyData(
        obj, ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(fmt))
    if status != 0:
        return None
    return fmt


def _device_ids():
    if _CA is None:
        return []
    addr = _PropertyAddress(
        _kAudioHardwarePropertyDevices, _kAudioObjectPropertyScopeGlobal, 0)
    size = ctypes.c_uint32(0)
    status = _CA.AudioObjectGetPropertyDataSize(
        _kAudioObjectSystemObject, ctypes.byref(addr), 0, None,
        ctypes.byref(size))
    if status != 0 or size.value < 4:
        return []
    count = size.value // 4
    buf = (ctypes.c_uint32 * count)()
    status = _CA.AudioObjectGetPropertyData(
        _kAudioObjectSystemObject, ctypes.byref(addr), 0, None,
        ctypes.byref(size), ctypes.byref(buf))
    if status != 0:
        return []
    return list(buf)


def macos_output_format(device_name: str | None = None) -> dict | None:
    """Return {'name', 'is_float', 'bits', 'rate', 'channels'} or None."""
    if _CA is None:
        return None
    ids = _device_ids()
    chosen = None
    if device_name:
        dn = device_name.strip().lower()
        for did in ids:
            name = _get_name(did)
            if name and (name.lower() == dn or dn in name.lower() or name.lower() in dn):
                chosen = (did, name)
                break
    if chosen is None:
        did = _get_u32(_kAudioObjectSystemObject,
                       _kAudioHardwarePropertyDefaultOutputDevice)
        if did is None:
            return None
        chosen = (did, _get_name(did))
    did, name = chosen
    fmt = _get_format(did)
    if fmt is None or fmt.mChannelsPerFrame == 0:
        return None
    return {
        "name": name,
        "is_float": bool(fmt.mFormatFlags & _kAudioFormatFlagIsFloat),
        "bits": int(fmt.mBitsPerChannel),
        "rate": float(fmt.mSampleRate),
        "channels": int(fmt.mChannelsPerFrame),
    }


def output_supports_float(device_name: str | None = None,
                          default: bool = True) -> bool:
    """True when the active output stream can carry >0 dBFS floats."""
    info = macos_output_format(device_name)
    if info is None:
        return default
    return bool(info["is_float"])
