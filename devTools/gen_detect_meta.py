# coding: utf-8
"""检测元数据生成器（AI 接入阶段 1）。

用 ast 静态解析 MoonCancer/scripts/detect/regions.py 的 ScreenKnowledgeMixin，
为每个公开方法提取检测元数据（name/line/kind/returns/params/templates/desc/extraction），
落盘 assets/config/detect_meta.json，供 MoonCancer/api/meta.py 加载器消费
（接口契约 §3.6 query_state / §3.7 detect_catalog 的 meta 字段来源）。

要点：
- 不 import MoonCancer 包（导入有 Qt/设备副作用），纯 ast 静态解析；
  唯一补充解析是 common/const.py 的顶层字面量（regions.py 导入的区域矩形
  常量，如 QUEST_TITLE_RECT），同样只做文本解析；
- 幂等可 diff：方法按 name 排序、键序固定、无时间戳（版本由 source_sha1
  表达），同一输入两次生成字节级一致；
- 阈值缺省值以 detector.py 实际签名为准（_compare/_find/_select/
  _findAllMatches=.05、_isListEnd=.1、_isListBegin=.05）。

用法:
    uv run python devTools/gen_detect_meta.py           # 生成并落盘
    uv run python devTools/gen_detect_meta.py --check   # 重新生成并与磁盘比对，不一致退出码 1
"""
import argparse
import ast
import hashlib
import json
from collections import Counter
from pathlib import Path

# 路径定位：从仓库根（本脚本上级的上级）出发，与 update_i18n.py 的 get_project_root 一致
ROOT = Path(__file__).resolve().parent.parent
REGIONS_PATH = ROOT / 'MoonCancer' / 'scripts' / 'detect' / 'regions.py'
CONST_PATH = ROOT / 'MoonCancer' / 'common' / 'const.py'
OUTPUT_PATH = ROOT / 'assets' / 'config' / 'detect_meta.json'
SOURCE_REF = 'MoonCancer/scripts/detect/regions.py'

# 检测原语清单（签名以 detector.py 为准）：
# kind: 原语类别；rect_idx/rect_kw: rect 实参的位置下标与关键字名
#（_isListEnd/_isListBegin 的形参名为 pos）；thr_idx/thr_default:
# threshold 位置下标与缺省值（OCR 系原语无 threshold 参数）
PRIMITIVES = {
    '_compare':        {'kind': 'template', 'rect_idx': 1, 'rect_kw': 'rect', 'thr_idx': 2, 'thr_default': 0.05},
    '_find':           {'kind': 'template', 'rect_idx': 1, 'rect_kw': 'rect', 'thr_idx': 2, 'thr_default': 0.05},
    '_select':         {'kind': 'template', 'rect_idx': 1, 'rect_kw': 'rect', 'thr_idx': 2, 'thr_default': 0.05},
    '_findAllMatches': {'kind': 'template', 'rect_idx': 1, 'rect_kw': 'rect', 'thr_idx': 2, 'thr_default': 0.05},
    '_isListEnd':      {'kind': 'template', 'rect_idx': 0, 'rect_kw': 'pos',  'thr_idx': 1, 'thr_default': 0.1},
    '_isListBegin':    {'kind': 'template', 'rect_idx': 0, 'rect_kw': 'pos',  'thr_idx': 1, 'thr_default': 0.05},
    '_ocrInt':         {'kind': 'ocr',      'rect_idx': 0, 'rect_kw': 'rect', 'thr_idx': None, 'thr_default': None},
    '_ocrAllInt':      {'kind': 'ocr',      'rect_idx': 0, 'rect_kw': 'rect', 'thr_idx': None, 'thr_default': None},
    '_ocrText':        {'kind': 'text',     'rect_idx': 0, 'rect_kw': 'rect', 'thr_idx': None, 'thr_default': None},
    '_ocrSingleText':  {'kind': 'text',     'rect_idx': 0, 'rect_kw': 'rect', 'thr_idx': None, 'thr_default': None},
    '_ocrCoordinate':  {'kind': 'text',     'rect_idx': 0, 'rect_kw': 'rect', 'thr_idx': None, 'thr_default': None},
    # 注：returns 语义以 detector.py 实现为准——_findTexts 返回 any(包含判定) 即 bool
    # （与接口契约附录 D 的 returns 列一致）
    '_findTexts':      {'kind': 'text',     'rect_idx': 1, 'rect_kw': 'rect', 'thr_idx': None, 'thr_default': None},
}

