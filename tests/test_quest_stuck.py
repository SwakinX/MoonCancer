# coding:utf-8
"""QUEST_STUCK 卡关看门狗与存档单测（设计《ai-integration-design.md》§9.1 / 契约《api-contract.md》
§4 事件表 quest.stuck、§3.4 卡关现场）：全部离线可跑。

覆盖：
- 看门狗决策（core.quest_stuck_hit 纯函数）：未达不触发/达阈值触发/0 关闭/
  OCR 失败不计入；
- StopKind.QUEST_STUCK：值 'quest_stuck'、screenshot=True（不在不截图白名单）、
  .name 终态透传（service._run_task 写 last_stop 的取值形状）；
- 存档写入（core.quest_stuck_archive）：logs_root 注入临时目录 + 桩 shot_saver——
  目录名前缀 QUEST_STUCK_、context.json 字段齐全、ctx.last_stuck 形状
  {reason,turn,stage,shots}（相对 logs/ 引用）、saver 失败降级、真实 XDetect 桩
  + cv2.imwrite 落盘、默认取帧器无设备安全降级、schedule.sleep 响应第二帧延迟、
  ScriptStop 穿透（停止信号不被存档吞掉）；
- Battle.quest_stuck_watch：未达不触发/达阈值 raise（先置停止令牌再抛）/0 关闭/
  OCR 失败不计/cfg 读取失败关闭/端到端（watch→archive→last_stuck）；
- events quest.stuck 补发：QUEST_STUCK 终态在 task.finished 之外补 quest.stuck
  （载荷从 ctx.last_stuck 读，battle_state 占位 null）；非 QUEST_STUCK 终态不发；
  缺失/形状不符降级最小载荷；
- plans quest_stuck_turns：字段规格接线/范围校验（合法 0~30 / 越界 400）/
  ATTR_BY_SNAKE 覆盖 / plan_detail 带出 / task/start 覆盖词表放行；
- config_override 集成（真 TaskContext）：questStuckTurns 覆盖生效、任务后恢复、
  ctx.last_stuck 缺省 None。

重依赖模块（common.logger 的 ../logs 导入副作用、scripts.battle.core 导入链）
经 _import_heavy 以临时 cwd 导入（进程内缓存一次，test_monitor_stop_wait 同约定）。
约定：sys.path 指向 MoonCancer 包目录。
"""
import importlib
import json
import os
import pathlib
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

from api import events, plans  # noqa: E402
from api.errors import VALIDATION, ApiError  # noqa: E402
from scripts.task.cancellation import ScriptStop, StopKind  # noqa: E402  纯标准库模块，直接导入

# 重依赖模块导入的临时 cwd（common.logger 的 ../logs 副作用落在此处，进程退出后
# 留一个空壳临时目录，可接受）
_HEAVY_TMP = tempfile.mkdtemp(prefix='mc_stuck_')
_HEAVY_CACHE = {}


def _import_heavy(module_name):
    """重依赖模块导入：临时 cwd 承接 common.logger 的 ../logs 导入副作用，
    结果缓存（scripts.battle.core 导入链较重，进程内只导入一次）"""
    if module_name not in _HEAVY_CACHE:
        prev = os.getcwd()
        os.chdir(_HEAVY_TMP)
        try:
            _HEAVY_CACHE[module_name] = importlib.import_module(module_name)
        finally:
            os.chdir(prev)
    return _HEAVY_CACHE[module_name]


# ==================== 假对象 ====================

class FakeItem:
    """ConfigItem 替身：value 语义"""

    def __init__(self, v):
        self.value = v


def _stub_ctx_module(ctxs=()):
    """scripts.task.context 桩：get_context/all_contexts 注入（真实模块的
    common.logger 导入副作用已被 _import_heavy 隔离，此处只做 get_context 分派）"""
    table = {c.name: c for c in ctxs}
    stub = types.SimpleNamespace(
        get_context=lambda name: table.get(name),
        all_contexts=lambda: list(ctxs))
    return patch.dict(sys.modules, {'scripts.task.context': stub})


def _fake_schedule(sleeps=None, stops=None):
    """schedule 替身：sleep/stop 记录调用（stop 记 (args, kwargs)——kind 为关键字传参）"""
    return types.SimpleNamespace(
        sleep=(lambda t: sleeps.append(t)) if sleeps is not None else (lambda t: None),
        stop=(lambda *a, **k: stops.append((a, k))) if stops is not None else (lambda *a, **k: None))


