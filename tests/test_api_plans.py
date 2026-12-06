# coding:utf-8
"""api.plans 配置方案读写测试（契约《api-contract.md》§3.25 / 附录 C）：全部离线可跑。

覆盖：字段校验（枚举 400 带 detail.allowed 合法值列表 / 数值范围 / 未知字段 /
严格类型）、运行中拒写 409、写入经 ctx.cfg.set(save=True) 且 plan_get 回读、
quest_notes 字段、FIELD_SPECS 与真实 Config 属性映射（防蛇形名↔属性名漂移）。

scripts.task.context 经 patch ctxbind.resolve_ctx/bind 替身离线（与
test_api_tools 同约定）；common.image 以 sys.modules 桩注入 GRANDDUEL 值域。
约定：sys.path 指向 MoonCancer 包目录。
"""
import contextlib
import pathlib
import sys
import threading
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

import api  # noqa: E402
from api import confirm, errors, events, plans  # noqa: E402
from api.errors import ApiError  # noqa: E402
from common.const import APPLE, DAILYQUEST, ORDEALQUEST, REGION, SIMULATORS  # noqa: E402


# ==================== 假对象 ====================

class FakeItem:
    def __init__(self, v):
        self.value = v


DEFAULTS = {
    'region': 'CN', 'packageName': 'com.bilibili.fatego', 'simulatorType': 'mumu',
    'launchCmdline': '', 'vmProcessName': 'MuMuVMMHeadless.exe',
    'device': '127.0.0.1:7555', 'instanceID': 0, 'connectionTimeout': 30,
    'battleCount': 1, 'fuseFrames': 300, 'questStuckTurns': 5,
    'eatApple': '铜苹果', 'reisou': ['teatime'],
    'dailyQuest': '无任务', 'ordealQuest': '月光核双晶(90⭐⭐)', 'grandQuest': 'berserker',
    'freeDaily': True, 'skip_plot': True, 'useUpAP': False, 'useTeapot': False,
    'eventPoints': 0, 'questNotes': '',
}


class FakeCfg:
    """配置快照替身：ConfigItem.value 语义 + set(item, value, save=True) 记录"""

    def __init__(self, **overrides):
        self.set_calls = []      # [(属性名, 新值)]
        self.save_count = 0
        values = dict(DEFAULTS)
        values.update(overrides)
        for k, v in values.items():
            setattr(self, k, FakeItem(v))

    def set(self, item, value, save=True, copy=True):    # 与 Config.set 同签名（含等值短路）
        if item.value == value:
            return
        for attr in vars(self):
            if getattr(self, attr, None) is item:
                self.set_calls.append((attr, value))
                break
        item.value = value
        if save:
            self.save_count += 1

    @property
    def APPLEKIND(self):
        return APPLE[self.eatApple.value]


class FakeCtx:
    def __init__(self, name='默认', running=False, cfg=None):
        self.name = name
        self.cfg = cfg or FakeCfg()
        self._running = running

    @property
    def is_running(self):
        return self._running


@contextlib.contextmanager
def fake_bind(ctx):
    """registry.invoke 的 bind 替身：不触 scripts.task.context（保持测试离线）"""
    yield ctx


def _run(name, ctx, **kw):
    """经 registry.invoke 调工具（ctx 解析/绑定打桩，与生产同路径走校验/包装）"""
    with patch.object(api.ctxbind, 'resolve_ctx', return_value=ctx), \
            patch.object(api.ctxbind, 'bind', fake_bind):
        return api.invoke(name, **kw)


def _stub_image_grandduel(testcase, quests=('berserker', 'caster')):
    """common.image 桩：IMG.GRANDDUEL.value 值域（grand_quest 校验用）"""
    img = types.SimpleNamespace(
        IMG=types.SimpleNamespace(GRANDDUEL=types.SimpleNamespace(
            value={q: object() for q in quests})))
    p = patch.dict(sys.modules, {'common.image': img})
    p.start()
    testcase.addCleanup(p.stop)


# ==================== 字段校验（附录 C） ====================

