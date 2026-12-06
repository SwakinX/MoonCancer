# coding:utf-8
"""弹窗无人应答与 stop 如实返回的 API 层行为（全部离线可跑）。

覆盖 API 侧的四块：

- task/stop 如实返回：缺省等待任务线程退出，exited=true/false 如实报告；
  wait=false 即发即回；参数严格校验；
- 进程歧义（CE_AMBIGUOUS）的终态携带候选：task/start wait=true 终态响应与
  task.finished 事件同源同形状；cheat 工具的错误 detail 附候选与处置提示；
- 预登记代答：device/connect {pid} 对已弹出的选择窗生效，响应 dialog_answered，
  且"先登记后代答"（顺序反了任务线程会读到空值误判取消）；
- API 调用线程标记（ctxbind.bind ↔ context.in_api_thread）。

scripts 层的选择流程见 test_preconfirm_pid.py；约定：sys.path 指向 MoonCancer 包目录。
"""
import importlib
import logging
import pathlib
import sys
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

from api import cheat as api_cheat  # noqa: E402
from api import confirm, ctxbind, events, tools  # noqa: E402
from api.errors import DEVICE_NOT_READY, VALIDATION, ApiError  # noqa: E402
from scripts.task.cancellation import StopKind  # noqa: E402  轻量（仅 stdlib）
from scripts.task.schedule import ScriptStop  # noqa: E402

CANDS = [{'pid': 101, 'name': 'MuMuVMMHeadless.exe', 'start': '19:55:55',
          'owner': None, 'last_used': None, 'enabled': True},
         {'pid': 102, 'name': 'MuMuVMMHeadless.exe', 'start': '21:50:05',
          'owner': None, 'last_used': None, 'enabled': True}]


def _stub_ctx_module(get_context):
    """scripts.task.context 桩（真模块有 common.logger 导入副作用，轻量测试不触发）"""
    return patch.dict(sys.modules, {'scripts.task.context': types.SimpleNamespace(
        get_context=get_context, all_contexts=lambda: [])})


# ==================== task/stop 如实返回 ====================

class TestTaskStopHonest(unittest.TestCase):
    """POST /task/stop：缺省等待线程退出并如实返回 exited"""

    class _Ctx:
        def __init__(self, thread=None, exits_on_stop=True, exit_delay=0.0):
            self.name = '默认'
            self._thread = thread
            self.stops = []
            self._release = threading.Event()       # 置位 = 任务线程到达检查点退出
            self.exits_on_stop = exits_on_stop
            self.exit_delay = exit_delay

        def stop(self, msg, kind=None):
            self.stops.append((msg, kind))
            if self.exits_on_stop:
                # 模拟收尾耗时：退出不是瞬时的（设备操作/最后一次检查点）
                threading.Timer(self.exit_delay, self._release.set).start()

        @property
        def is_running(self):
            return self._thread is not None and self._thread.is_alive()

    def test_no_task_exited_true(self):
        ctx = self._Ctx()
        self.assertEqual(tools._tool_task_stop(ctx), {'stopped': True, 'exited': True})
        self.assertEqual(ctx.stops, [('user requested', StopKind.USER_STOP)])

    def test_waits_for_thread_exit(self):
        ctx = self._Ctx(exits_on_stop=True, exit_delay=0.15)
        th = threading.Thread(target=ctx._release.wait, daemon=True)
        th.start()
        ctx._thread = th
        t0 = time.monotonic()
        out = tools._tool_task_stop(ctx, reason='agent cancel')
        self.assertGreaterEqual(time.monotonic() - t0, 0.1)   # 等到线程真退出才返回
        self.assertEqual(out, {'stopped': True, 'exited': True})
        self.assertEqual(ctx.stops, [('agent cancel', StopKind.USER_STOP)])

    def test_stuck_thread_reported_not_exited(self):
        # 对照：线程卡在不经检查点的等待里 → 如实报 exited=false
        block = threading.Event()
        th = threading.Thread(target=block.wait, daemon=True)
        th.start()
        self.addCleanup(block.set)
        ctx = self._Ctx(thread=th, exits_on_stop=False)
        t0 = time.monotonic()
        out = tools._tool_task_stop(ctx, timeout=0.3)
        self.assertEqual(out, {'stopped': True, 'exited': False})
        self.assertLess(time.monotonic() - t0, 3)                  # 按 timeout 返回，不无限等
        self.assertTrue(th.is_alive())

    def test_wait_false_fire_and_forget(self):
        ctx = self._Ctx()
        self.assertEqual(tools._tool_task_stop(ctx, wait=False), {'stopped': True})
        self.assertNotIn('exited', tools._tool_task_stop(ctx, wait=False))

    def test_validation_400(self):
        ctx = self._Ctx()
        for kw in ({'wait': 'yes'}, {'wait': 1}, {'timeout': -1}, {'timeout': 121},
                   {'timeout': 'x'}, {'timeout': True}):
            with self.assertRaises(ApiError) as cm:
                tools._tool_task_stop(ctx, **kw)
            self.assertEqual(cm.exception.code, VALIDATION, kw)
        self.assertEqual(ctx.stops, [])                             # 校验失败不置令牌