def _stub_ctx(name='默认', last_stuck=None, with_attr=True):
    """触发点写回的 ctx 替身：last_stuck 可选预置（with_attr=False 模拟旧桩无属性）"""
    ctx = types.SimpleNamespace(name=name)
    if with_attr:
        ctx.last_stuck = last_stuck
    return ctx


def _write_saver(written):
    """桩 shot_saver：写真实文件（relpath 依赖文件存在）并记录路径"""
    def saver(path_no_ext):
        path = f'{path_no_ext}.png'
        with open(path, 'wb') as f:
            f.write(b'png')
        written.append(path)
        return path
    return saver


# ==================== 看门狗决策（quest_stuck_hit 纯函数） ====================

class TestQuestStuckHit(unittest.TestCase):
    """同面超过 N 回合未推进的判定：未达/达阈值/0 关闭/OCR 失败不计"""

    def setUp(self):
        self.hit = _import_heavy('scripts.battle.core').quest_stuck_hit

    def test_below_threshold_no_trigger(self):
        # 同面 1~5 回合（N=5）：第 N 回合本身放行（"超过 N"字面语义）
        for stage_turn in (1, 2, 5):
            self.assertIs(self.hit(stage_turn, 5), False, stage_turn)

    def test_above_threshold_triggers(self):
        for stage_turn in (6, 7, 30):
            self.assertIs(self.hit(stage_turn, 5), True, stage_turn)

    def test_threshold_zero_disabled(self):
        # 0=关闭（cfg 读取失败按 0 兜底同关闭）
        for stage_turn in (1, 6, 999):
            self.assertIs(self.hit(stage_turn, 0), False, stage_turn)
        self.assertIs(self.hit(6, -1), False)     # 防御：负值同关闭

    def test_ocr_failure_turn_not_counted(self):
        # OCR 读不到面数的回合不计入：即使 stageTurn 已超阈值也不触发（保守）
        self.assertIs(self.hit(6, 5, stage_ocr_ok=False), False)
        self.assertIs(self.hit(30, 5, stage_ocr_ok=False), False)
        self.assertIs(self.hit(6, 5, stage_ocr_ok=True), True)   # 对照

    def test_stage_transitions_reset_via_caller_state(self):
        # 换面复位语义由调用方状态保证（stageTurn=1+stageTurn*(stage==t)）：
        # 纯函数只看当前累计值——新面第 1 回合不触发
        self.assertIs(self.hit(1, 5), False)


# ==================== StopKind.QUEST_STUCK ====================

class TestQuestStuckKind(unittest.TestCase):
    """新停止种类：值/截图白名单/终态透传形状"""

    def test_kind_value_and_screenshot(self):
        # 新 StopKind：值 'quest_stuck'；screenshot=True（不在不截图白名单——
        # 触发点已自行存档，Stop_*.png 仍是既有机制的第二份现场）
        self.assertEqual(StopKind.QUEST_STUCK.value, 'quest_stuck')
        self.assertTrue(StopKind.QUEST_STUCK.screenshot)

    def test_kind_name_passthrough_shape(self):
        # .name 是 service._run_task 写 ctx.last_stop['kind'] 的取值（终态透传），
        # events.quest.stuck 补发以该字符串命中
        self.assertEqual(StopKind.QUEST_STUCK.name, 'QUEST_STUCK')


# ==================== 存档写入（quest_stuck_archive） ====================

