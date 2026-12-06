# coding:utf-8
"""多开进程预选（pid 预登记 + 候选清单）测试。

B（多开预选）：
- cheat_status 未附加时 candidates 结构（枚举/占用/历史使用接缝假数据；
  start 为本地 HH:MM:SS）；已附加时 candidates 空数组；cfg 缺失降级空；
- device/connect pid 校验（类型 / 不存在 / 名字不匹配 / 被他人占用 /
  合法 → ctx.ce_pid 登记 + pid_claimed）；
- _select_emulator_pid_impl 预登记命中直接选（不弹窗、日志含"预登记"）
  与失效降级两路（不在候选集 / 被他人占用 → warning 后走正常流程）。

全部离线：scripts.battle.cheat 真模块的顶层导入连带 common.logger 的
../logs 目录副作用（CWD 相对、仓库外）——setUpClass 以 sys.modules 桩替换
common.logger / scripts.notify 后导入；枚举/占用/进程表以接缝 patch 注入
假数据，不触真实进程。约定：sys.path 指向 MoonCancer 包目录。
"""
import contextlib
import importlib
import logging
import pathlib
import re
import sys
import threading
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

import psutil  # noqa: E402
from api import cheat as api_cheat  # noqa: E402
from api import confirm, ctxbind, errors, events, plans, registry, server, tools  # noqa: E402
from api.errors import ApiError  # noqa: E402
from scripts.task.cancellation import StopKind  # noqa: E402  轻量（仅 stdlib）


# ==================== 假对象 ====================

class _Item:
    def __init__(self, v):
        self.value = v


def _fake_proc(pid, name='MuMuVMMHeadless.exe', create_time=1700000000.0):
    """psutil Process 替身（_enumerate_candidates 约定：pid + info['name'] + create_time()）"""
    return types.SimpleNamespace(pid=pid, info={'pid': pid, 'name': name},
                                 create_time=lambda: create_time)


# ==================== B: cheat_status candidates ====================

class TestCheatStatusCandidates(unittest.TestCase):
    """cheat_status 的 candidates 字段（未附加=候选清单 / 已附加=空数组）"""

    def setUp(self):
        self.enum_return = []
        self.occupied = {}
        self.recent = {}
        # 三接缝假数据（api_cheat 的薄封装直接打桩——不触真模块导入副作用）
        for target, attr, value in (
                (api_cheat, '_enum_candidates', lambda name: list(self.enum_return)),
                (api_cheat, '_occupied_pids', lambda: dict(self.occupied)),
                (api_cheat, '_recently_used_pids', lambda: dict(self.recent))):
            p = patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)

    def _ctx(self, device=None, cfg=True):
        kw = {'device': device}
        if cfg:
            kw['cfg'] = types.SimpleNamespace(
                vmProcessName=_Item('MuMuVMMHeadless.exe'))
        return types.SimpleNamespace(name='默认', **kw)

    def test_candidates_structure_when_not_attached(self):
        self.enum_return = [_fake_proc(101), _fake_proc(102)]
        self.occupied = {101: '别人'}                       # 运行中占用
        self.recent = {102: '默认'}                         # 历史使用（信息性）
        out = api_cheat._tool_cheat_status(self._ctx())
        self.assertFalse(out['attached'])
        self.assertEqual(len(out['candidates']), 2)
        c101, c102 = out['candidates']
        self.assertEqual(set(c101), {'pid', 'start', 'owner', 'last_used', 'enabled'})
        self.assertEqual(c101['pid'], 101)
        self.assertEqual(c101['owner'], '别人')             # 被哪个配置占用
        self.assertFalse(c101['enabled'])                   # 被他人占用 → 禁选
        self.assertIsNone(c101['last_used'])
        self.assertEqual(c102['owner'], None)
        self.assertEqual(c102['last_used'], '默认')
        self.assertTrue(c102['enabled'])                    # owner 为空或为自己
        self.assertRegex(c102['start'], r'^\d{2}:\d{2}:\d{2}$')   # 本地时间 HH:MM:SS

    def test_candidates_own_occupancy_enabled(self):
        # 自己占用（own ctx 运行中重复查询）：enabled=True（owner 为自己）
        self.enum_return = [_fake_proc(101)]
        self.occupied = {101: '默认'}
        out = api_cheat._tool_cheat_status(self._ctx())
        self.assertTrue(out['candidates'][0]['enabled'])
        self.assertEqual(out['candidates'][0]['owner'], '默认')

    def test_candidates_empty_when_attached(self):
        # 已附加：pid 已定 → candidates 空数组
        ce = types.SimpleNamespace(pm=types.SimpleNamespace(process_id=4321),
                                   is_pymem_valid=lambda: True,
                                   _found={'1': [1]},
                                   _stored_addresses=lambda: {})
        dev = types.SimpleNamespace(_ce=ce)
        self.enum_return = [_fake_proc(101)]                # 即使有候选也置空
        out = api_cheat._tool_cheat_status(self._ctx(device=dev))
        self.assertTrue(out['attached'])
        self.assertEqual(out['pid'], 4321)
        self.assertEqual(out['candidates'], [])

    def test_candidates_missing_cfg_degrades_empty(self):
        # ctx 无 cfg（桩环境常态）：观察层不 500，安全降级空清单
        out = api_cheat._tool_cheat_status(self._ctx(cfg=False))
        self.assertFalse(out['attached'])
        self.assertEqual(out['candidates'], [])


