# coding:utf-8
"""fgoAtlas 单元测试：FakeSession 模拟 HTTP，全离线验证缓存/熔断/限速/参数编码"""
import json
import os
import pathlib
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import requests

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

import scripts.voice.atlas as fgoAtlas  # noqa: E402
from scripts.voice.atlas import (AtlasClient, AtlasUnavailable, _Breaker, _Throttle)

SCRIPT_TXT = '＠マシュ\n全敵殲滅です。'
META = {'scriptId': '0100010320', 'scriptSizeBytes': None,
        'script': 'https://static.atlasacademy.io/JP/Script/01/0100010320.txt'}
META_SIZED = {**META, 'scriptSizeBytes': len(SCRIPT_TXT.encode('utf-8'))}
SCRIPT_TXT = '＠マシュ\n全敵殲滅です。'
WARS = [{'id': 100}, {'id': 101}]


class FakeResponse:
    def __init__(self, json_data=None, text='', status=200):
        self._json = json_data
        self.text = text
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f'HTTP {self.status_code}')

    def json(self):
        return self._json


class FakeSession:
    """按 URL 子串路由；每条路由按序出队，出尽则重复最后一个"""

    def __init__(self, routes: dict):
        self.routes = {k: list(v) for k, v in routes.items()}
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        for key, queue in self.routes.items():
            if key in url:
                resp = queue.pop(0) if len(queue) > 1 else queue[0]
                return resp
        raise AssertionError(f'no route for {url}')


def make_client(session, tmp, **kw):
    return AtlasClient(region='JP', cache_root=str(tmp), session=session,
                       throttle=_Throttle(0), breaker=_Breaker(3, 60), **kw)


class TestScriptText(unittest.TestCase):
    def test_download_then_cache_hit(self):
        session = FakeSession({'/script/0100010320': [FakeResponse(META)],
                               'static.atlasacademy.io': [FakeResponse(text=SCRIPT_TXT)]})
        with tempfile.TemporaryDirectory() as d:
            client = make_client(session, d)
            self.assertEqual(client.get_script_text('0100010320'), SCRIPT_TXT)
            self.assertEqual(len(session.calls), 2)      # meta + txt
            self.assertEqual(client.get_script_text('0100010320'), SCRIPT_TXT)
            self.assertEqual(len(session.calls), 2)      # 第二次全缓存命中

    def test_size_mismatch_triggers_redownload(self):
        session = FakeSession({'/script/0100010320': [FakeResponse(META_SIZED)],
                               'static.atlasacademy.io': [FakeResponse(text=SCRIPT_TXT)]})
        with tempfile.TemporaryDirectory() as d:
            client = make_client(session, d)
            # 预置过期缓存：旧内容与元数据大小不符 → 重下
            stale = pathlib.Path(d, 'JP', 'raw', '0100010320.txt')
            stale.parent.mkdir(parents=True)
            stale.write_text('短', encoding='utf-8')
            self.assertEqual(client.get_script_text('0100010320'), SCRIPT_TXT)
            self.assertEqual(len(session.calls), 2)      # meta + 重下 txt

    def test_meta_unavailable_with_cache(self):
        session = FakeSession({'/script/0100010320': [FakeResponse(status=500)],
                               'static.atlasacademy.io': [FakeResponse(text=SCRIPT_TXT)]})
        with tempfile.TemporaryDirectory() as d:
            client = make_client(session, d)
            with self.assertRaises(AtlasUnavailable):
                client.get_script_text('0100010320')     # 无缓存 + meta 失败 → 上抛
            # 预置缓存后，meta 失败可降级用缓存原文（meta 请求失败计 1 次熔断）
            pathlib.Path(d, 'JP', 'raw', '0100010320.txt').write_text(SCRIPT_TXT, encoding='utf-8')
            self.assertEqual(client.get_script_text('0100010320'), SCRIPT_TXT)


class TestBreaker(unittest.TestCase):
    def test_open_after_consecutive_failures(self):
        session = FakeSession({'/script/x': [FakeResponse(status=500)]})
        with tempfile.TemporaryDirectory() as d:
            client = make_client(session, d)
            breaker = _Breaker(3, 60)
            client._breaker = breaker
            for _ in range(3):
                with self.assertRaises(AtlasUnavailable):
                    client._request('https://api.atlasacademy.io/nice/JP/script/x')
            calls_after_fail = len(session.calls)
            with self.assertRaisesRegex(AtlasUnavailable, '熔断'):
                client._request('https://api.atlasacademy.io/nice/JP/script/x')
            self.assertEqual(len(session.calls), calls_after_fail)   # 熔断期不再发请求
            breaker.record(True)                                     # 成功复位
            self.assertFalse(breaker.open)

    def test_success_resets_counter(self):
        breaker = _Breaker(3, 60)
        breaker.record(False)
        breaker.record(False)
        breaker.record(True)
        breaker.record(False)
        breaker.record(False)
        self.assertFalse(breaker.open)   # 未连续达到 3 次


