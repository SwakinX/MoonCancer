# coding: utf-8
"""作弊原语（契约《api-contract.md》§3.26；设计文档 §5.1 cheat scope）。

5 个工具（scope=cheat，全部挂状态门——任务运行中未暂停 409，先 task/pause
（暂停即静默 guardian）或 task/stop；
scope 即授权，接管战斗的核心能力）。CheatEngine 公开方法照实映射
（scripts/battle/cheat.py）：
- cheat_status：只读附加状态报告（**不触发附加**——设备未连/未附加时
  attached=false，并附多开候选清单 candidates 供 pid 预登记；已附加时
  candidates 为空数组——此时 pid 已定；直读 dev._ce 原始属性，绕过
  Device.ce property 的惰性附加）；
- cheat_enhance：我方全体强化（modify_value；数值缺省 DEFAULT_ATK/HP/HPUL/NPL，
  count 缺省从屏幕 getServantCount）；
- cheat_enhance_from_screen：按当前屏幕从者信息强化（复用
  runtime.enhance_from_screen——invoke 已绑定 ctx，Detect/current_device
  按线程代理解析到目标配置）；
- cheat_kill_all：清空敌方血条（kill_allEnemy 实际签名 kill_allEnemy(s,
  max_enemies)；servant/enemy count 缺省从屏幕检测）；
- cheat_clean：清空地址缓存（clean_all_address；换关/重附加后调用）。

设备解析：ctx.device 为空 → tools._device_for 语义（被动连接不拉起模拟器，
失败 DEVICE_NOT_READY）；CheatEngine 经 dev.ce property 惰性附加——多开同名
进程歧义经 cheat_status 的 candidates 清单 + device/connect 的 pid 预登记
化解（_select_emulator_pid_impl 命中预登记直接选定，不再弹 GUI 选择窗）。

异常映射（§3.26）：ScriptStop（附加失败/被停止信号中断）→ 409
DEVICE_NOT_READY；内存操作异常 → 500 INTERNAL（detail.engine 记异常类摘要）。
全部动作写日志并带来源标签（[API]）。

count 屏幕检测失败（非战斗界面/OCR 失败）→ 400 VALIDATION 提示显式传参——
契约未定义"屏幕不可读"错误码，取 VALIDATION 并在 detail 说明（偏差见阶段
报告）；atk/hp/hpul/npl 按 unsigned 32 位整型校验（pymem write_int 同域）。
"""
import logging
import time

from .errors import (DEVICE_NOT_READY, INTERNAL, VALIDATION, ApiError)
from .registry import tool

from scripts.task.cancellation import StopKind   # 轻量导入（仅 stdlib）
from scripts.task.schedule import ScriptStop   # noqa: F401  轻量导入（cancellation 仅 stdlib）
_STOP_EXC = (ScriptStop,)

logger = logging.getLogger('MC.api.cheat')

# 位置/数量类参数上界（特征码扫描按位号枚举，防滥用扫描量；业务语义远小于此）
_MAX_POSITION = 64
# 内存写入值域（pymem write_int → struct '<I'，unsigned 32 位）
_UINT32_MAX = 0xFFFFFFFF


# ==================== 设备 / 引擎解析 ====================

# ---- 多开候选清单接缝（pid 预登记的观察侧，§3.26） ----
# 三个薄封装均为惰性导入：api 层不加重依赖，测试直接 patch 本模块属性即可
# 离线注入假数据（真模块 scripts.battle.cheat 的导入连带 pymem/common.logger
# 的 logs 目录副作用，测试不打进真模块；scripts.task.context 同理轻量打桩）。

def _enum_candidates(name):
    """scripts.battle.cheat._enumerate_candidates 薄接缝（同名模拟器进程枚举）"""
    from scripts.battle.cheat import _enumerate_candidates
    return _enumerate_candidates(name)


def _occupied_pids():
    """scripts.task.context.occupied_pids 薄接缝（运行中占用 {pid: 配置名}）"""
    from scripts.task.context import occupied_pids
    return occupied_pids()


def _recently_used_pids():
    """scripts.task.context.recently_used_pids 薄接缝（历史使用 {pid: 配置名}）"""
    from scripts.task.context import recently_used_pids
    return recently_used_pids()


def _occupied_pid_owner(pid):
    """pid 当前占用方（运行中配置名或 None）——device/connect pid 预登记的
    占用校验接缝（tools 层经本函数取用，避免跨模块重复惰性导入）"""
    from scripts.task.context import occupied_pids
    return occupied_pids().get(pid)


