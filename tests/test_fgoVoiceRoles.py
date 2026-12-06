# coding: utf-8
"""内置配音表 resolver 单测（不依赖 GUI / 模拟器 / 网络）"""
import os
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

# roles.load 的路径约定是「运行时 cwd=app 目录」（../assets/...），其仓库根回退
# _SOURCE_PATH 在模块搬入 scripts/voice/（深度 +1）后指向包内 assets，均已失效；
# 测试（cwd=仓库根）经文档化的 MC_VOICE_ROLES 覆盖显式指向仓库配音表
_REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
os.environ.setdefault('MC_VOICE_ROLES',
                      str(_REPO_ROOT / 'assets' / 'config' / 'voice_roles.json'))

from scripts.voice import roles as vr  # noqa: E402
from common.const import ALLVOICE, DEFAULT_VOICE_KEY  # noqa: E402

VOICES = tuple(sorted(ALLVOICE))
TABLE = vr.default()


def resolve(name, ui=None, cache=None):
    return vr.resolve(name, ui or {}, TABLE, cache if cache is not None else {},
                      VOICES, DEFAULT_VOICE_KEY)


class CanonicalTest(unittest.TestCase):
    def test_variants(self):
        for raw in ('希翁2', '希翁_cutin', '演出用_希翁', 'B：希翁？'):
            self.assertEqual(vr.canonical(raw), '希翁', raw)
        self.assertEqual(vr.canonical('I：迦摩'), '迦摩')
        self.assertEqual(vr.canonical('拉妮－Ｒ'), '拉妮-R')
        self.assertEqual(vr.canonical('拉妮－Ｒ们'), '拉妮-R')

    def test_labels(self):
        self.assertEqual(vr.canonical('？？？'), '？？？')
        self.assertEqual(vr.canonical('D：？？？'), '？？？')
        self.assertEqual(vr.canonical('龙套们'), '龙套')


class ResolveTest(unittest.TestCase):
    def test_same_voice_for_variants(self):
        base = resolve('希翁')[0]
        for raw in ('希翁2', '希翁_cutin', '演出用_希翁', 'B：希翁？'):
            self.assertEqual(resolve(raw)[0], base, raw)
        self.assertEqual(resolve('拉妮－Ｒ')[0], '幼男声音，童稚')
        self.assertEqual(resolve('拉妮－Ｒ们')[0], '幼男声音，童稚')

    def test_ui_exact_first(self):
        ui = {'希翁': '成男声音，沉稳', '希翁2': '幼男声音，童稚'}
        self.assertEqual(resolve('希翁2', ui)[0], '幼男声音，童稚')

    def test_ui_canonical_before_builtin(self):
        ui = {'希翁': '成男声音，沉稳'}
        self.assertEqual(resolve('希翁2', ui)[0], '成男声音，沉稳')

    def test_ui_canonical_prefers_standard_spelling(self):
        ui = {'拉妮－Ｒ': '成男声音，沉稳', '拉妮-R': '幼男声音，童稚'}
        self.assertEqual(resolve('拉妮－Ｒ们', ui)[0], '幼男声音，童稚')

    def test_empty_ui_falls_to_builtin(self):
        self.assertEqual(resolve('希翁', {})[0], '台湾女声，轻快')
        self.assertEqual(resolve('玛修', {})[0], '少女声音，甜美')

    def test_labels_fixed(self):
        self.assertEqual(resolve('御主')[0], '成男声音，沉稳')
        self.assertEqual(resolve('旁白')[0], '成女声音，自然')
        self.assertEqual(resolve('？？？')[0], '台湾女声，轻快')
        self.assertEqual(resolve('D：？？？')[0], '台湾女声，轻快')
        self.assertEqual(resolve('记录者')[0], '成男声音，温和')
        self.assertEqual(resolve('广播语音')[0], '台湾女声，轻快')
        self.assertEqual(resolve('龙套们')[0], '成男声音，温和')

    def test_combined_name_uses_first_role(self):
        self.assertEqual(resolve('戈尔德鲁夫＆工作人员')[0], resolve('戈尔德鲁夫')[0])

    def test_alias_merged(self):
        self.assertEqual(resolve('铃鹿御前')[0], resolve('铃鹿')[0])

    def test_unknown_deterministic(self):
        name = '表外角色甲'
        self.assertNotIn(vr.canonical(name), TABLE.roles)
        first = resolve(name)
        second = resolve(name)
        self.assertTrue(first[1])
        self.assertTrue(second[1])
        self.assertEqual(first, second)          # 跨实例稳定（无进程缓存也一致）
        self.assertIn(first[0], VOICES)

    def test_process_cache(self):
        cache = {}
        first = resolve('表外角色乙', cache=cache)
        second = resolve('表外角色乙', cache=cache)
        self.assertTrue(first[1])
        self.assertFalse(second[1])
        self.assertEqual(first[0], second[0])

    def test_empty_role(self):
        self.assertEqual(resolve('')[0], DEFAULT_VOICE_KEY)
        self.assertFalse(resolve('')[1])


class CachePathTest(unittest.TestCase):
    def test_tts_cache_under_cache(self):
        from scripts.voice.atlas import AtlasClient, TTS_CACHE_ROOT
        client = AtlasClient('CN', cache_root=tempfile.gettempdir())   # 显式根：不触发真实目录搬迁
        # TTS_CACHE_ROOT 即 cache/tts 基目录（区域目录直接挂其下，无中间 tts 层）
        self.assertEqual(client.tts_cache_root, os.path.join(TTS_CACHE_ROOT, 'CN'))


if __name__ == '__main__':
    unittest.main()
