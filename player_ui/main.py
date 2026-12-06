import sys
import os
import re
import subprocess
import json
import time
import random
import tempfile
import numpy as np
import colorsys
import sounddevice as sd
import pyqtgraph as pg
try:
    import pyqt_liquidglass as glass
except ImportError:
    glass = None

from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, 
                               QHBoxLayout, QPushButton, QLabel, 
                               QFileDialog, QCheckBox, QSpinBox, QMessageBox,
                               QComboBox, QListWidget, QListWidgetItem, QLineEdit, QAbstractItemView, QScrollArea, QSizePolicy)
from PySide6.QtCore import Qt, QTimer, Signal, QObject, QSize, QRect, QEvent, QPointF
from PySide6.QtGui import QPixmap, QIcon, QColor, QPainter
from liquid_glass import (make_glass_card, sample_ambient_rgb, sample_ambient_palette,
                          LavaLampOverlay, build_liquid_qss, apply_seamless_titlebar,
                          apply_windows_glass, configure_macos_glass,
                          clear_macos_glass_state,
                          schedule_macos_panel_glass_sync,
                          windows_transparency_enabled,
                          WindowDragFilter, GLASS_STAGES,
                          GLASS_STAGE_MATERIAL, DEFAULT_GLASS_RIM,
                          canonical_glass_material,
                          normalize_glass_overrides,
                          reset_macos_window_opaque)
from glass_lens import GlassLensOverlay

# Import utilities
from utils import (
    _get_mutagen,
    _fast_welch,
    _fast_uniform_filter1d,
    _fast_firwin2,
    _decode_mini_thumb,
    _mini_thumb_for_path,
    _extract_cover_bytes,
    _get_mac_tap,
    get_binary_path,
    get_resource_path,
    SUBPROCESS_FLAGS,
    THEME_ORDER,
    THEME_LABELS,
    _DEFAULT_WINDOW_WIDTH,
    _DEFAULT_WINDOW_HEIGHT,
    _LIBRARY_BASE_HEIGHT,
    _PEAK_LABEL_WIDTH,
    GRAPH_FPS_DEFAULT_INDEX,
    _GRAPH_PERF_WINDOW_SEC,
    _GRAPH_PERF_SMOOTHING,
    graph_fps_target,
    graph_fps_interval,
    is_light_surface,
    muted_text_color,
    performance_advice,
    is_glass_theme,
)

from widgets import (ResetSlider, ClickSeekSlider,
                      DeviceComboBox, RightClickPushButton, MarqueeLabel,
                      MarqueeListWidget, HoverPlotWidget)

from threads import (MetadataRepairThread, ScannerThread, LoaderThread, ExportThread,
                     ScrobbleWorker)
from threads._common import APP_VERSION

import logging
class RustDspLogFilter(logging.Filter):
    def filter(self, record):
        return "Loaded native engine" not in record.getMessage()

logging.getLogger().addFilter(RustDspLogFilter())

from audio_engine import (_FastSofaData, _FastSofaCoords, AudioEngine)
from PySide6.QtWidgets import QDialog, QGridLayout, QFrame, QProgressBar

