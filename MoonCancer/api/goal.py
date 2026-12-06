# coding: utf-8
"""task_goal_state：任务目标/预算状态（设计文档 §5.2 工具层护栏的数据源）。

双用途（§5.2）：
1. 注入 AI 上下文——模型一开始就知道剩余场次/可用苹果，不提越界动作；
2. 工具实现内强制——消耗类工具先查预算（阶段 2 的 task/start 确认门、
   battle 工具「继续战斗」前检查）。

内容：配置预算（battleCount / useUpAP / eatApple→Config.APPLEKIND 映射索引 /
eventPoints）+ 运行状态（ctx.is_running、current_task）+
task_manager.get_accumulated_result()（battles/drop 累计，已扣暂停时长）。

纯属性读取，不触按线程解析的代理（直接取 ctx.task_manager/ctx.cfg 实例），
因此无需 bind；测试可注入假 ctx 调 _goal_from_ctx。
"""
import logging

from . import ctxbind

logger = logging.getLogger('MC.api.goal')


def _goal_from_ctx(ctx) -> dict:
    """从给定 ctx 拼装 goal 状态（测试可注入假 ctx）。"""
    c = ctx.cfg
    try:
        apple_kind = c.APPLEKIND      # Config.APPLEKIND → APPLE[eatApple.value]（0~4 映射索引）
    except (KeyError, TypeError) as e:
        logger.warning(f'APPLEKIND 解析失败（eatApple={getattr(c.eatApple, "value", None)!r}）: {e!r}')
        apple_kind = None
    budget = {
        'battle_count': c.battleCount.value,
        'use_up_ap': bool(c.useUpAP.value),
        'eat_apple': c.eatApple.value,
        'apple_kind': apple_kind,
        'event_points': c.eventPoints.value,
    }
    current_task = None
    acc = {}
    tm = getattr(ctx, 'task_manager', None)
    if tm is not None:
        try:
            info = tm.current_task
            current_task = info.task_type.value if info is not None else None
        except Exception as e:
            logger.debug(f'current_task 读取失败: {e!r}')
        try:
            acc = tm.get_accumulated_result() or {}
        except Exception as e:
            logger.debug(f'get_accumulated_result 失败: {e!r}')
    return {
        'cfg': ctx.name,
        'running': bool(ctx.is_running),          # 任务线程存活（TaskContext.is_running）
        'current_task': current_task,             # TaskType 值；无则 null
        'budget': budget,
        'accumulated': {                           # battles/drop 累计（manager.get_accumulated_result）
            'task': acc.get('task') or None,
            'time': acc.get('time'),
            'battles': acc.get('battles'),
            'drop': acc.get('drop'),
        },
    }


def task_goal_state(cfg=None) -> dict:
    """任务目标/预算状态。cfg 省略取 UI 当前配置。"""
    return _goal_from_ctx(ctxbind.resolve_ctx(cfg))
