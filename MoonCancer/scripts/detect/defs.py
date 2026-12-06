# coding: utf-8
"""识别声明解释器：assets/config/detect.json 的加载/校验/求值/挂载。

契约见 docs/detection-declaration-contract.md。三件事：
- 加载合并：基准 detect.json + 区域覆盖 detect.<REGION>.json 字段级合并
  （dict 递归、标量/数组整体替换），区域在运行时才可知——基准挂公共实现
  （ScreenKnowledgeMixin），覆盖挂区域子类（XDetectJP）同名优先；
- 校验：schema/roi 值域/模板名存在性/returns 一致性/引用解析/两源查重，
  失败 fail fast（启动即报，消息定位 predicates.<名>.<字段路径>）；
- 求值：recognition 树字典分发到既有原语（_compare/_find/_select/
  _findAllMatches/_ocr*），不复制识别逻辑；原子结果形态由条目 returns 唯一
  决定（bool/pos/pos_list × 模板数），无独立 mode 字段；And/Or 按书写顺序短路。
"""
import json
import os
from pathlib import Path

from common.logger import get_logger, logit

logger = get_logger('Detect')

DEFS_BASE = 'detect.json'
_RETURNS = ('bool', 'pos', 'pos_list', 'int', 'int_list', 'str', 'any')
_RESERVED = {'ColorMatch': '颜色识别（原语未实现）', 'FeatureMatch': '特征匹配（未实现）',
             'Not': '求反（调用方求反或留 Python）'}
_TMPL_SUBDIRS = ('', 'cn', 'jp')    # 模板静态检查目录；文件名小写 stem.png，属性名大写

_ATTACHED = set()   # 已挂载声明名：区域覆盖同名重挂合法；与 Python 残留方法同名即冲突
_BY_CLS = {}        # cls → 该类上已挂载的声明名集合（热重载摘除已删除谓词用）
_LOADED_MTIMES = None   # 声明文件 mtime 基线（None=尚未记录，热重载首调只记基线）


class DefsError(RuntimeError):
    """声明加载/校验失败（fail fast：进程启动中断）"""


def _config_dir():
    """assets/config：包相对（仓库根，与 common.image ASSETS_DIR 同源），回退运行目录相对"""
    pkg_rel = Path(__file__).resolve().parents[3] / 'assets' / 'config'
    if pkg_rel.is_dir():
        return pkg_rel
    return Path('../assets/config')


def _read_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except ValueError as e:
        raise DefsError(f'{Path(path).name}: JSON 解析失败 —— {e!r}') from e


def _merge(base, overlay):
    """字段级合并：dict 递归，标量/数组整体替换（MAA 同名任务语义）"""
    if isinstance(base, dict) and isinstance(overlay, dict):
        out = dict(base)
        for k, v in overlay.items():
            out[k] = _merge(base[k], v) if k in base else v
        return out
    return overlay


def load_defs(region=None):
    """基准（+区域覆盖合并）谓词表 → (合并表, 覆盖文件定义的名字集合)"""
    base = _read_json(_config_dir() / DEFS_BASE)
    if base is None:
        raise DefsError(f'识别声明基准文件缺失: {_config_dir() / DEFS_BASE}')
    if base.get('version') != 1:
        raise DefsError(f'{DEFS_BASE}: version={base.get("version")!r} 不受支持（本程序实现 version 1）')
    table = base.get('predicates')
    if not isinstance(table, dict):
        raise DefsError(f'{DEFS_BASE}: predicates 须为对象')
    overlay_names = set()
    if region:
        path = _config_dir() / f'detect.{region}.json'
        overlay = _read_json(path)
        if overlay is not None:
            if overlay.get('version') != 1:
                raise DefsError(f'{path.name}: version={overlay.get("version")!r} 不受支持')
            ot = overlay.get('predicates')
            if not isinstance(ot, dict):
                raise DefsError(f'{path.name}: predicates 须为对象')
            for name, entry in ot.items():
                table[name] = _merge(table[name], entry) if name in table else entry
            overlay_names = set(ot)
    return table, overlay_names


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _check_roi(where, node):
    roi = node.get('roi')
    if roi is None:
        return
    if not (isinstance(roi, list) and len(roi) == 4 and all(_is_num(v) for v in roi)):
        raise DefsError(f'{where}.roi —— 须为 4 数值数组 [x1,y1,x2,y2]')
    if any(v > 1 for v in roi):
        raise DefsError(f'{where}.roi —— {roi} 坐标 >1：本体系是归一化角对（0~1），不是像素 [x,y,w,h]')
    x1, y1, x2, y2 = roi
    if not (0 <= x1 <= x2 and 0 <= y1 <= y2):
        raise DefsError(f'{where}.roi —— 须满足 0≤x1≤x2、0≤y1≤y2: {roi}')


