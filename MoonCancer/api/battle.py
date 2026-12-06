# coding: utf-8
"""battle 组工具：语义战斗操作的按键序列包装（契约《api-contract.md》§3.15）。

v1 为注册表层的按键序列包装——**不改 core.py**（设计文档 §5.1：卡位/技能键
均为固定屏位，与 core 内联序列的深度整合另行评估）。四工具以 KEYMAP 固定
屏位按键实现，键位语义以 common/const.py 头部注释（KEYMAP 的权威说明）与
keys.py 别名表为准：

- tap_card：index 0~4 指令卡 / 5~7 宝具卡（契约口径，KEYMAP 1-8 位）→
  按键 str(index+1)，即 '1'~'8'；
- cast_skill：slot 单字母 A~L 从者技能键（F 取消 / K 确认在域内——按键即
  语义）→ 按键 slot；target 1~3 可选 → **键 '2'/'3'/'4'**（const.py
  「12345 选卡,234指向技能的目标」——技能目标键是 2/3/4，键 '1' 是指令卡
  位，非目标键；与 task 简报"按键 str(target)"的草写口径不同，以 const.py
  为准）；
- order_change：out/in 各 1~6（换人礼装位 T~P，1 起算）→ 按键序列
  TYUIOP[out-1] → TYUIOP[in-1] → 'Z'（const.py「Z 确认换人/关闭」；
  core.py 无换人自动化——T~P 在 scripts 层零使用、无现成序列可 grep，
  Z 为 KEYMAP 注释记载的换人确认键，v1 按此三键序列实现）；
- select_enemy：pos 1~3 → 别名 NUM{pos+3}（NUM4~NUM6 选敌，1 起算）。

执行管线与 act/press 完全同源（不复制逻辑）：tools._device_for 被动连接
（不拉起模拟器）+ keys.resolve_key 别名映射 + Device.press（KEYMAP 坐标
点击）；wait 毫秒同 act/press——**每次按键后等待**（tools._wait_ms 校验）。
键序列先全量映射再下发——非法别名不产生半程按键。

响应统一 {cfg, op, keys: [按键序列], ok: true}：keys 为 canonical 别名回显
（大写归一，如 ['T','Y','Z'] / ['NUM4']）便于审计。副作用标注
side_effect='input'（act 组同款，信息性）；路由层挂状态门（任务运行中且
未暂停 → 409，先 task/pause——契约 §3.15 与 act 同款）。
"""
from .errors import VALIDATION, ApiError
from .keys import resolve_key
from .registry import tool

# 换人礼装位六键与技能键域（const.py 键位注释口径；A~L 含 F 取消/K 确认）
_ORDER_CHANGE_KEYS = 'TYUIOP'
_SKILL_SLOTS = 'ASDFGHJKL'


def _int_param(value, field, lo, hi):
    """整数参数校验（bool 是 int 子类，显式排除）；越界/非 int → 400 VALIDATION"""
    if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
        raise ApiError(VALIDATION, f'{field} 需为 {lo}~{hi} 整数: {value!r}',
                       detail={field: value})
    return value


def _press_sequence(ctx, op, keys, wait=0):
    """按键序列执行：act/press 同源输入管线（tools._device_for 被动连接 +
    resolve_key 映射 + Device.press），wait 毫秒同 act/press（每次按键后等待）。

    keys 为 canonical 别名序列（本模块四工具内部生成，均应可解析）；
    先全量映射再逐键下发——映射失败不产生半程按键。响应带 keys 回显审计。"""
    from . import tools as _tools        # 惰性导入防 tools↔battle 环（同 cheat 先例）
    dev = _tools._device_for(ctx)
    w = _tools._wait_ms(wait)
    seq = [resolve_key(k) for k in keys]
    for key in seq:
        dev.press(key, w)                # Device.press: KEYMAP[key] → touch
    return {'cfg': ctx.name, 'op': op, 'keys': list(keys), 'ok': True}


@tool('battle_tap_card', 'battle', False,
      '指令卡/宝具卡点选（index 0~4 指令卡、5~7 宝具卡 → 按键 1~8）',
      side_effect='input')
def _tool_battle_tap_card(ctx, index, wait=0):
    """契约 §3.15。index int 0~7（0~4 指令卡、5~7 宝具卡，契约口径）→ 按键
    str(index+1)（KEYMAP 1-8 位）。越界/非 int → 400。"""
    index = _int_param(index, 'index', 0, 7)
    return _press_sequence(ctx, 'tap_card', [str(index + 1)], wait)


@tool('battle_cast_skill', 'battle', False,
      '从者技能施放（slot A~L，F 取消/K 确认在域内；target 1~3 → 目标键 2/3/4）',
      side_effect='input')
def _tool_battle_cast_skill(ctx, slot, target=None, wait=0):
    """契约 §3.15。slot 单字母 A~L（大小写归一）→ 按键 slot；target 可选
    1~3 → 随后按键 str(target+1)（技能目标键 2/3/4——const.py「234指向技能
    的目标」，键 '1' 是指令卡位非目标键）。slot/target 非法 → 400。"""
    if not isinstance(slot, str) or len(slot.strip()) != 1 \
            or slot.strip().upper() not in _SKILL_SLOTS:
        raise ApiError(VALIDATION,
                       f'slot 需为 A~L 单字母从者技能键（F 取消/K 确认在域内）: {slot!r}',
                       detail={'slot': slot, 'slots': list(_SKILL_SLOTS)})
    keys = [slot.strip().upper()]
    if target is not None:
        target = _int_param(target, 'target', 1, 3)
        keys.append(str(target + 1))     # 目标 1/2/3 → 键 2/3/4（const.py 口径）
    return _press_sequence(ctx, 'cast_skill', keys, wait)


@tool('battle_order_change', 'battle', False,
      '换人（out/in 各 1~6 → 礼装位 T~P，补 Z 确认；HTTP body 的 "in" 映射参数 swap_in）',
      side_effect='input')
def _tool_battle_order_change(ctx, out, swap_in, wait=0):
    """契约 §3.15。out/swap_in（HTTP body 'in'——'in' 为 Python 保留字）各
    1~6 → 序列 T~P[out-1] → T~P[swap_in-1] → 'Z'（换人确认键，const.py
    「Z 确认换人/关闭」）。core.py 无换人自动化可对齐，v1 序列依据键位注释。
    越界/非 int → 400。"""
    out = _int_param(out, 'out', 1, 6)
    swap_in = _int_param(swap_in, 'in', 1, 6)
    keys = [_ORDER_CHANGE_KEYS[out - 1], _ORDER_CHANGE_KEYS[swap_in - 1], 'Z']
    return _press_sequence(ctx, 'order_change', keys, wait)


@tool('battle_select_enemy', 'battle', False,
      '选取敌人（pos 1~3 → 别名 NUM4~NUM6，1 起算）',
      side_effect='input')
def _tool_battle_select_enemy(ctx, pos, wait=0):
    """契约 §3.15。pos 1~3 → 别名 NUM{pos+3}（NUM4~NUM6 选敌，1 起算）。
    越界/非 int → 400。"""
    pos = _int_param(pos, 'pos', 1, 3)
    return _press_sequence(ctx, 'select_enemy', [f'NUM{pos + 3}'], wait)
