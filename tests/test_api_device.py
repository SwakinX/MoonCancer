# coding: utf-8
"""设备连接生命周期工具测试（契约 §3.27）：connect 幂等建连 / disconnect 拒断与
force / reconnect 重建。全离线——scripts.device.controller 以 sys.modules 桩替换，
不触发真实模块导入的读盘副作用。"""
import pathlib
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

from api import tools                                          # noqa: E402
from api.errors import (DEVICE_NOT_READY, TASK_RUNNING,        # noqa: E402
                        ApiError)


def _item(v):
    return types.SimpleNamespace(value=v)


def _fake_cfg():
    return types.SimpleNamespace(device=_item('127.0.0.1:7555'),
                                 instanceID=_item(0), region=_item('CN'),
                                 simulatorType=_item('mumu'))


class _FakeDevice:
    """Device 桩：getDevice 新建设备并登记（复现真实实现回填 ctx.device 的行为）"""
    created = []

    @classmethod
    def getDevice(cls, cfg, auto_start=True):
        dev = types.SimpleNamespace(simulatorType=cfg.simulatorType.value,
                                    init=lambda: True, isInGame=lambda: None,
                                    _ce=None, touch=lambda *a, **k: None)
        cls.created.append(dev)
        return dev


def _ctx(running=False):
    resets = []
    ctx = types.SimpleNamespace(name='默认', cfg=_fake_cfg(), device=None,
                                is_running=running,
                                reset_device=lambda: resets.append(True))
    ctx._resets = resets
    return ctx


def _stub_device(fake):
    return mock.patch.dict(sys.modules, {'scripts.device.controller': fake})


class TestDeviceLifecycle(unittest.TestCase):

    def setUp(self):
        _FakeDevice.created.clear()
        p = _stub_device(types.SimpleNamespace(Device=_FakeDevice))
        p.start()
        self.addCleanup(p.stop)

    def test_connect_builds_and_reports(self):
        out = tools._tool_device_connect(_ctx())
        self.assertTrue(out['connected'])
        self.assertEqual(out['simulator_type'], 'mumu')
        self.assertEqual(out['region'], 'CN')
        self.assertIsNone(out['in_game'])                    # isInGame=None 宽容透传
        self.assertEqual(out['ce'], {'attached': False, 'pid': None})  # 只读现状不附加
        self.assertEqual(len(_FakeDevice.created), 1)

    def test_connect_failure_maps_device_not_ready(self):
        # getDevice 返回 None（配置缺值路径）→ DEVICE_NOT_READY（契约 §3.27/§1.4）
        none_dev = types.SimpleNamespace(getDevice=lambda cfg, auto_start=True: None)
        with _stub_device(none_dev):
            with self.assertRaises(ApiError) as cm:
                tools._tool_device_connect(_ctx())
        self.assertEqual(cm.exception.code, DEVICE_NOT_READY)

    def test_disconnect_refuses_running_then_force(self):
        ctx = _ctx(running=True)
        with self.assertRaises(ApiError) as cm:
            tools._tool_device_disconnect(ctx)
        self.assertEqual(cm.exception.code, TASK_RUNNING)
        self.assertEqual(ctx._resets, [])                    # 拒断路径不动连接
        out = tools._tool_device_disconnect(ctx, force=True)
        self.assertEqual(out, {'cfg': '默认', 'disconnected': True, 'stopped_task': True})
        self.assertEqual(ctx._resets, [True])

    def test_disconnect_idle_idempotent(self):
        ctx = _ctx()
        out = tools._tool_device_disconnect(ctx)
        self.assertEqual(out['stopped_task'], False)
        self.assertEqual(ctx._resets, [True])

    def test_failed_disconnect_cannot_report_success_or_reconnect(self):
        ctx = _ctx()
        ctx.reset_device = lambda: False
        for command in (tools._tool_device_disconnect, tools._tool_device_reconnect):
            with self.assertRaises(ApiError) as cm:
                command(ctx)
            self.assertEqual(cm.exception.code, DEVICE_NOT_READY)
        self.assertFalse(_FakeDevice.created)

    def test_reconnect_resets_then_rebuilds(self):
        ctx = _ctx(running=True)
        out = tools._tool_device_reconnect(ctx)
        self.assertTrue(out['connected'])
        self.assertTrue(out['stopped_task'])
        self.assertEqual(ctx._resets, [True])                # 断开（含停任务）
        self.assertEqual(len(_FakeDevice.created), 1)        # reset 后新建一次连接


class TestStaleTokenRefresh(unittest.TestCase):
    """任务结束后 ctx 残留已取消 StopToken → checkpoint
    （schedule.sleep/checkStop）令该配置全部 API 调用抛 ScriptStop。
    service 收尾换新令牌 + resolve_ctx 自愈（refresh_stale_token）保证恢复。"""

    def _ctx(self, running=False, cancelled=True):
        from scripts.task.cancellation import StopToken
        old = StopToken()
        if cancelled:
            old.cancel('End voluntarily')
        fresh = StopToken()
        ctx = types.SimpleNamespace(
            is_running=running, token=old,
            schedule=types.SimpleNamespace(new_token=lambda: fresh))
        return ctx, old, fresh

    def test_refresh_when_idle(self):
        from api import ctxbind
        ctx, _old, fresh = self._ctx(running=False)
        ctxbind.refresh_stale_token(ctx)
        self.assertIs(ctx.token, fresh)              # 已取消 + 空闲 → 换新

    def test_no_refresh_while_running(self):
        from api import ctxbind
        ctx, old, _fresh = self._ctx(running=True)   # 停止中（线程未退）不干预
        ctxbind.refresh_stale_token(ctx)
        self.assertIs(ctx.token, old)

    def test_no_refresh_when_fresh(self):
        from api import ctxbind
        ctx, old, _fresh = self._ctx(running=False, cancelled=False)
        ctxbind.refresh_stale_token(ctx)
        self.assertIs(ctx.token, old)                # 未取消不动


if __name__ == '__main__':
    unittest.main()
