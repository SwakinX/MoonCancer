# coding:utf-8
"""api.confirm 单测 + 介入原语离线单测（契约《api-contract.md》§3.16、§3.19/§5）。

覆盖：task_start 提交（skip_confirm=True，无确认门）；task/pause|resume 幂等
与事件（api reason）、状态门三态（运行中 409 / 暂停放行 / 未运行放行 /
observe 不受门限）、空闲自动恢复（_idle_due 纯函数 + _idle_resume_tick，
阈值/时钟可注入）。

不依赖 Qt/设备：schedule 以调用记录假对象注入，scripts.task.context/
scripts.notify/scripts.task.service 经 sys.modules 桩或注入点替换（真实模块
连带 common.logger 的 logs 目录副作用，保持测试零磁盘污染）。

约定：sys.path 指向 MoonCancer 包目录（与本目录既有测试一致）。
"""
import pathlib
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

from api import confirm, ctxbind, events, registry, server  # noqa: E402

# setUp 会把 confirm._submit_task 替换为记录器；此处保存原函数供桩注入测试还原
_REAL_SUBMIT = confirm._submit_task
from api.errors import (INTERNAL, NOT_FOUND,  # noqa: E402
                        TASK_RUNNING, VALIDATION, ApiError)


# ==================== 假对象 ====================

def _capture_bus():
    """替换 events 单例为独立总线（task.paused/resumed、confirm.* 事件捕获用）"""
    bus = events.EventBus()
    patcher = patch.object(events, '_bus', bus)
    patcher.start()
    return bus, patcher


def _events_of(bus, type_):
    return [e for e in bus.query(0)[0] if e['type'] == type_]


# ==================== 介入原语（契约 §3.19 / §5） ====================

class FakeStateSchedule:
    """schedule 替身：记录 setPause 调用（验证暂停/恢复语义）"""

    def __init__(self, paused=False):
        self.paused = paused
        self.calls = []

    def isPaused(self):
        return self.paused

    def setPause(self, pause):
        self.calls.append(pause)
        self.paused = pause


class IdleCtx:
    """_task_pause/_task_resume/_idle_resume_tick 的最小 ctx 替身
    （api_paused_at 标记 + schedule + is_running）"""

    def __init__(self, name='默认', running=True, paused=False, api_paused_at=None):
        self.name = name
        self.schedule = FakeStateSchedule(paused)
        self.api_paused_at = api_paused_at
        self._running = running

    @property
    def is_running(self):
        return self._running


