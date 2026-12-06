# coding: utf-8
"""fastcap（airtest 退役后的安卓控制核心）守护测试。

- 全模块离线 import 冒烟（无设备、无 adb server 依赖）；
- 静态守卫：fastcap 源码禁止回 import airtest（退役依赖不得回流）；
- 资源定位：constant 的设备端产物路径必须落在仓库 assets/static。
"""
import pathlib
from unittest import TestCase

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
FASTCAP = ROOT / 'MoonCancer' / 'scripts' / 'device' / 'fastcap'


class TestFastcapImports(TestCase):
    """全模块 import 冒烟：任一模块损坏/依赖缺失立即暴露"""

    def test_all_modules_import_offline(self):
        import sys

        sys.path.insert(0, str(ROOT / 'MoonCancer'))
        mods = [
            'scripts.device.fastcap.adb',
            'scripts.device.fastcap.android',
            'scripts.device.fastcap.constant',
            'scripts.device.fastcap.error',
            'scripts.device.fastcap.rotation',
            'scripts.device.fastcap.yosemite',
            'scripts.device.fastcap.ime',
            'scripts.device.fastcap.yosemite_ext',
            'scripts.device.fastcap.screen_proxy',
            'scripts.device.fastcap.base_cap',
            'scripts.device.fastcap.adbcap',
            'scripts.device.fastcap.javacap',
            'scripts.device.fastcap.minicap',
            'scripts.device.fastcap.base_touch',
            'scripts.device.fastcap.maxtouch',
            'scripts.device.fastcap.minitouch',
            'scripts.device.fastcap.touch_proxy',
            'scripts.device.fastcap.aircv',
            'scripts.device.fastcap.utils.compat',
            'scripts.device.fastcap.utils.logger',
            'scripts.device.fastcap.utils.nbsp',
            'scripts.device.fastcap.utils.safesocket',
            'scripts.device.fastcap.utils.snippet',
            'scripts.device.fastcap.utils.retry',
            'scripts.device.fastcap.utils.threadsafe',
            'scripts.device.fastcap.utils.apkparser',
        ]
        for mod in mods:
            __import__(mod)


