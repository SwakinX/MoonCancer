# coding: utf-8
"""MoonCancer 进程内能力开放层（AI 接入阶段 1，设计文档 §2/§5）。

工具注册表是唯一事实源：观察/动作/任务能力全部注册于 TOOL_REGISTRY
（tools.py 导入即完成注册；plans.py 的 config 组与 cheat.py 的 cheat 组
同表注册），标注 scope 与只读性；内置恢复 agent 进程内
调用 invoke()，阶段 2 的本地 HTTP 服务（/v1）只是注册表之上的薄适配器——
HTTP 层直接映射 ApiError.code / .http_status / .to_dict()。

导入本包零重依赖（cv2/PySide6/scripts.* 均在各工具函数内延迟导入），
纯逻辑模块（errors/keys/whitelist/meta）可独立单测。

对外最小面：
- invoke(name, cfg=None, **kwargs)  进程内工具调用
- list_tools(scope=None)            能力发现
- battle_state(cfg=None)            战斗结构化快照（契约 §3.5）
- task_goal_state(cfg=None)         任务预算/目标状态（设计文档 §5.2）
- load_catalog()                    检测目录（契约 §3.7）
- ApiError + 错误码常量             统一错误模型（契约 §1.4）
"""
from .errors import (ApiError, DeviceNotReadyError,
                     EventsTruncatedError, HTTP_STATUS,
                     InternalError, NotFoundError,
                     TaskRunningError, UnauthorizedError, ValidationError,
                     DEVICE_NOT_READY, EVENTS_TRUNCATED,
                     INTERNAL, NOT_FOUND,
                     NOT_IMPLEMENTED, TASK_RUNNING, UNAUTHORIZED, VALIDATION)
from .ctxbind import bind, resolve_ctx
from .keys import KEY_ALIASES, resolve_key
from .whitelist import ARCHIVE_SIDE_EFFECT, EXCLUDED, QUERYABLE
from .registry import TOOL_REGISTRY, ToolDef, invoke, list_tools, tool
from .state import battle_state
from .goal import task_goal_state
from .meta import load_annotations, load_catalog, load_meta, method_meta
from . import plans as _plans  # noqa: F401  plan_get/plan_update 注册（config scope，契约 §3.25）
from . import cheat as _cheat  # noqa: F401  cheat_status/enhance/enhance_from_screen/kill_all/clean 注册（cheat scope，契约 §3.26）
from . import battle as _battle  # noqa: F401  battle_tap_card/cast_skill/order_change/select_enemy 注册（battle scope，契约 §3.15）
from . import navigate as _navigate  # noqa: F401  navigate_home/ordeal_call/grand_duel 注册（navigate scope）
from . import tools as _tools  # noqa: F401  导入即完成全部工具注册

__all__ = [
    # 错误模型（契约 §1.4）
    'ApiError', 'ValidationError', 'UnauthorizedError',
    'NotFoundError', 'TaskRunningError',
    'DeviceNotReadyError', 'EventsTruncatedError', 'InternalError',
    'VALIDATION', 'UNAUTHORIZED', 'NOT_FOUND', 'TASK_RUNNING',
    'DEVICE_NOT_READY', 'EVENTS_TRUNCATED',
    'NOT_IMPLEMENTED', 'INTERNAL', 'HTTP_STATUS',
    # 上下文绑定
    'resolve_ctx', 'bind',
    # 按键别名（附录 A）
    'KEY_ALIASES', 'resolve_key',
    # 谓词白名单（附录 D）
    'QUERYABLE', 'EXCLUDED', 'ARCHIVE_SIDE_EFFECT',
    # 注册表
    'ToolDef', 'TOOL_REGISTRY', 'tool', 'list_tools', 'invoke',
    # 高层入口
    'battle_state', 'task_goal_state', 'load_annotations', 'load_catalog', 'load_meta', 'method_meta',
]
