# coding:utf-8
from ctypes.wintypes import MSG
import threading
import win32con
from PySide6.QtWidgets import QApplication,QMenu
from PySide6.QtCore import QSize,Qt,QPoint,QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QHBoxLayout,QVBoxLayout,QWidget,QToolButton, QPushButton
from qfluentwidgets import (NavigationItemPosition,MSFluentWindow,MSFluentTitleBar,TransparentToolButton,isDarkTheme,
                            NavigationBarPushButton, SplashScreen,Action,RoundMenu,MessageBox)
from qfluentwidgets import FluentIcon as FIF
from .home_interface import HomeInterface
from .components.log_panel import LogPanel
from .components.status_widgets import NavSeparator
from .setting_interface import SettingInterface
from common.config import cfgGUI
from common.signal import signal
from common.image import IMGUI
from scripts.task.service import task_service
from scripts.task.context import all_contexts
from common.logger import get_logger
from scripts.task.manager import task_manager, PlanType
from scripts.task.service import TaskRequest
from .cheat_interface import cheat_interface
from .alter_interface import alter_interface
from .eisyou_interface import eisyou_interface
from .components.messagebox_custom import MessageBoxAbout
from .components.info_bar import Info_Bar
from pyqttoast import ToastButtonAlignment, ToastAnimationDirection, Toast

logger = get_logger("MainWindow")

class Menu(RoundMenu):
    def __init__(self, parent=None):
        super().__init__(parent)

    def hideEvent(self, e):
        super().hideEvent(e)
        # 调用祖父类 QMenu 的 hideEvent
        QMenu.hideEvent(self, e)

