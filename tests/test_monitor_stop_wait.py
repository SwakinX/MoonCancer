# coding:utf-8
"""触发即停 + 同步终态返回 监督模型单测（契约《api-contract.md》/ 设计 §4.2、§13）：
全部离线可跑。

覆盖（对照交付物）：
- ① 熔断阈值配置化：cfg.fuseFrames 默认 300 / RangeValidator 30~600；
  TaskContext 构造 Fuse 取 cfg 值（真 build_config 与假 cfg 两条路径）；
  plans fuse_frames 白名单与范围校验（附录 C 同步）；
- ② 停滞信号（模式 B 最小集，设计 §4.2）：stall_tick 达阈值返回 True（不再
  弹托盘）；Battle.formation / Main.formation stall_tick True → ScriptStop(STALL)；
  attack_key_loop 计数上限 20 → ScriptStop(STALL)；StopKind.STALL screenshot=True；
- ③ task/start 同步等待：ctx.last_stop 终态记录（service._run_task 正常完成/
  ScriptStop 两路）；events.task.finished kind 富化（假 ctx.last_stop，缺失/形状
  不符 → null）。另测等待本轮线程退出、取消重挂、终态缓存与强制重置。

重依赖模块（common.logger 的 ../logs 导入副作用、scripts.battle.core 导入链
≈3.5s）统一经 _import_heavy 以临时 cwd 导入（进程内缓存一次），零仓库污染。
不依赖 Qt 事件循环：Qt Signal 直连普通函数无需 QApplication（events.py 既有
结论），单测中信号一律以 FakeSignal 注入。
"""
import importlib
import os
import pathlib
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

from api import confirm, ctxbind, events  # noqa: E402
from api.errors import VALIDATION, ApiError  # noqa: E402
from scripts.task.cancellation import ScriptStop, StopKind  # noqa: E402  纯标准库模块，直接导入

# 重依赖模块导入的临时 cwd（common.logger 的 ../logs 副作用落在此处，进程退出后
# 留一个空壳临时目录，可接受）
_HEAVY_TMP = tempfile.mkdtemp(prefix='mc_monitor_')
_HEAVY_CACHE = {}


def _import_heavy(module_name):
    """重依赖模块导入：临时 cwd 承接 common.logger 的 ../logs 导入副作用
    （真实模块在仓库根 cwd 导入会在仓库外创建 E:/Github/logs），结果缓存
    （scripts.battle.core 导入链 ≈3.5s，进程内只导入一次）。"""
    if module_name not in _HEAVY_CACHE:
        prev = os.getcwd()
        os.chdir(_HEAVY_TMP)
        try:
            _HEAVY_CACHE[module_name] = importlib.import_module(module_name)
        finally:
            os.chdir(prev)
    return _HEAVY_CACHE[module_name]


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


class FakeItem:
    """ConfigItem 替身：value 语义"""

    def __init__(self, v):
        self.value = v


class _FakeCtxSchedule:
    """service._run_task 所需的 schedule 最小面：新令牌（GENERIC 空令牌）+ 暂停累计 0"""

    def new_token(self):
        return _FakeStopToken()

    def paused_seconds(self):
        return 0.0


class _FakeStopToken:
    """StopToken 替身：kind/reason 只读 + cancel 空操作（终态恢复路径验证用）"""

    def __init__(self, kind=StopKind.GENERIC, reason=''):
        self.kind = kind
        self.reason = reason

    def cancel(self, *args, **kwargs):
        pass


def _fake_schedule(token=None):
    """schedule 替身：new_token 返回固定令牌；sleep/stop 空操作"""
    tok = token or _FakeStopToken()
    return types.SimpleNamespace(new_token=lambda: tok,
                                 sleep=lambda t: None,
                                 stop=lambda *a, **k: None)


class _FakeFuse:
    """stall 看门狗替身：stall_reset 记录、stall_tick 按脚本返回"""

    def __init__(self, tick_results=()):
        self.resets = []
        self._ticks = iter(tick_results)

    def stall_reset(self, max_count):
        self.resets.append(max_count)

    def stall_tick(self):
        return next(self._ticks, False)


def _make_detect(turn_begin_after=None, battle_formation=False, servant_select=False):
    """Detect 替身工厂：isTurnBegin 第 N 次调用后转 True（None=恒 False）；
    cache.isBattleFormation 控制编队分支（stall_tick 仅在该分支内驱动）；
    cache.isServantSelect 控制从者选择界面分支"""
    calls = {'n': 0}

    class _Detect:
        class cache:
            isBattleFormation = staticmethod(lambda: battle_formation)
            isServantSelect = staticmethod(lambda: servant_select)
            isNeedFormationServant = staticmethod(lambda: False)
            getServantCount = staticmethod(lambda: 3)

        def __init__(self, *args, **kwargs):
            pass

        def isTurnBegin(self):
            calls['n'] += 1
            return turn_begin_after is not None and calls['n'] > turn_begin_after

    return _Detect


