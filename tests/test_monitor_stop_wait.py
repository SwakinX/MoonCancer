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
  不符 → null）；confirm.task_start wait（假 task_service.finished + ev 置位
  线程 → 终态含 kind/status/shots/battle_state；超时 → waited:false 运行快照；
  提交失败解绑；参数校验）；server _h_task_start 透传 wait/wait_timeout 与
  202/200 判定。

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
import time
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

from api import confirm, ctxbind, events, registry, server  # noqa: E402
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


def _make_detect(turn_begin_after=None, battle_formation=False):
    """Detect 替身工厂：isTurnBegin 第 N 次调用后转 True（None=恒 False）；
    cache.isBattleFormation 控制编队分支（stall_tick 仅在该分支内驱动）"""
    calls = {'n': 0}

    class _Detect:
        class cache:
            isBattleFormation = staticmethod(lambda: battle_formation)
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


class TestForceStopLastStop(unittest.TestCase):
    """force_stop_all 收尾写 ctx.last_stop（FORCE_STOP 终态记录，先写后 emit）。

    不写则 wait 终态/事件富化方读到上一轮残留（service.py 已知债务，本处
    补齐 FORCE_STOP 口径）；emit 槽内断言 last_stop 已写入——先写后 emit
    与 _run_task finally 的时序语义一致。"""

    def test_force_stop_records_last_stop_before_emit(self):
        svc_mod = _import_heavy('scripts.task.service')
        svc = svc_mod.TaskService()
        running_ctx = types.SimpleNamespace(
            name='测试', is_running=True,
            schedule=types.SimpleNamespace(stop=lambda *a, **k: None),
            last_stop='sentinel-old')
        idle_ctx = types.SimpleNamespace(name='闲置', is_running=False,
                                         last_stop='untouched-sentinel')
        order = []            # finished 槽内先断言 last_stop 已写（时序），再记调用

        def _slot(cfg, msg, code):
            self.assertEqual(running_ctx.last_stop,
                             {'kind': 'FORCE_STOP', 'reason': '强制结束'})
            order.append((cfg, msg, code))

        svc.finished.connect(_slot)
        ctx_stub = types.SimpleNamespace(
            all_contexts=lambda: [running_ctx, idle_ctx],
            force_stop_all=lambda: [running_ctx])
        signal_stub = types.SimpleNamespace(
            signal=types.SimpleNamespace(
                set_status_for=types.SimpleNamespace(emit=lambda *a: None)))
        translate_stub = types.SimpleNamespace(translate=lambda ctx_, text: text)
        with patch.dict(sys.modules, {'scripts.task.context': ctx_stub,
                                      'common.signal': signal_stub}), \
                patch.object(svc_mod, 'QCoreApplication', translate_stub):
            contexts = svc.force_stop_all()
        self.assertEqual(contexts, [running_ctx])
        self.assertEqual(order, [('测试', '强制结束', 2)])       # finished 照常发射
        self.assertEqual(idle_ctx.last_stop, 'untouched-sentinel')   # 非运行上下文不动


# ==================== ③ events.task.finished kind 富化 ====================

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