class TestFieldValidation(unittest.TestCase):
    def setUp(self):
        self.ctx = FakeCtx()

    def _update(self, updates):
        return _run('plan_update', self.ctx, updates=updates)

    def _assert_invalid(self, updates, field):
        with self.assertRaises(ApiError) as cm:
            self._update(updates)
        self.assertEqual(cm.exception.code, errors.VALIDATION, updates)
        self.assertEqual(cm.exception.http_status, 400)
        self.assertEqual(cm.exception.detail.get('field'), field)
        return cm.exception.detail

    def test_region_enum_invalid_400_with_allowed(self):
        detail = self._assert_invalid({'region': 'US'}, 'region')
        self.assertEqual(detail['allowed'], list(REGION))          # ['CN', 'JP']
        self.assertEqual(detail['value'], 'US')

    def test_region_enum_valid(self):
        out = self._update({'region': 'JP'})
        self.assertEqual(out['region'], 'JP')

    def test_simulator_type_enum(self):
        detail = self._assert_invalid({'simulator_type': 'nope'}, 'simulator_type')
        self.assertEqual(detail['allowed'], list(SIMULATORS))
        self.assertEqual(self._update({'simulator_type': 'leidian14'})['simulator_type'],
                         'leidian14')

    def test_eat_apple_enum(self):
        detail = self._assert_invalid({'eat_apple': '大苹果'}, 'eat_apple')
        self.assertEqual(detail['allowed'], list(APPLE))           # 五种苹果
        self.assertEqual(self._update({'eat_apple': '金苹果'})['eat_apple'], '金苹果')

    def test_daily_quest_enum(self):
        detail = self._assert_invalid({'daily_quest': '周回'}, 'daily_quest')
        self.assertEqual(detail['allowed'], list(DAILYQUEST))
        self.assertEqual(self._update({'daily_quest': '冠位戴冠战'})['daily_quest'],
                         '冠位戴冠战')

    def test_ordeal_quest_enum(self):
        detail = self._assert_invalid({'ordeal_quest': '不存在'}, 'ordeal_quest')
        self.assertEqual(detail['allowed'], list(ORDEALQUEST))
        self.assertEqual(self._update({'ordeal_quest': '冰火药'})['ordeal_quest'], '冰火药')

    def test_grand_quest_domain_from_img_stub(self):
        _stub_image_grandduel(self, ('berserker', 'caster'))
        detail = self._assert_invalid({'grand_quest': 'archer'}, 'grand_quest')
        self.assertEqual(detail['allowed'], ['berserker', 'caster'])       # IMG.GRANDDUEL.value 键
        self.assertEqual(self._update({'grand_quest': 'caster'})['grand_quest'], 'caster')

    def test_grand_quest_domain_unavailable_skips_domain_keeps_type(self):
        # 模板资源不可用（桩 IMG 缺 GRANDDUEL）：值域校验跳过、类型校验照常
        img = types.SimpleNamespace()
        with patch.dict(sys.modules, {'common.image': img}):
            self.assertEqual(self._update({'grand_quest': '任意'})['grand_quest'], '任意')
            with self.assertRaises(ApiError) as cm:
                self._update({'grand_quest': 3})
            self.assertEqual(cm.exception.code, errors.VALIDATION)

    def test_reisou_type_only_value_domain_open(self):
        # 礼装名动态（reisou/event_ce 占位模板）：只校验 str 列表，值域放行
        self.assertEqual(self._update({'reisou': ['event_ceXX', 'teatime']})['reisou'],
                         ['event_ceXX', 'teatime'])
        self.assertEqual(self._update({'reisou': []})['reisou'], [])
        self._assert_invalid({'reisou': 'teatime'}, 'reisou')          # 非列表
        self._assert_invalid({'reisou': ['teatime', 1]}, 'reisou')     # 元素非 str

    def test_battle_count_range(self):
        for bad in (0, 201, -1, True, '5', 1.5, None):
            self._assert_invalid({'battle_count': bad}, 'battle_count')
        for good in (1, 200, 10):
            self.assertEqual(self._update({'battle_count': good})['battle_count'], good)

    def test_connection_timeout_range(self):
        for bad in (0, 121, True, '30'):
            self._assert_invalid({'connection_timeout': bad}, 'connection_timeout')
        self.assertEqual(self._update({'connection_timeout': 120})['connection_timeout'], 120)

    def test_non_negative_ints(self):
        self._assert_invalid({'instance_id': -1}, 'instance_id')
        self._assert_invalid({'event_points': -1}, 'event_points')
        self._assert_invalid({'instance_id': True}, 'instance_id')
        self._assert_invalid({'event_points': 1.5}, 'event_points')
        out = self._update({'instance_id': 3, 'event_points': 0})
        self.assertEqual((out['instance_id'], out['event_points']), (3, 0))

    def test_bool_strict(self):
        for field in ('free_daily', 'skip_plot', 'use_up_ap', 'use_teapot'):
            self._assert_invalid({field: 1}, field)
            self._assert_invalid({field: 'true'}, field)
        self.assertEqual(self._update({'free_daily': False})['free_daily'], False)
        self.assertEqual(self._update({'use_up_ap': True})['use_up_ap'], True)

    def test_str_fields_strict(self):
        for field in ('package_name', 'launch_cmdline', 'vm_process_name', 'device'):
            self._assert_invalid({field: 123}, field)
        self.assertEqual(self._update({'device': '127.0.0.1:5555'})['device'], '127.0.0.1:5555')

    def test_quest_notes_free_text(self):
        out = self._update({'quest_notes': '第3面留一个小怪'})
        self.assertEqual(out['quest_notes'], '第3面留一个小怪')
        self.assertEqual(self._update({'quest_notes': ''})['quest_notes'], '')

    def test_unknown_field_400(self):
        with self.assertRaises(ApiError) as cm:
            self._update({'battle_count': 2, 'nope': 1, 'Noodle': 2})
        err = cm.exception
        self.assertEqual((err.code, err.http_status), (errors.VALIDATION, 400))
        self.assertEqual(err.detail['unknown'], ['Noodle', 'nope'])   # 排序稳定
        self.assertIn('battle_count', err.detail['fields'])           # 合法字段表随附

    def test_updates_not_dict_400(self):
        for bad in ([1, 2], 'x', 5, None):
            with self.assertRaises(ApiError) as cm:
                self._update(bad)
            self.assertEqual(cm.exception.code, errors.VALIDATION, bad)

    def test_enum_needs_string(self):
        self._assert_invalid({'region': 3}, 'region')
        self._assert_invalid({'daily_quest': None}, 'daily_quest')


