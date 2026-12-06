# coding:utf-8
"""api 包纯逻辑测试：不碰模拟器 / 不进 Qt 事件循环。

覆盖：keys（附录 A 别名表）、whitelist（附录 D 照抄核对）、errors
（code/http_status 映射）、meta（目录加载/降级/sidecar/模板组解析）、
query_state 过滤与轻量模式、battle_state 拼装、task_goal_state、
registry（invoke/包装/参数校验）。重依赖路径（Detect/Device/TaskService）
以假对象注入——真实设备/上下文路径由 HTTP 层测试覆盖。

约定：sys.path 指向 MoonCancer 包目录（与本目录既有测试一致）。
"""
import contextlib
import json
import pathlib
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

import api  # noqa: E402
from api import errors  # noqa: E402
from common.const import KEYMAP  # noqa: E402


# ==================== 假对象 ====================

def fake_detect(**kw):
    """构造假 Detect：所有 _assemble 依赖的谓词可注入返回值/异常"""
    def g(name, default):
        def fn():
            v = kw.get(name, default)
            if isinstance(v, Exception):
                raise v
            return v
        return fn
    return types.SimpleNamespace(
        isMenu=g('isMenu', False), isTurnBegin=g('isTurnBegin', False),
        isAttackBack=g('isAttackBack', False), isBattleFormation=g('isBattleFormation', False),
        isChooseFriend=g('isChooseFriend', False),
        isNext=g('isNext', False), isBattleFinished=g('isBattleFinished', False),
        isCompleteDirectly=g('isCompleteDirectly', False), isBattleContinue=g('isBattleContinue', False),
        getTurn=g('getTurn', None), getStage=g('getStage', None),
        getTotalStage=g('getTotalStage', None), getServantCount=g('getServantCount', None),
        getEnemyCount=g('getEnemyCount', None), getCurrentAP=g('getCurrentAP', None),
        getCurrentServantInfo=g('getCurrentServantInfo', None),
        getCurrentEnemyInfo=g('getCurrentEnemyInfo', None),
        getQP=g('getQP', None), getEventPoint=g('getEventPoint', None),
        getStormCanisters=g('getStormCanisters', None),
    )


class FakeCfg:
    """假配置快照：只暴露 goal 需要的 item.value 与 APPLEKIND"""

    class _Item:
        def __init__(self, v):
            self.value = v

    def __init__(self):
        self.region = self._Item('CN')
        self.battleCount = self._Item(12)
        self.useUpAP = self._Item(True)
        self.eatApple = self._Item('金苹果')      # APPLE['金苹果'] == 0
        self.eventPoints = self._Item(200)

    @property
    def APPLEKIND(self):
        from common.const import APPLE
        return APPLE[self.eatApple.value]


class FakeTaskManager:
    def __init__(self, task='battle', acc=None):
        self.current_task = types.SimpleNamespace(task_type=types.SimpleNamespace(value=task)) if task else None
        self._acc = acc or {'task': 'battle', 'time': '1:02:03', 'battles': 5, 'drop': 2}

    def get_accumulated_result(self):
        return self._acc


class FakeCtx:
    def __init__(self, name='默认', region='CN', task='battle'):
        self.name = name
        self.cfg = FakeCfg()
        self.cfg.region = FakeCfg._Item(region)
        self.task_manager = FakeTaskManager(task=task)
        self._running = False

    @property
    def is_running(self):
        return self._running


@contextlib.contextmanager
def fake_bind(ctx):
    """registry.invoke 的 bind 替身：不触 scripts.task.context（保持测试离线）"""
    yield ctx


# ==================== keys（附录 A） ====================

