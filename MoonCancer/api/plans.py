# coding: utf-8
"""配置方案读写（契约《api-contract.md》§3.25 / 附录 C；设计文档 §5.1）。

plan_get / plan_update 注册进 TOOL_REGISTRY（HTTP 路由层不按 scope 鉴权：
任何有效令牌均可读写，§3.25）。写路径与 UI 设置页同路：
ctx.cfg.set(item, value, save=True)（ConfigItem 赋值 + 立即落盘
config/<方案名>/config.json），设置页重进/换 tab 时经 load_config 反射。

校验（§3.25 / 附录 C）：
- 字段白名单 = 附录 C 全字段（蛇形名，含 quest_notes）；未知字段 400；
- 枚举字段（region / simulator_type / eat_apple / daily_quest / ordeal_quest /
  grand_quest）非法值 400 且 detail.allowed 带合法值列表；grand_quest 值域取
  IMG.GRANDDUEL.value 键（活动模板动态）；reisou 只校验"必须是 str 列表"
  （礼装名动态——reisou/event_ce 为占位模板，值域放行）；
- 数值范围 battle_count 1~200 / fuse_frames 30~600 / quest_stuck_turns 0~30 /
  connection_timeout 1~120 / instance_id 与 event_points ≥0；布尔与字符串字段
  严格类型校验（bool 不作 int 接受）；
- 运行中的配置拒写（ctx.is_running → 409 TASK_RUNNING）——修改连接/脚本
  参数前先 task/stop（契约 §3.25）；写路径按配置串行化（_write_locks，
  同配置互斥、跨配置并行）。

枚举值域来源全部惰性求值：common.image 的模板组按需从 assets 加载，
plans 模块导入零重依赖（与 api 包导入约定一致）。
"""
import collections
import logging
import threading
from collections import namedtuple

from .errors import TASK_RUNNING, VALIDATION, ApiError
from .registry import tool

logger = logging.getLogger('MC.api.plans')

# plan_update 写路径按配置串行化（同配置互斥、跨配置并行）：同一配置的
# "运行中拒写 → 逐字段写入"整段持锁，防并发 PATCH 的检查-写入交错；
# 同配置写入本就串行语义（PATCH 按请求序生效），阻塞的是同配置的其他写
# 请求而非读路径（plan_get 不持锁）。
# defaultdict(threading.Lock)：Lock 工厂按需建锁，键随配置增长不回收（量级
# = 配置数，可忽略）
_write_locks = collections.defaultdict(threading.Lock)

# 字段规格：（蛇形名, ConfigItem 属性名, 校验种类, 校验参数）
# kind ∈ enum(参数=() -> 合法值列表) / str / strlist / bool /
#        intrange(参数=(lo, hi)) / intmin(参数=lo)
_FieldSpec = namedtuple('_FieldSpec', 'snake attr kind param')


def _const_domain(name: str):
    """common.const 枚举值域（惰性——保持 plans 导入零重依赖）"""
    from common.const import APPLE, DAILYQUEST, ORDEALQUEST, REGION, SIMULATORS
    return {'region': REGION, 'simulator_type': SIMULATORS, 'eat_apple': APPLE,
            'daily_quest': DAILYQUEST, 'ordeal_quest': ORDEALQUEST}[name]


def _grand_quests() -> list:
    """grand_quest 值域（IMG.GRANDDUEL.value 键；冠位战职阶模板动态）。

    模板资源不可用（测试桩/资产缺失）时返回 []——值域校验跳过、类型校验
    照常（见 _validate_field 对空值域的处理）。"""
    try:
        from common.image import IMG
        return list(IMG.GRANDDUEL.value)
    except Exception as e:
        logger.debug(f'GRANDDUEL 值域加载失败（跳过值域校验）: {e!r}')
        return []


