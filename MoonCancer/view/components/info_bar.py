"""通用 InfoBar 提示设施：UI 父级解析、后台任务忙碌条与各类提示条。

任务条(ProgressBar)见 task_progress_bar.py，多开任务栏管理器见 taskbar_manager.py。"""
from PySide6.QtCore import Qt, QObject, QCoreApplication
from PySide6.QtWidgets import QApplication
import threading
from qfluentwidgets import InfoBarIcon, InfoBar, InfoBarPosition, IndeterminateProgressRing
from common.signal import signal
from scripts.task.schedule import ScriptStop
from common.logger import get_logger
logger = get_logger("InfoBar")


def resolve_ui_parent(parent=None):
    """解析 InfoBar/弹窗的父级：优先显式指定，其次主窗口。

    主窗口失焦/最小化时 QApplication.activeWindow() 可能返回 None，
    此时按顶层窗口查找 MSFluentWindow 实例兜底。"""
    if parent is not None:
        return parent
    for w in QApplication.topLevelWidgets():
        if w.inherits('MSFluentWindow'):
            return w
    return QApplication.activeWindow()


class ScreenInfoSkip(Exception):
    """后台检测任务的预期跳过场景（非错误）：str(e) 为应展示给用户的提示"""


def run_in_background(parent, work, on_done, title, content):
    """后台线程执行 work()，完成后经 ui_request 回主线程回调 on_done(result)。

    on_done 收到 ('ok', work返回值) / ('skip', 提示文本) / ('err', 异常)；
    期间在 parent（缺省主窗口）顶部显示带进度环的忙碌提示，完成或出错后自动关闭。
    work 内部不得触碰任何 Qt 控件。"""
    bar = InfoBar.new(
        InfoBarIcon.INFORMATION, title, content,
        orient=Qt.Horizontal, isClosable=False,
        position=InfoBarPosition.TOP, duration=-1, parent=resolve_ui_parent(parent))
    ring = IndeterminateProgressRing(bar)
    ring.setFixedWidth(16)
    ring.setFixedHeight(16)
    bar.addWidget(ring)

    def worker():
        try:
            res = ('ok', work())
        except ScreenInfoSkip as e:
            res = ('skip', str(e))
        except ScriptStop as e:
            # 界面后台任务中的 ScriptStop（占用/超时等）属预期跳过场景
            res = ('skip', str(e).replace('Script Stopped: ', ''))
        except Exception as e:
            logger.exception(f"后台任务失败: {e}")
            res = ('err', e)
        signal.ui_request.emit(lambda: (bar.close(), on_done(res)))

    threading.Thread(target=worker, daemon=True, name='UIBackground').start()


def clear_layout(layout, new_parent=None):
    """清除布局但保留控件的父窗口关系"""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            layout.removeWidget(widget)
        elif item.layout() is not None:
            clear_layout(item.layout(), new_parent)

class Info_Bar(QObject):

    def __init__(self):
        super().__init__()

    def creatUpdateAsetsBar(self, parent = None):
        from .task_progress_bar import ProgressBar
        progress_bar = ProgressBar(
        title="",
        content=QCoreApplication.translate('Info_Bar', "正在下载并更新资源文件，请稍候..."),
        orient=Qt.Horizontal,
        isClosable=False,
        duration=-1,
        position=InfoBarPosition.BOTTOM,
        parent=parent
        )
        progress_bar.pauseButton.setVisible(False)
        progress_bar.show()
        return progress_bar

    def createInfoInfoBar(self, content):
        content = content
        w = InfoBar(
            icon=InfoBarIcon.INFORMATION,
            title=QCoreApplication.translate('Info_Bar', "帮助"),
            content=content,
            orient=Qt.Vertical,
            isClosable=True,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=-1,
            parent=self
        )
        w.closeButton.setVisible(True)
        w.show()

    def createSuccessInfoBar(self, content):
        InfoBar.success(
            title=QCoreApplication.translate('Info_Bar', "成功"),
            content=content,
            orient=Qt.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=3000,
            parent=self
        )

    def createWarningInfoBar(self, content):
        InfoBar.warning(
            title=QCoreApplication.translate('Info_Bar', "警告"),
            content=content,
            orient=Qt.Horizontal,
            isClosable=False,
            position=InfoBarPosition.TOP,
            duration=4000,
            parent=self
        )

    def createErrorInfoBar(self, content):
        InfoBar.error(
            title=QCoreApplication.translate('Info_Bar', "错误"),
            content=content,
            orient=Qt.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=-1,    # won't disappear automatically
            parent=self
        )

    def createprogressbar(self):
        info_bar = InfoBar(
            icon=InfoBarIcon.INFORMATION,
            title=QCoreApplication.translate('Info_Bar', "执行中"),
            content=QCoreApplication.translate('Info_Bar', "请等待..."),
            orient=Qt.Horizontal,
            isClosable=False,
            position=InfoBarPosition.BOTTOM_RIGHT,
            duration=-1,    # won't disappear automatically
            parent=self
        )
        spinner = IndeterminateProgressRing()
        spinner.setFixedSize(40, 40)
        spinner.setStrokeWidth(4)
        info_bar.addWidget(spinner)
        return info_bar
