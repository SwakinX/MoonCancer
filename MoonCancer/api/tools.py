# coding: utf-8
"""工具注册：观察 / 动作 / 任务三组工具的实现与注册（设计文档 §5.1）。

本模块只做「注册表条目的实现」；注册表机制见 registry.py。工具均以
fn(ctx, **kwargs) 形态实现——invoke 已完成 resolve_ctx + bind，ctx 即目标
配置的任务上下文。task_start 不注册（契约 §3.16：经确认门后随阶段 2 加）。

设备解析（navigate 组）：ctx.device 为空时 Device.getDevice(cfg,
auto_start=False) 被动连接（**不拉起模拟器**，契约 §3.10 的
DEVICE_NOT_READY 语义），失败 → ApiError(DEVICE_NOT_READY)。
坐标统一相对 0~1（契约 §1.3），与脚本内部一致。

观察组注意：findNextOne/findRedDot 的实现经 findTargetOnMap 螺旋搜索、
未命中会连续滑动屏幕（源码事实）——已随契约附录 D 修订移入排除表；
query_state 执行层另保留 _INPUT_SIDE_EFFECT 拒绝作为纵深防御。
"""
import os
import logging
import threading

from . import meta, state
from .errors import (DEVICE_NOT_READY, INTERNAL, NOT_FOUND, TASK_RUNNING,
                     VALIDATION, ApiError)
from .goal import _goal_from_ctx
from .keys import resolve_key
from .registry import tool
from .whitelist import ARCHIVE_SIDE_EFFECT, EXCLUDED, QUERYABLE

logger = logging.getLogger('MC.api.tools')

# 实现含屏幕滑动（findTargetOnMap 螺旋搜索会连续 swipe）的方法：已移入白名单
# EXCLUDED（契约附录 D 修订），此处保留执行层拒绝作为纵深防御——防将来白名单
# 调整后无意放行触输入的谓词。
_INPUT_SIDE_EFFECT = {'findNextOne', 'findRedDot'}


# ==================== 设备解析（navigate 组共用） ====================

def _device_for(ctx):
    """ctx 绑定线程内的可用设备；无设备时被动连接（不拉起模拟器）。

    Device.getDevice 经 current_ctx() 挂到当前绑定的 ctx 并回填 ctx.device；
    连接超时（ScriptStop）/配置缺值（返回 None）→ DEVICE_NOT_READY。
    init() 探测连接健康（复用连接可能因模拟器重启而失效）。"""
    dev = ctx.device
    if dev is None:
        try:
            from scripts.device.controller import Device
            dev = Device.getDevice(ctx.cfg, auto_start=False)
        except Exception as e:   # ScriptStop（等待模拟器就绪超时）/后端异常
            raise ApiError(DEVICE_NOT_READY, f'设备连接失败: {e}',
                           detail={'cfg': ctx.name}) from e
    if dev is None:
        raise ApiError(DEVICE_NOT_READY, '设备不可用（模拟器未连接且被动连接失败）',
                       detail={'cfg': ctx.name})
    if not dev.init():
        raise ApiError(DEVICE_NOT_READY, '设备连接不可用（init 失败，模拟器可能未运行）',
                       detail={'cfg': ctx.name})
    return dev


def _rel_pos(pos, field='pos'):
    """相对坐标校验：[x, y] 数值二元组，取值 0~1（契约 §1.3）"""
    if (not isinstance(pos, (list, tuple)) or len(pos) != 2
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1 for v in pos)):
        raise ApiError(VALIDATION, f'{field} 需为 0~1 相对坐标 [x, y]: {pos!r}', detail={field: pos})
    return (float(pos[0]), float(pos[1]))


def _rel_rect(rect, field='rect'):
    """相对区域校验：[x1,y1,x2,y2]，0~1 且有序（契约 §1.3 区域矩形）"""
    if (not isinstance(rect, (list, tuple)) or len(rect) != 4
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1 for v in rect)
            or rect[2] <= rect[0] or rect[3] <= rect[1]):
        raise ApiError(VALIDATION, f'{field} 需为 0~1 相对矩形 [x1,y1,x2,y2] 且 x2>x1、y2>y1: {rect!r}',
                       detail={field: rect})
    return tuple(float(v) for v in rect)