# 附录 C 全字段（顺序即 /v1/plans/{name} 详情输出顺序；name 由 plan_detail 另补）
FIELD_SPECS = (
    _FieldSpec('region', 'region', 'enum', lambda: list(_const_domain('region'))),
    _FieldSpec('package_name', 'packageName', 'str', None),
    _FieldSpec('simulator_type', 'simulatorType', 'enum', lambda: list(_const_domain('simulator_type'))),
    _FieldSpec('launch_cmdline', 'launchCmdline', 'str', None),
    _FieldSpec('vm_process_name', 'vmProcessName', 'str', None),
    _FieldSpec('device', 'device', 'str', None),
    _FieldSpec('instance_id', 'instanceID', 'intmin', 0),
    _FieldSpec('connection_timeout', 'connectionTimeout', 'intrange', (1, 120)),
    _FieldSpec('battle_count', 'battleCount', 'intrange', (1, 200)),
    _FieldSpec('fuse_frames', 'fuseFrames', 'intrange', (30, 600)),   # 熔断阈值（契约附录 C）
    _FieldSpec('quest_stuck_turns', 'questStuckTurns', 'intrange', (0, 30)),   # 卡关阈值：同面超 N 回合未推进即停，0=关闭（契约附录 C / 设计 §9.1）
    _FieldSpec('eat_apple', 'eatApple', 'enum', lambda: list(_const_domain('eat_apple'))),
    _FieldSpec('reisou', 'reisou', 'strlist', None),
    _FieldSpec('daily_quest', 'dailyQuest', 'enum', lambda: list(_const_domain('daily_quest'))),
    _FieldSpec('ordeal_quest', 'ordealQuest', 'enum', lambda: list(_const_domain('ordeal_quest'))),
    _FieldSpec('grand_quest', 'grandQuest', 'enum', _grand_quests),
    _FieldSpec('free_daily', 'freeDaily', 'bool', None),
    _FieldSpec('skip_plot', 'skip_plot', 'bool', None),
    _FieldSpec('use_up_ap', 'useUpAP', 'bool', None),
    _FieldSpec('use_teapot', 'useTeapot', 'bool', None),
    _FieldSpec('event_points', 'eventPoints', 'intmin', 0),
    _FieldSpec('quest_notes', 'questNotes', 'str', None),
)

_SPEC_BY_SNAKE = {s.snake: s for s in FIELD_SPECS}

# 蛇形名 → ConfigItem 属性名（公开映射：task/start config_override 的 api 层
# 换名用——TaskRequest 存 {属性名: 值}，scripts 层不得 import api 层做映射）
ATTR_BY_SNAKE = {s.snake: s.attr for s in FIELD_SPECS}


def validate_override_fields(updates: dict) -> dict:
    """字段白名单 + 单字段校验（plan_update 与 task/start config_override 共用）。

    返回 {蛇形名: 归一化后的值}；未知字段 400（detail 带合法字段表）、非法值
    400（enum 带 allowed 明细），校验口径与 PATCH /v1/plans/{cfg} 完全一致，
    避免两处复制。"非 object"与空对象语义由调用方自行处理。"""
    unknown = sorted(str(k) for k in updates if k not in _SPEC_BY_SNAKE)
    if unknown:
        raise ApiError(VALIDATION, f'未知字段: {", ".join(unknown)}',
                       detail={'unknown': unknown,
                               'fields': [s.snake for s in FIELD_SPECS]})
    return {snake: _validate_field(snake, value) for snake, value in updates.items()}


def plan_detail(c, name: str) -> dict:
    """附录 C 全字段 → 蛇形名 dict（§3.25 详情/更新响应体；list_plans 复用）。

    c 为 Config（或同构快照对象）：按属性名取 ConfigItem.value。"""
    detail = {'name': name}
    for spec in FIELD_SPECS:
        detail[spec.snake] = getattr(c, spec.attr).value
    return detail


def _invalid(snake: str, value, msg: str, **extra) -> ApiError:
    detail = {'field': snake, 'value': value}
    detail.update(extra)
    return ApiError(VALIDATION, f'{snake} {msg}', detail=detail)


