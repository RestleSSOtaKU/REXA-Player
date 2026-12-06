"""
Export thread for REXA player.
Exports processed audio to file.
"""

import numpy as np
from PySide6.QtCore import QThread, Signal

from utils import _fast_fftconvolve, _fast_sosfilt

# Mirrors the live callback so exported A/B files reflect what is heard.
PEAK_CEILING = 0.94406  # -0.5 dBFS Hard Clip ceiling


class ExportThread(QThread):
    """Thread that exports processed audio to a file."""
    finished_export = Signal(bool, str)

    def __init__(self, filename, engine):
        super().__init__()
        self.filename = filename
        self.engine = engine

    def run(self):
        import soundfile as sf
        try:
            L_in = self.engine.audio_data[:, 0]
            R_in = self.engine.audio_data[:, 1]

            if self.engine.bit_perfect:
                out_data = np.stack([L_in, R_in], axis=1)
                sf.write(self.filename, out_data, self.engine.fs, subtype='PCM_24')
                self.finished_export.emit(True, self.filename)
                return

            if self.engine.dsp_bypass:
                gain = (float(getattr(self.engine, "output_makeup_gain", 1.0))
                        * float(self.engine.volume))
                L_out = L_in * gain
                R_out = R_in * gain
                if not self.engine.float_mode:
                    np.clip(L_out, -PEAK_CEILING, PEAK_CEILING, out=L_out)
                    np.clip(R_out, -PEAK_CEILING, PEAK_CEILING, out=R_out)

                out_data = np.stack([L_out, R_out], axis=1)
                sf.write(self.filename, out_data, self.engine.fs, subtype='PCM_24')
                self.finished_export.emit(True, self.filename)
                return

            h_LL = np.fft.irfft(self.engine.h_LL_fft, n=self.engine.N)
            h_RL = np.fft.irfft(self.engine.h_RL_fft, n=self.engine.N)
            h_LR = np.fft.irfft(self.engine.h_LR_fft, n=self.engine.N)
            h_RR = np.fft.irfft(self.engine.h_RR_fft, n=self.engine.N)

            L_out = _fast_fftconvolve(L_in, h_LL) + _fast_fftconvolve(R_in, h_RL)
            R_out = _fast_fftconvolve(L_in, h_LR) + _fast_fftconvolve(R_in, h_RR)

            if self.engine.bass_gain != 0.0:
                L_out = _fast_sosfilt(self.engine.sos_bass, L_out)
                R_out = _fast_sosfilt(self.engine.sos_bass, R_out)

            if self.engine.treble_gain != 0.0:
                L_out = _fast_sosfilt(self.engine.sos_treble, L_out)
                R_out = _fast_sosfilt(self.engine.sos_treble, R_out)

            gain = (float(getattr(self.engine, "output_makeup_gain", 1.0))
                    * float(self.engine.volume))
            L_out *= gain
            R_out *= gain

            if not self.engine.float_mode:
                np.clip(L_out, -PEAK_CEILING, PEAK_CEILING, out=L_out)
                np.clip(R_out, -PEAK_CEILING, PEAK_CEILING, out=R_out)

            out_data = np.stack([L_out, R_out], axis=1)

            sf.write(self.filename, out_data, self.engine.fs, subtype='PCM_24')
            self.finished_export.emit(True, self.filename)
        except Exception as e:
            print(f"Export error: {e}")
            self.finished_export.emit(False, str(e))