# ==================== 进程歧义的终态候选与错误映射 ====================

class TestCeAmbiguousSurfaces(unittest.TestCase):
    def _ctx(self, rec=None):
        return types.SimpleNamespace(name='默认', last_attach_ambiguous=rec)

    def test_cheat_engine_error_carries_candidates(self):
        # API 调用线程直接调 cheat 遇歧义：409 + 候选清单 + 处置提示（原地重试即可）
        class _Dev:
            @property
            def ce(self):
                raise ScriptStop('多个空闲模拟器进程', kind=StopKind.CE_AMBIGUOUS)
        ctx = self._ctx({'candidates': CANDS, 'reason': 'r'})
        with patch.object(api_cheat, '_device', lambda c: _Dev()):
            with self.assertRaises(ApiError) as cm:
                api_cheat._engine(ctx)
        err = cm.exception
        self.assertEqual((err.code, err.http_status), (DEVICE_NOT_READY, 409))
        self.assertEqual(err.detail['candidates'], CANDS)
        self.assertIn('/device/connect', err.detail['hint'])

    def test_cheat_engine_other_stop_plain_detail(self):
        class _Dev:
            @property
            def ce(self):
                raise ScriptStop('没有可附加的空闲模拟器进程')
        with patch.object(api_cheat, '_device', lambda c: _Dev()):
            with self.assertRaises(ApiError) as cm:
                api_cheat._engine(self._ctx({'candidates': CANDS}))   # 记录在但非该 kind
        self.assertEqual(cm.exception.detail, {'cfg': '默认'})

    def test_wait_terminal_carries_candidates_only_for_kind(self):
        waiter = confirm._FinalStateWaiter('默认')
        waiter.ev.set()
        waiter.outcome = ('多个空闲模拟器进程', 2)
        base = {'accepted': True, 'waited': True, 'code': 2, 'status': 'terminated',
                'duration_s': 0.0, 'battle_state': None, 'shots': []}
        for kind, expect in (('CE_AMBIGUOUS', True), ('STALL', False), (None, False)):
            last = {'kind': kind, 'reason': 'r'} if kind is not None else {'kind': None, 'reason': 'x'}
            helper = Mock(side_effect=lambda n: [dict(c) for c in CANDS])
            with patch.object(confirm, '_read_last_stop', lambda n: last), \
                    patch.object(confirm, '_battle_state_safe', lambda n: None), \
                    patch.object(confirm, '_collect_shots', lambda ts: []), \
                    patch.object(confirm, '_attach_ambiguous_candidates', helper):
                out = waiter.wait(time.time())
            self.assertEqual('candidates' in out, expect, kind)
            if expect:
                self.assertEqual(out['candidates'], CANDS)
                helper.assert_called_once_with('默认')
            else:
                helper.assert_not_called()
            self.assertEqual({k: out[k] for k in base}, base)

    def test_attach_ambiguous_candidates_reader(self):
        rec = {'candidates': CANDS, 'reason': 'r'}
        with _stub_ctx_module(lambda n: self._ctx(rec)):
            self.assertEqual(confirm._attach_ambiguous_candidates('默认'), CANDS)
        with _stub_ctx_module(lambda n: self._ctx(None)):
            self.assertEqual(confirm._attach_ambiguous_candidates('默认'), [])
        with _stub_ctx_module(lambda n: None):
            self.assertEqual(confirm._attach_ambiguous_candidates('默认'), [])
        with _stub_ctx_module(lambda n: (_ for _ in ()).throw(RuntimeError('boom'))):
            self.assertEqual(confirm._attach_ambiguous_candidates('默认'), [])

    def test_finished_event_carries_candidates(self):
        for kind, expect in (('CE_AMBIGUOUS', True), ('QUEST_STUCK', False)):
            bus = events.EventBus()
            ctx = types.SimpleNamespace(
                last_stop={'kind': kind, 'reason': 'r'}, last_attach_ambiguous={'candidates': CANDS},
                last_stuck=None)
            with _stub_ctx_module(lambda n: ctx):
                bus.on_task_finished('默认', 'msg', 2)
            ev = [e for e in bus.query(0)[0] if e['type'] == 'task.finished'][-1]
            self.assertEqual(ev['data']['kind'], kind)
            self.assertEqual('candidates' in ev['data'], expect, kind)
            if expect:
                self.assertEqual(ev['data']['candidates'], CANDS)


