# coding:utf-8
"""FGO 剧本 txt 解析器。

将 Atlas Academy 提供的游戏剧本纯文本（static.atlasacademy.io/{region}/Script/...）
解析为页序列 / 字符流 / 出场角色表，供对齐器与语音引擎使用（设计文档 §16.4）。

对齐按「字符流」而非「页」：文本框 [k] 翻页时清空还是滚动累积未经实测确认，
页只作为字符流上的区间标注，对两种显示行为都稳健（§16.5）。
"""
import bisect
import os
import re
import threading
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

SPEAKER_MARK = '＠'      # 说话人行前缀（全角）
NARRATOR = '旁白'        # 无名说话人映射
MASTER = '御主'          # 选项页说话人（与现有 detectOption 行为一致）
MASTER_TOKEN = '\ue000'  # 正文 [%1]（玩家名）占位哨兵：Page.text 保留，对齐流剔除
_SPEAKER_PREFIX_RE = re.compile(r'^[A-Za-zⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ0-9]{1,4}\s*[：:]\s*')   # 说话人显示前缀（A：/I：/E： 等，与 roles._PREFIX_RE 一致）
_FULLWIDTH_ALNUM = str.maketrans({
    chr(c): chr(c - 0xFEE0)
    for c in (*range(0xFF21, 0xFF3B), *range(0xFF41, 0xFF5B), *range(0xFF10, 0xFF1A))
})
MANIFEST_VERSION = 8     # 清单格式版本（v8：说话人 [%1] 占位归并为御主，需重解析旧清单）

OPTION_PREFIX_RE = re.compile(r'^[?？]\s*\d+\s*[：:]')   # 选项编号前缀（读白剥离共用）
_OPTION_RE = OPTION_PREFIX_RE
_OPTION_END = '？！'
_LABEL_RE = re.compile(r'^\[label\s+([^\]]+)\]')          # 显式分派：标签体起点
_BRANCH_RE = re.compile(r'^\[branch\s+([^\]]+)\]')        # 显式分派：分支结束/条件跳转
_TAG_RE = re.compile(r'\[[^\[\]]*\]')
_BASE_TAG_RE = re.compile(r'\[[#&]([^\[\]:]*)(?::([^\[\]]*))?\]')   # 注音/性别变体：按性别取段
_PAGE_MARK = '[k]'
_LINE_BREAK = '[r]'
# 语义已确认、直接忽略的标记；不在表内的由收集器记录供 debug（§16.4）
_KNOWN_IGNORE = {
    'tVoice', 'se', 'bgm', 'scene', 'charaFace', 'charaChange', 'charaSet',
    'imageSet', 'image', 'fadein', 'fadeout', 'wt', 'wait',
}
_CHARASET_RE = re.compile(r'\[charaSet\s+([^\]]+)\]')


def to_halfwidth_alnum(text: Optional[str]) -> str:
    """全角字母/数字 → 半角（仅 U+FF21–FF3A / FF41–FF5A / FF10–FF19）；
    全角标点、假名、空白一律不动"""
    return (text or '').translate(_FULLWIDTH_ALNUM)


def normalize(text: Optional[str]) -> str:
    """一档归一化：全角字母/数字转半角，去全部空白（含全角空格）与玩家名哨兵；对齐与缓存 key 统一使用"""
    return re.sub(r'\s+', '', to_halfwidth_alnum((text or '').replace(MASTER_TOKEN, '')))


def render_master(text: Optional[str], name: Optional[str] = None) -> str:
    """朗读/日志用：把玩家名哨兵替换为配置名（默认「御主」）；对齐路径不受影响"""
    return (text or '').replace(MASTER_TOKEN, name or MASTER)


def option_spoken(text: Optional[str]) -> str:
    """选项读白文本：剥离编号前缀（预合成与播放必须使用同一文本，§16.6）"""
    return OPTION_PREFIX_RE.sub('', text or '').strip() or (text or '')


