"""Scope / scheme widgets: StereoAnalyzerWidget, PeakSchemeWidget, FloatSchemeButton."""
import numpy as np
from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget, QVBoxLayout, QSizePolicy

from widgets import RightClickPushButton
from utils import is_light_surface


class StereoAnalyzerWidget(QWidget):
    def __init__(self, mw, parent=None):
        super().__init__(parent)
        self.mw = mw
        self.setMinimumWidth(190)
        self.setMaximumWidth(230)
        self._corr = 1.0
        self._pts = None

    def update_from_stereo(self, stereo):
        if stereo is None or len(stereo) < 16 or stereo.shape[1] < 2:
            return
        L = stereo[:, 0]
        R = stereo[:, 1]
        denom = float(np.sqrt(np.sum(L * L) * np.sum(R * R)))
        if denom > 1e-9:
            c = float(np.sum(L * R) / denom)
            self._corr = 0.75 * self._corr + 0.25 * max(-1.0, min(1.0, c))
        step = max(1, len(L) // 256)
        ls, rs = L[::step], R[::step]
        mid = (ls + rs) * 0.7071
        side = (rs - ls) * 0.7071
        self._pts = (side, mid)
        self.update()

    def paintEvent(self, event):
        from PySide6.QtGui import QPen, QFont, QPolygonF
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        is_light = is_light_surface(
            getattr(self.mw, "current_theme", "classic"),
            getattr(self.mw, "glass_appearance", "dark"))

        fg = QColor("#161618" if is_light else "#f2f4f8")
        sub = QColor(0, 0, 0, 45) if is_light else QColor(255, 255, 255, 42)
        accent = QColor(getattr(self.mw, "current_accent", "#0a84ff"))

        p.setPen(fg)
        p.setFont(QFont(".AppleSystemUIFont", 11, QFont.Bold))
        p.drawText(8, 16, "Stereo & Phase")

        bar_h = 26.0
        scope_top = 22.0
        scope_h = max(60.0, h - scope_top - bar_h - 8.0)
        cx = w * 0.5
        cy = scope_top + scope_h * 0.5
        rad = min(w * 0.42, scope_h * 0.46)

        p.setPen(QPen(sub, 1.0))
        p.drawEllipse(QPointF(cx, cy), rad, rad)
        p.drawEllipse(QPointF(cx, cy), rad * 0.5, rad * 0.5)
        d = rad * 0.7071
        p.drawLine(QPointF(cx - d, cy - d), QPointF(cx + d, cy + d))
        p.drawLine(QPointF(cx + d, cy - d), QPointF(cx - d, cy + d))

        p.setFont(QFont(".AppleSystemUIFont", 9, QFont.Bold))
        p.setPen(QColor("#52525b" if is_light else "#9ca3af"))
        p.drawText(int(cx - rad - 4), int(cy - rad + 8), "L")
        p.drawText(int(cx + rad - 4), int(cy - rad + 8), "R")
        p.drawText(int(cx - 4), int(cy - rad - 2), "+M")

        if self._pts is not None:
            side, mid = self._pts
            peak = max(0.05, float(np.max(np.abs(mid))), float(np.max(np.abs(side))))
            scale = (rad * 0.92) / peak
            poly = QPolygonF()
            for sx, my in zip(side, mid):
                px = max(cx - rad, min(cx + rad, cx + float(sx) * scale))
                py = max(cy - rad, min(cy + rad, cy - float(my) * scale))
                poly.append(QPointF(px, py))
            wave_c = QColor(accent)
            wave_c.setAlpha(210)
            p.setPen(QPen(wave_c, 1.5))
            p.drawPolyline(poly)

        by = h - bar_h
        bx, bw, bh = 10.0, w - 20.0, 7.0
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 26) if is_light else QColor(255, 255, 255, 28))
        p.drawRoundedRect(int(bx), int(by), int(bw), int(bh), 3.5, 3.5)

        mid_x = bx + bw * 0.5
        p.setPen(QPen(sub, 1.0))
        p.drawLine(int(mid_x), int(by - 2), int(mid_x), int(by + bh + 2))

        c_val = self._corr
        if c_val >= 0.25:
            bar_c = QColor("#30d158")
        elif c_val >= 0.0:
            bar_c = QColor("#ff9f0a")
        else:
            bar_c = QColor("#ff3b30")
        p.setPen(Qt.NoPen)
        p.setBrush(bar_c)
        fill_w = abs(c_val) * (bw * 0.5)
        fill_x = mid_x if c_val >= 0 else (mid_x - fill_w)
        p.drawRoundedRect(int(fill_x), int(by), max(3, int(fill_w)), int(bh), 3.0, 3.0)

        p.setPen(fg)
        p.setFont(QFont(".AppleSystemUIFont", 10, QFont.Bold))
        p.drawText(int(bx), int(by + bh + 12), "-1")
        p.drawText(int(mid_x - 4), int(by + bh + 12), "0")
        p.drawText(int(bx + bw - 14), int(by + bh + 12), "+1")
        p.setPen(bar_c)
        p.drawText(int(bx + bw - 48), int(by - 4), f"{c_val:+.2f}")
        p.end()

