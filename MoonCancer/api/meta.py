# coding: utf-8
"""检测目录加载器：谓词元数据的合并与契约 §3.7 结构输出。

数据两层来源（设计文档 §5.4）：
- 参数层（自动）：assets/config/detect_meta.json——devTools 生成器扫描 regions.py
  （AST）与识别声明 detect.json（defs 条目）产出，幂等可 diff。schema：
  {"source": "regions.py", "source_sha1": "...",
   "methods": [{"name","line","kind"(template|ocr|text|composite|partial),
                "returns"(bool|pos|pos_list|int|int_list|str|any),
                "params":{"rect":[..],"threshold":..},
                "templates":["base/MENU"],"desc":"","extraction":"auto|defs"}]}
  （defs 条目无 line，source 指声明文件）
- 描述层（手写）：detect.json 的 impl=python 注记条目——Python 保留谓词的
  desc/tags/returns 目录元数据（原 detect_desc.json sidecar 已退役）。

输出契约 §3.7 结构：catalog_version = __semver__+谓词数，states 仅含
白名单（whitelist.QUERYABLE + ARCHIVE_SIDE_EFFECT）内的方法。
模板引用 "base/X" 运行时按当前配置区域解析实际组（IMG_CN/IMG_JP 有该名
则 cn/jp:X，否则保持 base/X）。

文件缺失/损坏时安全降级：返回空目录并 logger.warning，不抛——开放层
不因可选元数据缺失而不可用（devTools 生成器未运行属正常状态）。
"""
import json
import logging
import os
from pathlib import Path

from common.const import __semver__

from .whitelist import ARCHIVE_SIDE_EFFECT, QUERYABLE

logger = logging.getLogger('MC.api.meta')

# 模板组引用（契约 §3.8 组定义，source: common/image.py）
TEMPLATE_GROUPS = ('base', 'cn', 'jp', 'reisou', 'grandduel')


def _meta_dir() -> Path:
    """assets/config 目录：优先包相对（仓库根/assets/config，与 common/image.py
    的 ASSETS_DIR 同源），回退 cwd 相对 '../assets/config'（应用运行约定）"""
    pkg_rel = Path(__file__).resolve().parents[2] / 'assets' / 'config'
    if pkg_rel.is_dir():
        return pkg_rel
    return Path('../assets/config')


# mtime 缓存：agent 高频 query_state(meta=true)/detect_catalog 不重复读盘
_cache = {}


def _load_json(path: Path):
    """按 mtime 缓存读 JSON；缺失/损坏返回 None（由调用方降级）"""
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    cached = _cache.get(str(path))
    if cached is not None and cached[0] == mtime:
        return cached[1]
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        logger.warning(f'检测元数据加载失败（降级为空）: {path} -> {e!r}')
        return None
    _cache[str(path)] = (mtime, data)
    return data


def load_meta() -> dict:
    """detect_meta.json 全文；缺失/损坏 → {'methods': []}（安全降级）"""
    data = _load_json(_meta_dir() / 'detect_meta.json')
    if not isinstance(data, dict) or not isinstance(data.get('methods'), list):
        if data is not None:
            logger.warning('detect_meta.json schema 不符（缺 methods 数组），按空目录降级')
        return {'methods': []}
    return data


def load_annotations() -> dict:
    """detect.json 的 impl=python 注记条目扁平表 {name: {...}}；缺失 → {}

    Python 保留谓词的目录元数据（desc/tags/returns）随识别声明单源
    （原 detect_desc.json sidecar 已退役）。"""
    data = _load_json(_meta_dir() / 'detect.json')
    if not isinstance(data, dict) or not isinstance(data.get('predicates'), dict):
        return {}
    return {k: v for k, v in data['predicates'].items()
            if isinstance(v, dict) and v.get('impl') == 'python'}


def _img():
    """模板组访问点（测试可注入替身）；延迟导入避免 common.image（cv2/qfluentwidgets）拖重 api 导入"""
    from common.image import IMG
    return IMG