def _ocr_items(res, w, h):
    """RapidOCR 原始结果 → [{text, box, center, confidence}]（相对坐标；纯函数供测试）。

    txts/scores/boxes 可能是 None 或 numpy 数组——**不得用 `x or []` 判空**
    （ndarray 的布尔值歧义抛 ValueError，实测 /v1/ocr 500 根因），显式 None 判断。"""
    out = []
    txts = getattr(res, 'txts', None)
    scores = getattr(res, 'scores', None)
    boxes = getattr(res, 'boxes', None)
    if txts is None or scores is None or boxes is None:
        return []
    for txt, score, box in zip(txts, scores, boxes):
        pts = [(float(p[0]), float(p[1])) for p in box]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        x1, y1, x2, y2 = min(xs), min(ys), max(xs), max(ys)
        out.append({'text': str(txt).strip(),
                    'box': [x1 / w, y1 / h, x2 / w, y2 / h],
                    'center': [(x1 + x2) / 2 / w, (y1 + y2) / 2 / h],
                    'confidence': round(float(score), 4)})
    return out


# ==================== observe 组 ====================

@tool('screenshot', 'observe', True, '当前帧截图，PNG bytes（1280×720，detector 归一）')
def _tool_screenshot(ctx):
    d = state._new_detect(ctx)
    import cv2
    ok, buf = cv2.imencode('.png', d.im)
    if not ok:
        raise ApiError(INTERNAL, 'PNG 编码失败', detail={'cfg': ctx.name})
    return buf.tobytes()


@tool('ocr', 'observe', True, '当前帧 OCR 富结果：items=[{text, box, center, confidence}]（相对坐标）+ full_text（不可信输入）')
def _tool_ocr(ctx, rect=None):
    """契约 §3.24。rect 可选 [x1,y1,x2,y2] 相对区域，省略全帧。

    底层 RapidOCR 原始结果（txts/scores/boxes）→ 富结构：每条文本带相对
    框/中心点与置信度；full_text 为拼接便捷字段（兼容旧纯文本用法）。"""
    d = state._new_detect(ctx)
    if rect is None:
        img = d.im
    else:
        img = d._crop(_rel_rect(rect), refresh=False)   # 冻结帧内裁剪，不重截
    from scripts.detect.ocr import ocr as _ocr_engine
    try:
        res = _ocr_engine(img)
    except RuntimeError as e:      # 资源未下载/引擎不可用
        raise ApiError(INTERNAL, f'OCR 引擎不可用: {e}', detail={'cfg': ctx.name}) from e
    h, w = img.shape[:2]
    items = _ocr_items(res, w, h)
    return {'items': items, 'full_text': ''.join(i['text'] for i in items)}


@tool('query_state', 'observe', True, '只读谓词批量查询（白名单见附录 D；meta=true 内联元数据）')
def _tool_query_state(ctx, names='', with_meta=True):
    """契约 §3.6。names 逗号分隔字符串或列表；白名单外 → NOT_FOUND。

    执行：单个 Detect 实例冻结同帧，逐谓词调用；谓词异常/OCR 失败 → null
    不抛（TypeError=需参数谓词 getOrdealCall/findGrandClass/getFieldServantHp
    的无参调用，同样 null）。with_meta=False 轻量模式 {name: value}。"""
    wl = QUERYABLE | ARCHIVE_SIDE_EFFECT
    if isinstance(names, str):
        req = [s.strip() for s in names.split(',') if s.strip()]
    elif isinstance(names, (list, tuple)):
        req = [str(s).strip() for s in names if str(s).strip()]
    else:
        raise ApiError(VALIDATION, f'names 需为逗号分隔字符串或列表: {names!r}', detail={'names': names})
    if not req:
        raise ApiError(VALIDATION, 'names 不能为空', detail={'names': names})
    unknown = [n for n in req if n not in wl]
    if unknown:
        raise ApiError(NOT_FOUND, f'谓词不在可查白名单: {",".join(unknown)}',
                       detail={'unknown': unknown,
                               'excluded': {n: EXCLUDED[n] for n in unknown if n in EXCLUDED}})
    blocked = [n for n in req if n in _INPUT_SIDE_EFFECT]
    if blocked:
        raise ApiError(VALIDATION, f'谓词 {",".join(blocked)} 的实现含屏幕滑动（观察层禁触输入），'
                                   f'请改用 screenshot 后自行判断', detail={'blocked': blocked})
    d = state._new_detect(ctx)
    region = ctx.cfg.region.value
    out = {}
    for n in req:
        fn = getattr(d, n, None)
        if not callable(fn):
            v = None      # 白名单有但当前区域实现缺失（detector.py 区域子类差异）
        else:
            try:
                v = fn()
            except TypeError:
                v = None  # 需参数谓词的无参调用
            except Exception as e:
                logger.warning(f'谓词 {n} 执行异常（按 null 返回）: {e!r}')
                v = None
        if with_meta:
            entry = {'value': v}
            m = meta.method_meta(n, region)
            if m is not None:
                entry['meta'] = m
            out[n] = entry
        else:
            out[n] = v
    return out