class TestTaskStartWait(unittest.TestCase):
    """wait=True 同步终态 / 超时快照 / 提交失败解绑 / 参数校验 / server 透传"""

    def setUp(self):
        self.fake_svc = types.SimpleNamespace(finished=FakeSignal())
        self.ctx = _ctx(name='默认', last_stop={'kind': 'STALL', 'reason': '编队停滞'})
        # scripts.task.service / scripts.task.context 桩（等待器与终态读取的注入点）
        for patcher in (_stub_service_module(self.fake_svc), _stub_ctx_module([self.ctx])):
            patcher.start()
            self.addCleanup(patcher.stop)
        p = patch.object(ctxbind, 'resolve_ctx', lambda cfg=None: self.ctx)
        p.start()
        self.addCleanup(p.stop)
        # registry.invoke 桩：battle_state / task_status
        def fake_invoke(name, cfg=None, **kwargs):
            if name == 'battle_state':
                return {'cfg': cfg, 'in_battle': False, 'screen': {}}
            if name == 'task_status':
                return {'cfg': cfg, 'running': True, 'current_task': None,
                        'last_task': 'battle', 'goal': {}}
            raise ApiError('NOT_FOUND', f'未知工具: {name}')
        p = patch.object(registry, 'invoke', fake_invoke)
        p.start()
        self.addCleanup(p.stop)
        # logs 目录 → 临时目录（shots 扫描）
        self.logs = tempfile.mkdtemp(prefix='mc_monitor_logs_')
        p = patch.object(confirm, '_logs_dir', lambda: self.logs)
        p.start()
        self.addCleanup(p.stop)
        self.submitted = []
        self._submit_p = None

    def _patch_submit(self, fn):
        self._submit_p = patch.object(confirm, '_submit_task', fn)
        self._submit_p.start()
        self.addCleanup(self._submit_p.stop)

    def _make_shot(self, stem, mtime_offset=0.0):
        path = os.path.join(self.logs, stem + '.png')
        with open(path, 'wb') as f:
            f.write(b'png')
        ts = time.time() + mtime_offset
        os.utime(path, (ts, ts))

    def test_wait_false_unchanged_202(self):
        # wait=False：{'accepted': True}，不连 finished
        # （缺省为同步等待——异步必须显式 wait=false）
        self._patch_submit(lambda c, t, a, count=None, quest_pos=None, config_override=None: True)
        out = confirm.task_start(cfg='默认', task='battle', wait=False)
        self.assertEqual(out, {'accepted': True})
        self.assertEqual(self.fake_svc.finished.slots, [])

    def test_default_wait_sync_terminal(self):
        # wait 缺省 true——受理后同步阻塞至终态（与显式 wait=true 同路径）
        def fake_submit(c, t, a, count=None, quest_pos=None, config_override=None):
            self.ctx.last_stop = {'kind': None, 'reason': 'ok'}
            self.fake_svc.finished.emit(c, 'ok', 1)             # 模拟任务线程发射
            return True

        self._patch_submit(fake_submit)
        out = confirm.task_start(cfg='默认', task='battle')     # 无 wait → 缺省同步
        self.assertEqual(out['accepted'], True)
        self.assertEqual(out['done'], True)
        self.assertEqual((out['code'], out['status']), (1, 'completed'))
        self.assertEqual(self.fake_svc.finished.slots, [])      # 用完即解绑

    def test_wait_task_idle_never_ran(self):
        # /v1/task/wait 空闲且从未运行：立即返回不等待，不挂 finished 槽
        self.ctx.is_running = False
        self.ctx.last_stop = None
        out = confirm.wait_task(cfg='默认')
        self.assertEqual(out, {'done': False, 'running': False})
        self.assertEqual(self.fake_svc.finished.slots, [])

    def test_wait_task_idle_after_finish_replay(self):
        # 空闲但刚结束：补查路径——上次终态即返（finished 载荷已失：
        # code/status 置 null，kind/reason 读 last_stop，无受理标记）
        self.ctx.is_running = False
        self.ctx.last_stop = {'kind': 'FUSED', 'reason': '陌生弹窗'}
        with patch.object(confirm, '_last_started_ts', lambda n: None):
            out = confirm.wait_task(cfg='默认')
        self.assertEqual(out['done'], True)
        self.assertIsNone(out['code'])
        self.assertIsNone(out['status'])
        self.assertEqual((out['kind'], out['reason']), ('FUSED', '陌生弹窗'))
        self.assertNotIn('accepted', out)
        self.assertEqual(self.fake_svc.finished.slots, [])

    def test_wait_task_running_blocks_until_finish(self):
        # 运行中挂接 → 无超时阻塞至 finished → 终态载荷；finally 解绑
        self.ctx.is_running = True
        out = {}

        def run():
            out['value'] = confirm.wait_task(cfg='默认')

        th = threading.Thread(target=run, daemon=True)
        th.start()
        deadline = time.time() + 3
        while not self.fake_svc.finished.slots and time.time() < deadline:
            time.sleep(0.02)
        self.assertTrue(self.fake_svc.finished.slots)           # 已挂上等待
        self.ctx.last_stop = {'kind': 'FUSED', 'reason': '陌生弹窗'}
        for slot in list(self.fake_svc.finished.slots):
            slot('默认', '熔断停止', 2)
        th.join(timeout=3)
        payload = out['value']
        self.assertEqual(payload['done'], True)
        self.assertEqual((payload['code'], payload['status'], payload['kind']),
                         (2, 'terminated', 'FUSED'))
        self.assertNotIn('accepted', payload)                   # 重挂路径无受理标记
        self.assertEqual(self.fake_svc.finished.slots, [])      # 用完即解绑

    def test_wait_returns_final_state(self):
        # 假信号同步置位（任务"秒完成"）：终态 dict 含 kind/status/shots/battle_state
        self._make_shot('Fuse_00_old', mtime_offset=-60)              # 旧文件：不在窗口
        self._make_shot('SpecialDrop_2026-11-21_10.00.06.000')        # 掉落记录：不扫描
        with open(os.path.join(self.logs, 'Fuse_99_noext'), 'wb') as f:
            f.write(b'x')                                             # 无 .png 后缀：不扫描

        def fake_submit(c, t, a, count=None, quest_pos=None, config_override=None):
            # 模拟任务执行期落盘（submit 之后、finished 之前）
            self._make_shot('Fuse_00_2026-11-21_10.00.00.123')        # 熔断现场
            self._make_shot('Stop_2026-11-21_10.00.05.456')           # 停止现场（含 STALL）
            self.fake_svc.finished.emit(c, 'Script Stopped: 编队停滞', 2)   # 模拟任务线程发射
            return True

        self._patch_submit(fake_submit)
        out = confirm.task_start(cfg='默认', task='battle', wait=True)
        self.assertEqual(out['accepted'], True)
        self.assertEqual(out['waited'], True)
        self.assertEqual(out['code'], 2)
        self.assertEqual(out['status'], 'terminated')
        self.assertEqual(out['kind'], 'STALL')       # ctx.last_stop['kind']
        self.assertEqual(out['reason'], '编队停滞')
        self.assertGreaterEqual(out['duration_s'], 0.0)
        self.assertEqual(out['battle_state'], {'cfg': '默认', 'in_battle': False, 'screen': {}})
        self.assertEqual(out['shots'], ['Fuse_00_2026-11-21_10.00.00.123',
                                        'Stop_2026-11-21_10.00.05.456'])
        self.assertEqual(self.fake_svc.finished.slots, [])   # 用完即 disconnect

    def test_wait_wakes_from_emitter_thread(self):
        # finished 由另一线程延迟置位（模拟真实任务线程）：wait 阻塞至置位
        self.ctx.last_stop = {'kind': None, 'reason': 'Done'}   # 正常完成终态
        def fake_submit(c, t, a, count=None, quest_pos=None, config_override=None):
            def worker():
                time.sleep(0.15)
                self.fake_svc.finished.emit(c, 'Done', 1)
            threading.Thread(target=worker, daemon=True).start()
            return True

        self._patch_submit(fake_submit)
        t0 = time.monotonic()
        out = confirm.task_start(cfg='默认', task='battle', wait=True)
        self.assertGreaterEqual(time.monotonic() - t0, 0.1)
        self.assertEqual((out['waited'], out['code'], out['status']), (True, 1, 'completed'))
        self.assertIsNone(out['kind'])               # 正常完成 kind=None
        self.assertEqual(out['reason'], 'Done')
        self.assertEqual(out['shots'], [])           # 无现场落盘

    def test_wait_no_server_timeout_by_design(self):
        # 设计口径：wait 无服务端超时——不传任何超时参数，接口签名
        # 即"阻塞至终态"；慢任务由客户端自行断开（终态经事件流补查）
        import inspect
        sig = inspect.signature(confirm.task_start)
        self.assertNotIn('wait_timeout', sig.parameters)
        self.ctx.last_stop = {'kind': None, 'reason': 'Done'}
        self._patch_submit(lambda c, t, a, count=None, quest_pos=None, config_override=None: True)
        th = threading.Thread(
            target=lambda: self.fake_svc.finished.emit('默认', 'Done', 1), daemon=True)
        self._patch_submit(lambda c, t, a, count=None, quest_pos=None, config_override=None:
                           (time.sleep(0.2), th.start()) and True)
        out = confirm.task_start(cfg='默认', task='battle', wait=True)
        self.assertEqual((out['waited'], out['code']), (True, 1))
        self.assertEqual(self.fake_svc.finished.slots, [])   # 用完即 disconnect

    def test_submit_failure_disconnects(self):
        self._patch_submit(lambda *a, **k: False)
        with self.assertRaises(ApiError):
            confirm.task_start(cfg='默认', task='battle', wait=True)
        self.assertEqual(self.fake_svc.finished.slots, [])

    def test_submit_raise_disconnects(self):
        def boom(*a, **k):
            raise RuntimeError('ui_call 超时')

        self._patch_submit(boom)
        with self.assertRaises(RuntimeError):
            confirm.task_start(cfg='默认', task='battle', wait=True)
        self.assertEqual(self.fake_svc.finished.slots, [])

    def test_wait_param_validation(self):
        self._patch_submit(lambda c, t, a, count=None, quest_pos=None, config_override=None: True)
        # wait 需严格布尔（无 wait_timeout 参数——阻塞至终态由设计保证）
        for kwargs in ({'wait': 'yes'}, {'wait': 1}):
            with self.assertRaises(ApiError) as cm:
                confirm.task_start(cfg='默认', task='battle', **kwargs)
            self.assertEqual(cm.exception.code, VALIDATION)
        self.assertEqual(self.submitted, [])
        self.assertEqual(self.fake_svc.finished.slots, [])
        # wait=False 正常受理
        out = confirm.task_start(cfg='默认', task='battle', wait=False)
        self.assertEqual(out, {'accepted': True})