def _stub_ctx_module(ctxs=()):
    """scripts.task.context 桩：get_context/all_contexts 注入（真实模块的
    common.logger 导入副作用已被 _import_heavy 隔离，此处只做 get_context 分派）"""
    table = {c.name: c for c in ctxs}
    stub = types.SimpleNamespace(
        get_context=lambda name: table.get(name),
        all_contexts=lambda: list(ctxs))
    return patch.dict(sys.modules, {'scripts.task.context': stub})


def _stub_service_module(task_service):
    """scripts.task.service 桩：终态等待器 connect/disconnect 的注入点
    （wait=True 路径惰性导入该模块取 task_service 单例）"""
    return patch.dict(sys.modules,
                      {'scripts.task.service': types.SimpleNamespace(task_service=task_service)})


def _ctx(name='默认', last_stop=None, apple_kind=3, running=False):
    """confirm.task_start / 事件富化的假 ctx：name/APPLEKIND/last_stop 注入"""
    return types.SimpleNamespace(name=name, last_stop=last_stop,
                                 cfg=types.SimpleNamespace(APPLEKIND=apple_kind),
                                 is_running=running)


# ==================== ① 熔断阈值配置化 ====================

class TestFuseFramesConfig(unittest.TestCase):
    """cfg.fuseFrames 配置项：默认值/校验域/TaskContext 构造 Fuse 取值"""

    def test_config_item_default_and_range(self):
        # 类级 ConfigItem：默认 300，RangeValidator 域 30~600（契约附录 C）
        config_mod = _import_heavy('common.config')
        item = config_mod.Config.fuseFrames
        self.assertEqual(item.defaultValue, 300)
        v = item.validator
        for ok in (30, 300, 600):
            self.assertTrue(v.validate(ok), ok)
        for bad in (29, 601, 0, -1):
            self.assertFalse(v.validate(bad), bad)

    def test_task_context_fuse_uses_cfg_value(self):
        # 假 cfg（fuseFrames=150）→ Fuse(fv=cfg.fuseFrames.value)（构造处接线）
        config_mod = _import_heavy('common.config')
        ctx_mod = _import_heavy('scripts.task.context')
        fake_cfg = types.SimpleNamespace(fuseFrames=FakeItem(150))
        prev = os.getcwd()
        os.chdir(_HEAVY_TMP)        # 日志 handler（../logs/<方案名>/log.log）落临时目录
        try:
            with patch.object(config_mod, 'build_config', lambda name: fake_cfg):
                ctx = ctx_mod.TaskContext('测试方案A')
            self.assertEqual(ctx.fuse.max, 150)
        finally:
            os.chdir(prev)
            try:
                ctx.dispose()       # 清日志 handler 与注册（dispose 幂等）
            except Exception:
                pass

    def test_task_context_fuse_default_via_build_config(self):
        # 真 build_config（无 FuseFrames 键的 config.json → 默认 300）→ Fuse.max 同步
        config_mod = _import_heavy('common.config')
        ctx_mod = _import_heavy('scripts.task.context')
        prev = os.getcwd()
        os.chdir(_HEAVY_TMP)
        try:
            name = config_mod.get_config_list()[0]
            ctx = ctx_mod.TaskContext(name)
            self.assertEqual(ctx.cfg.fuseFrames.value, 300)
            self.assertEqual(ctx.fuse.max, 300)
        finally:
            os.chdir(prev)
            try:
                ctx.dispose()
            except Exception:
                pass

    def test_fuse_fv_signature_from_fake_cfg(self):
        # Fuse(fv, logsize) 签名：fv 透传 max，缺省 300（假 cfg 取值路径）
        fuse_mod = _import_heavy('scripts.battle.fuse')
        fake_cfg = types.SimpleNamespace(fuseFrames=FakeItem(120))
        f = fuse_mod.Fuse(fv=fake_cfg.fuseFrames.value)
        self.assertEqual(f.max, 120)
        self.assertEqual(fuse_mod.Fuse().max, 300)   # UI 全局实例缺省不变


class TestPlansFuseFrames(unittest.TestCase):
    """plans fuse_frames：附录 C 白名单 + 30~600 校验"""

    def test_field_spec_wiring(self):
        from api import plans
        spec = plans._SPEC_BY_SNAKE['fuse_frames']
        self.assertEqual(spec.attr, 'fuseFrames')
        self.assertEqual(spec.kind, 'intrange')
        self.assertEqual(spec.param, (30, 600))

    def test_validate_range_and_types(self):
        from api import plans
        for ok in (30, 300, 600):
            self.assertEqual(plans._validate_field('fuse_frames', ok), ok)
        for bad in (29, 601, 0, '300', True, 3.5, None):
            with self.assertRaises(ApiError) as cm:
                plans._validate_field('fuse_frames', bad)
            self.assertEqual(cm.exception.code, VALIDATION)

    def test_unknown_field_rejected(self):
        # 未知字段不在白名单（plan_update 400 的判定依据）
        from api import plans
        self.assertNotIn('nonexistent', plans._SPEC_BY_SNAKE)

    def test_plan_detail_includes_fuse_frames(self):
        from api import plans

        def full_fake_cfg(fuse_frames=300):
            # plan_detail 遍历全字段：按校验种类给全量假属性
            defaults = {'enum': '', 'str': '', 'strlist': [], 'bool': True,
                        'intrange': 1, 'intmin': 0}
            attrs = {s.attr: FakeItem(defaults[s.kind]) for s in plans.FIELD_SPECS}
            attrs['fuseFrames'] = FakeItem(fuse_frames)
            return types.SimpleNamespace(**attrs)

        self.assertEqual(plans.plan_detail(full_fake_cfg(), '默认')['fuse_frames'], 300)
        self.assertEqual(plans.plan_detail(full_fake_cfg(150), '默认')['fuse_frames'], 150)


