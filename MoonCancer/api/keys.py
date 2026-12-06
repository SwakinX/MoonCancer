# coding: utf-8
"""按键别名表（契约《api-contract.md》附录 A 全表）→ KEYMAP 键字符。

press 工具接收外部别名（'ESC'/'SPACE'/'F1'…），经 resolve_key 映射为
common.const.KEYMAP 的键字符后交给 Device.press（Device 内部查 KEYMAP
坐标点击）。控制字符映射（ESC='\x1B'、BACK='\x08'、方向键 '\x25'~'\x28'、
NUMPAD '\x64'~'\x69' 等）以 const.py 为准，此处只做别名→键字符转发。

未知别名抛 ApiError(VALIDATION)（契约 §3.12）。
"""
from common.const import KEYMAP

from .errors import ApiError, VALIDATION

# 别名 → KEYMAP 键字符（附录 A 顺序；单字符字母/数字即 KEYMAP 原键）
KEY_ALIASES = {
    # F1~F10 选取编队（KEYMAP 用 VK 码 '\x70'~'\x79'）
    **{f'F{i}': chr(0x70 + i - 1) for i in range(1, 11)},
    # 1~5 指令卡/技能目标/苹果；6~8 宝具卡/剧情选项/第一个关卡
    **{str(i): str(i) for i in range(1, 9)},
    # QWER 御主技能
    'Q': 'Q', 'W': 'W', 'E': 'E', 'R': 'R',
    # TYUIOP 换人礼装位
    'T': 'T', 'Y': 'Y', 'U': 'U', 'I': 'I', 'O': 'O', 'P': 'P',
    # A~L 从者技能（F 取消 / K 确认兼铜苹果）
    'A': 'A', 'S': 'S', 'D': 'D', 'F': 'F', 'G': 'G', 'H': 'H',
    'J': 'J', 'K': 'K', 'L': 'L',
    # Z 确认换人/关闭；X 不发送好友申请；C 战败撤退；V 下拉苹果列表；
    # B/N/M 御主任务/每周任务/十连召唤
    'Z': 'Z', 'X': 'X', 'C': 'C', 'V': 'V', 'B': 'B', 'N': 'N', 'M': 'M',
    # ESC 返回（左上）、SPACE 选卡/下一步/菜单、BACK 跳过/商店
    'ESC': '\x1B',
    'SPACE': ' ',
    'BACK': '\x08',
    # 保持/刷新助战/自动编队/无限池/左/右/地图切换
    'PLUS': '\xBB',        # = VK_OEM_PLUS
    'SEMICOLON': '\xBA',   # ; VK_OEM_1
    'QUOTE': '\xDE',       # ' VK_OEM_7
    'BACKSLASH': '\xDC',   # \ VK_OEM_5
    'COMMA': '\xBC',       # , VK_OEM_COMMA
    'PERIOD': '\xBE',      # . VK_OEM_PERIOD
    'SLASH': '\xBF',       # / VK_OEM_2
    # 方向键（VK_LEFT/UP/RIGHT/DOWN）
    'LEFT': '\x25', 'UP': '\x26', 'RIGHT': '\x27', 'DOWN': '\x28',
    # NUM4~NUM9 选取敌人（NUM7 兼返回/关闭，VK_NUMPAD4~9）
    **{f'NUM{i}': chr(0x60 + i) for i in range(4, 10)},
}


def resolve_key(alias) -> str:
    """按键别名 → KEYMAP 键字符；大小写不敏感，未知别名 ApiError(VALIDATION)。

    返回值可直接交给 Device.press(key, wait)（内部查 KEYMAP 坐标）。"""
    if not isinstance(alias, str) or not alias.strip():
        raise ApiError(VALIDATION, f'按键别名需为非空字符串: {alias!r}', detail={'alias': alias})
    key = KEY_ALIASES.get(alias.strip().upper())
    if key is None or key not in KEYMAP:
        # KEYMAP 缺键属内部表不一致（const.py 变更未同步），同样按参数错误上报
        raise ApiError(VALIDATION, f'未知按键别名: {alias!r}', detail={'alias': alias})
    return key
