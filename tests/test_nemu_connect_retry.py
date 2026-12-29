# coding:utf-8
"""MuMu 渲染 IPC 建连重试测试（NemuControl.init / NemuClient.connect）。

背景（重开模拟器后偶发 Emulator connect failure.）：isRunning 只保证 MuMu
报告 Android 已启动，渲染 IPC 未必就绪；冷启动后首次 nemu_connect 握手可能
超过热路径的 0.15s 超时。单次建连失败时，超时抛出的 TimeoutError 消息为空
（日志只剩一行空白 WARNING），任务会直接以"初始化失败"收场；因此建连在
预算内重试。

覆盖：
- nemu_connect 走专用超时，nemu_capture_display 仍用热路径默认值；
- 首次握手超时后在预算内重试并成功，重试原因可读；
- nemu_connect 返回 0（IPC 未就绪）同样重试；
- 池中客户端持有失效会话时，重试经 reconnect 换新会话；
- 预算耗尽才判失败，失败原因不再是空白；
- 模拟器确认已退出：不重试，立即失败；
- 仅重试瞬时故障：版本不兼容、非 IPC 异常（如 DLL 未加载）不占用预算；
- 重试等待期间的停止请求不被重试循环吞掉。

全离线：device/nemu.py 按文件路径载入真实源码（不触发父包导入），依赖
（scripts.task.schedule / scripts.device.base / common.logger / cv2 等）以
sys.modules 桩替换——真模块连带 PySide6 与 common.logger 的 logs 目录副作用。
时间走假时钟（schedule.sleep 不真睡）；NemuClient 经 object.__new__ 组装以
绕过 __init__ 的 DLL 探测（非本测试对象），DLL 以按脚本应答的桩代替。
"""
import importlib.util
import logging
import pathlib
import sys
import threading
import types
import unittest
from unittest import mock

_ROOT = pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'

_CMDLINE = 'F:/MuMu/nx_main/MuMuManager.exe'   # extract_folder_path 桩为恒等：启动命令即 exe 路径
_FOLDER = 'F:/MuMu'                             # init 取 exe 上两级目录为 nemu_folder
_BLOCK = object()                               # 脚本项：握手挂起（等到闸门放行），用于制造超时


class _Item:
    def __init__(self, v):
        self.value = v


