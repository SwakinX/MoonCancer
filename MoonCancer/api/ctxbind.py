# coding: utf-8
"""上下文解析与线程绑定（api 包与 scripts.task.context 的唯一接驳点）。

为何需要显式绑定：scripts 层的 Detect（XDetect 区域分派、screenshot 属性）、
current_device()、cfg/schedule/fuse/task_manager 等代理对象都按**当前线程**
所属 TaskContext 解析转发（scripts/task/context.py 的 bind_thread/bound_ctx）。
API 的调用线程（阶段 2 的 HTTP worker、内置恢复 agent）默认不绑定任何上下文，
代理会回退到 UI 当前 tab 的配置——多配置查询时（cfg=A 的请求与 cfg=B 的请求
并发）必须把线程临时绑定到目标 ctx，读到的帧/设备/配置才指向目标配置。

resolve_ctx(name=None)：name 省略时取 UI 当前选中配置（cfgGUI.currentCfg.value，
契约 §1.3 cfg 参数缺省语义）；显式传入时先校验存在于配置清单（契约 §1.4
NOT_FOUND：方案不存在），再 get_or_create_context（不存在则按默认值建档）。

bind(ctx)：上下文管理器——进入 bind_thread(ctx)，退出时恢复进入前的绑定
（无则解绑）。主线程也可能被绑定（API 线程/恢复 agent 均非任务线程），
异常路径也必须恢复：try/finally 保证不泄漏绑定到下一请求。
"""
import contextlib

from .errors import NOT_FOUND, ApiError


def resolve_ctx(name=None):
    """按配置名解析 TaskContext；name 空取 UI 当前配置。

    显式传入的名称先经 get_config_list 校验（契约 404 NOT_FOUND）；
    省略时用 cfgGUI.currentCfg.value（UI 保证当前值有效，不再校验）。
    返回前自愈残留的已取消停止令牌（见 refresh_stale_token）。"""
    from scripts.task.context import get_or_create_context
    if name is None or (isinstance(name, str) and not name.strip()):
        from common.config import cfgGUI
        name = cfgGUI.currentCfg.value
    else:
        from common.config import get_config_list
        if name not in get_config_list():
            raise ApiError(NOT_FOUND, f'配置方案不存在: {name}', detail={'name': name})
    ctx = get_or_create_context(name)
    refresh_stale_token(ctx)
    return ctx


def refresh_stale_token(ctx):
    """自愈：任务结束后 ctx.token 残留已取消状态——API 调用经 checkpoint
    （schedule.sleep / checkStop，Detect 构造与设备路径必经）会全部抛
    ScriptStop。任务线程不在运行时换新令牌；运行/停止中不干预
    （避免干扰正在收尾的任务对旧令牌的依赖）。"""
    try:
        token = getattr(ctx, 'token', None)
        if (not getattr(ctx, 'is_running', False)
                and token is not None and token.is_cancelled):
            ctx.token = ctx.schedule.new_token()
    except Exception:
        pass   # 自愈失败不阻塞解析（后续调用按原语义抛错）


@contextlib.contextmanager
def bind(ctx):
    """把当前线程临时绑定到 ctx；退出时恢复先前绑定（嵌套安全）。

    用法：with bind(ctx): Detect() / current_device() 等按线程解析的
    调用即指向目标配置。finally 内恢复/解绑，异常路径不泄漏绑定。
    同时置位暂停豁免（schedule.set_suspend_bypass）：task/pause 介入暂停
    后 API 自身的观察/动作不得被 checkSuspend 死等——嵌套绑定
    时还原前值。并标记当前线程为 API 调用线程（context.mark_api_thread）：
    scripts 层据此识别无人在场的流程（多开进程歧义不弹人工选择窗）。"""
    from scripts.task.context import (bind_thread, bound_ctx, in_api_thread,
                                      mark_api_thread, unbind_thread)
    from scripts.task.schedule import set_suspend_bypass, suspend_bypassed
    prev = bound_ctx()
    prev_bypass = suspend_bypassed()
    prev_api = in_api_thread()
    bind_thread(ctx)
    set_suspend_bypass(True)
    mark_api_thread(True)
    try:
        yield ctx
    finally:
        mark_api_thread(prev_api)
        set_suspend_bypass(prev_bypass)
        # 恢复进入前的绑定（无则解绑）：主线程/API 线程的异常路径也必须清理，
        # 否则该线程的后续请求会误用上一个配置的上下文
        if prev is not None:
            bind_thread(prev)
        else:
            unbind_thread()
