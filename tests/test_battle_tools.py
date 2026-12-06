# coding:utf-8
"""battle 组工具单测（契约《api-contract.md》§3.15）：按键序列/参数校验/响应形状。

v1 为注册表层的按键序列包装（不改 core.py）：四工具的键位映射以
common/const.py 头部注释（KEYMAP 权威说明）为准——
- tap_card index 0~7 → 按键 '1'~'8'（0~4 指令卡、5~7 宝具卡）；
- cast_skill slot A~L（大小写归一，F 取消/K 确认在域内）；target 1~3 →
  键 '2'/'3'/'4'（const.py「234指向技能的目标」——键 '1' 是指令卡位）；
- order_change out/in 1~6 → T~P 位键 + 'Z' 确认（const.py「Z 确认换人/关闭」；
  core.py 无换人自动化，T~P 在 scripts 层零使用，v1 序列依据键位注释）；
- select_enemy pos 1~3 → NUM4~NUM6。

全部离线可跑：设备以 FakeDevice 替身（记录 press 调用），执行管线与
act/press 同源（battle._press_sequence → tools._device_for/_wait_ms）。
状态门（409/放行）属路由层行为，见 test_api_server.py 的 battle 路由用例。

约定：sys.path 指向 MoonCancer 包目录（与本目录既有测试一致）。
"""
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

import api  # noqa: E402
from api import battle  # noqa: E402
from api.errors import DEVICE_NOT_READY, VALIDATION, ApiError  # noqa: E402

NUM4_KEY = chr(0x64)      # KEYMAP '\x64'（别名 NUM4）
NUM5_KEY = chr(0x65)
NUM6_KEY = chr(0x66)


class FakeDevice:
    """Device 替身：记录 press(key, wait) 调用序列（key 已是 KEYMAP 键字符）"""

    def __init__(self):
        self.press_calls = []

    def init(self):
        return True

    def press(self, key, wait):
        self.press_calls.append((key, wait))


class FakeCtx:
    """battle 工具的 ctx 替身：device=None 表示无设备（_device_for 被动连接路径）"""

    def __init__(self, device=None):
        self.name = 'c1'
        self.cfg = types.SimpleNamespace(region=types.SimpleNamespace(value='CN'))
        self.device = device


def _invoke(name, ctx, **kwargs):
    """注册表入口调用（经 _check_args + resolve_ctx 打桩；覆盖路由同款路径）"""
    with patch.object(api.ctxbind, 'resolve_ctx', lambda cfg=None: ctx):
        return api.invoke(name, cfg=ctx.name, **kwargs)