class TestQuestStuckArchive(unittest.TestCase):
    """logs/QUEST_STUCK_{ts}/ 存档：目录/context.json/last_stuck/降级"""

    def setUp(self):
        self.core = _import_heavy('scripts.battle.core')
        self.root = tempfile.mkdtemp(prefix='mc_stuck_logs_')
        self.ctx = _stub_ctx(name='测试方案')
        # 第二帧延迟默认走 schedule.sleep：测试置 0 免真实等待（sleep 断言另测）
        self._base = dict(cfg_name='测试方案', reason='同一面(stage 2)超过 5 回合未推进',
                          threshold=5, turn=9, stage=2, stage_turn=6, quest_pos=0,
                          quest_notes='X3娜也不稳', ctx=self.ctx,
                          logs_root=self.root, second_shot_delay=0,
                          now=1780000000.0)

    def _archive(self, **kwargs):
        params = dict(self._base)
        params.update(kwargs)
        return self.core.quest_stuck_archive(**params)

    def test_archive_dir_prefix_and_context_json(self):
        written = []
        summary = self._archive(shot_saver=_write_saver(written))
        self.assertIsNotNone(summary)
        dirs = [d for d in os.listdir(self.root) if d.startswith('QUEST_STUCK_')]
        self.assertEqual(len(dirs), 1)                       # 目录名前缀 QUEST_STUCK_
        archive_dir = os.path.join(self.root, dirs[0])
        # context.json 字段齐全（蛇形；含供代打注入的 quest_notes）
        with open(os.path.join(archive_dir, 'context.json'), encoding='utf-8') as f:
            context = json.load(f)
        self.assertEqual(context, {'ts': dirs[0][len('QUEST_STUCK_'):],
                                   'cfg': '测试方案', 'quest_pos': 0, 'turn': 9,
                                   'stage': 2, 'stage_turn': 6, 'threshold': 5,
                                   'reason': '同一面(stage 2)超过 5 回合未推进',
                                   'quest_notes': 'X3娜也不稳'})
        self.assertEqual(sorted(os.listdir(archive_dir)),
                         ['context.json', 'shot_001.png', 'shot_002.png'])

    def test_last_stuck_shape_and_relative_refs(self):
        summary = self._archive(shot_saver=_write_saver([]))
        # ctx.last_stuck 形状：{reason, turn, stage, shots}（setattr 写回）
        self.assertEqual(self.ctx.last_stuck, summary)
        self.assertEqual(set(summary), {'reason', 'turn', 'stage', 'shots'})
        self.assertEqual(summary['reason'], '同一面(stage 2)超过 5 回合未推进')
        self.assertEqual(summary['turn'], 9)
        self.assertEqual(summary['stage'], 2)
        # shots 为相对 logs/ 的引用（正斜杠，一层子目录——/v1/shots/{id} 直读形状）
        dirs = [d for d in os.listdir(self.root) if d.startswith('QUEST_STUCK_')]
        self.assertEqual(summary['shots'],
                         [f'{dirs[0]}/shot_001.png', f'{dirs[0]}/shot_002.png'])
        for ref in summary['shots']:
            self.assertTrue(os.path.isfile(os.path.join(self.root, ref)), ref)

    def test_stub_ctx_without_attribute_setattr(self):
        # 桩 ctx 无 last_stuck 属性：setattr 建新属性不炸
        bare = _stub_ctx(name='裸', with_attr=False)
        self.assertFalse(hasattr(bare, 'last_stuck'))
        params = dict(self._base, ctx=bare, shot_saver=lambda p: None)
        self.core.quest_stuck_archive(**params)
        self.assertEqual(set(bare.last_stuck), {'reason', 'turn', 'stage', 'shots'})

    def test_saver_failure_degrades_to_context_only(self):
        # 取帧失败（设备断开等）：shots 空表、context.json 照常、不抛
        summary = self._archive(shot_saver=lambda p: None)
        self.assertIsNotNone(summary)
        self.assertEqual(summary['shots'], [])
        self.assertEqual(self.ctx.last_stuck, summary)
        dirs = [d for d in os.listdir(self.root) if d.startswith('QUEST_STUCK_')]
        self.assertEqual(os.listdir(os.path.join(self.root, dirs[0])), ['context.json'])

    def test_archive_exception_never_raises(self):
        # 存档路径不可写（root 被占成文件）：吞异常返回 None，不阻断停止链路
        blocker = os.path.join(self.root, 'blocker')
        with open(blocker, 'w') as f:
            f.write('x')
        summary = self._archive(logs_root=blocker, shot_saver=_write_saver([]))
        self.assertIsNone(summary)
        self.assertIsNone(self.ctx.last_stuck)               # 未写回（不残留半程摘要）

    def test_second_shot_delay_uses_schedule_sleep(self):
        # shot_002 前经 schedule.sleep 稳定一拍（可响应停止令牌）
        sleeps = []
        with patch.object(self.core, 'schedule', _fake_schedule(sleeps=sleeps)):
            self._archive(shot_saver=_write_saver([]), second_shot_delay=1.5)
        self.assertEqual(sleeps, [1.5])                      # 仅第二帧前睡

    def test_script_stop_passthrough(self):
        # 第二帧 sleep 期间停止令牌置位：ScriptStop 穿透不被存档吞掉（停止优先）
        def stopper(_):
            raise ScriptStop('Stopped', kind=StopKind.USER_STOP)
        sched = types.SimpleNamespace(sleep=stopper, stop=lambda *a, **k: None)
        with patch.object(self.core, 'schedule', sched):
            with self.assertRaises(ScriptStop):
                self._archive(shot_saver=_write_saver([]), second_shot_delay=1.0)
        self.assertIsNone(self.ctx.last_stuck)

    def test_default_shot_saver_writes_real_frame(self):
        # 默认取帧器：XDetect._crop 全屏帧 → cv2.imwrite 落盘（压缩参数链路）
        import numpy as np
        frame = np.full((4, 6, 3), 128, dtype=np.uint8)

        class _FakeDetect:
            def __init__(self, *a, **k):
                pass

            def _crop(self, rect, refresh=True):
                return frame

        with patch('scripts.detect.detector.XDetect', _FakeDetect):
            summary = self._archive()                        # saver 缺省 → _default_shot_saver
        self.assertEqual(len(summary['shots']), 2)
        for ref in summary['shots']:
            self.assertTrue(os.path.isfile(os.path.join(self.root, ref)), ref)

    def test_default_shot_saver_no_device_returns_none(self):
        # 无设备（XDetect 构造即截图失败）：默认取帧器返回 None，不抛
        class _NoDeviceDetect:
            def __init__(self, *a, **k):
                raise RuntimeError('screenshot: 当前线程上下文没有可用设备')

        with patch('scripts.detect.detector.XDetect', _NoDeviceDetect):
            summary = self._archive()
        self.assertIsNotNone(summary)
        self.assertEqual(summary['shots'], [])               # 少两张图不阻断存档


