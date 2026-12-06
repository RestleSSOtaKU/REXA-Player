"""Scope / scheme widgets: StereoAnalyzerWidget, PeakSchemeWidget, FloatSchemeButton."""
import time

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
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

class FullScaleScopeWidget(QWidget):
    """Compact square peak scope with dancing peak dots.

    Shows a fast (~25 ms) window of the post-gain float signal against
    0 dBFS and the -0.5 dBFS limiter. Local high points drop a dot that
    lingers ~0.6 s, so fast transients stay visible for a moment.

    The widget paints no panel of its own: it is transparent so it merges
    into whatever glass card / theme background hosts it.
    """

    SCOPE_MAX = 2.0     # +/- view limit => +6.02 dBFS at the top edge
    LIMIT = 0.94406     # -0.5 dBFS Hard Clip / emergency ceiling
    DOT_TTL = 0.60      # seconds a peak dot lingers
    SIZE = 180

    def __init__(self, mw, parent=None):
        super().__init__(parent)
        self.mw = mw
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self._pre = None
        self._post = None
        self._peak = 0.0
        self._dots = []

    def update_from_samples(self, pre, post=None):
        if pre is None or len(pre) < 32:
            return
        pre = np.asarray(pre, dtype=np.float32)
        self._pre = pre
        self._post = None if post is None else np.asarray(post, dtype=np.float32)
        self._peak = float(np.max(np.abs(pre)))
        self._track_dots(pre)
        self.update()

    def _track_dots(self, pre):
        now = time.perf_counter()
        n = pre.size
        buckets = 40
        bucket = max(1, n // buckets)
        m = (n // bucket) * bucket
        if m < 3:
            return
        seg = pre[:m].reshape(-1, bucket)
        amax = np.argmax(np.abs(seg), axis=1)
        vals = seg[np.arange(seg.shape[0]), amax]
        av = np.abs(vals)
        peak = max(self._peak, 1e-6)
        nb = len(vals)
        for i in range(1, nb - 1):
            if av[i] < 0.6 * peak or av[i] < 0.4:
                continue
            if av[i] < av[i - 1] or av[i] < av[i + 1]:
                continue
            x = (i + 0.5) / nb
            v = float(vals[i])
            for j, (dx, dv, _born) in enumerate(self._dots):
                if abs(dx - x) < 0.045 and (dv >= 0) == (v >= 0):
                    if abs(v) >= abs(dv):
                        self._dots[j] = (x, v, now)
                    break
            else:
                self._dots.append((x, v, now))
        self._dots = [d for d in self._dots if now - d[2] <= self.DOT_TTL]
        if len(self._dots) > 32:
            self._dots = self._dots[-32:]

    def paintEvent(self, event):
        from PySide6.QtGui import QPen, QFont, QPolygonF
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        is_light = is_light_surface(
            getattr(self.mw, "current_theme", "classic"),
            getattr(self.mw, "glass_appearance", "dark"))
        accent = QColor(getattr(self.mw, "current_accent", "#0a84ff"))
        fg = QColor("#161618" if is_light else "#f2f4f8")
        sub = QColor("#6e6e73" if is_light else "#9ca3af")

        # Square plotting area (no panel fill, no border - blends with the card).
        side = min(w - 24.0, h - 26.0 - 18.0)
        x0 = (w - side) * 0.5
        top = 26.0
        bottom = top + side
        mid = top + side * 0.5
        half = side * 0.5

        def yv(v):
            return mid - (float(v) / self.SCOPE_MAX) * half

        float_mode = bool(getattr(self.mw.engine, "float_mode", False))
        float_ok = float_mode and bool(
            getattr(self.mw.engine, "output_is_float", True))
        # The level that will actually clip this output path, if any.
        hard_ceiling = None if float_ok else (1.0 if float_mode else self.LIMIT)
        # In clip mode the pre-clamp trace is meaningful even with a float
        # output, because the limiter itself truncates.
        ceiling_for_marks = hard_ceiling

        # Extended-range tint: neutral when float headroom is real, warning
        # colour only when this path will truncate above the ceiling.
        zone_from = hard_ceiling if hard_ceiling is not None else 1.0
        zone = QColor("#ff9500" if hard_ceiling is not None else "#8e8e93")
        zone.setAlpha(10 if not is_light else 8)
        p.setPen(Qt.NoPen)
        p.setBrush(zone)
        p.drawRect(QRectF(x0, yv(self.SCOPE_MAX), side,
                          yv(zone_from) - yv(self.SCOPE_MAX)))
        p.drawRect(QRectF(x0, yv(-zone_from), side,
                          yv(-self.SCOPE_MAX) - yv(-zone_from)))

        def ref(v, color, alpha, style, width):
            c = QColor(color)
            c.setAlpha(alpha)
            p.setPen(QPen(c, width, style))
            p.drawLine(QPointF(x0, yv(v)), QPointF(x0 + side, yv(v)))

        top_col = "#ff9500" if ceiling_for_marks is not None else "#8e8e93"
        ref(self.SCOPE_MAX, top_col, 170, Qt.DashLine, 1.0)
        ref(1.0, "#ff453a" if ceiling_for_marks is not None else "#8e8e93",
            200 if ceiling_for_marks is not None else 130, Qt.SolidLine, 1.1)
        if not float_mode:
            ref(self.LIMIT, "#ff9500", 190, Qt.DashLine, 1.0)
        ref(-1.0, "#ff453a" if ceiling_for_marks is not None else "#8e8e93",
            200 if ceiling_for_marks is not None else 130, Qt.SolidLine, 1.1)

        clip_rect = QRectF(x0, top, side, side)

        def draw_env(sig, color, fill_alpha, line_w, line_alpha=255):
            if sig is None or sig.size < 2:
                return
            n = sig.size
            cols = max(32, min(int(side), 220))
            idx = (np.arange(cols + 1, dtype=np.int64) * n) // cols
            tp, bp = [], []
            for c in range(cols):
                seg = sig[idx[c]:idx[c + 1]]
                if seg.size == 0:
                    continue
                hi = float(seg.max())
                lo = float(seg.min())
                px = x0 + (c + 0.5) * side / cols
                tp.append(QPointF(px, max(top, min(bottom, yv(hi)))))
                bp.append(QPointF(px, max(top, min(bottom, yv(lo)))))
            if not tp:
                return
            p.save()
            p.setClipRect(clip_rect)
            poly = QPolygonF(tp + bp[::-1])
            fill = QColor(color)
            fill.setAlpha(fill_alpha)
            p.setBrush(fill if fill_alpha else Qt.NoBrush)
            pen = QColor(color)
            pen.setAlpha(line_alpha)
            p.setPen(QPen(pen, line_w))
            p.drawPolygon(poly)
            p.restore()

        if float_mode:
            draw_env(self._pre, accent, 60, 1.1)
        else:
            draw_env(self._pre, "#ff9500", 42, 1.0)
            if self._post is not None:
                draw_env(self._post, accent, 0, 1.2)

        # Peak dots linger briefly so fast transients stay readable.
        now = time.perf_counter()
        p.setPen(Qt.NoPen)
        for dx, dv, born in self._dots:
            age = now - born
            if age > self.DOT_TTL:
                continue
            fade = max(0.15, 1.0 - age / self.DOT_TTL)
            over = ceiling_for_marks is not None and abs(dv) > ceiling_for_marks
            if over:
                c = QColor("#ff453a" if not float_mode else "#ff9500")
            else:
                c = QColor("#161618" if is_light else "#f2f4f8")
            c.setAlpha(int(40 + 195 * fade))
            px = x0 + max(0.0, min(1.0, dx)) * side
            py = max(top, min(bottom, yv(dv)))
            r = 2.0 + 1.2 * fade
            p.setBrush(c)
            p.drawEllipse(QPointF(px, py), r, r)

        # Header.
        p.setPen(fg)
        p.setFont(QFont(".AppleSystemUIFont", 11, QFont.Bold))
        p.drawText(QPointF(10, 17), "Peaks")
        db = 20.0 * np.log10(max(self._peak, 1e-9))
        if self._peak > 1.0 and ceiling_for_marks is not None:
            col = "#ff9500" if float_mode else "#ff3b30"
            txt = f"+{db:.1f} dB"
        else:
            col = "#34c759"
            txt = f"{db:.1f} dB"
        p.setPen(QColor(col))
        p.setFont(QFont(".AppleSystemUIFont", 10, QFont.Bold))
        tw = p.fontMetrics().horizontalAdvance(txt)
        p.drawText(QPointF(w - 10 - tw, 17), txt)

        # Tiny scale tags.
        p.setFont(QFont(".AppleSystemUIFont", 8, QFont.Bold))
        tcol = QColor("#ff453a" if ceiling_for_marks is not None else "#8e8e93")
        tcol.setAlpha(210 if ceiling_for_marks is not None else 150)
        p.setPen(tcol)
        p.drawText(QPointF(x0 + 2, yv(1.0) - 3), "0 dBFS")
        tcol2 = QColor(top_col)
        tcol2.setAlpha(170)
        p.setPen(tcol2)
        tag = "+6 dB 32f"
        tw2 = p.fontMetrics().horizontalAdvance(tag)
        p.drawText(QPointF(x0 + side - tw2 - 2, top + 10), tag)

        gain = float(getattr(self.mw.engine, "output_makeup_gain", 1.0))
        vol = float(getattr(self.mw.engine, "volume", 1.0))
        gdb = 20.0 * np.log10(gain) if gain > 1e-9 else -120.0
        vdb = 20.0 * np.log10(vol) if vol > 1e-9 else -120.0
        mode = "32f" if float_ok else ("DAC int" if float_mode else "clip")
        p.setPen(sub)
        p.setFont(QFont(".AppleSystemUIFont", 8))
        p.drawText(QPointF(10, h - 5),
                   f"gain {gdb:+.1f}  vol {vdb:+.1f}  {mode}")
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