# ==================== ② 停滞信号（设计 §4.2 模式 B 最小集） ====================

class TestTeapotSelection(unittest.TestCase):
    def setUp(self):
        self.core = _import_heavy('scripts.battle.core')
        self.regions = _import_heavy('scripts.detect.regions').ScreenKnowledgeMixin
        self.frame = types.SimpleNamespace(
            tmpl=types.SimpleNamespace(ON='on', OFF='off', TEAPOT='tea'),
            ratio=1, _compare=Mock(), _findAllMatches=Mock())

    def test_footer_requires_teapot_on_same_frame(self):
        for matches, expected in [([True, False], None), ([True, True], True),
                                  ([False, True, True], False), ([False, True, False], None)]:
            self.frame._compare.side_effect = matches
            self.assertIs(self.regions.isUseTeapot(self.frame), expected)
            self.frame._compare.assert_called_with('tea', (0.58, 0.89, 0.66, 0.985), threshold=0.04, refresh=False)

    def test_filter_each_switch_in_two_and_three_item_panels(self):
        # 小号两项均开启，关闭时只点右边的茶壶。三项时两把茶壶可以状态相反。
        for target, switches, icons, expected in [
            (False, [[813, 398], [563, 398]], [[706, 386]], [[813, 398]]),
            (True, [[688, 397], [488, 397]], [[581, 386], [781, 386]], [[688, 397]]),
            (False, [[888, 398]], [[581, 386], [781, 386]], [[888, 398]]),
            (True, [[686, 474]], [[579, 463]], [[686, 474]]),
            (False, [[563, 398]], [], []),
        ]:
            for ratio in (1, 1.5):
                self.frame.ratio = ratio
                def scaled(points):
                    return [[int(x * ratio), int(y * ratio)] for x, y in points]
                self.frame._findAllMatches.side_effect = [scaled(switches), scaled(icons)]
                self.assertEqual(self.regions.setTeapot(self.frame, target), scaled(expected))
                self.frame._findAllMatches.assert_has_calls([
                    call('off' if target else 'on', (0.3, 0.5, 0.72, 0.72)),
                    call('tea', (0.18, 0.44, 0.67, 0.72), threshold=0.04, refresh=False)])

    def test_missing_template_does_not_toggle_anything(self):
        del self.frame.tmpl.TEAPOT
        self.frame._compare.return_value = True
        self.assertIsNone(self.regions.isUseTeapot(self.frame))
        self.assertEqual(self.regions.setTeapot(self.frame, False), [])

    def test_read_switch_before_opening_panel(self):
        for matches, expected in [([True], True), ([False, True], False), ([False, False], None)]:
            self.frame._compare.side_effect = matches
            self.assertIs(self.regions.isUseTeapot(self.frame, teapot_only=False, refresh=False), expected)
        self.frame._compare.assert_called_with('off', (0.66, 0.895, 0.72, 0.98), refresh=False)

    def _check_teapot(self, target, states, panel=False):
        battle = self.core.Battle.__new__(self.core.Battle)
        battle.useTeapot = target
        device, frame = Mock(), Mock()
        frame.isUseTeapot.side_effect = states
        frame.isPopClose.return_value = (640, 562) if panel else None
        frame.setTeapot.return_value = [[813, 398]]
        with patch.object(self.core, 'Detect', return_value=frame), patch.object(self.core, 'schedule') as schedule, \
                patch.object(self.core, 'current_device', return_value=device):
            battle.checkTeapot()
        if states[0] is not None and panel:
            schedule.sleep.assert_not_called()
        frame.isUseTeapot.assert_any_call(teapot_only=False, refresh=False)
        if not panel:
            frame.setTeapot.assert_not_called()
        return device.touch.call_args_list

    def test_single_item_without_popup(self):
        tap = call((0.69, 0.95), 1200)
        restore = call((0.69, 0.95), 1000)
        self.assertEqual(self._check_teapot(True, [None] * 3), [])
        for target in (False, True):
            self.assertEqual(self._check_teapot(target, [not target, target]), [tap])
            self.assertEqual(self._check_teapot(target, [target, not target, target]), [tap, restore])
            self.assertEqual(self._check_teapot(target, [not target, not target, target]), [tap])
            for before in (False, True):
                # 仅风暴罐时茶壶模板不匹配，按原状态还原，不能套用茶壶配置。
                states = [before, None, not before, before]
                self.assertEqual(self._check_teapot(target, states), [tap, restore])
                self.assertEqual(self._check_teapot(target, [before] + [None, before] * 3), [tap])

    def test_failed_storm_pot_restore_stops_before_battle(self):
        with self.assertRaises(self.core.ScriptStop):
            self._check_teapot(False, [True, None, False, False, False, False])

    def test_open_panel_without_waiting_for_rotation(self):
        for states in ([True], [False], [None, True]):
            self.assertEqual(self._check_teapot(False, states, panel=True), [
                call((0.69, 0.95), 1200), call([813, 398], 400), call((640, 562), 200)])