def _validate_field(snake: str, value):
    """单字段校验（附录 C 类型/值域）；非法 → 400 VALIDATION。

    枚举非法值 detail.allowed 带合法值列表（契约 §3.25）；值域来源不可用
    （allowed 为空）时跳过值域、仅保类型——event_ce/职阶模板动态加载，
    离线/桩环境不因资产缺失而拒绝合法请求。"""
    spec = _SPEC_BY_SNAKE[snake]
    kind = spec.kind
    if kind == 'enum':
        if not isinstance(value, str):
            raise _invalid(snake, value, '需为字符串枚举值')
        allowed = spec.param() if callable(spec.param) else spec.param
        if allowed and value not in allowed:
            raise ApiError(VALIDATION, f'{snake} 非法值: {value}（合法值: {", ".join(allowed)}）',
                           detail={'field': snake, 'value': value, 'allowed': allowed})
        return value
    if kind == 'str':
        if not isinstance(value, str):
            raise _invalid(snake, value, '需为字符串')
        return value
    if kind == 'strlist':
        # reisou：必须是 str 列表；值域放行（event_ce模板动态，§3.25 校验口径）
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise _invalid(snake, value, '需为字符串列表（礼装名动态，值域放行）')
        return list(value)
    if kind == 'bool':
        if not isinstance(value, bool):
            raise _invalid(snake, value, '需为布尔值')
        return value
    if kind == 'intrange':
        lo, hi = spec.param
        if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
            raise _invalid(snake, value, f'需为 {lo}~{hi} 整数', min=lo, max=hi)
        return value
    if kind == 'intmin':
        lo = spec.param
        if not isinstance(value, int) or isinstance(value, bool) or value < lo:
            raise _invalid(snake, value, f'需为 ≥{lo} 整数', min=lo)
        return value
    raise ApiError(VALIDATION, f'字段 {snake} 校验种类未知: {kind}',
                   detail={'field': snake})      # 编程错误防线（不应到达）


# ==================== 工具注册（§3.25） ====================

@tool('plan_get', 'config', True, '单方案全字段详情（附录 C 蛇形名，含 quest_notes；方案不存在 404）')
def _tool_plan_get(ctx):
    """契约 §3.25 读：cfg 经 invoke 解析（404 在 resolve_ctx）。读上下文配置
    快照（与 plan_update 写入的同一实例——读写口径一致）。"""
    return plan_detail(ctx.cfg, ctx.name)


@tool('plan_update', 'config', False, '持久保存启动命令、连接参数或任务配置，运行中拒写。连接目标变化后需重新连接。',
      side_effect='update_plan')
def _tool_plan_update(ctx, updates):
    """契约 §3.25 写：updates 为蛇形名字段→新值的 dict（PATCH body 即本参数）。

    顺序：updates 类型校验（400）→ 字段白名单/值域校验（400）→ 按配置串行段
    （_write_locks[ctx.name] 持锁）：运行中拒写（409）→ 逐字段
    ctx.cfg.set(item, value, save=True)（与 UI 设置页同路，立即落盘）→ 返回
    更新后全字段。updates 为空对象视为无变更（直接返回当前详情）。"""
    if not isinstance(updates, dict):
        raise ApiError(VALIDATION, f'updates 需为字段→新值的 JSON 对象: {type(updates).__name__}',
                       detail={'updates': type(updates).__name__})
    normalized = validate_override_fields(updates)
    # 同配置写路径串行段（见 _write_locks 注释）：拒写检查 → 逐字段写入整段
    # 持锁；跨配置各持各锁互不阻塞
    with _write_locks[ctx.name]:
        if ctx.is_running:
            raise ApiError(TASK_RUNNING, f'配置 "{ctx.name}" 任务运行中，配置拒写（先 task_stop 再 plan_update）',
                           detail={'cfg': ctx.name})
        if getattr(ctx, 'device', None) is not None or getattr(ctx, 'ce_pid', None) is not None:
            ctx.release_if_changed({ATTR_BY_SNAKE[k]: v for k, v in normalized.items()})
        for snake, value in normalized.items():
            ctx.cfg.set(getattr(ctx.cfg, _SPEC_BY_SNAKE[snake].attr), value, save=True)
    if normalized:
        logger.info(f'[API] plan_update: cfg={ctx.name} fields={sorted(normalized)}')
        # UI 同路反射：fresh_settings 为 AutoConnection——API 线程 emit 队列投递
        # 主线程，设置页/主页监听刷新（跨线程安全，事件循环未起时静默无害）
        try:
            from common.signal import signal as _sig
            _sig.fresh_settings.emit()
        except Exception as e:
            logger.debug(f'fresh_settings 发射失败（忽略）: {e!r}')
    return plan_detail(ctx.cfg, ctx.name)
