# coding: utf-8
"""任务启动提交与终态等待（契约《api-contract.md》§3.16 / §3.28）。

task_start：/v1/task/start 的提交（契约 §3.16）。以
TaskRequest(skip_confirm=True) 经 ui_call 提交主线程（submit 的建条为同步
UI 操作，必须主线程——service.py docstring）——API 路径不弹主线程确认框；
资源消耗等策略判断由调用方（插件/客户端）自行负责。

同步终态（契约 §3.16，设计 §13 阶段3 监督模型）：受理后缺省
（wait 省略即同步）当前线程经 task_service.finished 直连槽（发射在任务线程，
threading.Event.set 线程安全；用完即 disconnect）等待终态——AI 接管场景
零轮询：任务触发停止条件（熔断/停滞）后直接结束并把终态返回发起者。
无服务端超时（任务时长不定，强制等待到终态为止）；调用被宿主取消/
断线后经重挂原语 POST /v1/task/wait（§3.28）对同一等待器机制复挂。
kind/reason 读 ctx.last_stop（service._run_task 收尾、先于 finished 发射），
battle_state 取当前帧（失败置 null），shots 扫描 submit 时刻之后落盘的
Fuse_*/Stop_* 现场（GET /v1/shots/{id} 可用）。
"""
import logging
import os
import threading
import time

from .errors import ApiError, INTERNAL, TASK_RUNNING, VALIDATION
from . import events
from .events import FINISHED_STATUS, EventsTruncatedError   # finished code → 终态 status（契约 §4，单一映射源）

logger = logging.getLogger('MC.api.confirm')


def task_start(cfg=None, task=None, auto_start=True, count=None, quest_pos=None,
               wait=True, config_override=None) -> dict:
    """/v1/task/start 全流程：cfg 解析（404）→ ui_call 提交主线程
    →（缺省）同步等终态。

    - 运行中重复提交（submit 幂等拒绝）→ 409 TASK_RUNNING；
    - 受理 → {'accepted': True}（HTTP 层映射 202；仅显式 wait=false）；
    - wait 缺省 true（契约 §3.16：监督模型强制等待——受理后当前线程等
      finished（threading.Event，直连槽过滤本配置）→ 终态 {accepted, waited:True,
      done:True, code, status, kind, reason, duration_s, battle_state, shots}
      （HTTP 层映射 200）。**无服务端超时**——任务时长不定，阻塞至终态为止；
      客户端断开不影响任务，断线后续挂用 POST /v1/task/wait（§3.28）。
    count/quest_pos 经 TaskRequest 透传（None=配置默认，契约 §3.16）。
    config_override：临时配置覆盖（蛇形字段→值，与 PATCH /v1/plans/{cfg} 同
    一词表与校验；空对象视为未传）——本轮任务内存生效不落盘、结束恢复，
    经 TaskRequest 透传 {ConfigItem 属性名: 值}。"""
    from .ctxbind import resolve_ctx
    if not isinstance(task, str) or not task:
        raise ApiError(VALIDATION, f'task 需为 TaskType 值: {task!r}', detail={'task': task})
    try:
        from common.const import TaskType
        TaskType(task)
    except ValueError:
        raise ApiError(VALIDATION, f'未知任务类型: {task}', detail={'task': task})
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= 200):
        raise ApiError(VALIDATION, f'count 需为 1~200 整数（与配置 battleCount 同域）: {count!r}',
                       detail={'count': count})
    if quest_pos is not None and (not isinstance(quest_pos, int) or isinstance(quest_pos, bool) or not 0 <= quest_pos <= 2):
        raise ApiError(VALIDATION, f'quest_pos 需为 0~2 整数: {quest_pos!r}', detail={'quest_pos': quest_pos})
    # wait 校验（契约 §3.16：bool 严格类型）；缺省 true（同步等终态）
    if not isinstance(wait, bool):
        raise ApiError(VALIDATION, f'wait 需为布尔值: {wait!r}', detail={'wait': wait})
    # config_override 校验：复用 plans 的白名单与单字段校验（同一词表同一口径）；
    # null/空对象视为未传。skip_plot 全任务可覆盖：main 缺省仍由
    # submit 的 skip_plot 预置跳剧情，覆盖 False 时任务线程内后应用者胜——
    # 想看剧情是显式意图，无需门
    override_snake = None
    if config_override is not None:
        if not isinstance(config_override, dict):
            raise ApiError(VALIDATION,
                           f'config_override 需为字段→值的 JSON 对象: {type(config_override).__name__}',
                           detail={'config_override': type(config_override).__name__})
        from . import plans
        normalized = plans.validate_override_fields(config_override)
        if normalized:
            override_snake = normalized
    ctx = resolve_ctx(cfg)
    cfg_name = ctx.name

    # 提交：submit 必须主线程（service.py docstring）→ ui_call 投递；
    # skip_confirm=True：API 路径不弹业务确认框（策略判断由调用方/插件侧负责）
    # 蛇形→ConfigItem 属性名换名在 api 层完成（scripts 层不得 import api 层）；
    # 原始蛇形 dict 另行登记为 task.started 的一次性事件载荷（提交成功即被
    # on_task_submitted 取走；提交失败/异常路径显式清理，防残留串到该配置
    # 下一轮 task.started）
    override_attrs = None
    if override_snake:
        from . import plans
        override_attrs = {plans.ATTR_BY_SNAKE[snake]: value
                          for snake, value in override_snake.items()}
        events.get_bus().set_pending_override(cfg_name, dict(override_snake))
    # 终态等待器（wait=true）先连后提交：消除"提交后任务快速完成、连接前
    # finished 已发射"的漏事件竞态；提交失败/异常路径一律解绑
    waiter = _FinalStateWaiter(cfg_name) if wait else None
    submit_ts = time.time()                     # shots 扫描基准（submit 时刻）
    if waiter is not None:
        waiter.connect()
    try:
        ok = _submit_task(cfg_name, task, bool(auto_start), count, quest_pos,
                          config_override=override_attrs)
    except BaseException:
        if override_snake:
            events.get_bus().pop_pending_override(cfg_name)
        if waiter is not None:
            waiter.disconnect()
        raise
    if not ok:
        if override_snake:
            events.get_bus().pop_pending_override(cfg_name)
        if waiter is not None:
            waiter.disconnect()
        if getattr(ctx, 'is_running', False):
            raise ApiError(TASK_RUNNING, f'配置 "{cfg_name}" 任务运行中（幂等拒绝）',
                           detail={'cfg': cfg_name})
        raise ApiError(INTERNAL, '任务提交被拒绝（主线程校验失败或并发启动）',
                       detail={'cfg': cfg_name, 'task': task})
    if waiter is None:
        logger.info(f'[API] task/start 受理: cfg={cfg_name} task={task}')
        _remember_api_task(ctx, task, count, quest_pos, auto_start, override_snake)
        return {'accepted': True}
    _remember_api_task(ctx, task, count, quest_pos, auto_start, override_snake)
    logger.info(f'[API] task/start 受理，同步等待终态: cfg={cfg_name} task={task}')
    return waiter.wait(submit_ts)


