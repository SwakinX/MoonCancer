# coding:utf-8
"""底部日志坞（VSCode 风格）：状态栏与日志面板一体的常驻控件。

- 收起态即状态栏：底条显示错误指示灯 + 最新一条日志 + 开合按钮（34px）
- 展开后向上生长为完整日志窗口（拖拽条 + tab 头 + 日志页），底条保留为
  面板底栏，最大化时占满整个页面区
- 固定项"主日志"显示全部日志（带 [配置名] 前缀）；其余配置页由用户手动打开，
  打开与否不影响日志接收：logSignalFor 到达时即懒创建页面后台静默累积
- 高度全部由 maximumHeight 驱动（布局引擎不响应兄弟项 minimum 增长）
"""
from typing import Callable

import os

from PySide6.QtCore import Qt, QEvent, QObject, QEasingCurve, QTimer, QPropertyAnimation, QRegularExpression, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QMouseEvent, QPainter, QPaintEvent, QResizeEvent, QTextCharFormat, QTextCursor, QTextOption
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget
from qfluentwidgets import (Action, FluentStyleSheet, MenuAnimationType, PlainTextEdit,
                            RoundMenu, TabBar, TabCloseButtonDisplayMode,
                            TransparentToolButton, isDarkTheme, qconfig)
from qfluentwidgets import FluentIcon as FIF

from common.config import get_config_list, cfgGUI
from common.logger import log_dir, safe_config_name
from common.signal import signal
from scripts.task.service import task_service
from common.style_sheet import StyleSheet
from .status_widgets import ErrorChip, STRIP_HEIGHT, separator_pen

MAIN_TAB_KEY = 'main'
HALF_HEIGHT = 320            # 展开态总高（无底条），可拖拽调整
MIN_HALF_HEIGHT = 150
DRAG_GRIP_HEIGHT = 4

# ANSI 基础前景色码 → 颜色：'\x1b[3Xm' 与加亮变体 '\x1b[3X;2;255;255;255m' 共用
ANSI_FOREGROUND = {
    '31': QColor(219, 95, 86),    # 红
    '32': QColor(146, 214, 158),  # 绿
    '33': QColor(222, 176, 122),  # 黄
    '34': QColor(97, 175, 239),   # 蓝
    '35': QColor(202, 166, 237),  # 紫
    '36': QColor(97, 214, 214),   # 青（<%(name)s> 名称部分）
    '37': QColor(200, 200, 200),  # 白/灰
}