class TitleBar(MSFluentTitleBar):
    """ Title bar with icon and title """

    def __init__(self, parent):
        super().__init__(parent)
        self.toolButtonLayout = QHBoxLayout()
        self.toolButtonLayout.setContentsMargins(2, 0, 2, 0)
        # 配置切换标签入标题栏：任意页面都能切换/新建/重命名/删除配置
        from .components.config_tab_bar import ConfigTabBar
        self.configTabBar = ConfigTabBar(self)
        self.toolButtonLayout.addWidget(self.configTabBar, 1)
        # stretch=1：吞掉标题与右侧按钮群之间的全部空间（否则本布局只按 sizeHint
        # 取宽，剩余空间被基类尾部 stretch 吃掉，加号右侧留大片空白）
        self.hBoxLayout.insertLayout(4, self.toolButtonLayout, 1)
        # 基类 FluentTitleBar 自带一个尾部 stretch spacer（也是 stretch=1）——
        # 会与本布局平分剩余空间，清零让标签区独占（addSpacing 的固定 spacer
        # 本来 stretch=0，一并处理无害）
        from PySide6.QtWidgets import QSpacerItem
        for i in range(self.hBoxLayout.count()):
            if isinstance(self.hBoxLayout.itemAt(i), QSpacerItem):
                self.hBoxLayout.setStretch(i, 0)
        self.helpButton = TransparentToolButton(FIF.HELP, self)
        self.helpButton.setToolTip(self.tr('帮助'))
        # 帮助弹窗在 MainWindow（showHelpModal）；TitleBar 由 MainWindow 构造传入
        # （TitleBar(self)），直接连接不加信号转发
        self.helpButton.clicked.connect(parent.showHelpModal)
        self.stopAllButton = TransparentToolButton(FIF.CALORIES, self)
        self.stopAllButton.setToolTip(self.tr('强制结束所有任务并重置'))
        self.stopAllButton.clicked.connect(self.forceStopAll)
        self.planButton = TransparentToolButton(FIF.STOP_WATCH, self)
        self.planButton.setToolTip(self.tr('计划'))

        self.plan_menu = Menu()
        self.plan_menu.addAction(Action(FIF.STOP_WATCH,self.tr("取消"), triggered=self.cancel))
        self.plan_menu.addSeparator()
        self.plan_menu.addAction(Action(FIF.POWER_BUTTON,self.tr("关机"), triggered=self.shutdown))
        self.plan_menu.addAction(Action(FIF.HISTORY,self.tr("休眠"), triggered=self.sleep))
        self.plan_menu.addAction(Action(FIF.DATE_TIME,self.tr("挂机"), triggered=self.halt))
        self.planButton.setMenu(self.plan_menu)
        self.planButton.setPopupMode(QToolButton.InstantPopup)
        # 菜单关闭后重置 isPressed 状态（否则按钮保持按下态）
        self.plan_menu.aboutToHide.connect(lambda: (
            setattr(self.planButton, 'isPressed', False),
            self.planButton.update()
        ))
        self.stopAllButton.setHidden(False)
        self.hBoxLayout.setStretch(6, 0)
        self.hBoxLayout.insertWidget(6, self.helpButton, 0, alignment=Qt.AlignRight)
        self.hBoxLayout.insertWidget(6, self.planButton, 0, alignment=Qt.AlignRight)
        self.hBoxLayout.insertWidget(6, self.stopAllButton, 0, alignment=Qt.AlignRight)

    def forceStopAll(self):
        """标题栏 ✕ 按钮：有运行任务 → 强制结束所有任务并重置；无运行任务但有
        已初始化状态 → 仅重置运行时状态；两者皆无 → 提示。

        确认后编排交 task_service（stop 广播/线程等待/设备销毁/taskbar 收尾
        经 finished 广播），本层只保留确认框与结果 toast。"""
        running = [c for c in all_contexts() if c.is_running]
        if running:
            names = '、'.join(c.name for c in running)
            box = MessageBox(self.tr('强制结束'),
                             self.tr('将强制结束所有任务（{names}）并重置设备连接，确定？').format(names=names),
                             self.window())
            if not box.exec():
                return
            def worker():
                task_service.force_stop_all()
                signal.tray_notify.emit(self.tr('强制结束'), self.tr('所有任务已结束，运行时状态已重置'), 'info', 5000)
            threading.Thread(target=worker, daemon=True, name='ForceStopAll').start()
            return
        # 无运行任务：仅当存在已初始化状态时提供重置
        from scripts.task.context import runtime_state_dirty
        if not runtime_state_dirty():
            Info_Bar.createWarningInfoBar(self.window(), self.tr('当前没有运行中的任务'))
            return
        box = MessageBox(self.tr('重置运行时状态'),
                         self.tr('将断开所有已初始化的设备连接并重置运行时状态，下次启动任务时重新初始化，确定？'),
                         self.window())
        if not box.exec():
            return
        def worker():
            task_service.reset_runtime_state()
            signal.tray_notify.emit(self.tr('重置完成'), self.tr('运行时状态已重置'), 'info', 5000)
        threading.Thread(target=worker, daemon=True, name='ResetRuntime').start()

    def cancel(self):
        """Cancel the current plan"""
        task_manager.set_plan(PlanType.NONE)
        self.planButton.setIcon(FIF.STOP_WATCH)
        self.planButton.setToolTip(self.tr('计划'))
        Info_Bar.createWarningInfoBar(self.window(), self.tr('已取消计划任务'))

    def shutdown(self):
        """Set shutdown plan after task completion"""
        task_manager.set_plan(PlanType.SHUTDOWN)
        self.planButton.setIcon(FIF.POWER_BUTTON)
        self.planButton.setToolTip(self.tr('完成后关机'))
        Info_Bar.createWarningInfoBar(self.window(), self.tr('已设置：任务完成后关机'))

    def sleep(self):
        """Set sleep/hibernate plan after task completion"""
        task_manager.set_plan(PlanType.SLEEP)
        self.planButton.setIcon(FIF.HISTORY)
        self.planButton.setToolTip(self.tr('完成后休眠'))
        Info_Bar.createWarningInfoBar(self.window(), self.tr('已设置：任务完成后休眠'))

    def halt(self):
        """Set halt plan after task completion"""
        task_manager.set_plan(PlanType.HALT)
        self.planButton.setIcon(FIF.DATE_TIME)
        self.planButton.setToolTip(self.tr('完成后挂机'))
        Info_Bar.createWarningInfoBar(self.window(), self.tr('已设置：任务完成后挂机'))