def _group_names(group) -> set:
    """_TemplateGroup 本组已加载的模板名（不含 fallback 回退来的基础模板）"""
    return set(getattr(group, '_names', ()))


def resolve_templates(refs, region=None) -> list:
    """模板引用按区域解析："base/X" → 当前区域子组有该模板则 "cn:X"/"jp:X"。

    其余组引用（reisou/grandduel 等）原样保留；IMG 不可用（资源未下载等）
    时原样返回，不抛。"""
    refs = [str(r) for r in (refs or [])]
    if not refs or region not in ('CN', 'JP'):
        return refs
    try:
        img = _img()
        sub = img.IMG_CN.value if region == 'CN' else img.IMG_JP.value
        names = _group_names(sub)
    except Exception as e:  # 资源缺失/依赖未就绪：引用原样返回
        logger.debug(f'模板组解析跳过（{e!r}）')
        return refs
    out = []
    for ref in refs:
        group, _, name = ref.partition('/')
        if group == 'base' and name in names:
            ref = f'{"cn" if region == "CN" else "jp"}/{name}'
        out.append(ref)
    return out


def _entry_source(m: dict) -> str:
    """条目来源文件名：条目级 source（识别声明条目）优先，回退顶层 source（regions.py）"""
    return os.path.basename(m.get('source') or load_meta().get('source') or 'regions.py')


def method_meta(name: str, region=None) -> dict | None:
    """单谓词 meta（契约 §3.6 内联结构）；目录中无该方法 → None。

    impl=python 注记条目（detect.json）按 name 覆盖 desc/tags/returns；
    side_effect 默认 none，archive 集合内的方法标 archive（命中写现场截图）。"""
    m = next((x for x in load_meta().get('methods', []) if x.get('name') == name), None)
    if m is None:
        return None
    ov = load_annotations().get(name, {})
    params = m.get('params') if isinstance(m.get('params'), dict) else {}
    # archive 归类以契约附录 D（whitelist.ARCHIVE_SIDE_EFFECT）为准：
    # sidecar 生成器可能把这两个方法填成默认 'none'（实测 gen 产物如此），不得覆盖
    if name in ARCHIVE_SIDE_EFFECT:
        side_effect = 'archive'
    else:
        side_effect = ov.get('side_effect') or 'none'
    meta = {
        'desc': ov.get('desc') or m.get('desc') or '',
        'type': m.get('kind') or 'composite',
        'rect': params.get('rect'),
        'threshold': params.get('threshold'),
        'templates': resolve_templates(m.get('templates'), region),
        'returns': ov.get('returns') or m.get('returns'),
        'side_effect': side_effect,
        'regions': ov.get('regions') or ['CN', 'JP'],
        # 代码位置：regions.py:148 形态（契约 §3.6 示例；basename 归一）；
        # 识别声明条目（extraction=defs）无 line → 只出文件名
        'source': f'{_entry_source(m)}:{m["line"]}' if m.get('line') is not None else _entry_source(m),
        'extraction': m.get('extraction') or 'auto',
    }
    if 'tags' in ov:
        meta['tags'] = ov['tags']
    # 省略缺省 None 的可选键（rect/threshold/templates/returns）
    return {k: v for k, v in meta.items() if v is not None or k in ('desc', 'side_effect', 'regions', 'extraction')}


def load_catalog() -> dict:
    """契约 §3.7 检测目录：白名单过滤 + 资产指纹。

    catalog_version = __semver__+方法数（契约：模板变更时另加 Templates<hash>，
    阶段 2 接模板指纹后补）；文件缺失降级为空目录（+0）。"""
    methods = [m for m in load_meta().get('methods', [])
               if m.get('name') in QUERYABLE or m.get('name') in ARCHIVE_SIDE_EFFECT]
    return {
        'catalog_version': f'{__semver__}+{len(methods)}',
        'regions': ['CN', 'JP'],
        'states': [{'name': m['name'], 'meta': method_meta(m['name'])} for m in methods],
        'templates_index_ref': '/v1/templates',
    }
