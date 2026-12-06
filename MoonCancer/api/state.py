# coding: utf-8
"""battle_state：战斗结构化快照（契约《api-contract.md》§3.5 / 附录 E）。

要点：
- 构造**单个** Detect 实例并冻结帧（_new_detect 把实例 snapshot 置为 no-op），
  谓词默认 refresh=True 会逐个重截——battle_state 的多个字段必须同帧，
  否则动作/动画间隙会拼出不存在的状态（isBattleFormation 内部同帧两段
  比较的做法同源）；
- OCR 数值失败一律 null 不抛（getTurn/getStage/... 本身 OCR 失败返回 None，
  谓词异常也吞为 null——观察层不得因单字段失败而 500）；
- getCurrentServantInfo/getCurrentEnemyInfo 返回 [(name, lv, hp), ...]，
  映射为 servants/enemies 数组（slot/pos 1 起算，按返回顺序）；
- 非战斗/结算界面 in_battle=false，其余战斗字段 null，screen 照常返回；
- ap（附录 E）：getCurrentAP 仅终端界面有值，输出 [当前AP, 上限] 或 null；
- battle.qp / battle.event_point 仅结算族界面读取（附录 E「结算界面才有值」，
  其他界面该区域 OCR 到的是噪声，宁缺勿错）；storm_canisters 谓词自带
  模板门控（无图标返回 None）；
- Detect 构造会计熔断计数（DetectBase.__init__ → fuse.increase），
  _new_detect 经 fuse.paused() 公开挂起点在构造窗口挂起计数、退出恢复
  先前挂起态——API 观察不得推进熔断（无人值守轮询无匹配界面时会误触
  fuse.save + schedule.stop）。

JP 区域 getTurn/getCurrentAP/getServantCount 为 detector.py JP 子类覆盖，
XDetect.__new__ 按当前线程 ctx 的 cfg.region 自动分派，对外契约一致。
"""
import contextlib
import time
import logging

from . import ctxbind
from .errors import DEVICE_NOT_READY, ApiError

logger = logging.getLogger('MC.api.state')

# screen 字典字段（契约 §3.5：标准谓词组）
SCREEN_FLAGS = ('isMenu', 'isTurnBegin', 'isAttackBack', 'isBattleFormation', 'isChooseFriend')
# 结算族判定（battle.qp/event_point 的读取门控 + in_battle 补充依据）
_SETTLE_FLAGS = ('isNext', 'isBattleFinished', 'isCompleteDirectly', 'isBattleContinue')


def _new_detect(ctx):
    """构造绑定 ctx 的 Detect 实例（构造即截一帧）并冻结该帧。

    - 设备不可用：screenshot 属性抛 RuntimeError（无设备）/ScriptStop
      （连接超时）→ ApiError(DEVICE_NOT_READY)；
    - 冻结帧：实例属性 snapshot 置为 no-op，后续谓词 refresh=True 复用同帧；
    - 构造窗口经 fuse.paused() 公开挂起点挂起熔断计数，退出恢复**先前**
      挂起态（不重置任务线程的累计计数——resume_counting 会清零，对运行中
      任务的熔断节奏有干扰；窗口内任务线程的 suspend/resume 也不被吞）；
      fuse 为 None（无熔断器上下文）的路径保持原样、不做挂起。"""
    from scripts.task.schedule import ScriptStop
    fuse = getattr(ctx, 'fuse', None)
    with (fuse.paused() if fuse is not None else contextlib.nullcontext()):
        from scripts.detect.detector import XDetect as Detect
        # 构造会把实例登记进全局 _last 与本线程 cache（detector.py:742-743）；
        # 冻结实例必须私有——否则其他线程 Detect.cache 的 _last 回退、本线程的
        # cache 复用都会拿到永不刷新的旧帧。构造后把两处登记还原为先前的活实例
        prev_last = getattr(Detect._local, 'cache', None) or Detect._last
        try:
            d = Detect()
        except RuntimeError as e:    # detector.screenshot 属性：无设备时的信号
            raise ApiError(DEVICE_NOT_READY, str(e), detail={'cfg': ctx.name}) from e
        except ScriptStop as e:      # 设备层连接超时等
            raise ApiError(DEVICE_NOT_READY, f'截图失败: {e.reason}', detail={'cfg': ctx.name}) from e
        Detect._last = prev_last
        Detect._local.cache = prev_last
    d.snapshot = lambda: None   # 冻结帧：谓词 refresh=True 不再重截
    return d


