# coding: utf-8
"""识别声明解释器（scripts/detect/defs.py）守护测试：合并/校验/求值/挂载全离线。

桩实例记录原语调用（断言解释器 1:1 映射到既有原语、帧刷新参数透传），
不依赖 cv2/IMG/OCR。校验用例的模板名用真实注册名（SKIP/CANTSKIP，cn 组在册），
求值用例绕过校验直挂（attach 不查模板），可用桩名。
"""
import json
import shutil
import time
import sys
import tempfile
import types
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'MoonCancer'))

from scripts.detect import defs as D


def make_stub(*, compare=False, find=False, select=False, allmatches=None,
              ocr_text='', ocr_single='', ocr_int=0, ocr_all=None, extra=None):
    """原语桩：记录调用实参，返回预置值"""
    calls = []

    class Stub:
        tmpl = types.SimpleNamespace(TA='tmplA', TB='tmplB')
        pyPred = lambda self: True   # noqa: E731  模拟 Python 保留谓词（跨源引用）

        def _compare(self, t, rect=(0, 0, 1, 1), threshold=.05, refresh=True):
            calls.append(('_compare', t, rect, threshold, refresh))
            return compare

        def _find(self, t, rect=(0, 0, 1, 1), threshold=.05, **kw):
            calls.append(('_find', t, rect, threshold, kw.get('refresh', True)))
            return (11, 22) if find else False

        def _select(self, ts, rect=(0, 0, 1, 1), threshold=.05, matches=1, refresh=True):
            calls.append(('_select', ts, rect, threshold, refresh))
            return (33, 44) if select else False

        def _findAllMatches(self, t, rect=(0, 0, 1, 1), threshold=.05, refresh=True, **kw):
            calls.append(('_findAllMatches', t, rect, threshold, refresh))
            return allmatches or []

        def _ocrInt(self, rect, refresh=True, padding=0):
            calls.append(('_ocrInt', rect, refresh))
            return ocr_int

        def _ocrAllInt(self, rect, padding=20):
            calls.append(('_ocrAllInt', rect))
            return ocr_all or []

        def _ocrText(self, rect, refresh=True, padding=20):
            calls.append(('_ocrText', rect, refresh))
            return ocr_text

        def _ocrSingleText(self, rect, refresh=True, padding=10):
            calls.append(('_ocrSingleText', rect, refresh))
            return ocr_single

    for k, v in (extra or {}).items():
        setattr(Stub, k, v)
    return Stub, calls


def entry(recognition, returns='bool', desc='d'):
    return {'desc': desc, 'returns': returns, 'recognition': recognition}


def tmpl(roi=None, threshold=None, refresh=None, templates=('TA',)):
    """TemplateMatch 原子节点（默认桩名 TA——求值直挂不查资产；校验用例传真实注册名）"""
    n = {'algorithm': 'TemplateMatch', 'template': list(templates)}
    if roi: n['roi'] = roi
    if threshold is not None: n['threshold'] = threshold
    if refresh is not None: n['refresh'] = refresh
    return n


def ocr(words=('词',), roi=None, single=None, returns='bool', refresh=None):
    """OCR 原子条目（entry 包装）"""
    n = {'algorithm': 'OCR', 'expected': list(words)}
    if roi: n['roi'] = roi
    if single is not None: n['single'] = single
    if refresh is not None: n['refresh'] = refresh
    return entry(n, returns=returns)


class AttachedCase(TestCase):
    """_ATTACHED 是模块级全局：用例间清理，避免污染碰撞判定"""

    def setUp(self):
        self._saved = set(D._ATTACHED)

    def tearDown(self):
        D._ATTACHED.clear()
        D._ATTACHED.update(self._saved)


