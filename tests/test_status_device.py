# coding:utf-8
"""status device 段（契约 §3.1）——模拟器运行探测与附加进程快照测试。

status.device 段由以下部分组成：
- device.emulator：模拟器实例运行探测（_emulator_state，模块级 TTL 5s 缓存
  ——MuMu/雷电按实例探测是 MuMuManager/LDManager 子进程调用，status 为
  无鉴权高频轮询端点，不能裸调）；
- device.process：该配置附加的模拟器进程（ctx.ce_pid 实时校验存活与名字，
  来源标记 ce_pid_by → resolved_by，缺省 'attach'）；
- process 未解析且多开候选 >1 时附 candidates 歧义预警（单/零候选省载荷）。

全部离线：探测经 server._emulator_running 接缝打桩（真模块
scripts.device.controller 连带 device/nemu/ld 全家）；psutil.Process 打假
进程表（_attached_process 局部 import psutil，按属性 patch 即生效）；
common.config 以 sys.modules 桩替换（真实模块连带 PySide6/qfluentwidgets
与 common.logger 的 logs 目录副作用）。约定：sys.path 指向 MoonCancer 包目录。
"""
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

import psutil  # noqa: E402
from api import cheat as api_cheat  # noqa: E402
from api import server  # noqa: E402


class _Item:
    def __init__(self, v):
        self.value = v


def _cfg(sim='mumu', vm_name='MuMuVMMHeadless.exe'):
    """_emulator_state / _attached_process 的最小 cfg 替身"""
    return types.SimpleNamespace(region=_Item('CN'), simulatorType=_Item(sim),
                                 vmProcessName=_Item(vm_name))


def _fake_psutil_process(table):
    """psutil.Process 替身工厂：table = {pid: (name, create_time)}；
    缺 pid 抛 NoSuchProcess（进程已退出语义）"""
    class FakeProcess:
        def __init__(self, pid):
            if pid not in table:
                raise psutil.NoSuchProcess(pid)

            self._pid = pid

        def name(self):
            return table[self._pid][0]

        def create_time(self):
            return table[self._pid][1]

    return FakeProcess


# ==================== _emulator_state：TTL 缓存与探测分型 ====================

class TestEmulatorStateCache(unittest.TestCase):
    """_emulator_state：同 cfg 只探一次 / 过期重探 / 失败如实报 None"""

    def setUp(self):
        self.probes = []
        self.probe_result = False

        def fake_probe(cfg):
            self.probes.append(cfg)
            return self.probe_result

        p1 = patch.object(server, '_EMU_CACHE', {})          # 测试专用缓存（隔离串味）
        p1.start()
        self.addCleanup(p1.stop)
        p2 = patch.object(server, '_emulator_running', fake_probe)
        p2.start()
        self.addCleanup(p2.stop)

    def test_same_cfg_probes_once_within_ttl(self):
        cfg = _cfg()
        s1 = server._emulator_state('c1', cfg)
        s2 = server._emulator_state('c1', cfg)
        self.assertEqual(len(self.probes), 1)                # 5s TTL 内只探测一次
        self.assertEqual(s1, {'running': False, 'checked_by': 'instance'})
        self.assertEqual(s2, s1)

    def test_expired_cache_reprobes(self):
        server._emulator_state('c1', _cfg())
        ts, state = server._EMU_CACHE['c1']
        server._EMU_CACHE['c1'] = (ts - server._EMU_TTL - 0.1, state)   # 人为过期
        server._emulator_state('c1', _cfg())
        self.assertEqual(len(self.probes), 2)                # 过期后重探

    def test_checked_by_name_for_non_instance_sims(self):
        # 非 MuMu/雷电类型：按 vmProcessName 进程名匹配
        s = server._emulator_state('c1', _cfg(sim='other'))
        self.assertEqual(s, {'running': False, 'checked_by': 'name'})

    def test_probe_failure_reports_running_none_and_caches(self):
        # 探测异常 → running=None（未知≠未运行）；失败结果同样入缓存（失败期不裸调）
        def boom(cfg):
            self.probes.append(cfg)
            raise RuntimeError('manager 不在')

        p = patch.object(server, '_emulator_running', boom)
        p.start()
        self.addCleanup(p.stop)
        s1 = server._emulator_state('c1', _cfg())
        s2 = server._emulator_state('c1', _cfg())
        self.assertEqual(s1, {'running': None, 'checked_by': 'instance'})
        self.assertEqual(s2, s1)
        self.assertEqual(len(self.probes), 1)

    def test_probe_none_is_not_eaten_by_bool(self):
        # controller 失败语义可能返回 None：读端区分"确认未运行"与"探测失败"
        self.probe_result = None
        s = server._emulator_state('c1', _cfg())
        self.assertIsNone(s['running'])

    def test_bad_cfg_reports_running_none(self):
        # cfg 缺 simulatorType（桩环境常态）：读型即失败，不触探测
        s = server._emulator_state('c1', types.SimpleNamespace())
        self.assertEqual(s, {'running': None, 'checked_by': 'name'})
        self.assertEqual(self.probes, [])