# ==================== ③ server 透传与 202/200 判定 ====================

class TestServerTaskStartWait(unittest.TestCase):
    """_h_task_start：wait/timeout 透传；缺省同步（wait=true → 200 终态），
    显式 wait=false → 202（异步原语义保留）"""

    def _call(self, body):
        req = server._Request(query={}, body=body, match=None, path='/v1/task/start')
        return server._h_task_start(req)

    def test_passthrough_and_status_codes(self):
        calls = []

        def fake_task_start(**kwargs):
            calls.append(kwargs)
            if kwargs.get('wait'):
                return {'accepted': True, 'waited': True, 'code': 1, 'status': 'completed'}
            return {'accepted': True}

        with patch.object(confirm, 'task_start', fake_task_start):
            status, out = self._call({'task': 'battle', 'wait': True})
            self.assertEqual(status, 200)            # wait=true → 200（终态）
            self.assertEqual(out['waited'], True)
            self.assertEqual(calls[-1], {'cfg': None, 'task': 'battle', 'auto_start': True,
                                         'count': None, 'quest_pos': None, 'config_override': None,
                                         'wait': True})
            status, out = self._call({'task': 'battle'})             # 缺省 → 同步等待
            self.assertEqual(status, 200)
            self.assertEqual(out['waited'], True)
            self.assertIs(calls[-1]['wait'], True)
            status, out = self._call({'task': 'battle', 'wait': False})
            self.assertEqual((status, out), (202, {'accepted': True}))   # 显式异步 → 202
            # body 里残留的 wait_timeout 被忽略（无此参数）
            status, _ = self._call({'task': 'battle', 'wait': True, 'wait_timeout': 5})
            self.assertEqual(status, 200)
            self.assertNotIn('wait_timeout', calls[-1])


if __name__ == '__main__':
    unittest.main()
