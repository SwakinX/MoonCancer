# coding:utf-8
"""可拖动滚动区域组件 - 支持平滑惯性滚动"""
from collections import deque
from qfluentwidgets import ScrollArea
import time
from PySide6.QtCore import Qt, QPoint, QPropertyAnimation, QEasingCurve
from PySide6.QtGui import QMouseEvent


class DraggableScrollArea(ScrollArea):
    """支持鼠标拖动滚动的 ScrollArea，带有平滑惯性效果"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._dragging = False
        self._start_pos = QPoint()
        self._start_scroll_pos = QPoint()
        self._velocity = QPoint(0, 0)
        self._pos_history = deque(maxlen=5)
        self.setViewportMargins(0, 0, 0, 0)

        self._h_anim = QPropertyAnimation(self.horizontalScrollBar(), b"value")
        self._v_anim = QPropertyAnimation(self.verticalScrollBar(), b"value")
        for anim in (self._h_anim, self._v_anim):
            anim.setEasingCurve(QEasingCurve.OutCubic)
            anim.setDuration(300)

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.LeftButton:
            self._dragging = True
            self._start_pos = event.globalPosition().toPoint()
            self._start_scroll_pos = QPoint(
                self.horizontalScrollBar().value(),
                self.verticalScrollBar().value()
            )
            self._pos_history.clear()
            self._pos_history.append((self._start_pos, int(time.time() * 1000)))
            self._velocity = QPoint(0, 0)
            self._h_anim.stop()
            self._v_anim.stop()
            event.accept()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent):
        if self._dragging and event.buttons() & Qt.LeftButton:
            pos = event.globalPosition().toPoint()
            self._pos_history.append((pos, int(time.time() * 1000)))
            delta = self._start_pos - pos
            self.horizontalScrollBar().setValue(
                self._start_scroll_pos.x() + delta.x()
            )
            self.verticalScrollBar().setValue(
                self._start_scroll_pos.y() + delta.y()
            )
            event.accept()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent):
        if event.button() == Qt.LeftButton and self._dragging:
            self._dragging = False
            self._velocity = self._calc_velocity()
            self._start_inertial_scroll()
            event.accept()
        super().mouseReleaseEvent(event)

    def _calc_velocity(self):
        """根据最近的鼠标移动计算速度"""
        if len(self._pos_history) < 2:
            return QPoint(0, 0)
        (pos1, t1), (pos2, t2) = list(self._pos_history)[-2:]
        dt = max(t2 - t1, 1)
        vx = (pos2.x() - pos1.x()) * 1000 / dt
        vy = (pos2.y() - pos1.y()) * 1000 / dt
        return QPoint(int(vx), int(vy))

    def _start_inertial_scroll(self):
        """启动惯性滚动动画"""
        min_speed = 50
        h_bar = self.horizontalScrollBar()
        v_bar = self.verticalScrollBar()

        if abs(self._velocity.x()) > min_speed:
            target_x = h_bar.value() - int(self._velocity.x() * 2)
            target_x = max(h_bar.minimum(), min(h_bar.maximum(), target_x))
            self._h_anim.setStartValue(h_bar.value())
            self._h_anim.setEndValue(target_x)
            self._h_anim.setDuration(400)
            self._h_anim.setEasingCurve(QEasingCurve.OutCubic)
            self._h_anim.start()

        if abs(self._velocity.y()) > min_speed:
            target_y = v_bar.value() - int(self._velocity.y() * 2)
            target_y = max(v_bar.minimum(), min(v_bar.maximum(), target_y))
            self._v_anim.setStartValue(v_bar.value())
            self._v_anim.setEndValue(target_y)
            self._v_anim.setDuration(400)
            self._v_anim.setEasingCurve(QEasingCurve.OutCubic)
            self._v_anim.start()