class TestMerge(TestCase):
    def test_field_level_merge(self):
        base = {'a': 1, 'roi': [0.1, 0.1, 0.2, 0.2],
                'rec': {'algorithm': 'OCR', 'expected': ['x'], 'roi': [0, 0, 1, 1]}}
        overlay = {'rec': {'expected': ['y']}, 'returns': 'pos'}
        merged = D._merge(base, overlay)
        self.assertEqual(merged['rec']['expected'], ['y'])       # 数组整体替换
        self.assertEqual(merged['rec']['roi'], [0, 0, 1, 1])     # 未写字段继承
        self.assertEqual(merged['rec']['algorithm'], 'OCR')
        self.assertEqual(merged['returns'], 'pos')               # 标量替换
        self.assertEqual(merged['a'], 1)                         # 未写条目字段继承

    def test_overlay_new_name_adds(self):
        self.assertEqual(D._merge(None, {'desc': 'd'}), {'desc': 'd'})


class TestValidateRejects(TestCase):
    def vtmpl(self, **kw):
        """校验用例模板节点：默认真实注册名（模板存在性走真实资产）"""
        kw.setdefault('templates', ('SKIP',))
        return tmpl(**kw)

    def reject(self, table, frag=None):
        with self.assertRaises(D.DefsError) as cm:
            D.validate_table(table)
        if frag:
            self.assertIn(frag, str(cm.exception))

    def test_bad_name(self):
        self.reject({'bad name': entry(self.vtmpl())}, '标识符')

    def test_missing_recognition(self):
        self.reject({'p': {'desc': 'd', 'returns': 'bool'}}, 'recognition')

    def test_pixel_roi_rejected(self):
        # MAA 像素习惯 [x,y,w,h]：>1 硬报错并提示归一化
        self.reject({'p': entry(self.vtmpl(roi=[1122, 9, 96, 72]))}, '归一化')

    def test_degenerate_roi_rejected(self):
        self.reject({'p': entry(self.vtmpl(roi=[0.5, 0.5, 0.2, 0.2]))}, 'x1≤x2')

    def test_unknown_template(self):
        self.reject({'p': entry(self.vtmpl(templates=['NOPE']))}, '模板不存在')

    def test_unknown_and_reserved_algorithms(self):
        self.reject({'p': entry({'algorithm': 'Who'})}, '未知')
        self.reject({'p': entry({'algorithm': 'ColorMatch'})}, '预留')
        self.reject({'p': entry({'algorithm': 'Not'})}, '预留')

    def test_poslist_multi_template_rejected(self):
        node = self.vtmpl(templates=['SKIP', 'CANTSKIP'])
        self.reject({'p': entry(node, returns='pos_list')}, 'pos_list')

    def test_returns_shape_consistency(self):
        self.reject({'p': entry({'algorithm': 'And', 'all_of': [ocr()['recognition']]},
                                returns='int')}, '单原子 OCR')
        self.reject({'p': ocr(returns='pos')}, 'TemplateMatch')
        self.reject({'p': entry(self.vtmpl(), returns='int')}, '单原子 OCR')

    def test_int_list_no_refresh_false(self):
        node = ocr(returns='int_list')['recognition'] | {'refresh': False}
        self.reject({'p': entry(node, returns='int_list')}, 'int_list')

    def test_expected_rules(self):
        self.reject({'p': {'desc': 'd', 'returns': 'bool',
                           'recognition': {'algorithm': 'OCR'}}}, 'expected')
        self.reject({'p': {'desc': 'd', 'returns': 'int',
                           'recognition': {'algorithm': 'OCR', 'expected': ['x']}}}, '禁止')
        self.reject({'p': {'desc': 'd', 'returns': 'str',
                           'recognition': {'algorithm': 'OCR', 'expected': ['x']}}}, '禁止')

    def test_composite_child_returns_rejected(self):
        self.reject({'p': entry({'algorithm': 'Or',
                                 'any_of': [{'algorithm': 'OCR', 'expected': ['x'], 'returns': 'bool'}]})},
                    '不携带 returns')

    def test_real_repo_declaration_valid(self):
        """仓库 detect.json + 区域覆盖必须始终可加载可校验（防契约漂移）"""
        table, _ = D.load_defs()
        D.validate_table(table)
        for name in ('isSkip', 'isNeedFormationServant', 'isChapterClearance'):
            self.assertIn(name, table)
        jp_table, jp_names = D.load_defs('JP')          # 日服覆盖存在（isQuestOPen 後開放）
        D.validate_table(jp_table)
        self.assertEqual(jp_names, {'isQuestOPen'})
        self.assertEqual(jp_table['isQuestOPen']['recognition']['expected'], ['後開放'])


