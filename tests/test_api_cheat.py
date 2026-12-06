# coding:utf-8
"""api.cheat 作弊原语测试（契约《api-contract.md》§3.26）：全部离线可跑。

覆盖：cheat_status 只读报告（未连接设备 / 已连接未附加 / 已附加三态，且
**不触发**设备解析与惰性附加）、cheat_enhance 默认值透传（DEFAULT_ATK/HP/
HPUL/NPL 照实映射 + count 屏幕缺省）、显式参数与类型校验、cheat_kill_all
照 kill_allEnemy(s, max_enemies) 实际签名映射（count 缺省屏幕检测）、
cheat_clean 调用、cheat_enhance_from_screen 复用映射、附加失败 ScriptStop →
DEVICE_NOT_READY、引擎异常 → INTERNAL。

假 CheatEngine/假设备注入：patch api.tools._device_for（设备解析）与
api.state._new_detect（屏幕计数）；scripts.battle.cheat / scripts.battle.runtime
以 sys.modules 桩替换（真模块连带 pymem/common.logger 的 logs 目录副作用，
保持测试零磁盘污染）。约定：sys.path 指向 MoonCancer 包目录。
"""
import contextlib
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

import api  # noqa: E402
from api import errors, state, tools  # noqa: E402
from api.errors import ApiError  # noqa: E402
from scripts.task.schedule import ScriptStop  # noqa: E402

# scripts.battle.cheat DEFAULT_*（cheat.py:33-36 照抄；映射透传断言基准）
DEFAULT_ATK = 8000000
DEFAULT_HP = 10000000
DEFAULT_HPUL = 10000000
DEFAULT_NPL = 0


# ==================== 假对象 ====================

class FakePm:
    def __init__(self, pid=1234):
        self.process_id = pid


class FakeCheatEngine:
    """CheatEngine 替身：公开方法签名照 scripts/battle/cheat.py 照实记录"""

    def __init__(self, pid=1234, valid=True, found=None, fail=False):
        self.pm = FakePm(pid)
        self._valid = valid
        self._found = found or {}
        self._fail = fail
        self.calls = []

    def is_pymem_valid(self):
        if not self.pm:                      # 与 CheatEngine.is_pymem_valid 同构（pm 空即无效）
            return False
        return self._valid

    def _stored_addresses(self):
        return {}

    def modify_value(self, start=1, end=3, atk=None, hp=None, hpul=None, npl=None,
                     isourside=False):
        self.calls.append(('modify_value', dict(start=start, end=end, atk=atk, hp=hp,
                                                hpul=hpul, npl=npl, isourside=isourside)))
        if self._fail:
            raise RuntimeError('pymem write failed')
        return True

    def kill_allEnemy(self, s, max_enemies):
        self.calls.append(('kill_allEnemy', s, max_enemies))
        if self._fail:
            raise MemoryReadErrorStub()
        if s < 1 or max_enemies < 1:            # 引擎侧非法值防御（照实）
            return False, []
        return s + max_enemies, [1]

    def clean_all_address(self):
        self.calls.append(('clean_all_address',))
        if self._fail:
            raise RuntimeError('clean failed')
        return None

    def alter_value(self, rows):
        self.calls.append(('alter_value', rows))
        return ({'Mash': [111]}, [])


class MemoryReadErrorStub(Exception):
    pass


class FakeDevice:
    """Device 替身：_ce 原始属性 + ce property（惰性附加语义）"""

    def __init__(self, ce=None, attach_error=None):
        self._ce = ce
        self._attach_error = attach_error
        self.ce_accessed = 0

    @property
    def ce(self):
        self.ce_accessed += 1
        if self._attach_error is not None:
            raise self._attach_error
        if self._ce is None:
            self._ce = FakeCheatEngine()        # 与 Device.ce 的惰性创建同构
        return self._ce


class FakeDetect:
    def __init__(self, servant=3, enemy=2):
        self._servant, self._enemy = servant, enemy

    def getServantCount(self):
        return self._servant

    def getEnemyCount(self):
        return self._enemy


class FakeCtx:
    def __init__(self, device=None, name='默认'):
        self.name = name
        self.device = device


@contextlib.contextmanager
def fake_bind(ctx):
    """registry.invoke 的 bind 替身（与 test_api_tools.fake_bind 同构）"""
    yield ctx