class TestKeys(unittest.TestCase):
    # 附录 A 非单字符的控制字符/名称别名 → KEYMAP 键字符（const.py 为准）
    EXPECTED = {
        'F1': '\x70', 'F5': '\x74', 'F10': '\x79',
        '1': '1', '8': '8',
        'ESC': '\x1B', 'SPACE': ' ', 'BACK': '\x08',
        'PLUS': '\xBB', 'SEMICOLON': '\xBA', 'QUOTE': '\xDE', 'BACKSLASH': '\xDC',
        'COMMA': '\xBC', 'PERIOD': '\xBE', 'SLASH': '\xBF',
        'LEFT': '\x25', 'UP': '\x26', 'RIGHT': '\x27', 'DOWN': '\x28',
        'NUM4': '\x64', 'NUM9': '\x69',
        'K': 'K', 'W': 'W', 'M': 'M',
    }

    def test_expected_mappings(self):
        for alias, key in self.EXPECTED.items():
            self.assertEqual(api.resolve_key(alias), key, alias)

    def test_all_resolve_into_keymap(self):
        for alias, key in api.KEY_ALIASES.items():
            self.assertIn(key, KEYMAP, f'别名 {alias} 映射的键 {key!r} 不在 KEYMAP')

    def test_coverage_at_least_appendix_a(self):
        # 附录 A 计 64 项：F1~F10(10)+1~8(8)+QWER(4)+TYUIOP(6)+A~L(9)+Z X C V B N M(7)
        # +ESC/SPACE/BACK(3)+七个符号(7)+方向(4)+NUM4~9(6)
        self.assertGreaterEqual(len(api.KEY_ALIASES), 64)

    def test_case_insensitive(self):
        self.assertEqual(api.resolve_key('esc'), '\x1B')
        self.assertEqual(api.resolve_key(' f10 '), '\x79')

    def test_unknown_raises_validation(self):
        for bad in ('F11', 'HOME', '按', '', 'A1'):
            with self.assertRaises(errors.ApiError) as cm:
                api.resolve_key(bad)
            self.assertEqual(cm.exception.code, errors.VALIDATION)


# ==================== errors（契约 §1.4） ====================

class TestErrors(unittest.TestCase):
    STATUS = {
        'VALIDATION': 400, 'UNAUTHORIZED': 401, 'NOT_FOUND': 404,
        'TASK_RUNNING': 409,
        'DEVICE_NOT_READY': 409, 'EVENTS_TRUNCATED': 410, 'NOT_IMPLEMENTED': 501,
        'INTERNAL': 500,
    }

    def test_code_status_mapping(self):
        for code, status in self.STATUS.items():
            e = errors.ApiError(code, 'msg')
            self.assertEqual(e.code, code)
            self.assertEqual(e.http_status, status, code)
        self.assertEqual(set(errors.HTTP_STATUS), set(self.STATUS))

    def test_explicit_status_overrides(self):
        self.assertEqual(errors.ApiError('NOT_FOUND', 'msg', http_status=418).http_status, 418)

    def test_unknown_code_defaults_400(self):
        self.assertEqual(errors.ApiError('WHATEVER', 'msg').http_status, 400)

    def test_subclasses(self):
        cases = [
            (errors.ValidationError, 'VALIDATION', 400),
            (errors.UnauthorizedError, 'UNAUTHORIZED', 401),
            (errors.NotFoundError, 'NOT_FOUND', 404),
            (errors.TaskRunningError, 'TASK_RUNNING', 409),
            (errors.DeviceNotReadyError, 'DEVICE_NOT_READY', 409),
            (errors.EventsTruncatedError, 'EVENTS_TRUNCATED', 410),
            (errors.InternalError, 'INTERNAL', 500),
        ]
        for cls, code, status in cases:
            e = cls('msg', detail={'k': 1})
            self.assertEqual((e.code, e.http_status), (code, status))
            self.assertEqual(e.detail, {'k': 1})

    def test_to_dict(self):
        e = errors.ApiError(errors.DEVICE_NOT_READY, 'device not ready', detail={'cfg': 'c1'})
        self.assertEqual(e.to_dict(), {'error': {'code': 'DEVICE_NOT_READY', 'message': 'device not ready', 'detail': {'cfg': 'c1'}}})
        self.assertEqual(errors.ApiError(errors.INTERNAL, 'x').to_dict(),
                         {'error': {'code': 'INTERNAL', 'message': 'x'}})