# ==================== device/connect 代答待应答弹窗 ====================

class TestClaimPidAnswersDialog(unittest.TestCase):
    def _ctx(self):
        return types.SimpleNamespace(
            name='默认',
            cfg=types.SimpleNamespace(vmProcessName=types.SimpleNamespace(value='MuMuVMMHeadless.exe')),
            ce_pid=None, ce_pid_by=None)

    def test_claim_pid_answers_after_registering(self):
        ctx = self._ctx()
        seen = {}

        def answer(cfg, pid):
            seen['ce_pid_at_answer'] = ctx.ce_pid        # 代答时登记必须已就位
            return True
        fake_psutil = types.SimpleNamespace(Process=lambda pid: types.SimpleNamespace(
            name=lambda: 'MuMuVMMHeadless.exe'))
        with patch.object(api_cheat, '_pid_candidates', lambda c: CANDS), \
                patch.object(api_cheat, '_occupied_pid_owner', lambda pid: None), \
                patch.object(api_cheat, '_answer_pending_select', answer), \
                patch.object(tools, '_device_for', lambda c: object()), \
                patch.dict(sys.modules, {'psutil': fake_psutil}), \
                patch.object(tools, '_device_info',
                             lambda c, d, **extra: {'connected': True, **extra}):
            out = tools._tool_device_connect(ctx, pid=102)
            out2 = tools._tool_device_connect(ctx)             # 不带 pid：不代答
        self.assertEqual((ctx.ce_pid, ctx.ce_pid_by), (102, 'pre_registered'))
        self.assertEqual(seen['ce_pid_at_answer'], 102)        # 先登记后代答
        self.assertEqual(out, {'connected': True, 'pid_claimed': True, 'dialog_answered': True})
        self.assertEqual(out2, {'connected': True, 'pid_claimed': False, 'dialog_answered': False})

    def test_pending_dialog_seam(self):
        with patch.dict(sys.modules, {'scripts.battle.cheat': types.SimpleNamespace(
                pending_select=lambda cfg: {'kind': 'process_select', 'cfg': cfg})}):
            self.assertEqual(api_cheat._pending_dialog('默认'),
                             {'kind': 'process_select', 'cfg': '默认'})


# ==================== API 调用线程标记 ====================

class TestApiThreadFlag(unittest.TestCase):
    """ctxbind.bind ↔ context.mark_api_thread/in_api_thread（scripts 层据此识别
    无人在场的流程）；嵌套与异常路径均还原"""

    @classmethod
    def setUpClass(cls):
        if 'scripts.task.context' in sys.modules:
            cls.ctx_mod = sys.modules['scripts.task.context']
            cls._patches = None
        else:
            # 真模块顶层连带 common.logger 的 logs 目录副作用：类级桩住再导入，
            # 且桩须保持到类结束——patch.dict 退出会把期间新导入的模块移出
            # sys.modules，ctxbind.bind 按名导入将拿到另一个模块对象（各自持有
            # 线程局部变量，标记随之错位），且会触发真实 common.logger 导入
            stub_logger = types.SimpleNamespace(
                get_logger=lambda name: logging.getLogger('MC.' + name),
                add_context_handler=lambda *a, **k: None,
                remove_context_handler=lambda *a, **k: None)
            cls._patches = patch.dict(sys.modules, {'common.logger': stub_logger})
            cls._patches.start()
            cls.ctx_mod = importlib.import_module('scripts.task.context')

    @classmethod
    def tearDownClass(cls):
        if cls._patches is not None:
            cls._patches.stop()

    def setUp(self):
        self.ctx_mod.mark_api_thread(False)
        self.addCleanup(self.ctx_mod.mark_api_thread, False)

    def test_marked_inside_bind_only(self):
        ctx = object()
        self.assertFalse(self.ctx_mod.in_api_thread())
        with ctxbind.bind(ctx):
            self.assertTrue(self.ctx_mod.in_api_thread())
        self.assertFalse(self.ctx_mod.in_api_thread())

    def test_restored_on_exception(self):
        with self.assertRaises(ValueError):
            with ctxbind.bind(object()):
                raise ValueError('boom')
        self.assertFalse(self.ctx_mod.in_api_thread())

    def test_nested_restores_previous(self):
        self.ctx_mod.mark_api_thread(True)       # 外层已是 API 线程
        try:
            with ctxbind.bind(object()):
                with ctxbind.bind(object()):
                    self.assertTrue(self.ctx_mod.in_api_thread())
                self.assertTrue(self.ctx_mod.in_api_thread())   # 还原为前值 True，而非一律 False
        finally:
            self.ctx_mod.mark_api_thread(False)
        with ctxbind.bind(object()):
            pass
        self.assertFalse(self.ctx_mod.in_api_thread())


if __name__ == '__main__':
    unittest.main()