# ==================== _attached_process：ce_pid 实时校验 ====================

class TestAttachedProcess(unittest.TestCase):
    """_attached_process：存活+名字匹配出契约形状；陈旧附加如实报 None"""

    def setUp(self):
        self.table = {111: ('MuMuVMMHeadless.exe', 1700000000.0),
                      222: ('Other.exe', 1700000001.0)}
        p = patch('psutil.Process', _fake_psutil_process(self.table))
        p.start()
        self.addCleanup(p.stop)

    @staticmethod
    def _ctx(pid=None, by='auto', with_by=True):
        ctx = types.SimpleNamespace(name='c1', cfg=_cfg())
        ctx.ce_pid = pid
        if with_by:
            ctx.ce_pid_by = by
        return ctx

    def test_alive_and_name_match(self):
        out = server._attached_process(self._ctx(111, 'pre_registered'))
        self.assertEqual(out, {'pid': 111, 'create_time': 1700000000.0,
                               'resolved_by': 'pre_registered'})

    def test_resolved_by_defaults_to_attach(self):
        # 上下文无 ce_pid_by（旧上下文/纯 init_engine 附加且未标记）→ 缺省 'attach'
        out = server._attached_process(self._ctx(111, with_by=False))
        self.assertEqual(out, {'pid': 111, 'create_time': 1700000000.0,
                               'resolved_by': 'attach'})

    def test_name_mismatch_stale_attach_none(self):
        # pid 存活但名字与 vmProcessName 不匹配（陈旧附加）：如实报 null
        self.assertIsNone(server._attached_process(self._ctx(222, 'auto')))

    def test_process_gone_none(self):
        # 进程已退出（模拟器重启换 pid 常态）：读端不清状态、报 null
        self.assertIsNone(server._attached_process(self._ctx(999, 'auto')))

    def test_no_ce_pid_none(self):
        self.assertIsNone(server._attached_process(self._ctx(None)))

    def test_ctx_without_ce_pid_attr_none(self):
        # FakeCtx 类替身无 ce_pid 属性（getattr 缺省）：不 500，报 null
        self.assertIsNone(server._attached_process(
            types.SimpleNamespace(name='c1', cfg=_cfg())))


# ==================== _configs_snapshot：device 段组装 ====================