class TestSupportSelection(unittest.TestCase):
    def setUp(self):
        core = self.core = _import_heavy('scripts.battle.core')
        self.battle = core.Battle.__new__(core.Battle)
        self.battle.reisou = ['star_evil', 'teatime']
        self.battle.checkCrash = Mock()
        self.device = Mock()
        self.frame = Mock()
        for name in ('isBattleFormation', 'isTurnBegin', 'isEatComfirmation', 'isNoFriend',
                     'isGrandAssist', 'isFriendex', 'isFriendListEnd', 'findFriend'):
            getattr(self.frame, name).return_value = False
        self.frame.isChooseFriend.return_value = self.frame.isFriend.return_value = True
        self.frame.isQuestList.return_value = True
        self.now = 0

        def advance(seconds):
            self.now += seconds
            self.assertLess(self.now, 100, '助战流程未在预期时间内结束')

        self.schedule = Mock(sleep=advance)
        for name, value in dict(Detect=Mock(return_value=self.frame, cache=self.frame),
                                current_device=lambda: self.device, get_current_task=lambda: 'battle',
                                time=types.SimpleNamespace(monotonic=lambda: self.now),
                                schedule=self.schedule).items():
            obj = patch.object(core, name, value)
            obj.start()
            self.addCleanup(obj.stop)

    def test_unchanged_tab_continues_scrolling(self):
        self.frame.findFriend.side_effect = [False, False, (120, 300)]
        self.assertTrue(self.battle.chooseFriend())
        self.assertEqual(self.device.touch.call_args_list, [call((0.55, 0.18), 1000), call((120, 300))])
        self.device.swipe.assert_called_once()
        self.device.perform.assert_not_called()

    def test_refresh_identical_list_waits_for_dialog_to_close(self):
        self.frame.isFriendListEnd.return_value = True
        self.frame.findFriend.side_effect = [False, False, (150, 260)]
        self.frame.isEatComfirmation.side_effect = lambda: self.device.perform.called and self.now < 0.4
        self.assertTrue(self.battle.chooseFriend())
        self.assertEqual(self.device.perform.call_args_list, [call('\xBA', (1000,)), call('K', (1000,))])
        self.assertGreater(self.now, 0)
        self.device.touch.assert_called_with((150, 260))

    def test_stuck_confirmation_cannot_click_through_to_list(self):
        self.frame.isFriendListEnd.return_value = True
        self.frame.isEatComfirmation.side_effect = lambda: self.device.perform.called
        with self.assertRaises(ScriptStop) as cm:
            self.battle.chooseFriend()
        self.assertEqual(cm.exception.kind, StopKind.STALL)
        self.assertGreaterEqual(self.now, 10)
        self.assertEqual(self.device.perform.call_args_list, [call('\xBA', (1000,)), call('K', (1000,))])
        self.device.swipe.assert_not_called()

    def test_stop_during_refresh_is_not_retried(self):
        self.frame.isFriendListEnd.return_value = True
        self.schedule.sleep = Mock(side_effect=ScriptStop('手动停止', StopKind.USER_STOP))
        with self.assertRaises(ScriptStop) as cm:
            self.battle.chooseFriend()
        self.assertEqual(cm.exception.kind, StopKind.USER_STOP)
        self.device.perform.assert_called_once_with('\xBA', (1000,))
        self.schedule.stop.assert_not_called()

    def test_grand_support_preserves_multi_search_and_short_swipe(self):
        self.frame.isGrandAssist.return_value = [(120, 240)]
        self.frame.findFriend.side_effect = [False, False, (180, 320)]
        self.assertTrue(self.battle.chooseFriend())
        self.frame.findFriend.assert_called_with(self.battle.reisou, True)
        self.device.swipe.assert_called_once_with((0.3, 0.84), (0.3, 0.33))

    def test_formation_while_waiting_for_refresh_does_not_confirm(self):
        self.frame.isFriendListEnd.return_value = True
        self.device.perform.side_effect = lambda *_: setattr(self.frame.isBattleFormation, 'return_value', True)
        self.assertTrue(self.battle.chooseFriend())
        self.device.perform.assert_called_once_with('\xBA', (1000,))
        self.device.swipe.assert_not_called()

    def test_missing_refresh_dialog_stalls_after_three_attempts(self):
        self.frame.isFriendListEnd.return_value = True
        with self.assertRaises(ScriptStop) as cm:
            self.battle.chooseFriend()
        self.assertEqual(cm.exception.kind, StopKind.STALL)
        self.assertEqual(self.device.perform.call_args_list, [call('\xBA', (1000,))] * 3)
        self.assertGreaterEqual(self.now, 15)
        self.schedule.stop.assert_called_once()

    def test_switch_never_ready_stalls(self):
        self.device.touch.side_effect = lambda *_: setattr(self.frame.isFriend, 'return_value', False)
        with self.assertRaises(ScriptStop) as cm:
            self.battle.chooseFriend()
        self.assertEqual(cm.exception.kind, StopKind.STALL)
        self.assertEqual(self.device.touch.call_count, 3)
        self.assertGreaterEqual(self.now, 9)

    def test_empty_list_refreshes_and_retains_system_support(self):
        self.frame.isFriend.side_effect = [False, False, True]
        self.frame.isNoFriend.return_value = True
        self.frame.isEatComfirmation.side_effect = lambda: self.device.perform.call_count == 1
        self.frame.isQuestList.return_value = False
        self.frame.isFriendex.return_value = True
        self.assertTrue(self.battle.chooseFriend())
        self.device.touch.assert_called_with((0.1, 0.3), 500)


