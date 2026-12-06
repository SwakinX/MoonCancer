# coding:utf-8
"""scripts.task.schedule 暂停豁免测试（AI接入设计 §7.4）。

schedule.py 与 cancellation.py 为纯 stdlib 链（不触 Qt/检测层），本文件直接
import scripts.task.schedule 离线可跑。覆盖：
- 豁免生效：暂停中 + set_suspend_bypass(True) → checkSuspend 立即返回
  （task/pause 介入暂停后边暂停任务边观察，不被 checkSuspend 死等）；
- 未豁免阻塞：豁免关闭 + 暂停中 checkSuspend 持续等待，解除暂停后退出；
- 停止不豁免：豁免态 + 停止令牌已取消 → checkSuspend 立即抛 ScriptStop
  （豁免只跳过挂起等待，停止响应保留——任务停止中观察快速失败）；
- getter 往返与线程独立（threading.local：绑定线程的豁免不跨线程渗漏）。
"""
import pathlib
import sys
import threading
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

from scripts.task.cancellation import ScriptStop  # noqa: E402
from scripts.task.schedule import Schedule, set_suspend_bypass, suspend_bypassed  # noqa: E402


class TestSuspendBypass(unittest.TestCase):
    def setUp(self):
        self.s = Schedule()
        # 本线程豁免状态用例间不复用（threading.local，退出前复位）
        self.addCleanup(set_suspend_bypass, False)

    def test_bypass_returns_immediately_while_paused(self):
        # 豁免生效：任务暂停中，观察线程 checkSuspend 不死等、立即返回
        self.s.setPause(True)
        set_suspend_bypass(True)
        t0 = time.perf_counter()
        self.s.checkSuspend()
        self.assertLess(time.perf_counter() - t0, 0.5)

    def test_no_bypass_blocks_until_unpaused(self):
        # 未豁免：暂停中 checkSuspend 持续等待（原有暂停语义），解除后退出
        set_suspend_bypass(False)
        self.s.setPause(True)
        done = threading.Event()

        def blocked():
            self.s.checkSuspend()
            done.set()

        th = threading.Thread(target=blocked, daemon=True)
        th.start()
        th.join(0.3)
        self.assertTrue(th.is_alive())              # 仍阻塞在挂起等待
        self.s.setPause(False)                      # 解除暂停释放
        self.assertTrue(done.wait(2))
        th.join(2)
        self.assertFalse(th.is_alive())

    def test_stop_not_exempted_under_bypass(self):
        # 停止不豁免：豁免只跳过挂起等待——令牌已取消时立即抛 ScriptStop
        # （任务停止中，API 观察快速失败而非等到解除暂停）
        set_suspend_bypass(True)
        self.s.setPause(True)
        self.s.token.cancel('x')
        with self.assertRaises(ScriptStop) as cm:
            self.s.checkSuspend()
        self.assertEqual(cm.exception.reason, 'x')

    def test_bypass_getter_roundtrip(self):
        # getter 往返：suspend_bypassed 反映 set_suspend_bypass 置位/复位
        self.assertFalse(suspend_bypassed())        # 初始未豁免
        set_suspend_bypass(True)
        self.assertTrue(suspend_bypassed())
        set_suspend_bypass(False)
        self.assertFalse(suspend_bypassed())

    def test_bypass_is_thread_local(self):
        # 线程独立：子线程的置位不回渗主线程（threading.local 各线程各值）
        seen = {}

        def probe():
            seen['initial'] = suspend_bypassed()    # 主线程未置位 → 子线程独立为 False
            set_suspend_bypass(True)                # 子线程内置位
            seen['after_set'] = suspend_bypassed()

        th = threading.Thread(target=probe, daemon=True)
        th.start()
        th.join(2)
        self.assertIs(seen['initial'], False)
        self.assertTrue(seen['after_set'])
        self.assertFalse(suspend_bypassed())        # 子线程的置位不回渗主线程


if __name__ == '__main__':
    unittest.main()