# ==================== Battle.quest_stuck_watch ====================

class TestBattleQuestStuckWatch(unittest.TestCase):
    """看门狗方法：阈值判定 → 存档 → 托盘通知 → 先置令牌再抛"""

    def _battle(self, threshold=5, stage=2, stage_turn=6, turn=9, quest_pos=0):
        core = self.core
        b = core.Battle.__new__(core.Battle)                 # 跳过 __init__（需设备）
        b._cfg = types.SimpleNamespace(questStuckTurns=FakeItem(threshold),
                                       questNotes=FakeItem('备注'))
        b.stage = stage
        b.stageTurn = stage_turn
        b.turn = turn
        b.questPos = quest_pos
        return b

    def setUp(self):
        self.core = _import_heavy('scripts.battle.core')
        self.ctx = _stub_ctx(name='测试方案')
        self.archives = []

        def record_archive(**kwargs):
            self.archives.append(kwargs)
            return {'reason': kwargs['reason'], 'turn': kwargs['turn'],
                    'stage': kwargs['stage'], 'shots': ['QUEST_STUCK_x/shot_001.png']}

        self._archive_patch = patch.object(self.core, 'quest_stuck_archive', record_archive)
        self._archive_patch.start()
        self.addCleanup(self._archive_patch.stop)
        p = patch.object(self.core, '_resolve_ctx', lambda: self.ctx)
        p.start()
        self.addCleanup(p.stop)
        self.tray = []
        p = patch.object(self.core, 'tray_notify',
                         lambda *a, **k: self.tray.append(a))
        p.start()
        self.addCleanup(p.stop)
        self.stops = []
        p = patch.object(self.core, 'schedule', _fake_schedule(stops=self.stops))
        p.start()
        self.addCleanup(p.stop)

    def test_below_threshold_no_trigger(self):
        self.assertIsNone(self._battle(stage_turn=5).quest_stuck_watch(True))
        self.assertEqual(self.archives, [])                  # 未存档
        self.assertEqual(self.stops, [])                     # 未置停止令牌

    def test_threshold_hit_raises_quest_stuck(self):
        b = self._battle(stage_turn=6, stage=2, turn=9, quest_pos=0)
        with self.assertRaises(ScriptStop) as cm:
            b.quest_stuck_watch(True)
        self.assertEqual(cm.exception.kind, StopKind.QUEST_STUCK)
        self.assertEqual(cm.exception.reason, '同一面(stage 2)超过 5 回合未推进')
        # 先置停止令牌再抛（kind 经令牌恢复到 ctx.last_stop / task.finished）
        self.assertEqual(len(self.stops), 1)
        self.assertEqual(self.stops[0][0], ('同一面(stage 2)超过 5 回合未推进',))
        self.assertEqual(self.stops[0][1], {'kind': StopKind.QUEST_STUCK})
        # 存档先行且带现场参数（cfg 名/quest_pos/quest_notes 注入 context.json）
        self.assertEqual(len(self.archives), 1)
        kw = self.archives[0]
        self.assertEqual((kw['cfg_name'], kw['threshold'], kw['turn'], kw['stage'],
                          kw['stage_turn'], kw['quest_pos'], kw['quest_notes']),
                         ('测试方案', 5, 9, 2, 6, 0, '备注'))
        self.assertIs(kw['ctx'], self.ctx)
        self.assertEqual(self.tray, [('关卡卡关', '同一面(stage 2)超过 5 回合未推进',
                                      'warning', 8000)])    # 设计 §9.1 保留托盘通知

    def test_threshold_zero_disabled(self):
        self.assertIsNone(self._battle(threshold=0, stage_turn=99).quest_stuck_watch(True))
        self.assertEqual(self.archives, [])

    def test_ocr_failure_turn_not_counted(self):
        # OCR 读不到面数的回合不计入：超阈值也不触发（保守）
        self.assertIsNone(self._battle(stage_turn=6).quest_stuck_watch(False))
        self.assertEqual(self.archives, [])

    def test_cfg_read_failure_disables_watch(self):
        # cfg 缺 questStuckTurns（旧快照/桩）：按 0=关闭，不炸战斗主流程
        b = self._battle(stage_turn=99)
        b._cfg = types.SimpleNamespace()                     # 无 questStuckTurns
        self.assertIsNone(b.quest_stuck_watch(True))
        self.assertEqual(self.archives, [])

    def test_watch_to_archive_end_to_end(self):
        # 端到端：watch → 真实 archive（tmp logs_root + 桩 saver）→ last_stuck
        root = tempfile.mkdtemp(prefix='mc_stuck_e2e_')
        p = patch.object(self.core, 'quest_stuck_logs_root', lambda: root)
        p.start()
        self.addCleanup(p.stop)
        self._archive_patch.stop()                           # 放行真实 archive
        written = []
        p = patch.object(self.core, '_default_shot_saver', _write_saver(written))
        p.start()
        self.addCleanup(p.stop)
        b = self._battle(stage_turn=6, stage=2, turn=9)
        with self.assertRaises(ScriptStop) as cm:
            b.quest_stuck_watch(True)
        self.assertEqual(cm.exception.kind, StopKind.QUEST_STUCK)
        self.assertEqual(self.ctx.last_stuck['reason'], cm.exception.reason)
        self.assertEqual(self.ctx.last_stuck['stage'], 2)
        self.assertEqual(len(self.ctx.last_stuck['shots']), 2)   # 两帧齐
        dirs = [d for d in os.listdir(root) if d.startswith('QUEST_STUCK_')]
        self.assertEqual(len(dirs), 1)
        with open(os.path.join(root, dirs[0], 'context.json'), encoding='utf-8') as f:
            context = json.load(f)
        self.assertEqual(context['cfg'], '测试方案')
        self.assertEqual(context['stage_turn'], 6)
        self.assertEqual(context['threshold'], 5)


