import threading
import time

from scripts.task.cancellation import ScriptStop, StopKind, StopToken  # noqa: F401  ScriptStop 再导出（现有 raise 站点经此导入）

# API 观察线程的暂停豁免（api.ctxbind.bind 进入时置位/退出还原）：
# 暂停语义面向任务线程（API 介入时经 task/pause 静默全套 ctx 线程）；介入方
# 自身的观察/动作不得被 checkSuspend 死等——豁免只跳过挂起等待，停止检查仍生效
_bypass_local = threading.local()


def set_suspend_bypass(on: bool) -> None:
    """置位/复位当前线程的暂停豁免（api 层绑定上下文时使用；嵌套由调用方保存恢复）"""
    _bypass_local.on = bool(on)


def suspend_bypassed() -> bool:
    """当前线程是否处于暂停豁免（bind 保存/还原用）"""
    return getattr(_bypass_local, 'on', False)


class Schedule:
    """
    脚本调度与控制类：暂停控制 + 停止令牌托管。

    停止状态由 StopToken 承载（scripts/task/cancellation.py）——stop/checkStop
    委托到令牌；暂停仍由本类管理。每个任务上下文持有独立实例。
    """
    speed = 1

    def __init__(self):
        """暂停标志复位 + 停止令牌就绪。"""
        self.reset()
        self._token = StopToken()
        self._token_provider = None   # () -> StopToken：ctx 绑定后始终返回当前轮令牌

    def bind_token(self, provider) -> None:
        """绑定停止令牌提供者（TaskContext 构造时调用，返回当前轮令牌）"""
        self._token_provider = provider

    @property
    def token(self) -> StopToken:
        """当前轮停止令牌（未绑定 provider 时使用自持令牌）"""
        if self._token_provider is not None:
            return self._token_provider()
        return self._token

    def new_token(self) -> StopToken:
        """开启新一轮任务：更换停止令牌并返回（旧令牌保持 cancelled，旧辅助线程自然退出）"""
        self._token = StopToken()
        return self._token

    def reset(self):
        """重置暂停标志与暂停累计（新一轮任务开始；停止状态归 token 所有，不在此清
        ——旧辅助线程依赖其 cancelled 态退出）"""
        self._pauseFlag = False
        self._paused_total = 0.0
        self._pause_started = None

    def stop(self, msg: str = 'Stopped', kind: StopKind = StopKind.GENERIC):
        """置位停止令牌，任务线程在下一检查点抛出 ScriptStop。"""
        self.token.cancel(msg, kind)

    def checkStop(self):
        """检查停止令牌，已取消则抛出 ScriptStop（携带 reason/kind）。"""
        token = self.token
        if token.is_cancelled:
            raise ScriptStop(token.reason or 'Unknown Reason', token.kind)

    def is_cancelled(self) -> bool:
        """停止令牌是否已置位（旧 isStoped 的布尔化等价）"""
        return self.token.is_cancelled

    def isPaused(self):
        return self._pauseFlag

    def pause(self):
        """切换暂停状态。"""
        self.setPause(not self._pauseFlag)

    def setPause(self, pause: bool):
        """置位暂停标志并维护暂停区间记录（供任务耗时扣除暂停时长）"""
        if pause == self._pauseFlag:
            return
        if pause:
            self._pause_started = time.time()
        elif self._pause_started is not None:
            self._paused_total += time.time() - self._pause_started
            self._pause_started = None
        self._pauseFlag = pause

    def paused_seconds(self) -> float:
        """本轮任务累计暂停秒数（暂停进行中实时计入）"""
        total = self._paused_total
        if self._pause_started is not None:
            total += time.time() - self._pause_started
        return total

    def checkSuspend(self):
        """若处于暂停状态，则持续等待，期间可响应停止请求。

        API 观察线程豁免挂起等待（set_suspend_bypass）：介入方（task/pause）
        可边暂停任务边观察/操作；停止令牌检查不豁免（任务停止中快速失败）。"""
        if suspend_bypassed():
            self.checkStop()
            return
        while self._pauseFlag:
            self.checkStop()
            time.sleep(.07)

    def sleep(self, x, part=.01):
        """按指定时间休眠（秒），期间可响应暂停和停止；part 为检查间隔（秒）。"""
        self.checkSuspend()
        self.checkStop()
        if x <= 0: return
        timer = time.time() + (x - part) / self.speed
        while time.time() < timer:
            self.checkSuspend()
            self.checkStop()
            time.sleep(part / self.speed)
        time.sleep(max(0, timer + part / self.speed - time.time()))


# UI/全局调度实例（主线程与未绑定上下文的线程使用）
_ui_schedule = Schedule()


class _ScheduleProxy:
    """调度器代理：任务线程转发到所属上下文的 Schedule，其余线程使用全局实例"""

    def _target(self) -> Schedule:
        from common.hooks import get_current_ctx  # 经钩子取上下文（context 载入时注册），schedule 不反向依赖 context
        ctx = get_current_ctx()
        return ctx.schedule if ctx is not None else _ui_schedule

    def __getattr__(self, name):
        return getattr(self._target(), name)

    def __setattr__(self, name, value):
        setattr(self._target(), name, value)


# 全局调度实例（代理，按线程上下文转发）
schedule = _ScheduleProxy()
# 未绑定上下文的线程落到的全局实例公开别名（testGUI 重连场景的令牌恢复用；
# 绑定了 ctx 的线程经代理走 ctx.schedule，与此实例无关）
ui_schedule = _ui_schedule