# ==================== whitelist（附录 D 照抄核对） ====================

_APPENDIX_D_INCLUDED = [
    'isMenu', 'isTerminal',
    'isQuestList', 'isQuestListEnd', 'isQuestClose', 'isQuestBack', 'isQuestOPen',
    'isTurnBegin', 'isAttackBack',
    'isBattleFormation', 'isNeedFormationServant',
    'isChooseFriend', 'isFriend', 'isFriendex', 'isNoFriend', 'isFriendListEnd',
    'isAssistReisou', 'isGrandAssist',
    'isNext', 'isBattleFinished', 'isCompleteDirectly', 'isBattleContinue',
    'isBattleTips', 'isBattleDefeated',
    'isApEmpty', 'isEatComfirmation', 'isQuestAP', 'getCurrentAP',
    'isTheWarehouseFull', 'isInsufficientStormCanisters', 'getStormCanisters',
    'isSpecialDropRainbowBox',
    'isPopClose', 'isCloseTips', 'isNotice', 'isForward', 'isUpdate', 'isAppUpdate',
    'isDataUpdate', 'isGameAnnounce', 'isInformationUpdate',
    'isSkip', 'isOption', 'isDailogue', 'optionBars',
    'isMaintian', 'isNetworkError',
    'isDetails', 'isHideTaskico', 'isTiamat', 'isGoto', 'isBackInterlude',
    'isChapterClearance', 'isFirstPassed', 'isNotFree', 'isFree', 'isRedDot',
    'isOrdealCall', 'getOrdealCall', 'isGrandDuel', 'isGrandNext', 'findGrandClass',
    'isNextOne',
    'isFpSummon', 'isMainGacha', 'isGachaFinish', 'isfreeDaily', 'isFpDaily',
    'isAddFriend',
    'isMultiStreaks', 'isGuts',
    'isUseTeapot', 'setTeapot',
    'getTeamIndex',
    'getTurn', 'getStage', 'getTotalStage',
    'getAllServanthp', 'getFieldServantHp', 'getAllServantLevel', 'getServantCount',
    'getCurrentServantInfo', 'getCurrentEnemyInfo',
    'getEnemyCount',
    'getQP', 'getEventPoint',
    'getQuestTitle',
    'isChaldeaDoor',
]
_APPENDIX_D_ARCHIVE = ['getKizunaLevel', 'isSpecialDropSuspended']
_APPENDIX_D_EXCLUDED = ['setupFriend', 'isFriendChange', 'findFriend', 'waitMotinStable',
                        'save', 'show', 'drawPositionGroups', 'snapshotTest',
                        'comparePositions', 'findTargetOnMap', 'getLvAndName',
                        'findNextOne', 'findRedDot']


class TestWhitelist(unittest.TestCase):
    def test_included_all_present(self):
        for name in _APPENDIX_D_INCLUDED:
            self.assertIn(name, api.QUERYABLE, name)

    def test_archive_side_effect_set(self):
        self.assertEqual(api.ARCHIVE_SIDE_EFFECT, {'getKizunaLevel', 'isSpecialDropSuspended'})
        for name in _APPENDIX_D_ARCHIVE:
            self.assertNotIn(name, api.QUERYABLE, f'{name} 属 archive 集合，不得混入主表')

    def test_excluded_absent(self):
        for name in _APPENDIX_D_EXCLUDED:
            self.assertNotIn(name, api.QUERYABLE, name)
            self.assertNotIn(name, api.ARCHIVE_SIDE_EFFECT, name)
            self.assertTrue(api.EXCLUDED.get(name), f'{name} 缺排除理由')

    def test_queryable_all_union(self):
        all_set = api.whitelist.queryable_all()
        self.assertTrue(set(_APPENDIX_D_INCLUDED + _APPENDIX_D_ARCHIVE) <= all_set)