@tool('log_tail', 'observe', True, '日志尾读取（logs/<配置名>/log.log；source="main" 读公共日志）')
def _tool_log_tail(ctx, n=100, source=None):
    """契约 §3.9。n 上限 500（超出按 500 截断）；文件行数多于返回行数时
    truncated=true。source 缺省为本配置；'main' → logs/log.log。"""
    try:
        n = int(n)
    except (TypeError, ValueError):
        raise ApiError(VALIDATION, f'n 需为整数: {n!r}', detail={'n': n})
    if n < 1:
        raise ApiError(VALIDATION, f'n 需 ≥1: {n}', detail={'n': n})
    n = min(n, 500)
    if source is not None and not isinstance(source, str):
        raise ApiError(VALIDATION, f'source 需为字符串: {source!r}', detail={'source': source})
    from common.logger import log_dir, safe_config_name
    if source == 'main':
        path = os.path.join(log_dir, 'log.log')
    else:
        path = os.path.join(log_dir, safe_config_name(source or ctx.name), 'log.log')
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            lines = f.readlines()
    except OSError:
        return {'lines': [], 'truncated': False}   # 无日志（配置从未运行）不视为错误
    return {'lines': [l.rstrip('\r\n') for l in lines[-n:]], 'truncated': len(lines) > n}


@tool('detect_catalog', 'observe', True, '只读谓词全目录 + 资产指纹（客户端启动发现用）')
def _tool_detect_catalog(ctx):
    return meta.load_catalog()


@tool('template', 'observe', True, '模板 PNG bytes（ref 形如 base/MENU，RGBA 保留 alpha 掩码）')
def _tool_template(ctx, ref):
    """契约 §3.8：{group}/{name}；组见 common/image.py。cn/jp 组缺失自动回退
    base（_TemplateGroup fallback）；占位条目（reisou/event_ce等）→ NOT_FOUND。"""
    if not isinstance(ref, str) or ref.count('/') != 1 or not ref.split('/')[1].strip():
        raise ApiError(VALIDATION, f'template ref 需为 "组/名" 形式: {ref!r}', detail={'ref': ref})
    group, name = ref.split('/', 1)
    from common.image import IMG
    groups = {'base': IMG.BASE.value, 'cn': IMG.IMG_CN.value, 'jp': IMG.IMG_JP.value,
              'reisou': IMG.REISOU.value, 'grandduel': IMG.GRANDDUEL.value}
    g = groups.get(group)
    if g is None:
        raise ApiError(NOT_FOUND, f'未知模板组: {group}', detail={'ref': ref, 'groups': list(groups)})
    data = None
    if isinstance(g, dict):
        data = g.get(name)      # 中文 stem 组（reisou/grandduel），占位值为 None
    else:
        for n in (name, name.upper()):   # base/cn/jp 组属性名为大写 stem
            data = getattr(g, n, None)
            if data is not None:
                break
    if not data:
        raise ApiError(NOT_FOUND, f'模板不存在或为占位条目: {ref}', detail={'ref': ref})
    import cv2
    import numpy as np
    bgr, alpha = data
    ok, buf = cv2.imencode('.png', np.dstack([bgr, alpha]))   # 合成 RGBA 保留 alpha 掩码
    if not ok:
        raise ApiError(INTERNAL, 'PNG 编码失败', detail={'ref': ref})
    return buf.tobytes()