def _run(name, ctx, **kw):
    """经 registry.invoke 调工具（ctx 解析/绑定打桩；异常包装与生产同路径）"""
    with patch.object(api.ctxbind, 'resolve_ctx', return_value=ctx), \
            patch.object(api.ctxbind, 'bind', fake_bind):
        return api.invoke(name, **kw)


class CheatCase(unittest.TestCase):
    """公共桩：设备解析 / 屏幕计数 / 重依赖模块"""

    def setUp(self):
        self.device = FakeDevice()
        self.device_for_calls = []

        def fake_device_for(ctx):
            self.device_for_calls.append(ctx.name)
            return self.device

        p1 = patch.object(tools, '_device_for', fake_device_for)
        p1.start()
        self.addCleanup(p1.stop)
        self.detect = FakeDetect()
        p2 = patch.object(state, '_new_detect', lambda ctx: self.detect)
        p2.start()
        self.addCleanup(p2.stop)
        self.ce_stub = types.SimpleNamespace(DEFAULT_ATK=DEFAULT_ATK, DEFAULT_HP=DEFAULT_HP,
                                             DEFAULT_HPUL=DEFAULT_HPUL, DEFAULT_NPL=DEFAULT_NPL)
        self.rt_stub = types.SimpleNamespace(enhance_from_screen=lambda: ({'Mash': [111]}, ['BB']))
        p3 = patch.dict(sys.modules, {'scripts.battle.cheat': self.ce_stub,
                                      'scripts.battle.runtime': self.rt_stub})
        p3.start()
        self.addCleanup(p3.stop)
        self.ctx = FakeCtx(device=self.device)


# ==================== cheat_status（只读报告，不触发附加） ====================

class TestCheatStatus(CheatCase):
    def test_no_device_report(self):
        self.ctx.device = None
        out = _run('cheat_status', self.ctx)
        # candidates：FakeCtx 无 cfg 且 scripts.battle.cheat 处于桩状态 → 安全降级空清单
        self.assertEqual(out, {'cfg': '默认', 'attached': False, 'pid': None,
                               'valid': False, 'patterns_found': 0, 'candidates': []})
        self.assertEqual(self.device_for_calls, [])     # status 不做设备解析/被动连接

    def test_device_without_engine_report(self):
        self.device._ce = None
        out = _run('cheat_status', self.ctx)
        self.assertEqual((out['attached'], out['pid'], out['valid']), (False, None, False))
        self.assertEqual(self.device.ce_accessed, 0)    # 不触发 Device.ce 惰性附加

    def test_attached_report(self):
        self.device._ce = FakeCheatEngine(pid=4321, valid=True, found={'1': [1, 2]})
        out = _run('cheat_status', self.ctx)
        # patterns_found 计特征码键数（非地址数）：最近扫描命中 1 个 pattern
        self.assertEqual((out['attached'], out['pid'], out['valid'], out['patterns_found']),
                         (True, 4321, True, 1))

    def test_attached_invalid_engine_report(self):
        self.device._ce = FakeCheatEngine(pid=4321, valid=False, found={})
        out = _run('cheat_status', self.ctx)
        self.assertEqual((out['attached'], out['pid'], out['valid']), (True, 4321, False))

    def test_patterns_found_falls_back_to_address_bucket(self):
        ce = FakeCheatEngine(pid=7, valid=True, found={})
        ce._stored_addresses = lambda: {'2': [9], '3': [10, 11]}   # pid 分桶缓存 2 个特征码
        self.device._ce = ce
        out = _run('cheat_status', self.ctx)
        self.assertEqual(out['patterns_found'], 2)

    def test_engine_without_pm(self):
        ce = FakeCheatEngine()
        ce.pm = None
        self.device._ce = ce
        out = _run('cheat_status', self.ctx)
        self.assertEqual((out['attached'], out['pid'], out['valid']), (True, None, False))


# ==================== cheat_enhance ====================

