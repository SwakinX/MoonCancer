# coding: utf-8
"""本地 HTTP 适配器（契约《api-contract.md》§3 全表）：stdlib http.server 上的 /v1 路由层。

定位：注册表之上的薄适配器——观察/动作/任务端点全部映射 registry.invoke
（resolve_ctx + 线程绑定 + 参数校验 + 异常归一已在 invoke 完成），server 只做
HTTP ↔ invoke 的协议翻译：
- 鉴权（auth.check_auth，除 GET /v1/status 全豁免）→ 状态门（act/cheat）
  → 执行；任何有效令牌拥有全部权限，动作类请求（act/cheat/task 等）
  记令牌名审计日志；
- ApiError → .http_status + .to_dict()（契约 §1.4 统一错误体）；
- 非契约异常 → 500 INTERNAL（message 留 repr 摘要，堆栈进日志）。

路由要点：
- observe 端点（shots/battle_state/query_state/detect_catalog/templates/logs/
  events/status）不经状态门（只读常开）；act/*、app/launch、battle/* 与
  cheat/* 经状态门（任务运行中未暂停 → 409 TASK_RUNNING，先 task/pause 或
  task/stop）；task/stop 与 device 断连不经状态门（大红按钮原则）；
- plans/{name} 读写均不经状态门（契约 §3.25）；cheat/* 鉴权即可（契约 §3.26）；
  PATCH 方法经 do_PATCH 进同一分发器；
- task/pause | task/resume → 介入模型暂停/恢复（暂停即静默 + api_paused_at
  标记 + task.paused/resumed 事件 + 空闲自动恢复看护，契约 §3.19/§5）；
- shots/current → screenshot 工具 bytes 直出（X-Shot-Id/X-Shot-Ts 头）；
  shots/{id} → logs/ 存档 PNG（Fuse_*/Stop_*/SpecialDrop_* 及将来
  QUEST_STUCK_{ts}/shot_*，id=文件名 stem，逐段校验 + realpath 包含检查防穿越）；
- events?since= → 事件总线游标查询，超窗 410 EVENTS_TRUNCATED；
- task/start → confirm.task_start（ui_call 提交主线程）→ 缺省同步
  阻塞至终态 → 200（无服务端超时，契约 §3.16）；显式 wait=false →
  202 受理；task/wait → 断线后的终态重挂原语（§3.28）。

生命周期：start_server/stop_server 供 app.py 调用（apiEnable 关 → 不启动；
daemon 线程跑 serve_forever，窗口最小化不影响——生命周期绑定应用进程，
契约 §1.1）；空闲自动恢复看护线程（60s tick，apiIdleResumeMin）随
服务起停。测试可整体替换 events._bus 单例并 monkeypatch
registry.invoke / 本模块 *_ seam 函数离线运行。
"""
import json
import logging
import os
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from common.const import __semver__

from . import auth, confirm, events, registry
from .errors import (ApiError, INTERNAL, NOT_FOUND,
                     TASK_RUNNING, VALIDATION)

logger = logging.getLogger('MC.api.server')

_MAX_BODY = 10 * 1024 * 1024     # 请求体上限（防滥用；本协议无需大包）
_TAIL_DEFAULT = 100
_TAIL_MAX = 500                  # 契约 §3.9：tail 上限 500


# ==================== 配置接缝（测试可 monkeypatch；生产走 common.config） ====================

def _api_enabled() -> bool:
    from common.config import cfgGUI
    return bool(cfgGUI.apiEnable.value)


def _api_port() -> int:
    from common.config import cfgGUI
    return int(cfgGUI.apiPort.value)


def _current_cfg() -> str:
    from common.config import cfgGUI
    return cfgGUI.currentCfg.value


def _config_names() -> list:
    from common.config import get_config_list
    return get_config_list()


def _get_context(name):
    """已存在的任务上下文（不创建——status 轮询不得为每个配置建档）"""
    from scripts.task.context import get_context
    return get_context(name)


def _logs_dir() -> str:
    """logs 目录（Fuse_*/Stop_*/SpecialDrop_* 存档根）：源码模式仓库根/logs，
    打包模式 cwd 相对 ../logs（与 common/logger.py log_dir 同约定）"""
    pkg_rel = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'logs'))
    if os.path.isdir(pkg_rel):
        return pkg_rel
    return os.path.abspath('../logs')


def _emulator_running(cfg) -> bool:
    """模拟器实例运行探测接缝（scripts.device.controller.emulator_running 惰性
    导入——真模块连带 device/manager 全家，status 轮询不加重导入面；测试
    patch 本函数离线注入）"""
    from scripts.device.controller import emulator_running
    return emulator_running(cfg)


def _templates_index() -> dict:
    """模板清单（契约 §3.8）：{group}/{name} + 尺寸 + used_by + 占位标注。

    used_by 反查检测目录（meta.load_catalog 的 templates 引用）；资源未就绪
    （IMG 空组）安全降级为空清单，不抛——观察层不因资产缺失而 500。"""
    items = []
    try:
        from common.image import IMG
        from . import meta as _meta
        used_by = {}
        try:
            for s in _meta.load_catalog().get('states', []):
                for ref in (s.get('meta') or {}).get('templates') or []:
                    used_by.setdefault(ref, []).append(s['name'])
        except Exception:
            pass

        def add(ref, data):
            if data is None:
                items.append({'ref': ref, 'size': None, 'used_by': used_by.get(ref, []),
                              'placeholder': True})
                return
            bgr, _alpha = data
            h, w = bgr.shape[:2]
            items.append({'ref': ref, 'size': [int(w), int(h)],
                          'used_by': used_by.get(ref, []), 'placeholder': False})

        for group, attr in (('base', 'BASE'), ('cn', 'IMG_CN'), ('jp', 'IMG_JP')):
            g = getattr(IMG, attr).value            # _TemplateGroup（属性名大写 stem）
            for name in list(getattr(g, '_names', [])):
                add(f'{group}/{name}', getattr(g, name, None))
        for group, attr in (('reisou', 'REISOU'), ('grandduel', 'GRANDDUEL')):
            for name, data in dict(getattr(IMG, attr).value).items():   # 中文 stem 字典
                add(f'{group}/{name}', data)
    except Exception as e:                          # 资产/依赖缺失：空清单降级
        logger.warning(f'模板清单构建失败（降级为空）: {e!r}')
    return {'templates': items}


# ==================== 响应载体 ====================