def _load(name, rel):
    """按文件路径载入真实源码为独立模块（不触发父包 __init__ 与连带导入）"""
    spec = importlib.util.spec_from_file_location(name, _ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Clock:
    """假时钟：time.time() 受控；sleep 只推进不真睡"""

    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class _ListHandler(logging.Handler):
    def __init__(self, records):
        super().__init__()
        self.records = records

    def emit(self, record):
        self.records.append((record.levelno, record.getMessage()))


class _DeviceBase:
    """DeviceBase 桩：仅保留构造签名（真基类连带 PySide6/scripts.notify）"""
    client = None

    def __init__(self, cfg):
        self.cfg = cfg


class _FakeMuMu:
    """MuMuManager 桩：运行状态按序返回，耗尽后保持末值"""

    def __init__(self, running=(True,)):
        self._running = list(running)

    def is_running(self, instance_id):
        if len(self._running) > 1:
            return self._running.pop(0)
        return self._running[0]

    def is_keep_alive_enabled(self, instance_id):
        return False

    def set_keep_alive(self, instance_id, keep_alive):
        return True


class _NullCapture:
    """CaptureNemuIpc 桩：真实现重定向 stdout/stderr 文件描述符，测试捕获下不可用"""

    def __init__(self, logger):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Script:
    """DLL 调用的应答脚本：按调用次序取各项，耗尽后重复末项。

    项为 _BLOCK → 等待闸门后返回 7（模拟慢握手）；异常实例 → 抛出；其余原样返回。"""

    def __init__(self, steps, gate):
        self.steps = list(steps)
        self.gate = gate
        self.calls = 0

    def __call__(self):
        step = self.steps[min(self.calls, len(self.steps) - 1)]
        self.calls += 1
        if step is _BLOCK:
            self.gate.wait()
            return 7
        if isinstance(step, BaseException):
            raise step
        return step


class _FakeLib:
    """external_renderer_ipc.dll 桩：connect/capture 应答由脚本给出，调用逐条记录"""

    def __init__(self, connect=None, capture=None):
        self.calls = []
        self._connect = connect
        self._capture = capture

    def nemu_connect(self, folder, instance_id):
        self.calls.append(('nemu_connect',))
        return self._connect() if self._connect else 7

    def nemu_capture_display(self, connect_id, display_id, length, width_ptr, height_ptr, pixels):
        self.calls.append(('nemu_capture_display', connect_id))
        ret = self._capture() if self._capture else 0
        if ret == 0:
            width_ptr.contents.value = 1280
            height_ptr.contents.value = 720
        return ret

    def nemu_disconnect(self, connect_id):
        self.calls.append(('nemu_disconnect', connect_id))
        return 0


def _load_nemu(log, sleep=None, null_capture=True):
    """按桩环境载入 scripts.device.nemu（真源码、假依赖，退出时还原 sys.modules）。

    null_capture=True 时把 CaptureNemuIpc 换成 _NullCapture——fd 级重定向在
    pytest 捕获下不可用；测 CaptureNemuIpc 自身语义时传 False。"""
    cancellation = _load('scripts.task.cancellation', 'scripts/task/cancellation.py')
    stubs = {
        'common.logger': types.SimpleNamespace(get_logger=lambda name: log),
        'scripts.task.cancellation': cancellation,
        'scripts.task.schedule': types.SimpleNamespace(
            schedule=types.SimpleNamespace(
                sleep=sleep if sleep is not None else (lambda s: None)),
            ScriptStop=cancellation.ScriptStop),
        'common.paths': types.SimpleNamespace(extract_folder_path=lambda command: command),
        'common.proc': types.SimpleNamespace(safe_run=mock.Mock()),
        'scripts.device.base': types.SimpleNamespace(DeviceBase=_DeviceBase),
        'numpy': types.ModuleType('numpy'),
        'cv2': types.ModuleType('cv2'),
        'scripts.emulator_manager': types.SimpleNamespace(MuMuManager=_FakeMuMu),
    }
    with mock.patch.dict(sys.modules, stubs):
        # retry.py 是被测逻辑的一部分，按真实源码载入（退出上下文时一并还原）
        sys.modules['scripts.device.retry'] = _load(
            'scripts.device.retry', 'scripts/device/retry.py')
        nemu = _load('scripts.device.nemu', 'scripts/device/nemu.py')
    if null_capture:
        nemu.CaptureNemuIpc = _NullCapture
    return nemu


class TestNemuConnectRetry(unittest.TestCase):

    def setUp(self):
        self.records = []
        log = logging.Logger('stub', logging.DEBUG)
        log.propagate = False
        log.addHandler(_ListHandler(self.records))
        self.clock = _Clock()
        self.sleep = mock.Mock(side_effect=lambda s: setattr(self.clock, 'now', self.clock.now + s))
        self.nemu = _load_nemu(log, sleep=self.sleep)
        self.gate = threading.Event()
        # addCleanup 后登记先执行：先放行挂起的握手，再回收工作线程（顺序反了会互等）
        self.addCleanup(self._release_workers)
        self.addCleanup(self.gate.set)
        self.nemu.time = self.clock
        self.nemu.CaptureNemuIpc = _NullCapture

    def _release_workers(self):
        executor = self.nemu.NemuClient._executor
        if executor is not None:
            executor.shutdown(wait=True)

    def _client(self, lib, connect_id=0):
        """组装 NemuClient 并登记进连接池（init 经 get_instance 取到它）"""
        client = object.__new__(self.nemu.NemuClient)
        client.lib = lib
        client._operation_lock = threading.Lock()
        client._last_operation_time = 0.0
        client.nemu_folder = _FOLDER
        client.instance_id = 1
        client.logger = self.nemu.logger
        client.display_id = 0
        client.connect_id = connect_id
        client.width = client.height = 0
        self.nemu.NemuClient.connections[_FOLDER + '1'] = client
        return client

    def _control(self, timeout=30, running=(True,)):
        ctl = self.nemu.NemuControl(types.SimpleNamespace(connectionTimeout=_Item(timeout)))
        ctl.instance_id = 1
        ctl.startCmdline = _CMDLINE
        ctl.mumu = _FakeMuMu(running)
        return ctl

    def _warnings(self):
        return [m for level, m in self.records if level == logging.WARNING]

    # ==================== nemu_connect 专用超时 ====================

    def test_cleanup_retries_old_client_without_evicting_replacement(self):
        control = self._control()
        old = control.client = self._client(None)
        old.disconnect = mock.Mock(side_effect=[OSError('busy'), None])
        with self.assertRaises(OSError):
            control._cleanup()
        self.assertIs(control.client, old)
        self.assertFalse(self.nemu.NemuClient.connections)
        new = self._client(None)
        control._cleanup()
        self.assertIsNone(control.client)
        self.assertEqual(old.disconnect.call_count, 2)
        self.assertIs(self.nemu.NemuClient.connections[_FOLDER + '1'], new)

    def test_connect_uses_dedicated_timeout(self):
        """nemu_connect 走专用超时（> 热路径 0.15s），nemu_capture_display 维持默认"""
        nemu = self.nemu
        seen = {}

        def fake_sync(self, func, *args, **kwargs):
            seen[func.__name__] = kwargs.get('timeout', 'default')
            return 5
        client = self._client(_FakeLib())
        with mock.patch.object(nemu.NemuClient, 'ev_run_sync', new=fake_sync):
            with self.assertRaises(nemu.NemuIpcError):       # capture 桩返回 5 → 报错，与断言无关
                client.connect()
        self.assertGreater(nemu.NemuClient.CONNECT_TIMEOUT, 0.15)
        self.assertEqual(seen, {'nemu_connect': nemu.NemuClient.CONNECT_TIMEOUT,
                                'nemu_capture_display': 'default'})

    # ==================== 预算内重试 ====================

    def test_cold_handshake_timeout_retries_and_connects(self):
        """日志场景：首次握手超过超时 → 不再直接判失败，重试后建连成功"""
        self.nemu.NemuClient.CONNECT_TIMEOUT = 0.2
        connect = _Script([_BLOCK, 7], self.gate)
        ctl = self._control()
        self._client(_FakeLib(connect=connect))

        self.assertIs(ctl.init(), ctl)
        self.assertEqual(connect.calls, 2)
        self.assertEqual(ctl.client.connect_id, 7)
        self.assertEqual((ctl.client.width, ctl.client.height), (1280, 720))
        retrying = [m for m in self._warnings() if 'retrying' in m]
        self.assertEqual(len(retrying), 1)
        self.assertIn('TimeoutError()', retrying[0])        # 原因可读，不再是空白
        self.assertNotIn('Emulator connect failure.', self._warnings())

    def test_connect_returns_zero_retries(self):
        """nemu_connect 返回 0（IPC 未就绪）→ 间隔重试，下一次成功"""
        connect = _Script([0, 0, 7], self.gate)             # 首轮含 ev_run_sync 内的即时重试共 2 次
        ctl = self._control()
        self._client(_FakeLib(connect=connect))

        self.assertIs(ctl.init(), ctl)
        self.assertEqual(connect.calls, 3)
        self.assertEqual(ctl.client.connect_id, 7)
        self.assertEqual(self.sleep.call_count, 1)
        self.assertEqual(self.sleep.call_args, mock.call(1))

    def test_stale_pooled_client_reconnects_between_attempts(self):
        """池中客户端持失效会话（上一轮模拟器已退出）→ 重试经 reconnect 换新会话"""
        # 首轮两次应答均失败（含 ev_run_sync 内的即时重试），第 3 次成功
        stale = self._client(_FakeLib(capture=_Script([2, 2, 0], self.gate)), connect_id=3)
        stale.width, stale.height = 1280, 720
        ctl = self._control()

        self.assertIs(ctl.init(), ctl)
        self.assertIs(ctl.client, stale)                   # 同一池内实例，会话已更换
        self.assertIn(('nemu_disconnect', 3), stale.lib.calls)
        self.assertEqual(stale.lib.calls.count(('nemu_connect',)), 1)
        self.assertEqual(stale.connect_id, 7)

    # ==================== 失败收尾 ====================

    def test_budget_exhausted_reports_failure(self):
        """握手一直挂起 → 预算耗尽才失败；失败原因不再是空白 WARNING"""
        self.nemu.NemuClient.CONNECT_TIMEOUT = 0.05
        connect = _Script([_BLOCK], self.gate)
        ctl = self._control(timeout=3)
        self._client(_FakeLib(connect=connect))

        self.assertIsNone(ctl.init())
        self.assertIsNone(ctl.client)
        self.assertEqual(self.nemu.NemuClient.connections, {})   # 失败收尾释放池内客户端
        warnings_ = self._warnings()
        # 预算 3s、间隔 1s：t=1000 起每秒一次，t=1000~1003 四次进入重试，
        # t=1004 那次超出 endtime=1003 判失败（共 5 次尝试）。按日志计数而非
        # DLL 桩调用数：线程池仅 2 个 worker，第 3 次起的握手排队未执行
        self.assertEqual(len([m for m in warnings_ if 'retrying' in m]), 4)
        self.assertEqual(warnings_.count('Emulator connect failure.'), 1)
        self.assertIn('TimeoutError()', warnings_)            # 失败原因不再是空白

    def test_emulator_exited_fails_without_retry(self):
        """建连失败且模拟器确认已退出 → 不重试"""
        connect = _Script([0], self.gate)
        ctl = self._control(running=(True, False))         # 就绪检查通过，失败后确认已退出
        self._client(_FakeLib(connect=connect))

        self.assertIsNone(ctl.init())
        self.assertEqual(self.sleep.call_count, 0)
        self.assertNotIn('retrying', ''.join(self._warnings()))
        self.assertIn('Emulator connect failure.', self._warnings())

    def test_incompatible_version_fails_without_retry(self):
        """版本不兼容（重试无意义）→ 立即失败，原因带 NemuIpcIncompatible"""
        incompatible = self.nemu.NemuIpcIncompatible('NemuIpc requires MuMu12 version >= 3.8.13')
        ctl = self._control()
        self._client(_FakeLib(capture=_Script([incompatible], self.gate)))

        self.assertIsNone(ctl.init())
        self.assertEqual(self.sleep.call_count, 0)
        warnings_ = self._warnings()
        self.assertEqual(warnings_.count('Emulator connect failure.'), 1)
        self.assertIn(repr(incompatible), warnings_)

    def test_non_ipc_error_fails_without_retry(self):
        """非瞬时异常（如 DLL 未加载时的 AttributeError）：不重试，立即失败"""
        ctl = self._control()
        self._client(None)                                # lib=None：__init__ 未找到可用 DLL 后的状态

        self.assertIsNone(ctl.init())
        self.assertEqual(self.sleep.call_count, 0)
        warnings_ = self._warnings()
        self.assertEqual(warnings_.count('Emulator connect failure.'), 1)
        self.assertEqual(warnings_[0], "AttributeError(\"'NoneType' object has no attribute 'nemu_connect'\")")

    def test_stop_during_retry_wait_is_not_swallowed(self):
        """重试等待期间的停止请求：不继续重试，按原有失败收尾路径返回"""
        connect = _Script([0], self.gate)
        ctl = self._control()
        self._client(_FakeLib(connect=connect))
        self.sleep.side_effect = self.nemu.ScriptStop('Stopped')

        self.assertIsNone(ctl.init())
        self.assertEqual(connect.calls, 2)                 # 仅首轮（含 ev_run_sync 内的即时重试）
        self.assertIsNone(ctl.client)

    def test_stop_during_emulator_wait_unchanged(self):
        """就绪等待循环的停止语义不因建连重试而改变"""
        ctl = self._control(running=(False,))
        client = self._client(_FakeLib())
        self.sleep.side_effect = self.nemu.ScriptStop('Stopped')

        self.assertIsNone(ctl.init())
        self.assertEqual(client.lib.calls, [])             # 未进入建连阶段


class TestCaptureNemuIpcLock(unittest.TestCase):
    """CaptureNemuIpc 进程级锁与对称退出（跨实例错误重试并发竞态回归）。

    真实 fd 重定向在 pytest 捕获下不可用（同 _NullCapture 的理由）——基类
    CaptureStd.__enter__/__exit__ 以桩记录，验证锁语义：并发进入时恰好一个
    线程执行完整重定向周期（其余整体 no-op 且退出对称）、先退者的恢复不被
    后退者误判重放、退出后 instance 收敛为 None。"""

    def setUp(self):
        log = logging.Logger('stub', logging.DEBUG)
        log.propagate = False
        self.nemu = _load_nemu(log, null_capture=False)
        self.cycles = []
        nemu = self.nemu
        p_enter = mock.patch.object(nemu.CaptureStd, '__enter__',
                                    side_effect=lambda: self.cycles.append('enter'))
        p_exit = mock.patch.object(nemu.CaptureStd, '__exit__',
                                   side_effect=lambda *a: self.cycles.append('exit'))
        p_enter.start()
        p_exit.start()
        self.addCleanup(p_enter.stop)
        self.addCleanup(p_exit.stop)

    def _cycle(self, key, barrier):
        cap = self.nemu.CaptureNemuIpc(key)
        barrier.wait()
        cap.__enter__()
        cap.__exit__(None, None, None)

    def test_concurrent_enter_exit_single_cycle(self):
        # 两实例同时走错误重试：无论交错顺序，重定向/恢复严格成对交替
        # （上一周期的 exit 之后才允许下一个 enter）——check-then-set 竞态下
        # 两线程可同时重定向、恢复链交错污染全局 fd
        barrier = threading.Barrier(2)
        threads = [threading.Thread(target=self._cycle, args=(k, barrier)) for k in ('A', 'B')]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        # 完全串行时两线程各得一个完整周期；重叠时后到者整体 no-op——都合法
        self.assertIn(self.cycles, ([], ['enter', 'exit'],
                                    ['enter', 'exit', 'enter', 'exit']))
        self.assertIsNone(self.nemu.CaptureNemuIpc.instance)

    def test_noop_exit_not_replayed_after_early_restore(self):
        # 核心约束：no-op enter（另一实例活跃）后，若顶层已先恢复（instance=None），
        # 本实例的退出不得按 instance 现态误判为顶层再走一次恢复（否则
        # AttributeError（快照未初始化）或 fd 污染）
        cls = self.nemu.CaptureNemuIpc
        a, b = cls('A'), cls('B')
        a.__enter__()                       # A 顶层重定向
        b.__enter__()                       # B 重入 no-op（_active=False）
        a.__exit__(None, None, None)        # A 先恢复（instance=None）
        b.__exit__(None, None, None)        # B 对称 no-op，不再走恢复
        self.assertEqual(self.cycles, ['enter', 'exit'])
        self.assertIsNone(cls.instance)

    def test_sequential_cycles_repeat(self):
        # 串行两轮：每轮各一次重定向+恢复（锁不吞后续周期）
        cls = self.nemu.CaptureNemuIpc
        for _ in range(2):
            cap = cls('A')
            cap.__enter__()
            cap.__exit__(None, None, None)
        self.assertEqual(self.cycles, ['enter', 'exit', 'enter', 'exit'])
        self.assertIsNone(cls.instance)


if __name__ == '__main__':
    unittest.main()
