# coding:utf-8
"""config_override（POST /v1/task/start 临时配置覆盖）单测：全部离线可跑。

覆盖：
- 校验（复用 plans 白名单/单字段校验，与 PATCH /v1/plans/{cfg} 同口径）：未知
  字段 400 带合法字段表、非法 enum 400 带 allowed、非 object 400、
  main+skip_plot=false 400、空对象 {} 视为未传（no-op）；
- 确认门预检用覆盖后的有效 APPLEKIND（覆盖成彩苹果触发 apple 门；未覆盖不变）；
- 生命周期（真 TaskContext + TaskService._run_task，func 任务）：任务内读到
  覆盖值（含全局 cfg 代理与 fuse.max 同步）、finished 后恢复原值、磁盘
  config.json 未被改（内容+mtime 对比）；
- R1：覆盖激活期间 reload_config——覆盖字段保持覆盖值、未覆盖字段取磁盘新值、
  fuse.max 同步；无覆盖时 reload 行为不变；
- R2：replay_config_override 对 build_config 新建实例生效（崩溃恢复同参）与
  runtime._launch_fgo_loop 接线（replay 先于 useUpAP=False 兜底）；
- 覆盖后的 battleCount 生效
  （service.py 239 行回退表达式，经真实任务固化）；
- task.started 事件载荷带 config_override（一次性消费，未传 null）；
- 恢复无泄漏：带覆盖任务结束后，再跑不带覆盖的任务读到原值。

重依赖模块（common.logger 的 ../logs 导入副作用、scripts.battle.runtime 导入链）
经 _import_heavy 以临时 cwd 导入（进程内缓存一次，test_monitor_stop_wait 同约定）；
TaskContext 的日志 handler 副作用落临时目录，零仓库污染。约定：sys.path 指向
MoonCancer 包目录。
"""
import importlib
import inspect
import json
import os
import pathlib
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

from api import confirm, ctxbind, events, plans  # noqa: E402
from api.errors import VALIDATION, ApiError  # noqa: E402
from common.const import APPLE  # noqa: E402

# 重依赖模块导入的临时 cwd（common.logger 的 ../logs 副作用落在此处）
_HEAVY_TMP = tempfile.mkdtemp(prefix='mc_override_')
_HEAVY_CACHE = {}


def _import_heavy(module_name):
    """重依赖模块导入：临时 cwd 承接 common.logger 的 ../logs 导入副作用，
    结果缓存（scripts.battle.runtime 导入链较重，进程内只导入一次）"""
    if module_name not in _HEAVY_CACHE:
        prev = os.getcwd()
        os.chdir(_HEAVY_TMP)
        try:
            _HEAVY_CACHE[module_name] = importlib.import_module(module_name)
        finally:
            os.chdir(prev)
    return _HEAVY_CACHE[module_name]


# ==================== 假对象 ====================

def _stub_ctx_module(get_context=None):
    """scripts.task.context 桩：get_context 可注入（真实模块有 common.logger
    导入副作用，轻量测试不得触发）"""
    stub = types.SimpleNamespace(
        get_context=get_context or (lambda name: None),
        all_contexts=lambda: [])
    return patch.dict(sys.modules, {'scripts.task.context': stub})


def _write_config(cfg_root, name, obj):
    """写 <cfg_root>/<name>/config.json（键组与 ConfigItem key 对齐）"""
    d = os.path.join(cfg_root, name)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, 'config.json')
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=4)
    return path


def _bump_mtime(path, delta=5.0):
    """显式推后 mtime：保证 reload_config 的 mtime 去重判定视为已变化"""
    st = os.stat(path)
    os.utime(path, (st.st_atime + delta, st.st_mtime + delta))


# ==================== 校验（api 层，复用 plans 口径） ====================