@tool('battle_state', 'observe', True, '战斗结构化快照（契约 §3.5：turn/stage/双方信息/结算数值/screen）')
def _tool_battle_state(ctx):
    d = state._new_detect(ctx)
    return state._assemble(d, ctx.name, ctx.cfg.region.value)


# ==================== navigate 组（动作不幂等，重试需自行去重——契约 §1.5） ====================

@tool('tap', 'navigate', False, '点击相对坐标（wait 为点击后等待毫秒）', side_effect='input')
def _tool_tap(ctx, pos, wait=0):
    x, y = _rel_pos(pos)
    wait = _wait_ms(wait)
    dev = _device_for(ctx)
    dev.touch((x, y), wait)          # Device.touch(pos, wait 毫秒)
    return {'ok': True, 'pos': [x, y], 'wait': wait}


@tool('swipe', 'navigate', False, '滑动（duration 秒默认 0.8，steps 步数默认 5）', side_effect='input')
def _tool_swipe(ctx, begin, end, duration=0.8, steps=5):
    p1, p2 = _rel_pos(begin, 'begin'), _rel_pos(end, 'end')
    if not isinstance(duration, (int, float)) or isinstance(duration, bool) or duration < 0:
        raise ApiError(VALIDATION, f'duration 需为 ≥0 的秒数: {duration!r}', detail={'duration': duration})
    try:
        steps = int(steps)
    except (TypeError, ValueError):
        raise ApiError(VALIDATION, f'steps 需为整数: {steps!r}', detail={'steps': steps})
    if steps < 1:
        raise ApiError(VALIDATION, f'steps 需 ≥1: {steps}', detail={'steps': steps})
    dev = _device_for(ctx)
    dev.swipe(p1, p2, float(duration), steps)    # Device.swipe(p1, p2, duration 秒, steps)
    return {'ok': True, 'begin': list(p1), 'end': list(p2)}


@tool('press', 'navigate', False, '按键点击（key 为附录 A 别名，映射 KEYMAP 坐标）', side_effect='input')
def _tool_press(ctx, key, wait=0):
    dev = _device_for(ctx)
    dev.press(resolve_key(key), _wait_ms(wait))   # Device.press: KEYMAP[key] → touch
    return {'ok': True, 'key': key}


@tool('back', 'navigate', False, '返回（等效 press ESC，KEYMAP "\\x1B" 左上返回）', side_effect='input')
def _tool_back(ctx):
    dev = _device_for(ctx)
    dev.press(resolve_key('ESC'), 0)
    return {'ok': True}


@tool('launch_app', 'navigate', False, '拉起游戏应用（Device.launch）', side_effect='input')
def _tool_launch_app(ctx):
    dev = _device_for(ctx)
    dev.launch()
    return {'ok': True}


def _wait_ms(wait):
    """wait 毫秒参数校验（touch/press 的点击后等待）"""
    try:
        wait = int(wait)
    except (TypeError, ValueError):
        raise ApiError(VALIDATION, f'wait 需为毫秒整数: {wait!r}', detail={'wait': wait})
    if wait < 0:
        raise ApiError(VALIDATION, f'wait 需 ≥0: {wait}', detail={'wait': wait})
    return wait


# ==================== task 组 ====================

@tool('task_status', 'task', True, '运行状态 + 当前任务 + goal_state 预算摘要')
def _tool_task_status(ctx):
    tm = ctx.task_manager
    try:
        cur = tm.current_task
        last = tm.last_task
        cur_v = cur.task_type.value if cur is not None else None
        last_v = last.task_type.value if last is not None else None
    except Exception as e:
        logger.debug(f'task 状态读取失败: {e!r}')
        cur_v = last_v = None
    return {'cfg': ctx.name, 'running': bool(ctx.is_running),
            'current_task': cur_v, 'last_task': last_v,
            'goal': _goal_from_ctx(ctx)}   # 预算摘要（设计文档 §5.2）