# ==================== B: device_connect pid 预登记 ====================

class TestDeviceConnectPid(unittest.TestCase):
    """device_connect 的 pid 预登记：类型校验 + 校验四路 + 合法登记"""

    def setUp(self):
        # 假进程表：111=同名模拟器进程、222=异名进程、999=不存在
        self.processes = {111: 'MuMuVMMHeadless.exe', 222: 'Other.exe'}
        real_psutil = psutil

        class FakeProcess:
            processes = self.processes

            def __init__(self, pid):
                if pid not in self.processes:
                    raise real_psutil.NoSuchProcess(pid)
                self._pid = pid

            def name(self):
                return self.processes[self._pid]

        p1 = patch('psutil.Process', FakeProcess)
        p1.start()
        self.addCleanup(p1.stop)
        self.owners = {}                                    # pid → 运行中占用配置名
        p2 = patch.object(api_cheat, '_occupied_pid_owner',
                          lambda pid: self.owners.get(pid))
        p2.start()
        self.addCleanup(p2.stop)
        p3 = patch.object(api_cheat, '_pid_candidates',
                          lambda ctx: [{'pid': 111, 'start': '12:00:00',
                                        'owner': None, 'last_used': None,
                                        'enabled': True}])   # detail 候选清单占位
        p3.start()
        self.addCleanup(p3.stop)
        # 接缝：不打桩则 _claim_pid 真实导入 scripts.battle.cheat
        # （连带 pymem 与真实 common.logger，后者有 ../logs 目录副作用）
        self.answers = []
        p5 = patch.object(api_cheat, '_answer_pending_select',
                          lambda cfg, pid: self.answers.append((cfg, pid)) or False)
        p5.start()
        self.addCleanup(p5.stop)
        self.dev = types.SimpleNamespace(simulatorType='mumu', isInGame=lambda: None,
                                         _ce=None, init=lambda: True)
        p4 = patch.object(tools, '_device_for', lambda ctx: self.dev)
        p4.start()
        self.addCleanup(p4.stop)

    def _ctx(self):
        cfg = types.SimpleNamespace(
            vmProcessName=_Item('MuMuVMMHeadless.exe'), device=_Item('127.0.0.1:7555'),
            instanceID=_Item(0), region=_Item('CN'))
        ctx = types.SimpleNamespace(name='默认', cfg=cfg, device=None)
        ctx.ce_pid = None
        return ctx

    def test_pid_type_validation(self):
        # pid 非法类型（bool 不作 int）：400 且不登记
        for bad in ('111', True, 1.5, [111]):
            ctx = self._ctx()
            with self.assertRaises(ApiError) as cm:
                tools._tool_device_connect(ctx, pid=bad)
            err = cm.exception
            self.assertEqual((err.code, err.http_status), (errors.VALIDATION, 400), bad)
            self.assertEqual(err.detail.get('pid'), bad)
            self.assertIsNone(ctx.ce_pid)

    def test_pid_process_not_found(self):
        # 进程不存在（模拟器重启后旧 pid 失效常态）：400 + detail 带候选清单
        ctx = self._ctx()
        with self.assertRaises(ApiError) as cm:
            tools._tool_device_connect(ctx, pid=999)
        err = cm.exception
        self.assertEqual((err.code, err.http_status), (errors.VALIDATION, 400))
        self.assertEqual(err.detail.get('pid'), 999)
        self.assertEqual(err.detail.get('candidates'),
                         [{'pid': 111, 'start': '12:00:00', 'owner': None,
                           'last_used': None, 'enabled': True}])
        self.assertIsNone(ctx.ce_pid)

    def test_pid_name_mismatch(self):
        # 进程名与 cfg.vmProcessName 不一致：400（防预登记到别的配置要附加的进程）
        ctx = self._ctx()
        with self.assertRaises(ApiError) as cm:
            tools._tool_device_connect(ctx, pid=222)
        err = cm.exception
        self.assertEqual(err.code, errors.VALIDATION)
        self.assertEqual(err.detail.get('name'), 'Other.exe')
        self.assertEqual(err.detail.get('expected'), 'MuMuVMMHeadless.exe')
        self.assertIsNone(ctx.ce_pid)

    def test_pid_occupied_by_other(self):
        # 被其他配置占用（其任务运行中）：400 + detail 带占用方
        ctx = self._ctx()
        self.owners = {111: '别人'}
        with self.assertRaises(ApiError) as cm:
            tools._tool_device_connect(ctx, pid=111)
        err = cm.exception
        self.assertEqual(err.code, errors.VALIDATION)
        self.assertEqual(err.detail.get('owner'), '别人')
        self.assertIsNone(ctx.ce_pid)                       # 校验失败不登记

    def test_pid_valid_claims_and_reports(self):
        # 合法：ctx.ce_pid 登记（预登记占用标记）+ 来源标记 + 响应带 pid_claimed
        ctx = self._ctx()
        out = tools._tool_device_connect(ctx, pid=111)
        self.assertEqual(ctx.ce_pid, 111)
        self.assertEqual(ctx.ce_pid_by, 'pre_registered')   # status resolved_by 读端
        self.assertTrue(out['pid_claimed'])
        self.assertTrue(out['connected'])
        self.assertEqual(out['ce'], {'attached': False, 'pid': None})
        self.assertFalse(out['dialog_answered'])              # 无待应答弹窗：仅预登记
        self.assertEqual(self.answers, [('默认', 111)])        # 仍会尝试代答（幂等）

    def test_no_pid_keeps_claim_false(self):
        # 不带 pid：原连接语义不变，pid_claimed=False、不动 ce_pid
        ctx = self._ctx()
        out = tools._tool_device_connect(ctx)
        self.assertFalse(out['pid_claimed'])
        self.assertFalse(out['dialog_answered'])
        self.assertEqual(self.answers, [])                    # 未预登记则不尝试代答
        self.assertIsNone(ctx.ce_pid)

    def test_pid_self_occupied_allowed(self):
        # 自己占用允许（重复 connect 幂等）
        ctx = self._ctx()
        ctx.ce_pid = 111
        self.owners = {111: '默认'}
        out = tools._tool_device_connect(ctx, pid=111)
        self.assertTrue(out['pid_claimed'])
        self.assertEqual(ctx.ce_pid, 111)