class _StripWidget(QWidget):
    """日志坞常驻底条：绘制与展开主体的分隔线"""

    def paintEvent(self, e: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setPen(separator_pen())
        painter.drawLine(0, 0, self.width(), 0)
        painter.end()


class _DragGrip(QWidget):
    """面板顶部拖拽条：上下拖动调整面板高度（最大化状态下禁用）"""

    def __init__(self, panel: 'LogPanel') -> None:
        super().__init__(panel)
        self._panel = panel
        self._pressGlobalY = None
        self._startHeight = 0
        self.setFixedHeight(DRAG_GRIP_HEIGHT)
        self.setCursor(Qt.SizeVerCursor)

    def mousePressEvent(self, e: QMouseEvent) -> None:
        if e.button() == Qt.LeftButton:
            if self._panel.maximized:
                self._panel.exitMaximizeForDrag()
            self._pressGlobalY = e.globalPosition().y()
            self._startHeight = self._panel.height()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        if self._pressGlobalY is not None:
            dy = self._pressGlobalY - e.globalPosition().y()
            self._panel.applyDragHeight(self._startHeight + dy)
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:
        self._pressGlobalY = None
        self._panel.persistHeight()
        super().mouseReleaseEvent(e)


class AnsiColorTextEdit(PlainTextEdit):
    """支持ANSI颜色代码的文本框；follow=True 时追加后跟随底部，否则保持当前视口"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setMaximumBlockCount(1000)
        self.follow = True
        self._appending = False  # 追加中标记：区分程序滚动与用户上翻
        # 隐藏 EditLayer 以避免绘制冲突
        self.layer.setVisible(False)

    @property
    def appending(self) -> bool:
        """只读：是否正在程序追加（外部据此忽略程序滚动事件）"""
        return self._appending

    def appendPlainText(self, text: str) -> None:
        """重写appendPlainText方法：处理ANSI颜色代码，且文档末尾不产生空块
        （换行分割在追加内容之前，最后一个块始终是最后一条正文）"""
        text = text.rstrip('\n')
        if not text:
            return
        self._appending = True
        try:
            # 用独立光标追加，不打扰用户当前视图/选区
            cursor = QTextCursor(self.document())
            cursor.movePosition(QTextCursor.End)

            # 文档非空时先换行分割出新块（而不是在末尾补换行）
            doc = self.document()
            if doc.blockCount() > 1 or doc.firstBlock().length() > 1:
                cursor.insertText('\n')

            ansi_escape = QRegularExpression(r'\x1b\[[0-9;]*m')

            pos = 0
            match = ansi_escape.match(text)

            while match.hasMatch():
                plain_text = text[pos:match.capturedStart()]
                if plain_text:
                    cursor.insertText(plain_text)

                ansi_code = match.captured()
                self._applyAnsiFormat(cursor, ansi_code)

                pos = match.capturedEnd()
                match = ansi_escape.match(text, pos)

            if pos < len(text):
                cursor.insertText(text[pos:])

            if self.follow:
                cursor.movePosition(QTextCursor.End)
                self.setTextCursor(cursor)
                self.ensureCursorVisible()
        finally:
            self._appending = False

    def _applyAnsiFormat(self, cursor: QTextCursor, ansi_code: str) -> None:
        fmt = QTextCharFormat()

        if ansi_code == '\x1b[0m':
            pass  # 重置格式：新建的空 fmt 即默认样式
        elif ansi_code.startswith('\x1b[38;2;'):
            # RGB前景色
            parts = ansi_code.split(';')
            if len(parts) >= 5:
                fmt.setForeground(QColor(int(parts[2]), int(parts[3]), int(parts[4].rstrip('m'))))
        elif ansi_code.startswith('\x1b[48;2;'):
            # RGB背景色
            parts = ansi_code.split(';')
            if len(parts) >= 5:
                fmt.setBackground(QColor(int(parts[2]), int(parts[3]), int(parts[4].rstrip('m'))))
        else:
            # 基础色码查表（含加亮变体）；未识别的色码保持默认样式
            body = ansi_code.removeprefix('\x1b[').removesuffix('m')
            color = ANSI_FOREGROUND.get(body.split(';', 1)[0]) if body.startswith('3') else None
            if color is not None:
                fmt.setForeground(color)
        cursor.setCharFormat(fmt)


class LogPanel(QWidget):
    """底部日志坞：收起态即状态栏（底条），展开后为完整日志窗口

    - 底条常驻：错误指示灯 + 最新一条日志 + 开合按钮
    - 展开主体：拖拽条 + tab 头（主日志/配置页）+ 日志页，收起时隐藏
    - 固定"主日志"页 + 用户手动打开的配置页（后台静默累积日志）"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ani = None
        self._ani_hooked = False
        self._maximized = False
        self._expanded = False  # False=收起（仅底条），True=展开
        self._squeeze = None  # 挤压目标（主窗口页面栈）
        self._scrollAni = None  # 收起态最新日志的滚动动画
        self._halfHeight = HALF_HEIGHT  # 展开态总高（含底条），可拖拽调整
        self._unread = set()  # 有新日志未查看的 tab（routeKey）
        # 配置名 -> AnsiColorTextEdit（无论 tab 是否打开都接收日志，会话期内保留）
        self._pages = {}

        # 垂直 Ignored：实际高度由 maximumHeight 决定，动画只驱动这一个属性
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Ignored)
        self.vBoxLayout = QVBoxLayout(self)
        self.vBoxLayout.setContentsMargins(0, 0, 0, 0)
        self.vBoxLayout.setSpacing(0)

        self.__initBody()
        self.__initStrip()
        self.setMaximumHeight(STRIP_HEIGHT)
        self._syncSqueeze()

        signal.logSignal.connect(self._appendMainLog)
        signal.logSignalFor.connect(self._appendConfigLog)

    def __initBody(self) -> None:
        """展开态主体：拖拽条 + tab 头 + 日志页（收起时隐藏）"""
        self.body = QWidget(self)
        self.bodyLayout = QVBoxLayout(self.body)
        # 展开态四周留白，让日志文本框自带的边框完整可见（底条贴边不参与）
        self.bodyLayout.setContentsMargins(10, 0, 10, 10)
        self.bodyLayout.setSpacing(0)
        self.__initGrip()
        self.__initHeader()
        self.__initStacked()
        self.body.hide()
        self.vBoxLayout.addWidget(self.body, 1)

    def __initGrip(self) -> None:
        self.grip = _DragGrip(self)
        self.bodyLayout.addWidget(self.grip)

    def __initHeader(self) -> None:
        self.header = QWidget(self.body)
        self.header.setFixedHeight(42)
        self.headerLayout = QHBoxLayout(self.header)
        self.headerLayout.setContentsMargins(8, 4, 8, 4)
        self.headerLayout.setSpacing(4)

        self.tabBar = TabBar(self.header)
        self.tabBar.setTabMaximumWidth(180)
        self.tabBar.setTabMinimumWidth(90)
        self.tabBar.currentChanged.connect(self._onTabChanged)
        self.tabBar.tabCloseRequested.connect(self._onTabCloseRequested)
        # 打开配置日志：直接使用 TabBar 自带的加号
        self.tabBar.setAddButtonVisible(True)
        self.tabBar.tabAddRequested.connect(self._showOpenMenu)
        # 固定"主日志"项，不显示关闭按钮
        self.tabBar.addTab(MAIN_TAB_KEY, self.tr('主日志'))
        self.tabBar.items[0].setCloseButtonDisplayMode(TabCloseButtonDisplayMode.NEVER)
        # 选中态背景与配置 tab 一致，使用主题色并随主题色设置联动
        self._applyTabSelectedColor()
        self._refreshTabTextColors()
        cfgGUI.themeColorChanged.connect(self._applyTabSelectedColor)

        self.maxBtn = TransparentToolButton(FIF.CARE_UP_SOLID, self.header)
        self.maxBtn.setToolTip(self.tr('最大化'))
        self.maxBtn.clicked.connect(self.toggleMaximized)

        self.minBtn = TransparentToolButton(FIF.REMOVE, self.header)
        self.minBtn.setToolTip(self.tr('最小化'))
        self.minBtn.clicked.connect(self.collapse)

        self.clearBtn = TransparentToolButton(FIF.DELETE, self.header)
        self.clearBtn.setToolTip(self.tr('清空当前日志'))
        self.clearBtn.clicked.connect(self._clearCurrentPage)

        self.folderBtn = TransparentToolButton(FIF.FOLDER, self.header)
        self.folderBtn.setToolTip(self.tr('打开日志目录'))
        self.folderBtn.clicked.connect(self._openLogDir)

        self.headerLayout.addWidget(self.tabBar, 1)
        self.headerLayout.addWidget(self.clearBtn, 0, Qt.AlignVCenter)
        self.headerLayout.addWidget(self.folderBtn, 0, Qt.AlignVCenter)
        self.headerLayout.addWidget(self.maxBtn, 0, Qt.AlignVCenter)
        self.headerLayout.addWidget(self.minBtn, 0, Qt.AlignVCenter)

        self.bodyLayout.addWidget(self.header)

    def __initStacked(self) -> None:
        self.stacked = QStackedWidget(self.body)
        self.bodyLayout.addWidget(self.stacked, 1)

    def __initStrip(self) -> None:
        """收起态底条（即状态栏）：错误指示灯 + 主日志文本框 + 展开按钮"""
        self.strip = _StripWidget(self)
        self.strip.setFixedHeight(STRIP_HEIGHT)
        self.stripLayout = QHBoxLayout(self.strip)
        self.stripLayout.setContentsMargins(12, 0, 12, 0)
        self.stripLayout.setSpacing(8)

        self.errorChip = ErrorChip(self.strip)
        # 点击错误指示灯：展开面板并跳到该配置的日志 tab
        self.errorChip.clicked.connect(self._openConfigTab)
        signal.task_error_for.connect(self.errorChip.addError)
        task_service.submitted.connect(self._onTaskStarted)

        # 主日志文本框：收起时放进底条（单行迷你视口），展开时移回页面栈，
        # 全程同一个对象，文档内容与彩色渲染连续
        self.logEdit = AnsiColorTextEdit(self.strip)
        self._applyEditorStyleSheet()
        self._applyEditorCollapsed()
        self.logEdit.verticalScrollBar().valueChanged.connect(
            lambda value: self._onPageScrolled(self.logEdit))
        # 主题切换后 qfluentwidgets 会重写控件样式表，需再覆盖一次
        qconfig.themeChanged.connect(
            lambda: QTimer.singleShot(0, self._applyEditorStyleSheet))
        qconfig.themeChanged.connect(
            lambda: QTimer.singleShot(0, self._refreshTabTextColors))

        self.toggleBtn = TransparentToolButton(FIF.MENU, self.strip)
        self.toggleBtn.setToolTip(self.tr('展开日志'))
        self.toggleBtn.clicked.connect(self.toggle)

        self.stripLayout.addWidget(self.errorChip, 0, Qt.AlignVCenter)
        self.stripLayout.addWidget(self.logEdit, 1)
        self.stripLayout.addWidget(self.toggleBtn, 0, Qt.AlignVCenter)
        # 收起态吞掉文本框的全部鼠标交互（拖选/滚轮会改变显示）
        self.logEdit.viewport().installEventFilter(self)
        self.logEdit.installEventFilter(self)

        self.vBoxLayout.addWidget(self.strip)

    def _applyTabSelectedColor(self) -> None:
        color = cfgGUI.themeColor.value
        self.tabBar.setTabSelectedBackgroundColor(color, color)

    def _refreshTabTextColors(self) -> None:
        """选中 tab 白字（主题色背景上），未选中随主题黑/白（与配置 tab 一致）"""
        normal = QColor(255, 255, 255) if isDarkTheme() else QColor(0, 0, 0)
        current = self.tabBar.currentIndex()
        for i in range(self.tabBar.count()):
            self.tabBar.setTabTextColor(
                i, QColor(255, 255, 255) if i == current else normal)

    def _applyEditorStyleSheet(self) -> None:
        """展开态应用组件默认 LINE_EDIT 样式（边框+背景）；
        收起态应用 log_dock.qss（融入底条，随主题切换明暗）"""
        if self._expanded:
            FluentStyleSheet.LINE_EDIT.apply(self.logEdit)
            return
        StyleSheet.LOG_DOCK.apply(self.logEdit)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        """收起态吞掉主日志文本框的全部鼠标交互（纯展示，防拖选/滚动/右键菜单）"""
        if (obj in (self.logEdit, self.logEdit.viewport()) and not self._expanded
                and event.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease,
                                     QEvent.MouseButtonDblClick, QEvent.MouseMove,
                                     QEvent.Wheel, QEvent.ContextMenu)):
            return True
        return super().eventFilter(obj, event)

    def _applyEditorCollapsed(self) -> None:
        """主日志文本框的收起形态：单行迷你视口（无 sizeHint 的控件需固定边距）"""
        ed = self.logEdit
        ed.follow = False  # 始终跟随最新一行，视口滚动由滑动动画接管
        ed.setWordWrapMode(QTextOption.WrapMode.NoWrap)
        ed.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        ed.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        ed.setTextInteractionFlags(Qt.NoTextInteraction)  # 纯展示，禁止拖选改变视口
        ed.document().setDocumentMargin(0)
        ed.setViewportMargins(4, self._tickerTopMargin(), 4, self._tickerBottomMargin())

    def _applyEditorExpanded(self) -> None:
        """主日志文本框的展开形态：常规日志页（边框背景 + 自动换行 + 滚动条）"""
        ed = self.logEdit
        ed.follow = True  # 展开即恢复跟随，随后由滚动位置全自动切换
        ed.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        ed.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        ed.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        ed.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        ed.document().setDocumentMargin(4)  # 恢复默认内边距

    def _tickerTopMargin(self) -> int:
        return max(0, (STRIP_HEIGHT - self.logEdit.fontMetrics().height()) // 2)

    def _tickerBottomMargin(self) -> int:
        lh = self.logEdit.fontMetrics().height()
        return max(0, STRIP_HEIGHT - lh - self._tickerTopMargin())

    def _placeChip(self) -> None:
        """错误指示灯换位：收起态在底条，展开态移入面板头部（始终可见）"""
        if self._expanded:
            self.stripLayout.removeWidget(self.errorChip)
            self.headerLayout.insertWidget(1, self.errorChip, 0, Qt.AlignVCenter)
        else:
            self.headerLayout.removeWidget(self.errorChip)
            self.stripLayout.insertWidget(0, self.errorChip, 0, Qt.AlignVCenter)

    def _onTaskStarted(self, task: str, task_name: str, parent: object) -> None:
        """任务重启清除该配置的错误指示（task 即触发任务的配置名）"""
        self.errorChip.clearConfig(task)

    # ---------------- 高度状态机 ----------------
    @property
    def maximized(self) -> bool:
        return self._maximized

    @property
    def expanded(self) -> bool:
        return self._expanded

    def _contentHeight(self) -> int:
        """面板可占满的内容列高度（父容器高度 − 布局顶边距 48）"""
        p = self.parentWidget()
        if p is None:
            return self._halfHeight
        lay = p.layout()
        m = lay.contentsMargins() if lay is not None else p.contentsMargins()
        return max(HALF_HEIGHT, p.height() - m.top() - m.bottom())

    def setSqueezeWidget(self, w: QWidget) -> None:
        """设置挤压目标（主窗口页面栈）：面板展开时同步压缩其 maximumHeight。

        Qt 布局引擎在此结构下不响应兄弟项 minimum 的增长（实测连窗口 resize
        重排都无效），但严格遵守 maximumHeight，故压缩只能走 maximum。"""
        self._squeeze = w
        self._syncSqueeze()

    def _syncSqueeze(self, dock_max: int | None = None) -> None:
        """按面板当前上限同步页面栈上限：stacked.max = 可用高 − 面板.max"""
        w = self._squeeze
        if w is None:
            return
        v = self.maximumHeight() if dock_max is None else dock_max
        w.setMaximumHeight(max(0, self._contentHeight() - v))

    def resizeEvent(self, e: QResizeEvent) -> None:
        super().resizeEvent(e)
        # 窗口尺寸变化时按当前上限重新同步页面栈（含最大化/展开状态）
        self._syncSqueeze()

    def _stopAni(self) -> None:
        """停掉进行中的动画；stop() 也会发射 finished，先断开旧回调避免弃用动画的收尾逻辑抢跑"""
        if self._ani is None:
            return
        if self._ani_hooked:
            self._ani.finished.disconnect()
        self._ani.stop()
        self._ani.deleteLater()
        self._ani = None

    def persistHeight(self) -> None:
        """拖拽结束后持久化展开态总高"""
        cfgGUI.set(cfgGUI.logDockHeight, self._halfHeight)

    def _expandHeight(self) -> int:
        """展开态动画目标高度：用户偏好按当前窗口夹取，
        避免高分辨率存高值、换低分辨率启动时把页面栈压没"""
        return max(MIN_HALF_HEIGHT, min(self._halfHeight, self._contentHeight()))

    def exitMaximizeForDrag(self) -> None:
        """最大化状态下开始拖拽：先退出最大化并把上限锚定到当前高度"""
        self._restoreFromMaximized()
        # 编辑框已在页面栈中，这里仅按当前 tab 重新对齐页面栈（避免与 tabBar 失同步）
        self._moveEditorToPanel()

    def restoreExpandedHeight(self) -> None:
        """重启后仅恢复上次展开的高度；面板始终以收起态（状态栏）启动"""
        self._halfHeight = max(MIN_HALF_HEIGHT, min(cfgGUI.logDockHeight.value, 2000))

    def applyDragHeight(self, height: int) -> None:
        """拖拽调整展开态总高（夹取到 [MIN_HALF_HEIGHT, 页面区高]），实时生效"""
        height = int(max(MIN_HALF_HEIGHT, min(self._contentHeight(), height)))
        self._halfHeight = height
        self._stopAni()
        if self._expanded and not self._maximized:
            self.setMaximumHeight(height)
            self._syncSqueeze(height)

    def _animateHeight(self, target: int, on_finished: Callable[[], None] | None = None) -> None:
        """动画过渡面板高度上限，每帧同步页面栈上限（无空档地互相挤压）"""
        self._stopAni()
        ani = QPropertyAnimation(self, b'maximumHeight', self)
        ani.setDuration(200)
        ani.setStartValue(self.maximumHeight())
        ani.setEndValue(max(0, target))
        ani.setEasingCurve(QEasingCurve.OutCubic)
        ani.valueChanged.connect(lambda v: self._syncSqueeze(int(v)))
        self._ani_hooked = on_finished is not None
        if on_finished is not None:
            ani.finished.connect(on_finished)
        self._ani = ani
        ani.start()

    def _moveEditorToPanel(self) -> None:
        """主日志文本框从底条移回页面栈（展开形态），页面栈跟随当前 tab，
        跟随开启时滚到底"""
        self._applyEditorExpanded()
        self._applyEditorStyleSheet()
        self.strip.hide()
        self.stacked.addWidget(self.logEdit)  # 从底条移入页面栈（同一对象）
        idx = self.tabBar.currentIndex()
        route_key = self.tabBar.items[idx].routeKey() if idx >= 0 else MAIN_TAB_KEY
        page = self.logEdit if route_key == MAIN_TAB_KEY else self._pages.get(route_key)
        if page is None:
            page = self._createPage(route_key)
        self.stacked.setCurrentWidget(page)
        if page.follow:
            # 文档重排是异步的，等布局落定再定位到底部
            QTimer.singleShot(0, lambda: page.verticalScrollBar().setValue(
                page.verticalScrollBar().maximum()))

    def _moveEditorToStrip(self) -> None:
        """主日志文本框从页面栈移回底条（收起形态），定位到最后一条正文"""
        self._applyEditorCollapsed()
        self._applyEditorStyleSheet()
        self.stacked.removeWidget(self.logEdit)  # removeWidget 会隐藏控件
        # 插到开合按钮之前，固定 [错误灯][日志框][按钮] 的顺序
        self.stripLayout.insertWidget(self.stripLayout.indexOf(self.toggleBtn),
                                      self.logEdit, 1)
        self.logEdit.show()
        # 文档重排是异步的（换行模式/边距变化），等布局落定再定位
        QTimer.singleShot(0, lambda: self._scrollTickerToLast(animate=False))

    def expand(self) -> None:
        """收起（仅底条） → 展开（主日志文本框移回页面栈，底条让位）"""
        if self._maximized:
            # 兜底复位（页面栈由动画帧同步，无需额外还原）
            self._maximized = False
            self._syncMaxButton()
        if self._expanded:
            return
        self._expanded = True
        self._placeChip()
        self._moveEditorToPanel()
        self.body.setVisible(True)
        self._animateHeight(self._expandHeight())
        # 展开后当前 tab 即为正在查看，清除未读
        if self.tabBar.currentIndex() >= 0:
            self._markRead(self.tabBar.items[self.tabBar.currentIndex()].routeKey())

    def collapse(self) -> None:
        """展开/最大化 → 收起（主日志文本框移回底条）；最大化时先退出最大化再收起"""
        if self._maximized:
            self._restoreFromMaximized()
        if not self._expanded:
            return
        self._expanded = False
        self._syncMaxButton()
        self._placeChip()
        self._moveEditorToStrip()
        self.strip.show()
        self._animateHeight(STRIP_HEIGHT, on_finished=self._finishCollapse)

    def _finishCollapse(self) -> None:
        self.body.hide()
        QTimer.singleShot(0, lambda: self._scrollTickerToLast(animate=False))
        self._syncSqueeze()

    def toggle(self) -> None:
        """底条开合按钮：收起↔展开"""
        if not self._expanded:
            self.expand()
        else:
            self.collapse()

    def toggleMaximized(self) -> None:
        if self._maximized:
            self._restoreFromMaximized()
            self._animateHeight(self._expandHeight())
        else:
            if not self._expanded:
                self._expanded = True
                self._placeChip()
                self._moveEditorToPanel()
                self.body.setVisible(True)
            self._maximized = True
            self._syncMaxButton()
            # 动画撑满（页面栈随帧被压缩到 0），结束后面板上限放开，
            # 窗口缩放时高度自动跟随
            self._animateHeight(self._contentHeight(),
                                on_finished=self._applyMaximized)

    def _applyMaximized(self) -> None:
        if self._maximized:
            self.setMaximumHeight(0xFFFFFF)
            self._syncSqueeze()

    def _restoreFromMaximized(self) -> None:
        """退出最大化：把面板上限锚定到当前实际高度，供动画收回落差"""
        self._maximized = False
        self._syncMaxButton()
        self.setMaximumHeight(self.height())
        self._syncSqueeze()

    def _syncMaxButton(self) -> None:
        if self._maximized:
            self.maxBtn.setIcon(FIF.CARE_DOWN_SOLID)
            self.maxBtn.setToolTip(self.tr('还原'))
        else:
            self.maxBtn.setIcon(FIF.CARE_UP_SOLID)
            self.maxBtn.setToolTip(self.tr('最大化'))
        # 最大化时拖拽条无意义，隐藏之
        self.grip.setVisible(self._expanded)

    # ---------------- 工具按钮 ----------------
    def _currentLogDir(self) -> str:
        """当前 tab 对应的日志目录：配置页为 logs/<配置>，主日志为 logs 根目录"""
        idx = self.tabBar.currentIndex()
        route_key = self.tabBar.items[idx].routeKey() if idx >= 0 else MAIN_TAB_KEY
        if route_key == MAIN_TAB_KEY:
            return os.path.abspath(log_dir)
        # 落盘目录用的是净化后的配置名（common.logger.safe_config_name），打开目录须用同一规则
        path = os.path.abspath(os.path.join(log_dir, safe_config_name(route_key)))
        return path if os.path.isdir(path) else os.path.abspath(log_dir)

    def _clearCurrentPage(self) -> None:
        """清空当前查看的日志页（仅清显示，磁盘日志文件不受影响）"""
        page = self.stacked.currentWidget()
        if page is not None:
            page.clear()

    def _openLogDir(self) -> None:
        path = self._currentLogDir()
        if os.path.isdir(path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    # ---------------- 日志接收 ----------------
    def _createPage(self, key: str) -> AnsiColorTextEdit:
        """创建配置日志页：纳入布局，滚动位置全自动管理跟随（上翻暂停/回底恢复）"""
        page = AnsiColorTextEdit(self.stacked)
        page.follow = True
        page.verticalScrollBar().valueChanged.connect(
            lambda value, pg=page: self._onPageScrolled(pg))
        self.stacked.addWidget(page)
        self._pages[key] = page
        return page

    def _scrollTickerToLast(self, animate: bool = True) -> None:
        """底条迷你视口定位到最后一行。

        滚动条单位是行且 max 即块数：value=max 会滚过最后一行（空白），
        目标为 max-1（追加已不产生末尾空块，最后一块就是最后一条正文）。"""
        sb = self.logEdit.verticalScrollBar()
        target = max(0, sb.maximum() - 1)
        if not animate or not self.isVisible():
            sb.setValue(target)
            return
        old = sb.value()
        if target == old:
            return
        if self._scrollAni is not None:
            self._scrollAni.stop()
            self._scrollAni.deleteLater()
            self._scrollAni = None
        ani = QPropertyAnimation(sb, b'value', self)
        ani.setDuration(150)
        ani.setStartValue(old)
        ani.setEndValue(target)
        ani.setEasingCurve(QEasingCurve.OutCubic)
        self._scrollAni = ani
        ani.start()

    def _appendMainLog(self, msg: str) -> None:
        """主日志追加：展开时常规跟随；收起时在底条迷你视口平滑上滑一行"""
        self.logEdit.appendPlainText(msg)
        if self._expanded:
            return
        self._scrollTickerToLast()
        # 布局落定后再校准一次，防止 maximum 在重排后变化
        QTimer.singleShot(150, lambda: self._scrollTickerToLast(animate=False))

    def _appendConfigLog(self, config_name: str, msg: str) -> None:
        """配置日志后台静默累积：页面懒创建并立即纳入布局管理（无 tab、隐藏），
        不影响当前视图；避免浮点子控件首次显示时几何未被接管"""
        page = self._pages.get(config_name)
        if page is None:
            page = self._createPage(config_name)
        page.appendPlainText(msg)
        self._markUnread(config_name)

    def _markUnread(self, route_key: str) -> None:
        """tab 已打开但当前未在查看（或面板收起）时打上未读圆点"""
        if route_key not in self.tabBar.itemMap:
            return
        current = self.tabBar.items[self.tabBar.currentIndex()] \
            if self.tabBar.currentIndex() >= 0 else None
        viewing = (self._expanded and current is not None
                   and current.routeKey() == route_key)
        if viewing:
            return
        if route_key not in self._unread:
            self._unread.add(route_key)
            self._refreshTabText(route_key)

    def _markRead(self, route_key: str) -> None:
        if route_key in self._unread:
            self._unread.discard(route_key)
            self._refreshTabText(route_key)

    def _refreshTabText(self, route_key: str) -> None:
        item = self.tabBar.itemMap.get(route_key)
        if item is None:
            return
        base = self.tr('主日志') if route_key == MAIN_TAB_KEY else route_key
        item.setText(f'{base} ●' if route_key in self._unread else base)

    def _onPageScrolled(self, page: AnsiColorTextEdit) -> None:
        """滚动位置全自动管理跟随：用户上翻离开底部 → 暂停；
        回到底部 → 自动恢复（追加中的程序滚动与收起态忽略）"""
        if page.appending or not self._expanded:
            return
        sb = page.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum()
        if at_bottom and not page.follow:
            page.follow = True
        elif not at_bottom and page.follow:
            page.follow = False

    # ---------------- 配置 tab ----------------
    def _openConfigTab(self, config_name: str) -> None:
        """打开（或聚焦）指定配置的日志 tab；面板收起时先展开"""
        if config_name != MAIN_TAB_KEY and config_name not in self.tabBar.itemMap:
            page = self._pages.get(config_name)
            if page is None:
                page = self._createPage(config_name)
            if self.stacked.indexOf(page) < 0:
                self.stacked.addWidget(page)
            # 布局未重排时兜底接管几何（QStackedLayout 对未变化的 rect 会跳过重排）
            page.setGeometry(self.stacked.rect())
            self.tabBar.addTab(config_name, config_name)
            self.tabBar.items[-1].setCloseButtonDisplayMode(
                TabCloseButtonDisplayMode.ALWAYS)
        self.tabBar.setCurrentTab(config_name)
        # setCurrentTab 程序化切换不触发 currentChanged（仅用户点击触发），显式同步页面
        index = self.tabBar.items.index(self.tabBar.tab(config_name))
        self._onTabChanged(index)
        if not self._expanded:
            self.expand()

    def _showOpenMenu(self) -> None:
        """弹出配置选择菜单：全部配置 ∪ 已有缓冲页（含已删除配置的历史日志）"""
        names = list(dict.fromkeys(get_config_list() + list(self._pages)))
        if not names:
            return
        menu = RoundMenu(parent=self)
        for name in names:
            action = Action(FIF.DICTIONARY, name, menu)
            action.setEnabled(name not in self.tabBar.itemMap)
            menu.addAction(action)
            action.triggered.connect(
                lambda checked=False, n=name: self._openConfigTab(n))
        menu.exec(self.tabBar.addButton.mapToGlobal(
            self.tabBar.addButton.rect().bottomLeft()),
            aniType=MenuAnimationType.DROP_DOWN)

    def _onTabChanged(self, index: int) -> None:
        if 0 <= index < self.tabBar.count():
            route_key = self.tabBar.items[index].routeKey()
            page = self.logEdit if route_key == MAIN_TAB_KEY else self._pages.get(route_key)
            if page is not None:
                self.stacked.setCurrentWidget(page)
            if self._expanded:
                self._markRead(route_key)
            self._refreshTabTextColors()

    def _onTabCloseRequested(self, index: int) -> None:
        item = self.tabBar.items[index]
        if item.routeKey() == MAIN_TAB_KEY:
            return
        # qfluentwidgets TabBar.removeTab 从错误的布局移除条目（insert 进
        # itemLayout、remove 却走 hBoxLayout），会残留幽灵 tab，这里先行移除
        self.tabBar.itemLayout.removeWidget(item)
        item.deleteLater()
        # 仅关 tab，缓冲页保留，可再次从菜单打开
        self.tabBar.removeTab(index)

    # ---------------- 绘制 ----------------
    def paintEvent(self, e: QPaintEvent) -> None:
        """坞体透明：透出窗口的云母/主题背景，仅绘制分隔线
        （展开态日志框自带的 LINE_EDIT 半透明背景提供表面色）"""
        painter = QPainter(self)
        # 顶部 + 左缘 1px 分隔线（左缘延续侧边栏分界）
        painter.setPen(separator_pen())
        painter.drawLine(self.rect().topLeft(), self.rect().topRight())
        painter.drawLine(self.rect().topLeft(), self.rect().bottomLeft())
        painter.end()
