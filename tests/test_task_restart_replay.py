"""任务重放与本轮参数记录。"""
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

from api import confirm, ctxbind, events, tools  # noqa: E402
from api.errors import (INTERNAL, NOT_FOUND,  # noqa: E402
                        TASK_RUNNING, VALIDATION, ApiError)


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
        def submit(ctx, task, auto_start, quest_pos=None, config_override=None):
            self.submits.append(dict(cfg=ctx.name, task=task, auto_start=auto_start,
                                     quest_pos=quest_pos, config_override=config_override))
            return True
        self.enterContext(patch.object(confirm, '_submit_task', submit))

    def test_stored_match_full_replay(self):
        ctx = _make_ctx(stored={'task': 'battle', 'quest_pos': 2,
                                'auto_start': False,
                                'override_snake': {'battle_count': 9, 'fuse_frames': 90}})
        out = tools._tool_task_restart(ctx)
        self.assertEqual(out, (ctx, True))
        self.assertEqual(self.submits, [{'cfg': '默认', 'task': 'battle', 'auto_start': False,
                                         'quest_pos': 2,
                                         'config_override': {'battle_count': 9, 'fuse_frames': 90}}])

    def test_stored_pending_override_cleaned_on_submit_failure(self):
        ctx = _make_ctx(stored={'task': 'battle', 'quest_pos': None,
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
        self.assertEqual(out, (ctx, True))
        self.assertEqual(self.submits, [{'cfg': '默认', 'task': 'battle', 'auto_start': True,
                                         'quest_pos': None,
                                         'config_override': None}])

    def test_stored_type_mismatch_bare_replay(self):
        # stored 是别的任务类型（上次 task_start 之后 UI 又跑了别的任务）→ 裸重放；
        # stored 的彩苹果覆盖不生效（裸重放按 cfg 口径走门）——无门事件
        ctx = _make_ctx(last_task='free',
                        stored={'task': 'daily', 'quest_pos': 1,
                                'auto_start': False,
                                'override_snake': {'eat_apple': '彩苹果'}})
        out = tools._tool_task_restart(ctx)
        self.assertEqual(out, (ctx, True))
        self.assertEqual(self.submits[0]['task'], 'free')
        self.assertEqual(self.submits[0]['config_override'], None)                # 不带 stored 参数

    def test_main_restart_no_gate_after_rev14(self):
        # UI 启动的 main 重启直接受理（API 路径无确认门）
        ctx = _make_ctx(last_task='main')
        out = tools._tool_task_restart(ctx)
        self.assertEqual(out, (ctx, True))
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
        self.enterContext(patch.dict(sys.modules, {
            'scripts.notify': types.SimpleNamespace(ui_call=lambda fn, timeout: fn()),
            'scripts.task.service': types.SimpleNamespace(TaskRequest=types.SimpleNamespace,
                                                         task_service=types.SimpleNamespace(submit=lambda req: True)),
        }))

    def _ctx(self):
        ctx = types.SimpleNamespace(name='默认', is_running=False, run=True)
        p = patch.object(ctxbind, 'resolve_ctx', lambda cfg=None: ctx)
        p.start()
        self.addCleanup(p.stop)
        return ctx

    def test_task_start_records_full_params(self):
        ctx = self._ctx()
        confirm.task_start(cfg='默认', task='battle', quest_pos=2,
                           auto_start=False,
                           config_override={'eat_apple': '金苹果', 'fuse_frames': 90})
        self.assertEqual(ctx.last_api_task,
                         {'task': 'battle', 'quest_pos': 2,
                          'auto_start': False,
                          'override_snake': {'eat_apple': '金苹果', 'fuse_frames': 90}})

    def test_task_start_records_minimal_params(self):
        ctx = self._ctx()
        confirm.task_start(cfg='默认', task='battle')   # 显式异步：验受理登记
        self.assertEqual(ctx.last_api_task,
                         {'task': 'battle', 'quest_pos': None,
                          'auto_start': True, 'override_snake': None})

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
            confirm.task_start(cfg='默认', task='battle', config_override={'battle_count': 0})
        self.assertEqual(cm.exception.code, VALIDATION)
        self.assertFalse(hasattr(ctx, 'last_api_task'))


if __name__ == '__main__':
    unittest.main()