_PUNCT_RE = re.compile(r'[\W_]+', re.UNICODE)


def strip_punct(text: Optional[str]) -> str:
    r"""二档归一化：全角字母/数字转半角后去全部标点/符号（\W 含空白与全角标点）"""
    return _PUNCT_RE.sub('', to_halfwidth_alnum((text or '').replace(MASTER_TOKEN, '')))


def _atomic_write(path: str, data: bytes) -> None:
    """原子写入（线程独立临时文件 + os.replace）；多开共享缓存目录时防撕裂"""
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    tmp = f'{path}.{threading.get_ident()}.tmp'   # 线程独立 tmp：并发写同一文件不互踩
    with open(tmp, 'wb') as f:
        f.write(data)
    os.replace(tmp, path)


def atomic_write_text(path: str, content: str) -> None:
    """原子写入文本文件（UTF-8）"""
    _atomic_write(path, content.encode('utf-8'))


def atomic_write_bytes(path: str, data: bytes) -> None:
    """原子写入二进制文件（mp3 等缓存）"""
    _atomic_write(path, data)


class _TagCollector:
    """未知标记收集器：去重保序的标记名 + 首个原始标记串（§16.4 排查用）"""

    def __init__(self, gender: str = '男'):
        self.gender = gender
        self.tags: List[str] = []
        self.raw: Dict[str, str] = {}

    def _pick(self, m: 're.Match') -> str:
        """[#基准:标注] 恒取基准；[&基准:变体] 按性别取段（默认男=第一段，女=第二段）"""
        if m.group(0)[1] == '&' and self.gender == '女' and m.group(2):
            return m.group(2)
        return m.group(1)

    def strip(self, text: str) -> str:
        """剥离 [tag]；[%1] 先替换为玩家名哨兵保留；[#基准:标注]/[#基准]/[&基准:变体] 按性别取段"""
        text = text.replace('[%1]', MASTER_TOKEN)
        text = _BASE_TAG_RE.sub(self._pick, text)
        def rep(m):
            name = m.group(0)[1:].split(' ')[0].rstrip(']')
            if name not in _KNOWN_IGNORE:
                if name not in self.tags:
                    self.tags.append(name)
                self.raw.setdefault(name, m.group(0))
            return ''
        return _TAG_RE.sub(rep, text)


@dataclass
class Page:
    """一屏对话（对齐与预合成的最小单元）"""
    index: int          # 页序号
    speaker: str        # 权威说话人名；无名映射为「旁白」，选项页为「御主」
    text: str           # 本页正文（[r]→换行，标记剥离；[%1]→MASTER_TOKEN、[#/&基准:标注]→基准 保留给朗读层）
    is_option: bool = False
    block: int = -1     # 所属选项块 id（-1：不属于任何块；分支正文页也带 block）
    bi: int = -1        # 块内选项序号（0 起，仅选项页）
    next: int = -1      # 该选项分支正文起始页（-1：无正文，直接跳 after）


@dataclass
class OptionBlock:
    """选项块（清单 v7）：opts[j] 为第 j 个选项页序号，bodies[j] 为其分支正文页 [起, 止)
    （空列表表示该分支无正文，读毕直接汇合 after）"""
    id: int
    opts: List[int] = field(default_factory=list)
    after: int = -1
    bodies: List[List[int]] = field(default_factory=list)

    def to_json(self) -> dict:
        """清单序列化（键名即清单格式，变更需抬 MANIFEST_VERSION）"""
        return {'id': self.id, 'opts': list(self.opts), 'after': self.after,
                'bodies': [list(b) for b in self.bodies]}

    @staticmethod
    def from_json(d: dict) -> 'OptionBlock':
        return OptionBlock(int(d.get('id', -1)),
                           [int(x) for x in d.get('opts', [])],
                           int(d.get('after', -1)),
                           [list(b) for b in d.get('bodies', [])])