def _check_refresh(where, node):
    if 'refresh' in node and not isinstance(node['refresh'], bool):
        raise DefsError(f'{where}.refresh —— 须为布尔')


def _check_templates(where, names):
    """模板注册名存在性：assets/images 根/cn/jp 的 <小写名>.png（不 import cv2/IMG）"""
    img = _config_dir().parent / 'images'
    dirs = [img / s for s in _TMPL_SUBDIRS if (img / s).is_dir()] if img.is_dir() else None
    if dirs is None:    # 资源目录缺失（打包边缘态）：运行时由模板组 AttributeError 兜底
        return
    for name in names:
        if not isinstance(name, str) or not name:
            raise DefsError(f'{where}.template —— 模板名须为非空字符串（注册名，非文件路径）')
        if not any((d / f'{name.lower()}.png').exists() for d in dirs):
            raise DefsError(f'{where}.template —— 模板不存在: {name}（assets/images 根/cn/jp 均无）')


def _validate_tmpl(where, node, ret):
    tpl = node.get('template')
    if not isinstance(tpl, list) or not tpl or not all(isinstance(t, str) for t in tpl):
        raise DefsError(f'{where}.template —— 须为非空字符串数组（注册名）')
    _check_templates(where, tpl)
    if ret == 'pos_list' and len(tpl) > 1:
        raise DefsError(f'{where} —— returns=pos_list 仅支持单模板')
    thr = node.get('threshold', 0.05)
    if not (_is_num(thr) and 0 <= thr <= 1):
        raise DefsError(f'{where}.threshold —— 须为 0~1 数值（距离阈值，越低越严）')
    _check_refresh(where, node)
    _check_roi(where, node)


def _validate_ocr(where, node, ret):
    if not isinstance(node.get('single', False), bool):
        raise DefsError(f'{where}.single —— 须为布尔')
    match = node.get('match', 'contains')
    if match == 'exact':
        raise DefsError(f'{where}.match=exact —— 预留能力，当前仅 contains')
    if match != 'contains':
        raise DefsError(f'{where}.match —— 枚举外: {match!r}')
    expected = node.get('expected')
    if ret in ('int', 'int_list', 'str'):
        if expected is not None:
            raise DefsError(f'{where}.expected —— returns={ret} 数值/文本透传形态禁止 expected')
    elif not (isinstance(expected, list) and expected
              and all(isinstance(t, str) and t for t in expected)):
        raise DefsError(f'{where}.expected —— 须为非空字符串数组（词表）')
    if ret == 'int_list' and node.get('refresh') is False:
        raise DefsError(f'{where}.refresh=false —— int_list 读取（_ocrAllInt）无刷新参数，仅支持整帧新读')
    _check_refresh(where, node)
    _check_roi(where, node)


def _validate_node(where, node, ret='bool'):
    """recognition 节点校验；ret = 求值结果形态（组合子节点恒 bool）"""
    if not isinstance(node, dict):
        raise DefsError(f'{where} —— 识别节点须为对象')
    alg = node.get('algorithm')
    if alg in _RESERVED:
        raise DefsError(f'{where}.algorithm —— {alg} 为预留命名（{_RESERVED[alg]}）')
    if alg in ('And', 'Or'):
        key = 'all_of' if alg == 'And' else 'any_of'
        children = node.get(key)
        if not isinstance(children, list) or not children:
            raise DefsError(f'{where}.{key} —— 须为非空数组')
        for i, child in enumerate(children):
            if isinstance(child, str):
                continue    # 谓词名引用：存在性在挂载期解析（表内或目标类可调用）
            if isinstance(child, dict) and 'returns' in child:
                raise DefsError(f'{where}.{key}[{i}].returns —— 组合子节点不携带 returns（组合结果恒 bool）')
            _validate_node(f'{where}.{key}[{i}]', child)
        return
    if alg == 'TemplateMatch':
        _validate_tmpl(where, node, ret)
    elif alg == 'OCR':
        _validate_ocr(where, node, ret)
    else:
        raise DefsError(f'{where}.algorithm —— 未知: {alg!r}')