class TestEval(AttachedCase):
    def test_servant_select_title_and_same_frame_hint(self):
        table, _ = D.load_defs()
        rule = table['isServantSelect']
        for title in ('从者选择', 'サーヴァント選択'):
            Stub, calls = make_stub(ocr_single=title)
            self.assertTrue(self.eval_on(Stub, rule))
            self.assertEqual(calls, [('_ocrSingleText', (0.64, 0, 1, 0.09), True)])
        for hint in ('请点击想要替换的从者', '入れ替えたいサーヴァントを'):
            Stub, calls = make_stub(ocr_single=hint)
            self.assertTrue(self.eval_on(Stub, rule))
            self.assertEqual(calls[-1], ('_ocrSingleText', (0.41, 0, 0.7, 0.05), False))
        for title in ('助战选择', 'サポート選択'):
            Stub, _ = make_stub(ocr_single=title)
            self.assertFalse(self.eval_on(Stub, rule))

    def eval_on(self, stub_cls, entry_):
        D.attach(stub_cls, {'p': entry_}, {'p'})
        return getattr(stub_cls, 'p')(stub_cls())

    def test_bool_single_compare(self):
        Stub, calls = make_stub(compare=True)
        v = self.eval_on(Stub, entry(tmpl(roi=[0.1, 0.2, 0.3, 0.4], threshold=0.02)))
        self.assertTrue(v)
        self.assertEqual(calls, [('_compare', 'tmplA', (0.1, 0.2, 0.3, 0.4), 0.02, True)])

    def test_bool_multi_select_truthy(self):
        Stub, calls = make_stub(select=True)
        node = tmpl(refresh=False, templates=('TA', 'TB'))
        self.assertTrue(self.eval_on(Stub, entry(node)))
        self.assertEqual(calls[0][1], ('tmplA', 'tmplB'))
        self.assertFalse(calls[0][4])                            # refresh 透传

    def test_pos_single_find_and_multi_select(self):
        Stub, calls = make_stub(find=True)
        self.assertEqual(self.eval_on(Stub, entry(tmpl(), returns='pos')), (11, 22))
        self.assertEqual(calls[-1][0], '_find')
        Stub, calls = make_stub(select=True)
        node = tmpl(templates=('TA', 'TB'))
        self.assertEqual(self.eval_on(Stub, entry(node, returns='pos')), (33, 44))
        self.assertEqual(calls[-1][0], '_select')

    def test_poslist_single(self):
        Stub, _ = make_stub(allmatches=[[1, 2]])
        self.assertEqual(self.eval_on(Stub, entry(tmpl(), returns='pos_list')), [[1, 2]])

    def test_ocr_contains_fullscreen_and_single(self):
        Stub, calls = make_stub(ocr_text='已通关任务')
        self.assertTrue(self.eval_on(Stub, ocr(('通关', '达成'))))
        self.assertEqual(calls[0], ('_ocrText', (0, 0, 1, 1), True))   # 缺省全屏取新帧
        Stub, calls = make_stub(ocr_single='选择')
        self.assertTrue(self.eval_on(Stub, ocr(('选择',), roi=[0.1, 0.2, 0.3, 0.4], single=True)))
        self.assertEqual(calls[0][0], '_ocrSingleText')
        self.assertEqual(calls[0][1], (0.1, 0.2, 0.3, 0.4))

    def test_ocr_numeric_passthrough(self):
        Stub, calls = make_stub(ocr_int=7)
        self.assertEqual(self.eval_on(Stub, ocr(returns='int')), 7)
        Stub, _ = make_stub(ocr_all=[1, 2])
        self.assertEqual(self.eval_on(Stub, ocr(returns='int_list')), [1, 2])

    def test_or_short_circuit_and_name_ref(self):
        Stub, calls = make_stub(ocr_text='命中词')
        recog = {'algorithm': 'Or', 'any_of': [ocr(('命中词',))['recognition'], 'pyPred']}
        self.assertTrue(self.eval_on(Stub, entry(recog)))
        self.assertEqual(len([c for c in calls if c[0] == '_ocrText']), 1)  # 短路：第二子未求值

    def test_unknown_ref_rejected_at_attach(self):
        # 引用存在性在挂载期解析（需类上下文补查 Python 侧谓词），validate 不做
        Stub, _ = make_stub()
        with self.assertRaises(D.DefsError):
            D.attach(Stub, {'p': entry({'algorithm': 'Or', 'any_of': ['ghost']})}, {'p'})

    def test_forward_ref_and_python_cross_source(self):
        Stub, _ = make_stub(ocr_text='命中词')
        table = {
            'a': entry({'algorithm': 'Or', 'any_of': ['b', 'pyPred']}),   # 前向引用 + 跨源引用
            'b': ocr(('命中词',)),
        }
        D.attach(Stub, table, {'a', 'b'})
        self.assertTrue(getattr(Stub(), 'a')())

    def test_any_returns_coerces_by_node(self):
        Stub, _ = make_stub(select=True)
        self.assertTrue(self.eval_on(Stub, entry(tmpl(templates=('TA', 'TB')), returns='any')))

    def test_and_requires_all(self):
        Stub, _ = make_stub(compare=True, ocr_text='其他')
        recog = {'algorithm': 'And', 'all_of': [tmpl(), ocr(('无此词',))['recognition']]}
        self.assertFalse(self.eval_on(Stub, entry(recog)))


