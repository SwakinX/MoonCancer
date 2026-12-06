# coding: utf-8
"""navigate 组工具单测：注册面 / 参数校验 / 目标默认与覆盖 / 异常收敛。"""
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'MoonCancer'))

import api  # noqa: E402
from api import navigate as nav  # noqa: E402
from api.errors import ApiError, INTERNAL, VALIDATION  # noqa: E402


class _Cfg:
    def __init__(self):
        self.ordealQuest = types.SimpleNamespace(value='冰火药')
        self.grandQuest = types.SimpleNamespace(value='berserker')


class _Ctx:
    def __init__(self):
        self.name = '默认'
        self.cfg = _Cfg()


def _fake_core():
    """替换 scripts.battle.core，避免测试导入重型依赖与真实调度。"""
    mod = types.ModuleType('scripts.battle.core')

    class NavigationError(RuntimeError):
        pass

    mod.NavigationError = NavigationError
    mod.back_to_home = lambda **kw: None
    mod.navigate_ordeal_call = lambda **kw: 0
    mod.navigate_grand_duel = lambda **kw: None
    return mod


class TestNavigateTools(unittest.TestCase):
    def test_registered(self):
        tools = {t['name']: t for t in api.list_tools(scope='navigate')}
        for name in ('navigate_home', 'navigate_ordeal_call', 'navigate_grand_duel'):
            self.assertIn(name, tools)
            self.assertFalse(tools[name]['readonly'])
            self.assertEqual(tools[name]['side_effect'], 'input')

    def test_timeout_validation(self):
        self.assertEqual(nav._timeout(None, 30), 30)
        self.assertEqual(nav._timeout(5, 30), 5)
        for bad in (4, 301, True, '30', 1.5):
            with self.assertRaises(ApiError) as cm:
                nav._timeout(bad, 30)
            self.assertEqual(cm.exception.code, VALIDATION)

    def test_ordeal_target_default_and_override(self):
        ctx = _Ctx()
        self.assertEqual(nav._ordeal_quest(ctx, None), '冰火药')
        self.assertEqual(nav._ordeal_quest(ctx, '术棋子'), '术棋子')
        with self.assertRaises(ApiError) as cm:
            nav._ordeal_quest(ctx, '不存在')
        self.assertEqual(cm.exception.code, VALIDATION)
        self.assertIn('allowed', cm.exception.detail)

    def test_grand_target_default_and_override(self):
        ctx = _Ctx()
        fake_img = types.SimpleNamespace(
            GRANDDUEL=types.SimpleNamespace(value={'berserker': None, 'saber': None}))
        with patch('common.image.IMG', fake_img):
            self.assertEqual(nav._grand_quest(ctx, None), 'berserker')
            self.assertEqual(nav._grand_quest(ctx, 'saber'), 'saber')
            with self.assertRaises(ApiError) as cm:
                nav._grand_quest(ctx, '不存在')
        self.assertEqual(cm.exception.code, VALIDATION)
        self.assertIn('allowed', cm.exception.detail)

    def test_tools_forward_params(self):
        ctx = _Ctx()
        fake = _fake_core()
        fake_img = types.SimpleNamespace(
            GRANDDUEL=types.SimpleNamespace(value={'berserker': None, 'saber': None}))
        calls = {}

        def run(name, fn, **kwargs):
            calls[name] = kwargs
            return fn(**kwargs)

        with patch.dict(sys.modules, {'scripts.battle.core': fake}), \
                patch('common.image.IMG', fake_img), \
                patch.object(nav, '_device'), patch.object(nav, '_run', side_effect=run):
            home = nav._tool_navigate_home(ctx, timeout=10)
            ordeal = nav._tool_navigate_ordeal_call(ctx, quest='术棋子', timeout=20)
            grand = nav._tool_navigate_grand_duel(ctx, grand_quest='saber', timeout=30)

        self.assertEqual(calls['navigate_home'], {'timeout': 10})
        self.assertEqual(calls['navigate_ordeal_call'],
                         {'quest': '术棋子', 'timeout': 20})
        self.assertEqual(calls['navigate_grand_duel'],
                         {'grand_quest': 'saber', 'timeout': 30})
        self.assertEqual(home['op'], 'navigate_home')
        self.assertEqual(ordeal['quest'], '术棋子')
        self.assertEqual(grand['grand_quest'], 'saber')

    def test_navigation_error_becomes_internal(self):
        fake = _fake_core()

        def boom(**kw):
            raise fake.NavigationError('未找到Ordeal Call')

        with patch.dict(sys.modules, {'scripts.battle.core': fake}):
            with self.assertRaises(ApiError) as cm:
                nav._run('navigate_ordeal_call', boom, quest='冰火药', timeout=90)
        self.assertEqual(cm.exception.code, INTERNAL)
        self.assertEqual(cm.exception.detail['tool'], 'navigate_ordeal_call')

    def test_routes_have_state_gate_and_audit(self):
        from api import server
        for path in ('/navigate/home', '/navigate/ordeal_call', '/navigate/grand_duel'):
            route = next(r for r in server._ROUTES
                         if r[0] == 'POST' and r[1].fullmatch(path))
            self.assertTrue(route[2], path)
        self.assertIn('/navigate/', server._AUDIT_PREFIXES)


if __name__ == '__main__':
    unittest.main()