class TestCheatEnhance(CheatCase):
    def test_defaults_via_screen_count(self):
        self.device._ce = ce = FakeCheatEngine()
        out = _run('cheat_enhance', self.ctx)           # 全缺省
        self.assertEqual(out, {'ok': True, 'count': 3})
        (call,) = ce.calls
        self.assertEqual(call[0], 'modify_value')
        args = call[1]
        self.assertEqual((args['start'], args['end'], args['isourside']), (1, 3, True))
        # 数值缺省照实映射 DEFAULT_*（cheat.py fast_enhance 同源）
        self.assertEqual((args['atk'], args['hp'], args['hpul'], args['npl']),
                         (DEFAULT_ATK, DEFAULT_HP, DEFAULT_HPUL, DEFAULT_NPL))

    def test_explicit_params_passthrough(self):
        self.device._ce = ce = FakeCheatEngine()
        out = _run('cheat_enhance', self.ctx, count=2, atk=100, hp=200, hpul=300, npl=5)
        self.assertEqual(out, {'ok': True, 'count': 2})
        args = ce.calls[0][1]
        self.assertEqual((args['end'], args['atk'], args['hp'], args['hpul'], args['npl']),
                         (2, 100, 200, 300, 5))
        self.assertEqual(self.detect._servant, 3)       # 未触屏幕检测也可

    def test_param_validation(self):
        for kw in ({'count': 0}, {'count': True}, {'count': '3'}, {'atk': -1},
                   {'hp': 2 ** 32}, {'hpul': 'x'}, {'npl': 1.5}):
            with self.assertRaises(ApiError) as cm:
                _run('cheat_enhance', self.ctx, **kw)
            self.assertEqual(cm.exception.code, errors.VALIDATION, kw)
            self.assertEqual(self.device.ce_accessed, 0, kw)   # 校验先于附加

    def test_screen_detect_failure_asks_explicit(self):
        self.device._ce = FakeCheatEngine()
        self.detect._servant = None                     # 非战斗界面常态
        with self.assertRaises(ApiError) as cm:
            _run('cheat_enhance', self.ctx)
        err = cm.exception
        self.assertEqual((err.code, err.http_status), (errors.VALIDATION, 400))
        self.assertIn('count', err.detail)

    def test_no_scan_hit_ok_false(self):
        class NoHit(FakeCheatEngine):
            def modify_value(self, **kw):
                self.calls.append(('modify_value', kw))
                return False
        self.device._ce = NoHit()
        out = _run('cheat_enhance', self.ctx, count=3)
        self.assertEqual(out, {'ok': False, 'count': 3})


# ==================== cheat_kill_all（照 kill_allEnemy(s, max_enemies) 映射） ====================

class TestCheatKillAll(CheatCase):
    def test_defaults_detected_from_screen(self):
        self.device._ce = ce = FakeCheatEngine()
        out = _run('cheat_kill_all', self.ctx)          # 两个 count 缺省 → 屏幕检测
        self.assertEqual(ce.calls, [('kill_allEnemy', 3, 2)])
        self.assertEqual((out['ok'], out['max_position'], out['skipped_servants']),
                         (True, 5, [1]))

    def test_explicit_counts(self):
        self.device._ce = ce = FakeCheatEngine()
        out = _run('cheat_kill_all', self.ctx, servant_count=1, enemy_count=3)
        self.assertEqual(ce.calls, [('kill_allEnemy', 1, 3)])
        self.assertEqual((out['ok'], out['max_position']), (True, 4))
        self.assertEqual(self.detect._servant, 3)       # 显式传参不再触屏幕检测

    def test_param_validation(self):
        for kw in ({'enemy_count': 0}, {'servant_count': -1}, {'enemy_count': True},
                   {'servant_count': '2'}):
            with self.assertRaises(ApiError) as cm:
                _run('cheat_kill_all', self.ctx, **kw)
            self.assertEqual(cm.exception.code, errors.VALIDATION, kw)

    def test_screen_detect_failure(self):
        self.device._ce = FakeCheatEngine()
        self.detect._enemy = None
        with self.assertRaises(ApiError) as cm:
            _run('cheat_kill_all', self.ctx)
        self.assertEqual(cm.exception.code, errors.VALIDATION)
        self.assertIn('enemy_count', cm.exception.detail)

    def test_engine_no_hit_ok_false(self):
        class NoHit(FakeCheatEngine):
            def kill_allEnemy(self, s, max_enemies):
                self.calls.append(('kill_allEnemy', s, max_enemies))
                return False, []
        self.device._ce = NoHit()
        out = _run('cheat_kill_all', self.ctx, servant_count=2, enemy_count=2)
        self.assertEqual((out['ok'], out['max_position'], out['skipped_servants']),
                         (False, None, []))


# ==================== cheat_clean / cheat_enhance_from_screen ====================