@dataclass
class OptionBlockView(OptionBlock):
    """current_block 的富视图：附加分支跳转所需上下文（随块流经 TTS → begin_branch）"""
    script_id: str = ''
    pages: List[Page] = field(default_factory=list)   # opts 各选项页的页对象（权威比对用）


@dataclass
class ParsedScript:
    script_id: str
    gender: str = '男'                                     # 性别分支取值（男/女），清单随存
    pages: List[Page] = field(default_factory=list)
    characters: List[str] = field(default_factory=list)   # 出场角色（去重，按出场顺序）
    blocks: List[OptionBlock] = field(default_factory=list)   # 选项块（v7，见 OptionBlock）
    next_script_id: str = ''                              # 同 quest 顺序下一本（信封提供）
    unknown_tags: List[str] = field(default_factory=list)  # 未知标记名（去重保序）
    unknown_raw: Dict[str, str] = field(default_factory=dict)  # 未知标记 → 首个原始标记串（排查用）
    stream: str = ''                                       # 全部页正文归一化后顺序拼接
    spans: List[Tuple[int, int]] = field(default_factory=list)  # 每页在 stream 中的 [start, end)
    plain_stream: str = ''                                 # 二档流（再去标点，§16.5 对齐兜底）
    plain_spans: List[Tuple[int, int]] = field(default_factory=list)  # 每页在 plain_stream 中的区间

    def page_at(self, offset: int, plain: bool = False) -> int:
        """字符流偏移 → 页序号（对齐器用）"""
        spans = self.plain_spans if plain else self.spans
        i = bisect.bisect_right(spans, (offset, float('inf'))) - 1
        return max(0, i)

    def to_manifest(self) -> dict:
        """对应表清单核心字段（§16.6）；region/大小/相邻剧本 id 由 fgoAtlas 信封补充"""
        pages = []
        for p in self.pages:
            d = {'i': p.index, 'speaker': p.speaker, 'text': p.text,
                 'option': p.is_option}
            if p.block >= 0:
                d['block'] = p.block
            if p.bi >= 0:
                d['bi'] = p.bi
            if p.next >= 0:
                d['next'] = p.next
            pages.append(d)
        m = {
            'scriptId': self.script_id,
            'version': MANIFEST_VERSION,
            'gender': self.gender,
            'characters': list(self.characters),
            'pages': pages,
        }
        if self.blocks:
            m['blocks'] = [b.to_json() for b in self.blocks]
        if self.next_script_id:
            m['nextScriptId'] = self.next_script_id
        return m

    @classmethod
    def from_manifest(cls, data: dict, script_id: Optional[str] = None) -> 'ParsedScript':
        """从清单字典恢复（容忍信封中的额外字段，如 region/scriptSizeBytes）"""
        ps = cls(script_id=script_id or data.get('scriptId', ''),
                 gender=data.get('gender', '男'))
        ps.characters = list(data.get('characters', []))
        ps.blocks = [OptionBlock.from_json(d) for d in data.get('blocks', [])]
        ps.next_script_id = data.get('nextScriptId', '') or ''
        for d in data.get('pages', []):
            ps.pages.append(Page(int(d['i']), d.get('speaker', NARRATOR),
                                 d.get('text', ''), bool(d.get('option')),
                                 int(d.get('block', -1)), int(d.get('bi', -1)),
                                 int(d.get('next', -1))))
        ps._rebuild_stream()
        return ps

    def _rebuild_stream(self) -> None:
        """构建一/二档字符流与页区间（parse / 反序列化后各执行一次）"""
        norms = [normalize(p.text) for p in self.pages]
        self.stream = ''.join(norms)
        self.spans.clear()
        plains = [strip_punct(p.text) for p in self.pages]
        self.plain_stream = ''.join(plains)
        self.plain_spans.clear()
        for spans, parts in ((self.spans, norms), (self.plain_spans, plains)):
            off = 0
            for n in parts:
                spans.append((off, off + len(n)))
                off += len(n)


