# coding: utf-8
"""gen_detect_meta.py 的测试：提取正确性 / 幂等性 / 产物与 sidecar 结构校验。

不 import MoonCancer 包：生成器为纯标准库 ast 解析，经 importlib 按路径加载
（devTools 无包结构依赖，避免 sys.path 注入）。
"""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GEN_SCRIPT = ROOT / 'devTools' / 'gen_detect_meta.py'
META_PATH = ROOT / 'assets' / 'config' / 'detect_meta.json'
DESC_PATH = ROOT / 'assets' / 'config' / 'detect_desc.json'

SOURCE_REF = 'MoonCancer/scripts/detect/regions.py'
KINDS = {'template', 'ocr', 'text', 'composite', 'partial'}
RETURNS_VOCAB = {'bool', 'pos', 'pos_list', 'int', 'int_list', 'str', 'any'}
EXTRACTIONS = {'auto', 'manual', 'partial', 'defs'}
METHOD_FIELDS = {'name', 'line', 'kind', 'returns', 'params', 'templates', 'desc', 'extraction'}
DEFS_FIELDS = {'name', 'source', 'kind', 'returns', 'params', 'templates', 'desc', 'extraction'}
OVERRIDE_FIELDS = {'desc', 'tags', 'regions', 'side_effect', 'returns'}


def _load_gen():
    """按路径加载生成器模块（纯标准库，无 MoonCancer 依赖，加载无副作用）"""
    spec = importlib.util.spec_from_file_location('gen_detect_meta', GEN_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gen = _load_gen()


def _methods_by_name():
    """每次重新生成（而非读盘），保证测试针对当前 regions.py 的真实提取结果"""
    return {m['name']: m for m in gen.build_meta()['methods']}


# ---------- 提取正确性 ----------

def test_isMenu_template_extraction():
    """isMenu 已声明化（B1 迁移）：rect/缺省阈值仍由声明静态提取"""
    m = _methods_by_name()['isMenu']
    assert m['kind'] == 'template'
    assert m['params']['rect'] == [0.862, 0.851, 1, 0.94]
    assert m['params']['threshold'] == 0.05
    assert m['templates'] == ['base/MENU']
    assert m['returns'] == 'bool'
    assert m['extraction'] == 'defs'


def test_isGrandAssist_auto_extraction():
    """仍留 Python 的 template 类谓词维持 AST auto 提取（pos=TargetPos 等封闭集外特征）"""
    m = _methods_by_name()['isGrandAssist']
    assert m['kind'] == 'template'
    assert m['params']['rect'] == [0.165, 0.23, 0.2, 1]
    assert m['params']['threshold'] == 0.03
    assert m['templates'] == ['base/GRANDASSIST']
    assert m['returns'] == 'pos_list'
    assert m['extraction'] == 'auto'


def test_isBattleFormation_composite():
    m = _methods_by_name()['isBattleFormation']
    assert m['kind'] == 'composite'
    assert 'base/BATTLEBEGIN' in m['templates']
    assert 'base/LINE' in m['templates']


def test_getTurn_ocr_int():
    m = _methods_by_name()['getTurn']
    assert m['kind'] == 'ocr'
    assert m['returns'] == 'int'


def test_isPopClose_template():
    m = _methods_by_name()['isPopClose']
    assert m['kind'] == 'template'
    assert 'base/POPCLOSE' in m['templates']
    assert m['returns'] == 'pos'


def test_partial_and_manual_methods():
    """partial（循环/嵌套函数/动态矩形，能提多少提多少）与 manual（仅名称行号）分类"""
    by = _methods_by_name()
    # findFriend：嵌套函数 + 循环 + 动态礼装键 → partial；矩形/阈值/模板占位仍可提取
    ff = by['findFriend']
    assert ff['kind'] == 'partial' and ff['extraction'] == 'partial'
    assert ff['params']['rect'] == [0.1, 0.23, 0.3, 1]
    assert ff['params']['threshold'] == 0.015
    assert 'reisou/{e}' in ff['templates']
    # getCurrentEnemyInfo：循环内矩形随下标 i 平移 → partial；
    # 首个原语（if 判定的 HP 条 OCR）矩形为顶层字面量，仍可提取（能提多少提多少）
    ce = by['getCurrentEnemyInfo']
    assert ce['kind'] == 'partial'
    assert ce['params']['rect'] == [0.053, 0.175, 0.46, 0.23]
    # 无检测原语的工具/状态方法 → 仅名称行号（manual）
    for name in ('getTeamIndex', 'optionBars', 'getLvAndName'):
        assert by[name]['extraction'] == 'manual', name
    # isUseTeapot：矩形经局部变量赋值 → 可解析（isUseTeapot 的 rect = (0.66, 0.895, 0.72, 0.98)）
    assert by['isUseTeapot']['kind'] == 'composite'
    assert by['isUseTeapot']['params']['rect'] == [0.66, 0.895, 0.72, 0.98]
    assert set(by['isUseTeapot']['templates']) == {'base/ON', 'base/OFF', 'base/TEAPOT'}
    assert by['setTeapot']['params']['rect'] == [0.3, 0.5, 0.72, 0.72]
    assert set(by['setTeapot']['templates']) == {'base/ON', 'base/OFF', 'base/TEAPOT'}
    # getQuestTitle：矩形为 common.const 导入常量 QUEST_TITLE_RECT → 静态解析
    assert by['getQuestTitle']['params']['rect'] == [0.6, 0.165, 0.79, 0.228]


# ---------- 幂等 ----------

def test_idempotent_generation():
    """同一输入两次生成：dict 相等、序列化文本字节级一致（无时间戳、排序稳定）"""
    first = gen.build_meta()
    second = gen.build_meta()
    assert first == second
    assert gen.serialize(first) == gen.serialize(second)


def test_meta_on_disk_matches_regeneration():
    """落盘产物与重新生成结果一致（--check 的常驻测试版：regions.py 变更后必须重跑生成器）"""
    assert META_PATH.exists(), 'detect_meta.json 未落盘（先运行 uv run python devTools/gen_detect_meta.py）'
    assert META_PATH.read_text(encoding='utf-8') == gen.serialize(gen.build_meta())


# ---------- meta.json 结构 ----------

def test_meta_schema():
    meta = gen.build_meta()
    assert meta['source'] == SOURCE_REF
    assert len(meta['source_sha1']) == 12
    assert all(c in '0123456789abcdef' for c in meta['source_sha1'])

    names = [m['name'] for m in meta['methods']]
    assert names == sorted(names), 'methods 必须按 name 排序'
    assert len(names) == len(set(names)), '方法名不得重复'
    # 静态守卫：regions.py 公开方法规模（当前 97，防止提取器整体失效或重复计数）
    assert 80 <= len(names) <= 110

    for m in meta['methods']:
        if m['extraction'] == 'defs':
            # 识别声明条目（detect.json）：source 指声明文件，无 line
            assert set(m) == DEFS_FIELDS, m['name']
            assert m['source'] == 'assets/config/detect.json', m['name']
        else:
            assert set(m) == METHOD_FIELDS, m['name']
            assert isinstance(m['line'], int) and m['line'] > 0, m['name']
        assert isinstance(m['name'], str) and m['name'] and not m['name'].startswith('_')
        assert m['kind'] in KINDS, m['name']
        assert m['returns'] in RETURNS_VOCAB, m['name']
        assert m['extraction'] in EXTRACTIONS, m['name']
        assert isinstance(m['desc'], str)
        assert isinstance(m['templates'], list)
        assert all(isinstance(t, str) and '/' in t for t in m['templates']), m['name']
        assert set(m['params']) == {'rect', 'threshold'}
        rect = m['params']['rect']
        assert rect is None or (isinstance(rect, list) and len(rect) == 4
                                and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in rect))
        threshold = m['params']['threshold']
        assert threshold is None or isinstance(threshold, (int, float))


