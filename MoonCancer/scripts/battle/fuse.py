import contextlib

from common.logger import get_logger
from common.hooks import get_current_ctx
from scripts.task.cancellation import StopKind
from scripts.task.schedule import schedule
from PySide6.QtCore import QObject

logger = get_logger('Fuse')


class Fuse(QObject):
    """熔断器：检测连续未命中的自动停止（截图连续 300 帧无可匹配内容 → 任务终止）。

    计数由检测层驱动——每次 Detect 构造 increase()，任一检测命中 reset()；
    支持计数挂起（挂机等待等已知无画面的阶段）。
    """
    def __init__(self, fv=300, logsize=10):
        super().__init__()
        self.value = 0
        self.max = fv
        self.logsize = logsize
        self.log = [None] * logsize
        self.logptr = 0
        self._suspended = False
        self.stall_count = 0
        self.stall_max = 0

    def increase(self):
        """检测未命中计数 +1；连续达到阈值（300）则保存现场帧并终止任务。

        计数被挂起（挂机等待等已知无画面阶段）时跳过。"""
        if self._suspended:
            return
        logger.debug(f'{self.value}')
        self.value += 1
        if self.value >= self.max:
            self.save()
            schedule.stop('Fused', kind=StopKind.FUSED)
            schedule.sleep(10)

    def reset(self, detect=None):
        """检测命中：计数清零，并把该检测帧记入现场环形缓冲"""
        self.value = 0
        if detect is not None and detect is not self.log[(self.logptr - 1) % self.logsize]:
            self.log[self.logptr] = detect
            self.logptr = (self.logptr + 1) % self.logsize
        return True

    def save(self, path='../logs'):
        """把环形缓冲中的检测帧保存到指定目录（熔断现场）"""
        [self.log[(i + self.logptr) % self.logsize].save(f'{path}/Fuse_{i:02}') for i in range(self.logsize) if self.log[(i + self.logptr) % self.logsize]]

    def suspend_counting(self):
        """挂起计数（挂机等待等已知无画面阶段调用；结束需 resume_counting）"""
        self._suspended = True

    def resume_counting(self):
        """恢复计数（并清零，避免恢复瞬间残留计数触发熔断）"""
        self._suspended = False
        self.value = 0

    @contextlib.contextmanager
    def paused(self):
        """外部观察窗口挂起熔断计数：API 轮询不得推进任务线程的熔断节奏。
        退出恢复**先前**挂起态（区别于 resume_counting 的清零语义）——窗口内
        任务线程的 suspend/resume 不被吞（替代 api 层对 _suspended 的私有访问）。"""
        prev = self._suspended
        self._suspended = True
        try:
            yield
        finally:
            self._suspended = prev

    def stall_reset(self, max_count):
        """编队卡住看门狗：重置卡住计数（Battle/Main.formation 入口调用）。

        计数达到阈值时 stall_tick 返回 True，由调用方 raise ScriptStop(STALL)
        停止任务（设计 §4.2 停滞信号：触发即停，终态经 API 同步返回）——
        原弹托盘提醒仅人值守可用，改为停止型信号后无人值守可感知。"""
        self.stall_max = max_count
        self.stall_count = 0

    def stall_tick(self) -> bool:
        """编队循环每轮 +1；达到阈值返回 True，调用方负责停止任务（触发即停）。

        返回 True 表示达到阈值；停止由调用方经 ScriptStop→TaskService 终止链路
        处理（toast / Stop_*.png / API 终态）。"""
        if self.stall_max <= 0:
            return False
        self.stall_count += 1
        if self.stall_count >= self.stall_max:
            self.stall_count = 0
            logger.info('编队循环停滞，触发停止（设计 §4.2）')
            return True
        return False


# UI/全局 Fuse 实例（主线程与未绑定上下文的线程使用）
_ui_fuse = Fuse()


class _FuseProxy:
    """熔断器代理：任务线程转发到所属上下文的 Fuse，其余线程使用全局实例"""

    def _target(self) -> Fuse:
        ctx = get_current_ctx()
        return ctx.fuse if ctx is not None else _ui_fuse

    def __getattr__(self, name):
        return getattr(self._target(), name)

    def __setattr__(self, name, value):
        setattr(self._target(), name, value)


# 全局 Fuse 实例（代理，按线程上下文转发）
fuse = _FuseProxy()