class TestStallSignal(unittest.TestCase):
    """stall_tick 返回 True 由调用方停止 + core.py 三处埋点"""

    def test_stall_kind(self):
        # 新 StopKind：值 'stall'；screenshot=True（不在不截图白名单）
        self.assertEqual(StopKind.STALL.value, 'stall')
        self.assertTrue(StopKind.STALL.screenshot)

    def test_stall_tick_returns_true_at_threshold(self):
        fuse_mod = _import_heavy('scripts.battle.fuse')
        f = fuse_mod.Fuse()
        f.stall_reset(3)
        self.assertIs(f.stall_tick(), False)
        self.assertIs(f.stall_tick(), False)
        self.assertIs(f.stall_tick(), True)      # 第 3 次达阈值 → True（调用方 raise）
        self.assertEqual(f.stall_count, 0)       # 阈值处归零（与旧语义一致）

    def test_stall_tick_disabled_when_max_zero(self):
        fuse_mod = _import_heavy('scripts.battle.fuse')
        f = fuse_mod.Fuse()
        self.assertIs(f.stall_tick(), False)     # stall_max<=0：看门狗未启用

    def test_battle_formation_stall_raises(self):
        # 编队分支内（isBattleFormation=True）stall_tick 达阈值 → ScriptStop(STALL)
        core = _import_heavy('scripts.battle.core')
        fuse = _FakeFuse([True])
        battle = core.Battle.__new__(core.Battle)    # 跳过 __init__（需设备）
        battle._cfg = None
        battle.checkTeapot = lambda: None            # 茶壶检测需设备，桩为空操作
        device = types.SimpleNamespace(perform=lambda *a: None,
                                       touch=lambda *a: None, press=lambda *a: None)
        with patch.object(core, 'Detect', _make_detect(battle_formation=True)), \
                patch.object(core, 'fuse', fuse), \
                patch.object(core, 'current_device', lambda: device), \
                patch.object(core, 'schedule', _fake_schedule()), \
                patch.object(core, 'notify_set_content', lambda *a: None), \
                patch.object(core, 'get_current_task', lambda: 'battle'):
            with self.assertRaises(ScriptStop) as cm:
                battle.formation()
        self.assertEqual(cm.exception.kind, StopKind.STALL)
        self.assertEqual(cm.exception.reason, '编队停滞')
        self.assertEqual(fuse.resets, [core.STALL_WATCHDOG_TICKS])   # 入口挂看门狗（阈值=模块常量）

    def test_battle_formation_no_stall_no_raise(self):
        core = _import_heavy('scripts.battle.core')
        fuse = _FakeFuse([False])
        battle = core.Battle.__new__(core.Battle)
        battle._cfg = None
        device = types.SimpleNamespace(perform=lambda *a: None,
                                       touch=lambda *a: None, press=lambda *a: None)
        with patch.object(core, 'Detect', _make_detect(turn_begin_after=2)), \
                patch.object(core, 'fuse', fuse), \
                patch.object(core, 'current_device', lambda: device), \
                patch.object(core, 'schedule', _fake_schedule()), \
                patch.object(core, 'get_current_task', lambda: 'battle'):
            battle.formation()                        # 未停滞：正常退出循环

    def test_main_formation_stall_raises(self):
        # Main.formation 原无看门狗：现补模块常量阈值 + 触发即停
        core = _import_heavy('scripts.battle.core')
        fuse = _FakeFuse([True])
        main = core.Main.__new__(core.Main)
        main._cfg = None
        device = types.SimpleNamespace(perform=lambda *a: None,
                                       touch=lambda *a: None, press=lambda *a: None)
        with patch.object(core, 'Detect', _make_detect()), \
                patch.object(core, 'fuse', fuse), \
                patch.object(core, 'current_device', lambda: device), \
                patch.object(core, 'schedule', _fake_schedule()), \
                patch.object(core, 'skip_plot', lambda cfg: None):
            with self.assertRaises(ScriptStop) as cm:
                main.formation()
        self.assertEqual(cm.exception.kind, StopKind.STALL)
        self.assertEqual(cm.exception.reason, '编队停滞')
        self.assertEqual(fuse.resets, [core.STALL_WATCHDOG_TICKS])

    def test_main_formation_no_stall_no_raise(self):
        core = _import_heavy('scripts.battle.core')
        fuse = _FakeFuse([False, False])
        main = core.Main.__new__(core.Main)
        main._cfg = None
        device = types.SimpleNamespace(perform=lambda *a: None,
                                       touch=lambda *a: None, press=lambda *a: None)
        with patch.object(core, 'Detect', _make_detect(turn_begin_after=2)), \
                patch.object(core, 'fuse', fuse), \
                patch.object(core, 'current_device', lambda: device), \
                patch.object(core, 'schedule', _fake_schedule()), \
                patch.object(core, 'skip_plot', lambda cfg: None):
            main.formation()

    def test_old_assets_allow_both_formation_paths(self):
        core = _import_heavy('scripts.battle.core')
        for cls in (core.Battle, core.Main):
            detect = _make_detect(turn_begin_after=2)
            del detect.cache.isServantSelect
            battle = cls.__new__(cls)
            battle._cfg = None
            device = Mock()
            with patch.object(core, 'Detect', detect), patch.object(core, 'fuse', _FakeFuse()), \
                    patch.object(core, 'current_device', lambda: device), patch.object(core, 'skip_plot'), \
                    patch.object(core, 'schedule', _fake_schedule()), patch.object(core.logger, 'warning') as warn:
                battle.formation()
            warn.assert_called_once()
            device.press.assert_not_called()

    def test_battle_formation_servant_select_returns(self):
        # 进入从者选择界面：点关闭（ESC 键位）返回编队，不再点击其他区域，未达上限不停止
        core = _import_heavy('scripts.battle.core')
        fuse = _FakeFuse()
        battle = core.Battle.__new__(core.Battle)
        battle._cfg = None
        presses, performs = [], []
        device = types.SimpleNamespace(perform=lambda *a: performs.append(a),
                                       touch=lambda *a: None,
                                       press=lambda *a: presses.append(a))
        with patch.object(core, 'Detect', _make_detect(turn_begin_after=2, servant_select=True)), \
                patch.object(core, 'fuse', fuse), \
                patch.object(core, 'current_device', lambda: device), \
                patch.object(core, 'schedule', _fake_schedule()), \
                patch.object(core, 'notify_set_content', lambda *a: None), \
                patch.object(core, 'get_current_task', lambda: 'battle'):
            battle.formation()
        self.assertEqual(presses, [('\x1B',), ('\x1B',)])
        self.assertEqual(performs, [])

    def test_main_formation_servant_select_limit_raises(self):
        # 连续进入从者选择达上限（编队不符合关卡要求）→ ScriptStop(STALL)
        core = _import_heavy('scripts.battle.core')
        fuse = _FakeFuse()
        main = core.Main.__new__(core.Main)
        main._cfg = None
        device = types.SimpleNamespace(perform=lambda *a: None,
                                       touch=lambda *a: None, press=lambda *a: None)
        with patch.object(core, 'Detect', _make_detect(servant_select=True)), \
                patch.object(core, 'fuse', fuse), \
                patch.object(core, 'current_device', lambda: device), \
                patch.object(core, 'schedule', _fake_schedule()), \
                patch.object(core, 'skip_plot', lambda cfg: None):
            with self.assertRaises(ScriptStop) as cm:
                main.formation()
        self.assertEqual(cm.exception.kind, StopKind.STALL)
        self.assertEqual(cm.exception.reason, '编队不符合关卡要求')

    def test_attack_key_loop_raises_after_limit(self):
        # 攻击键循环计数上限 20：恒未命中 → 20 次 perform 后 ScriptStop(STALL)
        core = _import_heavy('scripts.battle.core')
        performed = []
        stops = []
        with patch.object(core, 'schedule',
                          types.SimpleNamespace(stop=lambda *a, **k: stops.append(a),
                                                sleep=lambda t: None)):
            with self.assertRaises(ScriptStop) as cm:
                core.attack_key_loop(lambda: False, lambda: performed.append(1))
        self.assertEqual(len(performed), 20)
        self.assertEqual(cm.exception.kind, StopKind.STALL)
        self.assertEqual(cm.exception.reason, '攻击界面未出现')
        self.assertEqual(stops, [('攻击界面未出现',)])   # 先置停止令牌（kind 经令牌恢复）

    def test_attack_key_loop_returns_on_hit(self):
        core = _import_heavy('scripts.battle.core')
        performed = []
        with patch.object(core, 'schedule', _fake_schedule()):
            self.assertIsNone(core.attack_key_loop(lambda: True, lambda: performed.append(1)))
            self.assertEqual(performed, [])              # 命中即返回，不按攻击
            seq = iter([False] * 5 + [True])             # 第 6 次检查命中
            core.attack_key_loop(lambda: next(seq), lambda: performed.append(1))
        self.assertEqual(performed, [1] * 5)

    def test_attack_key_loop_limit_param(self):
        core = _import_heavy('scripts.battle.core')
        performed = []
        with patch.object(core, 'schedule', _fake_schedule()):
            with self.assertRaises(ScriptStop):
                core.attack_key_loop(lambda: False, lambda: performed.append(1), limit=3)
        self.assertEqual(len(performed), 3)

    def test_turn_proc_wires_attack_key_loop(self):
        # turnProc 内联调用点核对（方法经 log_meta→logit 包装，剥 __wrapped__ 再看字节码）
        core = _import_heavy('scripts.battle.core')
        fn = getattr(core.Battle.turnProc, '__wrapped__', core.Battle.turnProc)
        self.assertIn('attack_key_loop', fn.__code__.co_names)