def _remember_api_task(ctx, task, count, quest_pos, auto_start,
                       override_snake) -> None:
    """受理成功后登记本次 task_start 全参快照（ctx.last_api_task）。

    task_restart 的全参重放数据源（契约 §3.18 阶段 2）：count/quest_pos/
    auto_start/override_snake 原样保存——重启时按 stored 重放提交参数，与
    task_start 同口径。setattr 直写（真实 TaskContext 与测试桩 SimpleNamespace
    均可写）；拒绝/失败路径不写（本函数只在受理成功后调用）。override_snake
    存原始蛇形 dict（重放时再换属性名）。"""
    try:
        ctx.last_api_task = {
            'task': task,
            'count': count,
            'quest_pos': quest_pos,
            'auto_start': bool(auto_start),
            'override_snake': dict(override_snake) if override_snake else None,
        }
    except Exception as e:
        logger.debug(f'last_api_task 登记失败（不影响受理）: {e!r}')


class _FinalStateWaiter:
    """task/start wait=true 的终态等待器（同步监督模型，设计 §13 阶段3）。

    task_service.finished 直连普通函数槽：任意线程 emit 均在发射线程（任务
    线程）内同步回调，threading.Event.set() 置位线程安全；等待线程 ev.wait()
    醒来后读 ctx.last_stop（service._run_task 收尾，写入先于 finished 发射，
    Event 置位建立 happens-before）组装终态响应。"""

    def __init__(self, cfg_name: str):
        self.cfg_name = cfg_name
        self.ev = threading.Event()
        self.outcome = None            # (msg, code)——finished 载荷（本配置）
        self.t0 = time.monotonic()     # duration_s 起点（提交受理时刻）
        self._slot = None

    def connect(self):
        """连接 task_service.finished，过滤本配置置位 Event（用完即解绑）"""
        from scripts.task.service import task_service
        waiter = self

        def _on_finished(cfg_, msg_, code_):
            if cfg_ == waiter.cfg_name:
                waiter.outcome = (msg_, code_)
                waiter.ev.set()

        self._slot = _on_finished
        task_service.finished.connect(_on_finished)

    def disconnect(self):
        """解绑信号槽（幂等；Qt/假信号已断连接的异常吞掉不反噬响应）"""
        slot, self._slot = self._slot, None
        if slot is None:
            return
        try:
            from scripts.task.service import task_service
            task_service.finished.disconnect(slot)
        except Exception as e:
            logger.debug(f'终态等待器信号解绑异常（忽略）: {e!r}')

    def wait(self, submit_ts: float) -> dict:
        """阻塞等待终态（无服务端超时——任务时长不定，阻塞至终态为止；客户端
        断开不影响任务，断线后经 task/wait 重挂或事件流补查）。

        终态 payload 见 _terminal_payload（duration_s 自提交受理起 wall 时长，
        未扣暂停，与 task.finished 事件同口径偏差）。"""
        self.ev.wait()
        self.disconnect()
        msg_, code = self.outcome if self.outcome is not None else ('', 0)
        out = _terminal_payload(self.cfg_name, submit_ts, code=code)
        out['accepted'] = True           # start 受理路径终态保留受理标记（与 202 异步响应同款）
        return out


