# coding: utf-8
"""上下文感知的通知辅助：脚本侧统一通过本模块发射 UI 信号，
按当前线程所属任务上下文自动附带配置名，UI 侧据此路由到对应的 taskbar/状态。"""
import threading
import time

from common.logger import get_logger
from common.signal import signal

logger = get_logger("Notify")


def current_config_name() -> str:
    """当前线程所属配置名；无上下文（主线程/UI）返回 None"""
    try:
        from scripts.task.context import current_ctx
        ctx = current_ctx()
        return ctx.name if ctx is not None else None
    except Exception:
        return None


def set_content(content: str, callback=None):
    """更新任务 taskbar 内容（按上下文路由）"""
    name = current_config_name()
    if name:
        signal.set_content_for.emit(name, content, callback)
    else:
        logger.debug('set_content 无任务上下文（无消费方），忽略')


def tray_notify(title: str, message: str, icon: str = 'info', msecs: int = 3000):
    """托盘通知（按上下文附带配置名前缀）"""
    name = current_config_name()
    if name:
        signal.tray_notify_for.emit(name, title, message, icon, msecs)
    else:
        signal.tray_notify.emit(title, message, icon, msecs)


def ui_call(fn, timeout: float = None, interrupt=None, interval: float = 0.2):
    """在工作线程中把 fn 派发到主线程执行并阻塞等待返回值；主线程直接执行。

    用于 pymem 进程选择等需要弹窗的场景。缺省无限等待（选择节奏由用户决定，
    不做超时中断）——注意此时调用线程**没有任何检查点**，停止令牌不会被响应
    （真机回归：进程选择窗弹出后 task/stop 置位的令牌永无检查点，任务线程
    卡死）。需要响应主动结束/外部代答的调用方传 interrupt：等待期间每 interval
    秒在调用线程调用一次，其抛出即中断等待——调用方应先让主线程的 fn 尽快
    结束（如关闭对话框），否则模态框留在主线程阻塞界面。"""
    if threading.current_thread() is threading.main_thread():
        return fn()
    result = {}
    done = threading.Event()

    def run():
        try:
            result['value'] = fn()
        except BaseException as e:
            result['error'] = e
        finally:
            done.set()

    signal.ui_request.emit(run)
    if interrupt is None:
        if not done.wait(timeout):
            raise TimeoutError('UI call timeout')
    else:
        deadline = None if timeout is None else time.monotonic() + timeout
        while not done.wait(interval):
            interrupt()               # 抛出即中断等待（停止令牌/外部代答）
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError('UI call timeout')
    if 'error' in result:
        raise result['error']
    return result.get('value')
