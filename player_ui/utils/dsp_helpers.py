"""
DSP helper functions for REXA player.
Fast implementations for FFT convolution, Welch PSD, FIR filter design, resampling, and SOS filtering.
"""

import numpy as np


def _fast_fftconvolve(a, b):
    """Fast FFT-based convolution."""
    n = len(a) + len(b) - 1
    n_fft = 1 << (n - 1).bit_length()
    return np.fft.irfft(np.fft.rfft(a, n=n_fft) * np.fft.rfft(b, n=n_fft), n=n_fft)[:n]


def _fast_welch(x, fs, nperseg):
    """Fast Welch PSD estimate with 75% overlap."""
    x = np.asarray(x, dtype=np.float64)
    nperseg = min(int(nperseg), len(x))
    if nperseg < 16:
        return np.fft.rfftfreq(16, 1.0 / fs), np.zeros(9)
    step = max(1, nperseg // 4)  # 75% overlap for higher temporal & spectral resolution
    win = np.hanning(nperseg)
    scale = 1.0 / (fs * np.sum(win * win))
    frames = np.lib.stride_tricks.sliding_window_view(x, nperseg)[::step]
    frames = (frames - np.mean(frames, axis=1, keepdims=True)) * win
    psd = np.mean(np.abs(np.fft.rfft(frames, axis=1)) ** 2, axis=0) * scale
    if len(psd) > 2:
        psd[1:-1] *= 2.0
    elif len(psd) == 2:
        psd *= 2.0
    return np.fft.rfftfreq(nperseg, 1.0 / fs), psd


def _fast_uniform_filter1d(arr, size):
    """Fast 1D uniform filter using cumulative sum."""
    if size <= 1 or len(arr) == 0:
        return arr.copy()
    pad_l = size // 2
    padded = np.pad(arr, (pad_l, size - 1 - pad_l), mode='edge')
    csum = np.empty(len(padded) + 1, dtype=np.float64)
    csum[0] = 0.0
    np.cumsum(padded, dtype=np.float64, out=csum[1:])
    return (csum[size:] - csum[:-size]) / float(size)


def _fast_firwin2(numtaps, freq, gain):
    """Fast FIR filter design using frequency sampling method."""
    n_fft = 1 << max(12, int(np.ceil(np.log2(numtaps * 4))))
    f_dense = np.linspace(0.0, 1.0, n_fft // 2 + 1)
    mag_dense = np.interp(f_dense, freq, gain)
    k = np.arange(len(f_dense))
    phase = np.exp(-1j * np.pi * k * (((numtaps - 1) / 2.0) / (n_fft / 2.0)))
    return np.fft.irfft(mag_dense * phase, n=n_fft)[:numtaps] * np.blackman(numtaps)


def _fast_resample(x, orig_fs, target_fs):
    """Fast linear resampling."""
    if orig_fs == target_fs:
        return x
    new_len = max(1, int(round(len(x) * float(target_fs) / float(orig_fs))))
    return np.interp(np.linspace(0.0, 1.0, new_len, endpoint=False),
                     np.linspace(0.0, 1.0, len(x), endpoint=False), x)


def _fast_sosfilt(sos, x):
    """Fast single-SOS filter (direct form II transposed)."""
    b0, b1, b2, _, a1, a2 = sos
    y = np.empty_like(x, dtype=np.float64)
    z1 = z2 = 0.0
    for i in range(len(x)):
        xi = float(x[i])
        yi = b0 * xi + z1
        z1 = b1 * xi - a1 * yi + z2
        z2 = b2 * xi - a2 * yi
        y[i] = yi
    return y


def _low_shelf_sos(fc, gain_db, Q, fs):
    """Design a low-shelf biquad section."""
    A = 10 ** (gain_db / 40.0)
    w0 = 2 * np.pi * fc / fs
    cw, sw = np.cos(w0), np.sin(w0)
    alpha = sw / (2 * Q)
    sqA = np.sqrt(A)
    b0 =  A * ((A + 1) - (A - 1) * cw + 2 * sqA * alpha)
    b1 =  2 * A * ((A - 1) - (A + 1) * cw)
    b2 =  A * ((A + 1) - (A - 1) * cw - 2 * sqA * alpha)
    a0 =       (A + 1) + (A - 1) * cw + 2 * sqA * alpha
    a1 = -2 *  ((A - 1) + (A + 1) * cw)
    a2 =       (A + 1) + (A - 1) * cw - 2 * sqA * alpha
    return np.array([[b0/a0, b1/a0, b2/a0, 1.0, a1/a0, a2/a0]])


def _high_shelf_sos(fc, gain_db, Q, fs):
    """Design a high-shelf biquad section."""
    A = 10 ** (gain_db / 40.0)
    w0 = 2 * np.pi * fc / fs
    cw, sw = np.cos(w0), np.sin(w0)
    alpha = sw / (2 * Q)
    sqA = np.sqrt(A)
    b0 =  A * ((A + 1) + (A - 1) * cw + 2 * sqA * alpha)
    b1 = -2 * A * ((A - 1) + (A + 1) * cw)
    b2 =  A * ((A + 1) + (A - 1) * cw - 2 * sqA * alpha)
    a0 =       (A + 1) - (A - 1) * cw + 2 * sqA * alpha
    a1 =  2 *  ((A - 1) - (A + 1) * cw)
    a2 =       (A + 1) - (A - 1) * cw - 2 * sqA * alpha
    return np.array([[b0/a0, b1/a0, b2/a0, 1.0, a1/a0, a2/a0]])