# ==================== B: 进程选择流程的预登记命中/降级 ====================

def _import_cheat_with_stubs():
    """在 common.logger / scripts.notify 桩下导入 scripts.battle.cheat 真模块。

    真模块顶层导入连带 common.logger 的 ../logs 目录副作用（CWD 相对、仓库外）
    与 scripts.notify 的 UI 依赖——不在桩下导入会污染仓库外目录。返回
    (patches, module)：patches 须保持到类结束（patch.dict 退出会把期间新导入
    的模块移出 sys.modules，提前停止后按名导入会拿到另一个模块对象）。
    每个测试类各自调用（不依赖"已被别的类导入并缓存"——单独运行时不成立）。"""
    stub_logger = types.SimpleNamespace(
        get_logger=lambda name: logging.getLogger('MC.' + name),
        add_context_handler=lambda *a, **k: None,
        remove_context_handler=lambda *a, **k: None,
        log_dir='', safe_config_name=lambda n: n)
    # ui_call 桩直调 fn（不模拟中断；中断/代答路径由各测试类自行 patch）
    stub_notify = types.SimpleNamespace(
        ui_call=lambda fn, timeout=None, interrupt=None, interval=0.2: fn(),
        set_content=lambda *a, **k: None,
        tray_notify=lambda *a, **k: None)
    patches = patch.dict(sys.modules, {'common.logger': stub_logger,
                                       'scripts.notify': stub_notify})
    patches.start()
    return patches, importlib.import_module('scripts.battle.cheat')