class TestConfigsSnapshotDevice(unittest.TestCase):
    """device 段组装：process 有值不带 candidates / 多候选才带 / 无 ctx 走 build_config"""

    def setUp(self):
        self.candidates = []
        self.cand_calls = []

        def fake_candidates(ctx):
            self.cand_calls.append(ctx)
            return list(self.candidates)

        for target, attr, value in (
                (server, '_EMU_CACHE', {}),
                (server, '_emulator_running', lambda cfg: False),
                (api_cheat, '_pid_candidates', fake_candidates)):
            p = patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)

    def _patch_names(self, ctx_map):
        for target, attr, value in (
                (server, '_config_names', lambda: list(ctx_map)),
                (server, '_get_context', lambda name: ctx_map.get(name))):
            p = patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)

    @staticmethod
    def _ctx(pid=None, by='auto'):
        ctx = types.SimpleNamespace(
            name='c1', cfg=_cfg(), is_running=False,
            schedule=types.SimpleNamespace(isPaused=lambda: False),
            fuse=types.SimpleNamespace(value=0, max=300, _suspended=False),
            task_manager=types.SimpleNamespace(current_task=None),
            device=None)
        ctx.ce_pid = pid
        ctx.ce_pid_by = by
        return ctx

    def _device_of(self):
        return server._configs_snapshot()[0]['device']

    def test_process_present_suppresses_candidates(self):
        # 已附加（process 有值）：不带 candidates（pid 已定，省载荷）
        ctx = self._ctx(111, 'auto')
        self._patch_names({'c1': ctx})
        with patch('psutil.Process', _fake_psutil_process(
                {111: ('MuMuVMMHeadless.exe', 1700000000.0)})):
            device = self._device_of()
        self.assertEqual(device['process'],
                         {'pid': 111, 'create_time': 1700000000.0,
                          'resolved_by': 'auto'})
        self.assertNotIn('candidates', device)
        self.assertEqual(self.cand_calls, [])                # 候选清单根本不调

    def test_process_none_multi_candidates_included(self):
        # 未附加 + 多开候选 >1：附 candidates 歧义预警
        self.candidates = [{'pid': 101, 'start': '12:00:00', 'owner': None,
                            'last_used': None, 'enabled': True},
                           {'pid': 102, 'start': '12:00:05', 'owner': None,
                            'last_used': None, 'enabled': True}]
        self._patch_names({'c1': self._ctx(None)})
        device = self._device_of()
        self.assertIsNone(device['process'])
        self.assertEqual(device['candidates'], self.candidates)
        self.assertEqual(device['emulator'],
                         {'running': False, 'checked_by': 'instance'})

    def test_single_candidate_omitted(self):
        # 单候选：无歧义，省载荷不带 candidates（清单照常枚举，只是不进载荷）
        self.candidates = [{'pid': 101, 'start': '12:00:00', 'owner': None,
                            'last_used': None, 'enabled': True}]
        ctx = self._ctx(None)
        self._patch_names({'c1': ctx})
        device = self._device_of()
        self.assertNotIn('candidates', device)
        self.assertEqual(self.cand_calls, [ctx])

    def test_zero_candidates_omitted(self):
        self._patch_names({'c1': self._ctx(None)})
        device = self._device_of()
        self.assertNotIn('candidates', device)

    def test_device_keys_exact_shape(self):
        # status.device 键集合锁定
        self._patch_names({'c1': self._ctx(None)})
        device = self._device_of()
        self.assertEqual(set(device), {'connected', 'simulator_type',
                                       'emulator', 'process'})

    def test_no_ctx_uses_build_config_for_emulator(self):
        # 无上下文：emu_cfg 取 build_config 读盘结果（探测按其 simulatorType 分型）
        seen = []

        def fake_probe(cfg):
            seen.append(cfg)
            return False

        stub = types.SimpleNamespace(
            build_config=lambda name, *, strict=False: types.SimpleNamespace(
                region=_Item('JP'), simulatorType=_Item('leidian14')))
        self._patch_names({'c1': None})
        p1 = patch.dict(sys.modules, {'common.config': stub})
        p1.start()
        self.addCleanup(p1.stop)
        p2 = patch.object(server, '_emulator_running', fake_probe)
        p2.start()
        self.addCleanup(p2.stop)
        device = self._device_of()
        self.assertEqual(device['simulator_type'], 'leidian14')
        self.assertEqual(device['emulator'],
                         {'running': False, 'checked_by': 'instance'})
        self.assertIsNone(device['process'])
        self.assertNotIn('candidates', device)               # ctx 为 None 不调候选
        self.assertEqual(len(seen), 1)                       # build_config 结果流入探测
        self.assertEqual(seen[0].simulatorType.value, 'leidian14')


if __name__ == '__main__':
    unittest.main()