# ==================== ③ ctx.last_stop 终态记录（service._run_task） ====================

class TestLastStopRecording(unittest.TestCase):
    """service._run_task 收尾写 ctx.last_stop：正常完成 kind=None / ScriptStop 带 kind"""

    def _make_service(self):
        svc = _import_heavy('scripts.task.service').TaskService()
        return svc

    def _make_ctx(self):
        return types.SimpleNamespace(name='测试', schedule=_FakeCtxSchedule(),
                                     token=None, last_stop='sentinel-old',
                                     guardian_thread=None, skip_thread=None)

    def _import_heavy_deps(self):
        _import_heavy('scripts.task.service')
        _import_heavy('scripts.battle.runtime')      # _run_task 调用期惰性导入，预热

    def test_code2_with_cancelled_token_restores_kind(self):
        # 脚本任务路径：ScriptStop 被 manager._task_wrapper 消费为 (None,'任务已停止')，
        # 本层无 except ScriptStop——kind/reason 经本轮停止令牌恢复（cancel 首次生效）
        self._import_heavy_deps()
        svc_mod = _import_heavy('scripts.task.service')
        svc = svc_mod.TaskService()
        svc.finished.connect(lambda *a: None)
        token = _FakeStopToken(kind=StopKind.STALL, reason='编队停滞')

        class _TokSchedule(_FakeCtxSchedule):
            def __init__(self, tok):
                self._tok = tok

            def new_token(self):
                return self._tok                     # round_token 捕获本令牌

        ctx = types.SimpleNamespace(name='测试', schedule=_TokSchedule(token),
                                    token=None, last_stop='sentinel-old',
                                    guardian_thread=None, skip_thread=None)
        req = svc_mod.TaskRequest(func=lambda: ('任务已停止', 2),   # 模拟 manager 消费后的载荷
                                  display_name='脚本任务', config_name='测试')
        svc._run_task(req, ctx)
        self.assertEqual(ctx.last_stop, {'kind': 'STALL', 'reason': '编队停滞'})

    def test_code2_generic_token_records_none_kind(self):
        # 令牌未携带种类（GENERIC/未取消——如中途检查点外的一般终止）：kind=None
        self._import_heavy_deps()
        svc_mod = _import_heavy('scripts.task.service')
        svc = svc_mod.TaskService()
        svc.finished.connect(lambda *a: None)
        ctx = self._make_ctx()
        req = svc_mod.TaskRequest(func=lambda: ('任务已停止', 2),
                                  display_name='一般终止', config_name='测试')
        svc._run_task(req, ctx)
        self.assertEqual(ctx.last_stop, {'kind': None, 'reason': '任务已停止'})

    def test_normal_completion_records_none_kind(self):
        self._import_heavy_deps()
        svc = self._make_service()
        done = []
        svc.finished.connect(lambda cfg, msg, code: done.append((cfg, msg, code)))
        ctx = self._make_ctx()
        req = _import_heavy('scripts.task.service').TaskRequest(
            func=lambda: 'ok', display_name='功能任务', config_name='测试')
        svc._run_task(req, ctx)
        self.assertEqual(ctx.last_stop, {'kind': None, 'reason': 'ok'})
        self.assertEqual(done, [('测试', 'ok', 1)])   # finished 发射在后（先写终态再 emit）

    def test_script_stop_records_kind(self):
        self._import_heavy_deps()
        svc = self._make_service()
        done = []
        svc.finished.connect(lambda cfg, msg, code: done.append((cfg, msg, code)))
        ctx = self._make_ctx()

        def boom():
            raise ScriptStop('编队停滞', kind=StopKind.STALL)

        req = _import_heavy('scripts.task.service').TaskRequest(
            func=boom, display_name='停滞任务', config_name='测试')
        svc._run_task(req, ctx)
        self.assertEqual(ctx.last_stop, {'kind': 'STALL', 'reason': '编队停滞'})
        self.assertEqual(done, [('测试', 'Script Stopped: 编队停滞', 2)])

    def test_script_stop_fused_records_kind(self):
        self._import_heavy_deps()
        svc = self._make_service()
        svc.finished.connect(lambda *a: None)
        ctx = self._make_ctx()

        def boom():
            raise ScriptStop('Fused', kind=StopKind.FUSED)

        req = _import_heavy('scripts.task.service').TaskRequest(
            func=boom, display_name='熔断任务', config_name='测试', silent=True)   # silent 免 toast
        svc._run_task(req, ctx)
        self.assertEqual(ctx.last_stop, {'kind': 'FUSED', 'reason': 'Fused'})