class TestSelectEmulatorPidPreRegistered(unittest.TestCase):
    """_select_emulator_pid_impl 的预登记命中与失效降级（真模块 + 接缝假数据）"""

    @classmethod
    def setUpClass(cls):
        cls._patches, cheat_mod = _import_cheat_with_stubs()
        cls.cheat = cheat_mod

    @classmethod
    def tearDownClass(cls):
        cls._patches.stop()

    def setUp(self):
        self.enum = []
        self.occupied = {}
        self.last_used = {}
        self.dialog_calls = []

        def fake_enum(name):
            return list(self.enum)

        def fake_dialog(entries, config_name=None, on_created=None):
            self.dialog_calls.append((entries, config_name))
            return None

        # 选择流程的四个依赖全部打在 cheat 模块命名空间（模块内 from-import 的
        # 绑定按模块属性查找，patch.object 即生效）
        for target, attr, value in (
                (self.cheat, '_enumerate_candidates', fake_enum),
                (self.cheat, 'occupied_pids', lambda: dict(self.occupied)),
                (self.cheat, 'recently_used_pids', lambda: dict(self.last_used)),
                (self.cheat, '_process_select_dialog', fake_dialog)):
            p = patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)

    def _ctx(self, ce_pid=None, ce_pid_by='pre_registered'):
        cfg = types.SimpleNamespace(vmProcessName=_Item('MuMuVMMHeadless.exe'),
                                    connectionTimeout=_Item(30))
        ctx = types.SimpleNamespace(name='默认', cfg=cfg)
        if ce_pid is not None:
            ctx.ce_pid = ce_pid
            ctx.ce_pid_by = ce_pid_by   # 仅显式预登记按预登记命中（残留另论）
        return ctx

    def test_pre_registered_pid_hit_claims_directly(self):
        # 多空闲 + 预登记 pid 在候选集且未被他人占用 → 直接选定，不弹窗
        self.enum = [_fake_proc(101), _fake_proc(102)]
        ctx = self._ctx(ce_pid=102)
        with self.assertLogs('MC.Cheat', level='INFO') as cm:
            pid = self.cheat._select_emulator_pid(ctx)
        self.assertEqual(pid, 102)
        self.assertEqual(ctx.ce_pid, 102)                   # _claim 登记
        self.assertEqual(ctx.ce_pid_by, 'pre_registered')   # 来源：命中预登记
        self.assertEqual(self.dialog_calls, [])             # 全程无弹窗
        self.assertTrue(any('预登记' in m for m in cm.output))

    def test_pre_registered_pid_own_occupancy_hits(self):
        # 自己占用（ce_pid 重复预登记/旧附加残留同 pid）：照常命中
        self.enum = [_fake_proc(101), _fake_proc(102)]
        self.occupied = {102: '默认'}
        ctx = self._ctx(ce_pid=102)
        pid = self.cheat._select_emulator_pid(ctx)
        self.assertEqual(pid, 102)
        self.assertEqual(self.dialog_calls, [])

    def test_pre_registered_pid_gone_falls_back_to_single_candidate(self):
        # 预登记 pid 已不在候选集（模拟器重启换 pid 常态）：warning 后走正常流程
        self.enum = [_fake_proc(101)]                       # 单候选直选
        ctx = self._ctx(ce_pid=999)
        with self.assertLogs('MC.Cheat', level='WARNING') as cm:
            pid = self.cheat._select_emulator_pid(ctx)
        self.assertEqual(pid, 101)
        self.assertEqual(ctx.ce_pid_by, 'auto')             # 来源：单候选直选
        self.assertEqual(self.dialog_calls, [])
        self.assertTrue(any('预登记' in m and '失效' in m for m in cm.output))

    def test_pre_registered_pid_taken_falls_back_to_free_selection(self):
        # 预登记 pid 已被其他配置占用：warning 降级 → 唯一空闲（101）直选，不弹窗
        self.enum = [_fake_proc(101), _fake_proc(102)]
        self.occupied = {102: '别人'}
        ctx = self._ctx(ce_pid=102)
        with self.assertLogs('MC.Cheat', level='WARNING') as cm:
            pid = self.cheat._select_emulator_pid(ctx)
        self.assertEqual(pid, 101)                          # 唯一空闲直选
        self.assertEqual(ctx.ce_pid, 101)
        self.assertEqual(ctx.ce_pid_by, 'auto')             # 来源：唯一空闲直选
        self.assertEqual(self.dialog_calls, [])
        self.assertTrue(any('预登记' in m and '失效' in m for m in cm.output))

    def test_no_pre_registration_unchanged_behavior(self):
        # 无预登记（ce_pid 为空）：原行为不变——多空闲需弹窗选择
        self.enum = [_fake_proc(101), _fake_proc(102)]
        ctx = self._ctx()
        with self.assertRaises(self.cheat.ScriptStop):      # stub ui_call → 弹窗返回 None → 取消
            self.cheat._select_emulator_pid(ctx)
        self.assertEqual(len(self.dialog_calls), 1)         # 弹窗被调用一次
        self.assertEqual(self.dialog_calls[0][1], '默认')   # config_name 传入

    def test_dialog_selection_claims_with_dialog_source(self):
        # 弹窗选择路径：来源标记 'dialog'（status device.process.resolved_by 读端）
        self.enum = [_fake_proc(101), _fake_proc(102)]
        ctx = self._ctx()
        with patch.object(self.cheat, '_process_select_dialog',
                          lambda entries, config_name=None, on_created=None: 102):
            pid = self.cheat._select_emulator_pid(ctx)
        self.assertEqual(pid, 102)
        self.assertEqual(ctx.ce_pid, 102)
        self.assertEqual(ctx.ce_pid_by, 'dialog')

    # ---- 按实例号解析 / 归属判定顺序 / API 驱动不弹人工窗 ----

    def _vm(self, pid, instance):
        """带 MuMu 实例号命令行的 VM 进程替身（格式实测自 MuMu 12：
        --comment MuMuPlayer-12.0-<N> --startvm <uuid>-00000000000<N>）"""
        p = _fake_proc(pid)
        p.cmdline = lambda: [r'C:\Program Files\MuMuVMMVbox\Hypervisor\MuMuVMMHeadless.exe',
                             '--comment', f'MuMuPlayer-12.0-{instance}',
                             '--startvm', f'd6b3f881-8b1a-5a5d-1000-{instance:012X}',
                             '--vrde', 'config']
        return p

    def _ctx_inst(self, instance, ce_pid=None, ce_pid_by='pre_registered',
                  sim='mumu', source=None):
        ctx = self._ctx(ce_pid=ce_pid, ce_pid_by=ce_pid_by)
        ctx.cfg.simulatorType = _Item(sim)
        ctx.cfg.instanceID = _Item(instance)
        if source is not None:
            ctx.task_source = source
        return ctx

    def test_instance_resolution_direct_attach(self):
        # 多开两个实例：配置绑定实例 1 → 直接解析到其 VM 进程，不弹窗不预登记
        self.enum = [self._vm(101, 0), self._vm(102, 1)]
        ctx = self._ctx_inst(1)
        pid = self.cheat._select_emulator_pid(ctx)
        self.assertEqual((pid, ctx.ce_pid_by), (102, 'cmdline'))
        self.assertEqual(self.dialog_calls, [])

    def test_instance_resolution_beats_stale_residue(self):
        # 残留来自上一轮的弹窗/直选，可能与配置当前绑定的实例不符：实例解析优先
        self.enum = [self._vm(101, 0), self._vm(102, 1)]
        ctx = self._ctx_inst(1, ce_pid=101, ce_pid_by='dialog')
        pid = self.cheat._select_emulator_pid(ctx)
        self.assertEqual((pid, ctx.ce_pid_by), (102, 'cmdline'))

    def test_explicit_pre_registration_beats_instance_resolution(self):
        # 显式预登记是最强的意图表达：优先于实例解析
        self.enum = [self._vm(101, 0), self._vm(102, 1)]
        ctx = self._ctx_inst(1, ce_pid=101)              # ce_pid_by='pre_registered'
        pid = self.cheat._select_emulator_pid(ctx)
        self.assertEqual((pid, ctx.ce_pid_by), (101, 'pre_registered'))

    def test_instance_resolved_but_occupied_falls_back(self):
        # 解析到的进程被其他配置占用：如实落回占用流程 → 唯一空闲（101）直选
        self.enum = [self._vm(101, 0), self._vm(102, 1)]
        self.occupied = {102: '别人'}
        ctx = self._ctx_inst(1)
        pid = self.cheat._select_emulator_pid(ctx)
        self.assertEqual((pid, ctx.ce_pid_by), (101, 'auto'))

    def test_residue_reused_when_instance_unresolvable(self):
        # 非 MuMu（命令行格式未验证）不按实例解析：上次附加的进程仍空闲则沿用
        self.enum = [self._vm(101, 0), self._vm(102, 1)]
        ctx = self._ctx_inst(1, ce_pid=101, ce_pid_by='auto', sim='leidian')
        pid = self.cheat._select_emulator_pid(ctx)
        self.assertEqual((pid, ctx.ce_pid_by), (101, 'sticky'))

    def test_residue_occupied_by_other_not_reused(self):
        self.enum = [self._vm(101, 0), self._vm(102, 1)]
        self.occupied = {101: '别人'}
        ctx = self._ctx_inst(1, ce_pid=101, ce_pid_by='auto', sim='leidian')
        pid = self.cheat._select_emulator_pid(ctx)
        self.assertEqual((pid, ctx.ce_pid_by), (102, 'auto'))

    def test_vm_instance_index_parsing(self):
        idx = self.cheat._vm_instance_index

        def proc(cmd, fail=False):
            return types.SimpleNamespace(cmdline=(lambda: (_ for _ in ()).throw(OSError('denied')))
                                         if fail else (lambda: cmd))
        base = [r'X\MuMuVMMHeadless.exe']
        self.assertEqual(idx(proc(base + ['--comment', 'MuMuPlayer-12.0-3', '--vrde', 'config']), 'mumu'), 3)
        self.assertEqual(idx(proc(base + ['--comment', 'MuMuPlayer-3']), 'mumu_global'), 3)
        # --comment 不可识别时回退 --startvm 尾段
        self.assertEqual(idx(proc(base + ['--comment', 'leidian0', '--startvm',
                                         'd6b3f881-8b1a-5a5d-1000-000000000002']), 'mumu'), 2)
        self.assertIsNone(idx(proc(base + ['--comment', 'whatever']), 'mumu'))            # 无可用依据
        self.assertIsNone(idx(proc(base), 'mumu'))                                        # 无实例标记
        # 雷电：Ld9BoxHeadless --comment leidian<N> 即安装内实例号；
        # startvm 尾段恒 000000000000 不作回退；无 leidian<N> 注记不猜
        self.assertEqual(idx(proc([r'X\Ld9BoxHeadless.exe', '--comment', 'leidian0',
                                   '--startvm', '20160302-aaaa-aaaa-5113-000000000000']),
                             'leidian'), 0)
        self.assertEqual(idx(proc([r'X\Ld9BoxHeadless.exe', '--comment', 'leidian14',
                                   '--startvm', 'g']), 'leidian14'), 14)
        self.assertIsNone(idx(proc([r'X\Ld9BoxHeadless.exe', '--comment', 'MuMuPlayer-12.0-1']), 'leidian'))  # 无 leidian<N> 注记不猜
        self.assertIsNone(idx(proc('not-a-list'), 'mumu'))
        self.assertIsNone(idx(proc(base, fail=True), 'mumu'))                             # 不可读

    # ---- 第二条依据：监听配置 ADB 端口的候选进程（与命令行无关） ----

    def _net(self, listeners):
        """psutil.net_connections 桩：listeners=[(pid, port), …] 为 LISTEN 表"""
        conns = [types.SimpleNamespace(pid=pid, status=psutil.CONN_LISTEN,
                                       laddr=types.SimpleNamespace(ip='127.0.0.1', port=port))
                 for pid, port in listeners]
        return patch.object(psutil, 'net_connections', lambda kind: list(conns))

    def _ctx_adb(self, instance, device, sim='mumu'):
        ctx = self._ctx_inst(instance, sim=sim)
        ctx.cfg.device = _Item(device)
        return ctx

    def test_adb_port_resolves_when_cmdline_unresolvable(self):
        # 命令行依据不可用（非 MuMu）时，监听配置 ADB 端口的候选即目标进程
        self.enum = [self._vm(101, 0), self._vm(102, 1)]
        ctx = self._ctx_adb(1, '127.0.0.1:16416', sim='leidian')
        with self._net([(102, 16416), (999, 16384)]):
            pid = self.cheat._select_emulator_pid(ctx)
        self.assertEqual((pid, ctx.ce_pid_by), (102, 'adb_port'))
        self.assertEqual(self.dialog_calls, [])

    def test_both_links_agree_reports_cmdline(self):
        # 两条依据指向同一进程：采用，来源记 cmdline（链序在前）
        self.enum = [self._vm(101, 0), self._vm(102, 1)]
        ctx = self._ctx_adb(1, '127.0.0.1:16416')
        with self._net([(102, 16416)]):
            pid = self.cheat._select_emulator_pid(ctx)
        self.assertEqual((pid, ctx.ce_pid_by), (102, 'cmdline'))

    def test_adb_port_conflict_with_cmdline_not_resolved(self):
        # 配置 instance_id 与 device 指向不同实例（改绑后没同步）：不猜，落到后续流程
        self.enum = [self._vm(101, 0), self._vm(102, 1)]
        ctx = self._ctx_adb(1, '127.0.0.1:16384')          # device 却是实例 0 的端口
        with self._net([(101, 16384)]), \
                self.assertLogs('MC.Cheat', level='WARNING') as cm, \
                self.assertRaises(self.cheat.ScriptStop):  # 人工弹窗被桩取消
            self.cheat._select_emulator_pid(ctx)
        self.assertTrue(any('不一致' in m for m in cm.output))
        self.assertEqual(len(self.dialog_calls), 1)        # 未被自动选定

    def test_adb_listener_outside_candidates_ignored(self):
        # 端口由非候选进程监听（别的模拟器由服务进程代持端口）：该依据落空
        self.enum = [self._vm(101, 0), self._vm(102, 1)]
        ctx = self._ctx_adb(1, '127.0.0.1:16416', sim='leidian')
        with self._net([(999, 16416)]), self.assertRaises(self.cheat.ScriptStop):
            self.cheat._select_emulator_pid(ctx)
        self.assertEqual(len(self.dialog_calls), 1)

    def test_adb_query_failure_keeps_cmdline_link(self):
        # psutil.net_connections 不可用（个别平台/权限）：跳过该依据，命令行照常
        self.enum = [self._vm(101, 0), self._vm(102, 1)]
        ctx = self._ctx_adb(1, '127.0.0.1:16416')

        def boom(kind):
            raise OSError('not supported on this platform')
        with patch.object(psutil, 'net_connections', boom):
            pid = self.cheat._select_emulator_pid(ctx)
        self.assertEqual((pid, ctx.ce_pid_by), (102, 'cmdline'))

    def test_device_without_port_skips_adb_link(self):
        # ADB 地址不带端口（emulator-5554）：不查端口；命令行依据照常
        self.enum = [self._vm(101, 0), self._vm(102, 1)]
        ctx = self._ctx_adb(1, 'emulator-5554')

        def unexpected(kind):
            raise AssertionError('不应查询端口监听')
        with patch.object(psutil, 'net_connections', unexpected):
            pid = self.cheat._select_emulator_pid(ctx)
        self.assertEqual((pid, ctx.ce_pid_by), (102, 'cmdline'))

    def _api_flow(self, ctx, api_thread):
        """API 驱动下的歧义处理：返回 (ScriptStop, 令牌置位记录)"""
        stops = []
        fake_schedule = types.SimpleNamespace(
            stop=lambda msg, kind=None: stops.append((msg, kind)))
        with patch.object(self.cheat, 'schedule', fake_schedule), \
                patch.object(self.cheat, 'in_api_thread', lambda: api_thread), \
                self.assertRaises(self.cheat.ScriptStop) as cm:
            self.cheat._select_emulator_pid(ctx)
        return cm.exception, stops

    def test_api_task_source_stops_with_candidates(self):
        # /task/start 提交的任务遇到进程歧义：不弹窗，先置令牌再抛（kind 经令牌进终态）
        self.enum = [_fake_proc(101), _fake_proc(102)]
        ctx = self._ctx_inst(1, source='api', sim='other')
        exc, stops = self._api_flow(ctx, api_thread=False)
        self.assertIs(exc.kind, StopKind.CE_AMBIGUOUS)
        self.assertEqual(stops, [(exc.reason, StopKind.CE_AMBIGUOUS)])
        self.assertEqual(self.dialog_calls, [])                # 全程不弹人工窗
        cands = ctx.last_attach_ambiguous['candidates']
        self.assertEqual([c['pid'] for c in cands], [101, 102])
        self.assertTrue(all(c['enabled'] for c in cands))
        self.assertIn('102', exc.reason)                       # 原因文本自带候选
        self.assertIn('/device/connect', exc.reason)           # 与处置指引

    def test_api_thread_stops_without_touching_token(self):
        # API 调用线程（空闲配置直接调 cheat）：只带候选抛出，不动任务令牌
        self.enum = [_fake_proc(101), _fake_proc(102)]
        ctx = self._ctx_inst(1, source='api')
        exc, stops = self._api_flow(ctx, api_thread=True)
        self.assertIs(exc.kind, StopKind.CE_AMBIGUOUS)
        self.assertEqual(stops, [])                            # 未置令牌
        self.assertEqual([c['pid'] for c in ctx.last_attach_ambiguous['candidates']], [101, 102])

    def test_ui_source_keeps_dialog(self):
        # 界面启动的任务保持人工选择窗（有人在场）
        self.enum = [_fake_proc(101), _fake_proc(102)]
        ctx = self._ctx()
        ctx.task_source = 'ui'
        with self.assertRaises(self.cheat.ScriptStop) as cm:   # 桩弹窗返回 None → 取消
            self.cheat._select_emulator_pid(ctx)
        self.assertIs(cm.exception.kind, StopKind.GENERIC)
        self.assertEqual(len(self.dialog_calls), 1)
        self.assertIsNone(getattr(ctx, 'last_attach_ambiguous', None))

    # ---- init_engine 附加成功的来源标记（cheat.py 'attach' 落源） ----

    def _fresh_engine(self, ctx):
        """绕过 __init__ 的手工引擎实例（init_engine 直测：不打真 Pymem/地址缓存）"""
        ce = self.cheat.CheatEngine.__new__(self.cheat.CheatEngine)
        ce._lock = threading.RLock()
        ce._apendLock = threading.Lock()
        ce._patterns = {}
        ce._found = {}
        ce._failure = []
        ce._ctx = ctx
        ce._cfg = ctx.cfg
        ce._pid = 123
        ce.pm = None
        return ce

    def _init_engine(self, ctx):
        ce = self._fresh_engine(ctx)
        with patch.object(self.cheat, 'Pymem',
                          lambda pid: types.SimpleNamespace(process_id=pid)), \
                patch.object(self.cheat, 'purge_stale_address_buckets',
                             lambda: None):
            ce.init_engine(force=True)
        return ce

    def test_init_engine_attach_source_when_unset(self):
        # init_engine 附加成功写 ce_pid，且来源缺省落 'attach'
        cfg = types.SimpleNamespace(vmProcessName=_Item('MuMuVMMHeadless.exe'),
                                    connectionTimeout=_Item(30), region=_Item('CN'))
        ctx = types.SimpleNamespace(name='默认', cfg=cfg)   # 无 ce_pid/ce_pid_by 属性
        self._init_engine(ctx)
        self.assertEqual(ctx.ce_pid, 123)
        self.assertEqual(ctx.ce_pid_by, 'attach')

    def test_init_engine_keeps_existing_source(self):
        # 已有来源（选择流程先写）：attach 不覆盖
        cfg = types.SimpleNamespace(vmProcessName=_Item('MuMuVMMHeadless.exe'),
                                    connectionTimeout=_Item(30), region=_Item('CN'))
        ctx = types.SimpleNamespace(name='默认', cfg=cfg,
                                    ce_pid=None, ce_pid_by='pre_registered')
        self._init_engine(ctx)
        self.assertEqual(ctx.ce_pid, 123)
        self.assertEqual(ctx.ce_pid_by, 'pre_registered')   # 不覆盖已有选择来源