class _Raw:
    """PNG 直出响应：bytes + Content-Type + 附加响应头（X-Shot-Id 等）"""

    def __init__(self, data: bytes, content_type: str, headers: dict = None):
        self.data = data
        self.content_type = content_type
        self.headers = headers or {}


class _Request:
    """路由处理上下文：query 参数 / JSON body / 正则捕获组"""
    __slots__ = ('query', 'body', 'match', 'path')

    def __init__(self, query, body, match, path):
        self.query = query
        self.body = body if isinstance(body, dict) else {}
        self.match = match
        self.path = path

    def q(self, name, default=None):
        """query 参数首值（缺省 default）"""
        vals = self.query.get(name)
        return vals[0] if vals else default

    def cfg(self):
        """cfg 参数：POST 取 body['cfg']，回退 query（契约 §1.3 省略取当前配置）"""
        v = self.body.get('cfg')
        if isinstance(v, str) and v.strip():
            return v
        v = self.q('cfg')
        return v if isinstance(v, str) and v.strip() else None


def _jsonify(v):
    """JSON 序列化兜底（契约 §1.3 JSON UTF-8）：tuple→list、numpy 标量/数组→
    原生、set→list、bytes→占位串（bytes 仅 PNG 端点直出，JSON 体不该出现）。"""
    try:
        import numpy as np
        if isinstance(v, np.integer):
            return int(v)
        if isinstance(v, np.floating):
            return float(v)
        if isinstance(v, np.bool_):
            return bool(v)
        if isinstance(v, np.ndarray):
            return v.tolist()
    except Exception:
        pass
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, dict):
        return {str(k): _jsonify(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set, frozenset)):
        return [_jsonify(x) for x in v]
    if isinstance(v, bytes):
        return f'<{len(v)} bytes binary>'
    return str(v)


# ==================== 介入模型（状态门） ====================
# 外部介入不持锁，采用四件套：task/pause 暂停即静默、apiIdleResumeMin 空闲
# 自动恢复、act/cheat 状态门、令牌名审计日志（语义见契约 §5 / 设计文档 §7.4）。

# 动作类请求的令牌名审计前缀（act/cheat/task/device/battle；observe 轮询不记）
_AUDIT_PREFIXES = ('/act/', '/app/', '/navigate/', '/battle/', '/cheat/', '/task/', '/device/')

# 空闲自动恢复看护 tick（秒，契约 §5.2）
_IDLE_TICK = 60.0


def _check_state_gate(req: _Request):
    """状态门（契约 §3.10/§3.26/§5.3）：目标配置任务运行中且未暂停 → 409
    TASK_RUNNING，提示先 task/pause（暂停即静默 guardian）或 task/stop；
    任务已暂停或未运行放行。observe 与 task 组路由不挂本门（路由表 state_gate 列）。

    cfg 未知名不在此拦截（交给工具层 resolve_ctx 报 404）；ctx 不存在（配置
    从未运行）视为未运行放行。"""
    cfg = req.cfg()
    if cfg is not None and cfg not in _config_names():
        return
    ctx = _get_context(cfg or _current_cfg())
    if ctx is None:
        return
    if getattr(ctx, 'is_running', False) and not ctx.schedule.isPaused():
        raise ApiError(TASK_RUNNING,
                       f'配置 "{ctx.name}" 任务运行中，动作类端点被状态门拒绝'
                       f'（先 POST /v1/task/pause 暂停任务——暂停即静默 guardian——'
                       f'或 POST /v1/task/stop 后重试）',
                       detail={'cfg': ctx.name})


def _pause_target(cfg):
    """pause/resume 的目标解析：显式 cfg 校验存在（404 NOT_FOUND）；不经
    resolve_ctx 建档——未运行配置的 pause/resume 是幂等空操作，不应为它建档。"""
    if cfg is not None and cfg not in _config_names():
        raise ApiError(NOT_FOUND, f'配置方案不存在: {cfg}', detail={'name': cfg})
    name = cfg or _current_cfg()
    return _get_context(name), name


def _emit_task_state(type_: str, cfg: str, data: dict):
    """task.paused / task.resumed 事件发射（总线异常不影响暂停状态机）"""
    try:
        events.get_bus().emit(type_, cfg, data)
    except Exception as e:
        logger.warning(f'{type_} 事件发射失败（忽略）: {e!r}')


def _task_pause(cfg=None, reason='api') -> dict:
    """task/pause 实现（契约 §3.19）：运行中 → setPause(True)（暂停即静默
    该上下文全部线程，schedule.checkSuspend 阻塞语义）+ 置 ctx.api_paused_at
    （空闲自动恢复的凭据标记）+ 事件 task.paused(reason=api)；已暂停/未运行
    → 幂等 already=true（不动标记——用户手动暂停不归 API 管，自动恢复不误触）。"""
    ctx, name = _pause_target(cfg)
    if ctx is None or not getattr(ctx, 'is_running', False) or ctx.schedule.isPaused():
        return {'paused': True, 'already': True}
    ctx.schedule.setPause(True)
    ctx.api_paused_at = time.time()
    logger.info(f'[API] task/pause: cfg={name}')
    _emit_task_state('task.paused', name, {'reason': reason})
    return {'paused': True, 'already': False}


def _task_resume(cfg=None, reason='api') -> dict:
    """task/resume 实现（契约 §3.19）：暂停中 → 清 api_paused_at +
    setPause(False) + 事件 task.resumed（reason=api|idle）；未暂停幂等
    already=true（顺带清残留标记，不发事件）。"""
    ctx, name = _pause_target(cfg)
    if ctx is None or not ctx.schedule.isPaused():
        if ctx is not None:
            ctx.api_paused_at = None       # 用户已手动恢复等残留：静默清标记
        return {'resumed': True, 'already': True}
    ctx.api_paused_at = None
    ctx.schedule.setPause(False)
    logger.info(f'[API] task/resume: cfg={name} reason={reason}')
    _emit_task_state('task.resumed', name, {'reason': reason})
    return {'resumed': True, 'already': False}


def _idle_resume_min() -> int:
    """apiIdleResumeMin（分钟，0=关闭，契约 §5.2）；配置缺失（旧 gui.json/
    纯桩环境）按 0 容错——自动恢复缺配置时不误恢复。"""
    try:
        from common.config import cfgGUI
        item = getattr(cfgGUI, 'apiIdleResumeMin', None)
        return int(item.value) if item is not None else 0
    except Exception:
        return 0