class TestStartOverrideValidation(unittest.TestCase):
    """task_start 的 config_override 校验：白名单/值域/类型/特判/空对象语义"""

    def setUp(self):
        self.bus = events.EventBus()
        p = patch.object(events, '_bus', self.bus)
        p.start()
        self.addCleanup(p.stop)
        self.captured = []
        def submit(req):
            self.captured.append(vars(req))
            self.bus.on_task_submitted(req.config_name)
            return True

        p = patch.dict(sys.modules, {
            'scripts.notify': types.SimpleNamespace(ui_call=lambda fn, timeout: fn()),
            'scripts.task.service': types.SimpleNamespace(TaskRequest=types.SimpleNamespace,
                                                         task_service=types.SimpleNamespace(submit=submit)),
        })
        p.start()
        self.addCleanup(p.stop)
        # 默认 ctx：持久配置为铜苹果（APPLEKIND=3）
        ctx = types.SimpleNamespace(name='默认', run=True,
                                    cfg=types.SimpleNamespace(APPLEKIND=3),
                                    is_running=False)
        p = patch.object(ctxbind, 'resolve_ctx', lambda cfg=None: ctx)
        p.start()
        self.addCleanup(p.stop)

    def _start(self, override=None, task='battle'):
        return confirm.task_start(cfg='默认', task=task, config_override=override)

    def test_unknown_field_400_with_field_table(self):
        with self.assertRaises(ApiError) as cm:
            self._start({'battle_count': 2, 'nope': 1})
        err = cm.exception
        self.assertEqual((err.code, err.http_status), (VALIDATION, 400))
        self.assertEqual(err.detail['unknown'], ['nope'])
        self.assertEqual(err.detail['fields'], [s.snake for s in plans.FIELD_SPECS])
        self.assertEqual(self.captured, [])                  # 未受理

    def test_non_object_400(self):
        for bad in ([1, 2], 'x', 5, 1.5, True):
            with self.assertRaises(ApiError) as cm:
                self._start(bad)
            self.assertEqual((cm.exception.code, cm.exception.http_status),
                             (VALIDATION, 400), bad)
        self.assertEqual(self.captured, [])

    def test_enum_invalid_400_with_allowed(self):
        with self.assertRaises(ApiError) as cm:
            self._start({'eat_apple': '大苹果'})
        err = cm.exception
        self.assertEqual(err.code, VALIDATION)
        self.assertEqual(err.detail['allowed'], list(APPLE))     # 五种苹果明细
        self.assertEqual(err.detail['field'], 'eat_apple')

    def test_value_domain_and_type_checks(self):
        for bad in ({'battle_count': 0}, {'fuse_frames': 29},
                    {'skip_plot': 'true'}, {'region': 3}):
            with self.assertRaises(ApiError) as cm:
                self._start(bad)
            self.assertEqual(cm.exception.code, VALIDATION, bad)
            self.assertIn('field', cm.exception.detail)
        self.assertEqual(self.captured, [])

    def test_main_skip_plot_false_accepted(self):
        # skip_plot=false 全任务合法（想看剧情是显式意图；缺省仍由 submit
        # 预置跳剧情，覆盖在任务线程内后应用者胜）
        out = self._start({'skip_plot': False}, task='main')
        self.assertTrue(out[1])
        self.assertEqual(self.captured[0]['config_override'], {'skip_plot': False})

    def test_main_skip_plot_true_accepted(self):
        # 显式 True 同样合法（与缺省预置同值，无行为差异）
        out = self._start({'skip_plot': True}, task='main')
        self.assertTrue(out[1])
        self.assertEqual(self.captured[0]['config_override'], {'skip_plot': True})

    def test_non_main_skip_plot_false_accepted(self):
        # 特判仅限 main：battle 任务覆盖 skip_plot=False 合法
        out = self._start({'skip_plot': False})
        self.assertTrue(out[1])
        self.assertEqual(self.captured[0]['config_override'], {'skip_plot': False})

    def test_empty_override_noop(self):
        # {} 与 None 等价：视为未传（不换名、不登记事件载荷、不触发门）
        for ov in ({}, None):
            out = self._start(ov)
            self.assertTrue(out[1])
            self.assertEqual(self.captured[-1]['config_override'], None)
            self.assertIsNone(self.bus.pop_pending_override('默认'))

    def test_snake_to_attr_mapping_at_api_layer(self):
        # TaskRequest 存 {ConfigItem 属性名: 值}；换名在 api 层完成
        self._start({'battle_count': 5, 'eat_apple': '金苹果', 'use_up_ap': True})
        self.assertEqual(self.captured[0]['config_override'],
                         {'battleCount': 5, 'eatApple': '金苹果', 'useUpAP': True})

    def test_task_start_registers_one_shot_event_payload(self):
        self._start({'battle_count': 5, 'fuse_frames': 88})
        self.assertEqual(self.bus.query(0)[0][-1]['data']['config_override'],
                         {'battle_count': 5, 'fuse_frames': 88})
        self.assertIsNone(self.bus.pop_pending_override('默认'))


