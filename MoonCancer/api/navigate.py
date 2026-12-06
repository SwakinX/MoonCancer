# coding: utf-8
"""navigate 组工具：主界面 / Ordeal Call / 冠位战导航（面向 AI 与插件）。

三个工具都从 `back_to_home` 开始，确保从任意可恢复界面回到主菜单；
Ordeal Call 导航到关卡列表（进入前），冠位战导航到职阶入口；均不执行最后进入，不消耗 AP。
任务运行中由 server 路由的状态门拦截（409 TASK_RUNNING）。
"""
from .errors import ApiError, INTERNAL, VALIDATION
from .registry import tool


def _timeout(value, default):
    """timeout 秒校验（5~300；None 取默认）"""
    if value is None:
        return default
    if not isinstance(value, int) or isinstance(value, bool) or not 5 <= value <= 300:
        raise ApiError(VALIDATION, f'timeout 需为 5~300 秒整数: {value!r}',
                       detail={'timeout': value})
    return value


def _ordeal_quest(ctx, quest):
    from common.const import ORDEALQUEST
    q = quest if quest is not None else ctx.cfg.ordealQuest.value
    if not isinstance(q, str) or q not in ORDEALQUEST:
        raise ApiError(VALIDATION, f'未知 Ordeal Call 目标: {q!r}',
                       detail={'quest': q, 'allowed': list(ORDEALQUEST)})
    return q


def _grand_quest(ctx, quest):
    from common.image import IMG
    q = quest if quest is not None else ctx.cfg.grandQuest.value
    allowed = list(IMG.GRANDDUEL.value)
    if not isinstance(q, str) or q not in allowed:
        raise ApiError(VALIDATION, f'未知冠位战职阶: {q!r}',
                       detail={'grand_quest': q, 'allowed': allowed})
    return q


def _device(ctx):
    """复用 act 组的被动连接（不拉起模拟器）"""
    from . import tools as _tools
    _tools._device_for(ctx)


def _run(name, fn, **kwargs):
    from scripts.battle.core import NavigationError
    try:
        return fn(**kwargs)
    except (TimeoutError, NavigationError) as e:
        raise ApiError(INTERNAL, f'{name} 失败: {e}', detail={'tool': name}) from e


@tool('navigate_home', 'navigate', False,
      '返回主界面（终端/主菜单）；timeout 秒', side_effect='input')
def _tool_navigate_home(ctx, timeout=30):
    t = _timeout(timeout, 30)
    _device(ctx)
    from scripts.battle.core import back_to_home
    _run('navigate_home', back_to_home, timeout=t)
    return {'cfg': ctx.name, 'op': 'navigate_home', 'ok': True}


@tool('navigate_ordeal_call', 'navigate', False,
      '导航到 Ordeal Call 关卡列表（进入前，不进入）', side_effect='input')
def _tool_navigate_ordeal_call(ctx, quest=None, timeout=90):
    t = _timeout(timeout, 90)
    q = _ordeal_quest(ctx, quest)
    _device(ctx)
    from scripts.battle.core import navigate_ordeal_call
    _run('navigate_ordeal_call', navigate_ordeal_call, quest=q, timeout=t)
    return {'cfg': ctx.name, 'op': 'navigate_ordeal_call', 'quest': q, 'ok': True}


@tool('navigate_grand_duel', 'navigate', False,
      '导航到冠位战职阶入口（停入口，不进入）', side_effect='input')
def _tool_navigate_grand_duel(ctx, grand_quest=None, timeout=90):
    t = _timeout(timeout, 90)
    q = _grand_quest(ctx, grand_quest)
    _device(ctx)
    from scripts.battle.core import navigate_grand_duel
    _run('navigate_grand_duel', navigate_grand_duel,
         grand_quest=q, timeout=t)
    return {'cfg': ctx.name, 'op': 'navigate_grand_duel', 'grand_quest': q,
            'ok': True}
