# coding: utf-8
"""内置配音表（assets/config/voice_roles.json）与角色名归一化。

只做查表/归一化，不依赖 GUI/网络；优先级与进程缓存由调用方组合。
"""
import hashlib
import json
import logging
import os
import re
import threading
import unicodedata
from typing import Optional, Set

logger = logging.getLogger(__name__)   # stdlib logger：模块不依赖 GUI，挂根 handler 后进现有日志

VOICE_ROLES_PATH = '../assets/config/voice_roles.json'   # 与 common.const 一致：运行时 cwd=app
_SOURCE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
    'assets', 'config', 'voice_roles.json')   # 仓库根回退：模块在 scripts/voice/ 下需上溯四级

_PREFIX_RE = re.compile(r'^[A-Za-zⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ0-9]{1,4}\s*[：:]\s*')
_LEAD_RE = re.compile(r'^(?:演出用|特效用)[_-]?')
_SUFFIX_RE = re.compile(r'(?:_?cutin|演出用|特效用)$', re.I)
_DECOR_RE = re.compile(r'[?？！!*·「」『』“”"]+$')
UNKNOWN = '？？？'


def canonical(name: str) -> str:
    """角色名归一化：NFKC、去空白/前缀/演出后缀/尾数字/“们”、去装饰符。"""
    s = unicodedata.normalize('NFKC', name or '')
    s = re.sub(r'\s+', '', s)
    s = _PREFIX_RE.sub('', s)
    if re.fullmatch(r'\?+', s):
        return UNKNOWN
    s = _LEAD_RE.sub('', s)
    s = _SUFFIX_RE.sub('', s)
    s = re.sub(r'\d+$', '', s)
    s = s.rstrip('们')
    s = _DECOR_RE.sub('', s)
    return s


class VoiceRoles:
    """标准名/别名/标签 → 音色键；lookup 只返回键，不校验是否在 ALLVOICE。"""

    def __init__(self, data: dict, valid_voices: Optional[Set[str]] = None):
        """valid_voices：合法音色键集合（如 ALLVOICE），装载期过滤手写表的坏键"""
        self.roles = {}
        self.aliases = {}
        self.labels = {}

        def _kept(item_name: str, voice: str) -> bool:
            if valid_voices is not None and voice not in valid_voices:
                logger.warning(f'voice_roles.json: {item_name!r} 音色 {voice!r} 不在合法音色集，忽略该条')
                return False
            return True

        for item in data.get('roles', []):
            if not _kept(item['name'], item['voice']):
                continue                      # 角色被滤掉则其别名一并跳过
            key = canonical(item['name'])
            self.roles[key] = item['voice']
            for alias in item.get('aliases', []):
                self.aliases[canonical(alias)] = key
        for item in data.get('labels', []):
            if _kept(item['name'], item['voice']):
                self.labels[canonical(item['name'])] = item['voice']

    def lookup(self, name: str) -> str:
        key = canonical(name)
        if key in self.roles:
            return self.roles[key]
        if key in self.aliases:
            return self.roles[self.aliases[key]]
        return self.labels.get(key, '')


def load(path: str = '', valid_voices: Optional[Set[str]] = None) -> VoiceRoles:
    path = path or os.getenv('MC_VOICE_ROLES') or (
        VOICE_ROLES_PATH if os.path.exists(VOICE_ROLES_PATH) else _SOURCE_PATH)
    with open(path, encoding='utf-8') as f:
        return VoiceRoles(json.load(f), valid_voices)


_default = None
_default_lock = threading.Lock()


def default(valid_voices: Optional[Set[str]] = None) -> VoiceRoles:
    global _default
    if _default is None:
        with _default_lock:
            if _default is None:
                try:
                    _default = load(valid_voices=valid_voices)
                except (OSError, ValueError):
                    # 加载失败必须留痕，避免静默空表让全部角色走兜底音色
                    logger.warning(f'配音表加载失败，回退空表（角色将全部走确定性兜底音色）: {_SOURCE_PATH}')
                    _default = VoiceRoles({})
    return _default


def ui_voice(ui_roles: dict, name: str) -> str:
    """UI 配音表：原始 key 精确优先；同 canonical 组内优先规范写法。"""
    if not ui_roles:
        return ''
    exact = ui_roles.get(name)
    if exact:
        return exact
    key = canonical(name)
    preferred = ''
    for raw, voice in ui_roles.items():
        if canonical(raw) != key:
            continue
        if raw == key:
            return voice
        preferred = preferred or voice
    return preferred


def deterministic_voice(name: str, voices) -> str:
    """表外兜底：sha1(canonical) 取模，跨进程稳定（不用 Python hash）。"""
    digest = hashlib.sha1(canonical(name).encode('utf-8')).digest()
    return voices[int.from_bytes(digest[:8], 'big') % len(voices)]


def resolve(name: str, ui_roles: dict, table: VoiceRoles, cache: dict,
            voices, default_voice: str):
    """优先级：UI 精确 → UI canonical → 内置表 → 进程缓存 → 确定性兜底。

    返回 (音色键, 是否新分配)；新分配时调用方负责写 cache。"""
    if not name or not name.strip():
        return default_voice, False
    voice = ui_voice(ui_roles, name)
    if voice:
        return voice, False
    key = canonical(name)
    voice = table.lookup(key)
    if voice:
        return voice, False
    if key in cache:
        return cache[key], False
    voice = deterministic_voice(key, voices)
    cache[key] = voice
    return voice, True