# ==================== plan_get 详情 ====================

class TestPlanGet(unittest.TestCase):
    def test_full_fields_including_quest_notes(self):
        ctx = FakeCtx(cfg=FakeCfg(questNotes='留怪', battleCount=7))
        out = _run('plan_get', ctx)
        self.assertEqual(out['name'], '默认')
        self.assertEqual(set(out), {'name'} | {s.snake for s in plans.FIELD_SPECS})
        self.assertEqual(out['quest_notes'], '留怪')
        self.assertEqual(out['battle_count'], 7)
        self.assertEqual(out['reisou'], ['teatime'])
        self.assertEqual(out['grand_quest'], 'berserker')
        # 附录 C 逐字段存在性（含连接细节组）
        for f in ('region', 'package_name', 'simulator_type', 'launch_cmdline',
                  'vm_process_name', 'device', 'instance_id', 'connection_timeout',
                  'eat_apple', 'daily_quest', 'ordeal_quest', 'free_daily',
                  'skip_plot', 'use_up_ap', 'use_teapot', 'event_points'):
            self.assertIn(f, out, f)

    def test_noop_write_returns_full_detail(self):
        ctx = FakeCtx()
        out = _run('plan_update', ctx, updates={})      # 空更新 = 无变更
        self.assertEqual(out, plans.plan_detail(ctx.cfg, '默认'))
        self.assertEqual(ctx.cfg.set_calls, [])


# ==================== plan_update 流程 ====================