class TestAttach(AttachedCase):
    def test_collision_with_python_attr(self):
        Stub, _ = make_stub(extra={'p': lambda self: 1})
        with self.assertRaises(D.DefsError):
            D.attach(Stub, {'p': entry(tmpl())}, {'p'})

    def test_region_overlay_reattach_allowed(self):
        Base, _ = make_stub()
        D.attach(Base, {'p': entry(tmpl())}, {'p'})              # 基准挂公共实现
        Sub = type('Sub', (Base,), {})
        D.attach(Sub, {'p': ocr(('另词',))}, {'p'})       # 覆盖同名重挂合法
        self.assertIn(getattr(Sub(), 'p')(), (True, False))


class TestHotReload(AttachedCase):
    """热重载：mtime 去重 / 修改·新增·删除 / JP 覆盖回落 / 坏 JSON 保旧表"""

    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp(prefix='defs_hot_'))
        patcher = patch.object(D, '_config_dir', lambda: self.tmp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: shutil.rmtree(self.tmp, True))
        self.addCleanup(setattr, D, '_LOADED_MTIMES', None)
        self.addCleanup(D._BY_CLS.clear)
        D._LOADED_MTIMES = None

    def _write(self, name, doc):
        time.sleep(0.02)   # 保证 mtime 可分辨（连续写盘）
        (self.tmp / name).write_text(doc, encoding='utf-8', newline='\n')

    def _base(self, predicates):
        self._write('detect.json', json.dumps({'version': 1, 'predicates': predicates},
                                              ensure_ascii=False))

    def test_modify_add_remove(self):
        Stub, _ = make_stub(compare=False, ocr_text='命中')
        self._base({'p': entry(tmpl())})
        D.apply_defs(Stub)                                  # 启动挂载：p = 模板 bool（False）
        self.assertFalse(Stub().p())
        D.reload_if_changed(targets=((Stub, None),))        # 首调仅记录基线
        self._base({'p': ocr(('命中',))})                    # 修改：p 变 OCR contains
        D.reload_if_changed(targets=((Stub, None),))
        self.assertTrue(Stub().p())
        self._base({'p': ocr(('命中',)), 'q': ocr(('命中',))})   # 新增 q
        D.reload_if_changed(targets=((Stub, None),))
        self.assertTrue(Stub().q())
        self._write('detect.json', '{broken')                # 坏 JSON：保留旧表
        D.reload_if_changed(targets=((Stub, None),))
        self.assertTrue(Stub().p()) and self.assertTrue(Stub().q())
        self._base({'p': ocr(('命中',))})                    # 删除 q → delattr 摘除
        D.reload_if_changed(targets=((Stub, None),))
        self.assertTrue(Stub().p())
        self.assertFalse(hasattr(Stub, 'q'))

    def test_jp_overlay_override_and_fallback(self):
        Base, _ = make_stub(compare=False, ocr_text='命中')   # 基准 compare=False（带原语桩）
        Sub = type('Sub', (Base,), {})
        self._base({'p': entry(tmpl())})
        D.apply_defs(Base)                                   # 基准：compare False
        D.reload_if_changed(targets=((Base, None), (Sub, 'JP')))   # 基线（无覆盖）
        self._write('detect.JP.json', json.dumps({'version': 1, 'predicates': {
            'p': ocr(('命中',)), 'jpOnly': ocr(('命中',))}}, ensure_ascii=False))
        D.reload_if_changed(targets=((Base, None), (Sub, 'JP')))
        self.assertTrue(Sub().p())                           # JP 覆盖生效
        self.assertTrue(Sub().jpOnly())
        self._write('detect.JP.json', json.dumps({'version': 1, 'predicates': {
            'p': ocr(('命中',))}}, ensure_ascii=False))       # 摘除 jpOnly
        D.reload_if_changed(targets=((Base, None), (Sub, 'JP')))
        self.assertTrue(Sub().p())
        self.assertFalse(hasattr(Sub, 'jpOnly'))
        (self.tmp / 'detect.JP.json').unlink()               # 覆盖文件删除 → 回落基准
        D.reload_if_changed(targets=((Base, None), (Sub, 'JP')))
        self.assertFalse(Sub().p())          # 回落基准 compare
        self.assertNotIn('p', Sub.__dict__)  # 子类上的覆盖已摘除（经继承解析基准）


