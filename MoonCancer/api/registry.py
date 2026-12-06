# coding: utf-8
"""工具注册表：进程内能力开放的唯一事实源（设计文档 §2 / §5）。

所有观察/动作能力经 @tool 装饰器注册进 TOOL_REGISTRY，标注 scope、只读性
与副作用类别；内置恢复 agent 进程内调用 invoke，阶段 2 的 HTTP 适配器
只是注册表之上的一层薄封装（list_tools 供能力发现，invoke 供执行）。

fn 约定：fn(ctx, **kwargs)——invoke 负责 resolve_ctx + bind（Detect/
current_device 等按线程代理解析的调用因此指向目标配置），ctx 作为首参注入，
调用方的 cfg 参数只用于上下文解析、不透传给 fn。

异常约定：fn 内 ApiError 原样上抛；其他异常包装为 ApiError(INTERNAL)
（message 保留 repr 摘要，detail.tool 标记来源工具）。
"""
import inspect
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from . import ctxbind
from .errors import INTERNAL, NOT_FOUND, VALIDATION, ApiError

# per-cfg 最近一次 invoke（API 请求）时刻——server 空闲自动恢复的
# "窗口内无 API 请求"判据（契约 §5.2）。模块级 dict 不入 ctx（TaskContext 属
# 任务层，介入痕迹留在 api 层）；dict 读写在 GIL 下原子，无需加锁。
_last_request_at: Dict[str, float] = {}


def mark_request(cfg: str):
    """记录该配置最近一次 API 请求时刻（invoke 成功解析 ctx 后调用）"""
    if cfg:
        _last_request_at[cfg] = time.time()


def last_request_at(cfg: str):
    """该配置最近一次 API 请求时刻（无记录返回 None；空闲自动恢复消费）"""
    return _last_request_at.get(cfg)


@dataclass(frozen=True)
class ToolDef:
    """单工具定义。side_effect 为信息性标注（none/input/stop_task/restart_task），
    供阶段 2 状态门与事件层决策，本层不做强制。"""
    name: str
    scope: str            # observe / navigate / battle / task（契约 §2）
    readonly: bool
    desc: str
    side_effect: str
    fn: Callable          # fn(ctx, **kwargs)


TOOL_REGISTRY: Dict[str, ToolDef] = {}


def tool(name: str, scope: str, readonly: bool, desc: str = '', side_effect: str = 'none'):
    """注册装饰器：@tool(name, scope, readonly, desc) —— 重复注册视为编程错误"""
    def deco(fn: Callable) -> Callable:
        if name in TOOL_REGISTRY:
            raise RuntimeError(f'工具重复注册: {name}')
        TOOL_REGISTRY[name] = ToolDef(name, scope, readonly, desc, side_effect, fn)
        return fn
    return deco


def list_tools(scope: Optional[str] = None) -> List[dict]:
    """工具清单（能力发现）；scope 过滤（契约 §2 scope 分组）"""
    return [
        {'name': t.name, 'scope': t.scope, 'readonly': t.readonly,
         'side_effect': t.side_effect, 'desc': t.desc}
        for t in sorted(TOOL_REGISTRY.values(), key=lambda t: t.name)
        if scope is None or t.scope == scope
    ]


def _check_args(td: ToolDef, kwargs: dict):
    """调用前参数校验：未知/缺失参数 → VALIDATION（把用户错误与内部异常区分开，
    阶段 2 的 HTTP 层可据此返回 400 而非 500）"""
    sig = inspect.signature(td.fn)
    unknown = [k for k in kwargs if k not in sig.parameters]
    if unknown:
        raise ApiError(VALIDATION, f'工具 {td.name} 不接受的参数: {unknown}',
                       detail={'tool': td.name, 'unknown': unknown})
    missing = [p for p, v in sig.parameters.items()
               if p != 'ctx' and v.default is inspect.Parameter.empty
               and v.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
               and p not in kwargs]
    if missing:
        raise ApiError(VALIDATION, f'工具 {td.name} 缺少参数: {missing}',
                       detail={'tool': td.name, 'missing': missing})


def invoke(name: str, cfg=None, **kwargs):
    """进程内工具调用入口：resolve_ctx → bind → fn(ctx, **kwargs)。

    - cfg：配置方案名，省略取 UI 当前配置（契约 §1.3）；
    - ApiError 原样上抛（VALIDATION/NOT_FOUND/DEVICE_NOT_READY/...）；
    - fn 内其他异常 → ApiError(INTERNAL)，message 保留 repr 摘要，
      详细堆栈经日志（工具实现自记）或阶段 2 HTTP 层记录。"""
    td = TOOL_REGISTRY.get(name)
    if td is None:
        raise ApiError(NOT_FOUND, f'未知工具: {name}', detail={'tool': name})
    _check_args(td, kwargs)
    ctx = ctxbind.resolve_ctx(cfg)
    mark_request(ctx.name)      # 空闲自动恢复的"最近 API 请求"判据
    try:
        with ctxbind.bind(ctx):
            return td.fn(ctx, **kwargs)
    except ApiError:
        raise
    except Exception as e:
        raise ApiError(INTERNAL, f'工具 {name} 执行失败: {e!r}'[:300],
                       detail={'tool': name}) from e