# ==================== events quest.stuck 补发 ====================

class TestQuestStuckEvent(unittest.TestCase):
    """QUEST_STUCK 终态 → task.finished 之外补发 quest.stuck（契约 §4 事件表）"""

    def setUp(self):
        self.bus = events.EventBus()
        p = patch.object(events, '_bus', self.bus)
        p.start()
        self.addCleanup(p.stop)

    def _events_of(self, type_):
        return [e for e in self.bus.query(0)[0] if e['type'] == type_]

    def test_quest_stuck_emitted_with_payload(self):
        ctx = types.SimpleNamespace(
            name='A',
            last_stop={'kind': 'QUEST_STUCK', 'reason': '同一面(stage 2)超过 5 回合未推进'},
            last_stuck={'reason': '同一面(stage 2)超过 5 回合未推进', 'turn': 9,
                        'stage': 2, 'shots': ['QUEST_STUCK_x/shot_001.png',
                                              'QUEST_STUCK_x/shot_002.png']})
        with _stub_ctx_module([ctx]):
            self.bus.on_task_finished('A', 'Script Stopped: 卡关', 2)
        finished = self._events_of('task.finished')
        self.assertEqual(finished[-1]['data']['kind'], 'QUEST_STUCK')
        stuck = self._events_of('quest.stuck')
        self.assertEqual(len(stuck), 1)                      # task.finished 之外恰好一条
        self.assertEqual(stuck[0]['cfg'], 'A')
        # 载荷形状（契约 §4：{reason, battle_state, shots}；battle_state 本期占位 null）
        self.assertEqual(stuck[0]['data'],
                         {'reason': '同一面(stage 2)超过 5 回合未推进',
                          'battle_state': None,
                          'shots': ['QUEST_STUCK_x/shot_001.png',
                                    'QUEST_STUCK_x/shot_002.png']})
        # 事件序：quest.stuck 紧随 task.finished
        self.assertEqual(stuck[0]['seq'], finished[-1]['seq'] + 1)

    def test_non_quest_stuck_kind_not_emitted(self):
        # 其他终态（STALL/正常完成/无 kind）：不发 quest.stuck
        for last_stop in ({'kind': 'STALL', 'reason': '编队停滞'},
                          {'kind': None, 'reason': 'Done'}, 'legacy'):
            self.bus.clear()
            ctx = types.SimpleNamespace(name='B', last_stop=last_stop)
            with _stub_ctx_module([ctx]):
                self.bus.on_task_finished('B', 'msg', 2)
            self.assertEqual(self._events_of('quest.stuck'), [], last_stop)

    def test_missing_last_stuck_degrades_to_minimal(self):
        # ctx 无 last_stuck（旧上下文/存档竞态未写回）：降级最小载荷，事件不缺位
        ctx = types.SimpleNamespace(name='C',
                                    last_stop={'kind': 'QUEST_STUCK', 'reason': 'x'})
        with _stub_ctx_module([ctx]):
            self.bus.on_task_finished('C', 'msg', 2)
        data = self._events_of('quest.stuck')[-1]['data']
        self.assertEqual(data, {'reason': None, 'battle_state': None, 'shots': []})

    def test_malformed_last_stuck_degrades(self):
        # last_stuck 形状不符（str）/context 解析异常：安全降级不阻断事件流
        for bad in ('legacy', {'shots': 3}, 123):
            self.bus.clear()
            ctx = types.SimpleNamespace(name='D',
                                        last_stop={'kind': 'QUEST_STUCK', 'reason': 'x'},
                                        last_stuck=bad)
            with _stub_ctx_module([ctx]):
                self.bus.on_task_finished('D', 'msg', 2)
            data = self._events_of('quest.stuck')[-1]['data']
            self.assertEqual(data['battle_state'], None)
            self.assertEqual(data['shots'], [], bad)

    def test_context_unresolved_no_event(self):
        # 上下文不可得：kind 解析为 None → quest.stuck 不发（无终态富化即无补发）
        with _stub_ctx_module():
            self.bus.on_task_finished('E', 'msg', 2)
        self.assertEqual(self._events_of('quest.stuck'), [])

    def test_payload_helper_exception_degrades(self):
        # 载荷读取异常（last_stuck 取值抛错）：降级最小载荷不阻断事件流
        class _Boom:
            name = 'F'

            @property
            def last_stuck(self):
                raise RuntimeError('boom')

        with _stub_ctx_module([_Boom()]):
            data = events._quest_stuck_payload('F')
        self.assertEqual(data, {'reason': None, 'battle_state': None, 'shots': []})