# ==================== task.started 事件载荷 ====================

class TestStartedEventPayload(unittest.TestCase):
    """config_override 经总线一次性载荷进 task.started（未传 null）"""

    def _emit_started(self, bus, cfg='A', display='W'):
        bus.on_task_submitted(cfg, display)

    def test_payload_carries_override_once(self):
        bus = events.EventBus()
        with _stub_ctx_module():
            bus.set_pending_override('A', {'battle_count': 5})
            self._emit_started(bus)
            evs = [e for e in bus.query(0)[0] if e['type'] == 'task.started']
            self.assertEqual(evs[-1]['data']['config_override'], {'battle_count': 5})
            self._emit_started(bus)                          # 未重新登记：一次性消费
            evs = [e for e in bus.query(0)[0] if e['type'] == 'task.started']
            self.assertIsNone(evs[-1]['data']['config_override'])

    def test_payload_null_without_override(self):
        bus = events.EventBus()
        with _stub_ctx_module():
            self._emit_started(bus, 'B')
            ev = [e for e in bus.query(0)[0] if e['type'] == 'task.started'][-1]
            self.assertIsNone(ev['data']['config_override'])
            self.assertEqual(ev['data']['display'], 'W')

    def test_clear_drops_pending(self):
        bus = events.EventBus()
        bus.set_pending_override('A', {'battle_count': 5})
        bus.clear()
        self.assertIsNone(bus.pop_pending_override('A'))


# ==================== FIELD_SPECS 属性映射（防漂移） ====================

class TestAttrMapping(unittest.TestCase):
    def test_attr_by_snake_covers_all_specs(self):
        self.assertEqual(set(plans.ATTR_BY_SNAKE), {s.snake for s in plans.FIELD_SPECS})
        for spec in plans.FIELD_SPECS:
            self.assertEqual(plans.ATTR_BY_SNAKE[spec.snake], spec.attr)


# ==================== 生命周期（真 TaskContext + service._run_task） ====================

