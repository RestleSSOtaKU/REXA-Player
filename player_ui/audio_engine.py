"""Audio engine: real-time HRTF DSP, SOFA loading, stream management."""
import sys
import os
import threading
import subprocess
import json
import time
import random
import hashlib
import tempfile
from collections import OrderedDict

import numpy as np
import sounddevice as sd
import pyqtgraph as pg
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QMessageBox

from dsp_bridge import RustDspBridge
from utils import (
    _get_pyfar, _get_resample_poly, _get_mac_tap,
    _fast_welch, _fast_resample, _fast_fftconvolve,
    _fast_uniform_filter1d, _fast_firwin2,
    _low_shelf_sos, _high_shelf_sos,
)

# Attenuate-only output target (-1.0 dBFS, shared with Android). Tracks whose
# post-DSP peak exceeds this are trimmed; quieter tracks play at natural level.
SAFE_TARGET = 0.89125


class _FastSofaData:
    def __init__(self, time_arr, sampling_rate):
        self.time = time_arr
        self.sampling_rate = int(sampling_rate)

class _FastSofaCoords:
    def __init__(self, cart_xyz):
        self.cart = np.asarray(cart_xyz, dtype=np.float64)

    def find_nearest(self, q_xyz):
        dots = self.cart @ np.asarray(q_xyz, dtype=np.float64)
        return int(np.argmax(dots)), None