# 原语 → returns 词表（partial 方法统一 any）
RETURNS = {
    '_compare': 'bool',
    '_find': 'pos',
    '_select': 'any',            # bool 或 pos
    '_findAllMatches': 'pos_list',
    '_isListEnd': 'bool',
    '_isListBegin': 'bool',
    '_ocrInt': 'int',
    '_ocrAllInt': 'int_list',
    '_ocrText': 'str',
    '_ocrSingleText': 'str',
    '_ocrCoordinate': 'any',
    '_findTexts': 'bool',
}

TEMPLATE_GROUPS = {'tmpl': 'base', 'reisou': 'reisou', 'grandduel': 'grandduel'}

# 识别声明（detect.json，契约 docs/detection-declaration-contract.md）：简单/组合识别的单一维护源。
# 条目并入 detect_meta.json 输出（source 指声明文件、无 line），catalog 单源由此保证。
DEFS_PATH = ROOT / 'assets' / 'config' / 'detect.json'
DEFS_SOURCE_REF = 'assets/config/detect.json'


def _read_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def _merge(base, overlay):
    """字段级合并：dict 递归、标量/数组整体替换（区域覆盖语义，MAA 同名任务同款）"""
    if isinstance(base, dict) and isinstance(overlay, dict):
        out = dict(base)
        for k, v in overlay.items():
            out[k] = _merge(base[k], v) if k in base else v
        return out
    return overlay


def load_defs():
    """识别声明（基准 + detect.*.json 区域覆盖合并）；基准缺失返回 None（退回纯 regions 模式）"""
    base = _read_json(DEFS_PATH)
    if base is None:
        return None
    if base.get('version') != 1:
        raise SystemExit(f'{DEFS_PATH.name}: version={base.get("version")!r} 不受支持（实现 version 1）')
    table = base.get('predicates')
    if not isinstance(table, dict):
        raise SystemExit(f'{DEFS_PATH.name}: predicates 须为对象')
    for p in sorted(DEFS_PATH.parent.glob('detect.*.json')):
        overlay = _read_json(p)
        if overlay is None:
            continue
        if overlay.get('version') != 1 or not isinstance(overlay.get('predicates'), dict):
            raise SystemExit(f'{p.name}: version 须为 1 且 predicates 须为对象')
        for name, entry in overlay['predicates'].items():
            table[name] = _merge(table[name], entry) if name in table else entry
    return table


def _first_atomic(node):
    """DFS（数组书写顺序）首个原子节点，供 params 提取"""
    if node.get('algorithm') in ('And', 'Or'):
        for child in node.get('all_of') or node.get('any_of') or []:
            if isinstance(child, dict):
                found = _first_atomic(child)
                if found is not None:
                    return found
        return None
    return node


def _collect_template_names(node, out):
    if node.get('algorithm') in ('And', 'Or'):
        for child in node.get('all_of') or node.get('any_of') or []:
            if isinstance(child, dict):
                _collect_template_names(child, out)
        return
    for t in node.get('template') or []:
        ref = f'base/{t}'    # 模板注册名归 base 组（运行时经区域组回退解析）
        if ref not in out:
            out.append(ref)


def defs_entry_meta(name, entry):
    """声明条目 → meta 条目（键序固定；无 line，source 指声明文件）"""
    recog = entry.get('recognition')
    if not isinstance(recog, dict) or not isinstance(recog.get('algorithm'), str):
        raise SystemExit(f'{DEFS_PATH.name}: predicates.{name}.recognition 缺失或无 algorithm')
    alg = recog['algorithm']
    returns = entry.get('returns', 'bool')
    kind = ('composite' if alg in ('And', 'Or')
            else 'ocr' if alg == 'OCR' and returns in ('int', 'int_list')
            else 'template' if alg == 'TemplateMatch' else 'text')
    atomic = _first_atomic(recog) or {}
    templates = []
    _collect_template_names(recog, templates)
    return {
        'name': name,
        'source': DEFS_SOURCE_REF,
        'kind': kind,
        'returns': returns,
        'params': {'rect': atomic.get('roi'),
                   'threshold': atomic.get('threshold', 0.05 if alg == 'TemplateMatch' else None)},
        'templates': templates,
        'desc': (entry.get('desc') or '').strip(),
        'extraction': 'defs',
    }