class TestOverrideLifecycle(unittest.TestCase):
    """应用/恢复/reload 重放/R2 重放：真 TaskContext + func 任务全程离线"""

    def setUp(self):
        self._prev_cwd = os.getcwd()
        os.chdir(_HEAVY_TMP)            # 日志 handler（../logs/<方案名>/log.log）落临时目录
        self.addCleanup(os.chdir, self._prev_cwd)
        self.config_mod = _import_heavy('common.config')
        self.ctx_mod = _import_heavy('scripts.task.context')
        self.svc_mod = _import_heavy('scripts.task.service')
        _import_heavy('scripts.battle.runtime')   # _run_task 调用期惰性导入，预热
        self.tmp_cfg = tempfile.mkdtemp(prefix='mc_override_cfg_')
        self.name = 'ovr测试'
        self.cfg_path = _write_config(self.tmp_cfg, self.name,
                                      {'Scripts': {'BattleCount': 2}})
        p = patch.object(self.config_mod, 'config_dir', self.tmp_cfg)
        p.start()
        self.addCleanup(p.stop)
        self.ctx = self.ctx_mod.TaskContext(self.name)
        self.addCleanup(self._dispose_ctx)
        self.svc = self.svc_mod.TaskService()

    def _dispose_ctx(self):
        try:
            self.ctx.dispose()          # 清日志 handler 与注册（dispose 幂等）
        except Exception:
            pass

    def _snapshot(self):
        cfg = self.ctx.cfg
        return {a: getattr(cfg, a).value
                for a in ('battleCount', 'fuseFrames', 'useUpAP', 'skip_plot', 'eatApple')}

    def _run(self, override=None, probe=None):
        """跑一个 func 任务（silent，不触 toast）并返回 finished 记录"""
        if probe is None:
            def probe():
                return ('done', 1)
        done = []
        self.svc.finished.connect(lambda c, m, code: done.append((c, m, code)))
        req = self.svc_mod.TaskRequest(func=probe, display_name='ovr',
                                       config_name=self.name, silent=True,
                                       config_override=override)
        self.svc._run_task(req, self.ctx)
        return done

    def test_shared_backend_survives_plan_update_and_override(self):
        from scripts.device.base import DeviceBase
        backend, pm = Mock(), Mock()
        peer = types.SimpleNamespace(device=types.SimpleNamespace(I=backend), is_running=True)
        with patch.object(self.ctx_mod, 'all_contexts', return_value=[self.ctx, peer]), \
                patch.object(DeviceBase, 'connections', {'active': backend}):
            self.ctx.device = types.SimpleNamespace(I=backend, _ce=types.SimpleNamespace(pm=pm))
            plans._tool_plan_update(self.ctx, {'instance_id': 12})
            self.assertIsNone(self.ctx.device)
            pm.close_process.assert_called_once()
            self.ctx.device = types.SimpleNamespace(I=backend)
            self.ctx.apply_config_override({'vmProcessName': 'other.exe'})
            self.ctx.restore_config_override()
            self.assertIsNone(self.ctx.device)
            backend.reset.assert_not_called()
            self.assertIs(DeviceBase.connections['active'], backend)
            peer.device = None
            self.ctx.device = types.SimpleNamespace(I=backend)
            self.ctx.release_device()
            backend.reset.assert_called_once()
            self.assertFalse(DeviceBase.connections)

    def test_backend_is_reserved_while_peer_connects(self):
        from scripts.device.base import DeviceBase
        peer = self.ctx_mod.TaskContext('connecting')
        self.addCleanup(peer.dispose)
        with patch.object(self.ctx_mod, 'all_contexts', return_value=[self.ctx, peer]), \
                patch.object(DeviceBase, 'connections', {}):
            backend = DeviceBase.get_instance(self.ctx.cfg)
            self.ctx.device = types.SimpleNamespace(I=backend)
            self.assertIs(DeviceBase.get_instance(self.ctx.cfg, peer), backend)
            with patch.object(backend, 'reset') as reset:
                self.ctx.release_device()
                reset.assert_not_called()
                self.assertIn(backend, DeviceBase.connections.values())
                device = types.SimpleNamespace(I=backend)
                peer.finish_connection(device)
                self.assertIs(peer.device, device)
                self.assertIsNone(peer._connecting_backend)
                reset.assert_not_called()
                peer.release_device()
                reset.assert_called_once()

    def test_failed_connection_releases_only_last_backend_user(self):
        from scripts.device import controller
        from scripts.device.base import DeviceBase

        peer = self.ctx_mod.TaskContext('connecting')
        self.addCleanup(peer.dispose)
        cfg = types.SimpleNamespace(**{key: types.SimpleNamespace(value=value) for key, value in {
            'device': 'test', 'instanceID': 1, 'simulatorType': 'other', 'packageName': 'test',
            'launchCmdline': 'test', 'reisou': ['test'],
        }.items()})
        with patch.object(self.ctx_mod, 'all_contexts', return_value=[self.ctx, peer]), \
                patch.object(controller, 'current_ctx', return_value=peer), \
                patch.dict(controller.Device.types, {'other': DeviceBase}), \
                patch.object(DeviceBase, 'connections', {}):
            backend = DeviceBase.get_instance(cfg)
            self.ctx.device = types.SimpleNamespace(I=backend)
            backend.reset = Mock(side_effect=[OSError('busy'), None])

            def timeout(auto_start):
                self.assertIs(peer._connecting_backend, backend)
                if release_first:
                    self.ctx.release_device()
                backend.reset.assert_not_called()
                raise TimeoutError('not ready')

            with patch.object(controller.Device, 'run_simulator', side_effect=timeout):
                for release_first in (False, True):
                    with self.assertRaisesRegex(TimeoutError, 'not ready'):
                        controller.Device.getDevice(cfg)
                    self.assertIsNone(peer.device)
                    self.assertIsNone(peer._connecting_backend)
                    if not release_first:
                        self.assertIn(backend, DeviceBase.connections.values())
                        backend.reset.assert_not_called()

            backend.reset.assert_called_once()
            self.assertFalse(DeviceBase.connections)
            self.assertTrue(peer.release_device())
            self.assertTrue(self.ctx.release_device())
            self.assertEqual(backend.reset.call_count, 2)

    def test_force_stop_retries_only_failed_cleanup(self):
        from scripts.device.base import DeviceBase
        backend, pm = Mock(), Mock()
        pm.close_process.side_effect = [OSError('busy'), OSError('busy'), None]
        backend.reset.side_effect = [OSError('busy'), None]
        self.ctx.device = types.SimpleNamespace(I=backend, _ce=types.SimpleNamespace(pm=pm))
        with patch.object(self.ctx_mod, 'all_contexts', return_value=[self.ctx]), \
                patch.object(self.ctx_mod, 'reset_runtime_state') as reset, \
                patch.object(DeviceBase, 'connections', {'active': backend}):
            for _ in range(2):
                result = self.ctx_mod.force_stop_all()
                self.assertFalse(result['success'])
                self.assertEqual(result['reset_failed'], [self.name])
                self.assertIsNone(self.ctx.device)
                self.assertFalse(DeviceBase.connections)
                self.assertTrue(self.ctx_mod.runtime_state_dirty())
                reset.assert_not_called()
            self.assertTrue(self.ctx_mod.force_stop_all()['success'])
            reset.assert_called_once()
            self.assertEqual(pm.close_process.call_count, 3)
            self.assertEqual(backend.reset.call_count, 2)

    def test_connection_override_and_saved_settings(self):
        settings = {'launch_cmdline': 'Emulator.exe', 'instance_id': 2, 'device': '127.0.0.1:5555'}
        attrs = {plans.ATTR_BY_SNAKE[k]: v for k, v in settings.items()}
        before = plans.plan_detail(self.ctx.cfg, self.name)
        with patch.object(self.ctx, 'release_device') as release:
            self.ctx.apply_config_override(attrs)
            self.assertEqual(self.ctx.cfg.instanceID.value, 2)
            self.ctx.restore_config_override()
            self.assertEqual(release.call_count, 2)
            self.assertEqual(plans.plan_detail(self.ctx.cfg, self.name), before)
            self.ctx.ce_pid = 42
            plans._tool_plan_update(self.ctx, settings)
            self.assertEqual(release.call_count, 3)
        saved = self.config_mod.build_config(self.name)
        self.assertEqual({k: getattr(saved, k).value for k in attrs}, attrs)

    def test_apply_in_task_restore_after_disk_untouched(self):
        # 任务内读到覆盖值（含全局 cfg 代理与 fuse.max 同步）；结束后恢复原值；
        # 磁盘 config.json 内容与 mtime 均未被改（save=False 不落盘）
        from scripts.task.context import run_in_ctx
        seen = {}

        def probe():
            from common.config import cfg as proxy   # 任务线程内代理指向 ctx.cfg
            seen['proxy_battle'] = proxy.battleCount.value
            seen.update(self._snapshot())
            seen['fuse_max'] = self.ctx.fuse.max
            seen['apple_kind'] = self.ctx.cfg.APPLEKIND
            return ('done', 1)

        with open(self.cfg_path, 'rb') as f:
            disk_before = f.read()
        mtime_before = os.path.getmtime(self.cfg_path)

        done = self._run(override={'battleCount': 7, 'fuseFrames': 88, 'useUpAP': True,
                                   'skip_plot': False, 'eatApple': '金苹果'},
                         probe=run_in_ctx(self.ctx, probe))

        # 任务内：覆盖值全程生效（真机路径 init→reload 也经 ctx 重放保持）
        self.assertEqual(seen['proxy_battle'], 7)            # 全局 cfg 代理读到覆盖值
        self.assertEqual(seen['battleCount'], 7)
        self.assertEqual(seen['fuseFrames'], 88)
        self.assertTrue(seen['useUpAP'])
        self.assertFalse(seen['skip_plot'])
        self.assertEqual(seen['eatApple'], '金苹果')
        self.assertEqual(seen['apple_kind'], APPLE['金苹果'])   # APPLEKIND 联动
        self.assertEqual(seen['fuse_max'], 88)               # fuse 阈值同步
        # 任务后：恢复原值、覆盖状态清空
        self.assertEqual(self._snapshot(),
                         {'battleCount': 2, 'fuseFrames': 300, 'useUpAP': False,
                          'skip_plot': True, 'eatApple': '铜苹果'})
        self.assertEqual(self.ctx.fuse.max, 300)
        self.assertIsNone(self.ctx._active_override)
        self.assertIsNone(self.ctx._override_backup)
        # 磁盘未被改（内容 + mtime）
        with open(self.cfg_path, 'rb') as f:
            self.assertEqual(f.read(), disk_before)
        self.assertEqual(os.path.getmtime(self.cfg_path), mtime_before)
        self.assertEqual(done, [(self.name, 'done', 1)])     # finished 正常收尾

    def test_restore_noop_without_override(self):
        # 无覆盖/空覆盖：apply 与 restore 均 no-op，不建状态
        self._run()
        self.assertIsNone(self.ctx._active_override)
        self.ctx.apply_config_override({})
        self.assertIsNone(self.ctx._active_override)
        self.ctx.restore_config_override()                   # 无激活覆盖 no-op
        self.assertEqual(self.ctx.cfg.battleCount.value, 2)

    def test_fuse_max_backup_semantics(self):
        # fuse.max 备份的是应用前实例值：先前被外部调过的阈值也能回原
        self.ctx.fuse.max = 500
        self.ctx.apply_config_override({'fuseFrames': 88})
        self.assertEqual(self.ctx.fuse.max, 88)
        self.ctx.restore_config_override()
        self.assertEqual(self.ctx.fuse.max, 500)
        self.assertEqual(self.ctx.cfg.fuseFrames.value, 300)  # cfg 项恢复持久值

    def test_reload_keeps_override_and_reads_disk_for_rest(self):
        # R1：覆盖激活期间磁盘重读——覆盖字段保持，未覆盖字段取磁盘新值；
        # fuse.max 不被 load 冲掉
        self.ctx.apply_config_override({'battleCount': 7, 'fuseFrames': 88})
        _write_config(self.tmp_cfg, self.name,
                      {'Scripts': {'BattleCount': 9, 'FuseFrames': 600,
                                   'QuestNotes': '磁盘新值'}})
        _bump_mtime(self.cfg_path)
        self.ctx.reload_config()
        self.assertEqual(self.ctx.cfg.battleCount.value, 7)   # 覆盖保持
        self.assertEqual(self.ctx.cfg.fuseFrames.value, 88)
        self.assertEqual(self.ctx.fuse.max, 88)               # 同步不丢
        self.assertEqual(self.ctx.cfg.questNotes.value, '磁盘新值')   # 未覆盖→磁盘新值
        # 恢复到应用前快照（而非磁盘新值 9/600）
        self.ctx.restore_config_override()
        self.assertEqual(self.ctx.cfg.battleCount.value, 2)
        self.assertEqual(self.ctx.cfg.fuseFrames.value, 300)
        self.assertEqual(self.ctx.fuse.max, 300)

    def test_reload_without_override_unchanged(self):
        # 无覆盖时 reload 行为不变：磁盘值生效
        _write_config(self.tmp_cfg, self.name, {'Scripts': {'BattleCount': 9}})
        _bump_mtime(self.cfg_path)
        self.ctx.reload_config()
        self.assertEqual(self.ctx.cfg.battleCount.value, 9)

    def test_replay_to_fresh_build_config(self):
        # R2：激活覆盖重放到 build_config 新建实例（崩溃恢复快照同参），
        # useUpAP=False 恢复兜底随后生效（runtime 内最后写入者胜）
        self.ctx.apply_config_override({'battleCount': 7, 'useUpAP': True})
        battle_cfg = self.config_mod.build_config(self.name)
        self.assertEqual(battle_cfg.battleCount.value, 2)     # 磁盘值（不含内存覆盖）
        self.ctx.replay_config_override(battle_cfg)
        self.assertEqual(battle_cfg.battleCount.value, 7)
        self.assertTrue(battle_cfg.useUpAP.value)
        battle_cfg.set(battle_cfg.useUpAP, False, save=False)  # 恢复兜底（runtime 同款）
        self.assertFalse(battle_cfg.useUpAP.value)
        self.assertEqual(battle_cfg.battleCount.value, 7)     # 覆盖仍生效
        # 磁盘 config.json 未被改
        with open(self.cfg_path, 'rb') as f:
            self.assertIn('"BattleCount": 2', f.read().decode('utf-8'))

    def test_replay_noop_without_override(self):
        battle_cfg = self.config_mod.build_config(self.name)
        self.ctx.replay_config_override(battle_cfg)           # 无激活覆盖 no-op
        self.assertEqual(battle_cfg.battleCount.value, 2)

    def test_runtime_r2_wired_before_use_up_ap_fallback(self):
        # runtime._launch_fgo_loop 接线核对：replay 先于 useUpAP=False 兜底
        runtime = _import_heavy('scripts.battle.runtime')
        src = inspect.getsource(runtime._launch_fgo_loop)
        self.assertIn('replay_config_override', src)
        self.assertLess(src.index('replay_config_override'), src.index('useUpAP, False'))

    def test_no_leak_to_next_task(self):
        # 恢复无泄漏：带覆盖任务结束后，再跑不带覆盖的任务读到原值
        seen = []

        def probe():
            seen.append(self.ctx.cfg.battleCount.value)
            return ('done', 1)

        self._run(override={'battleCount': 7}, probe=probe)
        self._run(probe=probe)
        self.assertEqual(seen, [7, 2])

    def test_task_source_recorded_on_ctx(self):
        # _run_task 起始记录任务发起方——scripts 层据此区分无人在场的流程
        # （'api'：多开进程歧义不弹人工选择窗）；歧义记录每轮清空
        seen = {}

        def probe():
            seen['source'] = self.ctx.task_source
            seen['ambiguous'] = self.ctx.last_attach_ambiguous
            return ('done', 1)
        self.ctx.last_attach_ambiguous = {'candidates': [{'pid': 1}]}   # 上一轮的记录
        req = self.svc_mod.TaskRequest(func=probe, display_name='ovr',
                                       config_name=self.name, silent=True, source='api')
        self.svc._run_task(req, self.ctx)
        self.assertEqual(seen, {'source': 'api', 'ambiguous': None})
        self._run(probe=probe)                                          # 缺省：界面发起
        self.assertEqual(seen['source'], 'ui')