@tool('list_plans', 'task', True, '配置方案清单与关键参数（契约 §3.2 蛇形字段 + quest_notes）')
def _tool_list_plans(ctx):
    from common.config import build_config, get_config_list
    from .plans import plan_detail   # 单方案映射与 plans.py 复用（含 quest_notes）
    plans = []
    for name in get_config_list():
        try:
            c = build_config(name)
            plans.append(plan_detail(c, name))
        except Exception as e:
            # 单个配置读取失败不阻塞整表（损坏的 config.json 仍列出名字）
            plans.append({'name': name, 'error': repr(e)[:160]})
    return {'plans': plans}


@tool('task_stop', 'task', False,
      '停止该配置任务（大红按钮：不经状态门；幂等，无任务也返回 stopped；'
      '缺省等待任务线程退出并如实返回 exited）',
      side_effect='stop_task')
def _tool_task_stop(ctx, reason='user requested', wait=True, timeout=10.0):
    """契约 §3.17。ctx.stop → schedule.stop 置停止令牌（任意线程可调），
    kind=user_stop（不存现场截图，与任务条结束按钮一致）。

    置令牌只是"请求停止"：任务线程要到下一个调度检查点才真正退出。缺省
    wait=true 时在本线程 join 任务线程至多 timeout 秒，如实返回 exited
    （true=线程已退出 / 本无任务在跑）。任务线程卡在不经检查点的等待里
    （进程选择弹窗）时，exited=false 如实反映线程仍在运行；wait=false 即发即回
    （不带 exited）。wait 严格 bool；timeout 为 0~120 秒数值；非法 → 400。"""
    from scripts.task.cancellation import StopKind
    if not isinstance(wait, bool):
        raise ApiError(VALIDATION, f'wait 需为布尔值: {wait!r}', detail={'wait': wait})
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) \
            or not 0 <= timeout <= 120:
        raise ApiError(VALIDATION, f'timeout 需为 0~120 秒数值: {timeout!r}',
                       detail={'timeout': timeout})
    ctx.stop(str(reason), StopKind.USER_STOP)
    out = {'stopped': True}
    if not wait:
        return out
    thread = getattr(ctx, '_thread', None)
    if (thread is not None and thread is not threading.current_thread()
            and thread.is_alive()):
        thread.join(timeout)
    out['exited'] = not bool(getattr(ctx, 'is_running', False))
    return out


@tool('task_restart', 'task', False,
      '重启该配置最近任务（last_task；运行中拒绝；API 受理的任务全参重放）',
      side_effect='restart_task')
def _tool_task_restart(ctx):
    """契约 §3.18。忠实重放：

    - stored = ctx.last_api_task（task_start 受理成功登记的全参快照，confirm.
      _remember_api_task）且 stored.task == last_task 类型 → **全参重放**：
      override 蛇形名换属性名（plans.ATTR_BY_SNAKE）→ _submit_task(count/
      quest_pos/config_override/auto_start 全透传)；临时覆盖随重放登记
      task.started 的一次性载荷（提交失败显式清理）；
    - 无 stored（UI 启动的任务，或 stored 任务类型与 last_task 不符）→
      _submit_task 缺省参数；
    - 提交经 confirm._submit_task（TaskRequest(skip_confirm=True)）——重启
      不弹主线程 UI 确认框（策略判断由调用方/插件侧负责）。

    结果与错误口径与 task_start 一致；响应 {restarted, task, replayed}
    （replayed=stored 匹配即全参重放）。"""
    if ctx.is_running:
        raise ApiError(TASK_RUNNING, f'配置 "{ctx.name}" 任务运行中，先 task_stop 再重启',
                       detail={'cfg': ctx.name})
    last = ctx.task_manager.last_task
    if last is None:
        raise ApiError(NOT_FOUND, f'配置 "{ctx.name}" 没有可重启的最近任务',
                       detail={'cfg': ctx.name})
    task = last.task_type.value
    stored = getattr(ctx, 'last_api_task', None)
    replayed = isinstance(stored, dict) and stored.get('task') == task
    if replayed:
        override_snake = stored.get('override_snake') or None
        auto_start = bool(stored.get('auto_start', True))
        count = stored.get('count')
        quest_pos = stored.get('quest_pos')
        override_attrs = None
        if override_snake:
            from . import plans
            override_attrs = {plans.ATTR_BY_SNAKE[snake]: value
                              for snake, value in override_snake.items()}
    else:
        override_snake = None
        auto_start = True
        count = quest_pos = None
        override_attrs = None
    if override_snake:
        # 重放的临时覆盖登记 task.started 一次性载荷（task_start 同款；
        # 提交失败/异常路径显式清理，防残留串到该配置下一轮 task.started）
        from . import events
        events.get_bus().set_pending_override(ctx.name, dict(override_snake))
    from . import confirm as _confirm
    try:
        ok = _confirm._submit_task(ctx.name, task, auto_start, count, quest_pos,
                                   config_override=override_attrs)
    except BaseException:
        if override_snake:
            from . import events
            events.get_bus().pop_pending_override(ctx.name)
        raise
    if not ok:
        if override_snake:
            from . import events
            events.get_bus().pop_pending_override(ctx.name)
        # submit 返回 False：幂等拒绝（他人并发启动）或主线程校验失败
        if ctx.is_running:
            raise ApiError(TASK_RUNNING, f'配置 "{ctx.name}" 任务已被并发启动', detail={'cfg': ctx.name})
        raise ApiError(INTERNAL, '任务提交被拒绝（主线程校验失败或并发启动）',
                       detail={'cfg': ctx.name, 'task': task})
    return {'restarted': True, 'task': task, 'replayed': replayed}