class TestIntervene(unittest.TestCase):
    """task/pause|resume / 状态门 / 空闲自动恢复（全部离线，seam 打桩）"""

    def setUp(self):
        self.bus, bus_p = _capture_bus()
        self.addCleanup(bus_p.stop)

    def _patch_env(self, ctxs, names=('默认',), current='默认', last_request=None):
        """server 侧接缝打桩：ctx 表（含看护扫描）/ 配置清单 / 当前配置 / 最近请求时刻"""
        table = {c.name: c for c in ctxs}
        for target, attr, value in (
                (server, '_get_context', lambda name: table.get(name)),
                (server, '_all_contexts', lambda: list(ctxs)),
                (server, '_config_names', lambda: list(names)),
                (server, '_current_cfg', lambda: current),
                (registry, 'last_request_at',
                 (last_request or {}).get if last_request else (lambda cfg: None))):
            p = patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)

    # ---- task/pause（契约 §3.19） ----

    def test_pause_running_sets_pause_and_event(self):
        ctx = IdleCtx(running=True)
        self._patch_env([ctx])
        out = server._task_pause('默认')
        self.assertEqual(out, {'paused': True, 'already': False})
        self.assertEqual(ctx.schedule.calls, [True])          # 暂停即静默
        self.assertIsNotNone(ctx.api_paused_at)               # 自动恢复凭据标记
        self.assertLessEqual(ctx.api_paused_at, time.time())
        ev = _events_of(self.bus, 'task.paused')[0]
        self.assertEqual((ev['cfg'], ev['data']), ('默认', {'reason': 'api'}))

    def test_pause_already_paused_idempotent(self):
        ctx = IdleCtx(running=True, paused=True)
        self._patch_env([ctx])
        out = server._task_pause('默认')
        self.assertEqual(out, {'paused': True, 'already': True})
        self.assertEqual(ctx.schedule.calls, [])              # 不重复置位
        self.assertIsNone(ctx.api_paused_at)                  # 用户手动暂停不归 API 管
        self.assertEqual(self.bus.query(0)[0], [])            # 幂等路径不发事件

    def test_pause_not_running_idempotent(self):
        ctx = IdleCtx(running=False)
        self._patch_env([ctx])
        out = server._task_pause('默认')
        self.assertEqual(out, {'paused': True, 'already': True})
        self.assertEqual(ctx.schedule.calls, [])              # 未运行不触 schedule
        self.assertEqual(self.bus.query(0)[0], [])

    def test_pause_unknown_cfg_404(self):
        self._patch_env([], names=('默认',))
        with self.assertRaises(ApiError) as cm:
            server._task_pause('ghost')
        self.assertEqual((cm.exception.code, cm.exception.http_status), (NOT_FOUND, 404))

    # ---- task/resume（契约 §3.19） ----

    def test_resume_roundtrip_after_pause(self):
        ctx = IdleCtx(running=True)
        self._patch_env([ctx])
        server._task_pause('默认')
        out = server._task_resume('默认')
        self.assertEqual(out, {'resumed': True, 'already': False})
        self.assertEqual(ctx.schedule.calls, [True, False])   # 恢复运行
        self.assertIsNone(ctx.api_paused_at)                  # 标记已清
        ev = _events_of(self.bus, 'task.resumed')[0]
        self.assertEqual((ev['cfg'], ev['data']), ('默认', {'reason': 'api'}))

    def test_resume_idempotent_and_stale_marker(self):
        ctx = IdleCtx(running=True, paused=False, api_paused_at=123.0)   # 用户已手动恢复的残留
        self._patch_env([ctx])
        out = server._task_resume('默认')
        self.assertEqual(out, {'resumed': True, 'already': True})
        self.assertIsNone(ctx.api_paused_at)                  # 残留标记静默清除
        self.assertEqual(self.bus.query(0)[0], [])            # 不发事件
        self.assertEqual(ctx.schedule.calls, [])              # 未暂停不触 schedule

    # ---- 状态门（契约 §5.3，原租约门的替代） ----

    def _gate_req(self, cfg='默认'):
        return server._Request({}, {'cfg': cfg}, None, '/v1/act/tap')

    def test_state_gate_running_rejected_409(self):
        ctx = IdleCtx(running=True, paused=False)
        self._patch_env([ctx])
        with self.assertRaises(ApiError) as cm:
            server._check_state_gate(self._gate_req())
        self.assertEqual((cm.exception.code, cm.exception.http_status),
                         (TASK_RUNNING, 409))
        self.assertEqual(cm.exception.detail, {'cfg': '默认'})
        self.assertIn('task/pause', cm.exception.message)     # 提示介入路径

    def test_state_gate_paused_and_not_running_allow(self):
        paused = IdleCtx('A', running=True, paused=True)
        stopped = IdleCtx('B', running=False)
        self._patch_env([paused, stopped])
        server._check_state_gate(server._Request({}, {'cfg': 'A'}, None, ''))   # 已暂停放行
        server._check_state_gate(server._Request({}, {'cfg': 'B'}, None, ''))   # 未运行放行
        self._patch_env([])                                   # ctx 不存在（从未运行）放行
        server._check_state_gate(self._gate_req())

    def test_state_gate_unknown_cfg_defers_to_tool_layer(self):
        self._patch_env([], names=('默认',))
        server._check_state_gate(server._Request({}, {'cfg': 'ghost'}, None, ''))   # 不拦（404 归 resolve_ctx）

    def test_state_gate_default_cfg_resolves_current(self):
        ctx = IdleCtx(running=True, paused=False)
        self._patch_env([ctx])                                # req 无 cfg → _current_cfg
        with self.assertRaises(ApiError) as cm:
            server._check_state_gate(server._Request({}, {}, None, ''))
        self.assertEqual(cm.exception.detail, {'cfg': '默认'})

    # ---- 空闲自动恢复（契约 §5.2） ----

    def test_idle_due_pure_function(self):
        now = 1000.0
        self.assertFalse(server._idle_due(now, now - 5, None, 0))       # 0=关闭
        self.assertFalse(server._idle_due(now, now - 5, None, 10))      # 未超阈值
        self.assertFalse(server._idle_due(now, now - 601, now - 10, 10))   # 窗口内有请求
        self.assertTrue(server._idle_due(now, now - 601, now - 601, 10))   # 请求同批超窗
        self.assertTrue(server._idle_due(now, now - 601, None, 10))     # 从无请求记录

    def _patch_threshold(self, minutes):
        p = patch.object(server, '_idle_resume_min', lambda: minutes)
        p.start()
        self.addCleanup(p.stop)

    def test_idle_resume_tick_restores_and_emits_idle(self):
        ctx = IdleCtx(running=True, paused=True, api_paused_at=time.time() - 700)
        self._patch_env([ctx], last_request={'默认': time.time() - 700})
        self._patch_threshold(10)
        with self.assertLogs('MC.api.server', level='WARNING') as cm:
            resumed = server._idle_resume_tick()
        self.assertEqual(resumed, ['默认'])
        self.assertEqual(ctx.schedule.calls, [False])         # 自动恢复
        self.assertIsNone(ctx.api_paused_at)
        ev = _events_of(self.bus, 'task.resumed')[0]
        self.assertEqual((ev['cfg'], ev['data']), ('默认', {'reason': 'idle'}))
        self.assertTrue(any('空闲自动恢复' in m for m in cm.output))

    def test_idle_resume_tick_threshold_zero_disabled(self):
        ctx = IdleCtx(running=True, paused=True, api_paused_at=time.time() - 9999)
        self._patch_env([ctx])
        self._patch_threshold(0)
        self.assertEqual(server._idle_resume_tick(), [])      # 0=关闭不恢复
        self.assertTrue(ctx.schedule.paused)                  # 暂停保持
        self.assertIsNotNone(ctx.api_paused_at)
        self.assertEqual(self.bus.query(0)[0], [])

    def test_idle_resume_tick_recent_request_blocks(self):
        ctx = IdleCtx(running=True, paused=True, api_paused_at=time.time() - 700)
        self._patch_env([ctx], last_request={'默认': time.time() - 60})   # 阈值窗口内有请求
        self._patch_threshold(10)
        self.assertEqual(server._idle_resume_tick(), [])
        self.assertTrue(ctx.schedule.paused)

    def test_idle_resume_tick_clears_stale_markers_silently(self):
        # 用户已手动恢复（未暂停）/ 任务已结束：清残留标记、不发事件、不触 schedule
        manual = IdleCtx('A', running=True, paused=False, api_paused_at=time.time() - 700)
        ended = IdleCtx('B', running=False, api_paused_at=time.time() - 700)
        self._patch_env([manual, ended])
        self._patch_threshold(10)
        self.assertEqual(server._idle_resume_tick(), [])
        self.assertIsNone(manual.api_paused_at)
        self.assertIsNone(ended.api_paused_at)
        self.assertEqual(manual.schedule.calls, [])
        self.assertEqual(self.bus.query(0)[0], [])


