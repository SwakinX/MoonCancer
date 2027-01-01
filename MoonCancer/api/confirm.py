"""MCP 任务提交、重挂及本轮终态。只有提交需要 Qt 主线程。"""
import asyncio
import logging
import os
import time

from . import events, plans
from .errors import ApiError, INTERNAL, NOT_FOUND, TASK_RUNNING, VALIDATION
from .events import FINISHED_STATUS

logger = logging.getLogger('MC.api.confirm')


def task_start(cfg=None, task=None, auto_start=True, quest_pos=None, config_override=None):
    from .ctxbind import resolve_ctx
    return submit(resolve_ctx(cfg), task, auto_start, quest_pos, config_override)


def submit(ctx, task, auto_start=True, quest_pos=None, config_override=None):
    if not isinstance(task, str) or not task:
        raise ApiError(VALIDATION, f'task 需为 TaskType 值: {task!r}', detail={'task': task})
    try:
        from common.const import TaskType
        TaskType(task)
    except ValueError:
        raise ApiError(VALIDATION, f'未知任务类型: {task}', detail={'task': task})
    if quest_pos is not None and (not isinstance(quest_pos, int) or isinstance(quest_pos, bool) or not 0 <= quest_pos <= 2):
        raise ApiError(VALIDATION, f'quest_pos 需为 0~2 整数: {quest_pos!r}', detail={'quest_pos': quest_pos})

    if config_override is not None and not isinstance(config_override, dict):
        raise ApiError(VALIDATION, 'config_override 需为对象')
    override = plans.validate_override_fields(config_override) if config_override else None
    run = _submit_task(ctx, task, auto_start, quest_pos, config_override=override)
    if not run:
        if ctx.is_running:
            raise ApiError(TASK_RUNNING, f'配置 "{ctx.name}" 任务运行中', detail={'cfg': ctx.name})
        raise ApiError(INTERNAL, '提交失败，可能正在重置设备', detail={'cfg': ctx.name})
    return ctx, run


def _submit_task(ctx, task, auto_start, quest_pos=None, config_override=None):
    from scripts.notify import ui_call
    from scripts.task.service import TaskRequest, task_service
    override = config_override
    attrs = {plans.ATTR_BY_SNAKE[k]: v for k, v in override.items()} if override else None
    request = TaskRequest(task=task, config_name=ctx.name, auto_start=auto_start, skip_confirm=True,
                          quest_pos=quest_pos, config_override=attrs, source='api')

    def start():
        bus = events.get_bus()
        if override:
            bus.set_pending_override(ctx.name, override)
        try:
            if not task_service.submit(request):
                return None
            ctx.last_api_task = dict(task=task, quest_pos=quest_pos, auto_start=auto_start,
                                     override_snake=override)
            return ctx.run
        finally:
            if override:
                bus.pop_pending_override(ctx.name)

    return ui_call(start, timeout=30)


def current_run(cfg=None, run_id=None):
    from .ctxbind import resolve_ctx
    ctx = resolve_ctx(cfg)
    run = getattr(ctx, 'run', None)
    if run_id is not None and (run is None or run.run_id != run_id):
        raise ApiError(NOT_FOUND, '该配置没有匹配的运行记录', detail={'run_id': run_id})
    return ctx, run


async def wait_task(ctx, run):
    if run is None:
        return {'done': False, 'running': False}
    # 客户端取消只取消本次等待，共享的 Future 仍可供其他客户端重挂。
    await asyncio.shield(asyncio.wrap_future(run.done))
    return await asyncio.to_thread(_terminal_payload, ctx, run)


def _terminal_payload(ctx, run):
    if run.thread.ident is not None:
        run.thread.join()
    with run.result_lock:
        if run.terminal is None:
            end = run.finished or time.time()
            run.terminal = {
                'cfg': ctx.name, 'run_id': run.run_id, 'task': run.task,
                'done': True, 'exited': True, 'code': run.code, 'status': FINISHED_STATUS.get(run.code),
                'kind': run.stop.get('kind'), 'reason': run.stop.get('reason'),
                'duration_s': round(max(0, end - run.started), 1),
                'shots': _collect_shots(run.started, end),
                'battle_state': _battle_state_safe(ctx.name) if ctx.run is run else None,
            }
            if run.summary:
                summary = dict(run.summary)
                ap = (run.terminal['battle_state'] or {}).get('ap')
                summary['ap_after'] = ap[0] if ap else None
                run.terminal['summary'] = summary
                if summary.get('ap_exhausted') and run.code in (1, 2) and not run.stop.get('kind'):
                    run.terminal.update(kind='AP_EXHAUSTED', status='completed',
                                        reason='按清体力策略结束，剩余 AP 不足以继续战斗')
            if run.stop.get('kind') == 'CE_AMBIGUOUS':
                run.terminal['candidates'] = run.candidates
        return run.terminal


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


def _collect_shots(submit_ts: float, end: float) -> list:
    """扫描 logs/ 下任务开始（submit 时刻）之后落盘的熔断/停止现场截图。

    Fuse_*.png（熔断连拍）/ Stop_*.png（停止现场，含 STALL）两类，返回文件
    名 stem 列表（shot_get 直接可用）；目录不可读静默返回空表。"""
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
            if submit_ts <= mtime <= end:
                shots.append(stem)
    except OSError as e:
        logger.debug(f'task/start shots 扫描失败（返回空表）: {e!r}')
    return sorted(shots)