def _answer_pending_select(cfg, pid):
    """scripts.battle.cheat.answer_pending_select 薄接缝（预登记代答待应答的
    进程选择弹窗）"""
    from scripts.battle.cheat import answer_pending_select
    return answer_pending_select(cfg, pid)


def _pending_dialog(cfg):
    """scripts.battle.cheat.pending_select 薄接缝（status device.pending_dialog：
    该配置待应答的进程选择弹窗快照；无则 None）"""
    from scripts.battle.cheat import pending_select
    return pending_select(cfg)


def _pid_candidates(ctx) -> list:
    """未附加时的多开候选清单（agent 先看清单再带 pid 预登记，全程无弹窗）。

    vm_process_name 读 ctx.cfg 有效值（含 config_override 后的临时覆盖）；
    枚举/读配置任一失败安全降级为空清单（观察层不 500——ctx 无 cfg/真模块
    不可导入等桩环境常态）。每项 {pid, start, owner, last_used, enabled}——
    形状对齐 _select_emulator_pid_impl 的弹窗 entries：start 为本地时间
    HH:MM:SS（供辨认进程归属）；owner 为运行中任务的占用方（null=空闲）；
    enabled=未被其他配置占用（owner 为空或为自己）。"""
    try:
        name = ctx.cfg.vmProcessName.value
    except Exception as e:
        logger.debug(f'候选清单 cfg 读取失败（降级为空）: {e!r}')
        return []
    try:
        candidates = _enum_candidates(name)
        occupied = _occupied_pids()
        last_used = _recently_used_pids()
    except Exception as e:
        logger.debug(f'候选清单枚举失败（降级为空）: {e!r}')
        return []
    myself = ctx.name
    items = []
    for p in candidates:
        owner = occupied.get(p.pid)
        try:
            start = time.strftime('%H:%M:%S', time.localtime(p.create_time()))
        except Exception:
            start = '?'
        items.append({'pid': p.pid, 'start': start, 'owner': owner,
                      'last_used': last_used.get(p.pid),
                      'enabled': owner is None or owner == myself})
    return items


def _device(ctx):
    """可用设备：ctx.device 为空时被动连接（不拉起模拟器，tools._device_for）"""
    from .tools import _device_for
    return _device_for(ctx)


def _engine(ctx):
    """设备 + CheatEngine（dev.ce property 惰性附加）。

    附加失败（进程未就绪/全占用/选择取消等 ScriptStop）→ 409 DEVICE_NOT_READY；
    其中多开进程歧义（StopKind.CE_AMBIGUOUS）：API 调用线程不弹人工
    选择窗，错误 detail 附候选清单与处置提示——预登记 pid 后原地重试即可。"""
    dev = _device(ctx)
    try:
        return dev.ce
    except _STOP_EXC as e:
        raise ApiError(DEVICE_NOT_READY, f'CheatEngine 附加失败: {getattr(e, "reason", e)}',
                       detail=_stop_detail(ctx, e)) from e


def _stop_detail(ctx, e) -> dict:
    """ScriptStop 的错误 detail：进程歧义附候选清单（ctx.last_attach_ambiguous，
    选择流程触发时写入）与处置提示；其余仅 cfg"""
    detail = {'cfg': ctx.name}
    if getattr(e, 'kind', None) is StopKind.CE_AMBIGUOUS:
        rec = getattr(ctx, 'last_attach_ambiguous', None) or {}
        detail['candidates'] = [dict(x) for x in rec.get('candidates', [])]
        detail['hint'] = '多开进程歧义：POST /device/connect 带候选 pid 预登记后原地重试'
    return detail


def _run_engine(ctx, fn, *args, **kwargs):
    """引擎调用统一包装（契约 §3.26 异常映射）。

    ScriptStop → 409 DEVICE_NOT_READY（扫描循环经 schedule 检查点响应停止令牌）；
    其他异常 → 500 INTERNAL（message 留 repr 摘要，detail.engine 记异常类名）。"""
    try:
        return fn(*args, **kwargs)
    except ApiError:
        raise
    except _STOP_EXC as e:
        raise ApiError(DEVICE_NOT_READY, f'内存操作被停止信号中断: {getattr(e, "reason", e)}',
                       detail={'cfg': ctx.name}) from e
    except Exception as e:
        raise ApiError(INTERNAL, f'内存操作失败: {e!r}'[:300],
                       detail={'cfg': ctx.name, 'engine': type(e).__name__}) from e


