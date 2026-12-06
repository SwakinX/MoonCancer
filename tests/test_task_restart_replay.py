# coding:utf-8
"""task_restart 忠实重放单测（契约《api-contract.md》§3.18）。

覆盖：
- stored（ctx.last_api_task，task_start 受理登记）匹配 → 全参重放：count/
  quest_pos/auto_start/config_override（蛇形→属性名换名）全透传 _submit_task、
  临时覆盖登记 task.started 一次性载荷；
- 无 stored（UI 启动的任务）/ stored 任务类型与 last_task 不符 → 裸重放；
- 运行中 409 / 无 last_task 404 / 提交失败 409·500 保持；
- last_api_task 记录时机：task_start 受理后写入（异步与 wait=True 两路）、
  提交失败/校验失败不写。

全部离线可跑：_submit_task 打桩记录、scripts.task.service 经 sys.modules 桩
（wait=True 终态等待）。约定：sys.path 指向 MoonCancer 包目录。
"""
import pathlib
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

from api import confirm, ctxbind, events, tools  # noqa: E402
from api.errors import (INTERNAL, NOT_FOUND,  # noqa: E402
                        TASK_RUNNING, VALIDATION, ApiError)


def _events_of(bus, type_):
    return [e for e in bus.query(0)[0] if e['type'] == type_]


def _run(fn, *args):
    """线程内执行并回传结果/异常（阻塞门的测试驱动）"""
    out = {}

    def worker():
        try:
            out['value'] = fn(*args)
        except BaseException as e:
            out['error'] = e

    th = threading.Thread(target=worker, daemon=True)
    th.start()
    return th, out


def _make_ctx(apple_kind=3, running=False, last_task='battle', stored=None):
    """_tool_task_restart 的 ctx 替身：task_manager.last_task + last_api_task 注入"""
    ctx = types.SimpleNamespace(
        name='默认',
        cfg=types.SimpleNamespace(APPLEKIND=apple_kind),
        is_running=running,
        task_manager=types.SimpleNamespace(
            last_task=(types.SimpleNamespace(
                task_type=types.SimpleNamespace(value=last_task)) if last_task else None)))
    if stored is not None:
        ctx.last_api_task = stored
    return ctx