def _safe(fn, *args, **kwargs):
    """谓词安全调用：异常吞为 null（OCR 失败/区域实现缺失不外抛）"""
    try:
        return fn(*args, **kwargs)
    except Exception as e:
        logger.debug(f'谓词 {getattr(fn, "__name__", fn)!r} 执行失败: {e!r}')
        return None


def _info_rows(rows, index_key):
    """[(name, lv, hp), ...] → [{'slot'|'pos': i, 'name':, 'lv':, 'hp':}, ...]

    OCR 原始值透传（name/lv/hp 可能为 None）；结构异常的行丢弃。"""
    out = []
    for i, row in enumerate(rows or []):
        if not row or len(row) != 3:
            continue
        out.append({index_key: i + 1, 'name': row[0], 'lv': row[1], 'hp': row[2]})
    return out


def _assemble(d, cfg_name: str, region: str) -> dict:
    """按契约 §3.5 拼装快照。d 为已冻结帧的 Detect 实例（_new_detect 产物）。

    本函数不触线程上下文（仅消费 d 的方法返回值），测试可用假 Detect 注入。"""
    ts = time.time()
    screen = {n: _safe(getattr(d, n)) for n in SCREEN_FLAGS}
    turn = _safe(d.getTurn)
    stage = _safe(d.getStage)
    total_stage = _safe(d.getTotalStage)
    servant_count = _safe(d.getServantCount)
    enemy_count = _safe(d.getEnemyCount)
    settle = any(bool(_safe(getattr(d, n))) for n in _SETTLE_FLAGS)
    # 战斗中判定：回合 OCR 成功 / 指令卡·回合开始·编队界面 / 结算族界面
    in_battle = (isinstance(turn, int) and turn > 0) or settle \
        or any(bool(screen[n]) for n in ('isTurnBegin', 'isAttackBack', 'isBattleFormation'))
    ap = _safe(d.getCurrentAP)
    if not isinstance(ap, (tuple, list)) or len(ap) != 2:
        ap = None
    if not in_battle:
        # 契约：非战斗界面 in_battle=false，战斗字段 null，screen/ap 照常返回
        return {
            'cfg': cfg_name, 'ts': ts, 'region': region, 'in_battle': False,
            'turn': None, 'stage': None, 'total_stage': None,
            'servant_count': None, 'enemy_count': None,
            'servants': None, 'enemies': None, 'battle': None,
            'ap': [ap[0], ap[1]] if ap else None, 'screen': screen,
        }
    servants = _info_rows(_safe(d.getCurrentServantInfo), 'slot')
    enemies = _info_rows(_safe(d.getCurrentEnemyInfo), 'pos')
    battle = {
        # 结算数值：仅结算族界面读取（附录 E「结算界面才有值」）
        'qp': _safe(d.getQP) if settle else None,
        'event_point': _safe(d.getEventPoint) if settle else None,
        'storm_canisters': _safe(d.getStormCanisters),   # 谓词自带模板门控
    }
    return {
        'cfg': cfg_name, 'ts': ts, 'region': region, 'in_battle': True,
        'turn': turn, 'stage': stage, 'total_stage': total_stage,
        'servant_count': servant_count, 'enemy_count': enemy_count,
        'servants': servants, 'enemies': enemies, 'battle': battle,
        'ap': [ap[0], ap[1]] if ap else None, 'screen': screen,
    }


def battle_state(cfg=None) -> dict:
    """战斗结构化快照（契约 §3.5）。cfg 省略取 UI 当前配置。

    线程绑定到目标 ctx 后构造 Detect（区域按 ctx 分派 CN/JP 子类）；
    本调用会在 Detect.cache 留下本帧（同线程后续 Detect.cache 消费方复用）。"""
    ctx = ctxbind.resolve_ctx(cfg)
    with ctxbind.bind(ctx):
        d = _new_detect(ctx)
        return _assemble(d, ctx.name, ctx.cfg.region.value)