def _idle_due(now, paused_at, last_request_at, threshold_min) -> bool:
    """空闲自动恢复判定（纯函数，测试友好）：阈值 >0 且暂停时长超阈值 且
    阈值窗口内无该 cfg 的 API 请求（registry.last_request_at，invoke 处维护）。
    threshold_min<=0（0=关闭）恒 False。"""
    if not threshold_min or threshold_min <= 0:
        return False
    window = threshold_min * 60
    if now - paused_at <= window:
        return False
    if last_request_at is not None and now - last_request_at <= window:
        return False
    return True


def _all_contexts():
    """全部任务上下文（看护扫描对象；模块级接缝供测试替换）"""
    from scripts.task.context import all_contexts
    return all_contexts()


def _idle_resume_tick(now=None) -> list:
    """看护单次扫描（契约 §5.2 空闲自动恢复）：api_paused_at 非空且空闲超时
    （暂停时长与最近 API 请求均超 apiIdleResumeMin 窗口）的配置 → 清标记 +
    setPause(False) + 事件 task.resumed(reason=idle) + warning 日志。仅恢复
    API 暂停的配置（标记为凭据），不动用户手动暂停；任务已结束/用户已手动
    恢复的残留标记静默清除（不发事件）。返回本 tick 恢复的配置名列表。"""
    now = time.time() if now is None else now
    threshold = _idle_resume_min()
    resumed = []
    for ctx in _all_contexts():
        paused_at = getattr(ctx, 'api_paused_at', None)
        if paused_at is None:
            continue
        if not getattr(ctx, 'is_running', False) or not ctx.schedule.isPaused():
            ctx.api_paused_at = None       # 已结束/已手动恢复：清残留标记即可
            continue
        if _idle_due(now, paused_at, registry.last_request_at(ctx.name), threshold):
            ctx.api_paused_at = None
            ctx.schedule.setPause(False)
            logger.warning(f'[API] 空闲自动恢复: cfg={ctx.name} '
                           f'paused_s={round(now - paused_at, 1)} '
                           f'threshold_min={threshold}')
            _emit_task_state('task.resumed', ctx.name, {'reason': 'idle'})
            resumed.append(ctx.name)
    return resumed


def _idle_watchdog_loop(stop: threading.Event):
    """空闲自动恢复看护线程（daemon，60s tick；stop 事件置位即退出）。
    单 tick 异常不杀线程（下一 tick 重试）——看护自身故障不放大为服务故障。"""
    while not stop.wait(_IDLE_TICK):
        try:
            _idle_resume_tick()
        except Exception:
            logger.exception('空闲自动恢复扫描异常（下一 tick 重试）')


# ==================== 路由处理函数 ====================

# ---- observe（scope: observe，不经状态门） ----

def _h_status(req: _Request):
    """契约 §3.1：就绪探测 + 全局状态。无鉴权（启动接力轮询用）。"""
    return {
        'version': __semver__,
        'ready': True,
        'api': {'port': _api_port()},
        'current_cfg': _current_cfg(),
        'last_event_seq': events.get_bus().last_seq(),
        'configs': _configs_snapshot(),
    }


# status device 段的模拟器运行探测 TTL 缓存：MuMu/雷电按实例探测是
# MuMuManager/LDManager 子进程调用（重），status 为无鉴权高频轮询端点，
# 不能裸调——name → (monotonic_ts, state)，5 秒内复用上次探测结果
_EMU_CACHE = {}
_EMU_TTL = 5.0


def _emulator_state(name, cfg) -> dict:
    """契约 §3.1 device.emulator：该配置绑定的模拟器是否在跑。

    {'running': bool|None, 'checked_by': 'instance'|'name'}——running=None
    为探测失败（cfg 缺失/异常），如实报未知而非臆断未运行。经 _EMU_CACHE
    TTL 缓存（见上），探测走 _emulator_running 接缝；结果快照拷贝返回，
    调用方改动不污染缓存。"""
    now = time.monotonic()
    hit = _EMU_CACHE.get(name)
    if hit is not None and now - hit[0] < _EMU_TTL:
        return dict(hit[1])
    state = {'running': None, 'checked_by': 'name'}
    try:
        sim = cfg.simulatorType.value
        state['checked_by'] = ('instance' if sim in ('mumu', 'mumu_global',
                                                     'leidian', 'leidian14')
                               else 'name')
        raw = _emulator_running(cfg)
        # 探测失败可能返回 None（controller 层语义）：bool() 会吃掉 None，
        # 读端区分"确认未运行"与"探测失败"
        state['running'] = None if raw is None else bool(raw)
    except Exception as e:
        logger.debug(f'emulator_running 探测失败（{name}）: {e!r}')
    _EMU_CACHE[name] = (now, state)
    return dict(state)


def _attached_process(ctx):
    """契约 §3.1 device.process：该配置附加的模拟器进程（多开分辨），
    {'pid', 'create_time', 'resolved_by'} 或 None。

    ce_pid 为附加/预登记时写入的占用凭据，不随进程退出自动清理——读端
    实时校验：进程不存在或名字与 vmProcessName 不匹配（陈旧附加）如实报
    null，不在读端清除状态（写端 attach/reset 链路负责）。resolved_by 取
    ce_pid 来源标记（缺省 'attach'）。"""
    pid = getattr(ctx, 'ce_pid', None)
    if pid is None:
        return None
    try:
        import psutil
        p = psutil.Process(pid)
        if p.name() != ctx.cfg.vmProcessName.value:
            return None
        return {'pid': int(pid), 'create_time': p.create_time(),
                'resolved_by': getattr(ctx, 'ce_pid_by', None) or 'attach'}
    except Exception as e:
        logger.debug(f'附加进程快照读取失败（{getattr(ctx, "name", "?")}）: {e!r}')
        return None


def _pending_dialog(name: str):
    """该配置待应答的人工弹窗快照（契约 §3.1 device.pending_dialog）。

    目前仅进程选择窗：{kind: 'process_select', cfg, candidates: [...]}；无则
    None。界面启动的任务停在人工弹窗上时，外部 agent 据此得知"为何卡住"及
    可代答的候选。接缝：惰性经 api.cheat._pending_dialog 转调（真模块
    scripts.battle.cheat 导入面重），测试 patch 本函数离线注入。"""
    try:
        from .cheat import _pending_dialog as _seam
        return _seam(name)
    except Exception as e:
        logger.debug(f'待应答弹窗读取失败（{name}）: {e!r}')
        return None


