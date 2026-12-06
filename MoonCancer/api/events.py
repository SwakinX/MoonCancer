# coding: utf-8
"""事件总线（契约《api-contract.md》§3.22 / §4）。

环形缓冲（默认 1000 条）+ 实例内单调递增 seq；emit 线程安全（事件来源有
任务线程 task.progress、HTTP 线程 confirm/pause、UI 主线程 submitted/
finished 直连回调），统一在锁内分配 seq 并入队。

query(since)：游标轮询。since 省略 = 从当前最新开始（只收新事件，返回空表）；
since 落在缓冲外（< 最旧可用 seq）抛 EventsTruncatedError（HTTP 层映射 410
EVENTS_TRUNCATED，detail.oldest_seq 供客户端重建基线）。

task_service.submitted/finished Qt 信号 → task.started/task.finished 映射
（契约 §4 发射点 service.py:264 finished 信号处）：
- finished code 1/2/3 → status completed/terminated/failed（附录 B）；
- duration_s：信号载荷只有 (config_name, msg, code)，本模块以 submitted 时刻
  的单调时间戳自计 wall 时长——**未扣除暂停时长**（service.py:253 的
  elapsed-paused 在线程收尾处才可得，为免深侵入 service 本字段为近似值，
  与契约的偏差在阶段报告标注）；
- task.started 的 task 字段：submitted 信号载荷不含任务类型（current_task
  由任务线程随后在 start_task 内设置，信号时点读取必为 None），先取
  best-effort，取不到置 null（偏差已标注）。

Qt 信号直连普通函数：任意线程 emit 均在 emit 线程内同步回调（无需事件循环）；
slot 内部吞异常——事件层故障不得影响任务编排主流程。测试以 FakeSignal 注入
（见 tests/test_api_events.py），避免 Qt 依赖。
"""
import logging
import threading
import time
from collections import deque

from .errors import EventsTruncatedError

logger = logging.getLogger('MC.api.events')

# 环形缓冲容量（契约 §3.22：1000 条）
MAX_BUFFER = 1000

# finished code → task.finished.status（契约 §4：1/2/3 → completed/terminated/failed）
FINISHED_STATUS = {1: 'completed', 2: 'terminated', 3: 'failed'}