def _parse_charaset(line: str, characters: List[str]) -> None:
    """[charaSet 代号 charaGraphId 限制 显示名] → 提取显示名"""
    m = _CHARASET_RE.search(line)
    if not m:
        return
    args = m.group(1).split()
    if len(args) >= 4 and args[3] not in characters:
        characters.append(args[3])


@dataclass
class _Block:
    """解析期选项块累加器（最终转为 ParsedScript.blocks 的 OptionBlock）"""
    id: int
    opts: List[int] = field(default_factory=list)               # 选项页序号
    bodies: List[Tuple[int, int]] = field(default_factory=list)  # 与 opts 对齐的 [起, 止)
    labels: Dict[int, str] = field(default_factory=dict)         # 选项序号 → [branch] 标签名
    after: int = -1                                              # 汇合点（公共续页首頁）
    open_option: int = -1                                        # 正在收正文的选项序号
    body_start: int = -1


def _label_prefix(name: str) -> str:
    """select01_01 → select01（同一块的选项/汇合标签共享前缀）"""
    return name.rsplit('_', 1)[0] if '_' in name else name


def _is_end(name: str) -> bool:
    """汇合标签（select01_end）：分支结束、后续为公共续页"""
    return name.endswith('_end')


def parse_script(script_id: str, raw: str, gender: str = '男') -> ParsedScript:
    """剧本 txt → ParsedScript（纯函数，无 IO）；gender 决定 [&基准:变体] 取哪一段

    同时产出选项块结构：内联体 `？n：` 后的正文，或存在 [label x_0k] 时优先取
    标签体；`？！` 后的页为公共续页（after）。stream 仍是全页平铺（对齐路径不变）"""
    ps = ParsedScript(script_id=script_id, gender=gender)
    tags = _TagCollector(gender)
    speaker = NARRATOR   # 剧本开头无＠的正文视为旁白
    buf: List[str] = []
    blocks: List[_Block] = []
    cur: Optional[_Block] = None              # 正在收集选项的块
    pending_after: Optional[_Block] = None    # 内联块：等待首个公共续页
    active_label: Optional[str] = None        # 当前标签体名
    active_block: Optional[_Block] = None     # 标签体所属块
    label_start = -1
    label_owner: Dict[str, _Block] = {}       # 标签前缀 → 块

    def close_option_body() -> None:
        """内联体：关闭当前选项的正文区间并回填 Page.next"""
        if cur is None or cur.open_option < 0:
            return
        start, end = cur.body_start, len(ps.pages)
        cur.bodies[cur.open_option] = (start, end) if start >= 0 else (-1, -1)
        if start >= 0 and end > start:
            ps.pages[cur.opts[cur.open_option]].next = start
        cur.open_option = -1
        cur.body_start = -1

    def close_label_body() -> None:
        """标签体：关闭当前 [label] 分支区间并回填 Page.next"""
        nonlocal active_label, active_block, label_start
        if active_label is None or active_block is None:
            return
        for bi, name in active_block.labels.items():
            if name == active_label:
                start, end = label_start, len(ps.pages)
                active_block.bodies[bi] = (start, end) if start >= 0 else (-1, -1)
                if start >= 0 and end > start:
                    ps.pages[active_block.opts[bi]].next = start
        active_label, active_block, label_start = None, None, -1

    def finish_cur() -> None:
        """关闭当前内联块：无标签块按上下文确定汇合点"""
        nonlocal cur, pending_after
        if cur is None:
            return
        close_option_body()
        if not cur.labels:
            if active_block is not None:
                cur.after = len(ps.pages)   # 嵌套在标签体内：外层正文即汇合点
            else:
                pending_after = cur          # 顶层内联块：等待公共续页
        cur = None

    def add_page(text: str) -> None:
        """产出页并标注块归属：内联正文 > 标签体 > 公共续页（after）

        内联正文优先，嵌套在 [label] 体里的子选项块才能拿到自己的正文页"""
        nonlocal pending_after
        page = Page(len(ps.pages), speaker, text)
        if cur is not None and cur.open_option >= 0:
            page.block = cur.id
            if cur.body_start < 0:
                cur.body_start = len(ps.pages)
        elif active_block is not None:
            page.block = active_block.id
        elif pending_after is not None:
            pending_after.after = len(ps.pages)
            pending_after = None
        ps.pages.append(page)

    def flush() -> None:
        if not buf:
            return
        # 多行正文按显示行拼接；[k] 为分页点
        for seg in '\n'.join(buf).split(_PAGE_MARK):
            text = to_halfwidth_alnum(tags.strip(seg.replace(_LINE_BREAK, '\n')).strip())
            if text:
                add_page(text)
        buf.clear()

    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith('＄'):              # 脚本头
            flush()
            speaker = NARRATOR
            continue
        if line.startswith(SPEAKER_MARK):      # 说话人行 → 翻页
            flush()
            speaker = tags.strip(line[len(SPEAKER_MARK):]).strip()
            speaker = _SPEAKER_PREFIX_RE.sub('', speaker).strip()
            if speaker and (set(speaker) <= {'＠'} or MASTER_TOKEN in speaker):
                speaker = MASTER               # ＠／＠＠／[%1]：玩家名占位（御主）
            speaker = speaker or NARRATOR
            continue
        if line.startswith(_OPTION_END):       # 选项块结束 → 公共续页起点
            flush()
            finish_cur()
            continue
        m = _LABEL_RE.match(line)              # 显式分派：标签体
        if m:
            flush()
            finish_cur()
            close_label_body()
            name = m.group(1).strip()
            blk = label_owner.get(_label_prefix(name))
            if blk is not None:
                if _is_end(name):
                    blk.after = max(blk.after, len(ps.pages))
                else:
                    active_label, active_block, label_start = name, blk, len(ps.pages)
            continue
        m = _BRANCH_RE.match(line)             # 显式分派：选项绑定 / 分支结束
        if m:
            flush()
            name = m.group(1).strip().split()[0]
            is_end = _is_end(name)
            if (cur is not None and cur.open_option >= 0 and not is_end
                    and cur.open_option not in cur.labels):
                cur.labels[cur.open_option] = name      # 选项后的 [branch x_0k] 指定标签体
                label_owner[_label_prefix(name)] = cur
            else:
                finish_cur()                            # 分支到此结束（含嵌套内联块）
                close_label_body()
                blk = label_owner.get(_label_prefix(name))
                if blk is not None and is_end:
                    blk.after = max(blk.after, len(ps.pages))
            continue
        if _OPTION_RE.match(line):             # 选项行 → 独立选项页（开块）
            flush()
            close_option_body()
            if cur is None:
                cur = _Block(len(blocks))
                blocks.append(cur)
            text = to_halfwidth_alnum(tags.strip(line).strip())
            if text:
                ps.pages.append(Page(len(ps.pages), MASTER, text, is_option=True,
                                     block=cur.id, bi=len(cur.opts)))
                cur.opts.append(len(ps.pages) - 1)
                cur.bodies.append((-1, -1))
                cur.open_option = len(cur.opts) - 1
                cur.body_start = -1
            continue
        if '[charaSet' in line:                # 出场角色表（可能夹杂正文，罕见）
            _parse_charaset(line, ps.characters)
            if not _TAG_RE.sub('', line).strip():
                continue
        buf.append(line)
    flush()
    close_option_body()
    close_label_body()
    for b in blocks:
        if b.after < 0 and b.labels:
            # 标签体缺失汇合标记：以最后一段正文末尾兜底
            ends = [e for s, e in b.bodies if s >= 0]
            b.after = max(ends) if ends else -1
    ps.blocks = [OptionBlock(id=b.id, opts=list(b.opts), after=b.after,
                             bodies=[[s, e] if s >= 0 else [] for s, e in b.bodies])
                 for b in blocks]
    ps.unknown_tags, ps.unknown_raw = tags.tags, tags.raw
    ps._rebuild_stream()
    return ps