# ==================== 参数 / 屏幕检测 ====================

def _int_param(name, value, lo, hi):
    """整型参数校验（bool 不作 int 接受）"""
    if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
        raise ApiError(VALIDATION, f'{name} 需为 {lo}~{hi} 整数: {value!r}', detail={name: value})
    return value


def _screen_count(ctx, method, field):
    """从当前帧读战斗计数（getServantCount / getEnemyCount）。

    state._new_detect 冻结单帧 + 挂起熔断计数（观察不推进 fuse）；
    设备不可用 → DEVICE_NOT_READY（截图失败映射）。读数缺失/非法（非战斗
    界面常态）→ 400 VALIDATION 提示显式传参（契约无"屏幕不可读"码，偏差
    见阶段报告）。"""
    from . import state
    d = state._new_detect(ctx)
    try:
        v = getattr(d, method)()
    except ApiError:
        raise
    except Exception as e:          # OCR/模板异常按读数失败处理（不外抛堆栈）
        logger.debug(f'{method} 屏幕检测异常（按失败处理）: {e!r}')
        v = None
    if not isinstance(v, int) or isinstance(v, bool) or v < 1:
        raise ApiError(VALIDATION, f'无法从屏幕检测 {field}（非战斗界面或识别失败），请显式传参',
                       detail={'cfg': ctx.name, field: v})
    return v


# ==================== 工具注册（scope: cheat，§3.26） ====================

@tool('cheat_status', 'cheat', True,
      'CheatEngine 附加状态只读报告（不触发惰性附加）；未附加时附多开候选清单 candidates')
def _tool_cheat_status(ctx):
    """契约 §3.26 status：{attached, pid, valid, patterns_found, candidates}。

    只读报告，不触发附加：ctx.device 未连接或 dev._ce 未实例化 →
    attached=false，candidates 为多开候选清单（agent 预选流程：先看清单 →
    device/connect 带 pid 预登记 → 附加时 _select_emulator_pid_impl 命中
    直接选定，无弹窗）；已附加时 candidates 为空数组（pid 已定）。
    patterns_found 为该进程地址缓存/最近扫描命中的特征码数（clean 后归零）。
    valid 取 is_pymem_valid（region 一致 + 进程名匹配 + 句柄存活）。"""
    report = {'cfg': ctx.name, 'attached': False, 'pid': None, 'valid': False,
              'patterns_found': 0, 'candidates': []}
    dev = ctx.device
    if dev is None:
        report['candidates'] = _pid_candidates(ctx)
        return report
    ce = getattr(dev, '_ce', None)      # 直读原始属性：Device.ce property 会触发附加
    if ce is None:
        report['candidates'] = _pid_candidates(ctx)
        return report
    report['attached'] = True
    pm = getattr(ce, 'pm', None)
    if pm is not None:
        try:
            report['pid'] = int(pm.process_id)
        except Exception as e:
            logger.debug(f'process_id 读取失败（按 null 报告）: {e!r}')
    try:
        report['valid'] = bool(ce.is_pymem_valid())
    except Exception as e:
        logger.debug(f'is_pymem_valid 失败（按 False 报告）: {e!r}')
    found = getattr(ce, '_found', None) or {}
    try:
        bucket = ce._stored_addresses() or {}
    except Exception as e:
        logger.debug(f'地址缓存读取失败（按空报告）: {e!r}')
        bucket = {}
    report['patterns_found'] = len(found) or len(bucket)
    return report


@tool('cheat_enhance', 'cheat', False, '我方全体强化（modify_value；数值缺省 DEFAULT_*，count 缺省从屏幕读取）',
      side_effect='memory_write')
