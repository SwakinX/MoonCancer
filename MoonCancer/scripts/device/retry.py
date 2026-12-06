# coding: utf-8
"""设备后端通用重试装饰器工厂（nemu/ld_opengl 共用）。

分支行为与两后端既有 retry 逐一对齐：
- RequestHumanTakeover：不可恢复，直接中断（耗尽后同样抛出，请求人工接管）；
- incompatible：环境不兼容类异常（如 MuMu12/雷电版本过低），中断；
- timeout：调用超时类异常，不重连直接重试（nemu 的 JobTimeout/TimeoutError）；
- reconnect：需重建连接的异常（nemu 的 NemuIpcError / ld 的 LDOpenGLError），
  先调 self.reconnect() 再试；
- 其余异常：按未知错误（可能是截断的图）处理，直接重试。
重试节奏 retry_sleep 与次数 RETRY_TRIES 为两后端共享常量。

reference: [ https://github.com/LmeSzinc/AzurLaneAutoScript/blob/master/module/device/method/nemu_ipc.py ]
"""
import time
from functools import wraps
from typing import Callable

from common.logger import get_logger

logger = get_logger("DeviceRetry")

RETRY_TRIES = 5
RETRY_DELAY = 3


def retry_sleep(trial):
    if trial == 0:
        return 0
    elif trial == 1:
        return 0
    elif trial == 2:
        return 1
    else:
        return RETRY_DELAY


class RequestHumanTakeover(Exception):
    # Request human takeover
    # Alas is unable to handle such error, probably because of wrong settings.
    pass


def make_retry(*, incompatible: tuple = (), reconnect: tuple = (), timeout: tuple = (),
              screenshot_timeout: bool = False, log=None) -> "Callable":
    """构造后端专用 retry 装饰器。

    Args:
        incompatible: 触发立即中断的异常元组（环境不兼容）。
        reconnect: 触发 self.reconnect() 后重试的异常元组。
        timeout: 不重连直接重试的异常元组。
        screenshot_timeout: screenshot 方法按重试轮次延长 timeout 参数（nemu 专用行为）。
        log: 后端 logger（缺省用本模块 logger）。

    Returns:
        装饰器（作用于绑定方法，self 为所在实例）。
    """
    log = log or logger

    def retry(func):
        @wraps(func)
        def retry_wrapper(self, *args, **kwargs):
            init = None
            for trial in range(RETRY_TRIES):
                # Extend timeout on retries
                if screenshot_timeout and func.__name__ == 'screenshot':
                    _timeout = retry_sleep(trial)
                    if _timeout > 0:
                        kwargs['timeout'] = _timeout
                try:
                    if callable(init):
                        time.sleep(retry_sleep(trial))
                        init()
                    return func(self, *args, **kwargs)
                except RequestHumanTakeover:
                    break
                # Can't handle（环境不兼容，升级模拟器版本才能解决）
                except incompatible as e:
                    log.error(e)
                    break
                except timeout:
                    log.warning(f'Func {func.__name__}() call timeout, retrying: {trial}')

                    def init():
                        pass
                except reconnect as e:
                    log.error(e)

                    def init():
                        self.reconnect()
                # Unknown, probably a trucked image
                except Exception as e:
                    log.exception(e)

                    def init():
                        pass

            log.critical(f'Retry {func.__name__}() failed')
            raise RequestHumanTakeover

        return retry_wrapper

    return retry