def validate_table(table):
    """整表结构校验（引用存在性与类属性查重需类上下文，attach 时做）"""
    for name, entry in table.items():
        where = f'predicates.{name}'
        if not name.isidentifier():
            raise DefsError(f'{where} —— 谓词名须为合法 Python 标识符')
        if not isinstance(entry, dict):
            raise DefsError(f'{where} —— 条目须为对象')
        if not isinstance(entry.get('desc') or '', str):
            raise DefsError(f'{where}.desc —— 须为字符串')
        tags = entry.get('tags', [])
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            raise DefsError(f'{where}.tags —— 须为字符串数组')
        ret = entry.get('returns', 'bool')
        if ret not in _RETURNS:
            raise DefsError(f'{where}.returns —— 词表外: {ret!r}（{"、".join(_RETURNS)}）')
        impl = entry.get('impl')
        if impl is not None and impl != 'python':
            raise DefsError(f'{where}.impl —— 枚举外: {impl!r}（仅 python：Python 保留谓词的目录注记）')
        recog = entry.get('recognition')
        if impl == 'python':
            if recog is not None:
                raise DefsError(f'{where} —— impl=python 注记条目不携带 recognition（描述既有 Python 方法，不定义行为）')
            continue
        if not isinstance(recog, dict):
            raise DefsError(f'{where}.recognition —— 缺失（必填识别树；仅 impl=python 注记条目可省）')
        alg = recog.get('algorithm')
        if ret in ('int', 'int_list', 'str') and alg != 'OCR':
            raise DefsError(f'{where} —— returns={ret} 仅支持单原子 OCR 节点')
        if ret in ('pos', 'pos_list') and alg != 'TemplateMatch':
            raise DefsError(f'{where} —— returns={ret} 须为 TemplateMatch 节点')
        _validate_node(where, recog, ret)


def _eval(node, inst, ret='bool'):
    """识别树求值：原子 op 直调原语（帧管理/阈值缺省沿用原语实现）；
    结果形态由 ret × 模板数唯一决定，组合按书写顺序短路"""
    alg = node.get('algorithm')
    if alg == 'And':
        return all(_eval_child(c, inst) for c in node['all_of'])
    if alg == 'Or':
        return any(_eval_child(c, inst) for c in node['any_of'])
    rect = tuple(node['roi']) if 'roi' in node else (0, 0, 1, 1)
    refresh = node.get('refresh', True)
    if alg == 'TemplateMatch':
        templates = [getattr(inst.tmpl, name) for name in node['template']]
        thr = node.get('threshold', 0.05)
        if ret == 'pos_list':
            return inst._findAllMatches(templates[0], rect, thr, refresh=refresh)
        if len(templates) == 1:
            if ret == 'pos':
                return inst._find(templates[0], rect, thr, refresh=refresh)
            return inst._compare(templates[0], rect, thr, refresh=refresh)
        selected = inst._select(tuple(templates), rect, thr, refresh=refresh)
        return selected if ret == 'pos' else bool(selected)
    if alg == 'OCR':
        if ret == 'int':
            return inst._ocrInt(rect, refresh=refresh)
        if ret == 'int_list':
            return inst._ocrAllInt(rect)    # 无刷新参数（整帧新读）
        text = (inst._ocrSingleText(rect, refresh=refresh) if node.get('single')
                else inst._ocrText(rect, refresh=refresh))
        if ret == 'str':
            return text
        if node.get('match') == 'exact':
            return text.strip() in node.get('expected', [])
        return any(t in text for t in node.get('expected', []))
    raise DefsError(f'识别节点求值不支持: {alg!r}')   # 校验拦不住的内部错误


def _eval_child(child, inst):
    if isinstance(child, str):
        return getattr(inst, child)()   # 谓词名引用：声明/Python 保留谓词统一走方法
    return _eval(child, inst)


def _build_method(name, entry):
    recog, ret = entry['recognition'], entry.get('returns', 'bool')

    def method(self):
        return _eval(recog, self, ret)
    method.__name__ = method.__qualname__ = name
    method.__doc__ = entry.get('desc') or f'声明谓词：{name}'
    return logit(logger)(method)    # 挂载晚于 log_meta 元类运行，手动对齐日志包装