def _is_number(node):
    """数值字面量（排除 bool——bool 是 int 子类）"""
    return isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool)


def _rect_from_tuple(node):
    """字面量四元组 → [x1, y1, x2, y2]（保持源码字面量的 int/float 形态）"""
    if isinstance(node, ast.Tuple) and len(node.elts) == 4 and all(_is_number(e) for e in node.elts):
        return [e.value for e in node.elts]
    return None


def _primitive_call_name(node):
    """self._xxx(...) 形式的检测原语调用 → 原语名；否则 None"""
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name) and node.func.value.id == 'self'
            and node.func.attr in PRIMITIVES):
        return node.func.attr
    return None


def _collect_primitive_calls(fn_node):
    """按源码顺序收集方法体内的检测原语调用。

    返回 [(原语名, Call节点, in_loop, in_nested_func)]；
    - in_loop：调用位于 for/while 语句体内（推导式/生成器不算，不影响矩形字面量提取）；
    - in_nested_func：调用位于嵌套函数或 lambda 内。
    两者都意味着该调用依赖运行期上下文，无法完整静态提取。
    """
    calls = []

    def visit(node, in_loop, in_nested):
        for child in ast.iter_child_nodes(node):
            child_loop = in_loop or isinstance(child, (ast.For, ast.AsyncFor, ast.While))
            child_nested = in_nested or isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
            name = _primitive_call_name(child)
            if name:
                calls.append((name, child, child_loop, child_nested))
            visit(child, child_loop, child_nested)

    visit(fn_node, False, False)
    calls.sort(key=lambda item: (item[1].lineno, item[1].col_offset))
    return calls


def _local_rect_vars(fn_node):
    """收集方法体内 `name = (x1, y1, x2, y2)` 字面量赋值，供 rect 实参为局部变量时解析
    （如 isUseTeapot 的 rect = (0.66, 0.895, 0.72, 0.98)）"""
    rects = {}
    for node in ast.walk(fn_node):
        target = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target = node.target
        if isinstance(target, ast.Name):
            rect = _rect_from_tuple(node.value)
            if rect and target.id not in rects:
                rects[target.id] = rect
    return rects


def _load_const_rects():
    """解析 common/const.py 顶层的四元组字面量赋值（如 QUEST_TITLE_RECT），
    用于解析 regions.py 导入的区域矩形常量。仅文本解析，不导入模块。"""
    rects = {}
    if not CONST_PATH.exists():
        return rects
    tree = ast.parse(CONST_PATH.read_text(encoding='utf-8'))
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            rects[node.targets[0].id] = _rect_from_tuple(node.value)
    return {k: v for k, v in rects.items() if v is not None}


def _imported_const_names(tree):
    """regions.py 从 common.const 导入的常量名集合"""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == 'common.const':
            names.update(alias.name for alias in node.names)
    return names


def _resolve_rect(node, local_rects, const_rects):
    """解析 rect 实参 → (矩形列表或 None, 是否可静态解析)。
    可静态解析 = 字面量四元组 / 已赋值的局部变量名 / common.const 导入常量名"""
    if isinstance(node, ast.Tuple):
        rect = _rect_from_tuple(node)
        return (rect, True) if rect is not None else (None, False)
    if isinstance(node, ast.Name):
        if node.id in local_rects:
            return local_rects[node.id], True
        if node.id in const_rects:
            return const_rects[node.id], True
    return None, False


def _rect_arg_node(call_node, spec):
    """取 rect 实参节点：优先位置参数，其次关键字"""
    if len(call_node.args) > spec['rect_idx']:
        return call_node.args[spec['rect_idx']]
    for kw in call_node.keywords:
        if kw.arg == spec['rect_kw']:
            return kw.value
    return None


def _resolve_threshold(call_node, spec):
    """threshold 实参 → 数值：字面量直取；未传按原语签名缺省值；动态表达式不猜测（None）"""
    if spec['thr_idx'] is None:
        return None
    node = None
    for kw in call_node.keywords:
        if kw.arg == 'threshold':
            node = kw.value
            break
    if node is None and len(call_node.args) > spec['thr_idx']:
        node = call_node.args[spec['thr_idx']]
    if node is None:
        return spec['thr_default']
    if _is_number(node):
        return node.value
    return None


