"""任务条 UI 层：多开任务条的创建/销毁/文本更新与停止按钮。

任务编排（确认/上下文/线程/守护）已归 scripts/task/service.py（TaskService）——
本模块只订阅 submitted/finished 信号做 UI 呈现，并保留结束按钮的
冻结/状态提示与 ctx.stop 触发。"""
from PySide6.QtCore import Qt, QObject
from PySide6.QtWidgets import QApplication
from qfluentwidgets import InfoBarPosition, InfoBarManager
from common.signal import signal
from scripts.task.context import get_context
from common.logger import get_logger
logger = get_logger("InfoBar")
from .task_progress_bar import ProgressBar, _detach_from_manager
from scripts.task.service import task_service
from scripts.task.cancellation import StopKind


def _dismiss_bar(bar):
    """安全关闭 taskbar：closeEvent 内部会 emit closedSignal → manager.remove + deleteLater；
    已删除的 C++ 对象直接跳过。先摘出管理器，规避 closeEvent → remove → 动画组重启链"""
    try:
        from shiboken6 import isValid
        if not isValid(bar):
            return
        try:
            _detach_from_manager(bar)
        except Exception:
            pass
        bar.close()
    except Exception:
        pass


def _purge_deleted_bars(parent, position=InfoBarPosition.TOP_RIGHT):
    """清除 InfoBarManager 列表中已删除的条目。

    remove 链路异常时 bar 会残留在 manager.infoBars[parent]，新 bar add 时
    遍历到已删除对象会抛 RuntimeError（Internal C++ object already deleted）。"""
    try:
        from shiboken6 import isValid
        manager = InfoBarManager.make(position)
        bars = manager.infoBars.get(parent)
        if not bars:
            return
        alive = [b for b in bars if isValid(b)]
        if len(alive) != len(bars):
            manager.infoBars[parent] = alive
    except Exception:
        pass


def _main_window():
    """解析主窗口作为 taskbar 的统一父级（保证多开 taskbar 在右上角同一处堆叠）。

    注意不能返回 None：MaskDialogBase/InfoBar 等要求父级有 geometry，
    主窗口失焦时 activeWindow() 可能为 None，需按顶层窗口查找（隐藏的主窗口也在列表中）。"""
    for w in QApplication.topLevelWidgets():
        if w.inherits('MSFluentWindow'):
            return w
    if QApplication.activeWindow() is not None:
        return QApplication.activeWindow()
    for w in QApplication.topLevelWidgets():
        if w.isWindow() and w.isVisible():
            return w
    return None