class TestApplyDefsRegion(AttachedCase):
    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp(prefix='defs_test_'))
        (self.tmp / 'detect.json').write_text(json.dumps({
            'version': 1, 'predicates': {'basePred': entry(tmpl())}}), encoding='utf-8')
        (self.tmp / 'detect.JP.json').write_text(json.dumps({
            'version': 1, 'predicates': {'basePred': ocr(('JP词',)),
                                          'jpOnly': ocr(('独有',))}}), encoding='utf-8')
        patcher = patch.object(D, '_config_dir', lambda: self.tmp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: shutil.rmtree(self.tmp, True))

    def test_base_and_region_attachment(self):
        Base = type('Base', (), {'tmpl': types.SimpleNamespace(SKIP='t')})
        D.apply_defs(Base)
        self.assertIn('basePred', D._ATTACHED)                   # 基准全表挂公共实现
        Sub = type('Sub', (Base,), {'tmpl': types.SimpleNamespace(SKIP='t')})
        table = D.apply_defs(Sub, region='JP')
        self.assertEqual(set(table), {'basePred', 'jpOnly'})     # 合并视图完整
        self.assertIn('jpOnly', D._ATTACHED)                     # 覆盖名挂区域子类

    def test_missing_base_fails_fast(self):
        (self.tmp / 'detect.json').unlink()
        with self.assertRaises(D.DefsError):
            D.load_defs()