# task_start 有意不注册：由 HTTP 路由直接映射 confirm.task_start（契约 §3.16）。


# ==================== 设备连接生命周期（契约 §3.27） ====================
# 观察类端点不隐式建连（无设备一律 DEVICE_NOT_READY）：连接由本组显式建立，
# 或经任一 navigate 动作被动建立——避免观察轮询对未连接配置反复阻塞等待。

def _device_info(ctx, dev, **extra):
    """连接信息组装（ce 只读 _ce 现状，不触惰性附加——多开歧义不在连接路径弹出）"""
    ce = getattr(dev, '_ce', None)
    pm = getattr(ce, 'pm', None) if ce is not None else None
    try:
        in_game = dev.isInGame()
    except Exception:
        in_game = None
    info = {'cfg': ctx.name, 'connected': True,
            'simulator_type': getattr(dev, 'simulatorType', None),
            'device': ctx.cfg.device.value, 'instance_id': ctx.cfg.instanceID.value,
            'region': ctx.cfg.region.value, 'in_game': in_game,
            'ce': {'attached': pm is not None, 'pid': getattr(pm, 'process_id', None)}}
    info.update(extra)
    return info


def _claim_pid(ctx, pid):
    """device/connect 的 pid 预登记校验与登记（多开预选，§3.26/§3.27）。

    agent 流程：先 GET /v1/cheat/status 看 candidates 候选清单，再带 pid 预
    登记，之后任务附加时 _select_emulator_pid_impl 命中预登记直接选定——
    全程无弹窗（原多空闲场景必弹 GUI 选择窗，API/agent 场景会阻塞）。

    校验三关（任一不满足 400 VALIDATION，detail 带原因与候选清单）：
    - 进程存在（psutil 实时查询，模拟器重启后旧 pid 会失效）；
    - 进程名 == ctx.cfg.vmProcessName.value（与选择流程的枚举口径一致，
      防预登记到别的配置要附加的进程）；
    - 未被其他配置占用（occupied_pids；自己占用允许——重复 connect 幂等）。
    通过即 ctx.ce_pid = pid：occupied_pids 以 ce_pid 为占用凭据，预登记后
    并发启动的其他配置在锁内枚举时即看到占用标记，不会选中该进程。

    该配置若正停在人工进程选择窗上（界面启动的任务），本次预登记即视为对该
    弹窗的代答：关窗并采用此 pid（agent 可能在弹窗出现后才预登记，因此代答
    逻辑不依赖预登记先于建窗）。
    返回是否代答了待应答的弹窗。"""
    if not isinstance(pid, int) or isinstance(pid, bool):
        raise ApiError(VALIDATION, f'pid 需为整数: {pid!r}', detail={'pid': pid})
    from .cheat import _occupied_pid_owner, _pid_candidates   # 惰性导入防 tools↔cheat 环
    candidates = _pid_candidates(ctx)
    import psutil
    try:
        pname = psutil.Process(pid).name()
    except Exception as e:
        raise ApiError(VALIDATION, f'pid {pid} 的进程不存在或不可查询: {e!r}'[:200],
                       detail={'pid': pid, 'candidates': candidates}) from e
    expected = ctx.cfg.vmProcessName.value
    if pname != expected:
        raise ApiError(VALIDATION, f'pid {pid} 进程名不匹配: {pname}（配置要求 {expected}）',
                       detail={'pid': pid, 'name': pname, 'expected': expected,
                               'candidates': candidates})
    owner = _occupied_pid_owner(pid)
    if owner is not None and owner != ctx.name:
        raise ApiError(VALIDATION, f'pid {pid} 已被配置"{owner}"占用（其任务运行中）',
                       detail={'pid': pid, 'owner': owner, 'candidates': candidates})
    ctx.ce_pid = pid     # 预登记占用标记（附加成功后 CheatEngine.init_engine
                         # 也会写同一 pid——两处口径一致，预登记先于连接生效）
    ctx.ce_pid_by = 'pre_registered'  # 来源标记（status device.process.resolved_by 读端）
    logger.info(f'[API] device/connect pid 预登记: cfg={ctx.name} pid={pid}')
    # 先登记后代答：弹窗一关任务线程即读 ce_pid，顺序反了会读到空值误判"取消"
    from .cheat import _answer_pending_select   # 惰性导入
    return bool(_answer_pending_select(ctx.name, pid))