class TestForceStop(unittest.TestCase):
    def test_partial_reset(self):
        from unittest.mock import Mock
        context = _import_heavy('scripts.task.context')
        stuck, done, failed = Mock(), Mock(), Mock()
        stuck.name, done.name, failed.name = 'A', 'B', 'C'
        stuck.is_running = True
        done.is_running = failed.is_running = False
        failed.reset_device.return_value = False
        with patch.object(context, 'all_contexts', return_value=[stuck, done, failed]), \
                patch.object(context, 'reset_runtime_state') as reset:
            result = context.force_stop_all(timeout=0)
            reset.assert_not_called()
        self.assertFalse(result['success'])
        self.assertEqual(result['still_running'], ['A'])
        self.assertEqual(result['reset_failed'], ['C'])
        self.assertEqual(result['reset'], ['B'])
        stuck.reset_device.assert_not_called()
        stuck.schedule.stop.assert_called_once_with('Force stop', kind=StopKind.FORCE_STOP)


class TestEventsKind(unittest.TestCase):
    """task.finished 映射读 get_context(cfg).last_stop；缺失/形状不符 → null"""

    def setUp(self):
        self.bus = events.EventBus()
        p = patch.object(events, '_bus', self.bus)
        p.start()
        self.addCleanup(p.stop)
        self.svc = types.SimpleNamespace(submitted=FakeSignal(), finished=FakeSignal())
        self.assertTrue(events.bind_task_service(self.svc))
        self.addCleanup(events.unbind_task_service)

    def _finished_events(self):
        return [e for e in self.bus.query(0)[0] if e['type'] == 'task.finished']

    def test_kind_from_last_stop(self):
        ctx = _ctx(name='A', last_stop={'kind': 'STALL', 'reason': '编队停滞'})
        with _stub_ctx_module([ctx]):
            self.svc.finished.emit('A', 'Script Stopped: 编队停滞', 2)
        data = self._finished_events()[-1]['data']
        self.assertEqual(data['kind'], 'STALL')
        self.assertEqual(data['status'], 'terminated')

    def test_kind_none_on_normal_completion(self):
        ctx = _ctx(name='B', last_stop={'kind': None, 'reason': 'Done'})
        with _stub_ctx_module([ctx]):
            self.svc.finished.emit('B', 'Done', 1)
        self.assertIsNone(self._finished_events()[-1]['data']['kind'])

    def test_kind_null_when_context_unknown(self):
        with _stub_ctx_module():
            self.svc.finished.emit('C', 'Done', 1)
        self.assertIsNone(self._finished_events()[-1]['data']['kind'])

    def test_kind_null_when_last_stop_missing_or_malformed(self):
        # 旧上下文无 last_stop 属性 / 形状不符（str）：一律 null 不阻断
        for ctx in (_ctx(name='D'), _ctx(name='E', last_stop='legacy')):
            with _stub_ctx_module([ctx]):
                self.svc.finished.emit(ctx.name, 'Done', 1)
            self.assertIsNone(self._finished_events()[-1]['data']['kind'])


