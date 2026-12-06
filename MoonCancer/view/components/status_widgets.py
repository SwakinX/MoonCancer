# coding:utf-8
"""日志坞底条组件：任务失败指示灯。

由 LogPanel（底部日志坞）组合使用：收起态即状态栏（仅底条，最新日志由
LogPanel 内嵌的 AnsiColorTextEdit 文本框直接展示）；任务情况由右下角浮动任务条承担。
"""
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget
from qfluentwidgets import isDarkTheme

STRIP_HEIGHT = 34


def separator_pen():
    """明暗主题通用的 1px 分隔线画笔（半透明黑/白，与云母/主题背景融合）"""
    return QColor(255, 255, 255, 25) if isDarkTheme() else QColor(0, 0, 0, 20)


class NavSeparator(QWidget):
    """导航栏与内容区之间的 1px 竖向分隔线（贯穿标题栏以下全高，
    与状态栏左缘分隔线连成一体，明确区分侧边栏与内容区）"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(1)

    def paintEvent(self, e):
        painter = QPainter(self)
        painter.setPen(separator_pen())
        painter.drawLine(0, 0, 0, self.height())
        painter.end()


class ErrorChip(QWidget):
    """任务失败指示灯：红点 + 失败配置数，悬停显示明细，点击跳转该配置日志 tab"""

    clicked = Signal(str)  # 携带最早失败的配置名

    def __init__(self, parent=None):
        super().__init__(parent)
        self._errors = {}  # 配置名 -> 简述
        self.setFixedHeight(22)
        self.setCursor(Qt.PointingHandCursor)
        self.hide()

    def addError(self, config: str, msg: str):
        self._errors[config] = msg
        self._refresh()

    def clearConfig(self, config: str):
        if self._errors.pop(config, None) is not None:
            self._refresh()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self._errors:
            config = next(iter(self._errors))
            self.clearConfig(config)
            self.clicked.emit(config)
        super().mousePressEvent(e)

    def _refresh(self):
        self.setVisible(bool(self._errors))
        if self._errors:
            fm = self.fontMetrics()
            self.setFixedWidth(18 + fm.horizontalAdvance(str(len(self._errors))) + 8)
            self.setToolTip('\n'.join(f'[{c}] {m}' for c, m in self._errors.items()))
        self.update()

    def paintEvent(self, e):
        if not self._errors:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        red = QColor(232, 17, 35)
        # 红点
        painter.setPen(Qt.NoPen)
        painter.setBrush(red)
        painter.drawEllipse(3, self.height() // 2 - 4, 8, 8)
        # 失败配置数
        fm = self.fontMetrics()
        y = (self.height() + fm.ascent() - fm.descent()) // 2
        painter.setPen(red)
        painter.drawText(15, y, str(len(self._errors)))
        painter.end()