def _configs_snapshot() -> list:
    """各配置任务状态（契约 §3.1 configs[]）。device.emulator 为模拟器实例
    运行探测（TTL 缓存）；device.process 为该配置附加的模拟器进程（ce_pid
    实时校验，四级进程解析链未实现——resolved_by 暂为附加来源标记）；
    process 未解析且存在多开候选（>1）时附 candidates 歧义预警。"""
    out = []
    for name in _config_names():
        ctx = None
        try:
            ctx = _get_context(name)
        except Exception as e:
            logger.debug(f'ctx 读取失败（{name}）: {e!r}')
        running = False
        paused = False
        task = None
        fuse = {'value': 0, 'max': 300, 'suspended': False}
        connected = False
        region, sim_type = 'CN', 'mumu'
        emu_cfg = None
        if ctx is not None:
            running = bool(ctx.is_running)
            paused = running and bool(ctx.schedule.isPaused())
            fuse = {'value': int(getattr(ctx.fuse, 'value', 0)),
                    'max': int(getattr(ctx.fuse, 'max', 300)),
                    'suspended': bool(getattr(ctx.fuse, '_suspended', False))}
            connected = ctx.device is not None
            try:
                tm = ctx.task_manager
                cur = tm.current_task
                task = cur.task_type.value if cur is not None else None
            except Exception as e:
                logger.debug(f'current_task 读取失败（{name}）: {e!r}')
            try:
                region = ctx.cfg.region.value
                sim_type = ctx.cfg.simulatorType.value
                emu_cfg = ctx.cfg
            except Exception as e:
                logger.debug(f'cfg 快照读取失败（{name}）: {e!r}')
        else:
            # 无上下文（从未运行）：读盘取 region/simulator（缺失按默认）
            try:
                from common.config import build_config
                c = build_config(name)
                region = c.region.value
                sim_type = c.simulatorType.value
                emu_cfg = c
            except Exception as e:
                logger.debug(f'build_config 失败（{name}）: {e!r}')
        proc = _attached_process(ctx) if ctx is not None else None
        device = {
            'connected': connected, 'simulator_type': sim_type,
            'emulator': _emulator_state(name, emu_cfg),
            'process': proc,
        }
        pend = _pending_dialog(name)
        if pend is not None:
            # 任务停在人工弹窗上：如实暴露，agent 可代答/停止
            device['pending_dialog'] = pend
        if proc is None and ctx is not None:
            # 多开歧义预警（契约 §3.1：未解析附 candidates）——仅多候选（>1）
            # 才带，单候选/零候选省载荷
            try:
                from .cheat import _pid_candidates
                cands = _pid_candidates(ctx)
                if len(cands) > 1:
                    device['candidates'] = cands
            except Exception as e:
                logger.debug(f'候选清单读取失败（{name}）: {e!r}')
        status = ('running' if not paused else 'paused') if running else 'idle'
        out.append({
            'name': name, 'running': running, 'task': task, 'status': status,
            'paused': paused, 'region': region, 'fuse': fuse,
            'device': device,
        })
    return out


def _h_plans(req: _Request):
    """契约 §3.2：配置方案清单（list_plans 工具，只读）"""
    return registry.invoke('list_plans')


def _h_plan_get(req: _Request):
    """契约 §3.25：单方案详情（读 scope: task，不经状态门；方案名取路径段）"""
    return registry.invoke('plan_get', cfg=unquote(req.match.group(1)))


def _h_plan_update(req: _Request):
    """契约 §3.25：部分更新方案（不经状态门；PATCH body 即 updates dict）"""
    return registry.invoke('plan_update', cfg=unquote(req.match.group(1)),
                           updates=req.body)


