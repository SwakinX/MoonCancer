from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QMovie
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QSizePolicy, QLabel
from qfluentwidgets import InfoBarIcon, InfoBar, PushButton, InfoBarPosition, IndeterminateProgressBar, InfoBarManager, TransparentToolButton, FluentIcon as FIF
from qfluentwidgets.components.widgets.info_bar import TopRightInfoBarManager
from common.signal import signal
from scripts.task.context import get_context
from common.image import IMGUI
from .info_bar import clear_layout
from common.logger import get_logger
logger = get_logger("InfoBar")


class ProgressBar(InfoBar):
    def __init__(self, title, content, orient=Qt.Horizontal, isClosable=True, duration=1000, position=InfoBarPosition.TOP_RIGHT, parent=None, config_name=None):
        super().__init__(InfoBarIcon.INFORMATION, title, content, orient, isClosable, duration, position, parent)
        self.config_name = config_name
        clear_layout(self.layout(), parent)
        self.closeButton.deleteLater()

        # 如果父窗口不存在或隐藏，移除标题栏和窗口控制按钮
        if not parent or not parent.isVisible():
            self.setWindowFlags(self.windowFlags() & ~(Qt.WindowTitleHint | Qt.WindowMinimizeButtonHint | Qt.WindowMaximizeButtonHint | Qt.WindowCloseButtonHint))

        self.vBoxLayout = QVBoxLayout()
        self.vBoxLayout.setSpacing(0)
        self.vBoxLayout.setContentsMargins(0, 0, 0, 0)
        self.hBoxLayout2 = QHBoxLayout()
        self.hBoxLayout2.setContentsMargins(0, 0, 0, 0)
        self.hBoxLayout.setContentsMargins(6, 6, 6, 0)
        self.iconWidget.icon = None
        self.iconWidget = QLabel(self)
        movie = QMovie(IMGUI.FUFU.path())
        movie.setScaledSize(QSize(45, 32))
        movie.start()
        self.movie = movie  # 保留引用：任务暂停时同步冻结动图
        self.iconWidget.setMovie(movie)

        self.textLayout = QHBoxLayout()
        self.textLayout.setContentsMargins(0, 0, 0, 0)

        self.textLayout.addWidget(self.titleLabel, 1, Qt.AlignCenter)
        self.titleLabel.setVisible(bool(self.title))

        self.textLayout.addSpacing(7)
        self.textLayout.addWidget(self.contentLabel, 1, Qt.AlignCenter)
        self.contentLabel.setVisible(bool(self.content))

        self.hBoxLayout2.addLayout(self.textLayout)
        self.hBoxLayout2.addSpacing(8)
        self.hBoxLayout2.addWidget(self.iconWidget, 0, Qt.AlignBottom | Qt.AlignLeft)
        self.hBoxLayout2.addSpacing(3)
        # 暂停/继续按钮：单独控制本配置任务（与原标题栏按钮相同的图标交互）
        self._is_paused = False
        self._stopping = False  # 点"结束"后冻结位置：钉在原地等线程退出，按钮不飘动
        self._last_content = content or ''
        self.pauseButton = TransparentToolButton(FIF.PAUSE, self)
        self.pauseButton.setToolTip(self.tr('暂停'))
        self.pauseButton.setFixedSize(28, 28)
        self.pauseButton.clicked.connect(self.togglePause)
        self.hBoxLayout2.addWidget(self.pauseButton, 0, Qt.AlignVCenter | Qt.AlignLeft)
        self.closeButton = PushButton(self.tr("结束"), self)
        self.hBoxLayout2.addWidget(self.closeButton, 0, Qt.AlignVCenter | Qt.AlignLeft)
        self.closeButton.setVisible(isClosable)
        # 点击行为由 TaskbarManager 接管：停止任务 → 显示"正在停止…"，线程退出后由 on_task_end 关闭

        self.hBoxLayout2.addLayout(self.widgetLayout)
        self.widgetLayout.setSpacing(10)

        self.vBoxLayout.addLayout(self.hBoxLayout2)

        self.progressBar = IndeterminateProgressBar()
        self.progressBar.setFixedHeight(3)
        self.progressBar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.vBoxLayout.addWidget(self.progressBar, 0, Qt.AlignBottom)

        self.hBoxLayout.addLayout(self.vBoxLayout)

        signal.set_content_for.connect(self._onSetContentFor)

    def _onSetContentFor(self, config_name: str, content: str, callback=None):
        if config_name == self.config_name:
            self.setContent(content, callback)

    def freeze_in_place(self):
        """停止中冻结本 taskbar：从堆叠管理中摘出并钉在当前位置。

        否则点"结束"后内容变化/其他 taskbar 移除会触发重排动画，
        按钮跟着飘动导致点击落空。
        摘除走 _detach_from_manager（不启动原生动画组），原因见其文档。"""
        self._stopping = True
        try:
            _detach_from_manager(self)
        except Exception:
            pass

    def showEvent(self, e):
        """入场滑入动画保障：父类 showEvent 会 manager.add 并启动滑入动画。
        这里仅把动画终点同步为当前正确堆叠位（父窗口尺寸在创建后变化时
        入场终点不偏），动画本身不干预；无动画对象时才直接兜底就位。
        动画结束后再校准一次：同步终点时条宽还是入场初的值（首帧文本
        布局未完成），按旧宽算的终点会差一个宽度增量（实测 +42px）"""
        super().showEvent(e)
        try:
            target = InfoBarManager.make(self.position)._pos(self)
        except Exception:
            return
        has_ani = False
        for prop in ('slideAni', 'dropAni'):
            ani = self.property(prop)
            if ani is not None:
                has_ani = True
                ani.setEndValue(target)
        if not has_ani:
            self.move(target)
            return
        ani = self.property('slideAni')
        if ani is not None:
            ani.finished.connect(self._calibrate_position)

    def _calibrate_position(self):
        """按当前实际宽度重算并就位（入场动画结束/补位后的宽度校准）"""
        if self._stopping or not self.parent():
            return
        try:
            target = InfoBarManager.make(self.position)._pos(self)
        except Exception:
            return
        if self.pos() != target:
            for prop in ('slideAni', 'dropAni'):
                a = self.property(prop)
                if a is not None:
                    a.setStartValue(target)
                    a.setEndValue(target)
            self.move(target)

    def setContent(self, content: str, callback=None):
        if callback:
            callback(self.content)
        self.content = content
        if self._stopping:
            # 停止中：只更新文本，位置与尺寸冻结（按钮可稳定点击）
            self.contentLabel.setText(content)
            return
        self.contentLabel.setText(content)
        # 顺序关键：先把文本新宽度传播到本体（label adjustSize → 布局激活 →
        # 本体 adjustSize），再算目标位置并判定是否需要重排——守卫若用旧宽
        # 算 _pos，文本变宽时会得出"位置没变"的错误结论跳过重排（右对齐下
        # 表现为超窗），变窄时表现为缩进。传播后位置正确则跳过（挂机 10 秒
        # 刷新多数宽度不变，零动作）。位置自愈：创建时窗口尺寸不同或用户
        # 调整过窗口大小，周期刷新会把任务条纠正回正确堆叠位。
        self.contentLabel.adjustSize()
        self.layout().activate()
        self.adjustSize()
        try:
            target = InfoBarManager.make(self.position)._pos(self)
        except Exception:
            target = None
        if target is not None:
            need_refresh = self.sizeHint() != self.size() or target != self.pos()
        else:
            need_refresh = True
        if need_refresh:
            self._refreshPosition()
        # 暂停期间冻结内容记录，恢复时还原暂停前的内容
        if not self._is_paused:
            self._last_content = content

    def togglePause(self):
        """暂停/继续本配置的任务（互不影响其他配置）"""
        ctx = get_context(self.config_name)
        if ctx is None or not ctx.is_running:
            return
        paused = not ctx.schedule.isPaused()
        ctx.schedule.setPause(paused)
        self._is_paused = paused
        self._set_media_paused(paused)
        if paused:
            self.setContent(self.tr('脚本暂停'))
        else:
            self.setContent(self._last_content or '')
        self._updatePauseButton()
        logger.info(f'[{self.config_name}] {"paused" if paused else "resumed"}')

    def _set_media_paused(self, paused: bool):
        """任务暂停时同步冻结动图与进度条动画，恢复时继续"""
        self.movie.setPaused(paused)
        try:
            if paused:
                self.progressBar.aniGroup.pause()
            else:
                self.progressBar.aniGroup.resume()
        except Exception:
            pass

    def _updatePauseButton(self):
        """与原标题栏按钮相同的图标交互：暂停↔继续"""
        if self._is_paused:
            self.pauseButton.setIcon(FIF.PLAY)
            self.pauseButton.setToolTip(self.tr('继续'))
        else:
            self.pauseButton.setIcon(FIF.PAUSE)
            self.pauseButton.setToolTip(self.tr('暂停'))

    def _refreshPosition(self):
        """在文本宽度变化后重新计算并移动所有 InfoBar 的位置（包括更新动画终点）"""
        if self.position == InfoBarPosition.NONE or not self.parent():
            return

        manager = InfoBarManager.make(self.position)
        p = self.parent()

        try:
            bars = manager.infoBars.get(p, [])
        except Exception:
            bars = []

        for bar in bars:
            try:
                target = manager._pos(bar)
            except Exception:
                continue
            # 内容刷新的重排用 move 确定性就位：滑动动画在连续刷新（启动阶段
            # notify 高频）下会被反复重启，位置长期不收敛，表现为条停在半途
            # 的错位；动画保留在离散事件上（入场滑入、关闭后的补位滑动）
            for prop in ('slideAni', 'dropAni'):
                ani = bar.property(prop)
                if ani is not None:
                    ani.setStartValue(target)
                    ani.setEndValue(target)
            bar.move(target)