class TestSearch(unittest.TestCase):
    def test_params_encoding(self):
        session = FakeSession({'/script/search': [FakeResponse([])]})
        with tempfile.TemporaryDirectory() as d:
            client = make_client(session, d)
            result = client.search_script('オルレアン', limit=5)
            self.assertEqual(result, [])
            url, params = session.calls[0]
            self.assertTrue(url.endswith('/nice/JP/script/search'))
            self.assertEqual(params, {'query': 'オルレアン', 'limit': 5})


    def test_meta_without_url_no_fallback(self):
        """§16.2：URL 一律取自 API 返回值——meta 缺 URL 时上抛，不自行拼接"""
        bad_meta = {'scriptId': '0100010320', 'scriptSizeBytes': None}
        session = FakeSession({'/script/0100010320': [FakeResponse(bad_meta)]})
        with tempfile.TemporaryDirectory() as d:
            client = make_client(session, d)
            with self.assertRaisesRegex(AtlasUnavailable, '缺少 txt URL'):
                client.get_script_text('0100010320')


class TestManifest(unittest.TestCase):
    def meta(self):
        # 真实 API 结构：quests[*].phaseScripts[*] = {phase, scripts: [{scriptId}]}
        return {'scriptId': '0100010320',
                'scriptSizeBytes': len(SCRIPT_TXT.encode('utf-8')),
                'script': 'https://static.atlasacademy.io/JP/Script/01/0100010320.txt',
                'quests': [{'name': 'q', 'type': 'main',
                            'phaseScripts': [{'phase': 1, 'scripts': [{'scriptId': '0100010320'}]},
                                             {'phase': 2, 'scripts': [{'scriptId': '0100010321'}]}]}]}

    def test_write_then_manifest_hit(self):
        session = FakeSession({'/script/0100010320': [FakeResponse(self.meta())],
                               'static.atlasacademy.io': [FakeResponse(text=SCRIPT_TXT)]})
        with tempfile.TemporaryDirectory() as d:
            client = make_client(session, d)
            parsed = client.get_parsed_script('0100010320')
            self.assertEqual([p.speaker for p in parsed.pages], ['マシュ'])
            self.assertEqual(len(session.calls), 2)          # meta + txt
            manifest = json.loads(pathlib.Path(
                d, 'JP', 'scripts', '0100010320.json').read_text(encoding='utf-8'))
            self.assertEqual(manifest['region'], 'JP')
            self.assertEqual(manifest['scriptSizeBytes'], len(SCRIPT_TXT.encode('utf-8')))
            self.assertEqual(manifest['siblingScriptIds'], ['0100010321'])
            self.assertEqual(manifest['nextScriptId'], '0100010321')   # phaseScripts 顺序下一本
            self.assertEqual(parsed.next_script_id, '0100010321')
            self.assertTrue(manifest['pages'])
            parsed2 = client.get_parsed_script('0100010320')  # 清单命中，零网络
            self.assertEqual([p.text for p in parsed2.pages], [p.text for p in parsed.pages])
            self.assertEqual(parsed2.next_script_id, '0100010321')
            self.assertEqual(len(session.calls), 2)

    def test_meta_unavailable_defers_manifest(self):
        """meta 不可用：解析可降级完成，但不写残缺清单（避免被永久放行）"""
        session = FakeSession({'/script/0100010320': [FakeResponse(status=500)]})
        with tempfile.TemporaryDirectory() as d:
            client = make_client(session, d)
            raw = pathlib.Path(d, 'JP', 'raw', '0100010320.txt')
            raw.parent.mkdir(parents=True)
            raw.write_text(SCRIPT_TXT, encoding='utf-8')
            parsed = client.get_parsed_script('0100010320')
            self.assertTrue(parsed.pages)                    # 降级解析成功
            self.assertFalse(pathlib.Path(d, 'JP', 'scripts', '0100010320.json').exists())
            self.assertEqual(len(session.calls), 3)          # 外层 + 内层重试 + 回读探测，均失败

    def test_stale_manifest_refetch(self):
        session = FakeSession({'/script/0100010320': [FakeResponse(self.meta())],
                               'static.atlasacademy.io': [FakeResponse(text=SCRIPT_TXT)]})
        with tempfile.TemporaryDirectory() as d:
            client = make_client(session, d)
            stale = pathlib.Path(d, 'JP', 'scripts', '0100010320.json')
            stale.parent.mkdir(parents=True)
            stale.write_text(json.dumps({'scriptId': '0100010320', 'scriptSizeBytes': 1,
                                         'pages': []}), encoding='utf-8')
            parsed = client.get_parsed_script('0100010320')
            self.assertTrue(parsed.pages)
            self.assertEqual(len(session.calls), 2)           # meta(校验) + txt 重下