# ==================== plans quest_stuck_turns（附录 C 词表） ====================

class TestPlansQuestStuckTurns(unittest.TestCase):
    """FIELD_SPECS 新字段：接线/校验/映射/详情带出/覆盖词表"""

    def test_field_spec_wiring(self):
        spec = plans._SPEC_BY_SNAKE['quest_stuck_turns']
        self.assertEqual(spec.attr, 'questStuckTurns')
        self.assertEqual(spec.kind, 'intrange')
        self.assertEqual(spec.param, (0, 30))

    def test_validate_range_and_types(self):
        for ok in (0, 5, 30):                                # 0=关闭在值域内
            self.assertEqual(plans._validate_field('quest_stuck_turns', ok), ok)
        for bad in (-1, 31, '5', True, 2.5, None):
            with self.assertRaises(ApiError) as cm:
                plans._validate_field('quest_stuck_turns', bad)
            self.assertEqual(cm.exception.code, VALIDATION, bad)
            self.assertEqual(cm.exception.detail['field'], 'quest_stuck_turns')

    def test_attr_by_snake_covers_all_specs(self):
        self.assertEqual(set(plans.ATTR_BY_SNAKE), {s.snake for s in plans.FIELD_SPECS})
        self.assertEqual(plans.ATTR_BY_SNAKE['quest_stuck_turns'], 'questStuckTurns')

    def test_plan_detail_includes_field(self):
        def full_fake_cfg(quest_stuck_turns=5):
            defaults = {'enum': '', 'str': '', 'strlist': [], 'bool': True,
                        'intrange': 1, 'intmin': 0}
            attrs = {s.attr: FakeItem(defaults[s.kind]) for s in plans.FIELD_SPECS}
            attrs['questStuckTurns'] = FakeItem(quest_stuck_turns)
            return types.SimpleNamespace(**attrs)
        detail = plans.plan_detail(full_fake_cfg(), '默认')
        self.assertEqual(detail['quest_stuck_turns'], 5)
        self.assertEqual(set(detail), {'name'} | {s.snake for s in plans.FIELD_SPECS})

    def test_override_vocab_accepts_field(self):
        # task/start config_override 词表放行（换名后 {questStuckTurns: 3}）
        out = plans.validate_override_fields({'quest_stuck_turns': 3})
        self.assertEqual(out, {'quest_stuck_turns': 3})
        with self.assertRaises(ApiError) as cm:
            plans.validate_override_fields({'quest_stuck_turns': 31})
        self.assertEqual(cm.exception.code, VALIDATION)

    def test_config_item_default_and_range(self):
        config_mod = _import_heavy('common.config')
        item = config_mod.Config.questStuckTurns
        self.assertEqual(item.defaultValue, 5)
        self.assertEqual(item.key, 'Scripts.QuestStuckTurns')
        v = item.validator
        for ok in (0, 5, 30):
            self.assertTrue(v.validate(ok), ok)
        for bad in (-1, 31):
            self.assertFalse(v.validate(bad), bad)


