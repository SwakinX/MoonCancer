# coding: utf-8
"""任务停止令牌：一轮任务生命周期的唯一停止状态源。

全部停止通道统一为单一 StopToken：

- schedule.stop(msg, kind) 委托到所属上下文的 token；
- guardian/skip_monitor/_launch_fgo_loop 等辅助线程在任务启动时
  捕获本轮 token（闭包），下一轮任务更换新 token 后，旧线程轮询
  旧 token 恒 cancelled，自然退出（消除复活/竞态窗口）；
- StopKind 决定停止后的行为差异：现场截图（_save_scene_snapshot）
  仅对排查有价值的种类触发（用户主动停止/强制结束/预检失败不截图）。
"""
import threading
from enum import Enum


class StopKind(Enum):
    """停止种类：screenshot 决定停止后是否保存现场截图（_task_wrapper 消费）"""

    GENERIC = 'generic'             # 未分类异常：截图
    USER_STOP = 'user_stop'         # 用户主动结束（任务条"结束"按钮）
    FORCE_STOP = 'force_stop'       # 标题栏强制结束
    DEVICE_RESET = 'device_reset'   # 仅重置/设备销毁
    PRECHECK_FAIL = 'precheck'      # 启动预检失败（模拟器/游戏未运行等，画面无排查价值）
    FUSED = 'fused'                 # 熔断（现场帧已由 fuse.save 另存）
    STALL = 'stall'                 # 循环停滞（编队/攻击循环看门狗，设计 §4.2：触发即停，终态经 API 同步返回）
    QUEST_STUCK = 'quest_stuck'     # 关卡卡关（同面超 N 回合未推进，设计 §9.1：触发即停+托盘通知+存档）
    MAINTENANCE = 'maintenance'     # 游戏维护
    DATA_UPDATE = 'data_update'     # 数据更新
    CE_AMBIGUOUS = 'ce_ambiguous'   # 模拟器进程歧义（多个空闲同名进程且无法按实例解析：API 驱动的流程不弹人工
                                    # 选择窗，触发即停——终态携带候选清单，预登记 pid 后 restart）

    @property
    def screenshot(self) -> bool:
        """停止后是否保存现场截图（预检/用户/强停/设备重置无排查价值，不截）"""
        return self not in _NO_SCREENSHOT


# 不保存现场截图的种类（消息本身即完整记录，画面无排查价值）
_NO_SCREENSHOT = frozenset({
    StopKind.USER_STOP, StopKind.FORCE_STOP, StopKind.DEVICE_RESET, StopKind.PRECHECK_FAIL,
    StopKind.CE_AMBIGUOUS,
})


class ScriptStop(Exception):
    """脚本流程中断（沿任务线程检查点上传）。

    kind 记录停止种类：_task_wrapper 据此决定是否保存现场截图，
    不做消息子串匹配。直接 raise 的站点缺省 GENERIC。"""

    def __init__(self, reason: str = 'Unknown Reason', kind: StopKind = StopKind.GENERIC):
        Exception.__init__(self, f'Script Stopped: {reason}')
        self.reason = reason
        self.kind = kind


class StopToken:
    """一轮任务的停止状态：cancel 首次生效（幂等），reset 开启新一轮。"""

    def __init__(self):
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._reason = ''
        self._kind = StopKind.GENERIC

    def cancel(self, reason: str, kind: StopKind = StopKind.GENERIC) -> None:
        """置位停止状态（幂等：首个 cancel 的 reason/kind 生效）"""
        with self._lock:
            if self._event.is_set():
                return
            self._reason = reason
            self._kind = kind
            self._event.set()

    def reset(self) -> None:
        """清空停止状态（仅应在无线程依赖本令牌时调用——常规流程用换新令牌代替）"""
        with self._lock:
            self._reason = ''
            self._kind = StopKind.GENERIC
            self._event.clear()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    @property
    def reason(self) -> str:
        return self._reason

    @property
    def kind(self) -> StopKind:
        return self._kind