def test_defs_pilot_entries():
    """识别声明打样三谓词的静态提取（catalog 单源：defs 条目并入生成产物）"""
    by = _methods_by_name()
    skip = by['isSkip']
    assert skip['extraction'] == 'defs' and skip['kind'] == 'template'
    assert skip['returns'] == 'pos'
    assert skip['templates'] == ['base/SKIP', 'base/CANTSKIP']
    assert skip['params'] == {'rect': [0.877, 0.013, 0.992, 0.1], 'threshold': 0.02}
    formation = by['isNeedFormationServant']
    assert formation['kind'] == 'composite'
    assert formation['params']['rect'] == [0.055, 0.38, 0.465, 0.45]
    assert by['isChapterClearance']['kind'] == 'text'
    assert by['isChapterClearance']['params'] == {'rect': None, 'threshold': None}


def test_extraction_consistency():
    """extraction 与 kind 的约定：无原语→manual；partial→partial；其余→auto"""
    for m in gen.build_meta()['methods']:
        if m['extraction'] == 'auto':
            assert m['kind'] in {'template', 'ocr', 'text', 'composite'}, m['name']
        elif m['extraction'] == 'partial':
            assert m['kind'] == 'partial', m['name']


# ---------- impl=python 注记（detect.json，原 sidecar 已退役） ----------

DECL_PATH = ROOT / 'assets' / 'config' / 'detect.json'


def test_annotations_cover_retained_predicates():
    """目录注记随声明单源：Python 保留谓词的元数据以 impl=python 条目维护（sidecar 已删）"""
    assert not DESC_PATH.exists(), 'detect_desc.json 已退役，不得回潮'
    decl = json.loads(DECL_PATH.read_text(encoding='utf-8'))
    annotated = {n for n, e in decl['predicates'].items() if e.get('impl') == 'python'}
    assert {'getTurn', 'getCurrentAP', 'getServantCount'} <= annotated, '契约锚点注记缺失'
    assert all('recognition' not in decl['predicates'][n] for n in annotated), '注记条目不得定义行为'


def test_annotations_not_dangling():
    """注记名必须落在 regions AST 提取的方法集内（生成器同样拦悬空注记）"""
    decl = json.loads(DECL_PATH.read_text(encoding='utf-8'))
    annotated = {n for n, e in decl['predicates'].items() if e.get('impl') == 'python'}
    methods = {m['name'] for m in gen.build_meta()['methods']}
    assert annotated <= methods, f'悬空注记: {sorted(annotated - methods)}'


def test_annotations_not_duplicated_in_meta():
    """注记条目不产出 meta 条目（regions AST 已覆盖），methods 无重复"""
    meta = gen.build_meta()
    names = [m['name'] for m in meta['methods']]
    assert len(names) == len(set(names))