class TestPlanUpdateFlow(unittest.TestCase):
    def test_running_rejected_409(self):
        ctx = FakeCtx(running=True)
        with self.assertRaises(ApiError) as cm:
            _run('plan_update', ctx, updates={'battle_count': 5})
        err = cm.exception
        self.assertEqual((err.code, err.http_status), (errors.TASK_RUNNING, 409))
        self.assertEqual(err.detail['cfg'], '默认')
        self.assertEqual(ctx.cfg.set_calls, [])             # 拒写：不落任何字段

    def test_writes_via_cfg_set(self):
        ctx = FakeCtx()
        out = _run('plan_update', ctx, updates={'eat_apple': '彩苹果', 'battle_count': 5})
        # 写经 ctx.cfg.set(item, value, save=True)（与 UI 同路，逐字段落盘；
        # 写入顺序随 updates 键序）
        self.assertEqual(ctx.cfg.set_calls, [('eatApple', '彩苹果'), ('battleCount', 5)])
        self.assertEqual(ctx.cfg.save_count, 2)
        self.assertEqual((out['battle_count'], out['eat_apple']), (5, '彩苹果'))
        self.assertEqual(ctx.cfg.APPLEKIND, 4)              # 写入后 APPLEKIND 联动

    def test_update_returns_full_detail(self):
        ctx = FakeCtx(cfg=FakeCfg())
        out = _run('plan_update', ctx, updates={'instance_id': 2, 'event_points': 0})
        self.assertEqual(set(out), {'name'} | {s.snake for s in plans.FIELD_SPECS})
        self.assertEqual((out['instance_id'], out['event_points']), (2, 0))
        self.assertEqual(out['name'], '默认')


# ==================== 真实 Config 映射（防蛇形名↔属性名漂移） ====================

class TestRealConfigMapping(unittest.TestCase):
    """FIELD_SPECS.attr 与真实 Config 对齐（含 questNotes 新增项）"""

    def test_field_specs_match_real_config(self):
        from common.config import Config
        c = Config()
        for spec in plans.FIELD_SPECS:
            item = getattr(c, spec.attr, None)
            self.assertIsNotNone(item, f'Config 缺少字段 {spec.attr}（{spec.snake}）')
            self.assertTrue(hasattr(item, 'value'), spec.attr)
        detail = plans.plan_detail(c, 'X')
        self.assertEqual(set(detail), {'name'} | {s.snake for s in plans.FIELD_SPECS})

    def test_new_config_items_defaults(self):
        from common.config import Config, cfgGUI
        c = Config()
        self.assertEqual(c.questNotes.defaultValue, '')          # 附录 C questNotes 默认空
        self.assertEqual(c.questNotes.key, 'Scripts.QuestNotes')

    def test_save_before_load_refused(self):
        # 防 CWD 相对路径杂物：未 load 的实例 save 一律跳过（测试进程里
        # 未加载的 _ui_cfg 被 set(save=True) 触发时向 CWD 排泄默认值转储，
        # config/ 与 MoonCancer/config 双杂物随工作目录漂移）
        import os
        import tempfile
        from common.config import Config
        prev = os.getcwd()
        tmp = tempfile.mkdtemp(prefix='mc_save_guard_')
        os.chdir(tmp)
        try:
            c = Config()
            c.set(c.battleCount, 7)              # save 缺省 True：未 load → 拒绝写盘
            self.assertFalse(os.path.exists(os.path.join(tmp, 'config', 'config.json')))
            self.assertFalse(c._file_loaded)
            path = os.path.join(tmp, '方案A', 'config.json')
            os.makedirs(os.path.dirname(path))
            with open(path, 'w', encoding='utf-8') as f:
                f.write('{}')
            c.load(path)                          # load 指定路径后 save 恢复正常
            c.set(c.battleCount, 9)               # 首次 set 的 7 已入内存：换值才会触发保存
            with open(path, encoding='utf-8') as f:
                self.assertIn('"BattleCount": 9', f.read())
        finally:
            os.chdir(prev)


if __name__ == '__main__':
    unittest.main()