class MainWindow(MSFluentWindow):

    def __init__(self):
        super().__init__()
        self._initialized = True
        self.initWindow()
        self.homeInterface = HomeInterface(self)

        self.cheatInterface = cheat_interface(self)
        self.settingInterface = SettingInterface(self)
        self.alterInterface = alter_interface(self)
        self.eisyouInterface = eisyou_interface(self)
        self.initNavigation()
        self._setupBottomPanel()
        signal.micaEnableChanged.connect(self.setMicaEffectEnabled)
        signal.show_countdown.connect(self.showCountdownMessageBox)
        self.splashScreen.finish()

    def initNavigation(self):

        self.titleBar.maxBtn.setHidden(True)
        self.titleBar.maxBtn.setDisabled(True)
        self.titleBar.setDoubleClickEnabled(False)

        self.addSubInterface(self.homeInterface, IMGUI.MOONCELL, 'Moon')
        self.addSubInterface(self.cheatInterface, IMGUI.SAKURA, 'Cancer')
        self.addSubInterface(self.alterInterface, IMGUI.MOONFARSIDE, 'Alter')
        self.addSubInterface(self.eisyouInterface, IMGUI.EISYOU, 'Eisyou')
        self.navigationInterface.addWidget(
            'startGameButton',
            NavigationBarPushButton(IMGUI.LOGO, 'Kidou', isSelectable=False),
            lambda: task_service.submit(TaskRequest(
                task='kidou', display_name=self.tr('启动游戏'))),
            NavigationItemPosition.BOTTOM)
        self.addSubInterface(self.settingInterface, IMGUI.SERAPH,  'SERAPH', position=NavigationItemPosition.BOTTOM)


    def _setupBottomPanel(self):
        """主窗口布局：内容区底部集成日志坞（收起态即状态栏，导航栏保持全高）

        qfluentwidgets 顶层 hBoxLayout（导航+内容）整体搬进 holder（布局搬运惯用法），
        内容列：页面栈 + 日志坞；hBoxLayout 自带的顶部 48px 边距原样保留给标题栏。"""
        self.logPanel = LogPanel(self)

        holder = QWidget(self)
        holder.setLayout(self.hBoxLayout)  # 布局连同子控件一起移入 holder
        self.hBoxLayout.removeWidget(self.stackedWidget)
        self.hBoxLayout.removeWidget(self.navigationInterface)

        contentCol = QVBoxLayout()
        contentCol.setContentsMargins(0, 0, 0, 0)
        contentCol.setSpacing(0)
        contentCol.addWidget(self.stackedWidget, 1)
        contentCol.addWidget(self.logPanel)
        self.hBoxLayout.addWidget(self.navigationInterface)
        self.hBoxLayout.addWidget(NavSeparator(self))  # 侧边栏右缘分隔线，贯穿到底
        self.hBoxLayout.addLayout(contentCol, 1)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(holder, 1)

        # 面板展开/最大化时按自身高度上限同步压缩页面栈（maximum 驱动，见 LogPanel）
        self.logPanel.setSqueezeWidget(self.stackedWidget)
        # 重启后恢复上次的面板状态（开合/高度/最大化）
        self.logPanel.restoreExpandedHeight()
        # holder 创建晚于 titleBar，Z 序在其上会挡住标题栏点击，重新置顶
        self.titleBar.raise_()

    def initWindow(self):
        # 先设置aspectRatio属性，避免后续事件处理中出现AttributeError
        self.aspectRatio = 900 / 725

        self.resize(900, 725)
        self.setTitleBar(TitleBar(self))
        self.setMinimumWidth(760)
        # 与宽高比 900/725 一致的最小高度（760 宽时高度须 ≥613，否则比例约束自相矛盾）
        self.setMinimumHeight(613)
        self.setWindowIcon(QIcon(IMGUI.BB.path()))
        self.setWindowTitle('MoonCancer')

        self.setMicaEffectEnabled(cfgGUI.micaEnabled.value)

        self.splashScreen = SplashScreen(self.windowIcon(), self)
        self.splashScreen.setIconSize(QSize(106, 106))
        self.splashScreen.raise_()

        self._restoreWindowPosition()

        self.show()
        QApplication.processEvents()

    def _restoreWindowPosition(self):
        """恢复窗口位置，如果启用记住位置功能（支持多屏幕）"""
        if not cfgGUI.rememberWindowPosition.value:
            self._centerOnPrimaryScreen()
            return

        x = cfgGUI.windowX.value
        y = cfgGUI.windowY.value
        savedScreenName = cfgGUI.windowScreenName.value

        # -1 表示未初始化（从未保存过窗口位置）
        if x == -1 and y == -1:
            self._centerOnPrimaryScreen()
            return

        screens = QApplication.screens()
        targetScreen = None

        if savedScreenName:
            for screen in screens:
                if screen.name() == savedScreenName:
                    targetScreen = screen
                    break

        if not targetScreen:
            for screen in screens:
                geo = screen.availableGeometry()
                if geo.left() <= x < geo.right() and geo.top() <= y < geo.bottom():
                    targetScreen = screen
                    break

        if not targetScreen:
            targetScreen = QApplication.primaryScreen()

        x, y = self._validateWindowPositionOnScreen(x, y, self.width(), self.height(), targetScreen)
        self.move(x, y)

    def _centerOnPrimaryScreen(self):
        """在主屏幕居中显示"""
        desktop = QApplication.primaryScreen().availableGeometry()
        w, h = desktop.width(), desktop.height()
        self.move(w//2 - self.width()//2, h//2 - self.height()//2)

    def _validateWindowPositionOnScreen(self, x, y, width, height, screen):
        """
        在指定屏幕上验证并修正窗口位置
        - 如果窗口在屏幕外，修正到屏幕内
        - 如果窗口尺寸大于屏幕，调整位置确保左上角可见
        """
        geo = screen.availableGeometry()
        screen_x = geo.left()
        screen_y = geo.top()
        screen_w = geo.width()
        screen_h = geo.height()
        
        # 将全局坐标转换为屏幕相对坐标
        rel_x = x - screen_x
        rel_y = y - screen_y

        if width > screen_w:
            rel_x = 0
        else:
            if rel_x + width > screen_w:
                rel_x = screen_w - width
            if rel_x < 0:
                rel_x = 0

        if height > screen_h:
            rel_y = 0
        else:
            if rel_y + height > screen_h:
                rel_y = screen_h - height
            if rel_y < 0:
                rel_y = 0

        # 转换回全局坐标
        return screen_x + rel_x, screen_y + rel_y

    def _saveWindowPosition(self):
        """保存当前窗口位置和屏幕信息（支持多屏幕）"""
        if not cfgGUI.rememberWindowPosition.value:
            return

        pos = self.pos()
        windowCenter = QPoint(pos.x() + self.width() // 2, pos.y() + self.height() // 2)

        currentScreen = None
        for screen in QApplication.screens():
            if screen.availableGeometry().contains(windowCenter):
                currentScreen = screen
                break

        # 如果没找到（窗口跨屏幕或异常情况），使用主屏幕
        if not currentScreen:
            currentScreen = QApplication.primaryScreen()

        cfgGUI.set(cfgGUI.windowX, pos.x())
        cfgGUI.set(cfgGUI.windowY, pos.y())
        cfgGUI.set(cfgGUI.windowScreenName, currentScreen.name())

    def resizeEvent(self, event):
        if not hasattr(self, 'aspectRatio'):
            self.aspectRatio = self.width() / self.height()

        newWidth = event.size().width()
        newHeight = event.size().height()
        newAspectRatio = newWidth / newHeight

        if abs(newAspectRatio - self.aspectRatio) > 0.01:
            newWidth = int(newHeight * self.aspectRatio)
            self.resize(newWidth, newHeight)

        super().resizeEvent(event)

    def mouseDoubleClickEvent(self, event):
        # 忽略双击事件，禁用边框的双击功能
        pass

    @staticmethod
    def showHelpModal():
        MessageBoxAbout().exec()

    def showCountdownMessageBox(self, title: str, seconds: int, action: str):
        """显示倒计时Toast（纯展示，不执行——关机/休眠本体在 TaskManager 侧倒计时落地）。

        关闭按钮 = 取消本次计划：清零全局计划，TaskManager 轮询发现后中止执行。"""
        from view.components.toast_presets import preset_mapping
        toast = Toast(self.window())
        toast.setTitle(title)
        toast.setText(self.tr("点击关闭取消"))
        toast.setMinimumWidth(350)
        toast.setMaximumWidth(500)
        toast.setAnimationDirection(ToastAnimationDirection.FROM_RIGHT)
        toast.setCloseButtonAlignment(ToastButtonAlignment.MIDDLE)
        toast.setDuration(seconds * 1000)
        toast.applyPreset(preset_mapping['warning'][isDarkTheme()])
        toast.setShowDurationBar(True)
        toast.setShowCloseButton(True)
        def on_close_button_clicked():
            # 取消执行本体（scripts 层轮询等待中，发现计划清零即中止）
            from common.const import PlanType
            from scripts.task.manager import set_plan_global
            set_plan_global(PlanType.NONE)
        closebutton = toast.findChild(QPushButton, "toast-close-button")
        if closebutton is None:
            # pyqttoast 更新后内部结构变化时兜底，避免崩溃
            logger.warning('未找到 Toast 关闭按钮，本次倒计时无法取消')
        else:
            closebutton.clicked.connect(on_close_button_clicked)
        QApplication.beep()
        toast.show()

    def closeEvent(self, e):
        """关闭窗口：按配置最小化到托盘或退出应用"""
        self._saveWindowPosition()
        if cfgGUI.closeToTray.value:
            # 拦截关闭：隐藏到托盘继续运行（退出走托盘菜单）
            e.ignore()
            self.hide()
            signal.minimize_to_tray.emit()
            return
        super().closeEvent(e)
        e.accept()
        self.hide()
        # 退出序列与托盘退出共用（app.graceful_quit）：后台停止全部任务上下文后退出事件循环
        signal.quit_requested.emit()

    def nativeEvent(self, eventType, message):
        msg = MSG.from_address(message.__int__())
        if msg.message == win32con.WM_SHOWWINDOW and msg.wParam and not self.isVisible():
            # 外部程序（如 MoonCancerLauncher）用 ShowWindow 直接显示了原生窗口，
            # Qt 内部仍视为隐藏、不会重绘（界面空白但可点击）：补一次 show() 同步状态
            QTimer.singleShot(0, self._syncExternalShow)
        if msg.message in [win32con.WM_ACTIVATE, win32con.WM_KILLFOCUS, win32con.WM_CANCELMODE]:
            return False, 0
        return super().nativeEvent(eventType, message)

    def _syncExternalShow(self):
        """外部 ShowWindow 恢复窗口后同步 Qt 状态：重走 show 流程触发重绘。

        Qt 自己的 show() 也会触发 WM_SHOWWINDOW，但彼时 WA_WState_Visible
        已置位（isVisible() 为 True），不会进入本方法，无递归风险。"""
        if self.isVisible():
            return
        self.show()
        self.activateWindow()
        self.raise_()