def _offset_top_right_pos(pos_func):
    """任务条（ProgressBar, TOP_RIGHT）整体下移标题栏高度：
    常驻任务条不能压住标题栏与窗口按钮，其他 InfoBar 位置不变。
    管理器的初始定位/堆叠/重排统一经过 _pos，在此挂钩保证全程一致。"""
    def _pos(manager, infoBar, parentSize=None):
        pos = pos_func(manager, infoBar, parentSize)
        if isinstance(infoBar, ProgressBar):
            title_bar = getattr(infoBar.parent(), 'titleBar', None)
            offset = title_bar.height() if title_bar is not None else 0
            pos.setY(pos.y() + (offset if offset > 0 else 48))
        return pos
    return _pos


TopRightInfoBarManager._pos = _offset_top_right_pos(TopRightInfoBarManager._pos)


def _detach_from_manager(bar):
    """把任务条从 InfoBarManager 的堆叠列表与动画组中摘除，并让剩余条平滑滑动补位。

    不走 InfoBarManager.remove()：它最后会 start() 整个动画组（原生动画批量
    重启）。实测在任务启动等事件循环繁忙时点结束可触发原生访问违例崩溃
    （build/logs/crash.log 00:53）。动画组就此退役：补位由剩余条各自的
    slideAni 显式驱动（从当前位置滑到新堆叠位），行为与原补位动画一致。"""
    manager = InfoBarManager.make(bar.position)
    p = bar.parent()
    bars = manager.infoBars.get(p)
    remaining = []
    if bars and bar in bars:
        bars.remove(bar)
        remaining = list(bars)
    group = manager.aniGroups.get(p)
    if group is not None:
        # 全部动画出组：动画组退役，位移一律由显式动画驱动
        for other in remaining + [bar]:
            for prop in ('slideAni', 'dropAni'):
                ani = other.property(prop)
                if ani is not None and group.indexOfAnimation(ani) != -1:
                    group.removeAnimation(ani)
    for other in remaining:
        try:
            target = manager._pos(other)
        except Exception:
            continue
        _slide_bar_to(other, target)
    # 自己：动画停止，钉在当前位置
    for prop in ('slideAni', 'dropAni'):
        ani = bar.property(prop)
        if ani is not None:
            ani.stop()


def _slide_bar_to(bar, target):
    """把任务条从当前位置平滑滑动到 target（复用其 slideAni，200ms OutQuad）"""
    if bar.pos() == target:
        return
    ani = bar.property('slideAni')
    if ani is None:
        bar.move(target)
        return
    ani.stop()
    ani.setStartValue(bar.pos())
    ani.setEndValue(target)
    ani.start()