class EventBus:
    """线程安全事件总线：emit / query / last_seq。"""

    def __init__(self, max_buffer: int = MAX_BUFFER):
        self._lock = threading.Lock()
        self._buf = deque(maxlen=max_buffer)   # 完整事件信封 {seq, ts, type, cfg, data}
        self._seq = 0
        self._start_ts = {}                    # cfg -> submitted 时刻（duration_s 自计）
        self._pending_override = {}            # cfg -> 原始蛇形覆盖 dict（task.started 一次性载荷）
        self._start_lock = threading.Lock()

    # ---- 发射 ----

    def emit(self, type_: str, cfg=None, data: dict = None) -> dict:
        """发一条事件：分配 seq（实例内单调递增）并入环形缓冲，返回事件信封。"""
        with self._lock:
            self._seq += 1
            ev = {'seq': self._seq, 'ts': time.time(), 'type': type_, 'cfg': cfg,
                  'data': data if data is not None else {}}
            self._buf.append(ev)
            return ev

    # ---- 查询 ----

    def query(self, since=None):
        """游标拉取：返回 (events, last_seq)。

        - since 省略 → 空表 + 当前 last_seq（只收新事件）；
        - since 落在被挤出的区间（since < 已逐出事件数）→ EventsTruncatedError
          （detail.oldest_seq = 缓冲内最旧可用序号；HTTP 层映射 410，客户端以
          oldest_seq 或 /v1/status 重建基线）。注意：nothing 逐出时 since=0
          等早期游标照常返回全部缓冲事件，不误报 410；
        - since ≥ last_seq → 空表（无新事件）。"""
        with self._lock:
            last = self._seq
            if since is None:
                return [], last
            evicted = last - len(self._buf)     # 已被挤出缓冲的事件数（seq 1..evicted）
            if since < evicted:
                oldest = self._buf[0]['seq'] if self._buf else last + 1
                raise EventsTruncatedError(
                    f'事件游标 {since} 超出环形缓冲（最旧可用 {oldest}）',
                    detail={'oldest_seq': oldest})
            events = [e for e in self._buf if e['seq'] > since]
            return events, last

    def last_seq(self) -> int:
        with self._lock:
            return self._seq

    def clear(self):
        """清空缓冲并归零 seq（仅测试/进程内重建基线用）"""
        with self._lock:
            self._buf.clear()
            self._seq = 0
        with self._start_lock:
            self._start_ts.clear()
            self._pending_override.clear()

    # ---- task.started 的 config_override 一次性载荷 ----

    def set_pending_override(self, cfg: str, override: dict) -> None:
        """登记下一次 task.started 的 config_override 载荷（api 提交路径置位）。

        submitted 信号在提交内同步发射，on_task_submitted 取走即消费——
        一次性传递，无需随信号扩参。"""
        with self._start_lock:
            self._pending_override[cfg] = dict(override)

    def pop_pending_override(self, cfg: str):
        """取走登记的 config_override 载荷（未登记返回 None）。

        提交失败/未提交路径亦用它清理——残留会让该配置下一轮 task.started
        误带上轮覆盖。"""
        with self._start_lock:
            return self._pending_override.pop(cfg, None)

    # ---- task_service 信号映射（契约 §4 阶段 2 事件） ----

    def on_task_submitted(self, config_name: str, display: str = '', *_args):
        """task_service.submitted(cfg, display, parent, show_bar) → task.started

        同步记录起始时间戳供 finished 的 duration_s 自计；config_override 取
        提交路径登记的一次性载荷（未传为 null）。"""
        task = None
        try:
            from scripts.task.context import get_context
            ctx = get_context(config_name)
            cur = ctx.task_manager.current_task if ctx is not None else None
            task = cur.task_type.value if cur is not None else None
        except Exception as e:      # 上下文未建/manager 异常：task 置 null 不阻断
            logger.debug(f'task.started 的 task 字段解析失败（置 null）: {e!r}')
        with self._start_lock:
            self._start_ts[config_name] = time.monotonic()
        self.emit('task.started', config_name,
                  {'task': task, 'display': display,
                   'config_override': self.pop_pending_override(config_name)})

    def on_task_finished(self, config_name: str, msg: str = '', code: int = 0):
        """task_service.finished(cfg, msg, code) → task.finished

        code 1/2/3 → status completed/terminated/failed；未知 code 按契约
        枚举外处理：仍发事件、status 置 null。duration_s 为 wall 时长
        （未扣暂停时长，见模块 docstring 偏差说明）；无起始时间戳（事件层
        晚于任务启动绑定等）时省略字段。kind 为停止终态富化（契约 §4）：
        读任务线程收尾写入的 ctx.last_stop['kind']（service._run_task，先于
        finished 信号），正常完成 None；上下文不可得/旧属性缺失缺省 null。"""
        with self._start_lock:
            started = self._start_ts.pop(config_name, None)
        data = {'msg': str(msg), 'code': code, 'status': FINISHED_STATUS.get(code)}
        if started is not None:
            data['duration_s'] = round(max(0.0, time.monotonic() - started), 1)
        data['kind'] = _last_stop_kind(config_name)
        # 进程歧义终态附候选清单：agent 据此选 pid 预登记后 restart，
        # 与 task/start wait=true 终态响应的 candidates 同源同形状
        if data['kind'] == 'CE_AMBIGUOUS':
            data['candidates'] = _attach_ambiguous_candidates(config_name)
        self.emit('task.finished', config_name, data)
        # quest.stuck 补发（契约 §4 事件表，阶段 4）：QUEST_STUCK 终态在
        # task.finished 之外补一条卡关现场事件（载荷从 ctx.last_stuck 读，
        # scripts 层 QUEST_STUCK 触发点写回；读取失败降级最小载荷不阻断）
        if data['kind'] == 'QUEST_STUCK':
            self.emit('quest.stuck', config_name, _quest_stuck_payload(config_name))

    def emit_task_progress(self, cfg: str, battles_delta=0, drop_delta=0,
                           total_battles=0, total_drops=0) -> dict:
        """task.progress（契约 §4；manager.update_battle_result 增量累加处发射）"""
        return self.emit('task.progress', cfg, {
            'battles_delta': battles_delta, 'drop_delta': drop_delta,
            'total_battles': total_battles, 'total_drops': total_drops,
        })


