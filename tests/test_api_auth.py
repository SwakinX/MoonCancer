# coding: utf-8
"""多令牌鉴权：v1 兼容读取 / 令牌全权限 /
add_token / revoke_token / 重生成仅轮换主令牌 / 端口同步保留令牌。全离线。"""
import json
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

from api import auth                                                  # noqa: E402
from api.errors import UNAUTHORIZED, VALIDATION, ApiError              # noqa: E402

TOK_A = 'aa' * 24
TOK_B = 'bb' * 24


def _item(v):
    return types.SimpleNamespace(value=v)


class TestMultiTokenAuth(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(auth, '_config_dir', lambda: self.tmp.name)
        p.start()
        self.addCleanup(p.stop)

    def _write_raw(self, obj):
        with open(auth.config_path(), 'w', encoding='utf-8') as f:
            json.dump(obj, f)

    def test_v1_compat_read_and_auth(self):
        # v1 单令牌文件 → name=default 单条目；兼容键 token 指向主令牌
        self._write_raw({'token': TOK_A, 'port': 18765, 'scopes': ['observe']})
        data = auth.read_api_config()
        self.assertEqual(data['token'], TOK_A)
        self.assertEqual(data['tokens'][0]['name'], 'default')
        self.assertEqual(data['tokens'][0].get('scopes'), None)   # scopes 已废弃，忽略不报错
        self.assertEqual(auth.check_auth(f'Bearer {TOK_A}')['name'], 'default')
        with self.assertRaises(ApiError) as cm:                   # 未知令牌
            auth.check_auth('Bearer ' + 'cc' * 24)
        self.assertEqual(cm.exception.code, UNAUTHORIZED)

    def test_v2_multi_tokens_all_authorized(self):
        # 任一有效令牌拥有全部权限
        self._write_raw({'port': 18765, 'tokens': [
            {'name': 'default', 'token': TOK_A, 'scopes': ['observe']},
            {'name': 'pet', 'token': TOK_B, 'scopes': ['observe', 'navigate']},
        ]})
        self.assertEqual(auth.check_auth(f'Bearer {TOK_B}')['name'], 'pet')
        self.assertEqual(auth.check_auth(f'Bearer {TOK_A}')['name'], 'default')
        with self.assertRaises(ApiError) as cm:                 # 未知令牌
            auth.check_auth('Bearer ' + 'cc' * 24)
        self.assertEqual(cm.exception.code, UNAUTHORIZED)

    def test_add_and_revoke_token(self):
        auth.write_api_config(TOK_A, 18765)
        ent = auth.add_token('pet')
        self.assertNotIn('scopes', ent)
        self.assertEqual(auth.check_auth(f"Bearer {ent['token']}")['name'], 'pet')
        data = auth.read_api_config()
        self.assertEqual([e['name'] for e in data['tokens']], ['default', 'pet'])
        with self.assertRaises(ApiError) as cm:                 # 重名拒绝
            auth.add_token('pet')
        self.assertEqual(cm.exception.code, VALIDATION)
        self.assertTrue(auth.revoke_token('pet'))
        with self.assertRaises(ApiError) as cm:                 # 已删令牌 → 401
            auth.check_auth(f"Bearer {ent['token']}")
        self.assertEqual(cm.exception.code, UNAUTHORIZED)
        self.assertFalse(auth.revoke_token('ghost'))
        self.assertFalse(auth.revoke_token('default'))          # 最后一个令牌不可删

    def test_last_auth_name_thread_local(self):
        # 令牌名审计：check_auth 命中的令牌名按线程带回（server 动作日志消费）。
        # thread-local 跨用例存续（同线程先前用例可能已命中），不假设初始为 None
        self._write_raw({'port': 18765, 'tokens': [
            {'name': 'default', 'token': TOK_A},
            {'name': 'pet', 'token': TOK_B},
        ]})
        auth.check_auth(f'Bearer {TOK_B}')
        self.assertEqual(auth.last_auth_name(), 'pet')
        auth.check_auth(f'Bearer {TOK_A}')
        self.assertEqual(auth.last_auth_name(), 'default')
        with self.assertRaises(ApiError):                       # 401 不更新（防陈旧名）
            auth.check_auth('Bearer ' + 'ff' * 24)
        self.assertEqual(auth.last_auth_name(), 'default')

    def test_regenerate_rotates_primary_only(self):
        # 设置页"重新生成"只轮换主令牌；其余客户端令牌不受影响
        auth.write_api_config(TOK_A, 18765)
        ent = auth.add_token('pet')
        auth.regenerate_token()
        data = auth.read_api_config()
        self.assertNotEqual(data['token'], TOK_A)
        pet = [e for e in data['tokens'] if e['name'] == 'pet'][0]
        self.assertEqual(pet['token'], ent['token'])
        self.assertEqual(auth.check_auth(f"Bearer {ent['token']}")['name'], 'pet')

    def test_ensure_port_sync_preserves_tokens(self):
        # 端口同步（--port/设置页改端口）不得丢弃已配置的多令牌；v1 顺带迁移 v2
        self._write_raw({'token': TOK_A, 'port': 18765, 'scopes': ['observe']})
        ent = auth.add_token('pet')
        with mock.patch('common.config.cfgGUI',
                        types.SimpleNamespace(apiPort=_item(20000))):
            auth.ensure_api_config()                # set 缺失 → 回填失败被吞（设计如此）
        data = auth.read_api_config()
        self.assertEqual(data['port'], 20000)
        self.assertEqual([e['name'] for e in data['tokens']], ['default', 'pet'])
        self.assertEqual(auth.check_auth(f"Bearer {ent['token']}")['name'], 'pet')


if __name__ == '__main__':
    unittest.main()
