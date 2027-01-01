import os
import threading
from qfluentwidgets import FluentIcon as FIF, Action, SystemTrayMenu, isDarkTheme
from pyqttoast import Toast, ToastAnimationDirection, ToastButtonAlignment, ToastPosition
from PySide6.QtWidgets import QSystemTrayIcon
from PySide6.QtCore import QObject, QTimer, Qt, Signal
from view.main_window import MainWindow
from common.signal import signal
from common.image import IMGUI
from common.logger import get_logger

logger = get_logger(__name__)
from view.components.toast_presets import preset_mapping  # Toast 预设映射（view 层组件，app 与界面共用）
class TrayApp(QObject):
    # 单实例（打包版）：第二个实例请求显示主窗口；信号把等待线程的回调投递到 UI 线程
    show_requested = Signal()

    def __init__(self, app, task=None, minimized=False):
        super().__init__()
        self.app = app
        self.show_requested.connect(self.show_main_window_from_any_state)
        self.app.setWindowIcon(IMGUI.BB_ICO.icon())
        self.auto_task = task
        self.start_minimized = minimized
        # 主窗口在 run() 中创建（更新检查前，弹窗父级就绪），此处先占位
        self.main_window = None
        self.tray_icon = QSystemTrayIcon(IMGUI.BB_ICO.icon())
        self.tray_icon.setToolTip(self.tr("MoonCancer - 无运行任务"))
        self.tray_menu = SystemTrayMenu()
        self.tray_menu.addAction(Action(FIF.HOME, "MoonCancer", triggered=self.show_main_window))
        self.tray_menu.addSeparator()
        self.tray_menu.addAction(Action(FIF.POWER_BUTTON, self.tr("退出"), triggered=self.quit_app))
        self.tray_icon.setContextMenu(self.tray_menu)
        # 点击托盘图标显示/隐藏主窗口
        self.tray_icon.activated.connect(self.on_tray_icon_activated)
        self.signal = signal
        # 提早导入 taskbar：其单例在导入时订阅 task_service.submitted/finished 建条/销条，
        # 必须先于任何 submit 建立（Qt 信号不缓存历史发射）
        from view.components.taskbar_manager import taskbar  # noqa: F401
        self.signal.tray_notify.connect(self.show_notification)
        self.signal.tray_notify_for.connect(self.show_notification_for)
        self.signal.ui_request.connect(self._run_ui_request)
        # 标题栏"最小化到托盘"按钮 + 托盘悬停任务情况
        self.signal.minimize_to_tray.connect(self.minimize_to_tray)
        self.signal.set_status_for.connect(self._update_tooltip)
        self.signal.set_content_for.connect(self._update_tooltip)
        from scripts.task.service import task_service
        task_service.submitted.connect(self._update_tooltip)
        task_service.finished.connect(self._update_tooltip)
        # 主窗口关闭退出 → 与托盘退出共用 graceful_quit 序列
        self.signal.quit_requested.connect(lambda: graceful_quit(self.app))

    @staticmethod
    def _run_ui_request(fn):
        """执行工作线程经 ui_call 派发到主线程的回调（如 pymem 进程选择弹窗）"""
        fn()

    def show_notification_for(self, config_name, title, message, icon, msecs):
        self.show_notification(f'[{config_name}] {title}', message, icon, msecs)

    def on_tray_icon_activated(self, reason):
        if self.main_window is None:
            return
        if reason == QSystemTrayIcon.DoubleClick:
            if self.main_window.isVisible():
                self.hide_main_window()
            else:
                self.show_main_window()
        # elif reason == QSystemTrayIcon.Context:  # 右键
            # 在鼠标位置弹出菜单
            # self.tray_menu.exec(QCursor.pos())

    def show_notification(self, title, message, icon, msecs):
        # 主窗口尚未创建时（如资源更新失败提示）使用无父级 Toast
        toast = Toast(self.main_window.window() if self.main_window is not None else None)
        toast.setAlwaysOnMainScreen(True)
        toast.setPosition(ToastPosition.BOTTOM_RIGHT)
        toast.setBorderRadius(10)
        toast.setAnimationDirection(ToastAnimationDirection.FROM_RIGHT)
        toast.setMinimumWidth(350)
        toast.setMaximumWidth(500)
        toast.setCloseButtonAlignment(ToastButtonAlignment.MIDDLE)
        toast.setDuration(msecs)
        toast.setTitle(title)
        toast.setText(message)
        toast.applyPreset(preset_mapping[icon][isDarkTheme()])
        self.app.beep()
        toast.show()

    def minimize_to_tray(self):
        """标题栏"最小化到托盘"按钮：隐藏主窗口，首次给出提示"""
        self.hide_main_window()
        if not getattr(self, '_tray_hint_shown', False):
            self._tray_hint_shown = True
            self.show_notification('MoonCancer', self.tr('已最小化到托盘，双击托盘图标恢复'), 'info', 3000)

    def _update_tooltip(self, *_args):
        """托盘悬停提示任务情况（Windows szTip 上限 128 字符，整体压缩到 120）。

        service.submitted / set_status_for / set_content_for / service.finished 四个信号
        均只作"任务状态可能变化"的触发器：各信号载荷签名不同，这里一律忽略，
        统一从 taskbar.summary_lines() 重读汇总刷新。
        """
        from view.components.taskbar_manager import taskbar
        lines = taskbar.summary_lines()
        if lines:
            tip = 'MoonCancer\n' + '\n'.join(f'● {l}' for l in lines)
            if len(tip) > 120:
                tip = tip[:117] + '…'
        else:
            tip = self.tr('MoonCancer - 无运行任务')
        self.tray_icon.setToolTip(tip)

    def show_main_window_from_any_state(self):
        """无论主窗口处于什么状态（正常 / 最小化 / 托盘隐藏），恢复显示并置于前台"""
        w = self.main_window
        if w is None:
            logger.warning('主窗口尚未创建，忽略外部显示请求')
            return
        if w.isMinimized():
            # 仅清除最小化位（保留最大化状态），并带上激活位
            w.setWindowState(
                (w.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive)
        w.show()
        w.activateWindow()
        w.raise_()

    def show_main_window(self):
        """显示主窗口，并确保弹到顶层"""
        if self.main_window is None:
            return
        self.main_window.show()
        self.main_window.activateWindow()
        self.main_window.raise_()

    def hide_main_window(self):
        if self.main_window is None:
            return
        self.main_window.hide()
        
    def quit_app(self):
        """退出应用程序：隐藏界面，后台停止任务上下文，完成后退出事件循环"""
        from common.logger import logger
        logger.info('Tray quit requested, cleaning up task contexts...')
        self.tray_icon.hide()
        if self.main_window is not None:
            self.main_window.hide()
        graceful_quit(self.app)

    def _start_auto_task(self):
        """启动命令行指定的自动任务"""
        from common.logger import logger
        logger.info(f'_start_auto_task called, auto_task={self.auto_task}')
        if self.auto_task:
            from common.const import TaskType
            task_name = self.tr(TaskType.get_task_name(self.auto_task))
            logger.info(f'Starting auto task: {self.auto_task} ({task_name})')
            from scripts.task.service import task_service, TaskRequest
            task_service.submit(TaskRequest(
                task=self.auto_task, display_name=task_name,
                parent=self.main_window.window()))
        else:
            logger.info('No auto task to start')
    def run(self):
        self.tray_icon.show()
        from common.config import cfgGUI
        from scripts.detect.ocr import ocr
        from common.logger import logger
        from common.const import VERSION
        import ctypes
        import regex as re
        def check():
            try:
                if not ctypes.windll.shell32.IsUserAnAdmin():
                    logger.warning('没有管理员权限，程序功能可能出现异常')
                if re.search(r'[\u4e00-\u9fa5]', os.getcwd()):
                    logger.warning("当前工作目录包含中文字符，可能会导致某些功能异常。")
            except Exception as e:
                logger.error(f"异常信息: {e}")
                return
        check()
        def get_long_path(path):
            buffer = ctypes.create_unicode_buffer(260)
            ctypes.windll.kernel32.GetLongPathNameW(path, buffer, 260)
            return buffer.value
        # 先创建主窗口：更新弹窗/进度条/任务确认框都以它为父级（消除窗口未建分支）
        self.main_window = MainWindow()
        logger.info(f'MoonCancer {VERSION} PID {os.getpid()}')
        logger.info(f"WorkingDir: {get_long_path(os.getcwd())}")
        # 注入更新/进程选择 UI 回调（scripts 层不反向依赖 view）
        from view.components.messagebox_custom import MessageBoxUpdate
        from view.components.info_bar import resolve_ui_parent, Info_Bar
        from view.components.process_select_dialog import show_process_select
        from scripts import update as _updater
        from scripts.battle import cheat as _cheat
        _updater.register_update_ui(
            show_update_dialog=lambda title, content: MessageBoxUpdate(title, content, parent=resolve_ui_parent()).exec(),
            create_assets_progress_bar=lambda: Info_Bar().creatUpdateAsetsBar(resolve_ui_parent()))
        _cheat.register_process_select_dialog(show_process_select)
        # 统一任务服务：确认对话框/警告条/父级解析经注入（scripts 层不依赖 view）
        from scripts.task.service import task_service
        from qfluentwidgets import MessageBox
        task_service.register_ui(
            confirm=lambda title, content: MessageBox(title, content, resolve_ui_parent()).exec(),
            warn=lambda msg: Info_Bar.createWarningInfoBar(resolve_ui_parent(), msg),
        )
        if cfgGUI.checkUpdateAtStartUp.value:
            try:
                from scripts.update import check_update
                check_update()
            except Exception as e:
                logger.warning(f"资源同步失败，继续启动: {e}")
            # 资源下载/更新后刷新检测模板（首次安装时模板为空组）
            try:
                from common.image import reload_image_templates
                reload_image_templates()
            except Exception as e:
                logger.warning(f"检测模板加载失败: {e}")
            try:
                from scripts.detect.defs import reload_defs
                reload_defs()
            except Exception as e:
                logger.warning(f"识别声明加载失败: {e}")
        # 资源未就绪（assets/manifest.json 缺失，如首次安装或手动删除）时
        # 无论自动检查开关如何，都触发一次资源更新
        try:
            from scripts.update import check_assets_update, assets_manifest_exists
            if not assets_manifest_exists():
                logger.warning("资源未就绪（manifest 缺失），触发资源更新")
                check_assets_update()
                from common.image import reload_image_templates
                reload_image_templates()
                try:
                    from scripts.detect.defs import reload_defs
                    reload_defs()
                except Exception as e:
                    logger.warning(f"识别声明加载失败: {e}")
        except Exception as e:
            logger.warning(f"资源更新失败: {e}")
        try:
            ocr.init(cfgGUI.inferenceEngine.value)
        except Exception as e:
            # 资源缺失等情况下不阻塞启动；OCR 首次调用时会自动重试初始化
            logger.warning(f"OCR 初始化失败，将在首次使用时重试: {e}")
        # MCP 服务：生命周期绑定应用进程而非窗口——
        # 托盘/最小化期间照常可用；apiEnable 默认关闭时不启动。
        # 启动失败（端口占用等）不阻塞主程序。
        try:
            from api.server import start_server
            start_server()
        except Exception as e:
            logger.warning(f"API 服务启动失败（不影响主程序）: {e}")
        # 自动任务：窗口 show（或最小化隐藏）完成后事件循环首拍即启动——
        # 窗口创建完成即 UI 就绪
        logger.debug(f'Auto task check: auto_task={self.auto_task}, start_minimized={self.start_minimized}')
        if self.start_minimized:
            self.hide_main_window()
        else:
            self.show_main_window()
        if self.auto_task:
            logger.info('Scheduling auto task after UI ready')
            QTimer.singleShot(0, self._start_auto_task)
        ret = self.app.exec()
        from common.logger import logger
        logger.info(f'app.exec() 返回（退出码 {ret}），事件循环已结束，进程即将硬退出')
        # 此时任务清理与配置保存均已完成。解释器关闭阶段 shiboken 兜底析构
        # 残留 Qt 对象时会派发残余事件并在 atexit 里抛错，直接硬退出避免退出噪音。
        # 注意 os._exit 在 Windows 上仍会走 ExitProcess → DLL_PROCESS_DETACH，
        # shiboken 的 BindingManager 在卸载回调里析构残留 wrapper 时会与未退净的
        # 工作线程竞态，直接访问违例崩溃（双任务连续结束后关窗可复现，见 CrashDumps）。
        # TerminateProcess 由内核直接终止进程、跳过全部 DLL 卸载回调，才是真正的硬退出。
        _k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        _k32.GetCurrentProcess.restype = ctypes.c_void_p
        _k32.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint)
        _k32.TerminateProcess(_k32.GetCurrentProcess(), ret)
        os._exit(ret)  # 兜底，正常不可达


def graceful_quit(qapp):
    """共用退出序列：后台停止全部任务上下文，完成后回事件循环退出。

    托盘退出（quit_app）与主窗口关闭退出（MainWindow.closeEvent）共用，
    清理本体只有一份。"""
    from common.logger import logger
    logger.info('Cleaning up task contexts before quit...')

    def worker():
        from scripts.task.context import shutdown_all
        try:
            # MCP 服务随应用退出停止（先解绑事件信号再清任务上下文，避免
            # 收尾期间的 submitted/finished 触发无谓的租约撤销/事件发射）
            from api.server import stop_server
            stop_server()
        except Exception:
            pass
        try:
            shutdown_all(wait=True, timeout=10)
        finally:
            # 经 ui_request 投递回主线程退出（与 notify/info_bar 既有派发模式一致）；
            # 清理异常也不能卡死退出
            signal.ui_request.emit(qapp.quit)

    threading.Thread(target=worker, daemon=True, name='AppCleanup').start()