# ==================== submit 跳剧情逐次预置（per-run override） ====================

class TestSubmitSkipPlotPreset(unittest.TestCase):
    """submit 层：main/free/first 每次提交经 config_override 预置
    skip_plot=true（_run_task 的 apply/restore 配对生效并随任务恢复原值，
    apply/restore 机制本身由 TestOverrideLifecycle 覆盖）；UI main 弹窗"否"
    仅本回合 False；API 显式 config_override.skip_plot 后应用者胜；
    非 skip_plot 消费方（daily/battle/func）不预置。"""

    def setUp(self):
        self._prev_cwd = os.getcwd()
        os.chdir(_HEAVY_TMP)            # 日志 handler（../logs/<方案名>/log.log）落临时目录
        self.addCleanup(os.chdir, self._prev_cwd)
        self.config_mod = _import_heavy('common.config')
        self.ctx_mod = _import_heavy('scripts.task.context')
        self.svc_mod = _import_heavy('scripts.task.service')
        self.tmp_cfg = tempfile.mkdtemp(prefix='mc_submit_preset_')
        self.name = 'preset测试'
        self.cfg_path = _write_config(self.tmp_cfg, self.name,
                                      {'Scripts': {'BattleCount': 2}})
        p = patch.object(self.config_mod, 'config_dir', self.tmp_cfg)
        p.start()
        self.addCleanup(p.stop)
        self.ctx = self.ctx_mod.TaskContext(self.name)
        self.addCleanup(lambda: self.ctx.dispose())
        self.svc = self.svc_mod.TaskService()
        self._seen_requests = []
        self._cfg_sets = []

        def _recorder(request, ctx):
            self._seen_requests.append(request)

        self.svc._run_task = _recorder
        orig_set = self.ctx.cfg.set

        def _spy_set(item, value, save=True):
            self._cfg_sets.append((item.name, value, save))
            return orig_set(item, value, save)

        self.ctx.cfg.set = _spy_set

        class _InlineThread:
            def __init__(self, fn):
                self._fn = fn

            def start(self):
                self._fn()

        self.enterContext(patch.dict(self.ctx_mod._contexts, {self.name: self.ctx}))
        self.ctx.spawn = lambda fn, name=None: _InlineThread(fn)
        self.ctx.set_thread = lambda th: None

    def _submit(self, task=None, func=None, skip_confirm=False, override=None,
                confirm_answer=True, config_name=None):
        self.svc.register_ui(lambda t, c: confirm_answer, lambda m: None)
        if func is None:
            func = lambda: ('done', 1)   # 不会被调（_run_task 打桩为记录器）
        req = self.svc_mod.TaskRequest(task=task, func=func, config_name=config_name or self.name,
                                       skip_confirm=skip_confirm, config_override=override)
        self.assertTrue(self.svc.submit(req))
        return req

    def test_submit_main_presets_true_without_touching_ctx(self):
        # API main：预置 skip_plot=true 经 override 下发；submit 层绝不写 ctx.cfg
        self._submit(task='main', skip_confirm=True)
        self.assertEqual(self._seen_requests[0].config_override, {'skip_plot': True})
        self.assertEqual([s for s in self._cfg_sets if s[0] == 'SkipPlot'], [])

    def test_submit_first_and_free_presets_true(self):
        # 首通/自由本默认跳剧情：每次提交显式预置（泄漏场景的治本面）
        for task in ('first', 'free'):
            self._seen_requests.clear()
            self._submit(task=task, skip_confirm=True)
            self.assertEqual(self._seen_requests[0].config_override, {'skip_plot': True})
        self.assertEqual([s for s in self._cfg_sets if s[0] == 'SkipPlot'], [])

    def test_submit_ui_main_dialog_no_is_run_scoped(self):
        # UI main 弹窗"否"：仅本回合 override False，共享 ctx.cfg 不被写入
        self._submit(task='main', skip_confirm=False, confirm_answer=False)
        self.assertEqual(self._seen_requests[0].config_override, {'skip_plot': False})
        self.assertEqual([s for s in self._cfg_sets if s[0] == 'SkipPlot'], [])
        self.assertTrue(self.ctx.cfg.skip_plot.value)   # 上下文仍是配置值 True

    def test_submit_ui_main_dialog_yes(self):
        self._submit(task='main', skip_confirm=False, confirm_answer=True)
        self.assertEqual(self._seen_requests[0].config_override, {'skip_plot': True})

    def test_submit_explicit_override_wins(self):
        # 显式覆盖后应用者胜（想看剧情是显式意图）
        self._submit(task='main', skip_confirm=True, override={'skip_plot': False})
        self.assertEqual(self._seen_requests[0].config_override, {'skip_plot': False})

    def test_submit_non_consumers_untouched(self):
        # daily/battle/func 任务不消费 skip_plot：不预置、config_override 原样
        for kwargs in ({'task': 'daily', 'skip_confirm': True},
                       {'task': 'battle', 'skip_confirm': True},
                       {'func': lambda: ('done', 1)}):
            self._seen_requests.clear()
            self._submit(**kwargs)
            self.assertIsNone(self._seen_requests[0].config_override)


if __name__ == '__main__':
    unittest.main()