def _self_tmpl_attr(node):
    """self.tmpl / self.reisou / self.grandduel 属性（Name.self 上一级）→ 组名；否则 None"""
    if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
            and node.value.id == 'self' and node.attr in TEMPLATE_GROUPS):
        return TEMPLATE_GROUPS[node.attr]
    return None


def _joined_str_pattern(node):
    """f-string → 静态模式串（动态部分用 {变量名} 占位），如 f'ORDEALCALL{n}' → 'ORDEALCALL{n}'"""
    parts = []
    for value in node.values:
        if isinstance(value, ast.Constant):
            parts.append(str(value.value))
        elif isinstance(value, ast.FormattedValue):
            parts.append('{' + ast.unparse(value.value) + '}')
        else:
            return None
    return ''.join(parts)


def _template_ref(node):
    """单个模板引用节点 → '{组}/{名}'；无法识别返回 None"""
    if isinstance(node, ast.Attribute):
        group = _self_tmpl_attr(node.value)
        if group:
            # self.tmpl.X → base/X（X 为大写 stem，见 common/image.py _TemplateGroup）
            return f"{group}/{node.attr}"
    if isinstance(node, ast.Subscript):
        group = _self_tmpl_attr(node.value)
        if group:
            key = node.slice
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                # self.reisou['teatime'] → reisou/teatime（中文名模板字典，见 _load_named）
                return f"{group}/{key.value}"
            if isinstance(key, ast.Name):
                # 键为变量/参数 → {变量名} 占位，如 self.grandduel[ctype] → grandduel/{ctype}
                return f"{group}/{{{key.id}}}"
            if isinstance(key, ast.JoinedStr):
                pattern = _joined_str_pattern(key)
                if pattern:
                    return f"{group}/{{{pattern}}}"
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'getattr' and len(node.args) >= 2:
        # getattr(self.tmpl, f'ORDEALCALL{n}') → base/ORDEALCALL{n}
        if _self_tmpl_attr(node.args[0]):
            arg = node.args[1]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                return f"base/{arg.value}"
            if isinstance(arg, ast.JoinedStr):
                pattern = _joined_str_pattern(arg)
                if pattern:
                    return f"base/{pattern}"
    return None


def _collect_templates(call_node):
    """从原语调用实参（含嵌套表达式，如 _select 的模板元组、
    findFriend 的 list(self.reisou[e] for e in etype)）收集模板引用，按出现顺序去重"""
    refs = []
    args = list(call_node.args) + [kw.value for kw in call_node.keywords]
    for arg in args:
        for node in ast.walk(arg):
            ref = _template_ref(node)
            if ref and ref not in refs:
                refs.append(ref)
    return refs


def _method_meta(fn_node, const_rects):
    """单个方法 → 元数据条目（字段顺序即输出键序）"""
    calls = _collect_primitive_calls(fn_node)
    local_rects = _local_rect_vars(fn_node)

    # —— 参数/模板提取（partial 方法也尽量提：参数取首个原语，模板收全部原语）——
    rect = None
    threshold = None
    dynamic_rect = False
    templates = []
    if calls:
        first_name, first_call, _, _ = calls[0]
        spec = PRIMITIVES[first_name]
        rect_node = _rect_arg_node(first_call, spec)
        if rect_node is not None:
            rect, literal = _resolve_rect(rect_node, local_rects, const_rects)
            dynamic_rect = not literal
        threshold = _resolve_threshold(first_call, spec)
        for _, call, _, _ in calls:
            for ref in _collect_templates(call):
                if ref not in templates:
                    templates.append(ref)

    # —— kind 判定（按方法体首个检测原语调用）——
    if not calls:
        # 无检测原语（工具函数/状态方法，如 setupFriend/getLvAndName）：无法按原语归类
        kind = 'partial'
    elif any(in_loop or in_nested for _, _, in_loop, in_nested in calls) or dynamic_rect:
        # 循环/嵌套函数内调用或矩形为运行期表达式 → 无法完整静态提取（如 findFriend/getCurrentEnemyInfo）
        kind = 'partial'
    elif len(calls) == 1:
        kind = PRIMITIVES[calls[0][0]]['kind']
    else:
        kind = 'composite'  # 多个检测原语组合（如 isBattleFormation）

    returns = 'any' if kind == 'partial' else RETURNS[calls[0][0]]
    extraction = 'manual' if not calls else ('partial' if kind == 'partial' else 'auto')

    return {
        'name': fn_node.name,
        'line': fn_node.lineno,  # 定义行号（附录 E 的行号锚点约定）
        'kind': kind,
        'returns': returns,
        'params': {'rect': rect, 'threshold': threshold},
        'templates': templates,
        'desc': (ast.get_docstring(fn_node) or '').strip(),
        'extraction': extraction,
    }


