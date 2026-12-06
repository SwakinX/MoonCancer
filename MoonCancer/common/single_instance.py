# coding:utf-8
"""单实例支持（仅打包版启用，由 main.py 按打包检测决定是否调用）。

- 占用判定：命名互斥量（进程存活期间持有，退出自动释放）
- 显示请求：自动复位的命名事件；等待线程触发回调后由 Qt 信号投递到 UI 线程
- 通知不丢失：即使首个实例尚在启动、监听线程未就绪，SetEvent 置位的事件
  状态也会保留到首次 WaitForSingleObject
- 按路径区分实例：互斥量/事件名带当前 exe 路径哈希，单实例只对同一路径的
  副本生效，其他路径的副本（app-<版本> 多版本共存、其他目录拷贝）互不影响

全部使用 kernel32 内核对象，不依赖 PySide6.QtNetwork（构建脚本会裁剪
QtNetwork.pyd，见 build.ps1）。权限边界：同用户跨完整性级别默认可打开/等待，
但 SetEvent 需写权限（EVENT_MODIFY_STATE），普通权限实例向管理员权限实例
通知会被 no-write-up 拒绝，此时 notify_existing_instance 返回 False、
本次启动继续（降级为双开，不会静默丢启动）。
"""
import ctypes
import hashlib
import os
import sys
import threading
from ctypes import wintypes

from common.logger import get_logger

logger = get_logger('single_instance')

_k32 = ctypes.WinDLL('kernel32', use_last_error=True)
_k32.CreateMutexW.restype = wintypes.HANDLE
_k32.CreateMutexW.argtypes = [wintypes.LPCVOID, wintypes.BOOL, wintypes.LPCWSTR]
_k32.CreateEventW.restype = wintypes.HANDLE
_k32.CreateEventW.argtypes = [wintypes.LPCVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
_k32.OpenEventW.restype = wintypes.HANDLE
_k32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
_k32.SetEvent.argtypes = [wintypes.HANDLE]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.WaitForSingleObject.restype = wintypes.DWORD
_k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]

ERROR_ALREADY_EXISTS = 183
WAIT_OBJECT_0 = 0
INFINITE = 0xFFFFFFFF
EVENT_MODIFY_STATE = 0x0002

_mutex_handle = None
_event_handle = None


def _instance_names():
    """按当前 exe 路径生成互斥量/事件名（同一 exe 才属于同一单实例组）。"""
    try:
        exe_path = os.path.normcase(os.path.abspath(sys.executable))
    except Exception:
        exe_path = os.path.normcase(os.path.abspath(sys.argv[0]))
    tag = hashlib.sha1(exe_path.encode('utf-8')).hexdigest()[:16]
    mutex = rf'Local\MoonCancer.SingleInstance.{tag}.Mutex'
    event = rf'Local\MoonCancer.SingleInstance.{tag}.ShowEvent'
    return mutex, event


def notify_existing_instance() -> bool:
    """已有同路径打包版实例在运行时，触发其显示事件并返回 True。

    事件不存在，或触发失败（如普通→管理员权限被 no-write-up 拒绝），
    均返回 False，由本次启动继续，避免通知失败还静默退出丢掉启动。
    """
    mutex_name, event_name = _instance_names()
    event = _k32.OpenEventW(EVENT_MODIFY_STATE, False, event_name)
    if not event:
        return False
    ok = bool(_k32.SetEvent(event))
    _k32.CloseHandle(event)
    if not ok:
        logger.warning(f'SetEvent 失败（error={ctypes.get_last_error()}），本次启动继续')
    return ok


def claim_single_instance() -> bool:
    """首个实例占用单实例互斥量并创建显示事件；返回 False 表示已被同路径实例占用。"""
    global _mutex_handle, _event_handle
    mutex_name, event_name = _instance_names()
    mutex = _k32.CreateMutexW(None, False, mutex_name)
    if not mutex:
        return False
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        _k32.CloseHandle(mutex)
        return False
    event = _k32.CreateEventW(None, False, False, event_name)  # 自动复位
    if not event:
        _k32.CloseHandle(mutex)
        return False
    # 句柄保持打开：互斥量在进程存活期间持有，退出时由系统自动释放
    _mutex_handle = mutex
    _event_handle = event
    return True


def start_show_listener(callback) -> None:
    """启动后台线程等待显示事件。

    callback 在等待线程中被调用，需自行投递到 UI 线程
    （Qt 信号从非 UI 线程 emit 时为队列连接，天然安全）。
    """
    if _event_handle is None:
        return

    def worker():
        while True:
            if _k32.WaitForSingleObject(_event_handle, INFINITE) == WAIT_OBJECT_0:
                try:
                    callback()
                except Exception:
                    # 吞掉异常但必须留痕，否则 UI 线程侧故障无从诊断
                    logger.exception('单实例显示回调执行失败')

    threading.Thread(target=worker, daemon=True, name='SingleInstanceShow').start()
