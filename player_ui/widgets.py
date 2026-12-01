"""Widget primitives for REXA player.

Extracted from main.py. Keep imports lazy where possible.
"""
import pyqtgraph as pg
from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout,
                               QPushButton, QSlider, QLabel, QComboBox, QListWidget,
                               QStyledItemDelegate, QStyle, QStyleOptionViewItem,
                               QAbstractItemView, QSizePolicy)
from PySide6.QtCore import Qt, QTimer, Signal, QObject, QSize, QRect, QPointF, QPoint
from PySide6.QtGui import QColor, QPainter, QPainterPath, QFont, QLinearGradient, QPen, QPalette

from utils import is_light_surface

class ResetSlider(QSlider):
    def __init__(self, default_value, orientation, parent=None):
        super().__init__(orientation, parent)
        self.default_value = default_value

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.setValue(self.default_value)
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

class SystemSyncLabel(QLabel):
    systemSyncRequested = Signal()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.systemSyncRequested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

class SystemSyncSlider(ResetSlider):
    systemSyncRequested = Signal()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.systemSyncRequested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

class ClickSeekSlider(QSlider):
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.width() > 0:
            ratio = max(0.0, min(1.0, event.position().x() / float(self.width())))
            val = int(round(self.minimum() + ratio * (self.maximum() - self.minimum())))
            self.setValue(val)
            self.sliderMoved.emit(val)
            event.accept()
        super().mousePressEvent(event)

class DeviceComboBox(QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.refresh_callback = None

    def showPopup(self):
        if self.refresh_callback:
            self.refresh_callback()
        super().showPopup()

class RightClickPushButton(QPushButton):
    rightClicked = Signal()
    def mousePressEvent(self, event):
        if event.button() == Qt.RightButton:
            self.rightClicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


class MarqueeLabel(QLabel):
    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self.setMouseTracking(True)
        from PySide6.QtWidgets import QSizePolicy
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._hovered = False
        self._offset = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._step)

    def setText(self, text):
        super().setText(text)
        self._offset = 0.0
        self.update()

    def enterEvent(self, event):
        self._hovered = True
        self._offset = 0.0
        self._timer.start()
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._offset = 0.0
        self._timer.stop()
        self.update()
        super().leaveEvent(event)

    def _step(self):
        if not self._hovered:
            self._timer.stop()
            return
        self._offset += 1.5
        self.update()

    def paintEvent(self, event):
        text = self.text()
        if not text:
            return
        painter = QPainter(self)
        painter.setFont(self.font())
        painter.setPen(self.palette().color(QPalette.WindowText))
        rect = self.contentsRect()
        tw = painter.fontMetrics().horizontalAdvance(text)
        if self._hovered and tw > rect.width():
            painter.setClipRect(rect)
            gap = 60
            total = tw + gap
            off = self._offset % total
            x1 = rect.left() - off
            x2 = x1 + total
            painter.drawText(int(x1), rect.top(), int(tw), rect.height(), Qt.AlignVCenter | Qt.AlignLeft, text)
            painter.drawText(int(x2), rect.top(), int(tw), rect.height(), Qt.AlignVCenter | Qt.AlignLeft, text)
        else:
            elided = painter.fontMetrics().elidedText(text, Qt.ElideRight, rect.width())
            painter.drawText(rect, Qt.AlignVCenter | Qt.AlignLeft, elided)
        painter.end()