class TaskbarManager(QObject):
    """
    任务栏管理器（多开）：每个配置一个独立的 taskbar（ProgressBar），
    在主窗口右上角纵向堆叠显示，各自标记配置名并可独立结束。

    纯 UI 层：任务编排（确认/上下文/线程/守护）在 scripts/task/service.py；
    本类只响应 submitted/finished 信号做条的创建与销毁。
    """
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(TaskbarManager, cls).__new__(cls)
        return cls._instance

    def __init__(self):
        if not hasattr(self, '_initialized'):
            super().__init__()
            self._bars = {}  # 配置名 -> ProgressBar
            self._task_names = {}  # 配置名 -> 当前任务显示名
            self._contents = {}  # 配置名 -> 最新步骤文本（状态栏/托盘 tooltip 摘要用）
            signal.set_content_for.connect(self._onSetContentFor)
            task_service.submitted.connect(self._on_submitted)
            task_service.finished.connect(self.on_task_end)
            self._initialized = True

    def bar_names(self):
        return list(self._bars.keys())

    def status_of(self, config_name: str) -> str:
        """指定配置的当前状态文本（运行中的任务名或"无任务"）"""
        return self._task_names.get(config_name) or self.tr('无任务')

    def task_and_step(self, config_name: str) -> "tuple[str | None, str | None]":
        """指定配置的 (任务名, 最新步骤)；无运行任务返回 (None, None)"""
        task = self._task_names.get(config_name)
        step = self._contents.get(config_name)
        if step and step == task:
            step = None
        return task, step

    def is_running(self, config_name: str) -> bool:
        ctx = get_context(config_name)
        return ctx is not None and ctx.is_running

    def _onSetContentFor(self, config_name: str, content: str):
        """缓存各配置最新步骤文本，供状态栏与托盘 tooltip 摘要
        （set_content_for 第三参 callback 供其他接收方使用，此处不需要）"""
        self._contents[config_name] = content

    def summary_lines(self) -> list:
        """各配置任务情况摘要行 `[配置名] 任务名 · 最新步骤`（仅运行/收尾中的配置）"""
        lines = []
        names = list(dict.fromkeys(list(self._task_names) + list(self._contents)))
        for name in names:
            line = f'[{name}]'
            task = self._task_names.get(name)
            if task:
                line += f' {task}'
            content = self._contents.get(name)
            if content and content != task:
                line += f' · {content}'
            lines.append(line)
        return lines

    def _on_submitted(self, config_name: str, display_name: str, parent, show_bar: bool = True):
        """service.submitted：为指定配置创建独立 taskbar
        （重复提交已被 service 幂等检查拦截，这里只处理上一轮残留 bar 的清理）"""
        from scripts.task.context import get_or_create_context
        bar = self._bars.pop(config_name, None)
        if bar is not None:
            _dismiss_bar(bar)
        get_or_create_context(config_name)  # 物化 ctx（TaskService 幂等检查/后续提交依赖）
        parent = parent or _main_window()
        self._task_names[config_name] = display_name
        if show_bar:
            self._create_bar(config_name, display_name, parent)

    def stop(self, config_name: str):
        """结束指定配置的任务（UI 反馈 + 触发停止；实际终止经 ScriptStop 传播）"""
        bar = self._bars.get(config_name)
        if bar is not None:
            bar.freeze_in_place()
        ctx = get_context(config_name)
        if ctx is not None:
            # 即时反馈：状态与 taskbar 内容提示正在停止
            signal.set_status_for.emit(config_name, self.tr("正在停止…"))
            signal.set_content_for.emit(config_name, self.tr("正在停止…"), None)
            task_service.stop(config_name, kind=StopKind.USER_STOP)

    def force_end_bars(self, names=None):
        """强制结束后清理仍显示中的 taskbar（幂等：已清理的自动跳过）"""
        for name in names if names is not None else list(self._bars.keys()):
            if name in self._bars:
                self.on_task_end(name, self.tr('强制结束'), 2)

    def on_task_end(self, config_name: str, msg: str = '', code: int = 1):
        """任务结束：关闭对应 taskbar 并复位该配置的调度状态（幂等，重复信号忽略）"""
        # 强制结束流程与任务线程收尾可能各发一次信号：已清理过则直接忽略
        if config_name not in self._bars:
            return
        bar = self._bars.pop(config_name, None)
        if bar is not None:
            _dismiss_bar(bar)
        self._task_names.pop(config_name, None)
        self._contents.pop(config_name, None)
        ctx = get_context(config_name)
        if ctx is not None:
            ctx.fuse.reset()
            ctx.schedule.reset()
        signal.set_status_for.emit(config_name, self.tr("无任务"))
        logger.info(f'=== [{config_name}] Thread END ===')

    def _create_bar(self, config_name: str, display_name: str, parent):
        _purge_deleted_bars(parent)
        bar = ProgressBar(
            title=f'[{config_name}]',
            content=display_name,
            orient=Qt.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=-1,
            parent=parent,
            config_name=config_name
        )
        # 不能连接destroyed信号，会导致正常结束也会触发stop信号，导致reset失效
        bar.closeButton.clicked.connect(lambda checked=False, name=config_name: self.stop(name))
        bar.show()
        self._bars[config_name] = bar


# 任务栏管理器单例（多开）；任务编排入口 task_service 在 scripts/task/service.py
taskbar = TaskbarManager()