from scope_widgets import StereoAnalyzerWidget, PeakSchemeWidget, FloatSchemeButton, FullScaleScopeWidget
from settings_dialog import SettingsDialog
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        QApplication.instance().installEventFilter(self)
        self.setWindowTitle("REXA — Reflectionless Engine for X-dimensional Audio")
        _ico_path = get_resource_path("assets/icon.png")
        if os.path.exists(_ico_path):
            self.setWindowIcon(QIcon(_ico_path))
        self.setAttribute(Qt.WA_TranslucentBackground, windows_transparency_enabled())
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_ContentsMarginsRespectsSafeArea, False)

        self.setMinimumSize(_DEFAULT_WINDOW_WIDTH, 820)
        # A little extra default height goes to the spectrum graph only;
        # left library and top controls keep their previous proportions.
        avail = QApplication.primaryScreen().availableGeometry() if QApplication.primaryScreen() else None
        default_h = min(880, max(820, avail.height() - 20)) if avail else 880
        self.resize(_DEFAULT_WINDOW_WIDTH, max(820, default_h))
        
        pg.setConfigOptions(antialias=False, useOpenGL=False, enableExperimental=False)
        
        self.glass_frost = 50
        self.setStyleSheet(build_liquid_qss())

        self.smoothed_in = None
        self.smoothed_hrir = None
        self.smoothed_out = None
        self.viz_alpha = 20.0 

        self.library_tracks = []
        self.custom_tracks = []
        self.current_track_index = -1
        self._search_filter = ""
        self._last_user_track_path = None
        self._focus_after_sort = None
        self.shuffle_enabled = False
        self._raw_cover_pixmap = None

        # Ambient colors follow the selected cover immediately. A separate
        # fade used to leave the old hue behind while the accent/lava switched.
        self._current_ambient_color = QColor(26, 36, 58)

        self.engine = AudioEngine()
        self.engine.playback_stopped.connect(self.on_playback_stopped)
        self.engine.track_finished.connect(self.play_next_track)
        
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.update_ui_seekbar)

        self.viz_timer = QTimer(self)
        self.viz_timer.setTimerType(Qt.PreciseTimer)
        self.viz_timer.setInterval(graph_fps_interval(GRAPH_FPS_DEFAULT_INDEX))
        self.viz_timer.timeout.connect(self.update_graph)

        self._graph_perf_start = 0.0
        self._graph_perf_frames = 0
        self._graph_fps_ema = None
        self._graph_perf_text = "Perf: idle"
        self._graph_perf_tip = "Start playback to measure real graph FPS."
        self._graph_perf_color = "#8e8e93"

        self.debounce_timer = QTimer(self)
        self.debounce_timer.setSingleShot(True)
        self.debounce_timer.setInterval(150) 
        self.debounce_timer.timeout.connect(self.apply_dsp_params)

        self.live_tonal_timer = QTimer(self)
        self.live_tonal_timer.setInterval(1500)
        self.live_tonal_timer.timeout.connect(self._update_live_tonal_match)

        self._bp_ramp_timer = QTimer(self)
        self._bp_ramp_timer.setInterval(25)
        self._bp_ramp_timer.timeout.connect(self._step_bit_perfect_ramp)

        self.loader_thread = None
        self.export_thread = None
        self.scanner_thread = None
        self.last_sys_default = None
        
        self.current_theme = "liquid_glass"
        self.glass_effect_id = None
        self.current_accent, self.current_accent_end = "#0a84ff", "#64d2ff"
        self.theme_glow = {"classic": 0.20, "light": 0.30, "liquid_glass": 1.00, "macos27_glass": 1.00}
        self.ambient_opacity = self.theme_glow["liquid_glass"]
        self.glass_material = "automatic"
        self.glass_appearance = "dark"
        self.glass_overrides = {}
        self.glass_clarity = 45
        self.glass_rim = DEFAULT_GLASS_RIM
        self.spectrum_fill_enabled = True
        self.dynamic_ambient = True
        self.scrobble_cfg = {"lfm_enabled": False, "lfm_api_key": "", "lfm_api_secret": "", "lfm_user": "", "lfm_sk": ""}
        self._current_meta = {}
        self._scrobble_sent = False
        self._scrobble_started_ts = 0
        self._scrobble_elapsed_sec = 0.0
        self._scrobble_last_tick = None
        self._scrobble_workers = []
        pg.setConfigOption("foreground", "#eef2f8")
        self.init_ui()
        self._sync_main_content_height()
        self._reset_graph_perf("Perf: idle")

        self.sys_device_timer = QTimer(self)
        self.sys_device_timer.setInterval(1000)
        self.sys_device_timer.timeout.connect(self.check_sys_default)
        QTimer.singleShot(120, self._deferred_startup)

    def _on_glass_tuned(self, _=None):
        # Legacy hook from the old compact slider row; the discrete material
        # selector lives in SettingsDialog and updates these values directly.
        if hasattr(self, "slider_glass_rim"):
            self.glass_rim = self.slider_glass_rim.value()
        if glass and is_glass_theme(self.current_theme):
            configure_macos_glass(self, self.current_theme, True,
                                  self.glass_clarity / 100.0,
                                  material=getattr(self, "glass_material", None))
        if hasattr(self, 'lava_overlay'): self.lava_overlay.sync_active()
        self._on_ambient_color_changed(self._current_ambient_color)
        self.save_session_state()

    def open_settings(self):
        if not hasattr(self, "_settings_dlg") or self._settings_dlg is None:
            self._settings_dlg = SettingsDialog(self)
        self._settings_dlg.sync_from_main()
        self._settings_dlg.show()
        self._settings_dlg.raise_()
        self._settings_dlg.activateWindow()

    def toggle_dynamic_ambient(self, enabled):
        self.dynamic_ambient = bool(enabled)
        if hasattr(self, "lava_overlay"):
            self.lava_overlay.sync_active()
        self.save_session_state()

    def update_ambient_opacity(self, val):
        self.ambient_opacity = val / 100.0
        self.theme_glow[self.current_theme] = self.ambient_opacity
        self._on_ambient_color_changed(self._current_ambient_color)
        self.save_session_state()

    def _update_graph_theme(self):
        theme = getattr(self, "current_theme", "classic")
        appearance = getattr(self, "glass_appearance", "dark")
        is_light = is_light_surface(theme, appearance)
        is_glass = is_glass_theme(theme)
        axis_color = '#1c1c1e' if is_light else ('#ffffff' if is_glass else '#eef2f8')
        
        pg.setConfigOption('foreground', axis_color)

        # Update axes and grid
        for axis_name in ['left', 'bottom']:
            axis = self.plot_widget.getAxis(axis_name)
            axis.setPen(pg.mkPen(axis_color))
            axis.setTextPen(pg.mkPen(axis_color))
            axis.setTickPen(pg.mkPen(axis_color))
            if axis.label is not None:
                axis.label.setDefaultTextColor(pg.mkColor(axis_color))
        
        # Stronger grid in light mode for visibility
        self.plot_widget.showGrid(x=True, y=True, alpha=0.35 if is_light else 0.25)
        self.plot_widget.setTitle("Real-time Spectrum: Input vs Output", color=axis_color)

        # Safely initialize/update the legend WITHOUT creating duplicates
        if not hasattr(self, 'legend') or self.legend is None:
            self.legend = self.plot_widget.addLegend(offset=(10, 10))
            self.legend.setOpacity(0.1)
            self.plot_widget.legend = self.legend
        self.legend.setOpacity(0.1)
        self.plot_widget.legend = self.legend
        
        self.legend.clear()  # Clears old labels so they don't duplicate
        self.legend.setLabelTextColor(axis_color)
        
        # Give the legend a solid background for readability
        legend_bg = pg.mkBrush(255, 255, 255, 220) if is_light else pg.mkBrush(15, 18, 25, 180)
        self.legend.setBrush(legend_bg)
        
        # Re-add the items to the legend
        for name, curve in [("Input", self.curve_in), ("HRIR Only (Raw)", self.curve_hrir), ("Processed Output", self.curve_out), ("Correction Curve", self.curve_corr)]:
            self.legend.addItem(curve, name)

        # Update curve colors and fills based on theme
        from PySide6.QtGui import QColor
        if is_light:
            self.curve_in.setPen(pg.mkPen('#0066ff', width=2))
            self.curve_in.setBrush(pg.mkBrush(QColor(0, 102, 255, 40)))
            self.curve_hrir.setPen(pg.mkPen('#ff0055', width=2))
            self.curve_out.setPen(pg.mkPen('#00c7be', width=2))
            self.curve_out.setBrush(pg.mkBrush(QColor(0, 199, 190, 40)))
            self.curve_corr.setPen(pg.mkPen('#ff9500', width=2, style=Qt.DashLine))
        else:
            self.curve_in.setPen(pg.mkPen('#007aff', width=2))
            self.curve_in.setBrush(pg.mkBrush(QColor(0, 122, 255, 35)))
            self.curve_hrir.setPen(pg.mkPen('#ff2d55', width=2))
            self.curve_out.setPen(pg.mkPen('#34c759', width=2))
            self.curve_out.setBrush(pg.mkBrush(QColor(52, 199, 89, 40)))
            self.curve_corr.setPen(pg.mkPen('#ff9500', width=2, style=Qt.DashLine))

    def _get_accent_color(self, r, g, b):
        h, l, s = colorsys.rgb_to_hls(r/255.0, g/255.0, b/255.0)
        theme = getattr(self, "current_theme", "classic")
        is_m27 = theme == "macos27_glass"
        is_light = theme == "light"
        # With Ambient Glow at minimum, Glass 2.0 should stay neutral instead
        # of amplifying the sampled album-art hue.
        if s < 0.04 or (is_m27 and getattr(self, "ambient_opacity", 0.3) <= 0.02):
            return ("#8e8e93", "#c7c7cc")

        # Greens/yellows (h ~ 0.14..0.46) have high perceptual brightness, so tame saturation & luminance
        is_bright_hue = 0.13 <= h <= 0.46
        if is_m27:
            s = min(0.58 if is_bright_hue else 0.68, max(0.28, s * 0.80))
            l = min(0.44 if is_bright_hue else 0.50, max(0.32, l))
        elif is_light:
            s = min(0.72 if is_bright_hue else 0.82, max(0.48, s * 1.1))
            l = min(0.36 if is_bright_hue else 0.44, max(0.28, l))
        else:
            s = min(0.84 if is_bright_hue else 0.94, max(0.52, s * 1.25))
            l = min(0.56 if is_bright_hue else 0.68, max(0.44, l))

        nr, ng, nb = colorsys.hls_to_rgb(h, l, s)
        accent_hex = f"#{int(nr*255):02x}{int(ng*255):02x}{int(nb*255):02x}"
        l_end = min(0.86, l + 0.14)
        er, eg, eb = colorsys.hls_to_rgb(h, l_end, s * 0.92)
        accent_end_hex = f"#{int(er*255):02x}{int(eg*255):02x}{int(eb*255):02x}"
        return accent_hex, accent_end_hex

    def toggle_theme(self):
        try:
            idx = THEME_ORDER.index(self.current_theme)
        except ValueError:
            idx = -1
        self.current_theme = THEME_ORDER[(idx + 1) % len(THEME_ORDER)]

        self.ambient_opacity = self.theme_glow.get(self.current_theme, 1.0 if is_glass_theme(self.current_theme) else (0.20 if self.current_theme == "classic" else 0.30))
        if hasattr(self, "btn_theme"): self.btn_theme.setText(f"Theme: {THEME_LABELS[self.current_theme]}")
        if hasattr(self, "glass_tune_row"):
            self.glass_tune_row.setVisible(is_glass_theme(self.current_theme))

        if is_glass_theme(self.current_theme):
            if glass and getattr(self, "glass_effect_id", None) is None:
                self.glass_effect_id = glass.apply_glass_to_window(self)
            if glass:
                configure_macos_glass(self, self.current_theme, True,
                                      getattr(self, "glass_clarity", 45) / 100.0,
                                      material=getattr(self, "glass_material", None))
            apply_windows_glass(self, True, False)
            apply_seamless_titlebar(self)
        else:
            if glass and getattr(self, "glass_effect_id", None) is not None:
                try:
                    glass.remove_glass_effect(self.glass_effect_id)
                except Exception:
                    pass
                self.glass_effect_id = None
            clear_macos_glass_state(self)
            if glass:
                configure_macos_glass(self, self.current_theme, False)
            reset_macos_window_opaque(self)
            apply_windows_glass(self, False, self.current_theme == 'light')
            apply_seamless_titlebar(self)

        self._update_graph_theme()
        self._refresh_muted_text()
        self._apply_theme_style()
        
        # Force layout recalculation and repaint
        if hasattr(self, 'lava_overlay'): self.lava_overlay.sync_active()
        if hasattr(self, 'glass_lens'): self.glass_lens.sync_active()
        self.centralWidget().layout().activate()
        self.update()
        self.repaint()
        if getattr(self, "_settings_dlg", None) and self._settings_dlg.isVisible():
            self._settings_dlg.sync_from_main()
        self.save_session_state()

    def _apply_theme_style(self, color=None):
        """Rebuild QSS from the current theme/overrides.

        Theme changes, session restore, and ambient-color changes all go through
        here so a saved Panel Scrim is never skipped when the saved theme already
        matches the in-memory default.
        """
        if color is None:
            color = self._current_ambient_color
        # Re-derive the accent from the current Ambient Glow value. Otherwise
        # lowering the slider leaves the previously amplified color in QSS.
        self.current_accent, self.current_accent_end = self._get_accent_color(
            color.red(), color.green(), color.blue()
        )
        self.setStyleSheet(build_liquid_qss(
            color.red(), color.green(), color.blue(),
            theme=self.current_theme,
            ambient_opacity=self.ambient_opacity,
            accent=self.current_accent,
            accent_end=self.current_accent_end,
            glass_clarity=self.glass_clarity,
            glass_rim=self.glass_rim,
            glass_material=getattr(self, "glass_material", None),
            glass_overrides=getattr(self, "glass_overrides", None),
            glass_appearance=getattr(self, "glass_appearance", "dark"),
        ))
        self._refresh_muted_text()
        if getattr(self, "_settings_dlg", None) and self._settings_dlg.isVisible():
            self._settings_dlg.setStyleSheet(self.styleSheet())

    def _on_ambient_color_changed(self, color):
        self._apply_theme_style(color)

    def _get_macos_default_output_name(self):
        try:
            import ctypes, ctypes.util
            ca = ctypes.CDLL(ctypes.util.find_library("CoreAudio"))
            cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))

            class AudioObjectPropertyAddress(ctypes.Structure):
                _fields_ = [
                    ("mSelector", ctypes.c_uint32),
                    ("mScope", ctypes.c_uint32),
                    ("mElement", ctypes.c_uint32),
                ]

            ca.AudioObjectGetPropertyData.argtypes = [
                ctypes.c_uint32,
                ctypes.POINTER(AudioObjectPropertyAddress),
                ctypes.c_uint32,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.c_void_p,
            ]
            ca.AudioObjectGetPropertyData.restype = ctypes.c_int32

            cf.CFStringGetCString.argtypes = [
                ctypes.c_void_p,
                ctypes.c_char_p,
                ctypes.c_long,
                ctypes.c_uint32,
            ]
            cf.CFStringGetCString.restype = ctypes.c_bool
            cf.CFRelease.argtypes = [ctypes.c_void_p]
            cf.CFRelease.restype = None

            def fourcc(s):
                return (ord(s[0]) << 24) | (ord(s[1]) << 16) | (ord(s[2]) << 8) | ord(s[3])

            addr = AudioObjectPropertyAddress(fourcc("dOut"), fourcc("glob"), 0)
            dev_id = ctypes.c_uint32(0)
            size = ctypes.c_uint32(ctypes.sizeof(dev_id))
            if ca.AudioObjectGetPropertyData(1, ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(dev_id)) != 0:
                return None

            addr_name = AudioObjectPropertyAddress(fourcc("lnam"), fourcc("glob"), 0)
            cf_str = ctypes.c_void_p()
            size_str = ctypes.c_uint32(ctypes.sizeof(cf_str))
            if ca.AudioObjectGetPropertyData(dev_id.value, ctypes.byref(addr_name), 0, None, ctypes.byref(size_str), ctypes.byref(cf_str)) != 0:
                return None

            buf = ctypes.create_string_buffer(256)
            ok = cf.CFStringGetCString(cf_str, buf, 256, 0x08000100)
            cf.CFRelease(cf_str)
            return buf.value.decode("utf-8", errors="ignore") if ok else None
        except Exception:
            return None

    def check_sys_default(self):
        def_name = None
        if sys.platform == "darwin":
            def_name = self._get_macos_default_output_name()
        if not def_name:
            try:
                current_def = sd.query_devices(kind='output')
                if not current_def:
                    return
                def_name = current_def['name']
            except Exception:
                return

        if self.last_sys_default is None:
            self.last_sys_default = def_name
            return

        if self.last_sys_default != def_name:
            self.last_sys_default = def_name
            self._switch_to_new_sys_default()

    def _switch_to_new_sys_default(self):
        was_playing = self.engine.is_playing
        use_default = (self.engine.selected_device is None)

        if was_playing and use_default:
            self.engine.stop(fast=True)

        if not self.engine.is_playing:
            try:
                sd._terminate()
                sd._initialize()
            except Exception:
                pass

        self.combo_device.addItem("System Default", None)

        if was_playing and use_default:
            QTimer.singleShot(120, self._resume_after_sys_default_switch)

    def _resume_after_sys_default_switch(self):
        if self.engine.selected_device is None and not self.engine.is_playing:
            self.engine.start()
            if self.engine.is_playing:
                self.btn_play.setText("⏸ Pause")
                if not self.timer.isActive():
                    self.timer.start()
                if not self.viz_timer.isActive():
                    self.viz_timer.start()
            self._set_dev_status(self.engine.stream_mode_status, self.engine.stream_is_exclusive)

    def _deferred_startup(self):
        self.refresh_devices(initial=True)
        self.sys_device_timer.start()
        t0 = time.perf_counter()
        self.load_default_sofa()
        self.load_session_state()
        # AppKit can defer the native material render until after the first
        # activation; without this second push the panels read too transparent
        # until the user opens and closes Settings.
        QTimer.singleShot(200, self._reapply_native_glass)
        self._check_cpu_benchmark((time.perf_counter() - t0) * 1000.0)

    def _check_cpu_benchmark(self, startup_ms):
        state_path = self._state_file_path()
        if os.path.exists(state_path):
            try:
                with open(state_path, "r", encoding="utf-8") as f:
                    if "low_end_mode" in json.load(f):
                        return
            except Exception:
                pass
        dsp_ms = 0.0
        if self.engine.rust_dsp is not None:
            d_in = np.zeros((self.engine.block_size, 2), dtype=np.float32)
            d_out = np.zeros((self.engine.block_size, 2), dtype=np.float32)
            d_viz = np.zeros(self.engine.block_size, dtype=np.float32)
            # 2 warmup runs to fault pages and wake CPU boost clocks
            for _ in range(2):
                self.engine.rust_dsp.process(d_in, d_out, d_viz)
            samples = []
            for _ in range(16):
                tb = time.perf_counter()
                self.engine.rust_dsp.process(d_in, d_out, d_viz)
                samples.append((time.perf_counter() - tb) * 1000.0)
            dsp_ms = float(np.median(samples))
            self.engine.rust_dsp.reset()
        if dsp_ms > 8.0:
            reply = QMessageBox.question(
                self, "Performance Check",
                f"Slower CPU detected (DSP block time {dsp_ms:.1f} ms).\nEnable 'Low-End CPU' mode? (Real-time HRTF stays active; switch anytime in Settings.)",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
            if reply == QMessageBox.Yes:
                if hasattr(self, "btn_cpu_mode"): self.btn_cpu_mode.setChecked(True)
                self.toggle_cpu_mode(True)
                return
        self.save_session_state()

    def _restore_dev_status(self):
        if self.engine.is_playing:
            self._set_dev_status(self.engine.stream_mode_status, self.engine.stream_is_exclusive)
        else:
            self._set_dev_status("Tip: Select your DAC directly instead of System Default for native sample-rate switching.", None)

    def _on_scrobble_status(self, msg):
        if getattr(self, "_settings_dlg", None):
            self._settings_dlg.lbl_scrob_status.setText(msg)
        if msg.startswith("Scrobbled") or msg.startswith("Last.fm error"):
            self._set_dev_status(f"Last.fm • {msg}", True if msg.startswith("Scrobbled") else False)
            if not hasattr(self, "_scrob_banner_timer"):
                self._scrob_banner_timer = QTimer(self)
                self._scrob_banner_timer.setSingleShot(True)
                self._scrob_banner_timer.timeout.connect(self._restore_dev_status)
            self._scrob_banner_timer.start(5000)

    def _trigger_scrobble(self, action):
        cfg = getattr(self, "scrobble_cfg", {})
        if not (cfg.get("lfm_enabled") and cfg.get("lfm_sk")):
            return
        meta = dict(getattr(self, "_current_meta", {}) or {})
        if self.engine.audio_data is not None and self.engine.fs:
            meta["duration"] = int(len(self.engine.audio_data) / float(self.engine.fs))
        meta["timestamp"] = getattr(self, "_scrobble_started_ts", int(time.time()))
        w = ScrobbleWorker(cfg, action, meta, self)
        w.status_msg.connect(self._on_scrobble_status)
        w.finished.connect(lambda: self._scrobble_workers.remove(w) if w in self._scrobble_workers else None)
        self._scrobble_workers.append(w)
        w.start()

    def toggle_spectrum_fill(self, checked):
        self.spectrum_fill_enabled = bool(checked)
        lvl = -120 if self.spectrum_fill_enabled else None
        if hasattr(self, "curve_in"):
            self.curve_in.setFillLevel(lvl)
            self.curve_out.setFillLevel(lvl)
        if hasattr(self, "save_session_state"):
            self.save_session_state()

    def _reapply_native_glass(self):
        """Re-push native glass after a mode/CPU change (backdrop scale too)."""
        if not glass or not is_glass_theme(self.current_theme):
            return
        configure_macos_glass(self, self.current_theme, True,
                              getattr(self, "glass_clarity", 45) / 100.0,
                              material=getattr(self, "glass_material", None))
        dlg = getattr(self, "_settings_dlg", None)
        if dlg is not None and dlg.isVisible():
            dlg.sync_from_main()
        props = getattr(self, "_props_dlg", None)
        if props is not None and props.isVisible() and hasattr(props, "mw"):
            configure_macos_glass(props, self.current_theme, True,
                                  getattr(self, "glass_clarity", 45) / 100.0,
                                  material=self.glass_material)

    def toggle_cpu_mode(self, checked):
        low = bool(checked)
        self.engine.low_end_mode = low
        if hasattr(self, "btn_cpu_mode"): self.btn_cpu_mode.setText("CPU: Low-End" if low else "CPU: Full Quality")
        self.combo_fps.setCurrentIndex(0 if low else GRAPH_FPS_DEFAULT_INDEX)
        if hasattr(self, 'lava_overlay'): self.lava_overlay.sync_active()
        self._reapply_native_glass()
        if self.engine.sofa_data is not None:
            self.engine._update_hrirs()
        self.save_session_state()

    def load_default_sofa(self):
        default_path = get_resource_path("default.sofa")
        prebaked_npz = get_resource_path("default_sofa.npz")
        if os.path.exists(prebaked_npz):
            npz = np.load(prebaked_npz)
            self.engine.sofa_data = _FastSofaData(npz["time"], int(npz["fs"]))
            self.engine.sofa_coords = _FastSofaCoords(npz["cart"])
            self.engine.sofa_path = default_path if os.path.exists(default_path) else prebaked_npz
            self.engine._update_hrirs()
            self.lbl_sofa_file.setText("default.sofa (Built-in)")
        elif os.path.exists(default_path):
            is_cached = os.path.exists(self.engine._sofa_cache_path(default_path))
            if not is_cached:
                self.lbl_sofa_file.setText("Caching HRTF (first launch)...")
            t_s = time.perf_counter()
            self.engine.load_sofa(default_path)
            dt_s = (time.perf_counter() - t_s) * 1000.0
            try:
                with open(os.path.join(os.path.expanduser("~"), ".hrtf_audio_player", "startup.log"), "a") as lf:
                    lf.write(f"cached={is_cached} load_sofa_ms={dt_s:.1f}\n")
            except Exception:
                pass
            self.lbl_sofa_file.setText("default.sofa (Built-in)")
            if not is_cached:
                self._set_dev_status(f"First launch complete ({dt_s/1000.0:.1f}s) — HRTF cached for instant future startups!", True)
                QTimer.singleShot(5000, lambda: self._set_dev_status("Tip: Select your DAC directly instead of System Default for native sample-rate switching.", None))
        else:
            self.lbl_sofa_file.setText("No SOFA loaded")

    def init_ui(self):
        central = QWidget()
        central.setObjectName("centralWidget")
        self.setCentralWidget(central)
        self.lava_overlay = LavaLampOverlay(self, central)
        self.lava_overlay.lower()

        # Keep the whole player scrollable so opening DSP controls never
        # squishes the cover / transport / spectrum. Transparent viewport so
        # the native glass material and lava wash stay visible behind it.
        outer_layout = QVBoxLayout(central)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)
        self.main_scroll = QScrollArea(central)
        self.main_scroll.setObjectName("mainScroll")
        self.main_scroll.setFrameShape(QScrollArea.NoFrame)
        self.main_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.main_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.main_scroll.setWidgetResizable(True)
        self.main_scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        translucent = windows_transparency_enabled()
        self.main_scroll.setAttribute(Qt.WA_TranslucentBackground, translucent)
        self.main_scroll.setAutoFillBackground(False)
        viewport = self.main_scroll.viewport()
        viewport.setAttribute(Qt.WA_TranslucentBackground, translucent)
        viewport.setAttribute(Qt.WA_NoSystemBackground, translucent)
        viewport.setAutoFillBackground(False)
        outer_layout.addWidget(self.main_scroll)
        content = QWidget(self.main_scroll)
        content.setObjectName("mainContent")
        # A plain QWidget paints the palette window color by default; that
        # opaque fill hid the native NSGlassEffectView behind the scroll area.
        content.setAttribute(Qt.WA_TranslucentBackground, translucent)
        content.setAttribute(Qt.WA_NoSystemBackground, translucent)
        content.setAutoFillBackground(False)
        self.main_content = content
        self.main_scroll.setWidget(content)
        self.main_scroll.verticalScrollBar().valueChanged.connect(
            lambda *_: schedule_macos_panel_glass_sync(self)
        )
        self.lava_overlay.lower()

        main_layout = QHBoxLayout(content)
        main_layout.setSpacing(10)
        main_layout.setContentsMargins(20, 40 if sys.platform == 'darwin' else 20, 20, 20)

        # --- LEFT SIDE: LIBRARY ---
        left_card = make_glass_card()
        self.left_card = left_card
        # Default window is slightly taller for the graph; keep the library
        # card at its original 820px-window proportion.
        left_card.setFixedHeight(_LIBRARY_BASE_HEIGHT)
        left_layout = QVBoxLayout(left_card)
        left_layout.setContentsMargins(14, 14, 14, 14)
        
        lib_top = QHBoxLayout()
        self.btn_open_file = QPushButton("Open File")
        self.btn_open_file.clicked.connect(self.open_single_file)
        self.btn_scan = QPushButton("Scan Folder")
        self.btn_scan.clicked.connect(self.scan_folder)
        self.lbl_lib_info = QLabel("Library empty")
        lib_top.addWidget(self.btn_open_file)
        lib_top.addWidget(self.btn_scan)
        lib_top.addWidget(self.lbl_lib_info, 1)
        left_layout.addLayout(lib_top)

        filter_layout = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search title or artist...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setFocusPolicy(Qt.ClickFocus)
        self.search_input.returnPressed.connect(self.setFocus)
        self.search_input.textChanged.connect(self.filter_playlist)

        self.combo_group = QComboBox()
        self.combo_group.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.combo_group.setMinimumWidth(116)
        self.combo_group.view().setMinimumWidth(126)
        self.combo_group.addItems([
            "Custom",
            "Tracks",
            "Artist",
            "Album",
            "Artist • Album"
        ])
        self.combo_group.setCurrentIndex(4)
        self.combo_group.currentIndexChanged.connect(self.apply_sort)

        self.btn_sort_dir = QPushButton("A-Z")
        self.btn_sort_dir.setCheckable(True)
        self.btn_sort_dir.setFixedWidth(50)
        self.btn_sort_dir.setStyleSheet("padding: 6px 4px;")
        self.btn_sort_dir.toggled.connect(self.apply_sort)

        filter_layout.setSpacing(6)
        filter_layout.addWidget(self.search_input, 1)
        filter_layout.addWidget(self.combo_group, 0)
        filter_layout.addWidget(self.btn_sort_dir, 0)
        left_layout.addLayout(filter_layout)

        self.list_widget = MarqueeListWidget()
        self.list_widget.itemDoubleClicked.connect(self.play_selected_item)
        self.list_widget.itemClicked.connect(self._on_list_item_clicked)
        self.list_widget.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list_widget.customContextMenuRequested.connect(self._show_playlist_context_menu)
        self.list_widget.setDragDropMode(QListWidget.NoDragDrop if (hasattr(self, 'combo_group') and self.combo_group.currentIndex() in (3, 4)) else QListWidget.InternalMove)
        self.list_widget.setDefaultDropAction(Qt.MoveAction)
        self.list_widget.setSelectionMode(QListWidget.ExtendedSelection)
        self.list_widget.model().rowsMoved.connect(self.on_playlist_reordered)
        left_layout.addWidget(self.list_widget, 1)
        
        main_layout.addWidget(left_card, stretch=1, alignment=Qt.AlignTop)

        # --- RIGHT SIDE: PLAYER & DSP ---
        right_layout = QVBoxLayout()
        right_layout.setSpacing(10)
        top_card = make_glass_card()
        top_card_layout = QVBoxLayout(top_card)
        top_card_layout.setContentsMargins(14, 14, 14, 14)
        top_card_layout.setSpacing(8)
        
        # Top Controls
        file_layout = QHBoxLayout()
        self.btn_load_sofa = QPushButton("Load SOFA")
        self.btn_load_sofa.clicked.connect(self.load_sofa)
        self.lbl_sofa_file = QLabel("No SOFA loaded")
        self.lbl_sofa_file.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        
        self.btn_export = QPushButton("Export Track")
        self.btn_export.clicked.connect(self.export_track)
        self.btn_export.setEnabled(False)
        
        self.btn_go_live = QPushButton("Go Live")
        self.btn_go_live.setCheckable(True)
        self.btn_go_live.setVisible(_get_mac_tap() is not None)
        self.btn_go_live.clicked.connect(self.toggle_go_live)

        file_layout.addWidget(self.btn_load_sofa)
        file_layout.addWidget(self.lbl_sofa_file, 1)
        file_layout.addWidget(self.btn_go_live)
        file_layout.addWidget(self.btn_export)

        self.btn_settings = QPushButton("⚙")
        self.btn_settings.setToolTip("Appearance & App Settings")
        self.btn_settings.setFixedSize(42, 34)
        self.btn_settings.setStyleSheet("font-size: 19px; padding: 0px 0px 1px 0px;")
        self.btn_settings.clicked.connect(self.open_settings)
        file_layout.addWidget(self.btn_settings)
        top_card_layout.addLayout(file_layout)

        dev_layout = QHBoxLayout()
        dev_layout.addWidget(QLabel("Output Device:"))
        self.combo_device = DeviceComboBox()
        self.combo_device.refresh_callback = self._on_device_popup
        self.combo_device.addItem("System Default", None)
        self.combo_device.currentIndexChanged.connect(self.change_device)
        dev_layout.addWidget(self.combo_device, 1)
        
        self.lbl_sr = QLabel("Stream SR: -")
        self.lbl_sr.setStyleSheet("color: #ff9500; font-weight: bold;")
        dev_layout.addWidget(self.lbl_sr)
        top_card_layout.addLayout(dev_layout)

        _is_first = (not os.path.exists(get_resource_path("default_sofa.npz"))) and (not os.path.exists(self.engine._sofa_cache_path(get_resource_path("default.sofa"))) if os.path.exists(get_resource_path("default.sofa")) else False)
        self.lbl_dev_status = QLabel("First launch: caching HRTF acoustic profile — subsequent startups will be instant." if _is_first else "Tip: Select your DAC directly instead of System Default for native sample-rate switching.")
        self._dev_status_exclusive = "info" if _is_first else None
        if _is_first:
            self.lbl_dev_status.setStyleSheet("color: #64d2ff; font-size: 12px; font-weight: bold; margin-bottom: 4px;")
        self.lbl_dev_status.setWordWrap(True)
        if not _is_first:
            self.lbl_dev_status.setStyleSheet(self._dev_status_style())
        top_card_layout.addWidget(self.lbl_dev_status)

        # Album Art & Track Info
        info_layout = QHBoxLayout()
        self.lbl_cover = QLabel()
        self.lbl_cover.setFixedSize(120, 120)
        self.lbl_cover.setStyleSheet("background-color: rgba(0,0,0,90); border: 1px solid rgba(255,255,255,45); border-radius: 12px;")
        self.glass_lens = GlassLensOverlay(self, self.lbl_cover)
        self.glass_lens.sync_active()
        
        track_text_layout = QVBoxLayout()
        self.lbl_track_title = MarqueeLabel("No Track Playing")
        self.lbl_track_title.setObjectName("trackTitle")
        self.lbl_track_artist = MarqueeLabel("Unknown Artist")
        self.lbl_track_artist.setObjectName("trackArtist")
        track_text_layout.addStretch()
        track_text_layout.addWidget(self.lbl_track_title)
        track_text_layout.addWidget(self.lbl_track_artist)
        track_text_layout.addStretch()
        
        info_layout.addWidget(self.lbl_cover)
        info_layout.addLayout(track_text_layout, 1)

        perf_box = QVBoxLayout()
        perf_row = QHBoxLayout()
        self.btn_dsp_perf = QPushButton("DSP Time: Off")
        self.btn_dsp_perf.setCheckable(True)
        self.btn_dsp_perf.clicked.connect(self.toggle_dsp_perf)
        self.lbl_dsp_perf = QLabel("")
        self.lbl_dsp_perf.setStyleSheet("color: #0a84ff; font-weight: bold; font-family: 'Helvetica Neue';")
        self.lbl_dsp_perf.setVisible(False)
        perf_row.addWidget(self.btn_dsp_perf)
        perf_row.addWidget(self.lbl_dsp_perf)
        perf_box.addLayout(perf_row)
        perf_box.addStretch()
        info_layout.addLayout(perf_box)

        top_card_layout.addLayout(info_layout)

        # Seekbar
        seek_layout = QHBoxLayout()
        seek_layout.setContentsMargins(0, 8, 0, 2)
        self.lbl_time_current = QLabel("00:00")
        self.slider_seek = ClickSeekSlider(Qt.Horizontal)
        self.slider_seek.setRange(0, 1000)
        self.slider_seek.sliderMoved.connect(self.seek_audio)
        self.lbl_time_total = QLabel("00:00")
        
        seek_layout.addWidget(self.lbl_time_current)
        seek_layout.addWidget(self.slider_seek, 1)
        seek_layout.addWidget(self.lbl_time_total)
        top_card_layout.addLayout(seek_layout)

        # Transport Controls
        btn_layout = QHBoxLayout()
        self.btn_prev = QPushButton("⏮ Prev")
        self.btn_prev.clicked.connect(self.play_prev_track)

        self.btn_play = QPushButton("▶ Play")
        self.btn_play.setObjectName("playBtn")
        self.btn_play.setFixedWidth(120)
        self.btn_play.setFocusPolicy(Qt.NoFocus)
        self.btn_play.clicked.connect(self.toggle_play)

        self.btn_next = QPushButton("Next ⏭")
        self.btn_next.clicked.connect(self.play_next_track)

        self.btn_shuffle = QPushButton("Shuffle: Off")
        self.btn_shuffle.setCheckable(True)
        self.btn_shuffle.clicked.connect(self.toggle_shuffle)

        btn_layout.addWidget(self.btn_prev)
        btn_layout.addWidget(self.btn_play)
        btn_layout.addWidget(self.btn_next)
        btn_layout.addWidget(self.btn_shuffle)
        top_card_layout.addLayout(btn_layout)

        dsp_btn_layout = QHBoxLayout()
        self.btn_bypass = QPushButton("Bypass DSP")
        self.btn_bypass.setCheckable(True)
        self.btn_bypass.clicked.connect(self.toggle_bypass)

        self.btn_bit_perfect = RightClickPushButton("Bit-Perfect: Off")
        self.btn_bit_perfect.setCheckable(True)
        self.btn_bit_perfect.setToolTip("Left-click: Safe gradual volume ramp to 100%\nRight-click: Instant 100% Bit-Perfect")
        self.btn_bit_perfect.clicked.connect(self.toggle_bit_perfect)
        self.btn_bit_perfect.rightClicked.connect(self.instant_bit_perfect)

        self.btn_highs = QPushButton("Highs Fix: On")
        self.btn_highs.setCheckable(True)
        self.btn_highs.setChecked(True)
        self.btn_highs.clicked.connect(self.toggle_highs)

        self.btn_float_mode = FloatSchemeButton("Hard Clip (Exact)", self)
        self.btn_float_mode.setCheckable(True)
        self.btn_float_mode.setChecked(False)
        self.btn_float_mode.clicked.connect(self.toggle_float_mode)

        dsp_btn_layout.addWidget(self.btn_bypass)
        dsp_btn_layout.addWidget(self.btn_bit_perfect)
        dsp_btn_layout.addWidget(self.btn_highs)
        dsp_btn_layout.addWidget(self.btn_float_mode)
        top_card_layout.addLayout(dsp_btn_layout)

        right_layout.addWidget(top_card)

        # Peak Meter & FPS
        spec_card = make_glass_card()
        spec_layout = QVBoxLayout(spec_card)
        spec_layout.setContentsMargins(14, 12, 14, 12)
        spec_layout.setSpacing(6)
        peak_layout = QHBoxLayout()
        
        peak_layout.addWidget(QLabel("FPS:"))
        self.combo_fps = QComboBox()
        self.combo_fps.addItems(["10 FPS", "30 FPS", "60 FPS", "120 FPS"])
        self.combo_fps.setCurrentIndex(GRAPH_FPS_DEFAULT_INDEX)
        self.combo_fps.setFixedWidth(100)
        # Keep the popup wide enough for "120 FPS" even though the closed
        # control is compact; otherwise Qt elides items to "12...PS".
        self.combo_fps.view().setMinimumWidth(132)
        self.combo_fps.view().setTextElideMode(Qt.ElideNone)
        self.combo_fps.currentIndexChanged.connect(self.change_fps)
        peak_layout.addWidget(self.combo_fps)

        peak_layout.addWidget(QLabel("Decay:"))
        self.combo_smooth = QComboBox()
        self.combo_smooth.addItems(["Instant", "Fast", "Medium", "Slow"])
        self.combo_smooth.setCurrentIndex(1)
        self.combo_smooth.setFixedWidth(100)
        self.combo_smooth.view().setMinimumWidth(120)
        self.combo_smooth.view().setTextElideMode(Qt.ElideNone)
        self.combo_smooth.currentIndexChanged.connect(self.change_smoothing)
        peak_layout.addWidget(self.combo_smooth)

        self.btn_stereo_scope = QPushButton("Stereo: Off")
        self.btn_stereo_scope.setCheckable(True)
        self.btn_stereo_scope.setChecked(False)
        self.btn_stereo_scope.clicked.connect(self.toggle_stereo_scope)
        peak_layout.addWidget(self.btn_stereo_scope)

        self.btn_full_scope = QPushButton("Scope: Off")
        self.btn_full_scope.setCheckable(True)
        self.btn_full_scope.setChecked(False)
        self.btn_full_scope.setToolTip(
            "Compact peak scope: fast waveform with 0 dBFS, -0.5 dB limiter and peak dots"
        )
        self.btn_full_scope.clicked.connect(self.toggle_full_scope)
        peak_layout.addWidget(self.btn_full_scope)
        peak_layout.addStretch()

        spec_layout.addLayout(peak_layout)

        perf_row = QHBoxLayout()
        perf_row.setContentsMargins(0, 0, 0, 0)
        perf_row.setSpacing(6)
        self.lbl_perf = QLabel("Perf: idle")
        self.lbl_perf.setMaximumHeight(16)
        self.lbl_perf.setStyleSheet(f"color: {self._muted_text_color()}; font-size: 11px; font-weight: bold;")
        self.lbl_perf.setToolTip("Start playback to measure real graph FPS.")
        perf_row.addWidget(self.lbl_perf)
        perf_row.addStretch()

        self.lbl_peak = QLabel("Peak: -inf dB")
        self.lbl_peak.setFixedWidth(_PEAK_LABEL_WIDTH)
        self.lbl_peak.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        self.lbl_peak.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.lbl_peak.setToolTip("Post-HRTF peak and active auto-trim attenuation")
        self.lbl_peak.setStyleSheet("color: #34c759; font-weight: bold; font-family: 'Helvetica Neue';")
        perf_row.addWidget(self.lbl_peak)

        spec_layout.addLayout(perf_row)

        # Graph
        self.plot_widget = HoverPlotWidget(title="Real-time Spectrum: Input vs Output")
        self.plot_widget.setMinimumHeight(150)
        self.plot_widget.setBackground((0, 0, 0, 0))
        self.plot_widget.setStyleSheet('background: transparent; border: none;')
        self.plot_widget.viewport().setAutoFillBackground(False)
        self.plot_widget.getPlotItem().getViewBox().setBackgroundColor((0, 0, 0, 0))
        self.plot_widget.showGrid(x=True, y=True, alpha=0.3)
        self.plot_widget.setLogMode(x=True, y=False)
        self.plot_widget.hideButtons()
        self.plot_widget.setMouseEnabled(x=False, y=False)
        
        # STATIC Y-AXIS RANGE
        self.plot_widget.setYRange(-100, 5) 
        
        self.plot_widget.setLabel('left', 'Amplitude', units='dB')
        self.plot_widget.setLabel('bottom', 'Frequency (Hz)')
        self.legend = self.plot_widget.addLegend(offset=(10, 10))
        self.legend.setOpacity(0.1)
        self.plot_widget.legend = self.legend
        
        # STATIC X-AXIS RANGE & TICKS
        f_ticks = [20, 30, 50, 70, 100, 200, 300, 500, 700, 1000, 2000, 3000, 5000, 7000, 10000, 20000, 30000, 40000]
        ticks = []
        for f in f_ticks:
            label = f"{f/1000:g}k" if f >= 1000 else str(f)
            ticks.append((np.log10(f), label))
        self.plot_widget.getAxis('bottom').setTicks([ticks])
        
        self.clip_line = pg.InfiniteLine(pos=0, angle=0, pen=pg.mkPen('r', style=Qt.DashLine, width=1))
        self.plot_widget.addItem(self.clip_line)
        
        from PySide6.QtGui import QColor
        self.curve_in = self.plot_widget.plot(pen=pg.mkPen('#007aff', width=2), name="Input", fillLevel=-120, brush=pg.mkBrush(QColor(0, 122, 255, 35)))
        self.curve_in.setDownsampling(auto=True, method='subsample')
        self.curve_in.setClipToView(True)
        
        self.curve_hrir = self.plot_widget.plot(pen=pg.mkPen('#ff2d55', width=2), name="HRIR Only (Raw)")
        self.curve_hrir.setDownsampling(auto=True, method='subsample')
        self.curve_hrir.setClipToView(True)
        
        self.curve_out = self.plot_widget.plot(pen=pg.mkPen('#34c759', width=2), name="Processed Output", fillLevel=-120, brush=pg.mkBrush(QColor(52, 199, 89, 40)))
        self.curve_out.setDownsampling(auto=True, method='subsample')
        self.curve_out.setClipToView(True)
        
        self.curve_corr = self.plot_widget.plot(pen=pg.mkPen('#ff9500', width=2, style=Qt.DashLine), name="Correction Curve")
        self.curve_corr.setDownsampling(auto=True, method='subsample')
        self.curve_corr.setClipToView(True)
        
        spec_row = QHBoxLayout()
        spec_row.setContentsMargins(0, 0, 0, 0)
        spec_row.setSpacing(10)
        spec_row.addWidget(self.plot_widget, 1)
        self.stereo_analyzer = StereoAnalyzerWidget(self)
        self.stereo_analyzer.setVisible(False)
        spec_row.addWidget(self.stereo_analyzer)
        self.full_scope = FullScaleScopeWidget(self)
        self.full_scope.setVisible(False)
        spec_row.addWidget(self.full_scope, 0, Qt.AlignTop)
        spec_layout.addLayout(spec_row, stretch=1)
        right_layout.addWidget(spec_card, stretch=1)

        # DSP Sliders (Collapsible)
        dsp_card = make_glass_card()
        dsp_card_layout = QVBoxLayout(dsp_card)
        dsp_card_layout.setContentsMargins(14, 10, 14, 10)
        dsp_card_layout.setSpacing(6)
        dsp_header_layout = QHBoxLayout()
        self.btn_toggle_dsp_panel = QPushButton("DSP Controls ▼")
        self.btn_toggle_dsp_panel.setCheckable(True)
        self.btn_toggle_dsp_panel.setChecked(False)
        self.btn_toggle_dsp_panel.clicked.connect(self.toggle_dsp_panel)
        dsp_header_layout.addWidget(self.btn_toggle_dsp_panel)
        dsp_header_layout.addSpacing(20)
        dsp_header_layout.addWidget(QLabel("Volume:"))
        self.slider_vol = ResetSlider(44, Qt.Horizontal)
        self.slider_vol.setRange(0, 100)
        self.slider_vol.setValue(int(round(self.engine.volume * 100)))
        self.slider_vol.valueChanged.connect(self.update_volume)

        self.lbl_vol = QLabel(f"{int(round(self.engine.volume * 100))} %")
        self.lbl_vol.setFixedWidth(45)
        self.lbl_vol.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

        dsp_header_layout.addWidget(self.slider_vol, 1)
        dsp_header_layout.addWidget(self.lbl_vol)

        dsp_card_layout.addLayout(dsp_header_layout)

        self.dsp_panel = QWidget()
        self.dsp_panel.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.dsp_panel.setVisible(False)
        ctrl_layout = QVBoxLayout(self.dsp_panel)
        ctrl_layout.setContentsMargins(0, 4, 0, 0)
        ctrl_layout.setSpacing(6)
        
        az_layout = QHBoxLayout()
        az_layout.addWidget(QLabel("Azimuth:"))
        self.slider_az = ResetSlider(60, Qt.Horizontal)
        self.slider_az.setRange(-90, 90)
        self.slider_az.setValue(60)
        self.slider_az.valueChanged.connect(self.slider_az_changed)
        
        self.spin_az = QSpinBox()
        self.spin_az.setRange(-90, 90)
        self.spin_az.setValue(60)
        self.spin_az.setSuffix(" °")
        self.spin_az.valueChanged.connect(self.spin_az_changed)
        
        az_layout.addWidget(self.slider_az, 1)
        az_layout.addWidget(self.spin_az)
        ctrl_layout.addLayout(az_layout)

        el_layout = QHBoxLayout()
        el_layout.addWidget(QLabel("Elevation:"))
        self.slider_el = ResetSlider(0, Qt.Horizontal)
        self.slider_el.setRange(-45, 45)
        self.slider_el.setValue(0)
        self.slider_el.valueChanged.connect(self.slider_el_changed)
        
        self.spin_el = QSpinBox()
        self.spin_el.setRange(-45, 45)
        self.spin_el.setValue(0)
        self.spin_el.setSuffix(" °")
        self.spin_el.valueChanged.connect(self.spin_el_changed)
        
        el_layout.addWidget(self.slider_el, 1)
        el_layout.addWidget(self.spin_el)
        ctrl_layout.addLayout(el_layout)
        
        bass_layout = QHBoxLayout()
        bass_layout.addWidget(QLabel("Bass Trim:"))
        self.slider_bass = ResetSlider(0, Qt.Horizontal)
        self.slider_bass.setRange(-60, 60)
        self.slider_bass.setValue(0)
        self.slider_bass.valueChanged.connect(self.slider_bass_changed)
        
        self.lbl_bass = QLabel("0.0 dB")
        self.lbl_bass.setFixedWidth(55)
        self.lbl_bass.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        
        bass_layout.addWidget(self.slider_bass, 1)
        bass_layout.addWidget(self.lbl_bass)
        ctrl_layout.addLayout(bass_layout)

        treble_layout = QHBoxLayout()
        treble_layout.addWidget(QLabel("Treble Trim:"))
        self.slider_treble = ResetSlider(0, Qt.Horizontal)
        self.slider_treble.setRange(-60, 60)
        self.slider_treble.setValue(0)
        self.slider_treble.valueChanged.connect(self.slider_treble_changed)
        
        self.lbl_treble = QLabel("0.0 dB")
        self.lbl_treble.setFixedWidth(55)
        self.lbl_treble.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        
        treble_layout.addWidget(self.slider_treble, 1)
        treble_layout.addWidget(self.lbl_treble)
        ctrl_layout.addLayout(treble_layout)

        self.chk_tonal = QCheckBox("Tonal Match (Neutralize coloration)")
        self.chk_tonal.setChecked(True)
        self.chk_tonal.stateChanged.connect(self.toggle_tonal_match)
        ctrl_layout.addWidget(self.chk_tonal)

        dsp_card_layout.addWidget(self.dsp_panel)
        right_layout.addWidget(dsp_card)
        
        main_layout.addLayout(right_layout, stretch=2)
        self._update_graph_theme()

    # --- LIBRARY LOGIC ---
    def scan_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Music Folder")
        if folder:
            self.btn_scan.setEnabled(False)
            self.lbl_lib_info.setText("Scanning...")
            if self.scanner_thread is not None and self.scanner_thread.isRunning():
                self.scanner_thread.quit()
                self.scanner_thread.wait()
            self.scanner_thread = ScannerThread(folder)
            self.scanner_thread.finished_scanning.connect(self.on_scan_finished)
            self.scanner_thread.start()

    def on_scan_finished(self, tracks, auto_play_if_empty=False):
        was_empty = len(self.library_tracks) == 0
        existing_map = {t['path']: i for i, t in enumerate(self.library_tracks)}

        added = 0
        for track in tracks:
            if track['path'] not in existing_map:
                self.library_tracks.append(track)
                self.custom_tracks.append(track)
                existing_map[track['path']] = len(self.library_tracks) - 1
                added += 1
            else:
                # Update metadata for existing tracks
                idx = existing_map[track['path']]
                old_track = self.library_tracks[idx]
                if old_track.get('album') != track.get('album') and track.get('album') != "Unknown Album":
                    old_track['album'] = track.get('album')
                if old_track.get('artist') != track.get('artist') and track.get('artist') != "Unknown Artist":
                    old_track['artist'] = track.get('artist')

        if hasattr(self, "combo_group") and self.combo_group.currentIndex() != 0:
            self.apply_sort()
            self.lbl_lib_info.setText(f"{len(self.library_tracks)} tracks in playlist")
            self.btn_scan.setEnabled(True)
            if auto_play_if_empty and was_empty and self.library_tracks:
                target_t = self.library_tracks[0]
                item = next((self.list_widget.item(r) for r in range(self.list_widget.count()) if (self.list_widget.item(r).data(Qt.UserRole) or {}).get('path') == target_t['path']), None)
                if item:
                    self.list_widget.setCurrentItem(item)
                    self.play_selected_item(item)
            return

        # Rebuild the entire widget from scratch to fix missing tracks and layout glitches
        self._rebuild_playlist_widget()
        
        self.lbl_lib_info.setText(f"{len(self.library_tracks)} tracks in playlist")
        self.btn_scan.setEnabled(True)
        
        if hasattr(self, "search_input") and self.search_input.text():
            self.filter_playlist(self.search_input.text())

        if auto_play_if_empty and was_empty and self.library_tracks:
            item = self.list_widget.item(0)
            self.list_widget.setCurrentItem(item)
            self.play_selected_item(item)

        self.save_session_state()

    def play_selected_item(self, item):
        self._pending_load_path = None
        self._pending_resume_sec = 0.0
        if getattr(self.engine, "use_mac_tap", False):
            self.btn_go_live.blockSignals(True)
            self.btn_go_live.setChecked(False)
            self.btn_go_live.setText("Go Live")
            self.btn_go_live.blockSignals(False)
            self.engine.use_mac_tap = False
            self.engine.auto_trim_gain = 1.0
            self.engine.output_makeup_gain = 1.0
            self.slider_seek.setEnabled(True)
            self.btn_prev.setEnabled(True)
            self.btn_next.setEnabled(True)
            self.btn_export.setEnabled(True)
        track = item.data(Qt.UserRole)
        if not isinstance(track, dict) or track.get("_is_header"):
            return
        self._last_user_track_path = track['path']
        self.current_track_index = next((i for i, t in enumerate(self.library_tracks) if t['path'] == track['path']), -1)
        self._peak_hold = 0.0
        self._peak_hold_t = None
        
        self.lbl_track_title.setText(track['title'])
        self.lbl_track_artist.setText(track['artist'])
        self._current_meta = dict(track)
        self._scrobble_sent = False
        self._scrobble_elapsed_sec = 0.0
        self._scrobble_last_tick = time.perf_counter()
        self._scrobble_started_ts = int(time.time())
        self._trigger_scrobble('now_playing')
        
        cover_bytes = _extract_cover_bytes(track['path'])
        if cover_bytes:
            pixmap = QPixmap()
            pixmap.loadFromData(cover_bytes)
            self._raw_cover_pixmap = pixmap.scaled(440, 440, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            self._last_cover_render_key = None
            self.update_cover_art_size()
        else:
            self._set_cover_badge("No Cover", "#666666", 26)
            
        self.load_audio_file(track['path'])

    def toggle_shuffle(self, state):
        self.shuffle_enabled = bool(state)
        self.btn_shuffle.setText("Shuffle: On" if self.shuffle_enabled else "Shuffle: Off")
        if hasattr(self, 'save_session_state'):
            self.save_session_state()

    def play_next_track(self):
        if not self.library_tracks:
            return
        n = len(self.library_tracks)
        if self.shuffle_enabled and n > 1:
            candidates = [i for i in range(n) if i != self.current_track_index]
            self.current_track_index = random.choice(candidates)
        else:
            self.current_track_index = (self.current_track_index + 1) % n
        target_t = self.library_tracks[self.current_track_index]
        item = next((self.list_widget.item(r) for r in range(self.list_widget.count()) if (self.list_widget.item(r).data(Qt.UserRole) or {}).get('path') == target_t['path']), None)
        if item is None:
            return
        self.list_widget.setCurrentItem(item)
        self.play_selected_item(item)

    def play_prev_track(self):
        if not self.library_tracks:
            return
        self.current_track_index = (self.current_track_index - 1) % len(self.library_tracks)
        target_t = self.library_tracks[self.current_track_index]
        item = next((self.list_widget.item(r) for r in range(self.list_widget.count()) if (self.list_widget.item(r).data(Qt.UserRole) or {}).get('path') == target_t['path']), None)
        if item is None:
            return
        self.list_widget.setCurrentItem(item)
        self.play_selected_item(item)

    # --- PLAYER LOGIC ---
    def load_audio_file(self, filepath):
        self.engine.stop(fast=True)
        self.btn_play.setText("▶ Play")
        self.btn_play.setEnabled(False)
        self.btn_export.setEnabled(False)
        self.timer.stop()
        self.viz_timer.stop()
        self.smoothed_in = None
        
        self.slider_seek.setValue(0)
        self.lbl_time_current.setText("00:00")
        self.lbl_time_total.setText("00:00")
        
        # Clean up previous thread if exists
        if self.loader_thread is not None:
            old_thread = self.loader_thread
            self.loader_thread = None
            try:
                old_thread.finished_loading.disconnect()
            except Exception:
                pass
            if old_thread.isRunning():
                old_thread.quit()
                old_thread.wait()
        
        self.loader_thread = LoaderThread(filepath)
        self.loader_thread.finished_loading.connect(self.on_audio_loaded)
        self.loader_thread.start()

    def on_audio_loaded(self, success, filepath):
        if self.sender() is not None and self.sender() is not self.loader_thread:
            return
        self.btn_play.setEnabled(True)
        
        if success and self.loader_thread is not None:
            if self.loader_thread.result_fs is None:
                return # Ignore stale signals from old threads
            self.engine.audio_data = self.loader_thread.result_data
            self.engine.fs = self.loader_thread.result_fs
            self.engine.file_fs = self.loader_thread.result_fs
            
            sr_khz = self.engine.fs / 1000.0
            self.lbl_sr.setText(f"Stream SR: {sr_khz:.1f} kHz")
            
            self.engine.current_frame = 0
            
            # _update_hrirs()/_update_filters() already recompute the
            # attenuate-only per-track output gain, so don't scan twice.
            if self.engine.sofa_data is not None:
                self.engine._update_hrirs()
            else:
                self.engine._update_filters()
            total_sec = len(self.engine.audio_data) / self.engine.fs
            self.lbl_time_total.setText(self.format_time(total_sec))
            self.btn_export.setEnabled(True)
            
            resume_sec = getattr(self, "_pending_resume_sec", 0.0)
            if resume_sec > 0.0:
                self._pending_resume_sec = 0.0
                target_frame = int(resume_sec * self.engine.fs)
                self.engine.seek(target_frame)
                self.lbl_time_current.setText(self.format_time(resume_sec))
                progress = (target_frame / len(self.engine.audio_data)) * 1000
                self.slider_seek.setValue(int(progress))
            self.toggle_play()

        else:
            self.lbl_track_title.setText("Error loading file")

    def load_sofa(self):
        filepath, _ = QFileDialog.getOpenFileName(self, "Open SOFA", "", "SOFA Files (*.sofa)")
        if filepath:
            self.lbl_sofa_file.setText(os.path.basename(filepath))
            self.engine.load_sofa(filepath)

    def export_track(self):
        if self.engine.audio_data is None:
            QMessageBox.warning(self, "Error", "No audio loaded.")
            return

        default_filename = os.path.expanduser("~/Documents/HRTF_Processed.flac")
        filepath, _ = QFileDialog.getSaveFileName(self, "Export Processed Track", default_filename, "FLAC Files (*.flac);;All Files (*)")
        
        if not filepath:
            return
            
        self.btn_export.setEnabled(False)
        self.btn_export.setText("Exporting...")
        
        if self.export_thread is not None and self.export_thread.isRunning():
            self.export_thread.quit()
            self.export_thread.wait()
        self.export_thread = ExportThread(filepath, self.engine)
        self.export_thread.finished_export.connect(self.on_export_finished)
        self.export_thread.start()

    def on_export_finished(self, success, msg):
        self.btn_export.setEnabled(True)
        self.btn_export.setText("Export Track")
        
        if success:
            QMessageBox.information(self, "Export Complete", f"Successfully exported to:\n{msg}")
        else:
            QMessageBox.critical(self, "Export Error", f"Failed to export track:\n{msg}")

    def force_refresh_devices(self):
        was_playing = self.engine.is_playing
        if was_playing:
            self.engine.stop()
            
        try:
            sd._terminate()
            sd._initialize()
        except Exception as e:
            print(f"PortAudio re-init error: {e}")
            
        self.refresh_devices()
        
        if was_playing:
            self.engine.start()

    def _on_device_popup(self):
        if not self.engine.is_playing:
            try:
                sd._terminate()
                sd._initialize()
            except Exception:
                pass
        self.refresh_devices(initial=True)

    def refresh_devices(self, initial=False):
        current_data = self.combo_device.currentData() 
        
        self.combo_device.blockSignals(True)
        try:
            devices = sd.query_devices()
            hostapis = sd.query_hostapis()
            try:
                sys_def = sd.query_devices(kind='output')
                sys_def_name = sys_def['name'] if sys_def else "Unknown"
            except Exception:
                sys_def_name = "Unknown"

            dev_list = []
            for i, d in enumerate(devices):
                if d['max_output_channels'] <= 0:
                    continue
                if sys.platform == "win32":
                    api_name = hostapis[d['hostapi']]['name']
                    if "WASAPI" not in api_name and "ASIO" not in api_name:
                        continue
                    dev_list.append((f"[{api_name.replace('Windows ', '')}] {d['name']}", i))
                else:
                    dev_list.append((d['name'], i))

            new_items = [(f"System Default ({sys_def_name})", None)] + dev_list
            
            current_items = [(self.combo_device.itemText(i), self.combo_device.itemData(i)) for i in range(self.combo_device.count())]
            
            if current_items != new_items or initial:
                self.combo_device.clear()
                for name, idx in new_items:
                    self.combo_device.addItem(name, idx)
                
                found = False
                for i in range(self.combo_device.count()):
                    if self.combo_device.itemData(i) == current_data:
                        self.combo_device.setCurrentIndex(i)
                        found = True
                        break
                
                if not found:
                    self.combo_device.setCurrentIndex(0) 
                    
                self.engine.selected_device = self.combo_device.currentData()
                
        except Exception as e:
            print(f"Error refreshing devices: {e}")
            
        self.combo_device.blockSignals(False)

    def toggle_go_live(self, checked):
        is_live = bool(checked)
        was_playing = self.engine.is_playing
        if was_playing:
            self.engine.stop(fast=True)
        self.engine.use_mac_tap = is_live
        if is_live:
            self.engine.tonal_filter = None
            self.engine.correction_f = None
            self.engine.correction_db = None
            self.curve_corr.setData([], [])
            self.engine._update_filters()
        self.engine.input_device = None
        self.btn_go_live.setText("Live: ON" if is_live else "Go Live")
        self.slider_vol.default_value = 80 if is_live else 44
        if is_live:
            self._pre_live_vol = self.slider_vol.value()
            if not self.engine.bit_perfect and self.slider_vol.value() < 75:
                self.slider_vol.setValue(80)
        elif hasattr(self, "_pre_live_vol") and not self.engine.bit_perfect:
            self.slider_vol.setValue(self._pre_live_vol)
        self.slider_vol.default_value = 80 if is_live else 44
        self.slider_seek.setEnabled(not is_live)
        self.btn_prev.setEnabled(not is_live)
        self.btn_next.setEnabled(not is_live)
        if is_live:
            self.btn_export.setEnabled(False)
            if self.engine.selected_device is None:
                for i in range(1, self.combo_device.count()):
                    self.combo_device.setCurrentIndex(i)
                    break
            self._set_cover_badge("LIVE", "#0a84ff", 44)
            self.lbl_track_title.setText("Live System Audio")
            self.lbl_track_artist.setText("macOS Driver-Free Process Tap")
            self.btn_play.setEnabled(True)
            tap = _get_mac_tap()
            if tap is not None:
                nat_sr = tap.huq_tap_start()
                if nat_sr > 0.0:
                    nat = int(round(nat_sr))
                    self.engine.tap_native_fs = nat
                    if self.engine.fs != nat:
                        self.engine.fs = nat
                        if self.engine.sofa_data is not None:
                            self.engine._update_hrirs()
                        else:
                            self.engine._update_filters()
            self.smoothed_in = None
            if not self.engine.is_playing:
                self.toggle_play()
            else:
                self.btn_play.setText("⏸ Pause")
                if not self.viz_timer.isActive():
                    self.viz_timer.start()
            self.live_tonal_timer.start()
            QTimer.singleShot(450, self._update_live_tonal_match)
            self.lbl_sr.setText(f"Stream SR: {self.engine.fs / 1000.0:.1f} kHz (Native)")
        else:
            self.live_tonal_timer.stop()
            self.engine.auto_trim_gain = 1.0
            self.engine.output_makeup_gain = 1.0
            saved_fs = getattr(self.engine, "file_fs", None)
            if saved_fs:
                self.engine.fs = saved_fs
                if self.engine.sofa_data is not None:
                    self.engine._update_hrirs()
                else:
                    self.engine._update_filters()
            if self.engine.audio_data is not None and self.engine.fs:
                self.lbl_sr.setText(f"Stream SR: {self.engine.fs / 1000.0:.1f} kHz")
            if 0 <= self.current_track_index < len(self.library_tracks):
                tr = self.library_tracks[self.current_track_index]
                self.lbl_track_title.setText(tr['title'])
                self.lbl_track_artist.setText(tr['artist'])
                cb = _extract_cover_bytes(tr['path'])
                if cb:
                    pm = QPixmap()
                    pm.loadFromData(cb)
                    self._raw_cover_pixmap = pm.scaled(440, 440, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                    self._last_cover_render_key = None
                    self.update_cover_art_size()
                else:
                    self._set_cover_badge("No Cover", "#666666", 26)
            else:
                self.lbl_track_title.setText("No Track Playing")
                self.lbl_track_artist.setText("Unknown Artist")
            self.btn_export.setEnabled(self.engine.audio_data is not None)
            self.btn_play.setText("▶ Play")
            self.timer.stop()
            self.viz_timer.stop()
            self._set_dev_status("Live Stopped — Press Play or select a track.", None)

    def _muted_text_color(self):
        return muted_text_color(getattr(self, "current_theme", "classic"),
                                getattr(self, "glass_appearance", "dark"))

    def _dev_status_style(self, *, bold=False):
        weight = " font-weight: bold;" if bold else ""
        return (f"color: {self._muted_text_color()}; font-size: 11px;"
                f"{weight} margin-bottom: 4px;")

    def _refresh_muted_text(self):
        muted = self._muted_text_color()
        if (hasattr(self, "lbl_dev_status")
                and getattr(self, "_dev_status_exclusive", None) is None):
            self.lbl_dev_status.setStyleSheet(self._dev_status_style())
        # Keep the idle perf readout in step with the surface; live green/orange
        # results keep their own status color.
        if getattr(self, "_graph_perf_color", None) in ("#8e8e93", "#3c3c43"):
            self._graph_perf_color = muted
            if hasattr(self, "lbl_perf"):
                self.lbl_perf.setStyleSheet(
                    f"color: {muted}; font-size: 11px; font-weight: bold;")

    def _set_dev_status(self, text, exclusive):
        self.lbl_dev_status.setText(text)
        self._dev_status_exclusive = exclusive
        if exclusive is None:
            self.lbl_dev_status.setStyleSheet(self._dev_status_style())
        else:
            color = "#34c759" if exclusive else "#ff9500"
            self.lbl_dev_status.setStyleSheet(f"color: {color}; font-size: 11px; font-weight: bold; margin-bottom: 4px;")

    def change_device(self):
        self.engine.selected_device = self.combo_device.currentData()
        if self.engine.is_playing:
            self.engine.stop(fast=True)
            self.engine.start()
            if self.engine.is_playing:
                self.btn_play.setText("⏸ Pause")
                if not self.timer.isActive():
                    self.timer.start()
                if not self.viz_timer.isActive():
                    self.viz_timer.start()
            self._set_dev_status(self.engine.stream_mode_status, self.engine.stream_is_exclusive)

    def change_fps(self, index):
        self.viz_timer.setInterval(graph_fps_interval(index))
        self._reset_graph_perf()

    def change_smoothing(self, index):
        taus_ms = [0.0, 20.0, 42.0, 70.0]
        self.viz_alpha = taus_ms[index] if 0 <= index < len(taus_ms) else 20.0

    def toggle_dsp_perf(self, checked):
        enabled = bool(checked)
        self.btn_dsp_perf.setText("DSP Time: On" if enabled else "DSP Time: Off")
        self.lbl_dsp_perf.setVisible(enabled)
        if enabled:
            self.engine.dsp_hist_idx = 0
            self.engine.dsp_hist_count = 0
            self.lbl_dsp_perf.setText("measuring...")

    def toggle_float_mode(self, state):
        self.engine.float_mode = bool(state)
        if state:
            self.btn_float_mode.setText("Float (32-bit Raw)")
        else:
            self.btn_float_mode.setText("Hard Clip (Exact)")
        self.engine._sync_rust_params()
        if getattr(self.btn_float_mode, "_popup", None) and self.btn_float_mode._popup.isVisible():
            self.btn_float_mode._scheme.update()

    def toggle_bypass(self, state):
        if not state and self.engine.rust_dsp is not None:
            self.engine.rust_dsp.reset()
        self.engine.dsp_bypass = bool(state)
        # Keep DSP on/off level-matched with the per-track attenuate-only gain.
        self.engine.output_makeup_gain = (
            self.engine.output_gain_bypass if state else self.engine.output_gain_dsp
        )
        self.btn_bypass.setText("DSP Active" if not state else "DSP Bypassed")
        
        if state and self.engine.bit_perfect:
            self.engine.bit_perfect = False
            self.btn_bit_perfect.setChecked(False)
            self.btn_bit_perfect.setText("Bit-Perfect: Off")
        self.engine._sync_rust_params()

    def _step_bit_perfect_ramp(self):
        cur = getattr(self, "_bp_ramp_float", float(self.slider_vol.value()))
        if cur < 99.9:
            nxt_f = min(100.0, cur + getattr(self, "_bp_ramp_step", 0.7))
            self._bp_ramp_float = nxt_f
            nxt = int(round(nxt_f))
            self.slider_vol.blockSignals(True)
            self.slider_vol.setValue(nxt)
            self.slider_vol.blockSignals(False)
            self.engine.volume = nxt_f / 100.0
            self.lbl_vol.setText(f"{nxt} %")
            self.engine._sync_rust_params()
        else:
            self._bp_ramp_timer.stop()
            self.slider_vol.blockSignals(True)
            self.slider_vol.setValue(100)
            self.slider_vol.blockSignals(False)
            self.engine.volume = 1.0
            self.engine.bit_perfect = True
            self.btn_bit_perfect.setText("Bit-Perfect: On")
            self.lbl_vol.setText("100 %")
            self.engine._sync_rust_params()

    def instant_bit_perfect(self):
        turn_on = not self.btn_bit_perfect.isChecked()
        self.btn_bit_perfect.blockSignals(True)
        self.btn_bit_perfect.setChecked(turn_on)
        self.btn_bit_perfect.blockSignals(False)
        self.toggle_bit_perfect(turn_on, instant=True)

    def toggle_bit_perfect(self, state, instant=False):
        self._bp_ramp_timer.stop()
        if state:
            cur_vol = self.slider_vol.value()
            self._pre_bp_vol = cur_vol
            self.engine.auto_trim_gain = 1.0
            self.engine.output_makeup_gain = 1.0
            self.engine.dsp_bypass = True
            self.btn_bypass.setChecked(True)
            self.btn_bypass.setText("DSP Bypassed")
            self.slider_vol.setEnabled(False)
            if instant or cur_vol >= 100:
                self.engine.bit_perfect = True
                self.btn_bit_perfect.setText("Bit-Perfect: On")
                self.slider_vol.blockSignals(True)
                self.slider_vol.setValue(100)
                self.slider_vol.blockSignals(False)
                self.engine.volume = 1.0
                self.lbl_vol.setText("100 %")
            else:
                self.engine.bit_perfect = False
                self._bp_ramp_float = float(cur_vol)
                self._bp_ramp_step = max(0.25, (100.0 - float(cur_vol)) / 80.0)  # 80 * 25ms = exact 2.0s ramp
                self.btn_bit_perfect.setText("Bit-Perfect: Ramp...")
                self._bp_ramp_timer.start()
        else:
            self.engine.bit_perfect = False
            self.engine.output_makeup_gain = (
                self.engine.output_gain_bypass if self.engine.dsp_bypass else self.engine.output_gain_dsp
            )
            self.btn_bit_perfect.setText("Bit-Perfect: Off")
            self.slider_vol.setEnabled(True)
            safe_def = 80 if getattr(self.engine, 'use_mac_tap', False) else 44
            restore_vol = getattr(self, "_pre_bp_vol", safe_def)
            if restore_vol >= 95:
                restore_vol = safe_def
            self.slider_vol.setValue(restore_vol)
        self.engine._sync_rust_params()

    def toggle_highs(self, state):
        self.engine.highs_enabled = bool(state)
        if state:
            self.btn_highs.setText("Highs Fix: On")
        else:
            self.btn_highs.setText("Highs Fix: Off")
        if self.engine.use_mac_tap:
            self.engine.correction_db = None
            self._update_live_tonal_match()
        elif self.engine.audio_data is not None:
            self.engine._calculate_tonal_match()
        self.engine._update_filters()

    def slider_bass_changed(self, value):
        gain_db = value / 10.0
        self.lbl_bass.setText(f"{gain_db:+.1f} dB")
        self.engine.update_bass(gain_db)

    def slider_treble_changed(self, value):
        gain_db = value / 10.0
        self.lbl_treble.setText(f"{gain_db:+.1f} dB")
        self.engine.update_treble(gain_db)

    def slider_az_changed(self, value):
        self.spin_az.blockSignals(True)
        self.spin_az.setValue(value)
        self.spin_az.blockSignals(False)
        self.debounce_timer.start()

    def spin_az_changed(self, value):
        self.slider_az.blockSignals(True)
        self.slider_az.setValue(value)
        self.slider_az.blockSignals(False)
        self.debounce_timer.start()

    def slider_el_changed(self, value):
        self.spin_el.blockSignals(True)
        self.spin_el.setValue(value)
        self.spin_el.blockSignals(False)
        self.debounce_timer.start()

    def spin_el_changed(self, value):
        self.slider_el.blockSignals(True)
        self.slider_el.setValue(value)
        self.slider_el.blockSignals(False)
        self.debounce_timer.start()

    def apply_dsp_params(self):
        az = self.spin_az.value()
        el = self.spin_el.value()
        
        if abs(self.engine.azimuth - az) > 0 or abs(self.engine.elevation - el) > 0:
            self.engine.azimuth = az
            self.engine.elevation = el
            if self.engine.sofa_path:
                self.engine._update_hrirs()

    def _update_live_tonal_match(self):
        if not (self.engine.is_playing and self.engine.use_mac_tap and self.engine.tonal_match_enabled):
            return
        if self.engine.dsp_bypass or self.engine.bit_perfect or self.engine.h_LL_fft_raw is None:
            return
        try:
            n_win = min(self.engine.viz_ring_size, int(self.engine.fs * 0.65))
            head = self.engine.viz_head
            if head >= n_win:
                seg = self.engine.viz_ring_in[head - n_win:head].copy()
            else:
                seg = np.concatenate((self.engine.viz_ring_in[-(n_win - head):], self.engine.viz_ring_in[:head]))
            if float(np.sqrt(np.mean(seg * seg))) < 1e-4:
                return  # Silence/paused stream, keep current curve

            n_fft = min(4096, len(seg))
            f, P_in = _fast_welch(seg, fs=self.engine.fs, nperseg=n_fft)
            f_raw = np.fft.rfftfreq(self.engine.N, 1.0 / self.engine.fs)
            gain_raw = (np.abs(self.engine.h_LL_fft_raw) ** 2) + (np.abs(self.engine.h_RL_fft_raw) ** 2)
            P_out = P_in * np.interp(f, f_raw, gain_raw)

            ratio_db = 10.0 * np.log10((P_in + 1e-12) / (P_out + 1e-12))
            ratio_db = _fast_uniform_filter1d(ratio_db, 15)
            ratio_db = np.clip(ratio_db, -24.0, 12.0)
            ratio_db[f > 4000.0] = np.clip(ratio_db[f > 4000.0], -24.0, 6.0)
            ratio_db[f < 20.0] = 0.0
            ratio_db[f < 120.0] = np.clip(ratio_db[f < 120.0], -24.0, 0.0)

            nyquist = self.engine.fs / 2.0
            fc = min(15500.0 if self.engine.highs_enabled else 12000.0, nyquist * 0.85)
            end_fc = nyquist if self.engine.highs_enabled else min(15000.0, nyquist * 0.92)
            taper = np.ones_like(f)
            idx_fade = (f >= fc) & (f <= end_fc)
            if np.any(idx_fade):
                taper[idx_fade] = (end_fc - f[idx_fade]) / max(1.0, end_fc - fc)
            taper[f > end_fc] = 0.0
            ratio_db *= taper

            if self.engine.correction_db is not None and len(self.engine.correction_db) == len(ratio_db):
                ratio_db = 0.65 * self.engine.correction_db + 0.35 * ratio_db
                if float(np.max(np.abs(ratio_db - self.engine.correction_db))) < 0.25:
                    return

            self.engine.correction_f = f
            self.engine.correction_db = ratio_db

            n_taps = 2049
            f_grid = np.linspace(0, 1.0, n_taps // 2 + 1)
            g_grid = np.interp(f_grid * (self.engine.fs / 2.0), f, ratio_db)
            self.engine.tonal_filter = _fast_firwin2(n_taps, f_grid, 10.0 ** (g_grid / 20.0))
            self.engine._update_filters()
        except Exception:
            pass

    def _reset_graph_perf(self, text="Perf: measuring…"):
        self._graph_perf_start = 0.0
        self._graph_perf_frames = 0
        self._graph_fps_ema = None
        self._graph_perf_text = text
        self._graph_perf_tip = "Start playback to measure real graph FPS."
        self._graph_perf_color = self._muted_text_color()
        if hasattr(self, "lbl_perf"):
            self.lbl_perf.setText(text)
            self.lbl_perf.setStyleSheet(
                f"color: {self._graph_perf_color}; font-size: 11px; font-weight: bold;"
            )
            self.lbl_perf.setToolTip(self._graph_perf_tip)
        dlg = getattr(self, "_settings_dlg", None)
        if dlg is not None:
            dlg.update_graph_perf(self._graph_perf_text, self._graph_perf_tip,
                                  self._graph_perf_color)

    def _set_graph_perf(self, achieved):
        target = graph_fps_target(self.combo_fps.currentIndex())
        status, tip, color = performance_advice(
            target, achieved,
            low_end_mode=bool(self.engine.low_end_mode),
            spectrum_fill=bool(getattr(self, "spectrum_fill_enabled", True)),
            theme=getattr(self, "current_theme", ""),
        )
        text = f"Perf: {achieved:.0f}/{target} FPS · {status}"
        full_tip = f"Measured from real graph callbacks (target {target} FPS). {tip}"
        self._graph_perf_text = text
        self._graph_perf_tip = full_tip
        self._graph_perf_color = color
        if hasattr(self, "lbl_perf"):
            self.lbl_perf.setText(text)
            self.lbl_perf.setStyleSheet(
                f"color: {color}; font-size: 11px; font-weight: bold;"
            )
            self.lbl_perf.setToolTip(full_tip)
        dlg = getattr(self, "_settings_dlg", None)
        if dlg is not None:
            dlg.update_graph_perf(text, full_tip, color)

    def _track_graph_fps(self, now=None):
        if not getattr(self.engine, "is_playing", False):
            return
        if now is None:
            now = time.perf_counter()
        if not getattr(self, "_graph_perf_start", 0.0):
            self._graph_perf_start = now
            self._graph_perf_frames = 0
            return
        self._graph_perf_frames += 1
        elapsed = now - self._graph_perf_start
        if elapsed < _GRAPH_PERF_WINDOW_SEC:
            return
        achieved = self._graph_perf_frames / elapsed
        ema = getattr(self, "_graph_fps_ema", None)
        self._graph_fps_ema = (achieved if ema is None else
                               (1.0 - _GRAPH_PERF_SMOOTHING) * ema +
                               _GRAPH_PERF_SMOOTHING * achieved)
        self._set_graph_perf(self._graph_fps_ema)
        self._graph_perf_start = now
        self._graph_perf_frames = 0

    def _set_peak_readout(self, text, color):
        """Keep peak text from changing the spectrum card's minimum width."""
        fm = self.lbl_peak.fontMetrics()
        elided = fm.elidedText(text, Qt.ElideRight, _PEAK_LABEL_WIDTH - 4)
        self.lbl_peak.setText(elided)
        self.lbl_peak.setToolTip(
            text if elided != text else
            "Post-HRTF peak and active auto-trim attenuation"
        )
        self.lbl_peak.setStyleSheet(
            f"color: {color}; font-weight: bold; font-family: 'Helvetica Neue';"
        )

    def update_graph(self):
        try:
            self._track_graph_fps()
            if not self.engine.is_playing or (self.engine.audio_data is None and self.engine.input_device is None and not self.engine.use_mac_tap):
                return
            if getattr(self.engine, 'latest_stereo_out', None) is not None and hasattr(self, 'stereo_analyzer') and self.stereo_analyzer.isVisible():
                st_buf = self.engine.latest_stereo_out
                _, lf_st, wt_st = self.engine.viz_state
                fr_st = min(1.0, max(0.0, (time.perf_counter() - wt_st) / max(1e-4, lf_st / float(self.engine.fs))))
                end_st = max(512, min(len(st_buf), int(512 + fr_st * (len(st_buf) - 512))))
                self.stereo_analyzer.update_from_stereo(st_buf[max(0, end_st - 1024):end_st])
                
            # Use welch for much smoother, professional-looking graph
            sr_mult = max(1, int(round(float(self.engine.fs) / 48000.0)))
            n_fft = min(4096 * sr_mult, self.engine.viz_ring_size // 2)
            w_seg = max(2048, n_fft // 2)
            b = self.engine.viz_ring_size
            head, last_frames, write_time = self.engine.viz_state
            now = time.perf_counter()
            block_dur = max(1e-4, last_frames / float(self.engine.fs))
            frac = min(1.0, max(0.0, (now - write_time) / block_dur))

            if not hasattr(self, 'chunk_in_buf') or len(self.chunk_in_buf) != n_fft:
                self.chunk_in_buf = np.zeros(n_fft, dtype=np.float32)
                self.chunk_out_buf = np.zeros(n_fft, dtype=np.float32)

            lag = int((1.0 - frac) * last_frames)
            h_audio = (head - lag) % b

            if getattr(self, 'full_scope', None) is not None and self.full_scope.isVisible():
                n_scope = min(1024, b)
                if h_audio >= n_scope:
                    pre_sc = self.engine.viz_ring_float[h_audio-n_scope:h_audio].copy()
                    post_sc = self.engine.viz_ring_out[h_audio-n_scope:h_audio].copy()
                else:
                    wrap_s = n_scope - h_audio
                    pre_sc = np.concatenate((self.engine.viz_ring_float[-wrap_s:], self.engine.viz_ring_float[:h_audio]))
                    post_sc = np.concatenate((self.engine.viz_ring_out[-wrap_s:], self.engine.viz_ring_out[:h_audio]))
                self.full_scope.update_from_samples(pre_sc, post_sc)

            if h_audio >= n_fft:
                np.copyto(self.chunk_in_buf, self.engine.viz_ring_in[h_audio-n_fft:h_audio])
                np.copyto(self.chunk_out_buf, self.engine.viz_ring_out[h_audio-n_fft:h_audio])
            else:
                wrap = n_fft - h_audio
                self.chunk_in_buf[:wrap] = self.engine.viz_ring_in[-wrap:]
                self.chunk_in_buf[wrap:] = self.engine.viz_ring_in[:h_audio]
                self.chunk_out_buf[:wrap] = self.engine.viz_ring_out[-wrap:]
                self.chunk_out_buf[wrap:] = self.engine.viz_ring_out[:h_audio]

            f, P_in = _fast_welch(self.chunk_in_buf, fs=self.engine.fs, nperseg=w_seg)
            _, P_out = _fast_welch(self.chunk_out_buf, fs=self.engine.fs, nperseg=w_seg)
            P_in_db = np.maximum(10 * np.log10(P_in + 1e-12), -110.0)
            P_out_db = np.maximum(10 * np.log10(P_out + 1e-12), -110.0)

            if (
                self.engine.dsp_bypass
                or self.engine.bit_perfect
                or self.engine.h_LL_fft_raw is None
                or self.engine.h_RL_fft_raw is None
            ):
                P_hrir_db = P_in_db.copy()
            else:
                # Compute exact raw HRIR response directly from current Input PSD (100% time-aligned, zero seam jumps)
                if getattr(self, '_cached_raw_hrir_id', None) != id(self.engine.h_LL_fft_raw):
                    self._cached_raw_hrir_id = id(self.engine.h_LL_fft_raw)
                    f_raw = np.fft.rfftfreq(self.engine.N, 1.0 / self.engine.fs)
                    gain_raw = (np.abs(self.engine.h_LL_fft_raw) ** 2) + (np.abs(self.engine.h_RL_fft_raw) ** 2)
                    self._cached_hrir_gain = np.interp(f, f_raw, gain_raw)
                P_hrir_db = np.maximum(10 * np.log10((P_in * self._cached_hrir_gain) + 1e-12), -110.0)

            # Peak-hold display: jump up instantly, then decay smoothly. The
            # raw per-frame peak flickered by several dB and made the label
            # unreadable, so show the held maximum instead.
            peak = float(np.max(np.abs(self.chunk_out_buf)))
            now = time.perf_counter()
            dt = 0.0 if getattr(self, "_peak_hold_t", None) is None else max(
                0.0, min(0.5, now - self._peak_hold_t))
            self._peak_hold_t = now
            decay = 10.0 ** (-6.0 * dt / 20.0)
            hold = max(peak, getattr(self, "_peak_hold", 0.0) * decay)
            if hold < 0.002:
                hold = 0.0
            self._peak_hold = hold
            peak_db = 20 * np.log10(hold + 1e-12)

            trim = getattr(self.engine, "auto_trim_gain", 1.0)
            emergency = (trim < 0.999 and hold > 0.0
                         and not self.engine.float_mode
                         and not self.engine.bit_perfect)
            if peak_db > 0.0:
                if self.engine.float_mode:
                    if getattr(self.engine, "output_is_float", True):
                        self._set_peak_readout(
                            f"Peak: +{peak_db:.1f} dB (32f)", "#34c759"
                        )
                    else:
                        self._set_peak_readout(
                            f"Peak: +{peak_db:.1f} dB (DAC CLIP)", "#ff3b30"
                        )
                else:
                    self._set_peak_readout(
                        f"Peak: +{peak_db:.1f} dB (CLIP!)", "#ff3b30"
                    )
            elif emergency:
                self._set_peak_readout(
                    f"Peak: {peak_db:.1f} dB (LIM {20 * np.log10(max(trim, 1e-9)):+.1f})",
                    "#ff9500",
                )
            else:
                self._set_peak_readout(f"Peak: {peak_db:.1f} dB", "#34c759")

            if getattr(self, 'smoothed_in', None) is None:
                self.smoothed_in = P_in_db
                self.smoothed_hrir = P_hrir_db
                self.smoothed_out = P_out_db
            else:
                dt_ms = max(1.0, float(self.viz_timer.interval()))
                tau_ms = self.viz_alpha
                if tau_ms <= 0.0:
                    self.smoothed_in = P_in_db
                    self.smoothed_hrir = P_hrir_db
                    self.smoothed_out = P_out_db
                else:
                    alpha = float(np.exp(-dt_ms / tau_ms))
                    self.smoothed_in = alpha * self.smoothed_in + (1.0 - alpha) * P_in_db
                    self.smoothed_hrir = alpha * self.smoothed_hrir + (1.0 - alpha) * P_hrir_db
                    self.smoothed_out = alpha * self.smoothed_out + (1.0 - alpha) * P_out_db

            self.plot_widget.setXRange(np.log10(20), np.log10(max(20000.0, float(self.engine.fs) * 0.5)), padding=0)
            # Slice [1:-1] and anchor at 20 Hz so the curve always touches the left axis border
            f_vis = f[1:-1]
            if len(f_vis) > 0 and f_vis[0] > 20.0:
                f_vis = np.insert(f_vis, 0, 20.0)
                in_vis = np.insert(self.smoothed_in[1:-1], 0, self.smoothed_in[1])
                hrir_vis = np.insert(self.smoothed_hrir[1:-1], 0, self.smoothed_hrir[1])
                out_vis = np.insert(self.smoothed_out[1:-1], 0, self.smoothed_out[1])
            else:
                in_vis = self.smoothed_in[1:-1]
                hrir_vis = self.smoothed_hrir[1:-1]
                out_vis = self.smoothed_out[1:-1]
            bypassed = bool(self.engine.dsp_bypass or self.engine.bit_perfect)
            self.curve_in.setData(f_vis, in_vis)
            self.curve_hrir.setData([], []) if bypassed else self.curve_hrir.setData(f_vis, hrir_vis)
            self.curve_out.setData(f_vis, out_vis)
            
            if self.engine.correction_f is not None:
                corr_db = self.engine.correction_db
                if self.engine.highs_enabled and getattr(self.engine, '_hf_eq_f', None) is not None:
                    corr_db = corr_db + np.interp(self.engine.correction_f, self.engine._hf_eq_f, self.engine._hf_eq_db)
                self.curve_corr.setData(self.engine.correction_f, corr_db)
        except Exception:
            pass

    def toggle_play(self):
        pending_path = getattr(self, "_pending_load_path", None)
        if pending_path and self.engine.audio_data is None and not self.engine.use_mac_tap:
            self._pending_load_path = None
            self._auto_play_after_load = True
            self._scrobble_sent = False
            self._scrobble_elapsed_sec = 0.0
            self._scrobble_last_tick = time.perf_counter()
            self._scrobble_started_ts = int(time.time())
            self._trigger_scrobble("now_playing")
            self.load_audio_file(pending_path)
            return
        if self.engine.is_playing:
            self._scrobble_last_tick = None
            self.engine.stop()
            self.btn_play.setText("▶ Play")
            self.timer.stop()
            self.viz_timer.stop()
            self._reset_graph_perf("Perf: idle")
            self.smoothed_in = None
            self.lbl_dev_status.setText("Paused — Select your DAC directly instead of System Default for native sample-rate switching.")
            self.lbl_dev_status.setStyleSheet(self._dev_status_style())
        else:
            self._scrobble_last_tick = time.perf_counter()
            self.engine.start()
            self.btn_play.setText("⏸ Pause")
            self.timer.start()
            self.viz_timer.start()
            self._reset_graph_perf()
            self._set_dev_status(self.engine.stream_mode_status, self.engine.stream_is_exclusive)

    def seek_audio(self, value):
        if self.engine.audio_data is not None:
            total_frames = len(self.engine.audio_data)
            target_frame = int((value / 1000.0) * total_frames)
            self.engine.seek(target_frame)
            self.smoothed_in = None
            self.lbl_time_current.setText(self.format_time(target_frame / self.engine.fs))

    def update_ui_seekbar(self):
        try:
            if self.engine.audio_data is not None and self.engine.is_playing:
                self.slider_seek.blockSignals(True)
                progress = (self.engine.current_frame / len(self.engine.audio_data)) * 1000
                self.slider_seek.setValue(int(progress))
                self.slider_seek.blockSignals(False)

                current_sec = self.engine.current_frame / self.engine.fs
                self.lbl_time_current.setText(self.format_time(current_sec))
                now_t = time.perf_counter()
                last_t = getattr(self, "_scrobble_last_tick", None)
                if last_t is not None and not getattr(self, "is_seeking", False):
                    self._scrobble_elapsed_sec = getattr(self, "_scrobble_elapsed_sec", 0.0) + min(0.5, max(0.0, now_t - last_t))
                self._scrobble_last_tick = now_t
                listened_sec = getattr(self, "_scrobble_elapsed_sec", 0.0)

                dur_sec = len(self.engine.audio_data) / float(self.engine.fs)
                scfg = getattr(self, "scrobble_cfg", {})
                min_track_s = float(scfg.get("min_track_sec", 30))
                pct_thresh = float(scfg.get("scrobble_pct", 50)) / 100.0
                max_time_s = float(scfg.get("max_time_sec", 180))
                target_sec = min(max_time_s, dur_sec * pct_thresh)
                eligible = dur_sec >= min_track_s and target_sec > 0.0
                if getattr(self, "_settings_dlg", None) and self._settings_dlg.isVisible():
                    if getattr(self, "_scrobble_sent", False):
                        self._settings_dlg.scrob_progress.setValue(100)
                    elif eligible:
                        pct = min(99, max(0, int(round((listened_sec / target_sec) * 100.0))))
                        self._settings_dlg.scrob_progress.setValue(pct)
                        rem = max(0, int(round(target_sec - listened_sec)))
                        if scfg.get("lfm_enabled") and scfg.get("lfm_sk"):
                            self._settings_dlg.lbl_scrob_status.setText(f"Scrobbling in {rem}s ({pct}%)...")
                    else:
                        self._settings_dlg.scrob_progress.setValue(0)
                        if scfg.get("lfm_enabled") and scfg.get("lfm_sk"):
                            self._settings_dlg.lbl_scrob_status.setText(f"Track shorter than {int(min_track_s)}s — skipped")
                if not getattr(self, '_scrobble_sent', False) and eligible and listened_sec >= target_sec:
                    self._scrobble_sent = True
                    if getattr(self, "_settings_dlg", None):
                        self._settings_dlg.scrob_progress.setValue(100)
                    self._trigger_scrobble('scrobble')
                if self.btn_dsp_perf.isChecked() and self.engine.dsp_hist_count > 0:
                    budget_ms = (self.engine.block_size / self.engine.fs) * 1000.0
                    samples = self.engine.dsp_hist[:self.engine.dsp_hist_count]
                    med_ms = float(np.median(samples))
                    p99_ms = float(np.percentile(samples, 99))
                    self.lbl_dsp_perf.setText(
                        f"{self.engine.last_dsp_ms:.2f} | med {med_ms:.2f} | p99 {p99_ms:.2f} / {budget_ms:.1f} ms"
                    )
        except Exception:
            pass

    def format_time(self, seconds):
        m, s = divmod(int(seconds), 60)
        return f"{m:02d}:{s:02d}"

    def on_playback_stopped(self):
        self.btn_play.setText("▶ Play")
        self.timer.stop()
        self.viz_timer.stop()
        self._reset_graph_perf("Perf: idle")
        self.smoothed_in = None
        self._set_dev_status("Stopped — Select your DAC directly instead of System Default for native sample-rate switching.", None)

    def _sync_main_content_height(self):
        """Keep stock proportions; only add scrollable height for DSP panel."""
        scroll = getattr(self, "main_scroll", None)
        content = getattr(self, "main_content", None)
        if scroll is None or content is None:
            return
        vh = scroll.viewport().height()
        if vh < 200:  # not laid out yet; retry after the first show/resize
            QTimer.singleShot(0, self._sync_main_content_height)
            return
        # At the stock size the library keeps its original 760px proportion.
        # When the window is maximized or fullscreen, grow it by the same extra
        # height so it does not stay short while the right column fills the
        # screen.
        left = getattr(self, "left_card", None)
        if left is not None:
            # During a zoom/fullscreen transition keep the library at its
            # stock height. Growing it mid-animation raises the effective
            # minimum size and Qt/AppKit clamps the shrink part way.
            if getattr(self, "_is_resizing", False):
                target_h = _LIBRARY_BASE_HEIGHT
            else:
                target_h = _LIBRARY_BASE_HEIGHT + max(0, vh - _DEFAULT_WINDOW_HEIGHT)
            if left.height() != target_h:
                left.setFixedHeight(target_h)
        extra = 0
        panel = getattr(self, "dsp_panel", None)
        if panel is not None and panel.isVisible():
            extra = panel.sizeHint().height() + 8
        content.setMaximumHeight(vh + extra)

    def _reset_library_height_for_shrink(self):
        """Drop the grown library before a window shrink.

        ``_sync_main_content_height()`` grows the library with the viewport.
        Keeping that larger fixed height while the window shrinks raises the
        effective minimum size, so Qt/AppKit can only shrink part way and the
        spectrum card stays too tall. Reset to the stock height first; the
        following resizeEvent() grows it back to the correct size.
        """
        left = getattr(self, "left_card", None)
        if left is not None and left.height() > _LIBRARY_BASE_HEIGHT:
            left.setFixedHeight(_LIBRARY_BASE_HEIGHT)

    def _scroll_main_to_bottom(self):
        """Show the newly opened bottom controls without shrinking the UI."""
        scroll = getattr(self, "main_scroll", None)
        if scroll is None:
            return
        bar = scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def toggle_stereo_scope(self, checked):
        visible = bool(checked)
        self.stereo_analyzer.setVisible(visible)
        self.btn_stereo_scope.setText("Stereo: On" if visible else "Stereo: Off")
        self._sync_main_content_height()
        if visible:
            QTimer.singleShot(0, self._scroll_main_to_bottom)
        if hasattr(self, "save_session_state"):
            self.save_session_state()

    def toggle_full_scope(self, checked):
        visible = bool(checked)
        self.full_scope.setVisible(visible)
        self.btn_full_scope.setText("Scope: On" if visible else "Scope: Off")
        if hasattr(self, "save_session_state"):
            self.save_session_state()

    def toggle_dsp_panel(self, checked):
        visible = bool(checked)
        self.dsp_panel.setVisible(visible)
        self.btn_toggle_dsp_panel.setText("DSP Controls ▲" if visible else "DSP Controls ▼")
        if hasattr(self, "lava_overlay") and self.centralWidget():
            self.lava_overlay.setGeometry(self.centralWidget().rect())
            self.lava_overlay.lower()
        self._sync_main_content_height()
        if hasattr(self, "lbl_cover"):
            self.update_cover_art_size()
        if visible:
            # Let the layout settle once, then re-pin to the bottom after the
            # cover repaint in case the content height changed again.
            QTimer.singleShot(0, self._scroll_main_to_bottom)
            QTimer.singleShot(80, self._scroll_main_to_bottom)
        if hasattr(self, 'save_session_state'):
            self.save_session_state()

    def toggle_tonal_match(self, state):
        self.engine.tonal_match_enabled = bool(state)
        self.engine._sync_rust_params()
        if self.engine.audio_data is not None:
            self.engine._update_filters()

    def update_volume(self, val):
        new_v = val / 100.0
        # Fixed per-track output gain stays constant; volume is pre-DSP input gain.
        # Emergency clamp state can be cleared on user volume change.
        self.engine.auto_trim_gain = 1.0
        self.engine.volume = new_v
        self.lbl_vol.setText(f"{val} %")
        self.engine._sync_rust_params()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if not urls:
            return

        valid_exts = ('.flac', '.wav', '.mp3', '.m4a', '.ogg', '.opus')
        dropped_files = []
        dropped_folder = None
        dropped_sofa = None

        for url in urls:
            path = url.toLocalFile()
            if not path or not os.path.exists(path):
                continue
            if os.path.isdir(path):
                dropped_folder = path
            elif path.lower().endswith('.sofa'):
                dropped_sofa = path
            elif path.lower().endswith(valid_exts):
                dropped_files.append(path)

        if dropped_sofa:
            self.lbl_sofa_file.setText(os.path.basename(dropped_sofa))
            self.engine.load_sofa(dropped_sofa)

        if dropped_folder:
            self.btn_scan.setEnabled(False)
            self.lbl_lib_info.setText("Scanning...")
            self.scanner_thread = ScannerThread(dropped_folder)
            self.scanner_thread.finished_scanning.connect(self.on_dropped_folder_scanned)
            self.scanner_thread.start()
            event.acceptProposedAction()
            return

        if dropped_files:
            self.load_dropped_tracks(dropped_files)
            event.acceptProposedAction()

    def on_dropped_folder_scanned(self, tracks):
        self.on_scan_finished(tracks, auto_play_if_empty=True)

    def load_dropped_tracks(self, file_paths):
        tracks = []
        for path in sorted(file_paths):
            file = os.path.basename(path)
            title = file
            artist = "Unknown Artist"
            album = "Unknown Album"
            try:
                mutagen, FLAC, ID3, MP3, MP4 = _get_mutagen()
                audio = mutagen.File(path)
                if audio:
                    if isinstance(audio, FLAC):
                        title = audio.get('title', [file])[0]
                        artist = audio.get('artist', ["Unknown Artist"])[0]
                        album = audio.get('album', ["Unknown Album"])[0]
                    elif isinstance(audio, (MP3, MP4)) and audio.tags:
                        if isinstance(audio.tags, ID3):
                            title = str(audio.tags.get('TIT2', file))
                            artist = str(audio.tags.get('TPE1', "Unknown Artist"))
                            album = str(audio.tags.get('TALB', "Unknown Album"))
                        else:
                            title = audio.tags.get('\xa9nam', [file])[0]
                            artist = audio.tags.get('\xa9ART', ["Unknown Artist"])[0]
                            album = audio.tags.get('\xa9alb', ["Unknown Album"])[0]
            except Exception:
                pass

            tracks.append({
                'path': path,
                'title': title,
                'artist': artist,
                'album': album,
            })

        self.on_scan_finished(tracks, auto_play_if_empty=True)
        
    def on_repair_finished(self):
        self._refresh_playlist_labels()
        if hasattr(self, "combo_group") and self.combo_group.currentIndex() != 0:
            self.apply_sort()
        self.save_session_state()

    def _state_file_path(self):
        state_dir = os.path.join(os.path.expanduser("~"), ".hrtf_audio_player")
        os.makedirs(state_dir, exist_ok=True)
        return os.path.join(state_dir, "session.json")

    def _on_list_item_clicked(self, item):
        if item is None:
            return
        d = item.data(Qt.UserRole)
        if isinstance(d, dict) and not d.get("_is_header") and d.get("path"):
            self._last_user_track_path = d["path"]

    def _current_focus_path(self):
        """The track the user last picked/selected, for post-search focus."""
        item = self.list_widget.currentItem() if hasattr(self, "list_widget") else None
        if item is not None:
            d = item.data(Qt.UserRole)
            if isinstance(d, dict) and not d.get("_is_header") and d.get("path"):
                return d["path"]
        path = getattr(self, "_last_user_track_path", None)
        if path:
            return path
        if 0 <= self.current_track_index < len(self.library_tracks):
            return self.library_tracks[self.current_track_index].get("path")
        return None

    def _focus_list_item(self, path, center=True):
        if not path:
            return False
        for r in range(self.list_widget.count()):
            it = self.list_widget.item(r)
            d = it.data(Qt.UserRole) or {}
            if isinstance(d, dict) and not d.get("_is_header") and d.get("path") == path:
                self.list_widget.setCurrentItem(it)
                self.list_widget.scrollToItem(
                    it,
                    QAbstractItemView.PositionAtCenter if center
                    else QAbstractItemView.EnsureVisible)
                return True
        return False

    def _go_to_album(self, track):
        """Reveal this track inside its full album group."""
        if not isinstance(track, dict):
            return
        path = track.get("path")
        album = (track.get("album") or "").strip()
        if not path or not album:
            return
        self._last_user_track_path = path
        if self.combo_group.currentIndex() not in (3, 4):
            self.combo_group.blockSignals(True)
            self.combo_group.setCurrentIndex(4)
            self.combo_group.blockSignals(False)
        if hasattr(self, "search_input") and self.search_input.text():
            self.search_input.blockSignals(True)
            self.search_input.clear()
            self.search_input.blockSignals(False)
        self._search_filter = ""
        self._focus_after_sort = path
        self.apply_sort()

    def filter_playlist(self, text):
        query = text.strip().casefold()
        if query == getattr(self, "_search_filter", ""):
            return
        focus = None
        if not query and getattr(self, "_search_filter", ""):
            # Closing the search should land on the track the user picked,
            # not jump back to the top of the library. Only fall back to the
            # start when nothing has been chosen.
            focus = self._current_focus_path()
        self._search_filter = query
        self._rebuild_playlist_widget(focus)
        if query:
            self.list_widget.setDragDropMode(QListWidget.NoDragDrop)
            shown = sum(
                1 for r in range(self.list_widget.count())
                if not (self.list_widget.item(r).data(Qt.UserRole) or {}).get("_is_header"))
            self.lbl_lib_info.setText(
                f"Showing {shown} of {len(self.library_tracks)} tracks")
        else:
            group_idx = self.combo_group.currentIndex() if hasattr(self, "combo_group") else 0
            self.list_widget.setDragDropMode(
                QListWidget.NoDragDrop if group_idx in (3, 4)
                else QListWidget.InternalMove)
            self.lbl_lib_info.setText(
                f"{len(self.library_tracks)} tracks in playlist"
                if self.library_tracks else "Library empty")

    def _folder_primary_artists(self, tracks):
        """Resolve one canonical artist per album folder.

        Albums with per-track feature artists ("Artist/ AURORA",
        "Artist/ Lil Uzi Vert") would otherwise split into several header
        groups. Prefer an artist name that every other variant starts with,
        then the most common name. Keying by folder keeps unrelated albums
        that happen to share a title separate.
        """
        counts = {}
        for t in tracks:
            path = t.get("path") or ""
            if not path:
                continue
            folder = os.path.dirname(os.path.abspath(path))
            name = (t.get("albumartist") or t.get("artist")
                    or "Unknown Artist").strip()
            per = counts.setdefault(folder, {})
            per[name] = per.get(name, 0) + 1
        primary = {}
        for alb, per in counts.items():
            names = list(per)
            chosen = None
            for a in names:
                al = a.casefold()
                if all(o == a or o.casefold().startswith(al) for o in names):
                    chosen = a
                    break
            if chosen is None:
                best = max(per.values())
                candidates = [a for a, n in per.items() if n == best]
                chosen = min(candidates, key=lambda x: (len(x), x.casefold()))
            primary[alb] = chosen
        return primary

    def _ranked_search_results(self, query):
        """Rank matches so name/word starts come before mid-word substrings."""
        q = query.strip().casefold()
        if not q:
            return list(self.library_tracks)

        def word_start(value):
            return re.search(
                r"(?:^|[^0-9a-z])" + re.escape(q), value) is not None

        scored = []
        for idx, t in enumerate(self.library_tracks):
            title = (t.get("title") or "").casefold()
            artist = (t.get("artist") or "").casefold()
            album = (t.get("album") or "").casefold()
            aa = (t.get("albumartist") or "").casefold()
            if (aa and aa.startswith(q)) or artist.startswith(q):
                bucket = 0
            elif album.startswith(q):
                bucket = 1
            elif title.startswith(q):
                bucket = 2
            elif (aa and word_start(aa)) or word_start(artist):
                bucket = 3
            elif word_start(album):
                bucket = 4
            elif word_start(title):
                bucket = 5
            elif q in artist or (aa and q in aa):
                bucket = 6
            elif q in album:
                bucket = 7
            elif q in title:
                bucket = 8
            else:
                continue
            key = (bucket, artist, album,
                   int(t.get("disc_no", 1) or 1),
                   int(t.get("track_no", 0) or 0), title, idx)
            scored.append((key, t))
        scored.sort(key=lambda pair: pair[0])
        return [t for _, t in scored]

    def apply_sort(self, *args):
        if not self.library_tracks:
            return

        current_path = None
        if 0 <= self.current_track_index < len(self.library_tracks):
            current_path = self.library_tracks[self.current_track_index]['path']

        group_idx = self.combo_group.currentIndex()
        reverse = self.btn_sort_dir.isChecked()
        self.btn_sort_dir.setText("Z-A" if reverse else "A-Z")
        
        # Disable the A-Z button in Custom mode since custom is manually sorted
        self.btn_sort_dir.setEnabled(group_idx != 0)
        if group_idx in (3, 4) or getattr(self, "_search_filter", ""):
            self.list_widget.setDragDropMode(QListWidget.NoDragDrop)
        else:
            self.list_widget.setDragDropMode(QListWidget.InternalMove)

        primary = (self._folder_primary_artists(self.library_tracks)
                   if group_idx in (3, 4) else {})

        def alb_artist(t):
            folder = os.path.dirname(os.path.abspath(t.get('path') or ''))
            return primary.get(folder, t.get('artist') or '')

        if group_idx == 0:
            self.library_tracks = list(self.custom_tracks)
        elif group_idx == 1:
            self.library_tracks.sort(key=lambda t: t.get('title', '').lower(), reverse=reverse)
        elif group_idx == 2:
            self.library_tracks.sort(key=lambda t: (t.get('artist', '').lower(), t.get('title', '').lower()), reverse=reverse)
        elif group_idx == 3:
            self.library_tracks.sort(key=lambda t: (t.get('album', '').lower(), int(t.get('disc_no', 1)), int(t.get('track_no', 0)), t.get('title', '').lower()), reverse=reverse)
        elif group_idx == 4:
            # Group by canonical album artist, not per-track feature artists,
            # so collaborations stay inside their album.
            self.library_tracks.sort(key=lambda t: (alb_artist(t).lower(), t.get('album', '').lower(), int(t.get('disc_no', 1)), int(t.get('track_no', 0)), t.get('title', '').lower()), reverse=reverse)

        focus = getattr(self, "_focus_after_sort", None)
        self._focus_after_sort = None
        self._refresh_playlist_labels()
        self._rebuild_playlist_widget(focus or current_path)
        self.save_session_state()

    def _on_mini_cover_ready(self, path, qimg):
        mem = getattr(self, "_visible_covers", None)
        if mem is None:
            mem = {}
            self._visible_covers = mem
        pm = QPixmap.fromImage(qimg) if (qimg is not None and not qimg.isNull()) else None
        while len(mem) > 512:
            mem.pop(next(iter(mem)))
        mem[path] = pm
        pending = getattr(self, "_mini_cover_pending", None)
        if pending is not None:
            pending.discard(path)
        futures = getattr(self, "_mini_cover_futures", None)
        if futures is not None:
            futures.pop(path, None)
        if hasattr(self, "list_widget") and not getattr(self, "_cover_repaint_queued", False):
            self._cover_repaint_queued = True
            QTimer.singleShot(12, self._flush_cover_repaint)

    def _flush_cover_repaint(self):
        self._cover_repaint_queued = False
        if hasattr(self, "list_widget"):
            self.list_widget.viewport().update()

    def _flush_queued_covers(self):
        q = getattr(self, "_mini_cover_queue", None)
        if not q:
            return
        pending = getattr(self, "_mini_cover_pending", None)
        if pending is None:
            pending = set()
            self._mini_cover_pending = pending

        # Prioritize strictly what is currently visible in the viewport right now
        visible_paths = []
        if hasattr(self, "list_widget"):
            vp = self.list_widget.viewport().rect()
            top_idx = self.list_widget.indexAt(vp.topLeft())
            bot_idx = self.list_widget.indexAt(vp.bottomLeft())
            r0 = max(0, top_idx.row() if top_idx.isValid() else 0)
            r1 = min(self.list_widget.count() - 1, (bot_idx.row() if bot_idx.isValid() else r0 + 25) + 4)
            for r in range(r0, r1 + 1):
                it = self.list_widget.item(r)
                if it is None or it.isHidden():
                    continue
                d = it.data(Qt.UserRole)
                if isinstance(d, dict):
                    if d.get("_is_header"):
                        p = d.get("sample_path")
                    else:
                        p = self._mini_cover_path_for_track(d.get("path"))
                    if p and p not in visible_paths:
                        visible_paths.append(p)

        batch = visible_paths if visible_paths else list(q)[-14:]
        q.clear()

        # Rows that scrolled out of view no longer need their work. Cancel the
        # queued ones immediately so visible rows are not stuck behind them.
        futures = getattr(self, "_mini_cover_futures", None)
        if futures is None:
            futures = {}
            self._mini_cover_futures = futures
        desired = set(batch)
        for p, future in list(futures.items()):
            if p not in desired and not future.done() and future.cancel():
                futures.pop(p, None)
                pending.discard(p)

        def _decode_job(p, sig):
            img = None
            try:
                img = _mini_thumb_for_path(p)
            except Exception:
                img = None
            sig.loaded.emit(p, img)

        for p in batch:
            if p not in pending and p not in getattr(self, "_visible_covers", {}):
                pending.add(p)
                future = self._mini_cover_pool.submit(_decode_job, p, self._mini_cover_sig)
                futures[p] = future

    def _get_mini_cover_async(self, path):
        if not path:
            return None
        mem = getattr(self, "_visible_covers", None)
        if mem is None:
            mem = {}
            self._visible_covers = mem
        if path in mem:
            return mem[path]
        pending = getattr(self, "_mini_cover_pending", None)
        if pending is not None and path in pending:
            return None
        # Mutagen is imported inside the worker on first decode; doing it here
        # would block the UI thread for the first scroll.
        if not hasattr(self, "_mini_cover_sig"):
            class _CovBridge(QObject):
                loaded = Signal(str, object)
            self._mini_cover_sig = _CovBridge(self)
            self._mini_cover_sig.loaded.connect(self._on_mini_cover_ready)
            from concurrent.futures import ThreadPoolExecutor
            # Four small decoders keep visible rows filling at an even pace;
            # tag/folder reads are cached and cancellation drops stale rows.
            self._mini_cover_pool = ThreadPoolExecutor(max_workers=6)
            self._mini_cover_futures = {}
            self._mini_cover_queue = []
            self._mini_cover_debounce = QTimer(self)
            self._mini_cover_debounce.setSingleShot(True)
            self._mini_cover_debounce.setInterval(24)
            self._mini_cover_debounce.timeout.connect(self._flush_queued_covers)
        q = self._mini_cover_queue
        if path not in q:
            q.append(path)
            if len(q) > 36:
                del q[:len(q) - 36]
        # Do not restart the timer on every paint: a repainting viewport used
        # to starve the flush indefinitely, leaving every thumbnail grey until
        # the user stopped scrolling. Fire once per interval instead.
        if not self._mini_cover_debounce.isActive():
            self._mini_cover_debounce.start()
        return None

    def _mini_cover_path_for_track(self, path):
        """Map a track to the album's representative cover source.

        Tracks in one album folder share artwork; loading it once keeps the
        list background and the album header identical and halves the work.
        """
        if not path:
            return path
        sources = getattr(self, "_folder_cover_source", None)
        if not sources:
            return path
        try:
            folder = os.path.dirname(os.path.abspath(path))
        except Exception:
            return path
        return sources.get(folder, path)

    def _mini_cover_status(self, path):
        """'ready' | 'missing' | 'pending' | 'unknown' for a cover path."""
        if not path:
            return "unknown"
        mem = getattr(self, "_visible_covers", None)
        if mem is not None and path in mem:
            return "ready" if mem[path] is not None else "missing"
        pending = getattr(self, "_mini_cover_pending", None)
        if pending is not None and path in pending:
            return "pending"
        futures = getattr(self, "_mini_cover_futures", None)
        if futures is not None and path in futures:
            return "pending"
        return "unknown"

    def _get_mini_cover(self, path):
        if not path:
            return None
        cache = getattr(self, "_mini_cover_cache", None)
        if cache is None:
            cache = {}
            self._mini_cover_cache = cache
        folder_key = os.path.dirname(os.path.abspath(path))
        if folder_key in cache:
            return cache[folder_key]
        raw = _extract_cover_bytes(path)
        pm = None
        if raw:
            img = _decode_mini_thumb(raw)
            if img is not None and not img.isNull():
                pm = QPixmap.fromImage(img)
        if len(cache) > 250:
            cache.clear()
        cache[folder_key] = pm
        return pm

    @staticmethod
    def _featured_suffix(track, primary):
        """Return ' (feat. X & Y)' for guest artists not already in the title.

        Works from the track artist field relative to the album's canonical
        artist, so collaborations are visible even when the title is plain.
        """
        if not primary:
            return ""
        title = track.get("title") or ""
        # If the title already declares its guests, trust it and avoid a
        # second "(feat. ...)" block.
        if re.search(r"\b(?:feat\.?|ft\.?)\b", title, re.IGNORECASE):
            return ""
        artist = (track.get("artist") or "").strip()
        if not artist:
            return ""
        primary_cf = primary.strip().casefold()
        artist_cf = artist.casefold()
        if artist_cf == primary_cf:
            return ""
        idx = artist_cf.find(primary_cf)
        # Only treat "<primary> / <guest>" or "<primary> feat. <guest>" as a
        # feature. Albums by a different artist (compilations) are not guests.
        if idx != 0:
            return ""
        rest = artist[len(primary):].strip(" /,;&-")
        if not rest:
            return ""
        parts = [p.strip(" /,;&-") for p in re.split(
            r"\s*(?:/|;|,|&|\bfeat\.?\b|\bft\.?\b|\bwith\b)\s*",
            rest, flags=re.IGNORECASE)]
        title_cf = title.casefold()
        featured = []
        for p in parts:
            if not p:
                continue
            if p.casefold() in title_cf:
                continue
            if p.casefold() not in [f.casefold() for f in featured]:
                featured.append(p)
        if not featured:
            return ""
        if len(featured) == 1:
            names = featured[0]
        elif len(featured) == 2:
            names = f"{featured[0]} & {featured[1]}"
        else:
            names = ", ".join(featured[:-1]) + f" & {featured[-1]}"
        return f" (feat. {names})"

    def _format_track_label(self, track, include_artist=None,
                            primary_artist=None):
        group_idx = self.combo_group.currentIndex() if hasattr(self, "combo_group") else 0
        if include_artist is None:
            query = getattr(self, "_search_filter", "")
            include_artist = bool(query) or group_idx not in (3, 4)
        t_no = int(track.get('track_no', 0) or 0)
        title = track.get('title', '')
        artist = track.get('artist', 'Unknown Artist')
        if group_idx in (3, 4):
            num_col = f"{t_no:02d}   " if t_no > 0 else "—    "
            if include_artist:
                return f"{num_col}{title} - {artist}"
            # Header already carries the artist; surface only guests.
            feat = self._featured_suffix(track, primary_artist)
            return f"{num_col}{title}{feat}"
        if group_idx == 2:
            return f"{artist} - {title}"
        return f"{title} - {artist}"

    def _refresh_playlist_labels(self):
        primary = None
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            track = item.data(Qt.UserRole)
            if not isinstance(track, dict):
                continue
            if track.get("_is_header"):
                primary = track.get("artist")
                continue
            item.setText(self._format_track_label(track, primary_artist=primary))

    def _rebuild_playlist_widget(self, current_path=None):
        self.list_widget.setUpdatesEnabled(False)
        self.list_widget.blockSignals(True)
        if hasattr(self, '_visible_covers'):
            self._visible_covers.clear()
        self.list_widget.clear()

        playing_path = None
        if 0 <= self.current_track_index < len(self.library_tracks):
            playing_path = self.library_tracks[self.current_track_index].get('path')

        group_idx = self.combo_group.currentIndex() if hasattr(self, "combo_group") else 0
        query = getattr(self, "_search_filter", "")
        tracks = self._ranked_search_results(query) if query else self.library_tracks
        # Search results are deliberately flat: ranking is the point, and
        # album headers would only interrupt it.
        use_headers = group_idx in (3, 4) and not query
        primary = self._folder_primary_artists(tracks) if use_headers else {}

        def album_artist(t):
            folder = os.path.dirname(os.path.abspath(t.get('path') or ''))
            return primary.get(folder, t.get('artist') or 'Unknown Artist')

        def group_key(t):
            alb = t.get('album', 'Unknown Album')
            if group_idx == 4:
                return (album_artist(t), alb)
            return ("", alb)

        album_counts = {}
        if use_headers:
            for t in tracks:
                k = group_key(t)
                album_counts[k] = album_counts.get(k, 0) + 1
            # Coalesce each album group even if the underlying library order
            # interleaves it with other artists; headers must be unique.
            order = []
            grouped = {}
            for t in tracks:
                k = group_key(t)
                if k not in grouped:
                    grouped[k] = []
                    order.append(k)
                grouped[k].append(t)
            tracks = [t for k in order for t in grouped[k]]

        last_key = None
        self._folder_cover_source = {}
        focus_item = None
        for track in tracks:
            if use_headers:
                cur_key = group_key(track)
                if cur_key != last_key:
                    last_key = cur_key
                    hdr = QListWidgetItem("")
                    hdr.setFlags(Qt.NoItemFlags)
                    hdr.setData(Qt.UserRole, {
                        "_is_header": True,
                        "artist": album_artist(track),
                        "album": track.get('album', 'Unknown Album'),
                        "count": album_counts.get(cur_key, 1),
                        "sample_path": track.get('path', ''),
                    })
                    self.list_widget.addItem(hdr)
            tp = track.get('path', '')
            if tp:
                try:
                    folder = os.path.dirname(os.path.abspath(tp))
                    self._folder_cover_source.setdefault(folder, tp)
                except Exception:
                    pass
            item = QListWidgetItem(
                self._format_track_label(
                    track,
                    include_artist=not use_headers,
                    primary_artist=album_artist(track) if use_headers else None))
            item.setData(Qt.UserRole, track)
            self.list_widget.addItem(item)
            if current_path and tp == current_path:
                focus_item = item

        self.list_widget.blockSignals(False)
        self.list_widget.setUpdatesEnabled(True)

        target_path = current_path or playing_path
        if target_path:
            self.current_track_index = next(
                (i for i, t in enumerate(self.library_tracks)
                 if t.get('path') == target_path), -1)
        else:
            self.current_track_index = -1

        if focus_item is not None:
            self.list_widget.setCurrentItem(focus_item)
            header_item = None
            for r in range(self.list_widget.row(focus_item) - 1, -1, -1):
                d = self.list_widget.item(r).data(Qt.UserRole) or {}
                if d.get("_is_header"):
                    header_item = self.list_widget.item(r)
                    break
            if header_item is not None:
                # Show the album header at the top, then keep the chosen
                # track visible below it.
                self.list_widget.scrollToItem(
                    header_item, QAbstractItemView.PositionAtTop)
                self.list_widget.scrollToItem(
                    focus_item, QAbstractItemView.EnsureVisible)
            else:
                self.list_widget.scrollToItem(
                    focus_item, QAbstractItemView.PositionAtCenter)
        elif not query and not target_path:
            self.list_widget.scrollToTop()

    def on_playlist_reordered(self, *args):
        current_path = None
        if 0 <= self.current_track_index < len(self.library_tracks):
            current_path = self.library_tracks[self.current_track_index]['path']

        new_tracks = []
        for i in range(self.list_widget.count()):
            track = self.list_widget.item(i).data(Qt.UserRole)
            if track:
                new_tracks.append(track)
        self.library_tracks = new_tracks
        self.custom_tracks = list(new_tracks)

        if current_path:
            for i, t in enumerate(self.library_tracks):
                if t['path'] == current_path:
                    self.current_track_index = i
                    break
        if hasattr(self, "combo_group") and self.combo_group.currentIndex() != 0:
            self.combo_group.blockSignals(True)
            self.combo_group.setCurrentIndex(0)
            self.combo_group.blockSignals(False)
            self._refresh_playlist_labels()
        self.save_session_state()

    def open_single_file(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "Open Audio File(s)", "", "Audio Files (*.flac *.wav *.mp3 *.m4a *.ogg *.opus)"
        )
        if files:
            self.load_dropped_tracks(files)

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.KeyPress, QEvent.ShortcutOverride):
            fw = QApplication.focusWidget()
            if isinstance(fw, (QLineEdit, QSpinBox)):
                return False
            key = event.key()
            handled = (Qt.Key_Space, Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down, Qt.Key_M, Qt.Key_B)
            if key in handled:
                if event.type() == QEvent.ShortcutOverride:
                    event.accept()
                    return True
                if key == Qt.Key_Space and self.btn_play.isEnabled():
                    self.toggle_play()
                elif key == Qt.Key_Left and self.engine.audio_data is not None:
                    self.engine.seek(self.engine.current_frame - int(5 * self.engine.fs))
                    self.smoothed_in = None
                elif key == Qt.Key_Right and self.engine.audio_data is not None:
                    self.engine.seek(self.engine.current_frame + int(5 * self.engine.fs))
                    self.smoothed_in = None
                elif key == Qt.Key_Up:
                    self.slider_vol.setValue(min(100, self.slider_vol.value() + 5))
                elif key == Qt.Key_Down:
                    self.slider_vol.setValue(max(0, self.slider_vol.value() - 5))
                elif key == Qt.Key_M:
                    if self.slider_vol.value() > 0:
                        self._pre_mute_vol = self.slider_vol.value()
                        self.slider_vol.setValue(0)
                    else:
                        self.slider_vol.setValue(getattr(self, "_pre_mute_vol", 44))
                elif key == Qt.Key_B:
                    self.btn_bypass.toggle()
                    self.toggle_bypass(self.btn_bypass.isChecked())
                return True
            ch = event.text().strip().lower()
            no_cmd = not (event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier | Qt.AltModifier))
            if len(ch) == 1 and ch.isalnum() and no_cmd:
                if event.type() == QEvent.ShortcutOverride:
                    event.accept()
                    return True
                matches = [
                    r for r in range(self.list_widget.count())
                    if not self.list_widget.item(r).isHidden()
                    and self.list_widget.item(r).text().lstrip().lower().startswith(ch)
                ]
                if matches:
                    cur = self.list_widget.currentRow()
                    if cur in matches:
                        nxt = matches[(matches.index(cur) + 1) % len(matches)]
                    else:
                        nxt = matches[0]
                    self.list_widget.setCurrentRow(nxt)
                    self.list_widget.scrollToItem(self.list_widget.item(nxt))
                return True
        return False

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self.list_widget.hasFocus():
            self.remove_selected_tracks()
            event.accept()
            return
        super().keyPressEvent(event)

    def _show_track_properties(self, track):
        path = track.get("path", "")
        dlg = QDialog(self)
        dlg.setWindowTitle("Track Properties")
        dlg.setAttribute(Qt.WA_TranslucentBackground, windows_transparency_enabled())
        dlg.setAttribute(Qt.WA_NoSystemBackground, True)
        dlg.setAttribute(Qt.WA_ContentsMarginsRespectsSafeArea, False)
        dlg.setMinimumSize(500, 580)

        outer = QVBoxLayout(dlg)
        outer.setContentsMargins(0, 0, 0, 0)
        root = QFrame(dlg)
        outer.addWidget(root)
        lay = QVBoxLayout(root)
        lay.setContentsMargins(18, 40 if sys.platform == "darwin" else 18, 18, 18)
        lay.setSpacing(12)

        card = make_glass_card()
        card_v = QVBoxLayout(card)
        card_v.setContentsMargins(16, 14, 16, 14)
        card_v.setSpacing(12)

        raw_cov = _extract_cover_bytes(path)
        full_pm = QPixmap()
        has_cov = bool(raw_cov and full_pm.loadFromData(raw_cov) and not full_pm.isNull())
        if has_cov:
            from PySide6.QtGui import QPainterPath
            cov_row = QHBoxLayout()
            cov_btn = QPushButton()
            cov_btn.setCursor(Qt.PointingHandCursor)
            cov_btn.setFixedSize(136, 136)
            cov_btn.setToolTip(f"Click to view full resolution ({full_pm.width()} × {full_pm.height()} px)")
            cov_btn.setStyleSheet("padding: 0px; border: 1px solid rgba(255,255,255,45); border-radius: 12px; background: transparent;")
            thumb = QPixmap(136, 136)
            thumb.fill(Qt.transparent)
            pt = QPainter(thumb)
            pt.setRenderHint(QPainter.Antialiasing, True)
            cp = QPainterPath()
            cp.addRoundedRect(0, 0, 136, 136, 11, 11)
            pt.setClipPath(cp)
            pt.drawPixmap(0, 0, full_pm.scaled(136, 136, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation))
            pt.end()
            cov_btn.setIcon(QIcon(thumb))
            cov_btn.setIconSize(QSize(136, 136))

            def _open_full_cover(_=False, pm=full_pm):
                class _CoverInspectDialog(QDialog):
                    def __init__(self, pix, parent=None):
                        super().__init__(parent)
                        self._pix = pix
                        self._inspect = False
                        self._held_fs = False
                        self._norm_geom = None
                        self._cursor_norm = QPointF(0.5, 0.5)
                        self.setWindowTitle(f"Cover Art — {pix.width()} × {pix.height()} px (Click: Full Window • Hold Left-Click: Loupe)")
                        self.setMouseTracking(True)
                        scr = (parent.window().screen() or QApplication.primaryScreen()).availableGeometry()
                        max_w, max_h = int(scr.width() * 0.78), int(scr.height() * 0.78)
                        base = pix if (pix.width() <= max_w and pix.height() <= max_h) else pix.scaled(max_w, max_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                        self.resize(base.width() + 24, base.height() + 24)
                        self.setCursor(Qt.CrossCursor)

                    def _target_rect(self):
                        r = self.rect().adjusted(0, 0, 0, 0) if self._held_fs else self.rect().adjusted(12, 12, -12, -12)
                        pw, ph = max(1, self._pix.width()), max(1, self._pix.height())
                        scale = min(r.width() / pw, r.height() / ph)
                        if not self._held_fs:
                            scale = min(1.0, scale)
                        dw, dh = int(round(pw * scale)), int(round(ph * scale))
                        dx = r.left() + (r.width() - dw) // 2
                        dy = r.top() + (r.height() - dh) // 2
                        from PySide6.QtCore import QRect
                        return QRect(dx, dy, dw, dh)

                    def _toggle_fs(self):
                        if not self._held_fs:
                            self._norm_geom = self.geometry()
                            self._norm_flags = self.windowFlags()
                            self._held_fs = True
                            scr = (self.screen() or QApplication.primaryScreen()).availableGeometry()
                            self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
                            self.setGeometry(scr)
                        else:
                            self._held_fs = False
                            self.setWindowFlags(getattr(self, "_norm_flags", Qt.Dialog))
                            if self._norm_geom is not None:
                                self.setGeometry(self._norm_geom)
                        self.show()
                        self.raise_()
                        self.activateWindow()
                        self.update()

                    def _enable_loupe(self):
                        if getattr(self, "_btn_down", False):
                            self._did_hold = True
                            self._inspect = True
                            self.setCursor(Qt.BlankCursor)
                            self.update()

                    def keyPressEvent(self, ev):
                        if ev.key() == Qt.Key_Escape:
                            if self._held_fs:
                                self._toggle_fs()
                            else:
                                self.close()
                            ev.accept()
                            return
                        super().keyPressEvent(ev)

                    def mousePressEvent(self, ev):
                        if ev.button() == Qt.LeftButton:
                            self._btn_down = True
                            self._did_hold = False
                            if not hasattr(self, "_loupe_hold_timer"):
                                self._loupe_hold_timer = QTimer(self)
                                self._loupe_hold_timer.setSingleShot(True)
                                self._loupe_hold_timer.setInterval(180)
                                self._loupe_hold_timer.timeout.connect(self._enable_loupe)
                            self._loupe_hold_timer.start()
                            ev.accept()

                    def mouseDoubleClickEvent(self, ev):
                        self.mousePressEvent(ev)

                    def mouseReleaseEvent(self, ev):
                        if ev.button() == Qt.LeftButton:
                            self._btn_down = False
                            if hasattr(self, "_loupe_hold_timer"):
                                self._loupe_hold_timer.stop()
                            if self._inspect or getattr(self, "_did_hold", False):
                                self._inspect = False
                                self.setCursor(Qt.CrossCursor)
                                self.update()
                            else:
                                self._toggle_fs()
                            ev.accept()

                    def mouseMoveEvent(self, ev):
                        tr = self._target_rect()
                        if tr.width() > 0 and tr.height() > 0:
                            nx = max(0.0, min(1.0, (ev.position().x() - tr.left()) / float(tr.width())))
                            ny = max(0.0, min(1.0, (ev.position().y() - tr.top()) / float(tr.height())))
                            self._cursor_norm = QPointF(nx, ny)
                            if self._inspect:
                                self.update()

                    def paintEvent(self, ev):
                        from PySide6.QtGui import QPen
                        p = QPainter(self)
                        p.setRenderHint(QPainter.Antialiasing, True)
                        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
                        p.fillRect(self.rect(), QColor(8, 10, 14, 250))
                        tr = self._target_rect()
                        p.drawPixmap(tr, self._pix)
                        if self._inspect and tr.width() > 20:
                            from PySide6.QtCore import QRect
                            from PySide6.QtGui import QPainterPath
                            zoom = 2.5
                            lw = max(160, int(self.width() * 0.72))
                            lh = max(160, int(self.height() * 0.72))
                            cx = tr.left() + self._cursor_norm.x() * tr.width()
                            cy = tr.top() + self._cursor_norm.y() * tr.height()
                            dst_x = max(0, min(self.width() - lw, int(round(cx - lw * 0.5))))
                            dst_y = max(0, min(self.height() - lh, int(round(cy - lh * 0.5))))
                            dst_rect = QRect(dst_x, dst_y, lw, lh)
                            src_w = (lw / zoom) * (self._pix.width() / float(tr.width()))
                            src_h = (lh / zoom) * (self._pix.height() / float(tr.height()))
                            sx = max(0.0, min(self._pix.width() - src_w, self._cursor_norm.x() * self._pix.width() - src_w * 0.5))
                            sy = max(0.0, min(self._pix.height() - src_h, self._cursor_norm.y() * self._pix.height() - src_h * 0.5))
                            clip = QPainterPath()
                            clip.addRoundedRect(dst_rect, 12, 12)
                            p.setClipPath(clip)
                            p.drawPixmap(dst_rect, self._pix, QRect(int(sx), int(sy), max(1, int(src_w)), max(1, int(src_h))))
                            p.setClipping(False)
                            p.setPen(QPen(QColor(255, 255, 255, 215), 2.0))
                            p.drawRoundedRect(dst_rect, 12, 12)
                        p.end()

                viewer = _CoverInspectDialog(pm, dlg)
                if getattr(self, "_cover_viewer", None) is not None:
                    try:
                        self._cover_viewer.close()
                    except Exception:
                        pass
                self._cover_viewer = viewer
                viewer.setAttribute(Qt.WA_DeleteOnClose, True)
                viewer.destroyed.connect(lambda: setattr(self, "_cover_viewer", None))
                viewer.show()
                viewer.raise_()
                viewer.activateWindow()

            cov_btn.clicked.connect(_open_full_cover)
            cov_info = QVBoxLayout()
            lbl_dim = QLabel(f"Cover Art: {full_pm.width()} × {full_pm.height()} px")
            lbl_dim.setStyleSheet("font-weight: bold; font-size: 12px;")
            lbl_hint = QLabel("Click cover to inspect full resolution")
            lbl_hint.setStyleSheet(f"font-size: 11px; color: {self._muted_text_color()};")
            cov_info.addStretch()
            cov_info.addWidget(lbl_dim)
            cov_info.addWidget(lbl_hint)
            cov_info.addStretch()
            cov_row.addWidget(cov_btn)
            cov_row.addSpacing(12)
            cov_row.addLayout(cov_info, 1)
            card_v.addLayout(cov_row)

        g = QGridLayout()
        card_v.addLayout(g)
        g.setHorizontalSpacing(14)
        g.setVerticalSpacing(8)
        g.setColumnStretch(1, 1)

        codec_str, sr_str, bits_str, br_str, dur_str, size_str = "-", "-", "-", "-", "-", "-"
        if os.path.exists(path):
            sz = os.path.getsize(path)
            size_str = f"{sz / (1024 * 1024):.2f} MB ({sz:,} bytes)"
            try:
                cmd = [get_binary_path("ffprobe"), "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", path]
                res = subprocess.run(cmd, capture_output=True, text=True, **SUBPROCESS_FLAGS)
                info = json.loads(res.stdout)
                st = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), {})
                fmt = info.get("format", {})
                codec_str = f"{st.get('codec_long_name') or st.get('codec_name', '-')} ({st.get('channels', 2)} ch)"
                sr_val = int(st.get("sample_rate") or 0)
                if sr_val:
                    sr_str = f"{sr_val / 1000.0:g} kHz ({sr_val} Hz)"
                bps = int(st.get("bits_per_raw_sample") or st.get("bits_per_sample") or 0)
                bits_str = f"{bps}-bit" if bps > 0 else "32-bit float / lossy"
                br = int(st.get("bit_rate") or fmt.get("bit_rate") or 0)
                if br > 0:
                    br_str = f"{br // 1000} kbps"
                dur = float(fmt.get("duration") or st.get("duration") or 0.0)
                if dur > 0:
                    dur_str = self.format_time(dur)
            except Exception:
                pass

        t_no = int(track.get("track_no", 0) or 0)
        d_no = int(track.get("disc_no", 1) or 1)
        rows = [
            ("Title:", track.get("title", "-")),
            ("Artist:", track.get("artist", "-")),
            ("Album:", track.get("album", "-")),
            ("Track / Disc:", f"#{t_no:02d} (Disc {d_no})" if t_no > 0 else f"Disc {d_no}"),
            ("Duration:", dur_str),
            ("Codec:", codec_str),
            ("Sample Rate:", sr_str),
            ("Bit Depth:", bits_str),
            ("Bitrate:", br_str),
            ("File Size:", size_str),
            ("Location:", path),
        ]
        for r_idx, (k, v) in enumerate(rows):
            kl = QLabel(k)
            kl.setStyleSheet(f"font-weight: bold; color: {self._muted_text_color()};")
            vl = QLabel(str(v))
            vl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            vl.setWordWrap(True)
            g.addWidget(kl, r_idx, 0, Qt.AlignTop)
            g.addWidget(vl, r_idx, 1)

        lay.addWidget(card)
        btn_row = QHBoxLayout()
        btn_rev = QPushButton("Show in Finder" if sys.platform == "darwin" else "Show in Folder")
        btn_rev.clicked.connect(lambda: self._reveal_in_folder(path))
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(dlg.accept)
        btn_row.addWidget(btn_rev)
        btn_row.addStretch()
        btn_row.addWidget(btn_close)
        lay.addLayout(btn_row)

        dlg.setStyleSheet(self.styleSheet())
        dlg.mw = self  # let configure_macos_glass see Low-End CPU mode
        if is_glass_theme(self.current_theme) and glass:
            glass.apply_glass_to_window(dlg)
            configure_macos_glass(dlg, self.current_theme, True,
                                  getattr(self, "glass_clarity", 45) / 100.0,
                                  material=getattr(self, "glass_material", None))
        apply_windows_glass(dlg, is_glass_theme(self.current_theme), self.current_theme == "light")
        apply_seamless_titlebar(dlg)
        if getattr(self, "_props_dlg", None) is not None:
            try:
                self._props_dlg.close()
            except Exception:
                pass
        self._props_dlg = dlg
        dlg.setAttribute(Qt.WA_DeleteOnClose, True)
        dlg.destroyed.connect(lambda: setattr(self, "_props_dlg", None))
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _reveal_in_folder(self, path):
        if not path or not os.path.exists(path):
            QMessageBox.warning(self, "File Not Found", f"Audio file no longer exists on disk:\n{path}")
            return
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path])
        elif sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(os.path.abspath(path))])

    def _show_playlist_context_menu(self, pos):
        item = self.list_widget.itemAt(pos)
        if item is None:
            return
        track = item.data(Qt.UserRole)
        if not isinstance(track, dict) or track.get("_is_header"):
            return
        if not item.isSelected():
            self.list_widget.setCurrentItem(item)
        if track.get("path"):
            self._last_user_track_path = track["path"]

        from PySide6.QtWidgets import QMenu
        menu = QMenu(self)
        menu.setAttribute(Qt.WA_TranslucentBackground, True)
        theme = getattr(self, "current_theme", "classic")
        is_light = is_light_surface(theme, getattr(self, "glass_appearance", "dark"))
        is_glass = is_glass_theme(theme)
        accent = getattr(self, "current_accent", "#0a84ff")
        if is_light:
            bg, fg, brd = "rgba(255, 255, 255, 238)", "#1c1c1e", "rgba(0, 0, 0, 28)"
            sep = "rgba(0, 0, 0, 22)"
        elif is_glass:
            bg, fg, brd = "rgba(24, 28, 38, 225)", "#f5f7fa", "rgba(255, 255, 255, 42)"
            sep = "rgba(255, 255, 255, 28)"
        else:
            bg, fg, brd = "rgba(28, 30, 36, 245)", "#eef2f8", "rgba(255, 255, 255, 24)"
            sep = "rgba(255, 255, 255, 20)"
        menu.setStyleSheet(f"""
            QMenu {{
                background-color: {bg};
                color: {fg};
                border: 1px solid {brd};
                border-radius: 12px;
                padding: 6px;
                font-size: 13px;
            }}
            QMenu::item {{
                padding: 7px 18px 7px 14px;
                border-radius: 8px;
                margin: 1px 0px;
            }}
            QMenu::item:selected {{
                background-color: {accent};
                color: #ffffff;
            }}
            QMenu::separator {{
                height: 1px;
                background: {sep};
                margin: 5px 10px;
            }}
        """)
        act_play = menu.addAction("Play Track")
        act_album = menu.addAction("Go to Album")
        act_album.setEnabled(bool((track.get("album") or "").strip()))
        reveal_lbl = "Show in Finder" if sys.platform == "darwin" else ("Show in Explorer" if sys.platform == "win32" else "Show in Folder")
        act_reveal = menu.addAction(reveal_lbl)
        act_props = menu.addAction("Properties...")
        menu.addSeparator()
        act_remove = menu.addAction("Remove from Playlist")

        chosen = menu.exec(self.list_widget.viewport().mapToGlobal(pos))
        if chosen == act_play:
            self.play_selected_item(item)
        elif chosen == act_album:
            self._go_to_album(track)
        elif chosen == act_reveal:
            self._reveal_in_folder(track.get("path", ""))
        elif chosen == act_props:
            self._show_track_properties(track)
        elif chosen == act_remove:
            self.remove_selected_tracks()

    def remove_selected_tracks(self):
        selected_items = list(self.list_widget.selectedItems())
        if not selected_items:
            return

        playing_path = None
        if 0 <= self.current_track_index < len(self.library_tracks):
            playing_path = self.library_tracks[self.current_track_index].get('path')

        removed_paths = set()
        playing_removed = False
        for item in selected_items:
            d = item.data(Qt.UserRole) or {}
            p = d.get('path')
            if not p:
                continue
            removed_paths.add(p)
            if p == playing_path:
                playing_removed = True
        if not removed_paths:
            return

        self.library_tracks = [
            t for t in self.library_tracks if t.get('path') not in removed_paths]
        self.custom_tracks = [
            t for t in self.custom_tracks if t.get('path') not in removed_paths]
        if getattr(self, "_last_user_track_path", None) in removed_paths:
            self._last_user_track_path = None

        if playing_removed:
            self.engine.stop()
            self.current_track_index = -1
            self.lbl_track_title.setText("No Track Playing")
            self.lbl_track_artist.setText("Unknown Artist")
            self._raw_cover_pixmap = None
            self.lbl_cover.clear()
            if hasattr(self, "glass_lens"):
                self.glass_lens.set_source(None)
            self.slider_seek.setValue(0)
            self.lbl_time_current.setText("00:00")
            self.lbl_time_total.setText("00:00")
            focus = None
        else:
            focus = playing_path or getattr(self, "_last_user_track_path", None)
            self.current_track_index = next(
                (i for i, t in enumerate(self.library_tracks)
                 if t.get('path') == playing_path), -1)

        self._rebuild_playlist_widget(focus)
        if getattr(self, "_search_filter", ""):
            shown = sum(
                1 for r in range(self.list_widget.count())
                if not (self.list_widget.item(r).data(Qt.UserRole) or {}).get("_is_header"))
            self.lbl_lib_info.setText(
                f"Showing {shown} of {len(self.library_tracks)} tracks")
        else:
            self.lbl_lib_info.setText(
                f"{len(self.library_tracks)} tracks"
                if self.library_tracks else "Library empty")
        self.save_session_state()

    def save_session_state(self):
        try:
            pos_sec = getattr(self, "_pending_resume_sec", 0.0)
            if self.engine.audio_data is not None and self.engine.fs:
                pos_sec = self.engine.current_frame / float(self.engine.fs)

            state = {
                "tracks": self.library_tracks,
                "custom_tracks": self.custom_tracks,
                "group_mode": self.combo_group.currentIndex() if hasattr(self, "combo_group") else 0,
                "sort_dir": self.btn_sort_dir.isChecked() if hasattr(self, "btn_sort_dir") else False,
                "current_index": self.current_track_index,
                "current_path": self.library_tracks[self.current_track_index]["path"] if 0 <= self.current_track_index < len(self.library_tracks) else "",
                "position_sec": pos_sec,
                "volume": getattr(self, "_pre_bp_vol", getattr(self, "_pre_live_vol", int(round(self.engine.volume * 100)))) if (self.engine.bit_perfect or self._bp_ramp_timer.isActive() or self.engine.use_mac_tap) else int(round(self.engine.volume * 100)),
                "shuffle": self.shuffle_enabled,
                "stereo_scope_open": self.btn_stereo_scope.isChecked() if hasattr(self, "btn_stereo_scope") else False,
                "full_scope_open": self.btn_full_scope.isChecked() if hasattr(self, "btn_full_scope") else False,
                "theme": getattr(self, "current_theme", "liquid_glass"),
                "ambient_opacity": getattr(self, "ambient_opacity", 0.30),
                "theme_glow": getattr(self, "theme_glow", {"classic": 0.20, "light": 0.30, "liquid_glass": 1.00, "macos27_glass": 1.00}),
                "glass_material": getattr(self, "glass_material", "automatic"),
                "glass_appearance": getattr(self, "glass_appearance", "dark"),
                "glass_overrides": getattr(self, "glass_overrides", {}),
                "glass_clarity": getattr(self, "glass_clarity", 45),
                "glass_rim": getattr(self, "glass_rim", DEFAULT_GLASS_RIM),
                "low_end_mode": self.engine.low_end_mode,
                "spectrum_fill": getattr(self, "spectrum_fill_enabled", True),
                "dynamic_ambient": getattr(self, "dynamic_ambient", True),
                "scrobble_cfg": getattr(self, "scrobble_cfg", {}),
                "sofa_path": self.engine.sofa_path if (self.engine.sofa_path and os.path.exists(self.engine.sofa_path) and os.path.abspath(self.engine.sofa_path) != os.path.abspath(get_resource_path("default.sofa"))) else "",
            }
            state_path = self._state_file_path()
            # Atomic replace prevents a startup read (or another REXA process)
            # from seeing a half-written JSON file and losing saved tuning.
            tmp = tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=os.path.dirname(state_path),
                prefix=".session-", suffix=".tmp", delete=False
            )
            try:
                with tmp:
                    json.dump(state, tmp, indent=2)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                os.replace(tmp.name, state_path)
            except Exception:
                try:
                    os.unlink(tmp.name)
                except OSError:
                    pass
                raise
        except Exception as e:
            print(f"Failed to save session: {e}")

    def load_session_state(self):
        state_path = self._state_file_path()
        if not os.path.exists(state_path):
            return
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                state = json.load(f)

            vol = state.get("volume")
            if isinstance(vol, int) and 0 <= vol <= 100:
                self.slider_vol.setValue(vol)

            shuf = bool(state.get("shuffle", False))
            self.btn_shuffle.setChecked(shuf)
            self.toggle_shuffle(shuf)

            if isinstance(state.get("scrobble_cfg"), dict):
                self.scrobble_cfg.update(state["scrobble_cfg"])
            self.toggle_spectrum_fill(bool(state.get("spectrum_fill", True)))
            self.toggle_dynamic_ambient(bool(state.get("dynamic_ambient", True)))
            low = bool(state.get("low_end_mode", False))
            self.engine.low_end_mode = low
            if hasattr(self, "btn_cpu_mode"):
                self.btn_cpu_mode.blockSignals(True)
                self.btn_cpu_mode.setChecked(low)
                if hasattr(self, "btn_cpu_mode"): self.btn_cpu_mode.setText("CPU: Low-End" if low else "CPU: Full Quality")
                self.btn_cpu_mode.blockSignals(False)
                if low:
                    self.combo_fps.setCurrentIndex(0)
            theme = state.get("theme", "liquid_glass")
            saved_glow = state.get("theme_glow")
            if isinstance(saved_glow, dict):
                self.theme_glow.update({k: float(v) for k, v in saved_glow.items() if k in self.theme_glow})
            self.ambient_opacity = self.theme_glow.get(theme, float(state.get("ambient_opacity", 1.0 if is_glass_theme(theme) else 0.30)))
            legacy_clarity = int(state.get("glass_clarity", 45))
            self.glass_clarity = legacy_clarity
            # Legacy sessions had a material modifier; fold it into the two
            # stages so the UI only ever exposes Dark and Light.
            appearance = state.get("glass_appearance")
            if appearance not in GLASS_STAGES:
                legacy_material = canonical_glass_material(state.get("glass_material", "automatic"))
                if legacy_material == "clear":
                    appearance = "light"
                elif legacy_material == "dark":
                    appearance = "dark"
                else:
                    appearance = "dark" if legacy_clarity >= 70 else "light"
            self.glass_appearance = appearance
            self.glass_material = GLASS_STAGE_MATERIAL[appearance]
            self.glass_overrides = {}
            saved_overrides = state.get("glass_overrides")
            if isinstance(saved_overrides, dict):
                for key, value in saved_overrides.items():
                    k = str(key).strip().lower()
                    if k in GLASS_STAGES:
                        stage = k
                    else:
                        legacy_key = canonical_glass_material(k)
                        stage = ("dark" if legacy_key == "dark"
                                 else "light" if legacy_key == "clear"
                                 else "dark" if legacy_clarity >= 70 else "light")
                    if not stage:
                        continue
                    per = normalize_glass_overrides(value, stage)
                    if per:
                        self.glass_overrides[stage] = per
            self.glass_rim = int(state.get("glass_rim", DEFAULT_GLASS_RIM))
            if hasattr(self, "slider_glass_clarity"):
                self.slider_glass_clarity.blockSignals(True); self.slider_glass_clarity.setValue(self.glass_clarity); self.slider_glass_clarity.blockSignals(False)
                self.slider_glass_rim.blockSignals(True); self.slider_glass_rim.setValue(self.glass_rim); self.slider_glass_rim.blockSignals(False)
            if hasattr(self, "slider_glow"):
                self.slider_glow.blockSignals(True)
                self.slider_glow.setValue(int(self.ambient_opacity * 100))
                self.slider_glow.blockSignals(False)
            if theme in THEME_ORDER and self.current_theme != theme:
                self.current_theme = THEME_ORDER[(THEME_ORDER.index(theme) - 1) % len(THEME_ORDER)]
                self.toggle_theme()
            self._reapply_native_glass()
            # Native glass is one half of the panel; QSS scrim is the other.
            # Rebuild it here too, because toggle_theme() only runs when the
            # saved theme differs from the startup default.
            self._apply_theme_style()
            # DSP controls always start closed so the default proportions and
            # hidden scrollbar are predictable, regardless of older sessions.
            self.btn_toggle_dsp_panel.setChecked(False)
            self.toggle_dsp_panel(False)
            stereo_open = bool(state.get("stereo_scope_open", False))
            if hasattr(self, "btn_stereo_scope"):
                self.btn_stereo_scope.setChecked(stereo_open)
                self.toggle_stereo_scope(stereo_open)
            full_scope_open = bool(state.get("full_scope_open", False))
            if hasattr(self, "btn_full_scope"):
                self.btn_full_scope.setChecked(full_scope_open)
                self.toggle_full_scope(full_scope_open)

            sofa = state.get("sofa_path", "")
            if sofa and os.path.exists(sofa) and sofa != self.engine.sofa_path:
                self.lbl_sofa_file.setText(os.path.basename(sofa))
                self.engine.load_sofa(sofa)

            saved_tracks = [t for t in state.get("tracks", []) if t.get("path")]
            if not saved_tracks:
                return

            saved_custom = [t for t in state.get("custom_tracks", []) if t.get("path")]
            group_mode = state.get("group_mode", 4)
            sort_dir = state.get("sort_dir", False)
            if hasattr(self, "combo_group") and isinstance(group_mode, int) and 0 <= group_mode < self.combo_group.count():
                self.combo_group.blockSignals(True)
                self.combo_group.setCurrentIndex(group_mode)
                self.combo_group.blockSignals(False)
            if hasattr(self, "btn_sort_dir"):
                self.btn_sort_dir.blockSignals(True)
                self.btn_sort_dir.setChecked(sort_dir)
                self.btn_sort_dir.setText("Z-A" if sort_dir else "A-Z")
                self.btn_sort_dir.setEnabled(group_mode != 0)
                self.btn_sort_dir.blockSignals(False)

            self.on_scan_finished(saved_tracks)
            if saved_custom:
                self.custom_tracks = saved_custom
                
            # Only repair a small batch on startup to keep the app fast
            needs_repair = [t for t in self.library_tracks if 'album' not in t or 'track_no' not in t]
            if needs_repair:
                self.repair_thread = MetadataRepairThread(needs_repair)
                self.repair_thread.finished_repair.connect(self.on_repair_finished)
                self.repair_thread.start()
            saved_cur_path = state.get("current_path", "")
            idx = state.get("current_index", -1)
            if saved_cur_path:
                found_idx = next((i for i, t in enumerate(self.library_tracks) if t.get("path") == saved_cur_path), -1)
                if found_idx != -1:
                    idx = found_idx
            pos_sec = float(state.get("position_sec", 0.0))

            if 0 <= idx < len(self.library_tracks):
                track = self.library_tracks[idx]
                item = next((self.list_widget.item(r) for r in range(self.list_widget.count()) if (self.list_widget.item(r).data(Qt.UserRole) or {}).get("path") == track["path"]), None)
                if item is not None:
                    self.list_widget.setCurrentItem(item)
                    self.list_widget.scrollToItem(item, QAbstractItemView.PositionAtCenter)
                self.current_track_index = idx
                self.lbl_track_title.setText(track['title'])
                self.lbl_track_artist.setText(track['artist'])

                cover_bytes = _extract_cover_bytes(track['path'])
                if cover_bytes:
                    pixmap = QPixmap()
                    pixmap.loadFromData(cover_bytes)
                    self._raw_cover_pixmap = pixmap.scaled(440, 440, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                    self._last_cover_render_key = None
                    self.update_cover_art_size()

                self._current_meta = dict(track)
                self._pending_load_path = track['path']
                self._pending_resume_sec = pos_sec
                self.lbl_time_current.setText(self.format_time(pos_sec))
        except Exception as e:
            print(f"Failed to load session: {e}")

    def _set_cover_badge(self, text, color_hex="#666666", font_px=28):
        from PySide6.QtGui import QPainter, QColor, QFont
        pm = QPixmap(440, 440)
        pm.fill(QColor("#111111"))
        painter = QPainter(pm)
        painter.setPen(QColor(color_hex))
        painter.setFont(QFont("Helvetica Neue", font_px, QFont.Bold))
        painter.drawText(pm.rect(), Qt.AlignCenter, text)
        painter.end()
        self._raw_cover_pixmap = pm
        self._last_cover_render_key = None
        self.update_cover_art_size()

    def minimumSizeHint(self):
        return QSize(_DEFAULT_WINDOW_WIDTH, 820)

    def update_cover_art_size(self):
        # Cover and top controls keep the stock 820px-window proportion; the
        # taller default window adds its extra height only to the spectrum.
        h = min(self.height(), 820)
        w = self.width()
        # DSP controls live in the scroll area now; opening them must not
        # shrink the cover, so size only from the viewport height.
        free_for_cover = (h - 555) * 0.72
        size = max(108, min(280, int(free_for_cover)))
        stepped_size = size

        if hasattr(self, "stereo_analyzer"):
            sa_w = max(205, min(295, int(w * 0.185)))
            self.stereo_analyzer.setFixedWidth(sa_w)

        self.lbl_cover.setMinimumSize(100, 100)
        self.lbl_cover.setFixedSize(stepped_size, stepped_size)

        raw = getattr(self, "_raw_cover_pixmap", None)
        render_key = (id(raw), stepped_size)
        if getattr(self, "_last_cover_render_key", None) != render_key:
            self._last_cover_render_key = render_key
            r, g, b = sample_ambient_rgb(raw)
            if hasattr(self, "lava_overlay"):
                self.lava_overlay.set_palette(sample_ambient_palette(raw))
            
            # Background, accent, and lava all switch to the new cover together.
            # The old fade left the previous hue visible while the other colors
            # had already changed, which read as a wrong-track background.
            previous_color = self._current_ambient_color
            target_color = QColor(r, g, b)
            self.current_accent, self.current_accent_end = self._get_accent_color(r, g, b)
            self._current_ambient_color = target_color
            self._apply_theme_style(target_color)
            # Glass 2.0's native tint is not driven by QSS. Only re-push native
            # glass when the cover color actually changed; this branch also runs
            # on resize (stepped_size in the render key), and rebuilding panel
            # views there left stale panel-shaped glass at the window borders.
            if target_color != previous_color and is_glass_theme(self.current_theme):
                self._reapply_native_glass()

            if raw is not None and not raw.isNull():
                self.lbl_cover.setPixmap(
                    raw.scaled(stepped_size, stepped_size, Qt.KeepAspectRatioByExpanding, Qt.FastTransformation if getattr(self, '_is_resizing', False) else Qt.SmoothTransformation)
                )

        if hasattr(self, "glass_lens"):
            self.glass_lens.sync_geometry()
            self.glass_lens.set_source(self.lbl_cover.pixmap())
            self.glass_lens.sync_active()

        scale = max(1.0, min(1.5, h / 820.0))
        title_px = int(round(18 * scale))
        if getattr(self, "_last_title_px", None) == title_px:
            return
        self._last_title_px = title_px

        artist_px = int(round(13 * scale))
        if hasattr(self, "lbl_track_title"):
            f = self.lbl_track_title.font()
            f.setPixelSize(title_px)
            f.setBold(True)
            self.lbl_track_title.setFont(f)
        if hasattr(self, "lbl_track_artist"):
            f = self.lbl_track_artist.font()
            f.setPixelSize(artist_px)
            self.lbl_track_artist.setFont(f)

    def event(self, event):
        # AppKit can defer/rerender NSGlassEffectView material on show or
        # activation changes. Without a fresh push the panels read too
        # transparent until the user opens and closes Settings.
        if event.type() in (QEvent.Show, QEvent.WindowActivate):
            if not getattr(self, "_native_glass_refresh_pending", False):
                self._native_glass_refresh_pending = True
                QTimer.singleShot(0, self._flush_native_glass_refresh)
        return super().event(event)

    def _flush_native_glass_refresh(self):
        self._native_glass_refresh_pending = False
        self._reapply_native_glass()

    def showFullScreen(self):
        self._pre_fullscreen_geometry = QRect(self.geometry())
        super().showFullScreen()

    def showNormal(self):
        was_fullscreen = self.isFullScreen()
        saved = getattr(self, "_pre_fullscreen_geometry", None)
        self._reset_library_height_for_shrink()
        # Exiting fullscreen goes through the native window path, not
        # WindowDragFilter._animate_to(), so own the same resize guard here.
        self._is_resizing = True
        def _finish():
            self._is_resizing = False
            self._sync_main_content_height()
            self.update_cover_art_size()
        QTimer.singleShot(420, _finish)
        super().showNormal()
        if was_fullscreen and saved is not None:
            # Settle in this event turn so the fullscreen-sized spectrum is
            # never painted after the window returns to normal.
            for _ in range(8):
                self.setGeometry(saved)
                QApplication.processEvents()
                if self.geometry().size() == saved.size():
                    break
            self._pre_fullscreen_geometry = None

    def changeEvent(self, event):
        if event.type() == QEvent.WindowStateChange:
            if hasattr(self, "lbl_cover"):
                self.lbl_cover.setMinimumSize(100, 100)
            if not self.isFullScreen():
                for ms in (50, 350, 750):
                    QTimer.singleShot(ms, lambda: (apply_seamless_titlebar(self), self.setGeometry(self.screen().availableGeometry()) if getattr(getattr(self, '_drag_filter', None), '_was_zoomed', False) else None))
        super().changeEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_main_content_height()
        QTimer.singleShot(0, self._sync_main_content_height)
        if hasattr(self, "lava_overlay") and self.centralWidget():
            self.lava_overlay.setGeometry(self.centralWidget().rect())
            self.lava_overlay.lower()
        if hasattr(self, "lbl_cover"):
            self.update_cover_art_size()


    def closeEvent(self, event):
        for attr in ("_cover_viewer", "_props_dlg", "_settings_dlg"):
            d = getattr(self, attr, None)
            if d is not None:
                try:
                    d.close()
                except Exception:
                    pass
        QApplication.instance().removeEventFilter(self)
        self.save_session_state()
        self.engine.stop()
        
        # Safely wait for any background threads to finish before closing
        for thread in [self.loader_thread, self.scanner_thread, self.export_thread]:
            if thread is not None and thread.isRunning():
                thread.quit()
                thread.wait()
                
        event.accept()

if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = MainWindow()
    window._drag_filter = WindowDragFilter(window)
    app.installEventFilter(window._drag_filter)
    window.show()
    if is_glass_theme(window.current_theme):
        if glass and getattr(window, "glass_effect_id", None) is None:
            window.glass_effect_id = glass.apply_glass_to_window(window)
        if glass:
            configure_macos_glass(window, window.current_theme, True,
                                  getattr(window, "glass_clarity", 45) / 100.0,
                                  material=getattr(window, "glass_material", None))
        apply_windows_glass(window, True, False)
        c = window._current_ambient_color
        window.setStyleSheet(build_liquid_qss(
            c.red(), c.green(), c.blue(),
            theme=window.current_theme,
            ambient_opacity=window.ambient_opacity,
            accent=window.current_accent,
            accent_end=window.current_accent_end,
            glass_clarity=window.glass_clarity,
            glass_rim=window.glass_rim,
            glass_material=getattr(window, "glass_material", None),
            glass_overrides=getattr(window, "glass_overrides", None),
            glass_appearance=getattr(window, "glass_appearance", "dark")
        ))
    apply_seamless_titlebar(window)
    window.raise_()
    window.activateWindow()
    sys.exit(app.exec())