class TestBattleTools(unittest.TestCase):
    """四工具键序列正确性 / 参数校验 400 / 响应形状 / 设备管线"""

    def setUp(self):
        self.ctx = FakeCtx(FakeDevice())
        self.dev = self.ctx.device

    # ---- tap_card（index 0~7 → '1'~'8'） ----

    def test_tap_card_key_sequence(self):
        cases = [(0, '1'), (1, '2'), (4, '5'), (5, '6'), (7, '8')]
        for index, key in cases:
            out = _invoke('battle_tap_card', self.ctx, index=index)
            self.assertEqual(out, {'cfg': 'c1', 'op': 'tap_card', 'keys': [key], 'ok': True})
            self.assertEqual(self.dev.press_calls[-1], (key, 0))   # KEYMAP '1'~'8' 原键

    def test_tap_card_wait_ms_per_press(self):
        out = battle._tool_battle_tap_card(self.ctx, index=2, wait=500)
        self.assertEqual(out['keys'], ['3'])
        self.assertEqual(self.dev.press_calls, [('3', 500)])       # wait 毫秒同 act/press

    def test_tap_card_validation(self):
        for bad in (-1, 8, '3', True, False, None, 1.5, [1]):
            with self.assertRaises(ApiError) as cm:
                battle._tool_battle_tap_card(self.ctx, index=bad)
            self.assertEqual(cm.exception.code, VALIDATION, repr(bad))
            self.assertIn('index', cm.exception.detail)
        self.assertEqual(self.dev.press_calls, [])                 # 校验前不触设备

    # ---- cast_skill（slot A~L；target 1~3 → 键 2/3/4） ----

    def test_cast_skill_key_sequence(self):
        out = _invoke('battle_cast_skill', self.ctx, slot='D')
        self.assertEqual(out, {'cfg': 'c1', 'op': 'cast_skill', 'keys': ['D'], 'ok': True})
        self.assertEqual(self.dev.press_calls[-1], ('D', 0))

    def test_cast_skill_target_uses_234_keys(self):
        # const.py「234指向技能的目标」：target 1/2/3 → 键 2/3/4（'1' 是指令卡位）
        for target, key in ((1, '2'), (2, '3'), (3, '4')):
            out = battle._tool_battle_cast_skill(self.ctx, slot='A', target=target)
            self.assertEqual(out['keys'], ['A', key])
        self.assertEqual(self.dev.press_calls[-1], ('4', 0))

    def test_cast_skill_case_normalized_and_fk_in_domain(self):
        self.assertEqual(battle._tool_battle_cast_skill(self.ctx, slot='a')['keys'], ['A'])
        self.assertEqual(battle._tool_battle_cast_skill(self.ctx, slot=' f ')['keys'], ['F'])  # 取消
        self.assertEqual(battle._tool_battle_cast_skill(self.ctx, slot='K')['keys'], ['K'])    # 确认

    def test_cast_skill_validation(self):
        for bad_slot in ('M', 'AB', '', '1', 7, None):
            with self.assertRaises(ApiError) as cm:
                battle._tool_battle_cast_skill(self.ctx, slot=bad_slot)
            self.assertEqual(cm.exception.code, VALIDATION, repr(bad_slot))
            self.assertIn('slot', cm.exception.detail)
        for bad_target in (0, 4, -1, '2', True, 2.5):
            with self.assertRaises(ApiError) as cm:
                battle._tool_battle_cast_skill(self.ctx, slot='A', target=bad_target)
            self.assertEqual(cm.exception.code, VALIDATION, repr(bad_target))
        self.assertEqual(self.dev.press_calls, [])

    # ---- order_change（out/in 1~6 → T~P + Z 确认） ----

    def test_order_change_key_sequence(self):
        cases = [((1, 1), ['T', 'T', 'Z']), ((1, 6), ['T', 'P', 'Z']),
                 ((6, 1), ['P', 'T', 'Z']), ((2, 5), ['Y', 'O', 'Z'])]
        for (out_, in_), keys in cases:
            out = battle._tool_battle_order_change(self.ctx, out=out_, swap_in=in_)
            self.assertEqual(out, {'cfg': 'c1', 'op': 'order_change', 'keys': keys, 'ok': True})
        self.assertEqual(self.dev.press_calls[-1], ('Z', 0))       # 末键 Z 确认

    def test_order_change_validation(self):
        for bad in ((0, 1), (7, 1), ('1', 1), (True, 1), (None, 1)):
            with self.assertRaises(ApiError) as cm:
                battle._tool_battle_order_change(self.ctx, out=bad[0], swap_in=bad[1])
            self.assertEqual(cm.exception.code, VALIDATION, repr(bad))
        for bad in (0, 7, '2', True, None):
            with self.assertRaises(ApiError) as cm:
                battle._tool_battle_order_change(self.ctx, out=1, swap_in=bad)
            self.assertEqual(cm.exception.code, VALIDATION, repr(bad))
        self.assertEqual(self.dev.press_calls, [])

    # ---- select_enemy（pos 1~3 → NUM4~NUM6） ----

    def test_select_enemy_key_sequence(self):
        cases = [(1, 'NUM4', NUM4_KEY), (2, 'NUM5', NUM5_KEY), (3, 'NUM6', NUM6_KEY)]
        for pos, alias, key_char in cases:
            out = _invoke('battle_select_enemy', self.ctx, pos=pos)
            self.assertEqual(out, {'cfg': 'c1', 'op': 'select_enemy', 'keys': [alias], 'ok': True})
            self.assertEqual(self.dev.press_calls[-1], (key_char, 0))   # VK_NUMPAD4~6

    def test_select_enemy_validation(self):
        for bad in (0, 4, -1, '1', True, None):
            with self.assertRaises(ApiError) as cm:
                battle._tool_battle_select_enemy(self.ctx, pos=bad)
            self.assertEqual(cm.exception.code, VALIDATION, repr(bad))
        self.assertEqual(self.dev.press_calls, [])

    # ---- wait 参数与设备管线（与 act/press 同源） ----

    def test_wait_ms_validation(self):
        # wait 毫秒校验同 act/press（_wait_ms：非整数/负数 400；float 按 int 截断同款）
        for bad in ('x', -1, [1]):
            with self.assertRaises(ApiError) as cm:
                battle._tool_battle_tap_card(self.ctx, index=0, wait=bad)
            self.assertEqual(cm.exception.code, VALIDATION, repr(bad))
        self.assertEqual(self.dev.press_calls, [])

    def test_device_not_ready_passive_connect(self):
        # ctx.device 为空 → 被动连接（不拉起模拟器）；连接失败 → DEVICE_NOT_READY
        ctx = FakeCtx()
        stub = types.SimpleNamespace(
            Device=types.SimpleNamespace(getDevice=lambda *a, **k: None))
        with patch.dict(sys.modules, {'scripts.device.controller': stub}):
            with self.assertRaises(ApiError) as cm:
                battle._tool_battle_tap_card(ctx, index=0)
        self.assertEqual(cm.exception.code, DEVICE_NOT_READY)

    def test_registry_registration_battle_scope(self):
        # 四工具注册面：scope=battle、readonly=False（写类副作用，与 act 同款）
        entries = {t['name']: t for t in api.list_tools(scope='battle')}
        self.assertEqual(set(entries), {'battle_tap_card', 'battle_cast_skill',
                                        'battle_order_change', 'battle_select_enemy'})
        for t in entries.values():
            self.assertFalse(t['readonly'], t['name'])
            self.assertEqual(t['side_effect'], 'input', t['name'])


if __name__ == '__main__':
    unittest.main()