# ==================== task/start 提交流程（契约 §3.16） ====================

class TestTaskStart(unittest.TestCase):
    def setUp(self):
        self.bus, bus_p = _capture_bus()
        self.addCleanup(bus_p.stop)
        self.submitted = []
        self._submit_p = patch.object(confirm, '_submit_task',
                                      lambda cfg, task, auto_start, count=None, quest_pos=None,
                                      config_override=None:
                                      self.submitted.append((cfg, task, auto_start)) or True)
        self._submit_p.start()
        self.addCleanup(self._submit_p.stop)

    def _patch_ctx(self, running=False):
        ctx = types.SimpleNamespace(name='默认', is_running=running)
        # task_start 在调用期 `from .ctxbind import resolve_ctx` → 打在 ctxbind 模块上
        p1 = patch.object(ctxbind, 'resolve_ctx', lambda cfg=None: ctx)
        p1.start()
        self.addCleanup(p1.stop)
        return ctx

    def test_start_plain_no_gate(self):
        self._patch_ctx()
        out = confirm.task_start(cfg='默认', task='battle', wait=False)   # 显式异步：验受理
        self.assertEqual(out, {'accepted': True})
        self.assertEqual(self.submitted, [('默认', 'battle', True)])
        self.assertEqual(self.bus.query(0)[0], [])            # 无确认事件

    def test_start_main_no_gate(self):
        # API 路径无确认门（策略判断由调用方/插件侧负责）
        self._patch_ctx()
        out = confirm.task_start(cfg='默认', task='main', wait=False)
        self.assertEqual(out, {'accepted': True})
        self.assertEqual(self.bus.query(0)[0], [])            # 无确认事件
        self.assertEqual(self.submitted, [('默认', 'main', True)])

    def test_start_validation(self):
        self._patch_ctx()
        with self.assertRaises(ApiError) as cm:
            confirm.task_start(cfg='默认', task='nope')
        self.assertEqual(cm.exception.code, VALIDATION)
        with self.assertRaises(ApiError) as cm:
            confirm.task_start(cfg='默认', task=None)
        self.assertEqual(cm.exception.code, VALIDATION)
        self.assertEqual(self.submitted, [])

    def test_start_count_quest_pos_validation(self):
        # count 1~200 / quest_pos 0~2（契约 §3.16 覆盖参数域）
        self._patch_ctx()
        for bad in ({'count': 0}, {'count': 201}, {'count': 'x'},
                    {'quest_pos': 3}, {'quest_pos': -1}):
            with self.assertRaises(ApiError) as cm:
                confirm.task_start(cfg='默认', task='battle', **bad)
            self.assertEqual(cm.exception.code, VALIDATION)
        self.assertEqual(self.submitted, [])
        # 合法值受理
        confirm.task_start(cfg='默认', task='battle', count=5, quest_pos=2, wait=False)
        self.assertEqual(self.submitted, [('默认', 'battle', True)])

    def test_start_task_running_conflict(self):
        self._patch_ctx(running=True)
        with patch.object(confirm, '_submit_task', lambda *a, **k: False):
            with self.assertRaises(ApiError) as cm:
                confirm.task_start(cfg='默认', task='battle')
            self.assertEqual((cm.exception.code, cm.exception.http_status),
                             (TASK_RUNNING, 409))

    def test_start_submit_rejected_internal(self):
        self._patch_ctx(running=False)
        with patch.object(confirm, '_submit_task', lambda *a, **k: False):
            with self.assertRaises(ApiError) as cm:
                confirm.task_start(cfg='默认', task='battle')
            self.assertEqual(cm.exception.code, INTERNAL)

    def test_submit_task_builds_skip_confirm_request(self):
        # _submit_task 经 sys.modules 桩验证 TaskRequest(skip_confirm=True) 构造
        captured = {}

        class FakeRequest:
            def __init__(self, **kwargs):
                captured.update(kwargs)

        fake_svc = types.SimpleNamespace(submit=lambda req: True)
        with patch.dict(sys.modules, {
            'scripts.notify': types.SimpleNamespace(ui_call=lambda fn, timeout=None: fn()),
            'scripts.task.service': types.SimpleNamespace(
                TaskRequest=FakeRequest, task_service=fake_svc),
        }), patch.object(confirm, '_submit_task', _REAL_SUBMIT):   # 还原真实实现
            ok = confirm._submit_task('默认', 'battle', True, 5, 2)
        self.assertTrue(ok)
        self.assertEqual(captured, {'task': 'battle', 'config_name': '默认',
                                    'auto_start': True, 'skip_confirm': True,
                                    'count': 5, 'quest_pos': 2, 'config_override': None,
                                    'source': 'api'})   # 标记 API 发起（无人在场）


if __name__ == '__main__':
    unittest.main()