class TestCheatCleanAndScreen(CheatCase):
    def test_clean_calls_engine(self):
        self.device._ce = ce = FakeCheatEngine()
        out = _run('cheat_clean', self.ctx)
        self.assertEqual(out, {'ok': True})
        self.assertEqual(ce.calls, [('clean_all_address',)])

    def test_clean_triggers_lazy_attach(self):
        self.device._ce = None                          # 未附加：经 dev.ce 惰性附加
        out = _run('cheat_clean', self.ctx)
        self.assertEqual((out['ok'], self.device.ce_accessed), (True, 1))

    def test_enhance_from_screen_maps_alter_value(self):
        self.device._ce = ce = FakeCheatEngine()
        out = _run('cheat_enhance_from_screen', self.ctx)
        # runtime.enhance_from_screen 返回 alter_value 的 (命中键, 未命中列表)
        self.assertEqual((out['ok'], out['matched'], out['not_found']),
                         (True, ['Mash'], ['BB']))
        self.assertEqual(ce.calls, [])                  # 复用 runtime 实现，不经工具层 modify

    def test_enhance_from_screen_no_hit(self):
        self.rt_stub.enhance_from_screen = lambda: ({}, [])
        out = _run('cheat_enhance_from_screen', self.ctx)
        self.assertEqual((out['ok'], out['matched'], out['not_found']), (False, [], []))


# ==================== 异常映射（契约 §3.26） ====================

class TestCheatErrorMapping(CheatCase):
    def test_attach_failure_device_not_ready(self):
        # 附加失败（全占用/选择取消等 ScriptStop）→ 409 DEVICE_NOT_READY
        self.device._attach_error = ScriptStop('没有可附加的空闲模拟器进程')
        with self.assertRaises(ApiError) as cm:
            _run('cheat_enhance', self.ctx, count=3)
        err = cm.exception
        self.assertEqual((err.code, err.http_status), (errors.DEVICE_NOT_READY, 409))
        self.assertIn('没有可附加', err.message)

    def test_device_not_ready_passthrough(self):
        def no_device(ctx):
            raise ApiError(errors.DEVICE_NOT_READY, '设备不可用', detail={'cfg': ctx.name})
        with patch.object(tools, '_device_for', no_device):
            with self.assertRaises(ApiError) as cm:
                _run('cheat_clean', self.ctx)
        self.assertEqual(cm.exception.code, errors.DEVICE_NOT_READY)

    def test_engine_exception_internal(self):
        self.device._ce = FakeCheatEngine(fail=True)
        with self.assertRaises(ApiError) as cm:
            _run('cheat_enhance', self.ctx, count=3)
        err = cm.exception
        self.assertEqual((err.code, err.http_status), (errors.INTERNAL, 500))
        self.assertEqual(err.detail['engine'], 'RuntimeError')   # detail 引擎摘要
        self.assertIn('pymem write failed', err.message)

    def test_kill_all_engine_exception_internal(self):
        self.device._ce = FakeCheatEngine(fail=True)
        with self.assertRaises(ApiError) as cm:
            _run('cheat_kill_all', self.ctx, servant_count=2, enemy_count=2)
        self.assertEqual(cm.exception.code, errors.INTERNAL)


# ==================== 注册表口径 ====================

class TestCheatRegistry(unittest.TestCase):
    def test_tools_registered_under_cheat_scope(self):
        tools_ = {t['name']: t for t in api.list_tools('cheat')}
        self.assertEqual(set(tools_), {'cheat_status', 'cheat_enhance',
                                       'cheat_enhance_from_screen', 'cheat_kill_all',
                                       'cheat_clean'})
        self.assertTrue(tools_['cheat_status']['readonly'])      # status 只读
        for name in ('cheat_enhance', 'cheat_enhance_from_screen', 'cheat_kill_all',
                     'cheat_clean'):
            self.assertFalse(tools_[name]['readonly'], name)
            self.assertEqual(tools_[name]['side_effect'], 'memory_write', name)

    def test_plans_tools_registered_under_config_scope(self):
        tools_ = {t['name']: t for t in api.list_tools('config')}
        self.assertEqual(set(tools_), {'plan_get', 'plan_update'})
        self.assertTrue(tools_['plan_get']['readonly'])
        self.assertEqual(tools_['plan_update']['side_effect'], 'update_plan')


if __name__ == '__main__':
    unittest.main()