def build_meta():
    """解析 regions.py → detect_meta dict（幂等：方法按 name 排序、无时间戳）"""
    source = REGIONS_PATH.read_text(encoding='utf-8')
    tree = ast.parse(source)

    mixin = None
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == 'ScreenKnowledgeMixin':
            mixin = node
            break
    if mixin is None:
        raise SystemExit(f'未在 {REGIONS_PATH} 中找到 ScreenKnowledgeMixin')

    # common.const 常量字面量 ∩ regions.py 实际导入的名字 → 可解析的区域矩形
    const_rects = _load_const_rects()
    imported = _imported_const_names(tree)
    resolvable = {name: rect for name, rect in const_rects.items() if name in imported}

    # 仅取公开方法（私有 _ 开头跳过，如 _parseAPText）
    methods = [
        _method_meta(node, resolvable)
        for node in mixin.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith('_')
    ]
    methods.sort(key=lambda m: m['name'])

    # 识别声明条目并入（catalog 单源）；impl=python 注记条目不产出 meta（regions
    # AST 已覆盖其元数据来源），但必须指向真实存在的 regions 方法（防悬空注记）
    defs = load_defs()
    if defs is not None:
        annotated = {n for n, e in defs.items() if e.get('impl') == 'python'}
        dangling = sorted(annotated - {m['name'] for m in methods})
        if dangling:
            raise SystemExit(f'impl=python 注记无对应 regions 方法: {dangling}')
        clash = sorted((set(defs) - annotated) & {m['name'] for m in methods})
        if clash:
            raise SystemExit(f'识别声明与 regions.py 方法重名: {clash}')
        methods = sorted(methods + [defs_entry_meta(n, e) for n, e in defs.items()
                                    if n not in annotated],
                         key=lambda m: m['name'])
    return {
        'source': SOURCE_REF,
        'source_sha1': hashlib.sha1(REGIONS_PATH.read_bytes()).hexdigest()[:12],
        'methods': methods,
    }


def serialize(meta):
    """稳定序列化：键序固定、UTF-8、LF 换行与结尾——同输入字节级一致"""
    return json.dumps(meta, ensure_ascii=False, indent=2) + '\n'


def main():
    parser = argparse.ArgumentParser(description='生成 assets/config/detect_meta.json（AI 接入阶段 1 检测元数据）')
    parser.add_argument('--check', action='store_true',
                        help='重新生成并与磁盘文件比对，不一致退出码 1（供将来 CI 防漂移，本期不接 CI）')
    args = parser.parse_args()

    meta = build_meta()
    text = serialize(meta)

    if args.check:
        if not OUTPUT_PATH.exists():
            print(f'[check] FAIL: {OUTPUT_PATH} 不存在（先运行一次生成器落盘）')
            return 1
        if OUTPUT_PATH.read_text(encoding='utf-8') == text:
            print(f'[check] OK: {OUTPUT_PATH} 与重新生成结果一致（source_sha1={meta["source_sha1"]}）')
            return 0
        print(f'[check] FAIL: {OUTPUT_PATH} 与重新生成结果不一致（{SOURCE_REF} 变更后未重新生成）')
        return 1

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(text, encoding='utf-8', newline='\n')
    kinds = Counter(m['kind'] for m in meta['methods'])
    print(f'已生成 {OUTPUT_PATH}')
    print(f'  方法数: {len(meta["methods"])}（source_sha1={meta["source_sha1"]}）')
    print('  kind 分布: ' + ', '.join(f'{name}={count}' for name, count in sorted(kinds.items())))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
