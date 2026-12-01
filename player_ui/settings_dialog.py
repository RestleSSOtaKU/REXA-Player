"""SettingsDialog: main settings window (theme, glass, DSP, scrobble, updater)."""
import sys
import os
import json
import time
import subprocess

from PySide6.QtCore import Qt, QPoint, QTimer, QSize, QObject, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel,
                               QPushButton, QCheckBox, QComboBox, QGridLayout,
                               QFrame, QProgressBar, QScrollArea, QSizePolicy,
                               QApplication, QToolTip, QMessageBox)

import pyqt_liquidglass as glass

from liquid_glass import (make_glass_card, configure_macos_glass,
                          clear_macos_glass_state, apply_windows_glass,
                          apply_seamless_titlebar, schedule_macos_panel_glass_sync,
                          remove_macos_panel_glass, windows_transparency_enabled,
                          read_system_glass_preferences, GLASS_STAGES,
                          GLASS_STAGE_LABELS, GLASS_STAGE_MATERIAL,
                          GLASS_STAGE_TINT_MAX, DEFAULT_GLASS_RIM,
                          canonical_glass_material, glass_material_profile,
                          normalize_glass_overrides,
                          reset_macos_window_opaque)
from utils import (THEME_ORDER, THEME_LABELS, muted_text_color, is_glass_theme,
                   _scrim_slider_to_alpha, _alpha_to_scrim_slider,
                   _SCRIM_SLIDER_MIN, _SCRIM_SLIDER_MAX,
                   GRAPH_FPS_DEFAULT_INDEX, _GRAPH_PERF_WINDOW_SEC,
                   _GRAPH_PERF_SMOOTHING, graph_fps_target, graph_fps_interval,
                   is_light_surface, performance_advice)
from widgets import (ResetSlider, SystemSyncLabel, SystemSyncSlider,
                     DeviceComboBox, RightClickPushButton, MarqueeLabel,
                     MarqueeDelegate, MarqueeListWidget, HoverPlotWidget)
from threads import ScrobbleWorker, UpdateCheckThread, UpdateInstallThread
from threads._common import APP_VERSION