class MarqueeDelegate(QStyledItemDelegate):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._hover_index = None
        self._offset = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(16) # 60 FPS
        self._timer.timeout.connect(self._scroll_step)

    def sizeHint(self, option, index):
        data = index.data(Qt.UserRole)
        if isinstance(data, dict) and data.get("_is_header"):
            return QSize(100, 56)
        return QSize(100, 36)

    def set_hover(self, index):
        if self._hover_index != index:
            self._hover_index = index
            self._offset = 0.0
            self._timer.stop()
            if self._hover_index is not None:
                self._timer.start()
            if self.parent():
                self.parent().viewport().update()

    def _scroll_step(self):
        if self._hover_index is None:
            self._timer.stop()
            return
        self._offset += 1.5
        if self.parent():
            self.parent().viewport().update()

    def paint(self, painter, option, index):
        data = index.data(Qt.UserRole)
        if isinstance(data, dict) and data.get("_is_header"):
            from PySide6.QtGui import QFont, QPainterPath, QPen
            painter.save()
            painter.setRenderHint(QPainter.Antialiasing, True)
            mw = self.parent().window() if self.parent() else None
            is_light = is_light_surface(
                getattr(mw, 'current_theme', 'classic'),
                getattr(mw, 'glass_appearance', 'dark'))
            r = option.rect
            painter.setPen(QPen(QColor(0, 0, 0, 28) if is_light else QColor(255, 255, 255, 28), 1))
            painter.drawLine(r.left() + 8, r.top() + 3, r.right() - 8, r.top() + 3)

            cov_rect = r.adjusted(8, 8, 0, -4)
            cov_rect.setWidth(44)
            cov_rect.setHeight(44)
            pm = mw._get_mini_cover_async(data.get("sample_path", "")) if (mw and hasattr(mw, "_get_mini_cover_async")) else None
            clip = QPainterPath()
            clip.addRoundedRect(cov_rect, 7, 7)
            painter.setClipPath(clip)
            if pm is not None and not pm.isNull():
                painter.drawPixmap(cov_rect, pm)
            else:
                painter.fillRect(cov_rect, QColor(0, 0, 0, 35) if is_light else QColor(255, 255, 255, 22))
            painter.setClipping(False)

            tx = cov_rect.right() + 10
            tw = max(40, r.right() - tx - 56)
            fg = QColor("#161618" if is_light else "#f2f4f8")
            sub = QColor("#636366" if is_light else "#9ca3af")
            painter.setPen(fg)
            painter.setFont(QFont(".AppleSystemUIFont", 12, QFont.Bold))
            el_art = painter.fontMetrics().elidedText(data.get("artist", "Unknown Artist"), Qt.ElideRight, tw)
            painter.drawText(tx, r.top() + 8, tw, 20, Qt.AlignVCenter | Qt.AlignLeft, el_art)

            painter.setPen(sub)
            painter.setFont(QFont(".AppleSystemUIFont", 11))
            el_alb = painter.fontMetrics().elidedText(data.get("album", "Unknown Album"), Qt.ElideRight, tw)
            painter.drawText(tx, r.top() + 28, tw, 18, Qt.AlignVCenter | Qt.AlignLeft, el_alb)

            cnt_txt = f"{data.get('count', 0)} trk"
            painter.drawText(r.right() - 52, r.top() + 8, 44, 20, Qt.AlignVCenter | Qt.AlignRight, cnt_txt)
            painter.restore()
            return

        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        
        # Empty text so the native painter draws only the background/selection
        opt.text = "" 
        
        widget = opt.widget
        style = widget.style() if widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, widget)
        
        if not text:
            return

        mw = self.parent().window() if self.parent() else None
        group_idx = mw.combo_group.currentIndex() if (mw and hasattr(mw, "combo_group")) else 0
        if group_idx not in (3, 4) and isinstance(data, dict) and data.get("path") and hasattr(mw, "_get_mini_cover_async"):
            pm = mw._get_mini_cover_async(data["path"])
            if pm is not None and not pm.isNull():
                from PySide6.QtGui import QPainterPath, QLinearGradient
                painter.save()
                painter.setRenderHint(QPainter.Antialiasing, True)
                bg_r = option.rect.adjusted(2, 2, -2, -2)
                clip = QPainterPath()
                clip.addRoundedRect(bg_r, 8, 8)
                painter.setClipPath(clip)
                # Horizontal middle crop of cover stretched across the row at subtle opacity
                src_h = max(8, int(pm.height() * 0.34))
                src_y = (pm.height() - src_h) // 2
                painter.setOpacity(0.16 if not bool(option.state & QStyle.State_Selected) else 0.12)
                painter.drawPixmap(bg_r, pm, pm.rect().adjusted(0, src_y, 0, -(pm.height() - src_y - src_h)))
                is_light = is_light_surface(
                    getattr(mw, 'current_theme', 'classic'),
                    getattr(mw, 'glass_appearance', 'dark'))
                grad = QLinearGradient(bg_r.left(), 0, bg_r.right(), 0)
                base_c = QColor(255, 255, 255, 165) if is_light else QColor(18, 20, 26, 175)
                edge_c = QColor(255, 255, 255, 55) if is_light else QColor(18, 20, 26, 65)
                grad.setColorAt(0.0, base_c)
                grad.setColorAt(0.65, edge_c)
                grad.setColorAt(1.0, base_c)
                painter.setOpacity(1.0)
                painter.fillRect(bg_r, grad)
                painter.restore()
            
        painter.save()
        text_rect = option.rect.adjusted(8, 0, -8, 0)
        text_width = painter.fontMetrics().horizontalAdvance(text)
        
        is_selected = bool(option.state & QStyle.State_Selected)
        if is_selected:
            accent = getattr(self.parent().window(), 'current_accent', '#0a84ff')
            try:
                h = accent.lstrip('#')
                ar, ag, ab = tuple(int(h[i:i+2], 16) for i in (0, 2, 4))
                brightness = (ar * 299 + ag * 587 + ab * 114) / 1000
                painter.setPen(QColor("#000000") if brightness > 160 else QColor("#ffffff"))
            except Exception:
                painter.setPen(QColor("#ffffff"))
        else:
            is_light = is_light_surface(
                getattr(mw, 'current_theme', 'classic'),
                getattr(mw, 'glass_appearance', 'dark'))
            painter.setPen(QColor("#1c1c1e") if is_light else QColor("#eef2f8"))
            
        try:
            if self._hover_index == index and text_width > text_rect.width():
                painter.setClipRect(text_rect)
                gap = 60 
                total_width = text_width + gap
                offset = self._offset % total_width
                
                x1 = text_rect.left() - offset
                x2 = x1 + total_width
                
                # Use the (x, y, w, h) overload to avoid needing the QRect import entirely
                painter.drawText(int(x1), text_rect.top(), int(text_width), text_rect.height(), Qt.AlignVCenter | Qt.AlignLeft, text)
                painter.drawText(int(x2), text_rect.top(), int(text_width), text_rect.height(), Qt.AlignVCenter | Qt.AlignLeft, text)
            else:
                elided = painter.fontMetrics().elidedText(text, Qt.ElideRight, text_rect.width())
                painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, elided)
        finally:
            painter.restore()

class MarqueeListWidget(QListWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self._delegate = MarqueeDelegate(self)
        self.setItemDelegate(self._delegate)
        
        # Make the list completely transparent
        self.setStyleSheet("QListWidget { background: transparent; border: none; }")
        self.viewport().setAutoFillBackground(False)
        self.viewport().setStyleSheet("background: transparent;")
        
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.verticalScrollBar().valueChanged.connect(self.viewport().update)

    def mouseMoveEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        self._delegate.set_hover(index if index.isValid() else None)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._delegate.set_hover(None)
        super().leaveEvent(event)

class HoverPlotWidget(pg.PlotWidget):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.legend = None
        self.viewport().setMouseTracking(True)

    def mouseMoveEvent(self, event):
        if self.legend:
            # Map the mouse position to the scene to see if it's inside the legend's box
            scene_pos = self.mapToScene(event.position().toPoint())
            if self.legend.sceneBoundingRect().contains(scene_pos):
                self.legend.setOpacity(1.0)
            else:
                self.legend.setOpacity(0.1) # Almost transparent
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self.legend:
            self.legend.setOpacity(0.1)
        super().leaveEvent(event)