class TestQuestMatch(unittest.TestCase):
    """关卡标题 → 任务索引 → 候选剧本（P4 直连锁定；索引自 nice_war 展平）"""

    WAR_DATA = [{'spots': [{'quests': [
        {'name': 'M星之旅 抓住悬赏对象！',
         'phaseScripts': [{'phase': 1, 'scripts': [{'scriptId': '9403350820'}]}]},
        {'name': '贞德的谜团',
         'phaseScripts': [{'scripts': [{'scriptId': '0100010310'}]}]},
        {'name': '无剧本任务'},
    ]}]}]

    def test_match_quests_with_daily_cache(self):
        session = FakeSession({'/export/JP/nice_war.json': [FakeResponse(self.WAR_DATA)]})
        with tempfile.TemporaryDirectory() as d:
            client = make_client(session, d)
            sids = client.match_quests('M星之旅抓住悬赏对象！')   # OCR 版无空格
            self.assertEqual(sids, [('9403350820', 'M星之旅 抓住悬赏对象！')])
            sids2 = client.match_quests('贞德的谜团')
            self.assertEqual(sids2, [('0100010310', '贞德的谜团')])
            self.assertEqual(len(session.calls), 1)               # 日缓存命中

    def test_match_quests_too_short(self):
        session = FakeSession({'/export/JP/nice_war.json': [FakeResponse(self.WAR_DATA)]})
        with tempfile.TemporaryDirectory() as d:
            client = make_client(session, d)
            self.assertEqual(client.match_quests('？1'), [])      # 过短不检索
            self.assertEqual(len(session.calls), 0)


class TestThrottle(unittest.TestCase):
    def test_interval_respected(self):
        throttle = _Throttle(0.05)
        start = time.monotonic()
        throttle.wait()
        throttle.wait()
        elapsed = time.monotonic() - start
        self.assertGreaterEqual(elapsed, 0.04)

    def test_zero_interval_no_wait(self):
        throttle = _Throttle(0)
        start = time.monotonic()
        throttle.wait()
        throttle.wait()
        self.assertLess(time.monotonic() - start, 0.04)