class PeakSchemeWidget(QWidget):
    def __init__(self, mw, parent=None):
        super().__init__(parent)
        self.mw = mw
        from PySide6.QtWidgets import QSizePolicy
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(96)

    def paintEvent(self, event):
        from PySide6.QtGui import QPen, QPainterPath, QFont
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        is_light = is_light_surface(
            getattr(self.mw, "current_theme", "classic"),
            getattr(self.mw, "glass_appearance", "dark"))
        is_float = bool(self.mw.engine.float_mode)

        # Background box
        p.setPen(QPen(QColor(0, 0, 0, 25) if is_light else QColor(255, 255, 255, 32), 1))
        p.setBrush(QColor(255, 255, 255, 246) if is_light else QColor(20, 23, 31, 244))
        p.drawRoundedRect(1, 1, int(w - 2), int(h - 2), 10, 10)

        mid_y = h * 0.78
        ceil_y = h * 0.36  # 0.0 dBFS ceiling line

        # 0 dBFS Ceiling Line
        ceil_pen = QPen(QColor("#ff3b30"), 1.2, Qt.DashLine)
        p.setPen(ceil_pen)
        p.drawLine(int(12), int(ceil_y), int(w - 12), int(ceil_y))
        p.setFont(QFont(".AppleSystemUIFont", 10, QFont.Bold))
        p.drawText(int(w - 76), int(ceil_y - 4), "0 dBFS Limit")

        # Draw transient peak wave (left = Hard Clip, right = 32-bit Float)
        def draw_peak(cx, span_w, clamped, active, color_hex, title, sub):
            path = QPainterPath()
            steps = 60
            peak_h = (mid_y - ceil_y) * 1.48  # Overshoots 0 dBFS by ~3.4 dB
            for i in range(steps + 1):
                t = (i / steps) * 2.0 - 1.0
                x = cx + t * (span_w * 0.42)
                env = max(0.0, np.cos(t * np.pi * 0.5)) ** 1.6
                y = mid_y - env * peak_h
                if clamped and y < ceil_y + 2:
                    y = ceil_y + 2  # Soft/hard ceiling clamp at -0.5 dBFS
                if i == 0:
                    path.moveTo(x, y)
                else:
                    path.lineTo(x, y)

            c = QColor(color_hex)
            c.setAlpha(255 if active else 95)
            p.setPen(QPen(c, 2.6 if active else 1.6))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)

            txt_c = QColor("#161618" if is_light else "#f2f4f8")
            txt_c.setAlpha(255 if active else 130)
            p.setPen(txt_c)
            p.setFont(QFont(".AppleSystemUIFont", 11, QFont.Bold if active else QFont.Normal))
            p.drawText(int(cx - span_w * 0.46), int(h - 16), title)
            p.setFont(QFont(".AppleSystemUIFont", 10))
            p.drawText(int(cx - span_w * 0.46), int(15), sub)

        draw_peak(w * 0.27, w * 0.46, True, not is_float, "#ff9500",
                  "Hard Clip: Tight & DAC-Safe", "Clamped at -0.5 dBFS")
        draw_peak(w * 0.74, w * 0.46, False, is_float, "#30d158",
                  "32-bit Float: Open Breathing", "Unclamped > 0 dBFS")
        p.end()

class FloatSchemeButton(RightClickPushButton):
    def __init__(self, text, mw, parent=None):
        super().__init__(text, parent)
        self.mw = mw
        self._popup = None
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(700)
        self._hover_timer.timeout.connect(self._show_popup)

    def _show_popup(self):
        if not self.underMouse():
            return
        if self._popup is None:
            self._popup = QWidget(None, Qt.ToolTip | Qt.FramelessWindowHint)
            self._popup.setAttribute(Qt.WA_TranslucentBackground, True)
            lay = QVBoxLayout(self._popup)
            lay.setContentsMargins(0, 0, 0, 0)
            self._scheme = PeakSchemeWidget(self.mw)
            self._scheme.setFixedSize(410, 96)
            lay.addWidget(self._scheme)
        self._scheme.update()
        pos = self.mapToGlobal(self.rect().topLeft())
        self._popup.move(max(10, pos.x() - 140), max(10, pos.y() - 104))
        self._popup.show()

    def enterEvent(self, event):
        self._hover_timer.start()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover_timer.stop()
        if self._popup is not None:
            self._popup.hide()
        super().leaveEvent(event)