# ==================== ③ task/start 同步等待（confirm.task_start wait） ====================

class TestTaskWait(unittest.IsolatedAsyncioTestCase):
    async def test_wait_until_thread_exits_and_replay(self):
        import asyncio
        svc = _import_heavy('scripts.task.service')
        release = threading.Event()
        th = threading.Thread(target=release.wait, args=(3,))
        run = svc.TaskRun(th, 'battle')
        ctx = types.SimpleNamespace(name='默认', run=run)
        th.start()
        try:
            with patch.object(ctxbind, 'resolve_ctx', return_value=ctx):
                self.assertEqual(confirm.current_run('默认', run.run_id), (ctx, run))
                with self.assertRaises(ApiError):
                    confirm.current_run('默认', 'previous')
            cancelled = asyncio.create_task(confirm.wait_task(ctx, run))
            await asyncio.sleep(0)
            cancelled.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await cancelled
            self.assertFalse(run.done.cancelled())
            waiting = asyncio.create_task(confirm.wait_task(ctx, run))
            run.code = 2
            run.stop = {'kind': 'FUSED', 'reason': 'test'}
            run.finished = run.started + 5
            run.done.set_result(None)
            await asyncio.sleep(0.05)
            self.assertFalse(waiting.done())
            with patch.object(confirm, '_battle_state_safe', return_value=None):
                release.set()
                result = await waiting
            self.assertFalse(th.is_alive())
            self.assertEqual(result['duration_s'], 5)
            self.assertEqual(result['kind'], 'FUSED')
            self.assertEqual(result['run_id'], run.run_id)
            self.assertEqual(result, await confirm.wait_task(ctx, run))
        finally:
            release.set()
            th.join()

    async def test_idle(self):
        self.assertEqual(await confirm.wait_task(None, None), {'done': False, 'running': False})

    def test_shots_bounded_by_run(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(confirm, '_logs_dir', return_value=folder):
            for name, ts in [('Stop_1', 10), ('Fuse_2', 20), ('Stop_3', 30), ('other', 20)]:
                file = pathlib.Path(folder, name + '.png')
                file.touch()
                os.utime(file, (ts, ts))
            self.assertEqual(confirm._collect_shots(15, 25), ['Fuse_2'])