def _shot_payload(data: bytes, req: _Request):
    """截图直出载荷（契约 §3.3/§3.4）：缺省 PNG 原样；?format=jpeg
    （&quality=1~95，缺省 75）经 cv2 转 JPEG——720p PNG 常态 0.5~1.5MB、
    JPEG q75 约 80~150KB，差一个数量级：内联 base64 进 agent 会话与附件
    字节上限友好（vision 判断场景无损细节无价值；OCR/模板对比走各自端点
    不经此路）。非法参数 400 VALIDATION。"""
    fmt = req.q('format')
    if fmt is None or fmt.lower() == 'png':
        return bytes(data), 'image/png'
    if fmt.lower() not in ('jpeg', 'jpg'):
        raise ApiError(VALIDATION, f'format 需为 png/jpeg: {fmt!r}', detail={'format': fmt})
    q_raw = req.q('quality', '75')
    try:
        quality = int(q_raw)
    except (TypeError, ValueError):
        raise ApiError(VALIDATION, f'quality 需为 1~95 整数: {q_raw!r}',
                       detail={'quality': q_raw})
    if not 1 <= quality <= 95:
        raise ApiError(VALIDATION, f'quality 需为 1~95 整数: {quality}',
                       detail={'quality': quality})
    import cv2
    import numpy as np
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ApiError(INTERNAL, '截图解码失败，无法转 JPEG', detail={'format': 'jpeg'})
    ok, buf = cv2.imencode('.jpg', img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise ApiError(INTERNAL, 'JPEG 编码失败', detail={'format': 'jpeg'})
    return buf.tobytes(), 'image/jpeg'


def _h_shot_current(req: _Request):
    """契约 §3.3：当前帧截图（screenshot 工具 PNG bytes 直出；?format=jpeg 可选转码）"""
    data = registry.invoke('screenshot', cfg=req.cfg())
    if not isinstance(data, (bytes, bytearray)):
        raise ApiError(INTERNAL, f'screenshot 工具返回非 bytes: {type(data).__name__}',
                       detail={'tool': 'screenshot'})
    payload, media = _shot_payload(bytes(data), req)
    ts = time.time()
    return _Raw(payload, media,
                {'X-Shot-Id': f'{int(ts * 1000):x}-{uuid.uuid4().hex[:8]}',
                 'X-Shot-Ts': str(int(ts))})


_SHOT_SEGMENT = re.compile(r'[A-Za-z0-9][A-Za-z0-9_\-. ]*')


def _resolve_shot_path(shot_id: str) -> str:
    """存档 id → logs/ 下真实路径（契约 §3.4：拒绝穿越，逐段白名单校验）。

    id 形如 Fuse_00 / Stop_20xx… / SpecialDrop_… / QUEST_STUCK_{ts}/shot_01
    （相对 logs/ 的安全路径，可含一层子目录）；缺省按文件名 stem 处理，
    容错补 .png 后缀。"""
    if not shot_id or len(shot_id) > 200:
        raise ApiError(NOT_FOUND, f'截图存档不存在: {shot_id!r}', detail={'id': shot_id})
    shot_id = unquote(shot_id).replace('\\', '/').strip('/')
    parts = shot_id.split('/')
    for p in parts:
        if p in ('', '.', '..') or not _SHOT_SEGMENT.fullmatch(p):
            raise ApiError(NOT_FOUND, f'截图存档路径不合法（拒绝穿越）: {shot_id!r}',
                           detail={'id': shot_id})
    rel = os.path.join(*parts)
    if not rel.lower().endswith('.png'):
        rel += '.png'
    base = os.path.realpath(_logs_dir())
    full = os.path.realpath(os.path.join(base, rel))
    if full != base and not full.startswith(base + os.sep):
        raise ApiError(NOT_FOUND, f'截图存档路径越界（拒绝穿越）: {shot_id!r}',
                       detail={'id': shot_id})
    if not os.path.isfile(full):
        raise ApiError(NOT_FOUND, f'截图存档不存在: {shot_id}', detail={'id': shot_id})
    return full


def _h_shot_by_id(req: _Request):
    """契约 §3.4：存档截图（事件引用；PNG 直出，?format=jpeg 可选转码）"""
    path = _resolve_shot_path(req.match.group(1))
    with open(path, 'rb') as f:
        data = f.read()
    payload, media = _shot_payload(data, req)
    return _Raw(payload, media,
                {'X-Shot-Id': os.path.splitext(os.path.basename(path))[0],
                 'X-Shot-Ts': str(int(os.path.getmtime(path)))})


def _h_battle_state(req: _Request):
    """契约 §3.5：战斗结构化快照（battle_state 工具）"""
    return registry.invoke('battle_state', cfg=req.cfg())


def _h_query_state(req: _Request):
    """契约 §3.6：只读谓词批量查询。?meta= → with_meta（缺省 true 富化模式）"""
    meta = req.q('meta')
    with_meta = meta is None or meta.lower() not in ('false', '0')
    return registry.invoke('query_state', cfg=req.cfg(),
                           names=req.q('names', ''), with_meta=with_meta)


def _h_ocr(req: _Request):
    """契约 §3.24：OCR 富结果。?rect=[x1,y1,x2,y2] 相对（JSON 数组或逗号分隔，可选）"""
    rect = None
    raw = req.q('rect')
    if raw is not None:
        rect = _parse_rect_q(raw)
    return registry.invoke('ocr', cfg=req.cfg(), rect=rect)


def _h_device_connect(req: _Request):
    """契约 §3.27：被动建立/刷新连接（观察端点不隐式建连的显式入口）。

    pid 可选 body 参数：多开进程预登记（int，校验与登记在工具层——非法/冲突
    400 VALIDATION，detail 带候选清单），响应带 pid_claimed。"""
    return registry.invoke('device_connect', cfg=req.cfg(), pid=req.body.get('pid'))


def _h_device_disconnect(req: _Request):
    """契约 §3.27：断开连接（body.force=true 时先停运行中任务）"""
    return registry.invoke('device_disconnect', cfg=req.cfg(),
                           force=bool(req.body.get('force', False)))


def _h_device_reconnect(req: _Request):
    """契约 §3.27：强制重连（断开+重建，模拟器重启/连接失效恢复）"""
    return registry.invoke('device_reconnect', cfg=req.cfg())


def _parse_rect_q(raw):
    """rect 查询参数解析：JSON 数组或逗号分隔 4 数（有序性校验在工具层）"""
    try:
        v = json.loads(raw)
        if isinstance(v, list):
            return v
    except (ValueError, TypeError):
        pass
    try:
        return [float(x) for x in raw.split(',')]
    except (AttributeError, ValueError):
        raise ApiError(VALIDATION, f'rect 需为 [x1,y1,x2,y2]（JSON 数组或逗号分隔）: {raw!r}',
                       detail={'rect': raw})


def _h_detect_catalog(req: _Request):
    """契约 §3.7：只读谓词全目录（detect_catalog 工具）"""
    return registry.invoke('detect_catalog')


def _h_templates(req: _Request):
    """契约 §3.8：模板清单"""
    return _templates_index()


def _h_template_png(req: _Request):
    """契约 §3.8：模板 PNG 本体（template 工具；占位条目 → 404）"""
    data = registry.invoke('template', ref=unquote(req.match.group(1)))
    if not isinstance(data, (bytes, bytearray)):
        raise ApiError(INTERNAL, f'template 工具返回非 bytes: {type(data).__name__}',
                       detail={'tool': 'template'})
    return _Raw(bytes(data), 'image/png')


def _h_logs(req: _Request):
    """契约 §3.9：日志尾。?cfg=main → 公共日志（source='main'）；tail 上限 500"""
    cfg = req.cfg()
    tail_raw = req.q('tail')
    if tail_raw is None:
        tail = _TAIL_DEFAULT
    else:
        try:
            tail = int(tail_raw)
        except (TypeError, ValueError):
            raise ApiError(VALIDATION, f'tail 需为整数: {tail_raw!r}', detail={'tail': tail_raw})
    kwargs = {'n': tail}
    if cfg == 'main':
        kwargs['source'] = 'main'               # 公共日志：cfg 不参与 ctx 解析
    else:
        kwargs['cfg'] = cfg                     # 其余按配置名解析 ctx（404 校验在内）
    return registry.invoke('log_tail', **kwargs)


def _h_events(req: _Request):
    """契约 §3.22：事件游标轮询。since 省略=只收新事件；超窗 → 410（总线抛）"""
    since_raw = req.q('since')
    since = None
    if since_raw is not None:
        try:
            since = int(since_raw)
        except (TypeError, ValueError):
            raise ApiError(VALIDATION, f'since 需为整数游标: {since_raw!r}',
                           detail={'since': since_raw})
    evs, last = events.get_bus().query(since)
    return {'events': evs, 'last_seq': last}


# ---- navigate（scope: navigate，路由表挂状态门） ----

def _h_act_tap(req: _Request):
    b = req.body
    return registry.invoke('tap', cfg=req.cfg(), pos=b.get('pos'), wait=b.get('wait', 0))


def _h_act_swipe(req: _Request):
    b = req.body
    return registry.invoke('swipe', cfg=req.cfg(), begin=b.get('begin'), end=b.get('end'),
                           duration=b.get('duration', 0.8), steps=b.get('steps', 5))


def _h_act_press(req: _Request):
    b = req.body
    return registry.invoke('press', cfg=req.cfg(), key=b.get('key'), wait=b.get('wait', 0))


def _h_act_back(req: _Request):
    return registry.invoke('back', cfg=req.cfg())


def _h_app_launch(req: _Request):
    return registry.invoke('launch_app', cfg=req.cfg())


# ---- navigate 语义导航（scope: navigate，路由表挂状态门） ----

def _h_navigate_home(req: _Request):
    return registry.invoke('navigate_home', cfg=req.cfg(),
                           timeout=req.body.get('timeout', 30))


def _h_navigate_ordeal_call(req: _Request):
    b = req.body
    return registry.invoke('navigate_ordeal_call', cfg=req.cfg(),
                           quest=b.get('quest'), timeout=b.get('timeout', 90))


def _h_navigate_grand_duel(req: _Request):
    b = req.body
    return registry.invoke('navigate_grand_duel', cfg=req.cfg(),
                           grand_quest=b.get('grand_quest'), timeout=b.get('timeout', 90))


# ---- battle（scope: battle——契约 §3.15 四端点，v1 按键序列包装） ----

def _h_battle_tap_card(req: _Request):
    """契约 §3.15：指令卡/宝具卡点选（index 0~4 指令卡、5~7 宝具卡）"""
    b = req.body
    return registry.invoke('battle_tap_card', cfg=req.cfg(),
                           index=b.get('index'), wait=b.get('wait', 0))


def _h_battle_cast_skill(req: _Request):
    """契约 §3.15：从者技能施放（slot A~L；target 1~3 可选）"""
    b = req.body
    return registry.invoke('battle_cast_skill', cfg=req.cfg(), slot=b.get('slot'),
                           target=b.get('target'), wait=b.get('wait', 0))


def _h_battle_order_change(req: _Request):
    """契约 §3.15：换人（out/in 各 1~6 → 礼装位 T~P + Z 确认）。

    body 的 "in" 为 Python 保留字 → 工具参数名 swap_in（registry 层换名）。"""
    b = req.body
    return registry.invoke('battle_order_change', cfg=req.cfg(),
                           out=b.get('out'), swap_in=b.get('in'), wait=b.get('wait', 0))


def _h_battle_select_enemy(req: _Request):
    """契约 §3.15：选取敌人（pos 1~3 → NUM4~NUM6）"""
    b = req.body
    return registry.invoke('battle_select_enemy', cfg=req.cfg(),
                           pos=b.get('pos'), wait=b.get('wait', 0))


# ---- cheat（scope: cheat，路由表挂状态门——契约 §3.26） ----

def _h_cheat_status(req: _Request):
    """契约 §3.26：附加状态只读报告（?cfg=；不触发惰性附加）"""
    return registry.invoke('cheat_status', cfg=req.cfg())


def _h_cheat_enhance(req: _Request):
    """契约 §3.26：我方全体强化（数值缺省 DEFAULT_*，count 缺省从屏幕检测）"""
    b = req.body
    return registry.invoke('cheat_enhance', cfg=req.cfg(), count=b.get('count'),
                           atk=b.get('atk'), hp=b.get('hp'), hpul=b.get('hpul'),
                           npl=b.get('npl'))


def _h_cheat_enhance_from_screen(req: _Request):
    """契约 §3.26：按当前屏幕从者信息强化"""
    return registry.invoke('cheat_enhance_from_screen', cfg=req.cfg())


def _h_cheat_kill_all(req: _Request):
    """契约 §3.26：清空敌方血条（count 缺省从屏幕检测）"""
    b = req.body
    return registry.invoke('cheat_kill_all', cfg=req.cfg(),
                           enemy_count=b.get('enemy_count'), servant_count=b.get('servant_count'))


def _h_cheat_clean(req: _Request):
    """契约 §3.26：清空地址缓存（换关/重附加后调用）"""
    return registry.invoke('cheat_clean', cfg=req.cfg())


# ---- task（scope: task） ----

def _h_task_start(req: _Request):
    """契约 §3.16：任务启动（ui_call 提交主线程）。

    wait 缺省 true → 200 同步阻塞至终态（监督模型强制等待——无服务端
    超时，任务时长不定，可能数十分钟；客户端断开不影响任务，断线后经
    /v1/task/wait 重挂）；显式 wait=false → 202 受理（异步）。
    config_override（临时配置覆盖）原样透传，校验在 confirm.task_start
    （复用 plans 白名单/单字段校验）。同步监督模型（设计 §13 阶段3）：触发即停
    + 终态直接返回发起者，零轮询。"""
    b = req.body
    wait = b.get('wait', True)      # 原样透传，类型校验在 confirm.task_start（非 bool → 400）
    out = confirm.task_start(cfg=req.cfg(), task=b.get('task'),
                             auto_start=bool(b.get('auto_start', True)),
                             count=b.get('count'), quest_pos=b.get('quest_pos'),
                             wait=wait, config_override=b.get('config_override'))
    return (200, out) if wait is True else (202, out)


def _h_task_wait(req: _Request):
    """契约 §3.28：阻塞等待该配置任务终态——task/start 调用被宿主
    取消/断线后的重挂原语（同样无超时，阻塞至终态）；空闲即返：从未运行
    {done:false, running:false}，刚结束返回上次终态载荷（补查：code/status
    置 null，kind/reason/shots 照常）。"""
    return confirm.wait_task(cfg=req.cfg())


def _h_task_stop(req: _Request):
    """契约 §3.17：紧急停止（大红按钮：不经状态门；幂等 stopped:true）。

    缺省等待任务线程退出并如实返回 exited；body 带 wait=false 即发
    即回，timeout（秒，0~120）覆盖缺省 10——类型校验在工具层（非法 400）。"""
    b = req.body
    extra = {k: b[k] for k in ('wait', 'timeout') if k in b}
    return registry.invoke('task_stop', cfg=req.cfg(),
                           reason=b.get('reason', 'user requested'), **extra)


def _h_task_restart(req: _Request):
    """契约 §3.18：重启该配置最近任务（运行中 409 由工具层判定）"""
    return registry.invoke('task_restart', cfg=req.cfg())


# ---- task/pause | task/resume（scope: task，介入模型——契约 §3.19） ----

def _h_task_pause(req: _Request):
    """契约 §3.19：介入暂停（暂停即静默目标配置全部上下文线程；幂等 200）"""
    return _task_pause(req.cfg())


def _h_task_resume(req: _Request):
    """契约 §3.19：介入恢复（清 api_paused_at + setPause(False)；幂等 200）"""
    return _task_resume(req.cfg())


# ==================== 路由表（契约 §3 全表） ====================
# (method, path 正则[fullmatch，不含 /v1 前缀], state_gate, handler)
# state_gate：状态门——act/* 与 cheat/* 挂门
# （任务运行中未暂停 409 TASK_RUNNING）；observe/task/device/battle 不挂
# （task/stop 大红按钮原则保留）。除 GET /v1/status 外全部要求 Bearer token。

_ROUTES = [
    # observe（只读常开——不经状态门）
    ('GET',  re.compile(r'/status'),                      False, _h_status),
    ('GET',  re.compile(r'/plans'),                       False, _h_plans),
    ('GET',  re.compile(r'/plans/(.+)'),                  False, _h_plan_get),
    ('PATCH', re.compile(r'/plans/(.+)'),                 False, _h_plan_update),
    ('GET',  re.compile(r'/shots/current'),               False, _h_shot_current),
    ('GET',  re.compile(r'/shots/(.+)'),                  False, _h_shot_by_id),
    ('GET',  re.compile(r'/battle_state'),                False, _h_battle_state),
    ('GET',  re.compile(r'/query_state'),                 False, _h_query_state),
    ('GET',  re.compile(r'/ocr'),                         False, _h_ocr),
    ('GET',  re.compile(r'/detect_catalog'),              False, _h_detect_catalog),
    ('GET',  re.compile(r'/templates'),                   False, _h_templates),
    ('GET',  re.compile(r'/templates/(.+)'),              False, _h_template_png),
    ('GET',  re.compile(r'/logs'),                        False, _h_logs),
    ('GET',  re.compile(r'/events'),                      False, _h_events),
    # navigate（动作不幂等——契约 §1.5，重试需自行去重；状态门：任务运行中拒绝）
    ('POST', re.compile(r'/act/tap'),                     True,  _h_act_tap),
    ('POST', re.compile(r'/act/swipe'),                   True,  _h_act_swipe),
    ('POST', re.compile(r'/act/press'),                   True,  _h_act_press),
    ('POST', re.compile(r'/act/back'),                    True,  _h_act_back),
    ('POST', re.compile(r'/app/launch'),                  True,  _h_app_launch),
    ('POST', re.compile(r'/navigate/home'),               True,  _h_navigate_home),
    ('POST', re.compile(r'/navigate/ordeal_call'),        True,  _h_navigate_ordeal_call),
    ('POST', re.compile(r'/navigate/grand_duel'),         True,  _h_navigate_grand_duel),
    # 设备连接生命周期（契约 §3.27：connect 被动建连；disconnect/reconnect
    # 不经状态门——停任务语义与 task/stop 大红按钮同族）
    ('POST', re.compile(r'/device/connect'),              False, _h_device_connect),
    ('POST', re.compile(r'/device/disconnect'),           False, _h_device_disconnect),
    ('POST', re.compile(r'/device/reconnect'),            False, _h_device_reconnect),
    # battle（契约 §3.15 四端点：v1 按键序列包装；状态门同 act——任务运行中未暂停 409）
    ('POST', re.compile(r'/battle/tap_card'),             True,  _h_battle_tap_card),
    ('POST', re.compile(r'/battle/cast_skill'),           True,  _h_battle_cast_skill),
    ('POST', re.compile(r'/battle/order_change'),         True,  _h_battle_order_change),
    ('POST', re.compile(r'/battle/select_enemy'),         True,  _h_battle_select_enemy),
    # cheat（契约 §3.26：状态门——接管战斗的核心能力）
    ('GET',  re.compile(r'/cheat/status'),                True,  _h_cheat_status),
    ('POST', re.compile(r'/cheat/enhance'),               True,  _h_cheat_enhance),
    ('POST', re.compile(r'/cheat/enhance_from_screen'),   True,  _h_cheat_enhance_from_screen),
    ('POST', re.compile(r'/cheat/kill_all'),              True,  _h_cheat_kill_all),
    ('POST', re.compile(r'/cheat/clean'),                 True,  _h_cheat_clean),
    # task（task/stop 不经状态门——大红按钮原则，契约 §3.17；pause/resume 介入模型 §3.19）
    ('POST', re.compile(r'/task/start'),                  False, _h_task_start),
    ('POST', re.compile(r'/task/wait'),                   False, _h_task_wait),
    ('POST', re.compile(r'/task/stop'),                   False, _h_task_stop),
    ('POST', re.compile(r'/task/restart'),                False, _h_task_restart),
    ('POST', re.compile(r'/task/pause'),                  False, _h_task_pause),
    ('POST', re.compile(r'/task/resume'),                 False, _h_task_resume),
]


# ==================== HTTP Handler ====================

class ApiHandler(BaseHTTPRequestHandler):
    server_version = 'MoonCancerAPI/' + __semver__
    protocol_version = 'HTTP/1.1'       # 每响应必带 Content-Length（_send_* 保证）
    timeout = 30                        # 套接字读超时：慢/死连接不永久占用请求线程

    def log_message(self, fmt, *args):      # 访问日志降级 debug（默认 stderr 噪音）
        logger.debug('%s - %s', self.address_string(), fmt % args)

    def do_GET(self):
        self._dispatch('GET')

    def do_POST(self):
        self._dispatch('POST')

    def do_PATCH(self):
        self._dispatch('PATCH')

    # 未支持的 method 也走 dispatch：排空请求体后返回 JSON 404——
    # 落到 http.server 内置 501 HTML 会残留未读 body，污染 keep-alive 下一请求
    def do_PUT(self):
        self._dispatch('PUT')

    def do_DELETE(self):
        self._dispatch('DELETE')

    # ---- 协议翻译 ----

    def _dispatch(self, method: str):
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            # 先排空请求体再路由/鉴权：任意失败路径（404/401/403…）都不污染
            # keep-alive 连接——残留 body 会被下个请求的请求行解析吃掉（实测
            # 表现为下个端点收到裸 501 HTML）
            body = self._read_body()
        except ApiError as e:
            # 请求体不可读（超限/非法 Content-Length/坏 JSON）：输入流状态不可信，
            # 关闭连接而非复用
            self._send_json(e.http_status, e.to_dict(), close=True)
            return
        try:
            sub = path[len('/v1'):] if path.startswith('/v1') else None
            if sub is None:
                raise ApiError(NOT_FOUND, f'未知路径（需 /v1 前缀）: {path}', detail={'path': path})
            sub = sub.rstrip('/') or '/'
            route = None
            for m, pattern, state_gate, handler in _ROUTES:
                if m != method:
                    continue
                match = pattern.fullmatch(sub)
                if match is not None:
                    route = (state_gate, handler, match)
                    break
            if route is None:
                raise ApiError(NOT_FOUND, f'端点不存在: {method} /v1{sub}',
                               detail={'path': path, 'method': method})
            state_gate, handler, match = route
            req = _Request(parse_qs(parsed.query, keep_blank_values=True), body, match, path)
            if sub != '/status':                # /v1/status 豁免鉴权（契约 §1.2）
                auth.check_auth(self.headers.get('Authorization'))
                if sub.startswith(_AUDIT_PREFIXES):
                    # 令牌名审计：动作类请求
                    # （act/cheat/task）记 info 日志——多令牌时代介入者可追溯；
                    # cfg 省略时展开为当前配置（与契约 §1.3 缺省语义一致）
                    logger.info(f'[API] {method} /v1{sub} token={auth.last_auth_name()} '
                                f'cfg={req.cfg() or _current_cfg()}')
            if state_gate:
                _check_state_gate(req)          # 状态门
            result = handler(req)
            if isinstance(result, _Raw):
                self._send_raw(result)
            else:
                status, payload = result if isinstance(result, tuple) else (200, result)
                self._send_json(status, payload)
        except ApiError as e:                   # 契约 §1.4：http_status + to_dict()
            self._send_json(e.http_status, e.to_dict())
        except Exception as e:                  # 未预期异常 → INTERNAL（堆栈进日志）
            logger.exception(f'/v1 处理异常: {self.path}')
            self._send_json(500, ApiError(INTERNAL, f'内部异常: {e!r}'[:300]).to_dict())

    def _read_body(self) -> dict:
        """读取并解析 POST JSON body；空体 = {}；非法 → 400 VALIDATION。
        无论后续鉴权/路由结果如何都先排空输入流（HTTP/1.1 keep-alive 安全）。"""
        try:
            length = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            raise ApiError(VALIDATION, 'Content-Length 非法',
                           detail={'header': 'Content-Length'})
        if length < 0 or length > _MAX_BODY:
            raise ApiError(VALIDATION, f'请求体过大（>{_MAX_BODY} 字节）',
                           detail={'limit': _MAX_BODY})
        raw = self.rfile.read(length) if length else b''
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, ValueError) as e:
            raise ApiError(VALIDATION, f'请求体非合法 JSON: {e!r}'[:160]) from e
        if not isinstance(data, dict):
            raise ApiError(VALIDATION, '请求体需为 JSON 对象',
                           detail={'type': type(data).__name__})
        return data

    def _send_json(self, status: int, payload, close: bool = False):
        body = json.dumps(_jsonify(payload), ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        if close:
            self.send_header('Connection', 'close')   # 输入流不可信时弃用 keep-alive
        self.end_headers()
        self.wfile.write(body)

    def _send_raw(self, raw: _Raw):
        self.send_response(200)
        self.send_header('Content-Type', raw.content_type)
        self.send_header('Content-Length', str(len(raw.data)))
        for k, v in raw.headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw.data)