# ==================== config_override 集成（真 TaskContext） ====================

class TestOverrideIntegration(unittest.TestCase):
    """questStuckTurns 经 ctx 覆盖生效/恢复；ctx.last_stuck 缺省 None"""

    def setUp(self):
        self._prev_cwd = os.getcwd()
        os.chdir(_HEAVY_TMP)            # 日志 handler（../logs/<方案名>/log.log）落临时目录
        self.addCleanup(os.chdir, self._prev_cwd)
        self.config_mod = _import_heavy('common.config')
        self.ctx_mod = _import_heavy('scripts.task.context')
        self.tmp_cfg = tempfile.mkdtemp(prefix='mc_stuck_cfg_')
        self.name = 'stuck方案'
        d = os.path.join(self.tmp_cfg, self.name)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, 'config.json'), 'w', encoding='utf-8') as f:
            json.dump({'Scripts': {'BattleCount': 2}}, f)
        p = patch.object(self.config_mod, 'config_dir', self.tmp_cfg)
        p.start()
        self.addCleanup(p.stop)
        self.ctx = self.ctx_mod.TaskContext(self.name)
        self.addCleanup(lambda: self.ctx.dispose())

    def test_override_applies_and_restores(self):
        self.assertEqual(self.ctx.cfg.questStuckTurns.value, 5)   # 磁盘缺省→默认 5
        self.assertIsNone(self.ctx.last_stuck)                    # 存档摘要缺省 None
        self.ctx.apply_config_override({'questStuckTurns': 0})    # 0=关闭覆盖
        self.assertEqual(self.ctx.cfg.questStuckTurns.value, 0)   # 任务内生效（save=False 不落盘）
        self.ctx.restore_config_override()
        self.assertEqual(self.ctx.cfg.questStuckTurns.value, 5)   # 任务后恢复
        # 换名映射与 api 层词表一致（task/start config_override 换名依据）
        self.assertEqual(plans.ATTR_BY_SNAKE['quest_stuck_turns'], 'questStuckTurns')

    def test_disk_config_untouched_by_override(self):
        path = os.path.join(self.tmp_cfg, self.name, 'config.json')
        with open(path, 'rb') as f:
            before = f.read()
        self.ctx.apply_config_override({'questStuckTurns': 3})
        self.ctx.restore_config_override()
        with open(path, 'rb') as f:
            self.assertEqual(f.read(), before)                    # 内存覆盖不落盘


if __name__ == '__main__':
    unittest.main()