def _terminal_payload(cfg_name: str, submit_ts: float, code=None) -> dict:
    """终态响应组装（task/start wait 与 task/wait 共用，契约 §3.16/§3.28）。

    duration_s：自 submit_ts 起 wall 时长（未扣暂停）；battle_state 取当前帧
    （失败 null）；shots 扫描 submit_ts 之后落盘的 Fuse_*/Stop_* 现场 stem
    （GET /v1/shots/{id} 可用）。补查路径（task/wait 空闲分支）无 finished
    载荷 → code/status 置 null，kind/reason 仍读 ctx.last_stop。"""
    last_stop = _read_last_stop(cfg_name)
    kind = last_stop.get('kind') if isinstance(last_stop, dict) else None
    reason = last_stop.get('reason') if isinstance(last_stop, dict) else None
    out = {
        'waited': True, 'done': True, 'code': code,
        'status': FINISHED_STATUS.get(code),        # 1/2/3 → completed/terminated/failed
        'kind': str(kind) if kind is not None else None,   # StopKind 名（FUSED/STALL/…），正常完成 None
        'reason': reason,
        'duration_s': round(max(0.0, time.monotonic() - submit_ts), 1),
        'battle_state': _battle_state_safe(cfg_name),
        'shots': _collect_shots(submit_ts),
    }
    # 进程歧义终态：附候选清单——agent 据此选 pid 预登记后 restart，
    # 无需再调 cheat/status 查询
    if out['kind'] == 'CE_AMBIGUOUS':
        out['candidates'] = _attach_ambiguous_candidates(cfg_name)
    return out


def wait_task(cfg=None) -> dict:
    """/v1/task/wait（契约 §3.28）：对指定配置阻塞等待任务终态——
    task/start 调用被宿主取消/断线后的重挂原语（同样无超时，任务时长不定，
    阻塞至终态为止）。

    - 运行中 → 阻塞至终态（终态载荷同 task/start wait，done:True）；
    - 空闲 → 即返不等待：从未运行 {done:False, running:False}；刚结束返回上次
      终态（补查路径：finished 载荷已失，code/status 置 null，kind/reason 读
      ctx.last_stop；shots/duration 基准取事件环最近一次 task.started 的 ts，
      环中已不可得则退化为挂接时刻）。
    先连 finished 槽再查运行态——消除"查询空闲与挂接之间任务结束"的漏事件
    竞态（与 task_start 先连后提交同款）。"""
    from .ctxbind import resolve_ctx
    ctx = resolve_ctx(cfg)
    cfg_name = ctx.name
    waiter = _FinalStateWaiter(cfg_name)
    waiter.connect()
    try:
        if not getattr(ctx, 'is_running', False):
            last = _read_last_stop(cfg_name)
            if not isinstance(last, dict) or ('kind' not in last and 'reason' not in last):
                return {'done': False, 'running': False}
            return _terminal_payload(cfg_name, _last_started_ts(cfg_name) or waiter.t0)
        logger.info(f'[API] task/wait 挂接等待终态: cfg={cfg_name}')
        waiter.ev.wait()
        msg_, code = waiter.outcome if waiter.outcome is not None else ('', 0)
        return _terminal_payload(cfg_name, _last_started_ts(cfg_name) or waiter.t0, code=code)
    finally:
        waiter.disconnect()