# ==================== 生命周期（app.py 调用） ====================

_server = None            # ThreadingHTTPServer
_thread = None            # serve_forever daemon 线程
_idle_thread = None       # 空闲自动恢复看护 daemon 线程
_idle_stop = None         # 看护停止事件
_lifecycle_lock = threading.Lock()


def start_server(port=None, host='127.0.0.1') -> bool:
    """启动 /v1 服务（apiEnable 关 → 不启动返回 False；已在跑 → 幂等 True）。

    - 端口：显式参数 > cfgGUI.apiPort（--port CLI 已在启动期覆盖写入 cfgGUI）；
    - 启动前 ensure_api_config：首次开启生成 48 位 hex token 落盘；
    - 绑定 127.0.0.1（不对外网暴露）；daemon 线程 serve_forever，窗口最小化
      不影响（生命周期绑定应用进程）；
    - 绑定 task_service.submitted/finished → 事件流；拉起空闲自动恢复看护线程
      （apiIdleResumeMin，契约 §5.2）。"""
    global _server, _thread, _idle_thread, _idle_stop
    with _lifecycle_lock:
        if _server is not None:
            return True
        if not _api_enabled():
            logger.info('apiEnable=false，/v1 不启动')
            return False
        data = auth.ensure_api_config(port=port)
        bind_port = int(data['port'])
        srv = ThreadingHTTPServer((host, bind_port), ApiHandler)
        srv.daemon_threads = True
        _server = srv
        _thread = threading.Thread(target=srv.serve_forever,
                                   kwargs={'poll_interval': 0.5},
                                   name='MC.ApiServer', daemon=True)
        _thread.start()
        _idle_stop = threading.Event()
        _idle_thread = threading.Thread(target=_idle_watchdog_loop, args=(_idle_stop,),
                                        name='MC.ApiIdleWatchdog', daemon=True)
        _idle_thread.start()
    events.bind_task_service()
    logger.info(f'/v1 已启动: http://127.0.0.1:{bind_port}（token 见 config/api.json）')
    return True


def stop_server() -> bool:
    """停止 /v1 服务、空闲看护线程并解绑信号（幂等；graceful_quit 退出序列调用）。"""
    global _server, _thread, _idle_thread, _idle_stop
    with _lifecycle_lock:
        srv, _server = _server, None
        _thread = None
        stop_ev, _idle_stop = _idle_stop, None
        watchdog, _idle_thread = _idle_thread, None
    if srv is None:
        return False
    if stop_ev is not None:
        stop_ev.set()
    if watchdog is not None and watchdog.is_alive():
        watchdog.join(timeout=2)
    events.unbind_task_service()
    try:
        srv.shutdown()          # 退出 serve_forever 循环（须与调用线程不同线程）
        srv.server_close()
    except Exception as e:
        logger.warning(f'/v1 停止异常（忽略）: {e!r}')
    logger.info('/v1 已停止')
    return True


def is_running() -> bool:
    """服务是否在运行（就绪探测辅助）"""
    return _server is not None