class SettingsDialog(QDialog):
    def __init__(self, mw):
        super().__init__(mw)
        self.mw = mw
        muted = muted_text_color(getattr(mw, "current_theme", "classic"),
                                 getattr(mw, "glass_appearance", "dark"))
        self._glass_id = None
        self.setWindowTitle("Settings")
        self.setAttribute(Qt.WA_TranslucentBackground, windows_transparency_enabled())
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_ContentsMarginsRespectsSafeArea, False)
        self.setMinimumSize(540, 420)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        # Keep the dialog capped to the screen and scroll its contents instead
        # of clipping the lower cards on short displays.
        self.settings_scroll = QScrollArea(self)
        self.settings_scroll.setObjectName("settingsScroll")
        self.settings_scroll.setFrameShape(QScrollArea.NoFrame)
        self.settings_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.settings_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.settings_scroll.setWidgetResizable(True)
        self.settings_scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        translucent = windows_transparency_enabled()
        self.settings_scroll.setAttribute(Qt.WA_TranslucentBackground, translucent)
        self.settings_scroll.viewport().setAttribute(Qt.WA_TranslucentBackground, translucent)
        self.settings_scroll.viewport().setAttribute(Qt.WA_NoSystemBackground, translucent)
        outer.addWidget(self.settings_scroll)

        root = QFrame(self.settings_scroll)
        root.setObjectName("settingsRoot")
        self.settings_scroll.setWidget(root)
        self.settings_scroll.verticalScrollBar().valueChanged.connect(
            lambda *_: schedule_macos_panel_glass_sync(self)
        )

        lay = QVBoxLayout(root)
        lay.setContentsMargins(18, 40 if sys.platform == "darwin" else 18, 18, 18)
        lay.setSpacing(16)

        app_card = make_glass_card()
        g = QGridLayout(app_card)
        g.setContentsMargins(18, 16, 18, 16)
        g.setHorizontalSpacing(16)
        g.setVerticalSpacing(14)
        g.setColumnStretch(1, 1)

        hdr1 = QLabel("Appearance")
        hdr1.setStyleSheet("font-weight: bold; font-size: 14px;")
        g.addWidget(hdr1, 0, 0, 1, 2)

        g.addWidget(QLabel("Theme:"), 1, 0)
        self.combo_theme = QComboBox()
        self.combo_theme.addItems([THEME_LABELS[t] for t in THEME_ORDER])

        self.combo_theme.currentIndexChanged.connect(self._on_theme)
        g.addWidget(self.combo_theme, 1, 1)

        g.addWidget(QLabel("Background:"), 2, 0)
        self.combo_bg_mode = QComboBox()
        self.combo_bg_mode.addItems(["Dynamic (Lava Lamp)", "Static"])
        self.combo_bg_mode.setToolTip(
            "Lava drifts at 30 FPS idle and a lighter 15 FPS during playback so Classic/Glass keep full graph FPS; ambient colors stay live."
        )
        self.combo_bg_mode.currentIndexChanged.connect(lambda i: self.mw.toggle_dynamic_ambient(i == 0))
        g.addWidget(self.combo_bg_mode, 2, 1)

        g.addWidget(QLabel("Ambient Glow:"), 3, 0)
        self.s_glow = ResetSlider(30, Qt.Horizontal)
        self.s_glow.setRange(0, 100)
        self.s_glow.valueChanged.connect(mw.update_ambient_opacity)
        g.addWidget(self.s_glow, 3, 1)

        self.lbl_stage = SystemSyncLabel("Glass Stage:")
        self.lbl_stage.setCursor(Qt.PointingHandCursor)
        self._glass_sync_tip = "Double-click to sync Dark/Light from macOS/Windows system appearance."
        self.lbl_stage.setToolTip(self._glass_sync_tip)
        self.lbl_stage.systemSyncRequested.connect(self._sync_glass_from_system)
        g.addWidget(self.lbl_stage, 4, 0)
        self.lbl_trans = self.lbl_stage  # legacy name used by older smoke tests
        self.combo_glass_stage = QComboBox()
        self.combo_glass_stage.addItems([GLASS_STAGE_LABELS[s] for s in GLASS_STAGES])
        for i, stage in enumerate(GLASS_STAGES):
            self.combo_glass_stage.setItemData(i, stage)
        self.combo_glass_stage.setToolTip(
            "Dark = DarkAqua + dark tint/scrim; Light = Aqua + white tint/scrim. "
            "Double-click the label to sync from the system."
        )
        self.combo_glass_stage.currentIndexChanged.connect(self._on_glass_stage)
        g.addWidget(self.combo_glass_stage, 4, 1)

        self.lbl_rim = QLabel("Glass Border Rim:")
        g.addWidget(self.lbl_rim, 5, 0)
        self.s_rim = ResetSlider(DEFAULT_GLASS_RIM, Qt.Horizontal)
        self.s_rim.setRange(0, 100)
        self.s_rim.valueChanged.connect(self._on_glass)
        g.addWidget(self.s_rim, 5, 1)

        self.lbl_glass_tint = QLabel("Native Tint:")
        self.lbl_glass_tint.setToolTip("Glass 2.0 only.")
        g.addWidget(self.lbl_glass_tint, 6, 0)
        self.s_glass_tint = ResetSlider(34, Qt.Horizontal)
        self.s_glass_tint.setRange(0, 100)
        self.s_glass_tint.valueChanged.connect(self._on_glass_tuning)
        g.addWidget(self.s_glass_tint, 6, 1)

        self.lbl_glass_scrim = QLabel("Panel Scrim:")
        self.lbl_glass_scrim.setToolTip("Glass 2.0 only.")
        g.addWidget(self.lbl_glass_scrim, 7, 0)
        self.s_glass_scrim = ResetSlider(_alpha_to_scrim_slider(174), Qt.Horizontal)
        self.s_glass_scrim.setRange(_SCRIM_SLIDER_MIN, _SCRIM_SLIDER_MAX)
        self.s_glass_scrim.setToolTip(
            "50% leaves panels transparent; 100% is a full scrim over the native glass."
        )
        self.s_glass_scrim.valueChanged.connect(self._on_glass_tuning)
        g.addWidget(self.s_glass_scrim, 7, 1)

        self.lbl_glass_style = QLabel("Native Style:")
        self.lbl_glass_style.setToolTip("Glass 2.0 only.")
        g.addWidget(self.lbl_glass_style, 8, 0)
        self.combo_glass_style = QComboBox()
        self.combo_glass_style.addItems(["Clear", "Regular"])
        self.combo_glass_style.setItemData(0, "clear")
        self.combo_glass_style.setItemData(1, "regular")
        self.combo_glass_style.setToolTip(
            "Public NSGlassEffectView style. Regular is softer but can smear."
        )
        self.combo_glass_style.currentIndexChanged.connect(self._on_glass_tuning)
        g.addWidget(self.combo_glass_style, 8, 1)

        self.btn_reset_glass = QPushButton("Reset Stage Tuning")
        self.btn_reset_glass.clicked.connect(self._reset_glass_tuning)
        g.addWidget(self.btn_reset_glass, 9, 1)
        lay.addWidget(app_card)

        perf_card = make_glass_card()
        p_lay = QVBoxLayout(perf_card)
        p_lay.setContentsMargins(18, 16, 18, 16)
        p_lay.setSpacing(11)
        hdr2 = QLabel("Engine & Future Modules")
        hdr2.setStyleSheet("font-weight: bold; font-size: 14px;")
        p_lay.addWidget(hdr2)

        self.chk_low_cpu = QCheckBox("Low-End CPU Mode (Faster startup & 10 FPS graph)")
        self.chk_low_cpu.toggled.connect(mw.toggle_cpu_mode)
        p_lay.addWidget(self.chk_low_cpu)

        self.chk_spec_fill = QCheckBox("Spectrum Gradient Fill (Disable for max Full-Screen FPS)")
        self.chk_spec_fill.toggled.connect(mw.toggle_spectrum_fill)
        p_lay.addWidget(self.chk_spec_fill)

        self.lbl_perf_status = QLabel(getattr(mw, "_graph_perf_text", "Perf: idle"))
        self.lbl_perf_status.setStyleSheet(f"font-size: 12px; font-weight: bold; color: {muted};")
        self.lbl_perf_status.setWordWrap(True)
        self.lbl_perf_status.setToolTip(getattr(mw, "_graph_perf_tip", "Start playback to measure real graph FPS."))
        p_lay.addWidget(self.lbl_perf_status)

        self.lbl_perf_tips = QLabel(getattr(mw, "_graph_perf_tip", "Start playback to measure real graph FPS."))
        self.lbl_perf_tips.setStyleSheet(f"font-size: 11px; color: {muted};")
        self.lbl_perf_tips.setWordWrap(True)
        p_lay.addWidget(self.lbl_perf_tips)

        upd_row = QHBoxLayout()
        self.lbl_upd = QLabel(f"REXA v{APP_VERSION}")
        self.lbl_upd.setStyleSheet(f"font-size: 11px; color: {muted};")
        self.btn_check_upd = QPushButton("Check for Updates")
        self.btn_check_upd.clicked.connect(self._on_check_updates)
        upd_row.addWidget(self.lbl_upd, 1)
        upd_row.addWidget(self.btn_check_upd)
        p_lay.addLayout(upd_row)

        scrob_card = make_glass_card()
        s_lay = QVBoxLayout(scrob_card)
        s_lay.setContentsMargins(18, 16, 18, 16)
        s_lay.setSpacing(12)
        s_hdr = QLabel("Last.fm Scrobbling")
        s_hdr.setStyleSheet("font-weight: bold; font-size: 14px;")
        s_lay.addWidget(s_hdr)

        act_row = QHBoxLayout()
        self.chk_lfm = QCheckBox("Enable Scrobbling")
        self.btn_lfm_connect = QPushButton("Connect with Browser")
        self.btn_lfm_connect.clicked.connect(self._on_lfm_browser_connect)
        act_row.addWidget(self.chk_lfm)
        act_row.addStretch()
        act_row.addWidget(self.btn_lfm_connect)
        s_lay.addLayout(act_row)

        scrob_grid = QGridLayout()
        scrob_grid.setHorizontalSpacing(14)
        scrob_grid.setVerticalSpacing(11)
        scrob_grid.setColumnStretch(1, 1)

        scrob_grid.addWidget(QLabel("Scrobble tracks longer than:"), 0, 0)
        self.s_scrob_min = ResetSlider(6, Qt.Horizontal)  # 6 * 5 = 30s
        self.s_scrob_min.setRange(2, 12)  # 00:10..01:00 (5s step)
        self.lbl_scrob_min = QLabel("00:30")
        self.lbl_scrob_min.setFixedWidth(46)
        self.lbl_scrob_min.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        scrob_grid.addWidget(self.s_scrob_min, 0, 1)
        scrob_grid.addWidget(self.lbl_scrob_min, 0, 2)

        self.lbl_delay_hdr = QLabel("Scrobble delay (whichever comes first)")
        self.lbl_delay_hdr.setStyleSheet(f"font-size: 11px; font-weight: bold; color: {muted};")
        self.lbl_delay_hdr.setMinimumHeight(20)
        scrob_grid.addWidget(self.lbl_delay_hdr, 1, 0, 1, 3)

        scrob_grid.addWidget(QLabel("Percentage:"), 2, 0)
        self.s_scrob_pct = ResetSlider(50, Qt.Horizontal)
        self.s_scrob_pct.setRange(30, 90)  # 30%..90% (1% step)
        self.lbl_scrob_pct = QLabel("50%")
        self.lbl_scrob_pct.setFixedWidth(46)
        self.lbl_scrob_pct.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        scrob_grid.addWidget(self.s_scrob_pct, 2, 1)
        scrob_grid.addWidget(self.lbl_scrob_pct, 2, 2)

        scrob_grid.addWidget(QLabel("Minutes:"), 3, 0)
        self.s_scrob_max = ResetSlider(18, Qt.Horizontal)  # 18 * 10 = 180s (03:00)
        self.s_scrob_max.setRange(3, 36)  # 00:30..06:00 (10s step)
        self.lbl_scrob_max = QLabel("03:00")
        self.lbl_scrob_max.setFixedWidth(46)
        self.lbl_scrob_max.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        scrob_grid.addWidget(self.s_scrob_max, 3, 1)
        scrob_grid.addWidget(self.lbl_scrob_max, 3, 2)

        for sl in (self.s_scrob_min, self.s_scrob_pct, self.s_scrob_max):
            sl.valueChanged.connect(self._save_scrobble_ui)
        s_lay.addLayout(scrob_grid)

        self.scrob_progress = QProgressBar()
        self.scrob_progress.setRange(0, 100)
        self.scrob_progress.setValue(0)
        self.scrob_progress.setFixedHeight(6)
        self.scrob_progress.setTextVisible(False)
        s_lay.addWidget(self.scrob_progress)

        self.lbl_scrob_status = QLabel("Not connected")
        self.lbl_scrob_status.setStyleSheet(f"font-size: 11px; color: {muted};")
        s_lay.addWidget(self.lbl_scrob_status)

        self.chk_lfm.toggled.connect(self._save_scrobble_ui)
        lay.addWidget(scrob_card)

        self.lbl_note = QLabel("Layout presets coming soon.")
        self.lbl_note.setWordWrap(True)
        self.lbl_note.setStyleSheet(f"font-size: 12px; color: {muted};")
        p_lay.addWidget(self.lbl_note)
        lay.addWidget(perf_card)
        lay.addStretch()
        self.sync_from_main()

    def _clear_native_glass(self):
        if glass and getattr(self, "_glass_id", None) is not None:
            try:
                glass.remove_glass_effect(self._glass_id)
            except Exception:
                pass
            self._glass_id = None
        clear_macos_glass_state(self)
        remove_macos_panel_glass(self)

    def showEvent(self, event):
        super().showEvent(event)
        # AppKit drops the dialog's native glass views while it is hidden; the
        # cached effect id/container are stale on the next open. Rebuild both
        # layers before sync_from_main() reconfigures them.
        self._clear_native_glass()
        self.sync_from_main()
        self._fit_to_screen()

    def hideEvent(self, event):
        super().hideEvent(event)
        # Dialog-owned NSGlassEffectViews used to survive close(). The next
        # activation re-composited them over the main window, which is why the
        # first Settings close darkened the panels. Drop them on hide so every
        # open/close cycle starts and ends clean.
        self._clear_native_glass()

    def _fit_to_screen(self):
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        max_w = max(self.minimumWidth(), min(700, avail.width() - 40))
        max_h = max(self.minimumHeight(), avail.height() - 80)
        self.setMaximumSize(max_w, max_h)
        if not getattr(self, "_initial_size_applied", False):
            hint = self.sizeHint()
            self.resize(max(self.minimumWidth(), min(hint.width(), max_w)),
                        max(self.minimumHeight(), min(hint.height(), max_h)))
            self._initial_size_applied = True
        else:
            self.resize(min(self.width(), max_w), min(self.height(), max_h))

    def _on_check_updates(self):
        self.btn_check_upd.setEnabled(False)
        self.lbl_upd.setText("Checking GitHub Releases...")
        self._chk_thr = UpdateCheckThread(self)
        self._chk_thr.result_ready.connect(self._on_update_checked)
        self._chk_thr.start()

    def _on_update_checked(self, has_upd, tag, dl_url, notes):
        self.btn_check_upd.setEnabled(True)
        if tag.startswith("Error:"):
            self.lbl_upd.setText(tag[:60])
            return
        if not has_upd:
            self.lbl_upd.setText(f"Up to date (v{APP_VERSION})")
            return
        self.lbl_upd.setText(f"Update available: {tag}!")
        reply = QMessageBox.question(
            self, "Update Available",
            f"A newer version of REXA ({tag}) is available (current: v{APP_VERSION}).\n\nDownload and install now?",
            QMessageBox.Yes | QMessageBox.No
        )
        if reply == QMessageBox.Yes:
            self.btn_check_upd.setEnabled(False)
            self._dl_thr = UpdateInstallThread(dl_url, self)
            self._dl_thr.progress.connect(lambda p: self.lbl_upd.setText(f"Downloading {tag}... {p}%"))
            self._dl_thr.finished_install.connect(self._on_update_installed)
            self._dl_thr.start()

    def _on_update_installed(self, ok, msg):
        self.btn_check_upd.setEnabled(True)
        if not ok:
            self.lbl_upd.setText("Update failed")
            QMessageBox.warning(self, "Update Error", f"Failed to download update:\n{msg}")
            return
        if msg == "RESTART_NOW":
            QApplication.quit()
        else:
            self.lbl_upd.setText("Update ready!")
            QMessageBox.information(self, "Update Ready", msg)

    def _save_scrobble_ui(self, *_):
        cfg = getattr(self.mw, "scrobble_cfg", {})
        min_s = self.s_scrob_min.value() * 5
        pct_v = self.s_scrob_pct.value()
        max_s = self.s_scrob_max.value() * 10
        self.lbl_scrob_min.setText(f"{min_s // 60:02d}:{min_s % 60:02d}")
        self.lbl_scrob_pct.setText(f"{pct_v}%")
        self.lbl_scrob_max.setText(f"{max_s // 60:02d}:{max_s % 60:02d}")
        cfg["lfm_enabled"] = self.chk_lfm.isChecked()
        cfg["min_track_sec"] = min_s
        cfg["scrobble_pct"] = pct_v
        cfg["max_time_sec"] = max_s
        self.mw.scrobble_cfg = cfg
        self.mw.save_session_state()

    def _on_lfm_browser_connect(self):
        self._save_scrobble_ui()
        if getattr(self, "_auth_w", None) and self._auth_w.isRunning():
            self._auth_w.requestInterruption()
            self._auth_w.wait(500)
        self.btn_lfm_connect.setEnabled(False)
        self.lbl_scrob_status.setText("Requesting Last.fm token...")
        self._auth_w = ScrobbleWorker(self.mw.scrobble_cfg, "browser_auth", parent=self)
        self._auth_w.status_msg.connect(self._on_lfm_auth_msg)
        self._auth_w.finished.connect(lambda: self.btn_lfm_connect.setEnabled(True))
        self._auth_w.start()

    def _on_lfm_auth_msg(self, msg):
        if msg.startswith("LFM_OK:"):
            _, uname, sk = msg.split(":", 2)
            self.mw.scrobble_cfg.update({"lfm_user": uname, "lfm_sk": sk, "lfm_enabled": True})
            self.chk_lfm.setChecked(True)
            self.lbl_scrob_status.setText(f"Connected as {uname or 'Last.fm user'}!")
            self.mw.save_session_state()
        else:
            self.lbl_scrob_status.setText(msg[:72])

    def _refresh_muted_styles(self):
        muted = muted_text_color(getattr(self.mw, "current_theme", "classic"),
                                 getattr(self.mw, "glass_appearance", "dark"))
        styles = (
            (self.lbl_perf_tips, "font-size: 11px;"),
            (self.lbl_upd, "font-size: 11px;"),
            (self.lbl_delay_hdr, "font-size: 11px; font-weight: bold;"),
            (self.lbl_scrob_status, "font-size: 11px;"),
            (self.lbl_note, "font-size: 12px;"),
        )
        for label, base in styles:
            label.setStyleSheet(f"{base} color: {muted};")

    def update_graph_perf(self, text, tip, color):
        if hasattr(self, "lbl_perf_status"):
            self.lbl_perf_status.setText(text)
            self.lbl_perf_status.setStyleSheet(
                f"font-size: 12px; font-weight: bold; color: {color};"
            )
            self.lbl_perf_status.setToolTip(tip)
        if hasattr(self, "lbl_perf_tips"):
            self.lbl_perf_tips.setText(tip)

    def sync_from_main(self):
        idx_map = {t: i for i, t in enumerate(THEME_ORDER)}
        self.combo_theme.blockSignals(True)
        self.combo_theme.setCurrentIndex(idx_map.get(self.mw.current_theme, 0))
        self.combo_bg_mode.blockSignals(True)
        self.combo_bg_mode.setCurrentIndex(0 if getattr(self.mw, 'dynamic_ambient', True) else 1)
        self.combo_bg_mode.blockSignals(False)
        self.combo_theme.blockSignals(False)
        for s, val in ((self.s_glow, int(self.mw.ambient_opacity * 100)),
                       (self.s_rim, self.mw.glass_rim)):
            s.blockSignals(True); s.setValue(val); s.blockSignals(False)
        # Glass Stage is the only appearance control; tuning is per stage.
        self.glass_appearance = getattr(self.mw, "glass_appearance", "dark")
        if self.glass_appearance not in GLASS_STAGES:
            self.glass_appearance = "dark"
        self.mw.glass_appearance = self.glass_appearance
        self.mw.glass_material = GLASS_STAGE_MATERIAL[self.glass_appearance]
        self.glass_overrides = getattr(self.mw, "glass_overrides", {})
        stage = self.glass_appearance
        self.combo_glass_stage.blockSignals(True)
        self.combo_glass_stage.setCurrentIndex(GLASS_STAGES.index(stage))
        self.combo_glass_stage.blockSignals(False)
        material_key = GLASS_STAGE_MATERIAL[stage]
        per = normalize_glass_overrides((self.glass_overrides or {}).get(stage), stage)
        profile = glass_material_profile(
            material_key, getattr(self.mw, "glass_clarity", 45) / 100.0, per, stage
        )
        defaults = glass_material_profile(
            material_key, getattr(self.mw, "glass_clarity", 45) / 100.0, stage=stage
        )
        tint_max = int(round(GLASS_STAGE_TINT_MAX.get(stage, 1.0) * 100))
        self.s_glass_tint.blockSignals(True)
        self.s_glass_tint.setRange(0, tint_max)
        self.s_glass_tint.blockSignals(False)
        tuning = {
            self.s_glass_tint: int(round(profile["tint_alpha"] * 100)),
            self.s_glass_scrim: _alpha_to_scrim_slider(profile["card_alpha"]),
        }
        default_tuning = {
            self.s_glass_tint: int(round(defaults["tint_alpha"] * 100)),
            self.s_glass_scrim: _alpha_to_scrim_slider(defaults["card_alpha"]),
        }
        for slider, val in tuning.items():
            slider.default_value = default_tuning[slider]
            slider.blockSignals(True); slider.setValue(val); slider.blockSignals(False)
        style_idx = 1 if profile.get("style") == "regular" else 0
        self.combo_glass_style.blockSignals(True)
        self.combo_glass_style.setCurrentIndex(style_idx)
        self.combo_glass_style.blockSignals(False)
        tuning_enabled = self.mw.current_theme == "macos27_glass"
        for widget in (self.lbl_stage, self.combo_glass_stage,
                       self.lbl_glass_tint, self.s_glass_tint,
                       self.lbl_glass_scrim, self.s_glass_scrim,
                       self.lbl_glass_style, self.combo_glass_style,
                       self.btn_reset_glass):
            widget.setEnabled(tuning_enabled)

        self.chk_low_cpu.blockSignals(True)
        self.chk_low_cpu.setChecked(self.mw.engine.low_end_mode)
        self.chk_low_cpu.blockSignals(False)
        self.chk_spec_fill.blockSignals(True)
        self.chk_spec_fill.setChecked(getattr(self.mw, 'spectrum_fill_enabled', True))
        self.chk_spec_fill.blockSignals(False)
        self.update_graph_perf(
            getattr(self.mw, "_graph_perf_text", "Perf: idle"),
            getattr(self.mw, "_graph_perf_tip", "Start playback to measure real graph FPS."),
            getattr(self.mw, "_graph_perf_color", "#8e8e93"),
        )
        self._refresh_muted_styles()
        cfg = getattr(self.mw, "scrobble_cfg", {})
        self.chk_lfm.blockSignals(True); self.chk_lfm.setChecked(bool(cfg.get("lfm_enabled", False))); self.chk_lfm.blockSignals(False)
        min_s = int(cfg.get("min_track_sec", 30))
        pct_v = int(cfg.get("scrobble_pct", 50))
        max_s = int(cfg.get("max_time_sec", 180))
        for sl, val in ((self.s_scrob_min, max(2, min(12, min_s // 5))), (self.s_scrob_pct, max(30, min(90, pct_v))), (self.s_scrob_max, max(3, min(36, max_s // 10)))):
            sl.blockSignals(True); sl.setValue(val); sl.blockSignals(False)
        m_s = self.s_scrob_min.value() * 5; self.lbl_scrob_min.setText(f"{m_s // 60:02d}:{m_s % 60:02d}")
        self.lbl_scrob_pct.setText(f"{self.s_scrob_pct.value()}%")
        ms = self.s_scrob_max.value() * 10
        self.lbl_scrob_max.setText(f"{ms // 60:02d}:{ms % 60:02d}")
        if cfg.get("lfm_sk"):
            self.lbl_scrob_status.setText(f"Connected as {cfg.get('lfm_user') or 'Last.fm user'}")
        is_g = is_glass_theme(self.mw.current_theme)
        self.s_glow.default_value = 30 if is_g else (20 if self.mw.current_theme == "classic" else 30)
        self.lbl_rim.setEnabled(is_g)
        self.s_rim.setEnabled(is_g)
        if self.isVisible():
            if is_g:
                if glass and self._glass_id is None:
                    self._glass_id = glass.apply_glass_to_window(self)
                if glass:
                    configure_macos_glass(self, self.mw.current_theme, True,
                                          getattr(self.mw, "glass_clarity", 45) / 100.0,
                                          material=getattr(self.mw, "glass_material", None))
                apply_windows_glass(self, True, False)
                apply_seamless_titlebar(self)
            else:
                if glass and self._glass_id is not None:
                    try:
                        glass.remove_glass_effect(self._glass_id)
                    except Exception:
                        pass
                    self._glass_id = None
                clear_macos_glass_state(self)
                if glass:
                    configure_macos_glass(self, self.mw.current_theme, False)
                reset_macos_window_opaque(self)
                apply_windows_glass(self, False, self.mw.current_theme == 'light')
                apply_seamless_titlebar(self)
        self.setStyleSheet(self.mw.styleSheet())

    def _on_theme(self, idx):
        targets = list(THEME_ORDER)
        target = targets[idx]
        if self.mw.current_theme != target:
            self.mw.current_theme = targets[(idx - 1) % len(targets)]
            self.mw.toggle_theme()
        self.sync_from_main()

    def _on_glass(self, *_):
        """Apply the current Dark/Light stage (also used by the rim slider)."""
        stage = getattr(self.mw, "glass_appearance", "dark")
        if stage not in GLASS_STAGES:
            stage = "dark"
        self.mw.glass_appearance = stage
        self.mw.glass_material = GLASS_STAGE_MATERIAL[stage]
        self.mw.glass_rim = self.s_rim.value()
        # configure_macos_glass() reads these from the widget it is given.
        self.glass_appearance = stage
        self.glass_overrides = getattr(self.mw, "glass_overrides", {})
        if glass and is_glass_theme(self.mw.current_theme):
            configure_macos_glass(self.mw, self.mw.current_theme, True,
                                  getattr(self.mw, "glass_clarity", 45) / 100.0,
                                  material=self.mw.glass_material)
            configure_macos_glass(self, self.mw.current_theme, True,
                                  getattr(self.mw, "glass_clarity", 45) / 100.0,
                                  material=self.mw.glass_material)
        self.mw._on_ambient_color_changed(self.mw._current_ambient_color)
        graph_theme = getattr(self.mw, "_update_graph_theme", None)
        if graph_theme:
            graph_theme()
        self.mw.save_session_state()
        self.setStyleSheet(self.mw.styleSheet())

    def _on_glass_stage(self, *_):
        self.mw.glass_appearance = self.combo_glass_stage.currentData() or "dark"
        self._on_glass()
        self.sync_from_main()

    def _on_glass_tuning(self, *_):
        stage = getattr(self.mw, "glass_appearance", "dark")
        if stage not in GLASS_STAGES:
            stage = "dark"
        overrides = dict(getattr(self.mw, "glass_overrides", {}) or {})
        per = dict(overrides.get(stage, {}) or {})
        per["tint_alpha"] = self.s_glass_tint.value() / 100.0
        card_alpha = _scrim_slider_to_alpha(self.s_glass_scrim.value())
        per["card_alpha"] = card_alpha
        per["list_alpha"] = max(0, card_alpha - 8)
        per["style"] = self.combo_glass_style.currentData() or "clear"
        overrides[stage] = normalize_glass_overrides(per, stage)
        self.mw.glass_overrides = overrides
        self._on_glass()

    def _reset_glass_tuning(self):
        stage = getattr(self.mw, "glass_appearance", "dark")
        if stage not in GLASS_STAGES:
            stage = "dark"
        overrides = dict(getattr(self.mw, "glass_overrides", {}) or {})
        overrides.pop(stage, None)
        self.mw.glass_overrides = overrides
        self._on_glass()
        self.sync_from_main()

    def _sync_glass_from_system(self):
        info = read_system_glass_preferences()
        appearance = info.get("appearance")
        if appearance in GLASS_STAGES and self.mw.current_theme == "macos27_glass":
            self.mw.glass_appearance = appearance
            self.combo_glass_stage.blockSignals(True)
            self.combo_glass_stage.setCurrentIndex(GLASS_STAGES.index(appearance))
            self.combo_glass_stage.blockSignals(False)
            self._on_glass()
            self.sync_from_main()
        summary = info.get("summary", "System sync unavailable.")
        self.lbl_stage.setToolTip(f"{self._glass_sync_tip}\nLast sync: {summary}")
        self.combo_glass_stage.setToolTip(
            f"Dark/Light stage only. {summary}"
        )
        QToolTip.showText(self.lbl_stage.mapToGlobal(QPoint(0, self.lbl_stage.height())), summary, self.lbl_stage)
