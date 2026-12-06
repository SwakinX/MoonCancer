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


if __name__ == '__main__':
    unittest.main()