class TestCacheRootMigration(unittest.TestCase):
    """解析缓存统一到 cache/{region}（所有配置共用，不带配置名层级）"""

    def setUp(self):
        self._tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self._tmp, True)
        self.base = pathlib.Path(self._tmp, 'config')
        self.base.mkdir()

    def test_default_root_has_no_config_layer(self):
        self.assertEqual(fgoAtlas.default_cache_root(str(self.base)),
                         str(pathlib.Path(self._tmp, 'cache')))

    def test_migrates_old_named_layer_once(self):
        legacy = pathlib.Path(self._tmp, 'cache', 'atlas_cache')
        (legacy / 'CN' / 'raw').mkdir(parents=True)
        (legacy / 'CN' / 'raw' / '0100010320.txt').write_text('x', encoding='utf-8')
        new = fgoAtlas.migrate_cache_root(str(self.base))
        new_path = pathlib.Path(self._tmp, 'cache')
        self.assertEqual(new, str(new_path))
        self.assertTrue((new_path / 'CN' / 'raw' / '0100010320.txt').exists())
        self.assertFalse(legacy.exists())                              # 搬空后清理目录
        self.assertEqual(fgoAtlas.migrate_cache_root(str(self.base)), new)  # 幂等

    def test_config_file_in_old_cache_not_moved(self):
        legacy = pathlib.Path(self._tmp, 'cache', 'atlas_cache')
        (legacy / 'CN' / 'raw').mkdir(parents=True)
        (legacy / 'CN' / 'raw' / '0100010320.txt').write_text('x', encoding='utf-8')
        (legacy / 'config.json').write_text('{"Device": {}}', encoding='utf-8')
        new = fgoAtlas.migrate_cache_root(str(self.base))
        new_path = pathlib.Path(self._tmp, 'cache')
        self.assertEqual(new, str(new_path))
        self.assertTrue((new_path / 'CN' / 'raw' / '0100010320.txt').exists())
        self.assertFalse((new_path / 'CN' / 'config.json').exists())   # 配置不跟搬
        self.assertTrue((legacy / 'config.json').exists())             # 非空旧目录保留

    def test_migrates_config_located_cache_and_keeps_config(self):
        legacy = self.base / 'atlas_cache'
        (legacy / 'CN' / 'raw').mkdir(parents=True)
        (legacy / 'CN' / 'raw' / '0100010320.txt').write_text('x', encoding='utf-8')
        (legacy / 'config.json').write_text('{"Device": {}}', encoding='utf-8')
        new = fgoAtlas.migrate_cache_root(str(self.base))
        new_path = pathlib.Path(self._tmp, 'cache')
        self.assertEqual(new, str(new_path))
        self.assertTrue((new_path / 'CN' / 'raw' / '0100010320.txt').exists())
        self.assertFalse((legacy / 'CN').exists())            # 缓存产物搬走
        self.assertTrue((legacy / 'config.json').exists())    # 配置档留在原地

    def test_merge_keeps_existing_entries(self):
        legacy = pathlib.Path(self._tmp, 'cache', 'atlas_cache')
        new = pathlib.Path(self._tmp, 'cache')
        (legacy / 'CN' / 'raw').mkdir(parents=True)
        (legacy / 'CN' / 'raw' / 'a.txt').write_text('legacy', encoding='utf-8')
        (new / 'CN' / 'raw').mkdir(parents=True)
        (new / 'CN' / 'raw' / 'b.txt').write_text('new', encoding='utf-8')
        root = fgoAtlas.migrate_cache_root(str(self.base))
        self.assertEqual(root, str(new))
        self.assertTrue((new / 'CN' / 'raw' / 'b.txt').exists())    # 新目录已有条目不覆盖
        self.assertTrue((legacy / 'CN' / 'raw' / 'a.txt').exists())  # 不重复搬迁

    def test_empty_new_region_is_taken_over(self):
        legacy = pathlib.Path(self._tmp, 'cache', 'atlas_cache')
        new = pathlib.Path(self._tmp, 'cache')
        (legacy / 'CN' / 'raw').mkdir(parents=True)
        (legacy / 'CN' / 'raw' / 'a.txt').write_text('legacy', encoding='utf-8')
        (new / 'CN').mkdir(parents=True)                 # 新位置只有空占位目录
        root = fgoAtlas.migrate_cache_root(str(self.base))
        self.assertEqual(root, str(new))
        self.assertTrue((new / 'CN' / 'raw' / 'a.txt').exists())     # 旧缓存接管空目录
        self.assertFalse(legacy.exists())

    def test_failure_falls_back_to_legacy(self):
        legacy = pathlib.Path(self._tmp, 'cache', 'atlas_cache')
        (legacy / 'CN').mkdir(parents=True)
        with patch('scripts.voice.atlas.os.rename', side_effect=OSError('locked')):
            root = fgoAtlas.migrate_cache_root(str(self.base))
        self.assertEqual(root, str(legacy))                   # 回退旧路径继续读
        self.assertTrue((legacy / 'CN').is_dir())             # 未搬走

    def test_same_region_shared_by_all_configs(self):
        # 配置档位于 config/<name>/，缓存根只看 config 的父目录：与档名无关
        (self.base / 'profile_a').mkdir()
        (self.base / 'profile_b').mkdir()
        root = fgoAtlas.default_cache_root(str(self.base))
        self.assertEqual(root, str(pathlib.Path(self._tmp, 'cache')))
        a = AtlasClient(region='CN', cache_root=root, session=FakeSession({}),
                        throttle=_Throttle(0), breaker=_Breaker(3, 60))
        b = AtlasClient(region='CN', cache_root=root, session=FakeSession({}),
                        throttle=_Throttle(0), breaker=_Breaker(3, 60))
        self.assertEqual(a.cache_root, b.cache_root)
        self.assertEqual(a.cache_root, os.path.join(root, 'CN'))
        jp = AtlasClient(region='JP', cache_root=root, session=FakeSession({}),
                         throttle=_Throttle(0), breaker=_Breaker(3, 60))
        self.assertEqual(jp.cache_root, os.path.join(root, 'JP'))   # 不同 region 天然分开

    def test_env_override(self):
        with patch.dict(os.environ, {'MC_ATLAS_CACHE': self._tmp}), \
             patch.object(fgoAtlas, '_resolved_cache_root', None):
            self.assertEqual(fgoAtlas.get_cache_root(), self._tmp)

    def test_client_default_uses_resolved_root(self):
        with patch.object(fgoAtlas, '_resolved_cache_root', self._tmp):
            client = AtlasClient(region='JP', session=FakeSession({}),
                                 throttle=_Throttle(0), breaker=_Breaker(3, 60))
        self.assertEqual(client.cache_root, os.path.join(self._tmp, 'JP'))


if __name__ == '__main__':
    unittest.main()