# 进程内单例（server/confirm 共用；测试可整体替换 _bus）
_bus = EventBus()


def _last_stop_kind(config_name: str):
    """读取任务线程收尾写入的停止终态 kind（scripts/task/service.py 的
    ctx.last_stop）；上下文不可得/属性缺失/形状不符一律 None 不阻断。

    事件层不反向依赖任务收尾时机：finished 信号发射前 last_stop 必已写入
    （service._run_task finally 的写入顺序保证）。"""
    try:
        from scripts.task.context import get_context
        ctx = get_context(config_name)
        last_stop = getattr(ctx, 'last_stop', None) if ctx is not None else None
        if isinstance(last_stop, dict):
            kind = last_stop.get('kind')
            return str(kind) if kind is not None else None
    except Exception as e:
        logger.debug(f'task.finished 的 kind 解析失败（置 null）: {e!r}')
    return None


def _quest_stuck_payload(config_name: str) -> dict:
    """quest.stuck 载荷（契约 §4：{reason, battle_state, shots}）。

    从 ctx.last_stuck（scripts 层 QUEST_STUCK 触发点写回的存档摘要）读取；
    battle_state 本期恒 null（占位契约形状——结构化战斗导出接线后补）；
    shots 为存档相对 logs/ 的引用（QUEST_STUCK_{ts}/shot_00N.png，
    GET /v1/shots/{id} 直读）。读取失败/形状不符安全降级：发最小载荷
    （reason/shots 置空）——卡关确已发生（kind 命中），事件流不应缺位。"""
    try:
        from scripts.task.context import get_context
        ctx = get_context(config_name)
        stuck = getattr(ctx, 'last_stuck', None) if ctx is not None else None
        if isinstance(stuck, dict):
            shots = stuck.get('shots')
            return {'reason': stuck.get('reason'),
                    'battle_state': None,
                    'shots': [str(s) for s in shots] if shots else []}
    except Exception as e:
        logger.debug(f'quest.stuck 载荷解析失败（降级最小载荷）: {e!r}')
    return {'reason': None, 'battle_state': None, 'shots': []}


def _attach_ambiguous_candidates(config_name: str) -> list:
    """进程歧义终态的候选清单（契约 §4：kind=CE_AMBIGUOUS 时随
    task.finished 携带）。读 ctx.last_attach_ambiguous['candidates']（选择流程
    触发时写入，每项 {pid,name,start,owner,last_used,enabled}）；上下文不可得/
    形状不符返回空表不阻断。"""
    try:
        from scripts.task.context import get_context
        ctx = get_context(config_name)
        rec = getattr(ctx, 'last_attach_ambiguous', None) if ctx is not None else None
        if isinstance(rec, dict):
            return [dict(e) for e in rec.get('candidates', [])]
    except Exception as e:
        logger.debug(f'进程歧义候选解析失败（置空表）: {e!r}')
    return []


def get_bus() -> EventBus:
    """当前事件总线单例（经由函数访问，测试替换 _bus 后无需重绑路由）"""
    return _bus


# ---- task_service 信号绑定（server 启动时调用；可注入假 service 供测试） ----

_bound_service = None


def bind_task_service(service=None) -> bool:
    """连接 task_service.submitted/finished（已绑定同一实例时幂等跳过）。

    service 省略取 scripts.task.service.task_service 单例（Qt Signal 直连
    普通函数即可，无需事件循环——契约约定信号可从任意线程 emit）。"""
    global _bound_service
    if service is None:
        from scripts.task.service import task_service
        service = task_service
    if _bound_service is service:
        return False
    unbind_task_service()
    service.submitted.connect(_bus.on_task_submitted)
    service.finished.connect(_bus.on_task_finished)
    _bound_service = service
    return True


def unbind_task_service():
    """断开信号绑定（stop_server 时调用；未绑定为幂等空操作）"""
    global _bound_service
    if _bound_service is None:
        return
    try:
        _bound_service.submitted.disconnect(_bus.on_task_submitted)
        _bound_service.finished.disconnect(_bus.on_task_finished)
    except Exception as e:      # Qt disconnect 已断连接会抛 RuntimeError：容忍
        logger.debug(f'事件信号解绑异常（忽略）: {e!r}')
    _bound_service = None