# ==================== meta（检测目录加载器） ====================

class TestMeta(unittest.TestCase):
    META = {
        'source': 'regions.py', 'source_sha1': 'abc123',
        'methods': [
            {'name': 'isMenu', 'line': 148, 'kind': 'template', 'returns': 'bool',
             'params': {'rect': [0.862, 0.851, 1.0, 0.94], 'threshold': 0.05},
             'templates': ['base/MENU'], 'desc': '', 'extraction': 'auto'},
            {'name': 'setupFriend', 'line': 37, 'kind': 'text', 'returns': 'any',
             'params': {}, 'templates': [], 'desc': '', 'extraction': 'partial'},
            {'name': 'getKizunaLevel', 'line': 106, 'kind': 'ocr', 'returns': 'int',
             'params': {'rect': [0.84, 0.33, 0.92, 0.62]}, 'templates': [], 'desc': '', 'extraction': 'auto'},
        ],
    }
    # 描述层现随识别声明单源：impl=python 注记条目（原 detect_desc.json 已退役）
    DESC = {'version': 1, 'predicates': {'isMenu': {'impl': 'python',
            'desc': '检测是否在主界面', 'tags': ['nav'], 'returns': 'bool'}}}

    def setUp(self):
        api.meta._cache.clear()
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        # _meta_dir 指向临时目录：真实仓库 assets/config 可能存在（并行任务产出），
        # 测试必须与磁盘现状解耦
        patcher = patch.object(api.meta, '_meta_dir', return_value=self.dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def _write(self, name, data):
        (self.dir / name).write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    def test_catalog_structure_and_whitelist_filter(self):
        self._write('detect_meta.json', self.META)
        self._write('detect.json', self.DESC)
        cat = api.load_catalog()
        # 版本前缀取自权威源（硬编码会在每次改版本号时把测试带崩）
        self.assertEqual(cat['catalog_version'], f'{api.meta.__semver__}+2')   # setupFriend 被白名单滤除
        self.assertEqual(cat['regions'], ['CN', 'JP'])
        self.assertEqual(cat['templates_index_ref'], '/v1/templates')
        names = [s['name'] for s in cat['states']]
        self.assertEqual(names, ['isMenu', 'getKizunaLevel'])  # 保持 meta JSON 顺序
        m = cat['states'][0]['meta']
        self.assertEqual(m['desc'], '检测是否在主界面')          # sidecar 覆盖生效
        self.assertEqual(m['type'], 'template')
        self.assertEqual(m['rect'], [0.862, 0.851, 1.0, 0.94])
        self.assertEqual(m['threshold'], 0.05)
        self.assertEqual(m['source'], 'regions.py:148')
        self.assertEqual(m['extraction'], 'auto')
        self.assertEqual(m['tags'], ['nav'])
        # archive 集合：目录可见且 side_effect=archive
        self.assertEqual(cat['states'][1]['meta']['side_effect'], 'archive')

    def test_method_meta_archive_side_effect(self):
        self._write('detect_meta.json', self.META)
        self.assertEqual(api.method_meta('getKizunaLevel')['side_effect'], 'archive')
        self.assertEqual(api.method_meta('isMenu')['side_effect'], 'none')
        # 注记条目不携带 side_effect——契约附录 D（whitelist 硬编码）优先
        self._write('detect.json', {'version': 1, 'predicates': {
            'getKizunaLevel': {'impl': 'python', 'desc': 'x', 'side_effect': 'none'}}})
        self.assertEqual(api.method_meta('getKizunaLevel')['side_effect'], 'archive')

    def test_missing_files_degrade(self):
        cat = api.load_catalog()   # 无任何 JSON → 空目录 + warning，不抛
        self.assertEqual(cat['catalog_version'], f'{api.meta.__semver__}+0')
        self.assertEqual(cat['states'], [])
        self.assertIsNone(api.method_meta('isMenu'))

    def test_invalid_json_degrade(self):
        (self.dir / 'detect_meta.json').write_text('{oops', encoding='utf-8')
        cat = api.load_catalog()
        self.assertEqual(cat['catalog_version'], f'{api.meta.__semver__}+0')
        self.assertEqual(cat['states'], [])

    def test_resolve_templates_by_region(self):
        img = types.SimpleNamespace(
            IMG_CN=types.SimpleNamespace(value=types.SimpleNamespace(_names=['MENU'])),
            IMG_JP=types.SimpleNamespace(value=types.SimpleNamespace(_names=['MENU', 'ATTACK'])),
        )
        with patch.object(api.meta, '_img', return_value=img):
            self.assertEqual(api.meta.resolve_templates(['base/MENU'], 'CN'), ['cn/MENU'])
            self.assertEqual(api.meta.resolve_templates(['base/MENU'], 'JP'), ['jp/MENU'])
            self.assertEqual(api.meta.resolve_templates(['base/MENU'], None), ['base/MENU'])
            self.assertEqual(api.meta.resolve_templates(['reisou/teatime'], 'CN'), ['reisou/teatime'])
        # IMG 不可用（导入失败）：引用原样返回不抛
        with patch.object(api.meta, '_img', side_effect=ImportError('no cv2')):
            self.assertEqual(api.meta.resolve_templates(['base/MENU'], 'CN'), ['base/MENU'])


# ==================== query_state（过滤 / 轻量 / 副作用拦截） ====================

class TestQueryState(unittest.TestCase):
    def setUp(self):
        self.ctx = FakeCtx('默认', 'CN')

    def _run(self, names, with_meta=True, detect=None, meta_fn=None):
        detect = detect or fake_detect(isMenu=True, getTurn=3)
        meta_fn = meta_fn or (lambda n, region=None: {'desc': n} if n == 'isMenu' else None)
        with patch.object(api.state, '_new_detect', return_value=detect), \
                patch.object(api.meta, 'method_meta', side_effect=meta_fn):
            return api.tools._tool_query_state(self.ctx, names, with_meta)

    def test_comma_and_list_names(self):
        out = self._run('isMenu,getTurn', with_meta=False)
        self.assertEqual(out, {'isMenu': True, 'getTurn': 3})
        out = self._run(['isMenu', ' isTurnBegin '], with_meta=False)
        self.assertEqual(out, {'isMenu': True, 'isTurnBegin': False})

    def test_meta_inline(self):
        out = self._run('isMenu,getTurn', with_meta=True)
        self.assertEqual(out['isMenu'], {'value': True, 'meta': {'desc': 'isMenu'}})
        self.assertEqual(out['getTurn'], {'value': 3})   # 无 meta 数据 → 仅 value

    def test_unknown_name_not_found(self):
        with self.assertRaises(errors.ApiError) as cm:
            self._run('isMenu,setupFriend', with_meta=False)
        self.assertEqual(cm.exception.code, errors.NOT_FOUND)
        self.assertEqual(cm.exception.detail['excluded'], {'setupFriend': api.EXCLUDED['setupFriend']})

    def test_input_side_effect_blocked(self):
        # findNextOne/findRedDot 实现滑动屏幕——在排除表中（附录 D）：
        # NOT_FOUND 并带排除理由；_INPUT_SIDE_EFFECT 纵深防御在其后
        for name in ('findNextOne', 'findRedDot'):
            with self.assertRaises(errors.ApiError) as cm:
                self._run(name, with_meta=False)
            self.assertEqual(cm.exception.code, errors.NOT_FOUND)
            self.assertIn(name, api.EXCLUDED)

    def test_archive_predicate_allowed(self):
        out = self._run('getKizunaLevel', with_meta=False, detect=fake_detect())
        self.assertEqual(out, {'getKizunaLevel': None})   # 假 detect 无该方法 → null

    def test_predicate_exception_is_null(self):
        d = fake_detect(isMenu=RuntimeError('boom'), getTurn=None)
        out = self._run('isMenu', with_meta=False, detect=d)
        self.assertEqual(out, {'isMenu': None})

    def test_invalid_names(self):
        for bad in ('', ' , ', None, 42):
            with self.assertRaises(errors.ApiError) as cm:
                self._run(bad, with_meta=False)
            self.assertEqual(cm.exception.code, errors.VALIDATION, repr(bad))


# ==================== battle_state 拼装（契约 §3.5 / 附录 E） ====================

class TestBattleStateAssemble(unittest.TestCase):
    def test_in_battle_full(self):
        d = fake_detect(
            getTurn=3, getStage=2, getTotalStage=3, getServantCount=3, getEnemyCount=2,
            getCurrentServantInfo=[('Mash', 80, 14285)], getCurrentEnemyInfo=[('Wyvern', 42, 21034)],
            isTurnBegin=True, getCurrentAP=(35, 80), getQP=15200, getEventPoint=3200,
            getStormCanisters=5, isNext=True,
        )
        s = api.state._assemble(d, '默认', 'CN')
        self.assertEqual(s['cfg'], '默认')
        self.assertEqual(s['region'], 'CN')
        self.assertTrue(s['in_battle'])
        self.assertEqual((s['turn'], s['stage'], s['total_stage']), (3, 2, 3))
        self.assertEqual((s['servant_count'], s['enemy_count']), (3, 2))
        self.assertEqual(s['servants'], [{'slot': 1, 'name': 'Mash', 'lv': 80, 'hp': 14285}])
        self.assertEqual(s['enemies'], [{'pos': 1, 'name': 'Wyvern', 'lv': 42, 'hp': 21034}])
        self.assertEqual(s['battle'], {'qp': 15200, 'event_point': 3200, 'storm_canisters': 5})
        self.assertEqual(s['ap'], [35, 80])
        self.assertTrue(s['screen']['isTurnBegin'] and not s['screen']['isMenu'])

    def test_qp_gated_on_settlement(self):
        # 非结算界面（无 isNext/isBattleFinished 等）不读 qp 区域——宁缺勿错
        d = fake_detect(getTurn=1, isTurnBegin=True, getQP=999, getEventPoint=888)
        s = api.state._assemble(d, '默认', 'CN')
        self.assertTrue(s['in_battle'])
        self.assertEqual(s['battle'], {'qp': None, 'event_point': None, 'storm_canisters': None})

    def test_not_in_battle_fields_null(self):
        d = fake_detect(isMenu=True, getTurn=None, getQP=999)
        s = api.state._assemble(d, '默认', 'JP')
        self.assertFalse(s['in_battle'])
        for k in ('turn', 'stage', 'total_stage', 'servant_count', 'enemy_count', 'servants', 'enemies', 'battle'):
            self.assertIsNone(s[k], k)
        self.assertEqual(s['screen'], {'isMenu': True, 'isTurnBegin': False, 'isAttackBack': False,
                                       'isBattleFormation': False, 'isChooseFriend': False})

    def test_ocr_failure_is_null_not_raise(self):
        d = fake_detect(getTurn=RuntimeError('ocr boom'), isTurnBegin=True,
                        getCurrentServantInfo=None, getCurrentAP=None)
        s = api.state._assemble(d, '默认', 'CN')
        self.assertTrue(s['in_battle'])
        self.assertIsNone(s['turn'])
        self.assertEqual(s['servants'], [])
        self.assertIsNone(s['ap'])

    def test_malformed_info_rows_dropped(self):
        d = fake_detect(isBattleFinished=True, getCurrentServantInfo=[('A', 1, 2), None, ('B',), (1, 2, 3, 4)])
        s = api.state._assemble(d, '默认', 'CN')
        self.assertEqual(s['servants'], [{'slot': 1, 'name': 'A', 'lv': 1, 'hp': 2}])


# ==================== task_goal_state（设计文档 §5.2） ====================

class TestGoalState(unittest.TestCase):
    def test_budget_and_running(self):
        ctx = FakeCtx('A', 'JP')
        ctx._running = True
        g = api.goal._goal_from_ctx(ctx)
        self.assertEqual(g['cfg'], 'A')
        self.assertTrue(g['running'])
        self.assertEqual(g['current_task'], 'battle')
        self.assertEqual(g['budget'], {'battle_count': 12, 'use_up_ap': True,
                                       'eat_apple': '金苹果', 'apple_kind': 0,
                                       'event_points': 200})
        self.assertEqual(g['accumulated'], {'task': 'battle', 'time': '1:02:03',
                                            'battles': 5, 'drop': 2})

    def test_idle_ctx(self):
        # 无 current_task 时 manager 累计结果 task 为空串（get_accumulated_result 语义）→ null
        ctx = FakeCtx('B', task=None)
        ctx.task_manager = FakeTaskManager(task=None, acc={'task': '', 'time': '0:00:10', 'battles': 0, 'drop': 0})
        g = api.goal._goal_from_ctx(ctx)
        self.assertFalse(g['running'])
        self.assertIsNone(g['current_task'])
        self.assertEqual(g['accumulated'], {'task': None, 'time': '0:00:10', 'battles': 0, 'drop': 0})

    def test_manager_failure_is_tolerated(self):
        ctx = FakeCtx('C')
        ctx.task_manager = None
        g = api.goal._goal_from_ctx(ctx)
        self.assertIsNone(g['current_task'])
        self.assertEqual(g['accumulated'], {'task': None, 'time': None, 'battles': None, 'drop': None})


# ==================== registry（invoke / 包装 / 参数校验） ====================

class TestRegistry(unittest.TestCase):
    def setUp(self):
        self.ctx = FakeCtx('R1')
        self._cleanup = []
        p1 = patch.object(api.ctxbind, 'resolve_ctx', return_value=self.ctx)
        p2 = patch.object(api.ctxbind, 'bind', fake_bind)   # 不触 scripts.task.context
        p1.start()
        p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)

    def tearDown(self):
        for name in self._cleanup:
            api.TOOL_REGISTRY.pop(name, None)

    def _register(self, name, fn):
        api.tool(name, 'observe', True, '测试工具')(fn)
        self._cleanup.append(name)
        return name

    def test_invoke_passes_ctx_and_kwargs(self):
        self._register('t_dummy', lambda ctx, x=1: (ctx.name, x))
        self.assertEqual(api.invoke('t_dummy', cfg='任意', x=7), ('R1', 7))
        self.assertEqual(api.invoke('t_dummy'), ('R1', 1))

    def test_unknown_tool_not_found(self):
        with self.assertRaises(errors.ApiError) as cm:
            api.invoke('no_such_tool')
        self.assertEqual(cm.exception.code, errors.NOT_FOUND)

    def test_api_error_passthrough(self):
        def boom(ctx):
            raise errors.ApiError(errors.DEVICE_NOT_READY, 'no dev')
        self._register('t_boom', boom)
        with self.assertRaises(errors.ApiError) as cm:
            api.invoke('t_boom')
        self.assertEqual(cm.exception.code, errors.DEVICE_NOT_READY)

    def test_internal_wrapping_keeps_repr(self):
        def boom(ctx):
            raise ValueError('bad value')
        self._register('t_wrap', boom)
        with self.assertRaises(errors.ApiError) as cm:
            api.invoke('t_wrap')
        self.assertEqual(cm.exception.code, errors.INTERNAL)
        self.assertIn('ValueError', cm.exception.message)

    def test_arg_validation(self):
        self._register('t_args', lambda ctx, need, opt=0: need)
        with self.assertRaises(errors.ApiError) as cm:
            api.invoke('t_args', bogus=1)          # 未知参数
        self.assertEqual(cm.exception.code, errors.VALIDATION)
        with self.assertRaises(errors.ApiError) as cm:
            api.invoke('t_args')                    # 缺必需参数
        self.assertEqual(cm.exception.code, errors.VALIDATION)
        self.assertEqual(api.invoke('t_args', need='v'), 'v')

    def test_list_tools_scope_filter(self):
        self._register('t_scope', lambda ctx: 1)
        names = [t['name'] for t in api.list_tools()]
        self.assertIn('t_scope', names)
        self.assertEqual({t['name'] for t in api.list_tools(scope='battle')},
                         {'battle_tap_card', 'battle_cast_skill',       # §3.15 四工具
                          'battle_order_change', 'battle_select_enemy'})
        self.assertTrue(all(t['scope'] == 'task' for t in api.list_tools(scope='task')))
        entry = next(t for t in api.list_tools() if t['name'] == 't_scope')
        self.assertEqual(entry, {'name': 't_scope', 'scope': 'observe', 'readonly': True,
                                 'side_effect': 'none', 'desc': '测试工具'})

    def test_duplicate_registration_rejected(self):
        self._register('t_dup', lambda ctx: 1)
        with self.assertRaises(RuntimeError):
            api.tool('t_dup', 'observe', True, '')(lambda ctx: 2)

    def test_registered_tool_set_stage1(self):
        # 注册面：observe/navigate/task 三组；task_start 有意缺席（确认门）。
        # config 组（plans.py）与 cheat 组（cheat.py）——契约 §3.25/§3.26
        names = {t['name'] for t in api.list_tools()}
        self.assertTrue({'screenshot', 'ocr', 'query_state', 'log_tail', 'detect_catalog',
                         'template', 'battle_state'} <= names)
        self.assertTrue({'tap', 'swipe', 'press', 'back', 'launch_app'} <= names)
        self.assertTrue({'task_status', 'list_plans', 'task_stop', 'task_restart'} <= names)
        self.assertTrue({'plan_get', 'plan_update'} <= names)               # config scope
        self.assertTrue({'cheat_status', 'cheat_enhance', 'cheat_enhance_from_screen',
                         'cheat_kill_all', 'cheat_clean'} <= names)         # cheat scope
        self.assertTrue({'device_connect', 'device_disconnect',
                         'device_reconnect'} <= names)                      # 契约 §3.27
        self.assertTrue({'battle_tap_card', 'battle_cast_skill',
                         'battle_order_change', 'battle_select_enemy'} <= names)  # 契约 §3.15
        self.assertTrue({'navigate_home', 'navigate_ordeal_call',
                         'navigate_grand_duel'} <= names)
        self.assertNotIn('task_start', names)
        # scope 归组核对（config/cheat；契约 §3.15 battle）
        self.assertEqual({t['name'] for t in api.list_tools(scope='config')},
                         {'plan_get', 'plan_update'})
        self.assertEqual({t['name'] for t in api.list_tools(scope='cheat')},
                         {'cheat_status', 'cheat_enhance', 'cheat_enhance_from_screen',
                          'cheat_kill_all', 'cheat_clean'})
        self.assertEqual({t['name'] for t in api.list_tools(scope='battle')},
                         {'battle_tap_card', 'battle_cast_skill',
                          'battle_order_change', 'battle_select_enemy'})
        writable = ('tap', 'swipe', 'press', 'back', 'launch_app', 'task_stop',
                    'task_restart', 'plan_update', 'cheat_enhance',
                    'cheat_enhance_from_screen', 'cheat_kill_all', 'cheat_clean',
                    'device_disconnect', 'device_reconnect',
                    'battle_tap_card', 'battle_cast_skill',
                    'battle_order_change', 'battle_select_enemy',
                    'navigate_home', 'navigate_ordeal_call', 'navigate_grand_duel')
        for t in api.list_tools():
            if t['name'] in writable:
                self.assertFalse(t['readonly'], t['name'])
            else:
                self.assertTrue(t['readonly'], t['name'])


if __name__ == '__main__':
    unittest.main()