# ==================== 进程选择弹窗的可中断等待 ====================

class TestSelectDialogInterrupt(unittest.TestCase):
    """界面启动的任务停在人工进程选择窗时：
    - 主动结束：等待被停止令牌中断，对话框被程序化关闭；
    - 弹窗出现后才到达的预登记（device/connect）：视为代答，关窗并采用；
    - 弹窗期间 status 可见（pending_select 登记），结束即清理。
    ui_call 以逐测试的替身模拟"主线程创建对话框 → 轮询钩子"的真实时序。"""

    @classmethod
    def setUpClass(cls):
        cls._patches, cheat_mod = _import_cheat_with_stubs()
        cls.cheat = cheat_mod

    @classmethod
    def tearDownClass(cls):
        cls._patches.stop()

    def setUp(self):
        self.cheat = self.__class__.cheat
        cheat = self.cheat
        self.enum = [_fake_proc(101), _fake_proc(102)]
        self.occupied = {}
        self.created, self.exec_entered, self.rejected = [], [], []
        self.stop_requested = False
        self.snapshot_in_dialog = None
        outer = self

        class _Dlg:
            def reject(self):
                outer.rejected.append(self)

        def dialog(entries, config_name=None, on_created=None):
            me = _Dlg()
            outer.created.append(me)
            outer.snapshot_in_dialog = cheat.pending_select('默认')   # 弹窗期间 status 应可见
            keep = on_created(me) if on_created is not None else True
            if keep:
                outer.exec_entered.append(me)     # 进入模态循环（测试中不真的阻塞）
            return None

        fake_signal = types.SimpleNamespace(
            ui_request=types.SimpleNamespace(emit=lambda fn: fn()))   # 投递即执行

        def check_stop():
            if outer.stop_requested:
                raise cheat.ScriptStop('Stopped by user')

        fake_schedule = types.SimpleNamespace(checkStop=check_stop,
                                              checkSuspend=lambda: None)
        for attr, value in (('_enumerate_candidates', lambda name: list(self.enum)),
                            ('occupied_pids', lambda: dict(self.occupied)),
                            ('recently_used_pids', lambda: {}),
                            ('_process_select_dialog', dialog),
                            ('signal', fake_signal),
                            ('schedule', fake_schedule),
                            ('in_api_thread', lambda: False)):
            p = patch.object(cheat, attr, value)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(cheat._pending_selects.clear)

    def _ctx(self):
        cfg = types.SimpleNamespace(vmProcessName=_Item('MuMuVMMHeadless.exe'),
                                    connectionTimeout=_Item(30))
        return types.SimpleNamespace(name='默认', cfg=cfg, ce_pid=None, task_source='ui')

    def _run(self, ui_call_impl, ctx=None):
        with patch.object(self.cheat, 'ui_call', ui_call_impl):
            return self.cheat._select_emulator_pid(ctx or self._ctx())

    def test_stop_interrupts_dialog_and_closes_it(self):
        # 弹窗弹出后 task/stop：等待被停止令牌中断，不无限等待
        def ui_call(fn, timeout=None, interrupt=None, interval=0.2):
            fn()                              # 主线程：对话框创建并进入模态循环
            self.stop_requested = True        # task/stop 置位令牌
            interrupt()                       # 轮询发现 → 抛出 → ui_call 向上传播
        with self.assertRaises(self.cheat.ScriptStop):
            self._run(ui_call)
        self.assertEqual(len(self.exec_entered), 1)
        self.assertEqual(self.rejected, self.exec_entered)    # 对话框被程序化关闭
        self.assertIsNone(self.cheat.pending_select('默认'))   # 登记已清理
        self.assertIsNone(self.cheat.pending_select())         # 任一配置均无待应答

    def test_dialog_visible_while_open(self):
        with self.assertRaises(self.cheat.ScriptStop):     # 桩弹窗取消（与可见性断言无关）
            self._run(lambda fn, timeout=None, interrupt=None, interval=0.2: fn())
        snap = self.snapshot_in_dialog
        self.assertEqual(snap['kind'], 'process_select')
        self.assertEqual(snap['cfg'], '默认')
        self.assertEqual([c['pid'] for c in snap['candidates']], [101, 102])

    def test_late_pre_registration_answers_dialog(self):
        # agent 在弹窗出现后才 device/connect：预登记视为代答，弹窗关闭并采用
        ctx = self._ctx()

        def ui_call(fn, timeout=None, interrupt=None, interval=0.2):
            fn()
            ctx.ce_pid, ctx.ce_pid_by = 102, 'pre_registered'       # device/connect 预登记
            self.assertTrue(self.cheat.answer_pending_select('默认', 102))   # 代答
            interrupt()                                             # 轮询：命中预登记，不抛
            return None                                             # 对话框已被关：ui_call 返回
        pid = self._run(ui_call, ctx)
        self.assertEqual((pid, ctx.ce_pid, ctx.ce_pid_by), (102, 102, 'pre_registered'))
        self.assertEqual(self.rejected, self.exec_entered)

    def test_answer_pending_select_scopes(self):
        # 无待应答弹窗 / pid 不在其空闲候选内 → False（普通预登记，不关窗）
        self.assertFalse(self.cheat.answer_pending_select('默认', 102))

        def ui_call(fn, timeout=None, interrupt=None, interval=0.2):
            fn()
            self.assertFalse(self.cheat.answer_pending_select('默认', 999))
            self.assertFalse(self.cheat.answer_pending_select('别的配置', 101))
            self.assertEqual(self.rejected, [])                    # 均未触发关窗
            self.assertTrue(self.cheat.answer_pending_select('默认', 101))
            self.assertTrue(self.cheat.answer_pending_select('默认', 101))   # 幂等
            return None
        with self.assertRaises(self.cheat.ScriptStop):             # 未预登记 → 对话框被关=取消
            self._run(ui_call)
        self.assertEqual(len(self.rejected), 1)                    # close 只投递一次

    def test_user_cancel_keeps_generic_stop(self):
        # 用户点"取消"且无预登记：原语义不变（GENERIC 取消）
        with self.assertRaises(self.cheat.ScriptStop) as cm:
            self._run(lambda fn, timeout=None, interrupt=None, interval=0.2: fn())
        self.assertIs(cm.exception.kind, StopKind.GENERIC)
        self.assertIn('cancelled', str(cm.exception))
        self.assertEqual(self.rejected, [])                        # 用户自己关的，无需程序化关窗

    def test_close_before_created_skips_modal_loop(self):
        # 关窗请求先于对话框创建到达：on_created 返回 False（不进入模态循环）
        pend = self.cheat._PendingSelect('默认', [{'pid': 101}], [101])
        pend.close()

        class _Dlg:
            rejected = False

            def reject(me):
                me.rejected = True
        dlg = _Dlg()
        self.assertFalse(pend.on_created(dlg))                     # 不弹
        self.assertFalse(dlg.rejected)                             # 尚未创建，无需投递
        # 先创建后关闭：投递 reject；重复 close 不重复投递
        pend2 = self.cheat._PendingSelect('默认', [{'pid': 101}], [101])
        sent = []
        with patch.object(self.cheat, 'signal',
                          types.SimpleNamespace(ui_request=types.SimpleNamespace(emit=sent.append))):
            self.assertTrue(pend2.on_created(dlg))
            pend2.close()
            pend2.close()
        self.assertEqual(len(sent), 1)
        sent[0]()                                                 # 主线程执行投递的槽
        self.assertTrue(dlg.rejected)


if __name__ == '__main__':
    unittest.main()