class TestTaskRestartReplay(unittest.TestCase):
    """task_restart 全参重放 / 裸重放 / 门口径 / 错误码保持"""

    def setUp(self):
        self.bus = events.EventBus()
        bus_p = patch.object(events, '_bus', self.bus)
        bus_p.start()
        self.addCleanup(bus_p.stop)
        self.submits = []
        submit_p = patch.object(
            confirm, '_submit_task',
            lambda cfg, task, auto_start, count=None, quest_pos=None, config_override=None:
            self.submits.append({'cfg': cfg, 'task': task, 'auto_start': auto_start,
                                 'count': count, 'quest_pos': quest_pos,
                                 'config_override': config_override}) or True)
        submit_p.start()
        self.addCleanup(submit_p.stop)

    # ---- stored 匹配 → 全参重放 ----

    def test_stored_match_full_replay(self):
        ctx = _make_ctx(stored={'task': 'battle', 'count': 7, 'quest_pos': 2,
                                'auto_start': False,
                                'override_snake': {'battle_count': 9, 'fuse_frames': 90}})
        out = tools._tool_task_restart(ctx)
        self.assertEqual(out, {'restarted': True, 'task': 'battle', 'replayed': True})
        self.assertEqual(self.submits, [{'cfg': '默认', 'task': 'battle', 'auto_start': False,
                                         'count': 7, 'quest_pos': 2,
                                         'config_override': {'battleCount': 9, 'fuseFrames': 90}}])

    def test_stored_pending_override_registered(self):
        # 临时覆盖随重放登记 task.started 一次性载荷（task_start 同款）
        ctx = _make_ctx(stored={'task': 'battle', 'count': None, 'quest_pos': None,
                                'auto_start': True,
                                'override_snake': {'use_teapot': True}})
        tools._tool_task_restart(ctx)
        self.assertEqual(self.bus._pending_override.get('默认'), {'use_teapot': True})

    def test_stored_pending_override_cleaned_on_submit_failure(self):
        ctx = _make_ctx(stored={'task': 'battle', 'count': None, 'quest_pos': None,
                                'auto_start': True,
                                'override_snake': {'use_teapot': True}})
        with patch.object(confirm, '_submit_task', lambda *a, **k: False):
            with self.assertRaises(ApiError) as cm:
                tools._tool_task_restart(ctx)
        self.assertEqual(cm.exception.code, INTERNAL)
        self.assertIsNone(self.bus._pending_override.get('默认'))       # 残留已清理

    # ---- 无 stored / 类型不符 → 裸重放 ----

    def test_no_stored_bare_replay(self):
        ctx = _make_ctx()                       # 无 last_api_task 属性（UI 启动的任务）
        out = tools._tool_task_restart(ctx)
        self.assertEqual(out, {'restarted': True, 'task': 'battle', 'replayed': False})
        self.assertEqual(self.submits, [{'cfg': '默认', 'task': 'battle', 'auto_start': True,
                                         'count': None, 'quest_pos': None,
                                         'config_override': None}])

    def test_stored_type_mismatch_bare_replay(self):
        # stored 是别的任务类型（上次 task_start 之后 UI 又跑了别的任务）→ 裸重放；
        # stored 的彩苹果覆盖不生效（裸重放按 cfg 口径走门）——无门事件
        ctx = _make_ctx(last_task='free',
                        stored={'task': 'daily', 'count': 5, 'quest_pos': 1,
                                'auto_start': False,
                                'override_snake': {'eat_apple': '彩苹果'}})
        out = tools._tool_task_restart(ctx)
        self.assertEqual(out['task'], 'free')
        self.assertEqual(out['replayed'], False)
        self.assertEqual(self.submits[0]['task'], 'free')
        self.assertEqual(self.submits[0]['count'], None)                # 不带 stored 参数

    def test_main_restart_no_gate_after_rev14(self):
        # UI 启动的 main 重启直接受理（API 路径无确认门）
        ctx = _make_ctx(last_task='main')
        out = tools._tool_task_restart(ctx)
        self.assertEqual(out['restarted'], True)
        self.assertEqual(self.submits[0]['task'], 'main')
        self.assertEqual(self.bus.query(0)[0], [])            # 无确认事件

    # ---- 错误码保持 ----

    def test_running_409(self):
        ctx = _make_ctx(running=True)
        with self.assertRaises(ApiError) as cm:
            tools._tool_task_restart(ctx)
        self.assertEqual((cm.exception.code, cm.exception.http_status), (TASK_RUNNING, 409))
        self.assertEqual(self.submits, [])

    def test_no_last_task_404(self):
        ctx = _make_ctx(last_task=None)
        with self.assertRaises(ApiError) as cm:
            tools._tool_task_restart(ctx)
        self.assertEqual(cm.exception.code, NOT_FOUND)

    def test_submit_rejected_running_409(self):
        ctx = _make_ctx()                      # 提交窗口内被并发启动（submit 后才运行）
        def flip_and_fail(*a, **k):
            ctx.is_running = True
            return False
        with patch.object(confirm, '_submit_task', flip_and_fail):
            with self.assertRaises(ApiError) as cm:
                tools._tool_task_restart(ctx)
        self.assertEqual(cm.exception.code, TASK_RUNNING)

    def test_submit_rejected_internal(self):
        ctx = _make_ctx()
        with patch.object(confirm, '_submit_task', lambda *a, **k: False):
            with self.assertRaises(ApiError) as cm:
                tools._tool_task_restart(ctx)
        self.assertEqual(cm.exception.code, INTERNAL)


# ==================== last_api_task 记录时机（task_start 受理后写入） ====================