class AudioEngine(QObject):
    playback_stopped = Signal()
    track_finished = Signal()

    def __init__(self):
        super().__init__()
        self.stream = None
        self.audio_data = None
        self.fs = 48000 
        self.current_frame = 0
        self.is_playing = False
        self.manual_stop = False 
        
        self.volume = 0.44 
        
        self.bass_gain = 0.0
        self.treble_gain = 0.0
        
        self.azimuth = 60.0
        self.elevation = 0.0
        self.tonal_match_enabled = True
        self.highs_enabled = True
        self.dsp_bypass = False
        self.bit_perfect = False
        self.float_mode = False 
        self.low_end_mode = False
        self.output_is_float = True
        self.output_format_desc = "32-bit float"
        
        self.selected_device = None
        self.input_device = None
        self.use_mac_tap = False
        self.auto_trim_gain = 1.0  # legacy name kept for UI; acts as emergency clamp only
        self.output_makeup_gain = 1.0  # active per-track gain (DSP or bypass)
        self.output_gain_dsp = 1.0     # attenuate-only gain for the DSP path
        self.output_gain_bypass = 1.0  # attenuate-only gain for the dry path
        self._post_dsp_peak_unity = 0.0
        self.input_stream = None
        self.live_ring = np.zeros((65536, 2), dtype=np.float32)
        self.live_write_pos = 0
        self.live_read_pos = 0
        self.stream_mode_status = "Tip: Select your DAC directly instead of System Default for native sample-rate switching."
        self.stream_is_exclusive = False
        
        self.sofa_path = ""
        self.sofa_data = None
        self.sofa_coords = None
        self.tonal_filter = None 
        
        self.h_LL_fft = None; self.h_RL_fft = None
        self.h_LR_fft = None; self.h_RR_fft = None
        
        self.h_LL_fft_raw = None; self.h_RL_fft_raw = None
        self.h_LR_fft_raw = None; self.h_RR_fft_raw = None
        
        self.h_LL_fft_norm = None; self.h_RL_fft_norm = None
        self.h_LR_fft_norm = None; self.h_RR_fft_norm = None
        
        self.h_LL_fft_flat = None; self.h_RL_fft_flat = None
        self.h_LR_fft_flat = None; self.h_RR_fft_flat = None
        
        self.bypass_fc = 18000.0
        
        self.block_size = 4096 
        self.N = 16384
        
        self.overlap_L = np.zeros(self.N)
        self.overlap_R = np.zeros(self.N)
        
        self.L_pad = np.zeros(self.N)
        self.R_pad = np.zeros(self.N)
        
        self.viz_ring_size = 32768
        self.viz_ring_in = np.zeros(self.viz_ring_size, dtype=np.float32)
        self.viz_ring_out = np.zeros(self.viz_ring_size, dtype=np.float32)
        self.viz_ring_float = np.zeros(self.viz_ring_size, dtype=np.float32)
        self.viz_ring_hrir = np.zeros(self.viz_ring_size, dtype=np.float32)
        self.viz_head = 0
        self.viz_state = (0, self.block_size, 0.0)
        self.latest_stereo_out = None
        
        self.correction_f = None
        self.correction_db = None
        
        self.sos_bass = None
        self.zi_bass_L = np.zeros((1, 2))
        self.zi_bass_R = np.zeros((1, 2))

        self.sos_treble = None
        self.zi_treble_L = np.zeros((1, 2))
        self.zi_treble_R = np.zeros((1, 2))
        self.cb_out_buf = np.zeros((self.block_size, 2), dtype=np.float32)
        self.cb_viz_buf = np.zeros(self.block_size, dtype=np.float32)
        self.cb_pregain_buf = np.zeros(self.block_size, dtype=np.float32)
        self.cb_stereo_buf = np.zeros((self.block_size, 2), dtype=np.float32)
        self.cb_ramp_buf = np.ones((self.block_size, 1), dtype=np.float32)
        self._unit_ramp = np.linspace(0.0, 1.0, self.block_size, dtype=np.float32)
        self.rust_dsp = None
        self.last_dsp_ms = 0.0
        self.dsp_hist = np.zeros(4096, dtype=np.float32)
        self.dsp_hist_idx = 0
        self.dsp_hist_count = 0
        self._rust_fs = None
        self._rust_fft_size = None
        self._ensure_rust_engine()

    def _ensure_rust_engine(self):
        if self.rust_dsp is None or self._rust_fs != self.fs or self._rust_fft_size != self.N:
            try:
                self.rust_dsp = RustDspBridge(fs=self.fs, block_size=self.block_size, fft_size=self.N)
                self._rust_fs = self.fs
                self._rust_fft_size = self.N
                self._sync_rust_params()
                self._push_rust_filters()
            except Exception as e:
                print(f"Rust DSP init failed: {e}")
                QMessageBox.warning(None, "Rust DSP Warning", f"Could not load Rust DSP engine:\n{e}")

    def _sync_rust_params(self):
        if self.rust_dsp is not None:
            # Volume is applied as pre-DSP input gain in Python callback.
            # Rust receives volume=1.0; fixed per-track output gain is applied
            # in Python after DSP, with emergency clamp only.
            self.rust_dsp.set_params(
                volume=1.0,
                bass_db=self.bass_gain,
                treble_db=self.treble_gain,
                tonal_match=self.tonal_match_enabled,
                bypass=self.dsp_bypass,
                bit_perfect=self.bit_perfect,
                hard_clip=False,
            )

    def _push_rust_filters(self):
        if self.rust_dsp is not None and self.h_LL_fft is not None and self.h_LL_fft_raw is not None:
            self.rust_dsp.set_filters(
                self.h_LL_fft,
                self.h_RL_fft,
                self.h_LR_fft,
                self.h_RR_fft,
                self.h_LL_fft_raw,
                self.h_RL_fft_raw,
            )

    def recompute_fixed_output_gain(self):
        """One attenuate-only per-track gain, from the *source* peak.

        Applied equally to the DSP and dry paths, so switching DSP on/off or
        Float/Hard Clip only changes the processing, not the loudness. The
        source peak is a cheap numpy max (no full-track DSP scan). A track is
        only trimmed when it would exceed SAFE_TARGET (-1.0 dBFS); quieter
        tracks play at natural level.
        """
        self.output_gain_dsp = 1.0
        self.output_gain_bypass = 1.0
        self.output_makeup_gain = 1.0
        self.auto_trim_gain = 1.0
        if self.audio_data is None or self.bit_perfect or not len(self.audio_data):
            self._post_dsp_peak_unity = 0.0
            return 1.0
        peak = float(np.max(np.abs(self.audio_data)))
        self._post_dsp_peak_unity = peak
        gain = min(1.0, SAFE_TARGET / peak) if peak > 1e-6 else 1.0
        self.output_gain_dsp = gain
        self.output_gain_bypass = gain
        self.output_makeup_gain = gain
        return gain

    def update_bass(self, gain_db):
        self.bass_gain = gain_db
        if self.fs:
            self.sos_bass = _low_shelf_sos(100.0, self.bass_gain, 0.707, self.fs)
        self._sync_rust_params()

    def update_treble(self, gain_db):
        self.treble_gain = gain_db
        if self.fs:
            self.sos_treble = _high_shelf_sos(10000.0, self.treble_gain, 0.707, self.fs)
        self._sync_rust_params()

        
    def _sofa_cache_path(self, filepath):
        import hashlib
        st = os.stat(filepath)
        key = f"{os.path.abspath(filepath)}:{st.st_size}:{int(st.st_mtime)}".encode("utf-8", errors="ignore")
        h = hashlib.sha256(key).hexdigest()[:16]
        cache_dir = os.path.join(os.path.expanduser("~"), ".hrtf_audio_player", "sofa_cache")
        os.makedirs(cache_dir, exist_ok=True)
        return os.path.join(cache_dir, f"{h}.npz")

    def load_sofa(self, filepath):
        temp_copy = None
        try:
            cache_file = self._sofa_cache_path(filepath)
            if os.path.exists(cache_file):
                npz = np.load(cache_file)
                self.sofa_data = _FastSofaData(npz["time"], int(npz["fs"]))
                self.sofa_coords = _FastSofaCoords(npz["cart"])
                self.sofa_path = filepath
                self._update_hrirs()
                return

            read_path = filepath
            if sys.platform == "win32" and not filepath.isascii():
                import shutil, tempfile, uuid
                temp_dir = tempfile.gettempdir()
                if not temp_dir.isascii():
                    temp_dir = os.path.join(os.environ.get("PUBLIC", "C:\\Users\\Public"), "hrtf_tmp")
                    os.makedirs(temp_dir, exist_ok=True)
                temp_copy = os.path.join(temp_dir, f"hrtf_{uuid.uuid4().hex}.sofa")
                shutil.copy2(filepath, temp_copy)
                read_path = temp_copy

            s_data, s_coords, _ = _get_pyfar().io.read_sofa(read_path)
            raw_cart = s_coords.cartesian() if callable(s_coords.cartesian) else s_coords.cartesian
            cart = np.asarray(raw_cart, dtype=np.float64)
            norms = np.linalg.norm(cart, axis=1, keepdims=True)
            cart = cart / np.maximum(norms, 1e-12)
            time_arr = np.asarray(s_data.time, dtype=np.float32)
            sr_val = int(s_data.sampling_rate)
            try:
                np.savez(cache_file, time=time_arr, cart=cart, fs=np.array(sr_val, dtype=np.int64))
            except Exception:
                pass
            self.sofa_data = _FastSofaData(time_arr, sr_val)
            self.sofa_coords = _FastSofaCoords(cart)
            self.sofa_path = filepath
            self._update_hrirs()
        except Exception as e:
            QMessageBox.critical(None, "SOFA Load Error", f"Failed to load SOFA file:\n{str(e)}")
        finally:
            if temp_copy and os.path.exists(temp_copy):
                try:
                    os.remove(temp_copy)
                except Exception:
                    pass

    def _update_hrirs(self):
        if self.sofa_data is None or self.fs is None:
            return
        
        try:
            left_az = self.azimuth
            right_az = -self.azimuth
            
            def get_hrir(az, el):
                if isinstance(self.sofa_coords, _FastSofaCoords):
                    az_r, el_r = np.deg2rad(az), np.deg2rad(el)
                    q = np.array([np.cos(el_r) * np.cos(az_r), np.cos(el_r) * np.sin(az_r), np.sin(el_r)])
                else:
                    q = _get_pyfar().Coordinates.from_spherical_elevation(np.deg2rad(az), np.deg2rad(el), 1.0)
                idx, _ = self.sofa_coords.find_nearest(q)
                idx = int(np.atleast_1d(idx).ravel()[0])
                raw = self.sofa_data.time
                if raw.ndim == 3 and raw.shape[1] == 2:
                    return raw[idx, 0, :], raw[idx, 1, :]
                elif raw.ndim == 3 and raw.shape[2] == 2:
                    return raw[idx, :, 0], raw[idx, :, 1]
                return None, None

            self.raw_ipsi_L, self.raw_contra_L = get_hrir(left_az, self.elevation)
            self.raw_contra_R, self.raw_ipsi_R = get_hrir(right_az, self.elevation)
            
            sofa_fs = int(self.sofa_data.sampling_rate)
            if sofa_fs != int(self.fs):
                if True:
                    self.raw_ipsi_L = _fast_resample(self.raw_ipsi_L, sofa_fs, int(self.fs))
                    self.raw_contra_L = _fast_resample(self.raw_contra_L, sofa_fs, int(self.fs))
                    self.raw_contra_R = _fast_resample(self.raw_contra_R, sofa_fs, int(self.fs))
                    self.raw_ipsi_R = _fast_resample(self.raw_ipsi_R, sofa_fs, int(self.fs))
                else:
                    from math import gcd
                    rp = _get_resample_poly()
                    g = gcd(sofa_fs, int(self.fs))
                    up, down = int(self.fs) // g, sofa_fs // g
                    self.raw_ipsi_L = rp(self.raw_ipsi_L, up, down)
                    self.raw_contra_L = rp(self.raw_contra_L, up, down)
                    self.raw_contra_R = rp(self.raw_contra_R, up, down)
                    self.raw_ipsi_R = rp(self.raw_ipsi_R, up, down)
            
            self._calculate_tonal_match()
            self._update_filters()
        except Exception as e:
            QMessageBox.critical(None, "HRIR Error", f"Failed to process HRIR:\n{str(e)}")

    def _calculate_tonal_match(self):
        if self.audio_data is None or self.raw_ipsi_L is None or self.fs is None:
            return
        
        total_len = len(self.audio_data)
        window_size = int(self.fs * (1.5 if self.low_end_mode else 3.0))
        
        indices = []
        if self.low_end_mode:
            indices = [int(total_len * 0.25)] if total_len > window_size * 2 else [0]
        elif total_len > window_size * 3:
            energy = self.audio_data[:, 0]**2 + self.audio_data[:, 1]**2
            smooth_energy = _fast_uniform_filter1d(energy, window_size)
            peak_idx = int(np.argmax(smooth_energy))
            
            indices = [
                int(total_len * 0.1),
                max(0, peak_idx - window_size // 2),
                max(0, int(total_len * 0.9) - window_size)
            ]
        else:
            indices = [0]

        P_in_list = []
        P_out_list = []
        f = None

        for i in indices:
            L = self.audio_data[i:i+window_size, 0]
            R = self.audio_data[i:i+window_size, 1]
            
            if len(L) < 1024:
                continue

            L_out = _fast_fftconvolve(L, self.raw_ipsi_L) + _fast_fftconvolve(R, self.raw_contra_R)
            R_out = _fast_fftconvolve(L, self.raw_contra_L) + _fast_fftconvolve(R, self.raw_ipsi_R)
            
            n_fft = min(2048 if self.low_end_mode else 8192, len(L))
            f, P_in_L = _fast_welch(L, fs=self.fs, nperseg=n_fft)
            _, P_in_R = _fast_welch(R, fs=self.fs, nperseg=n_fft)
            P_in_list.append(0.5 * (P_in_L + P_in_R))
            
            _, P_out_L = _fast_welch(L_out, fs=self.fs, nperseg=n_fft)
            _, P_out_R = _fast_welch(R_out, fs=self.fs, nperseg=n_fft)
            P_out_list.append(0.5 * (P_out_L + P_out_R))

        if not P_in_list:
            return

        P_in_avg = np.mean(P_in_list, axis=0)
        P_out_avg = np.mean(P_out_list, axis=0)
        
        ratio_db = 10 * np.log10((P_in_avg + 1e-12) / (P_out_avg + 1e-12))
        
        ratio_db = _fast_uniform_filter1d(ratio_db, 15)
        ratio_db = np.clip(ratio_db, -24.0, 12.0)
        
        hf_mask = f > 4000
        ratio_db[hf_mask] = np.clip(ratio_db[hf_mask], -24.0, 6.0)

        ratio_db[f < 20] = 0.0
        bass_mask = f < 120.0
        ratio_db[bass_mask] = np.clip(ratio_db[bass_mask], -24.0, 0.0)

        nyquist = self.fs / 2.0
        self.bypass_fc = min(15500.0 if self.highs_enabled else 12000.0, nyquist * 0.85)
        end_fc = nyquist if self.highs_enabled else min(15000.0, nyquist * 0.92)
        
        taper = np.ones_like(f)
        idx_fade = (f >= self.bypass_fc) & (f <= end_fc)
        if np.any(idx_fade):
            taper[idx_fade] = (end_fc - f[idx_fade]) / max(1.0, end_fc - self.bypass_fc)
        taper[f > end_fc] = 0.0
        ratio_db *= taper

        self.correction_f = f
        self.correction_db = ratio_db

        n_taps = 2049
        f_grid = np.linspace(0, 1.0, n_taps // 2 + 1)
        g_grid = np.interp(f_grid * (self.fs / 2), f, ratio_db)
        mag = 10 ** (g_grid / 20.0)
        
        self.tonal_filter = _fast_firwin2(n_taps, f_grid, mag)

    def _update_filters(self):
        if getattr(self, 'raw_ipsi_L', None) is None or self.fs is None:
            return
            
        h_LL = np.asarray(self.raw_ipsi_L, dtype=np.float64)
        h_RL = np.asarray(self.raw_contra_R, dtype=np.float64)
        h_LR = np.asarray(self.raw_contra_L, dtype=np.float64)
        h_RR = np.asarray(self.raw_ipsi_R, dtype=np.float64)

        max_h_len = max(len(h_LL), len(h_RL), len(h_LR), len(h_RR))
        self.N = 2 ** int(np.ceil(np.log2(self.block_size + max_h_len - 1)))
        
        self.h_LL_fft_raw = np.fft.rfft(h_LL, n=self.N)
        self.h_RL_fft_raw = np.fft.rfft(h_RL, n=self.N)
        self.h_LR_fft_raw = np.fft.rfft(h_LR, n=self.N)
        self.h_RR_fft_raw = np.fft.rfft(h_RR, n=self.N)

        f = np.fft.rfftfreq(self.N, 1.0 / self.fs)

        # Zero-phase tonal magnitude equalization (preserves exact SOFA ITD & inter-ear phase)
        if self.tonal_match_enabled and self.correction_f is not None and self.correction_db is not None:
            corr_interp_db = np.interp(f, self.correction_f, self.correction_db)
            eq_mag = 10.0 ** (corr_interp_db / 20.0)
        else:
            eq_mag = 1.0

        self.h_LL_fft_norm = self.h_LL_fft_raw * eq_mag
        self.h_RL_fft_norm = self.h_RL_fft_raw * eq_mag
        self.h_LR_fft_norm = self.h_LR_fft_raw * eq_mag
        self.h_RR_fft_norm = self.h_RR_fft_raw * eq_mag

        mag_LL = np.abs(self.h_LL_fft_norm) + 1e-12
        mag_RL = np.abs(self.h_RL_fft_norm) + 1e-12
        mag_LR = np.abs(self.h_LR_fft_norm) + 1e-12
        mag_RR = np.abs(self.h_RR_fft_norm) + 1e-12

        # Anchor spatial ILD & crossfeed ratios at 10-13 kHz (before SOFA HF roll-off)
        anchor_band = (f >= 10000.0) & (f <= 13000.0)
        if np.any(anchor_band):
            ipsi_ref_L = float(np.median(mag_LL[anchor_band]))
            ipsi_ref_R = float(np.median(mag_RR[anchor_band]))
            xf_ratio_RL = float(np.median(mag_RL[anchor_band] / mag_LL[anchor_band]))
            xf_ratio_LR = float(np.median(mag_LR[anchor_band] / mag_RR[anchor_band]))
        else:
            ipsi_ref_L = ipsi_ref_R = 1.0
            xf_ratio_RL = xf_ratio_LR = 0.25

        # Phase-coherent HF extension locked to each HRIR's true onset delay (zero 14 kHz phase jump)
        def _true_delay_samples(ir):
            pk = float(np.max(np.abs(ir)))
            idx = np.where(np.abs(ir) >= 0.25 * pk)[0]
            return float(idx[0]) if len(idx) > 0 else float(np.argmax(np.abs(ir)))

        w = 2.0 * np.pi * f / float(self.fs)
        h_LL_ext = ipsi_ref_L * np.exp(-1j * w * _true_delay_samples(h_LL))
        h_RR_ext = ipsi_ref_R * np.exp(-1j * w * _true_delay_samples(h_RR))
        h_RL_ext = (ipsi_ref_L * xf_ratio_RL) * np.exp(-1j * w * _true_delay_samples(h_RL))
        h_LR_ext = (ipsi_ref_R * xf_ratio_LR) * np.exp(-1j * w * _true_delay_samples(h_LR))

        hf_mask = 0.5 * (1.0 + np.tanh((f - 14000.0) / 1500.0))
        lf_mask = 1.0 - hf_mask
        self._hf_eq_f = None
        self._hf_eq_db = None

        if self.highs_enabled:
            self.h_LL_fft = (self.h_LL_fft_norm * lf_mask) + (h_LL_ext * hf_mask)
            self.h_RL_fft = (self.h_RL_fft_norm * lf_mask) + (h_RL_ext * hf_mask)
            self.h_LR_fft = (self.h_LR_fft_norm * lf_mask) + (h_LR_ext * hf_mask)
            self.h_RR_fft = (self.h_RR_fft_norm * lf_mask) + (h_RR_ext * hf_mask)
        else:
            self.h_LL_fft = self.h_LL_fft_norm
            self.h_RL_fft = self.h_RL_fft_norm
            self.h_LR_fft = self.h_LR_fft_norm
            self.h_RR_fft = self.h_RR_fft_norm

        # Enforce linear overlap-add constraint (IR length <= N - block_size) so frequency-domain EQ/HF extension never wraps around
        max_ir = max(64, self.N - self.block_size)
        fade = np.linspace(1.0, 0.0, 64, dtype=np.float64)
        def _clamp_ir_fft(H_fft):
            ir = np.fft.irfft(H_fft, n=self.N)[:max_ir].copy()
            ir[-64:] *= fade
            return np.fft.rfft(ir, n=self.N)

        self.h_LL_fft = _clamp_ir_fft(self.h_LL_fft)
        self.h_RL_fft = _clamp_ir_fft(self.h_RL_fft)
        self.h_LR_fft = _clamp_ir_fft(self.h_LR_fft)
        self.h_RR_fft = _clamp_ir_fft(self.h_RR_fft)
        self.h_LL_fft_raw = _clamp_ir_fft(self.h_LL_fft_raw)
        self.h_RL_fft_raw = _clamp_ir_fft(self.h_RL_fft_raw)

        self.overlap_L = np.zeros(self.N)
        self.overlap_R = np.zeros(self.N)
        self.L_pad = np.zeros(self.N)
        self.R_pad = np.zeros(self.N)
        self._ensure_rust_engine()
        self._push_rust_filters()
        # Recompute fixed output gain when filter shape changes.
        if self.audio_data is not None and not self.bit_perfect:
            try:
                self.recompute_fixed_output_gain()
            except Exception:
                pass

    def _input_callback(self, indata, frames, time_info, status):
        n = len(indata)
        cap = len(self.live_ring)
        w = self.live_write_pos % cap
        if w + n <= cap:
            self.live_ring[w:w+n] = indata[:, :2]
        else:
            part = cap - w
            self.live_ring[w:] = indata[:part, :2]
            self.live_ring[:n-part] = indata[part:, :2]
        self.live_write_pos += n

    def start(self):
        if (self.audio_data is None and self.input_device is None and not self.use_mac_tap) or self.is_playing or self.fs is None:
            return

        self._ensure_rust_engine()
        self._sync_rust_params()
        self.is_playing = True
        self.manual_stop = False
        
        if self.sos_bass is None:
            self.sos_bass = _low_shelf_sos(100.0, self.bass_gain, 0.707, self.fs)
        if self.sos_treble is None:
            self.sos_treble = _high_shelf_sos(10000.0, self.treble_gain, 0.707, self.fs)

        try:
            extra_settings = None
            if sys.platform == "darwin":
                extra_settings = sd.CoreAudioSettings(
                    change_device_parameters=True,
                    fail_if_conversion_required=True
                )
            elif sys.platform == "win32":
                use_wasapi_excl = True
                if self.selected_device is not None:
                    dev_info = sd.query_devices(self.selected_device)
                    api_name = sd.query_hostapis(dev_info['hostapi'])['name']
                    use_wasapi_excl = "WASAPI" in api_name
                if use_wasapi_excl:
                    extra_settings = sd.WasapiSettings(exclusive=True)

            self.stream = sd.OutputStream(
                samplerate=self.fs,
                blocksize=self.block_size,
                channels=2,
                callback=self._audio_callback,
                finished_callback=self._on_stream_finished,
                dtype='float32',
                latency='high',
                device=self.selected_device,
                extra_settings=extra_settings,
                clip_off=True
            )
            if self.use_mac_tap:
                tap = _get_mac_tap()
                if tap is None:
                    raise RuntimeError("macOS Process Tap library missing")
                native_sr = tap.huq_tap_start()
                if native_sr <= 0.0:
                    raise RuntimeError("macOS Process Tap unavailable or permission denied")
                self.tap_native_fs = int(round(native_sr))
            elif self.input_device is not None:
                self.live_ring.fill(0)
                self.live_write_pos = 0
                self.live_read_pos = 0
                self.input_stream = sd.InputStream(
                    samplerate=self.fs,
                    blocksize=self.block_size,
                    channels=2,
                    dtype='float32',
                    device=self.input_device,
                    callback=self._input_callback,
                    latency='low',
                )
                self.input_stream.start()
            import gc; gc.disable()
            self.stream.start()
            self._update_output_format()
            if sys.platform == "darwin":
                if self.selected_device is not None:
                    self.stream_is_exclusive = True
                    self.stream_mode_status = f"Direct Hardware Clock ({self.fs / 1000.0:.1f} kHz native — DAC rate locked)"
                else:
                    self.stream_is_exclusive = False
                    self.stream_mode_status = f"System Default ({self.fs / 1000.0:.1f} kHz — select your DAC directly to guarantee native hardware rate)"
            elif sys.platform == "win32" and extra_settings is not None:
                self.stream_is_exclusive = True
                self.stream_mode_status = f"WASAPI Exclusive Mode ({self.fs / 1000.0:.1f} kHz bit-exact — Windows mixer bypassed)"
            else:
                self.stream_is_exclusive = False
                self.stream_mode_status = "Shared Mode (OS mixer active — select a [WASAPI] device for Exclusive)"
        except Exception as e:
            if sys.platform == "win32" and extra_settings is not None:
                try:
                    self.stream = sd.OutputStream(
                        samplerate=self.fs,
                        blocksize=self.block_size,
                        channels=2,
                        callback=self._audio_callback,
                        finished_callback=self._on_stream_finished,
                        dtype='float32',
                        latency='high',
                        device=self.selected_device,
                        clip_off=True
                    )
                    self.stream.start()
                    self.stream_is_exclusive = False
                    self._update_output_format()
                    self.stream_mode_status = "Shared Mode fallback (DAC busy in another app — OS resampling may occur)"
                    return
                except Exception as e2:
                    print(f"Start fallback error: {e2}")
            print(f"Start error: {e}")
            self.stream_is_exclusive = False
            self.stream_mode_status = f"Stream failed: {e}"
            self.is_playing = False
            self.playback_stopped.emit()
    def _on_stream_finished(self):
        if self.manual_stop:
            return
        self.is_playing = False
        self.playback_stopped.emit()
        self.track_finished.emit()

    def stop(self, fast=False):
        self.manual_stop = True
        if self.use_mac_tap:
            tap = _get_mac_tap()
            if tap is not None:
                tap.huq_tap_stop()
        if self.input_stream is not None:
            try:
                self.input_stream.stop()
                self.input_stream.close()
            except Exception:
                pass
            self.input_stream = None
        if self.stream is not None:
            try:
                if fast:
                    self.stream.abort()
                else:
                    self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
        if self.rust_dsp is not None:
            self.rust_dsp.reset()
        self.is_playing = False
        import gc; gc.enable(); gc.collect()

    def seek(self, frame):
        self.current_frame = max(0, min(frame, len(self.audio_data) - 1))
        self.overlap_L.fill(0)
        self.overlap_R.fill(0)
        self.L_pad.fill(0)
        self.R_pad.fill(0)
        self.zi_bass_L.fill(0)
        self.zi_bass_R.fill(0)
        self.zi_treble_L.fill(0)
        self.zi_treble_R.fill(0)
        if self.rust_dsp is not None:
            self.rust_dsp.reset()

    def _update_output_format(self):
        """Best-effort: does the active output stream carry float headroom?

        macOS CoreAudio reports the HAL stream format; a float stream means
        samples above 0 dBFS are representable and are not truncated by the OS.
        """
        self.output_is_float = True
        self.output_format_desc = "32-bit float"
        try:
            if sys.platform == "darwin":
                from output_format import macos_output_format
                name = None
                try:
                    idx = self.selected_device
                    if idx is None:
                        idx = sd.query_devices(kind="output")["index"]
                    name = sd.query_devices(idx)["name"]
                except Exception:
                    name = None
                info = macos_output_format(name)
                if info:
                    self.output_is_float = bool(info["is_float"])
                    self.output_format_desc = (
                        f"{info['bits']}-bit "
                        f"{'float' if info['is_float'] else 'int'} "
                        f"@ {info['rate'] / 1000.0:.1f} kHz")
            elif sys.platform == "win32":
                self.output_is_float = not bool(
                    getattr(self, "stream_is_exclusive", False))
                self.output_format_desc = (
                    "32-bit float" if self.output_is_float
                    else "integer exclusive")
        except Exception as e:
            print(f"output format detect failed: {e}")

    def _audio_callback(self, outdata, frames, time_info, status):
        if not self.is_playing or (self.audio_data is None and self.input_device is None and not self.use_mac_tap):
            outdata.fill(0)
            return

        if self.use_mac_tap:
            tap = _get_mac_tap()
            in_block = np.zeros((frames, 2), dtype=np.float32)
            if tap is not None:
                import ctypes
                ptr = in_block.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
                got = tap.huq_tap_read(ptr, frames)
                if got == 0:
                    outdata.fill(0)
                    return
        elif self.input_device is not None:
            avail = self.live_write_pos - self.live_read_pos
            if avail < frames:
                outdata.fill(0)
                return
            if avail > self.block_size * 4:
                self.live_read_pos = self.live_write_pos - self.block_size * 2
            cap = len(self.live_ring)
            r = self.live_read_pos % cap
            if r + frames <= cap:
                in_block = self.live_ring[r:r+frames].copy()
            else:
                part = cap - r
                in_block = np.vstack((self.live_ring[r:], self.live_ring[:frames-part]))
            self.live_read_pos += frames
        else:
            end_frame = self.current_frame + frames
            if end_frame > len(self.audio_data):
                chunk = self.audio_data[self.current_frame:]
                outdata[:len(chunk)] = chunk
                outdata[len(chunk):].fill(0)
                self.is_playing = False
                raise sd.CallbackStop
            in_block = self.audio_data[self.current_frame:end_frame]
            self.current_frame = end_frame
        
        if self.rust_dsp is not None and frames <= self.block_size:
         out_slice = self.cb_out_buf[:frames]
         viz_slice = self.cb_viz_buf[:frames]
         t0 = time.perf_counter()
         self.rust_dsp.process(in_block, out_slice, viz_slice)
         self.last_dsp_ms = (time.perf_counter() - t0) * 1000.0
         self.dsp_hist[self.dsp_hist_idx] = self.last_dsp_ms
         self.dsp_hist_idx = (self.dsp_hist_idx + 1) & 4095
         if self.dsp_hist_count < 4096:
             self.dsp_hist_count += 1

         if not self.bit_perfect:
             # Same per-track gain in Float and Hard Clip; volume is a post-DSP
             # listening level on both desktop and Android. Only the clip stage
             # differs between the two schemes.
             ceiling = 0.94406  # -0.5 dBFS hard cap (emergency only)
             out_gain = float(getattr(self, 'output_makeup_gain', 1.0)) * float(self.volume)
             if abs(out_gain - 1.0) > 1e-6:
                 np.multiply(out_slice, out_gain, out=out_slice)
         # Capture the true post-gain, pre-clamp float signal for the scope.
         pregain_L = self.cb_pregain_buf[:frames]
         np.copyto(pregain_L, out_slice[:, 0])
         if not self.bit_perfect:
             if not self.float_mode:
                 pk = float(np.max(np.abs(out_slice)))
                 if pk > ceiling:
                     # Emergency clamp only - normal path should never hit this.
                     np.clip(out_slice, -ceiling, ceiling, out=out_slice)
                     self.auto_trim_gain = ceiling / max(pk, 1e-9)
                 else:
                     self.auto_trim_gain = 1.0
             else:
                 self.auto_trim_gain = 1.0
         st_dst = self.cb_stereo_buf[:frames]
         np.copyto(st_dst, out_slice)
         self.latest_stereo_out = st_dst
         np.copyto(outdata, out_slice)
         out_L = out_slice[:, 0]
         hrir_L = viz_slice

        else:
            np.copyto(outdata, in_block)
            if not self.bit_perfect:
                g = float(getattr(self, 'output_makeup_gain', 1.0)) * float(self.volume)
                if abs(g - 1.0) > 1e-6:
                    np.multiply(outdata, g, out=outdata)
            if frames <= len(self.cb_pregain_buf):
                pregain_L = self.cb_pregain_buf[:frames]
                np.copyto(pregain_L, outdata[:, 0])
            else:
                pregain_L = outdata[:, 0]
            out_L = outdata[:, 0]
            hrir_L = outdata[:, 0]

        h = self.viz_head
        b = self.viz_ring_size
        f = frames

        if h + f <= b:
            self.viz_ring_in[h:h+f] = in_block[:, 0]
            self.viz_ring_out[h:h+f] = out_L
            self.viz_ring_float[h:h+f] = pregain_L
            self.viz_ring_hrir[h:h+f] = hrir_L[:f]
            new_h = (h + f) % b
        else:
            wrap = b - h
            self.viz_ring_in[h:] = in_block[:wrap, 0]
            self.viz_ring_in[:f-wrap] = in_block[wrap:, 0]
            
            self.viz_ring_out[h:] = out_L[:wrap]
            self.viz_ring_out[:f-wrap] = out_L[wrap:]

            self.viz_ring_float[h:] = pregain_L[:wrap]
            self.viz_ring_float[:f-wrap] = pregain_L[wrap:]

            self.viz_ring_hrir[h:] = hrir_L[:wrap]
            self.viz_ring_hrir[:f-wrap] = hrir_L[wrap:]
            
            new_h = f - wrap

        self.viz_head = new_h
        self.viz_state = (new_h, f, time.perf_counter())