def attach(cls, table, names):
    """挂载 names 到 cls；impl=python 条目只注记（须指向已存在的方法，不 setattr）；
    行为条目做两源查重（Python 残留方法同名冲突）+ 引用补查（Python 侧谓词）"""
    behavioral = []
    for name in names:
        if table[name].get('impl') == 'python':
            if not callable(getattr(cls, name, None)):
                raise DefsError(f'predicates.{name} —— impl=python 注记须指向已存在的 Python 方法')
            continue
        if name not in _ATTACHED and hasattr(cls, name):
            raise DefsError(f'predicates.{name} —— 与 {cls.__name__} 既有方法重名'
                            f'（迁移删方法漏一条或命名冲突）')
        behavioral.append(name)
    for name in behavioral:
        _walk_refs_py(table[name]['recognition'], name, table, cls)
    for name in behavioral:
        setattr(cls, name, _build_method(name, table[name]))
        _ATTACHED.add(name)
    _BY_CLS.setdefault(cls, set()).update(behavioral)
    logger.info(f'声明谓词挂载 {cls.__name__}: {len(behavioral)} 个')


def _walk_refs_py(node, owner, table, cls):
    for key in ('all_of', 'any_of'):
        for child in node.get(key) or []:
            if isinstance(child, str):
                if child not in table and not callable(getattr(cls, child, None)):
                    raise DefsError(f'predicates.{owner}.{key} —— 引用不存在: {child!r}')
            elif isinstance(child, dict) and child.get('algorithm') in ('And', 'Or'):
                _walk_refs_py(child, owner, table, cls)


def apply_defs(cls, region=None):
    """加载（+区域覆盖合并）→ 校验 → 挂载。加载失败 fail fast（启动即报）。

    region=None：基准全表挂公共实现；region 给定：仅挂覆盖文件定义的名字
    （覆盖缺失 = 无操作），同名方法经类继承解析天然优先于基准。"""
    table, overlay_names = load_defs(region)
    validate_table(table)
    if region and not overlay_names:
        logger.debug(f'{cls.__name__}: 无 detect.{region}.json 覆盖，跳过挂载')
        return table
    attach(cls, table, overlay_names if region else set(table))
    return table


def reload_defs(targets=None):
    """资源同步完成后无条件重读并挂载（启动时文件缺失的兜底路径）。"""
    global _LOADED_MTIMES
    targets = targets if targets is not None else _default_targets()
    for cls, region in targets:
        apply_defs(cls, region)
    _LOADED_MTIMES = _current_mtimes()


# ---------- 热重载（每轮任务启动经 TaskContext.reload_config 调用） ----------

def _current_mtimes():
    mtimes = {}
    cfg = _config_dir()
    for key, name in (('base', DEFS_BASE), ('JP', 'detect.JP.json')):
        try:
            mtimes[key] = os.path.getmtime(cfg / name)
        except OSError:
            mtimes[key] = None
    return mtimes


def _default_targets():
    from scripts.detect.detector import XDetectJP
    from scripts.detect.regions import ScreenKnowledgeMixin
    return ((ScreenKnowledgeMixin, None), (XDetectJP, 'JP'))


def _prune(cls, keep_names):
    """摘除该类上已从声明中删除的谓词（delattr；JP 摘除后回落继承基准）"""
    for name in _BY_CLS.get(cls, set()) - set(keep_names):
        try:
            delattr(cls, name)
        except AttributeError:
            pass
    if cls in _BY_CLS:
        _BY_CLS[cls] &= set(keep_names)


def reload_if_changed(targets=None):
    """识别声明热重载：任一声明文件 mtime 变化 → 重读重挂（自带 mtime 去重）。

    运行期语义与启动 fail fast 相反：重读/校验失败保留旧表 + 告警，不中断任务
    （文件再变更时自动重试）；全部目标预校验通过后才动手，删除的谓词 delattr
    摘除（JP 摘除后回落继承基准），覆盖文件删除视为清空覆盖。
    任务线程每次调用谓词都经 getattr 解析，重挂无锁风险。"""
    global _LOADED_MTIMES
    mtimes = _current_mtimes()
    if _LOADED_MTIMES is None:      # 启动挂载后的首次调用：仅记录基线
        _LOADED_MTIMES = mtimes
        return
    if mtimes == _LOADED_MTIMES:
        return
    try:
        targets = targets if targets is not None else _default_targets()
        plans = []
        for cls, region in targets:
            table, overlay = load_defs(region)
            validate_table(table)
            plans.append((cls, table, set(overlay) if region else set(table)))
        for cls, table, names in plans:     # 校验全部通过后才挂载/摘除
            if names:
                attach(cls, table, names)
            _prune(cls, names)
        _LOADED_MTIMES = mtimes
        logger.info('识别声明热重载完成')
    except Exception as e:
        logger.warning(f'识别声明热重载失败，保留旧表（文件再变更时重试）: {e!r}')
        _LOADED_MTIMES = mtimes