def _last_started_ts(cfg_name: str):
    """事件环里该配置最近一次 task.started 的 ts（task/wait 补查路径的
    shots/duration 基准）；环中不可得（溢出/从未运行）返回 None"""
    try:
        for ev in reversed(_buffered_events()):
            if ev.get('type') == 'task.started' and ev.get('cfg') == cfg_name:
                return ev.get('ts')
    except Exception as e:
        logger.debug(f'task.started 基准扫描失败: {e!r}')
    return None


def _buffered_events() -> list:
    """环形缓冲内当前全部事件（游标越窗回退到最旧可用序号，避免 410）"""
    bus = events.get_bus()
    try:
        evs, _ = bus.query(0)
        return evs
    except EventsTruncatedError as e:
        oldest = (getattr(e, 'detail', None) or {}).get('oldest_seq')
        if oldest is None:
            return []
        evs, _ = bus.query(oldest - 1)
        return evs


def _attach_ambiguous_candidates(cfg_name: str) -> list:
    """CE_AMBIGUOUS 触发时写入 ctx.last_attach_ambiguous 的候选清单（选择流程
    写；终态/事件读取）；上下文不可得/非该终态返回空表"""
    try:
        from scripts.task.context import get_context
        ctx = get_context(cfg_name)
        rec = getattr(ctx, 'last_attach_ambiguous', None) if ctx is not None else None
        return [dict(e) for e in rec.get('candidates', [])] if isinstance(rec, dict) else []
    except Exception as e:
        logger.debug(f'进程歧义候选读取失败（置空表）: {e!r}')
        return []


def _read_last_stop(cfg_name: str):
    """读任务上下文的停止终态记录（service._run_task 收尾写入 ctx.last_stop）；
    上下文不可得/属性缺失时 None（终态 kind/reason 置 null 不阻断）"""
    try:
        from scripts.task.context import get_context
        ctx = get_context(cfg_name)
        return getattr(ctx, 'last_stop', None) if ctx is not None else None
    except Exception as e:
        logger.debug(f'task/start 终态读取失败（置 null）: {e!r}')
        return None


def _battle_state_safe(cfg_name: str):
    """invoke('battle_state') 取当前帧；失败（设备未连/界面异常）置 null——
    终态主体不因观察层故障受损"""
    try:
        from . import registry
        return registry.invoke('battle_state', cfg=cfg_name)
    except Exception as e:
        logger.debug(f'task/start battle_state 获取失败（置 null）: {e!r}')
        return None


def _logs_dir() -> str:
    """logs 目录（shots 扫描根）：与 server._logs_dir 同约定（源码模式仓库根
    /logs，打包模式 cwd 相对 ../logs）；本地实现避免 server↔confirm 循环导入"""
    pkg_rel = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'logs'))
    if os.path.isdir(pkg_rel):
        return pkg_rel
    return os.path.abspath('../logs')


def _collect_shots(submit_ts: float) -> list:
    """扫描 logs/ 下任务开始（submit 时刻）之后落盘的熔断/停止现场截图。

    Fuse_*.png（熔断连拍）/ Stop_*.png（停止现场，含 STALL）两类，返回文件
    名 stem 列表（GET /v1/shots/{id} 直接可用）；目录不可读静默返回空表。"""
    shots = []
    try:
        log_dir = _logs_dir()
        for name in os.listdir(log_dir):
            stem, ext = os.path.splitext(name)
            if ext.lower() != '.png':
                continue
            if not (stem.startswith('Fuse_') or stem.startswith('Stop_')):
                continue
            try:
                mtime = os.path.getmtime(os.path.join(log_dir, name))
            except OSError:
                continue
            if mtime >= submit_ts:
                shots.append(stem)
    except OSError as e:
        logger.debug(f'task/start shots 扫描失败（返回空表）: {e!r}')
    return sorted(shots)


def _submit_task(cfg_name: str, task: str, auto_start: bool, count=None, quest_pos=None,
                 config_override=None) -> bool:
    """经 ui_call 把 TaskRequest(skip_confirm=True) 投递主线程执行
    task_service.submit（测试注入点：替换本函数即可离线）。

    config_override 为 {ConfigItem 属性名: 值}（task_start 已换好名）。
    source='api'：标记任务由外部 agent 提交——scripts 层据此区分无人在场的
    流程（多开进程歧义不弹人工选择窗，触发即停带候选）。"""
    from scripts.notify import ui_call
    from scripts.task.service import TaskRequest, task_service
    request = TaskRequest(task=task, config_name=cfg_name,
                          auto_start=auto_start, skip_confirm=True,
                          count=count, quest_pos=quest_pos,
                          config_override=config_override, source='api')
    return bool(ui_call(lambda: task_service.submit(request), timeout=30))