def _tool_cheat_enhance(ctx, count=None, atk=None, hp=None, hpul=None, npl=None):
    """契约 §3.26 enhance：{cfg, count?, atk?, hp?, hpul?, npl?}。

    映射 CheatEngine.modify_value(start=1, end=count, ..., isourside=True)——
    我方全体（is_ourside 过滤，与 fast_enhance 同源）；数值缺省 DEFAULT_*
    （8000000/10000000/10000000/0）；count 缺省从屏幕 getServantCount。
    返回 {'ok': modify_value 结果, 'count': 实际扫描位号}。"""
    from scripts.battle.cheat import DEFAULT_ATK, DEFAULT_HP, DEFAULT_HPUL, DEFAULT_NPL
    if count is not None:
        count = _int_param('count', count, 1, _MAX_POSITION)
    for name, v in (('atk', atk), ('hp', hp), ('hpul', hpul), ('npl', npl)):
        if v is not None:
            _int_param(name, v, 0, _UINT32_MAX)
    ce = _engine(ctx)
    if count is None:
        count = _screen_count(ctx, 'getServantCount', 'count')
    modified = _run_engine(ctx, ce.modify_value, start=1, end=count,
                           atk=DEFAULT_ATK if atk is None else atk,
                           hp=DEFAULT_HP if hp is None else hp,
                           hpul=DEFAULT_HPUL if hpul is None else hpul,
                           npl=DEFAULT_NPL if npl is None else npl,
                           isourside=True)
    logger.info(f'[API] cheat_enhance: cfg={ctx.name} count={count} modified={bool(modified)}')
    return {'ok': bool(modified), 'count': count}


@tool('cheat_enhance_from_screen', 'cheat', False, '按当前屏幕从者信息强化（runtime.enhance_from_screen 等价）',
      side_effect='memory_write')
def _tool_cheat_enhance_from_screen(ctx):
    """契约 §3.26 enhance_from_screen：复用 scripts.battle.runtime.
    enhance_from_screen（Detect()/current_device() 经 invoke 的线程绑定解析）。

    alter_value 返回 (命中键, 未命中列表) → {ok, matched, not_found}——
    matched 为按屏幕 OCR 行构造的特征码命中项（从者名键）。"""
    _engine(ctx)        # 先确保设备与附加就绪（enhance_from_screen 内部直取 current_device().ce）
    from scripts.battle.runtime import enhance_from_screen
    keys, failure = _run_engine(ctx, enhance_from_screen) or ((), [])
    matched, not_found = list(keys or []), list(failure or [])
    logger.info(f'[API] cheat_enhance_from_screen: cfg={ctx.name} '
                f'matched={len(matched)} not_found={len(not_found)}')
    return {'ok': bool(matched), 'matched': matched, 'not_found': not_found}


@tool('cheat_kill_all', 'cheat', False, '清空敌方血条（kill_allEnemy 语义；count 缺省从屏幕检测）',
      side_effect='memory_write')
def _tool_cheat_kill_all(ctx, enemy_count=None, servant_count=None):
    """契约 §3.26 kill_all：{cfg, enemy_count?, servant_count?}。

    照 CheatEngine.kill_allEnemy(s, max_enemies) 实际签名映射：s=我方从者数
    （敌方位号从我方数+1 起扫）、max_enemies=敌人数——缺省分别从屏幕
    getServantCount / getEnemyCount 检测。返回 {ok, max_position,
    skipped_servants}（引擎 (最高命中位, 我方跳过位) 的直映射）。"""
    ce = _engine(ctx)
    if servant_count is None:
        servant_count = _screen_count(ctx, 'getServantCount', 'servant_count')
    else:
        servant_count = _int_param('servant_count', servant_count, 1, _MAX_POSITION)
    if enemy_count is None:
        enemy_count = _screen_count(ctx, 'getEnemyCount', 'enemy_count')
    else:
        enemy_count = _int_param('enemy_count', enemy_count, 1, _MAX_POSITION)
    result = _run_engine(ctx, ce.kill_allEnemy, servant_count, enemy_count)
    try:
        nex, skipped = result
    except (TypeError, ValueError):     # 引擎契约外返回值：按未命中处理
        nex, skipped = False, []
    logger.info(f'[API] cheat_kill_all: cfg={ctx.name} servant={servant_count} '
                f'enemy={enemy_count} ok={bool(nex)}')
    return {'ok': bool(nex), 'max_position': int(nex) if nex else None,
            'skipped_servants': list(skipped or [])}


@tool('cheat_clean', 'cheat', False, '清空地址缓存（clean_all_address；换关/重附加后调用）',
      side_effect='memory_write')
def _tool_cheat_clean(ctx):
    """契约 §3.26 clean：清空本进程（pid 分桶）地址缓存——换关/重附加后旧
    地址失效，调用后下次强化重新扫描。"""
    ce = _engine(ctx)
    _run_engine(ctx, ce.clean_all_address)
    logger.info(f'[API] cheat_clean: cfg={ctx.name}')
    return {'ok': True}
