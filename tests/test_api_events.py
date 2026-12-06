# coding:utf-8
"""api.events 单测（契约《api-contract.md》§3.22 / §4）：全部离线可跑。

覆盖：emit/query/超窗 410/seq 实例内单调；task_service.submitted/finished
Qt 信号 → task.started/task.finished 映射（code 1/2/3 → status；duration_s
自计 wall 时长；task 字段 best-effort）；task.progress 形状；bind/unbind 幂等。

不依赖 Qt/PySide6：信号以 FakeSignal（connect/disconnect/emit 三件套）注入；
scripts.task.context 以 sys.modules 桩替换（真实模块会连带 common.logger 的
logs 目录副作用，保持测试零磁盘污染）。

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

from api import events  # noqa: E402
from api.errors import EventsTruncatedError  # noqa: E402


# ==================== 假对象 ====================

class FakeSignal:
    """Qt Signal 最小替身：直连语义——emit 即在调用线程逐个同步回调"""

    def __init__(self):
        self.slots = []

    def connect(self, fn):
        self.slots.append(fn)

    def disconnect(self, fn):
        self.slots.remove(fn)

    def emit(self, *args):
        for fn in list(self.slots):
            fn(*args)


class FakeService:
    """task_service 替身：submitted/finished 两个假信号"""

    def __init__(self):
        self.submitted = FakeSignal()
        self.finished = FakeSignal()


class FakeTaskManager:
    def __init__(self, task=None):
        self.current_task = (types.SimpleNamespace(
            task_type=types.SimpleNamespace(value=task)) if task else None)


class FakeCtx:
    def __init__(self, name, task='battle'):
        self.name = name
        self.task_manager = FakeTaskManager(task)


def _stub_ctx_module(get_context=None):
    """scripts.task.context 桩：get_context 可注入（真实模块有 common.logger
    导入副作用——logs 目录在 cwd 上级创建，测试不得触发）"""
    stub = types.SimpleNamespace(
        get_context=get_context or (lambda name: None))
    return patch.dict(sys.modules, {'scripts.task.context': stub})


# ==================== 总线基础（emit / query / seq 单调） ====================

class TestEventBus(unittest.TestCase):
    def setUp(self):
        self.bus = events.EventBus()

    def test_seq_monotonic_and_envelope(self):
        seqs = [self.bus.emit('task.progress', 'A', {'k': 1})['seq'] for _ in range(5)]
        self.assertEqual(seqs, [1, 2, 3, 4, 5])       # 实例内单调递增，从 1 起
        ev = self.bus.emit('task.paused', None, {'reason': 'api'})
        self.assertEqual(ev['seq'], 6)
        self.assertEqual(set(ev), {'seq', 'ts', 'type', 'cfg', 'data'})   # 契约 §3.22 信封
        self.assertEqual(ev['data'], {'reason': 'api'})
        self.assertIsNone(ev['cfg'])                  # 全局事件 cfg 允许 null

    def test_query_since_filtering(self):
        self.bus.emit('a', 'A', {})
        self.bus.emit('b', 'A', {})
        self.bus.emit('c', 'B', {})
        evs, last = self.bus.query(1)
        self.assertEqual([e['seq'] for e in evs], [2, 3])
        self.assertEqual(last, 3)
        self.assertEqual(self.bus.query(3)[0], [])    # since == last → 无新事件
        self.assertEqual(self.bus.query(99)[0], [])   # since > last → 空表
        evs, last = self.bus.query()                  # since 省略 → 只收新事件
        self.assertEqual((evs, last), ([], 3))

    def test_since_zero_returns_all_when_nothing_evicted(self):
        for i in range(3):
            self.bus.emit('t', 'A', {'i': i})
        evs, last = self.bus.query(0)
        self.assertEqual([e['seq'] for e in evs], [1, 2, 3])
        self.assertEqual(last, 3)

    def test_truncation_410_with_oldest_seq(self):
        bus = events.EventBus(max_buffer=3)
        for i in range(5):                            # 挤出 seq 1/2，缓冲剩 3/4/5
            bus.emit('t', 'A', {})
        with self.assertRaises(EventsTruncatedError) as cm:
            bus.query(1)
        self.assertEqual(cm.exception.http_status, 410)
        self.assertEqual(cm.exception.detail, {'oldest_seq': 3})
        evs, _ = bus.query(2)                         # 游标 2 本身被挤出但属"已见"
        self.assertEqual([e['seq'] for e in evs], [3, 4, 5])
        evs, _ = bus.query(3)                         # 缓冲内最旧起查 → 正常
        self.assertEqual(len(evs), 2)

    def test_thread_safety_seq_unique(self):
        errs = []

        def worker(n):
            try:
                for _ in range(50):
                    self.bus.emit('t', 'A', {})
            except Exception as e:                    # pragma: no cover
                errs.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errs, [])
        evs, last = self.bus.query(0)
        self.assertEqual(len(evs), 200)
        self.assertEqual([e['seq'] for e in evs], list(range(1, 201)))   # 无重号/断号


# ==================== task_service 信号映射（契约 §4 事件） ====================

class TestSignalMapping(unittest.TestCase):
    def setUp(self):
        self.bus = events.EventBus()
        self._bus_patch = patch.object(events, '_bus', self.bus)
        self._bus_patch.start()
        self.addCleanup(self._bus_patch.stop)
        self.svc = FakeService()
        self.assertTrue(events.bind_task_service(self.svc))

    def test_submitted_maps_to_task_started(self):
        with _stub_ctx_module(lambda name: FakeCtx('默认', task='battle')):
            self.svc.submitted.emit('默认', '日常任务', None, True)
        evs, _ = self.bus.query(0)
        self.assertEqual(len(evs), 1)
        ev = evs[0]
        self.assertEqual(ev['type'], 'task.started')
        self.assertEqual(ev['cfg'], '默认')
        self.assertEqual(ev['data'], {'task': 'battle', 'display': '日常任务',
                                      'config_override': None})

    def test_started_task_null_when_ctx_unknown(self):
        # 上下文不可得（信号早于任务线程建 current_task 等）：task 置 null 不阻断
        with _stub_ctx_module(lambda name: None):
            self.svc.submitted.emit('B', 'Working', None, True)
        ev = self.bus.query(0)[0][0]
        self.assertIsNone(ev['data']['task'])
        self.assertEqual(ev['data']['display'], 'Working')

    def test_finished_code_status_mapping(self):
        with _stub_ctx_module():
            self.svc.submitted.emit('A', 'Working', None, True)
        for code, status in ((1, 'completed'), (2, 'terminated'), (3, 'failed')):
            self.svc.finished.emit('A', f'msg{code}', code)
            ev = [e for e in self.bus.query(0)[0] if e['type'] == 'task.finished'][-1]
            self.assertEqual(ev['cfg'], 'A')
            self.assertEqual(ev['data']['code'], code)
            self.assertEqual(ev['data']['status'], status, code)
            self.assertEqual(ev['data']['msg'], f'msg{code}')

    def test_finished_unknown_code_status_null(self):
        self.svc.finished.emit('A', '结束', 99)
        ev = self.bus.query(0)[0][0]
        self.assertIsNone(ev['data']['status'])       # 枚举外 code：仍发事件、status null

    def test_duration_present_only_after_submitted(self):
        with _stub_ctx_module():
            self.svc.finished.emit('A', '无起始时间戳', 1)   # 未经过 submitted：省略字段
        ev = self.bus.query(0)[0][0]
        self.assertNotIn('duration_s', ev['data'])
        with _stub_ctx_module():
            self.svc.submitted.emit('A', 'Working', None, True)
        time.sleep(0.05)
        self.svc.finished.emit('A', '完成', 1)
        ev = [e for e in self.bus.query(0)[0] if e['type'] == 'task.finished'][-1]
        self.assertGreaterEqual(ev['data']['duration_s'], 0.0)   # wall 自计（未扣暂停，见偏差）

    def test_emit_task_progress_shape(self):
        ev = self.bus.emit_task_progress('A', battles_delta=2, drop_delta=1,
                                         total_battles=12, total_drops=5)
        self.assertEqual(ev['type'], 'task.progress')
        self.assertEqual(ev['data'], {'battles_delta': 2, 'drop_delta': 1,
                                      'total_battles': 12, 'total_drops': 5})


class TestBind(unittest.TestCase):
    def setUp(self):
        self.bus = events.EventBus()
        patcher = patch.object(events, '_bus', self.bus)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_bind_unbind_roundtrip(self):
        svc = FakeService()
        self.assertTrue(events.bind_task_service(svc))
        self.assertFalse(events.bind_task_service(svc))   # 同一实例幂等
        with _stub_ctx_module():
            svc.submitted.emit('A', 'W', None, True)
        self.assertEqual(len(self.bus.query(0)[0]), 1)
        events.unbind_task_service()
        events.unbind_task_service()                      # 未绑定幂等
        svc.submitted.emit('A', 'W2', None, True)
        self.assertEqual(len(self.bus.query(0)[0]), 1)    # 解绑后不再收事件

    def test_rebind_replaces_service(self):
        s1, s2 = FakeService(), FakeService()
        events.bind_task_service(s1)
        events.bind_task_service(s2)                      # 换绑先解绑旧实例
        # emit → on_task_submitted 会惰性导入 scripts.task.context（连带
        # common.logger 的 logs 目录副作用），须以桩替换
        with _stub_ctx_module():
            s1.submitted.emit('A', 'old', None, True)
            self.assertEqual(self.bus.query(0)[0], [])
            s2.submitted.emit('A', 'new', None, True)
        self.assertEqual(len(self.bus.query(0)[0]), 1)
        events.unbind_task_service()


if __name__ == '__main__':
    unittest.main()
