# coding: utf-8
"""模拟器启动命令超时的回归测试。

MuMu 的 launch 命令冷启动时会阻塞超过 10s（实测此时 VM 已被拉起），
start() 不能把 TimeoutExpired 判为失败，否则任务会在模拟器就绪前被终止。
"""
import pathlib
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'MoonCancer'))

from scripts.device.base import start  # noqa: E402


class _HangingProc:
    """communicate 超时、但进程已被拉起的假进程"""

    def __init__(self):
        self.killed = False
        self.timeout = None

    def communicate(self, timeout=None):
        self.timeout = timeout
        raise subprocess.TimeoutExpired(cmd='MuMuManager launch', timeout=timeout)

    def kill(self):
        self.killed = True


class StartTimeoutTest(unittest.TestCase):
    def test_timeout_is_treated_as_launched(self):
        proc = _HangingProc()
        with patch('scripts.device.base.safe_popen', return_value=proc):
            self.assertTrue(start('"C:\\MuMu\\MuMuManager.exe" control -v 1 launch',
                                  'other', 30))
        self.assertEqual(proc.timeout, 30)   # 使用配置的连接等待时间
        self.assertTrue(proc.killed)


def test_mumu_status_timeout_reports_unknown(monkeypatch):
    from types import SimpleNamespace
    from scripts.device.controller import emulator_running
    from scripts.emulator_manager import manager

    monkeypatch.setattr(manager, '_mumu_manager_path', lambda _: 'MuMuManager.exe')
    cfg = SimpleNamespace(simulatorType=SimpleNamespace(value='mumu'), instanceID=SimpleNamespace(value=2))
    with patch.object(manager, 'safe_check_output', side_effect=subprocess.TimeoutExpired('info', 3)) as probe:
        assert emulator_running(cfg) is None
        probe.assert_called_once_with(['MuMuManager.exe', 'info', '-v', '2'], encoding='utf-8', timeout=3)


def test_mumu_launch_fallback(monkeypatch):
    from unittest.mock import Mock
    from scripts.emulator_manager import manager
    from scripts.device.fastcap import adb

    mumu = manager.MuMuManager()
    monkeypatch.setattr(mumu, 'get_manager_path', lambda: None)
    monkeypatch.setattr(mumu, 'get_adb_port', lambda instance: '127.0.0.1:16416')
    monkeypatch.setattr(manager, 'safe_run', Mock(return_value=Mock(returncode=0)))
    monkeypatch.setattr(manager.time, 'sleep', lambda _: None)
    monkeypatch.setattr(adb, 'ADB', Mock())
    state = Mock(side_effect=['stopped'] * 5 + ['running'])
    monkeypatch.setattr(mumu, 'get_app_state', state)
    assert not mumu.launch_app(1, 'bad; name')
    state.assert_not_called()
    assert mumu.launch_app(1, 'com.example.game')
    adb.ADB.assert_called_once_with('127.0.0.1:16416')
    adb.ADB.return_value.shell.assert_called_once_with('monkey -p com.example.game -c android.intent.category.LAUNCHER 1')
    state.side_effect = None
    state.return_value = 'stopped'
    assert not mumu.launch_app(1, 'com.example.game')
    state.return_value = 'running'
    adb.ADB.reset_mock()
    assert mumu.launch_app(1, 'com.example.game')
    adb.ADB.assert_not_called()


def test_mumu_global_uses_selected_manager_for_adb(monkeypatch):
    from unittest.mock import Mock
    from scripts.emulator_manager import manager
    from scripts.device.fastcap import adb

    exe = r'C:\Program Files\MuMu Global\MuMuManager.exe'
    monkeypatch.setattr(manager, '_mumu_manager_path', lambda kind: exe if kind == 'mumu_global' else None)
    mumu = manager.MuMuManager()
    monkeypatch.setattr(mumu, 'get_app_state', Mock(side_effect=['stopped'] * 5 + ['running']))
    monkeypatch.setattr(manager.time, 'sleep', lambda _: None)
    monkeypatch.setattr(adb, 'ADB', Mock())
    run = Mock(return_value=subprocess.CompletedProcess([], 0, '{"adb_host":"127.0.0.1","adb_port":17444}'))
    monkeypatch.setattr(manager, 'safe_run', run)
    assert mumu.launch_app(1, 'com.example.game')
    run.assert_called_with([exe, 'adb', '-v', '1'])
    adb.ADB.assert_called_once_with('127.0.0.1:17444')
    adb.ADB.return_value.shell.assert_called_once_with('monkey -p com.example.game -c android.intent.category.LAUNCHER 1')


def test_servant_count_unknown_and_limit():
    from types import SimpleNamespace
    from scripts.detect.detector import XDetectJP
    from scripts.detect.regions import ScreenKnowledgeMixin

    for detector, marker in [(ScreenKnowledgeMixin, '级'), (XDetectJP, 'L')]:
        for text, expected in [('', -1), (marker * 2, 2), (marker * 7, 6)]:
            assert detector.getServantCount(SimpleNamespace(_ocrSingleText=lambda _: text)) == expected


if __name__ == '__main__':
    unittest.main()