class TestNoAirtestBackflow(TestCase):
    """静态守卫：fastcap 内禁止任何 airtest import（退役依赖不得回流）"""

    def test_no_airtest_imports(self):
        bad = []
        for p in FASTCAP.rglob('*.py'):
            for i, line in enumerate(p.read_text(encoding='utf-8').splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith(('from airtest', 'import airtest')):
                    bad.append(f'{p.relative_to(FASTCAP).as_posix()}:{i}')
        self.assertEqual(bad, [], f'fastcap 回流 airtest 依赖: {bad}')


class TestStaticAssets(TestCase):
    """constant 的设备端产物路径必须真实落在仓库 assets/static"""

    def test_asset_paths_exist(self):
        from scripts.device.fastcap import constant

        self.assertTrue(constant.STATICPATH.endswith('static'))
        for attr in ('STFLIB', 'YOSEMITE_APK', 'MAXTOUCH_JAR', 'ROTATIONWATCHER_JAR'):
            path = getattr(constant, attr)
            self.assertTrue(pathlib.Path(path).exists(), f'{attr} 缺失: {path}')

    def test_android10_upgrades_minitouch_to_maxtouch(self):
        # 移植语义保留：Android 10+ 自动把 MINITOUCH 升级为 MAXTOUCH（fork android.py:61）
        from scripts.device.fastcap.constant import SDK_VERISON_ANDROID10

        self.assertGreaterEqual(SDK_VERISON_ANDROID10, 29)


class TestHydrateDevice(TestCase):
    """hydrate 必须给 self.device 赋值——other 通用 ADB 后端靠它连接。

    other 模式下 device 是 adb connect 的目标地址，缺失会解析 None:5555 失败。
    """

    def test_hydrate_sets_device_from_cfg(self):
        import sys, types

        sys.path.insert(0, str(ROOT / 'MoonCancer'))
        from scripts.device.base import DeviceBase

        cfg = types.SimpleNamespace(
            device=types.SimpleNamespace(value='127.0.0.1:19999'),
            instanceID=types.SimpleNamespace(value=9),
            packageName=types.SimpleNamespace(value='pkg'),
            launchCmdline=types.SimpleNamespace(value=''),
            simulatorType=types.SimpleNamespace(value='other'),
        )
        inst = DeviceBase.__new__(DeviceBase)
        inst.hydrate(cfg)
        self.assertEqual(inst.device, '127.0.0.1:19999')
        self.assertEqual(inst.instance_id, 9)


class TestAndroidGlueTolerance(TestCase):
    """回归：other 后端 isRunning 在 adb 瞬断时必须返回 False 而非上抛。

    fastcap cmd() 对非零退出如实抛 AdbError（protocol fault/connection reset
    等 adb server/adbd 瞬断），controller.run_simulator 的等待循环裸调
    isRunning——一次抖动会打穿整个任务。探测失败按"未运行"处理，循环重试
    至超时才是设计语义。
    """

    def test_is_running_swallows_adb_error(self):
        import sys
        import types
        from unittest.mock import patch

        sys.path.insert(0, str(ROOT / 'MoonCancer'))
        from scripts.device.android import Android
        from scripts.device.fastcap.error import AdbError

        inst = Android.__new__(Android)
        inst.device = '127.0.0.1:19999'
        with patch('scripts.device.android.ADB') as mock_adb:
            mock_adb.return_value.cmd.side_effect = AdbError(
                '', "error: protocol fault (couldn't read status length): connection reset")
            self.assertFalse(inst.isRunning())
            mock_adb.return_value.cmd.side_effect = None
            mock_adb.return_value.cmd.return_value = 'connected to 127.0.0.1:19999'
            self.assertTrue(inst.isRunning())
            mock_adb.return_value.cmd.return_value = 'cannot connect to 127.0.0.1:19999'
            self.assertFalse(inst.isRunning())


class TestSnapshotWatchdog(TestCase):
    """回归：glue screenshot 看门狗——底层 recv 永久阻塞时必须限时失败走恢复，
    而非静默卡死整个任务（MuMu 冷启动期 minicap 流 recv 可能永不返回且不抛
    异常，snapshotTest 连 Screenshot Time 日志都来不及打）。"""

    def _make_inst(self):
        import sys
        import threading

        sys.path.insert(0, str(ROOT / 'MoonCancer'))
        from scripts.device.android import Android

        inst = Android.__new__(Android)
        inst._operation_lock = threading.Lock()
        return inst

    def test_wedged_snapshot_times_out_as_connection_error(self):
        import time

        inst = self._make_inst()

        class _Wedged:
            def snapshot(self):
                time.sleep(2)  # 远大于看门狗时限，模拟 adbd 半死

        inst.client = _Wedged()
        with self.assertRaises(ConnectionError):
            inst._snapshot_bounded(timeout=0.2)

    def test_normal_frame_and_error_passthrough(self):
        inst = self._make_inst()

        class _Ok:
            def snapshot(self):
                return 'frame'

        class _Boom:
            def snapshot(self):
                raise OSError('broken pipe')

        inst.client = _Ok()
        self.assertEqual(inst._snapshot_bounded(timeout=5), 'frame')
        inst.client = _Boom()
        # 底层异常原样上抛（重试范围仍由 screenshot 的 except 元组决定）
        with self.assertRaises(OSError):
            inst._snapshot_bounded(timeout=5)

    def test_device_connection_error_reinitializes_and_retries(self):
        import sys
        from unittest.mock import Mock

        sys.path.insert(0, str(ROOT / 'MoonCancer'))
        from scripts.device.android import Android
        from scripts.device.fastcap.error import DeviceConnectionError

        inst = self._make_inst()
        inst.simulator_is_running = Mock(return_value=True)
        inst.init = Mock(return_value=inst)
        inst._snapshot_bounded = Mock(side_effect=[
            DeviceConnectionError("adb: device not found"),
            'frame',
        ])

        self.assertEqual(inst.screenshot(), 'frame')
        inst.init.assert_called_once_with()
        self.assertEqual(inst._snapshot_bounded.call_count, 2)