class TestLastApiTaskRecording(unittest.TestCase):
    """confirm.task_start 受理成功写 ctx.last_api_task；拒绝/失败不写"""

    def setUp(self):
        self.bus = events.EventBus()
        bus_p = patch.object(events, '_bus', self.bus)
        bus_p.start()
        self.addCleanup(bus_p.stop)
        self.submits = []
        submit_p = patch.object(
            confirm, '_submit_task',
            lambda cfg, task, auto_start, count=None, quest_pos=None, config_override=None:
            self.submits.append((cfg, task, auto_start, count, quest_pos,
                                 config_override)) or True)
        submit_p.start()
        self.addCleanup(submit_p.stop)

    def _ctx(self):
        ctx = types.SimpleNamespace(name='默认', is_running=False)
        p = patch.object(ctxbind, 'resolve_ctx', lambda cfg=None: ctx)
        p.start()
        self.addCleanup(p.stop)
        return ctx

    def test_task_start_records_full_params(self):
        ctx = self._ctx()
        confirm.task_start(cfg='默认', task='battle', count=5, quest_pos=2,
                           auto_start=False, wait=False,
                           config_override={'eat_apple': '金苹果', 'fuse_frames': 90})
        self.assertEqual(ctx.last_api_task,
                         {'task': 'battle', 'count': 5, 'quest_pos': 2,
                          'auto_start': False,
                          'override_snake': {'eat_apple': '金苹果', 'fuse_frames': 90}})

    def test_task_start_records_minimal_params(self):
        ctx = self._ctx()
        confirm.task_start(cfg='默认', task='battle', wait=False)   # 显式异步：验受理登记
        self.assertEqual(ctx.last_api_task,
                         {'task': 'battle', 'count': None, 'quest_pos': None,
                          'auto_start': True, 'override_snake': None})

    def test_task_start_wait_true_records_before_wait(self):
        # wait=true 终态路径同样在受理后登记（先写后等 finished）。
        # 终态读取/快照打桩保持离线纯（waiter 机制本身已有专项覆盖）
        ctx = self._ctx()
        slots = []
        fake_finished = types.SimpleNamespace(
            connect=lambda slot: slots.append(slot),
            disconnect=lambda slot: slots.remove(slot))
        fake_svc = types.SimpleNamespace(finished=fake_finished)
        with patch.dict(sys.modules, {'scripts.task.service':
                                      types.SimpleNamespace(task_service=fake_svc)}), \
                patch.object(confirm, '_read_last_stop', lambda cfg: None), \
                patch.object(confirm, '_battle_state_safe', lambda cfg: None):
            th, out = _run(confirm.task_start, '默认', 'battle', True, None, None, True)
            deadline = time.time() + 3
            while not slots and time.time() < deadline:
                time.sleep(0.02)                    # 等 waiter 连上 finished
            self.assertTrue(slots)
            for slot in list(slots):                # 任务线程发射 finished（Event.set 线程安全）
                slot('默认', 'ok', 1)
            th.join(timeout=3)
        self.assertIsNone(out.get('error'), out.get('error'))
        self.assertEqual(out.get('value', {}).get('waited'), True)
        self.assertEqual(ctx.last_api_task['task'], 'battle')

    def test_task_start_submit_rejected_does_not_record(self):
        ctx = self._ctx()
        with patch.object(confirm, '_submit_task', lambda *a, **k: False):
            with self.assertRaises(ApiError) as cm:
                confirm.task_start(cfg='默认', task='battle')
        self.assertEqual(cm.exception.code, INTERNAL)
        self.assertFalse(hasattr(ctx, 'last_api_task'))     # 提交失败不写

    def test_task_start_validation_error_does_not_record(self):
        ctx = self._ctx()
        with self.assertRaises(ApiError) as cm:
            confirm.task_start(cfg='默认', task='battle', count=0)
        self.assertEqual(cm.exception.code, VALIDATION)
        self.assertFalse(hasattr(ctx, 'last_api_task'))


if __name__ == '__main__':
    unittest.main()