@tool('device_connect', 'observe', True,
      '被动建立/刷新设备连接（不拉起模拟器）；幂等，返回连接与 CE 附加现状；可选 pid 预登记多开进程')
def _tool_device_connect(ctx, pid=None):
    """契约 §3.27 connect。被动连接（auto_start=False，就绪等待至多
    connectionTimeout）；已连接且健康则复用——_device_for 的 init 前置健康
    探测在模拟器重启致 IPC 失效时自动重建。

    pid 可选（int）：多开进程预登记——校验三关见 _claim_pid（非法/冲突
    400 VALIDATION）。预登记先于连接执行（ce_pid 即占用凭据，连接失败不
    影响已预登记的占用标记），响应带 pid_claimed（本次请求是否执行了预登记）
    与 dialog_answered（本次预登记是否代答了待应答的进程选择弹窗）。"""
    answered = False
    if pid is not None:
        answered = _claim_pid(ctx, pid)
    dev = _device_for(ctx)
    return _device_info(ctx, dev, pid_claimed=pid is not None, dialog_answered=answered)


@tool('device_disconnect', 'navigate', False, '断开并销毁设备连接（含 CE 句柄与连接池条目）；运行中默认拒断，force 先停任务',
      side_effect='reset_device')
def _tool_device_disconnect(ctx, force=False):
    """契约 §3.27 disconnect。ctx.reset_device 语义：停止本配置任务
    （kind=device_reset）+ 销毁设备/CE 句柄/连接池条目，不影响其他配置。"""
    running = bool(getattr(ctx, 'is_running', False))
    if running and not force:
        raise ApiError(TASK_RUNNING,
                       f'配置 "{ctx.name}" 任务运行中，断开连接需 force=true（将先停止任务）',
                       detail={'cfg': ctx.name})
    ctx.reset_device()
    return {'cfg': ctx.name, 'disconnected': True, 'stopped_task': running}


@tool('device_reconnect', 'navigate', False, '强制重连：断开（含停任务）后重建——模拟器重启/连接失效恢复',
      side_effect='reset_device')
def _tool_device_reconnect(ctx):
    """契约 §3.27 reconnect = disconnect(force) + connect。断开后 getDevice
    新建连接（连接池条目已随 reset_device 移除，不会复用旧实例）。"""
    running = bool(getattr(ctx, 'is_running', False))
    ctx.reset_device()
    dev = _device_for(ctx)
    return _device_info(ctx, dev, stopped_task=running)
