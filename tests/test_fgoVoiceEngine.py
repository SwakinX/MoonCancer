# coding:utf-8
"""fgoVoiceEngine 单元测试：合成打桩，验证缓存持久化/预合成队列/打断/换节丢弃"""
import pathlib
import os
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

# roles.load 的路径约定是「运行时 cwd=app 目录」，仓库根回退在模块搬入 scripts/voice/
# （深度 +1）后指向包内 assets，均已失效；本模块自包含地经 MC_VOICE_ROLES 指向仓库配音表，
# 使 roles.default() 在任何收集顺序下都加载真实表（test_fgoVoiceRoles 亦有同款设置）
os.environ.setdefault('MC_VOICE_ROLES',
                      str(pathlib.Path(__file__).resolve().parents[1] / 'assets' / 'config' / 'voice_roles.json'))

from test_fgoAtlas import FakeSession  # noqa: E402
from test_fgoAligner import (NB_PAGES, RAW, RAW_BRANCH, RAW_NB,  # noqa: E402
                             SID, make_aligner, make_routes, ocr_page, PAGES)

from scripts.voice.aligner import AtlasAligner  # noqa: E402
import scripts.voice.atlas as fgoAtlas  # noqa: E402
from scripts.voice.atlas import AtlasClient, _Breaker, _Throttle  # noqa: E402
from scripts.voice.engine import VoiceEngine, audio_key  # noqa: E402
from scripts.voice.script_parser import option_spoken, parse_script  # noqa: E402

_TTS_CACHE_ROOT = fgoAtlas.TTS_CACHE_ROOT


def tearDownModule():
    """还原配音缓存根，避免影响后续测试模块（如 test_fgoVoiceRoles 的路径断言）"""
    fgoAtlas.TTS_CACHE_ROOT = _TTS_CACHE_ROOT


def make_engine(tmp, session=None, stop=None):
    # 配音缓存根随临时目录隔离：TTS_CACHE_ROOT 即 cache/tts 基目录（区域挂其下）
    fgoAtlas.TTS_CACHE_ROOT = str(pathlib.Path(tmp) / 'cache' / 'tts')
    session = session or FakeSession(make_routes())
    client = AtlasClient(region='JP', cache_root=str(tmp), session=session,
                         throttle=_Throttle(0), breaker=_Breaker(3, 60))
    engine = VoiceEngine(client, resolver=lambda s: f'v-{s}',
                         stop_event=stop or threading.Event(), rate_provider=lambda: 0)
    engine._synthesize = lambda voice, text, rate: f'{voice}|{text}'.encode('utf-8')
    return engine, session


def wait_queue_drained(engine, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if engine._queue.empty() and not engine._queued:
            time.sleep(0.05)     # 留出落盘时间
            return True
        time.sleep(0.02)
    return False


class TestAudioKey(unittest.TestCase):
    def test_key_semantics(self):
        self.assertEqual(audio_key('v', 0, '你好 世界'), audio_key('v', 0, '你好世界'))  # 归一化
        self.assertNotEqual(audio_key('v', 0, '文本'), audio_key('w', 0, '文本'))        # voice 进 key
        self.assertNotEqual(audio_key('v', 0, '文本'), audio_key('v', 20, '文本'))       # rate 进 key
        self.assertEqual(audio_key('v', 0, '文本'), audio_key('v', 0, '文本'))           # 语速相同即复用
        self.assertEqual(len(audio_key('v', 0, '文本')), 40)                             # sha1 hex


class TestCache(unittest.TestCase):
    def test_miss_store_hit(self):
        with tempfile.TemporaryDirectory() as d:
            engine, _ = make_engine(d)
            key, voice, data = engine.get_audio('玛修', '第一句话')
            self.assertIsNone(data)
            self.assertEqual(voice, 'v-玛修')
            engine.store(key, b'AUDIO')
            self.assertEqual(engine.get_audio('玛修', '第一句话')[2], b'AUDIO')  # 内存命中

    def test_disk_persistence_across_instances(self):
        """跨会话复用（§16.6）：磁盘为唯一事实源，新实例直接命中"""
        with tempfile.TemporaryDirectory() as d:
            engine, _ = make_engine(d)
            key, _, _ = engine.get_audio('玛修', '第一句话')
            engine.store(key, b'AUDIO')
            engine2, _ = make_engine(d)
            self.assertEqual(engine2.get_audio('玛修', '第一句话')[2], b'AUDIO')
            self.assertTrue(pathlib.Path(d, 'cache', 'tts', 'JP', f'{key}.mp3').exists())


class TestPrefetch(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.engine, self.session = make_engine(self._tmp.name)

    def test_fast_forward_replaces_pending_prefetch(self):
        started, release, done = threading.Event(), threading.Event(), threading.Event()
        calls = []

        def prepare(sid, page, master):
            calls.append(page)
            if page == 0:
                started.set()
                release.wait(3)
            else:
                done.set()

        self.engine.ensure_section = prepare
        try:
            self.engine.request_section(SID, 0, '御主')
            self.assertTrue(started.wait(2))
            self.engine.request_section(SID, 3, '御主')
            self.engine.request_section(SID, 7, '御主')
            release.set()
            self.assertTrue(done.wait(2))
            self.assertEqual(calls, [0, 7])
        finally:
            release.set()
            self.engine.close()

    def test_symbol_pages_never_enqueued(self):
        for option, text in [(False, '……？！'), (True, '？1：……')]:
            page = SimpleNamespace(text=text, is_option=option)
            self.assertEqual(self.engine._enqueue_page(page, SimpleNamespace(master_name='御主')), 0)
        self.assertTrue(self.engine._queue.empty())

    def test_ensure_section_synth_and_reuse(self):
        """锁定确认 → 顺序推进至选项块：入队正文+全部选项文本即停；再次确认零入队"""
        queued = self.engine.ensure_section(SID, 1)
        expect = PAGES[2:6]      # 页 2/3 正文 + 块内选项页 4/5，遇分支停
        self.assertEqual(queued, len(expect))
        self.assertTrue(wait_queue_drained(self.engine))
        for p in expect:
            text = option_spoken(p.text) if p.is_option else p.text
            key = audio_key(f'v-{p.speaker}', 0, text)
            self.assertTrue(pathlib.Path(self._tmp.name, 'cache', 'tts', 'JP', f'{key}.mp3').exists())
        self.assertEqual(self.engine.ensure_section(SID, 1), 0)   # 已全部缓存

    def test_branch_path_resume_after_choice(self):
        """路径推进：停在选项块前不入队分支正文；分支确定后从汇合点续建到末页，
        到 [end] 且存在下一本时继续续建下一本第 0 页"""
        self.assertEqual(self.engine.ensure_section(SID, 1), len(PAGES[2:6]))
        # 选择确定（两分支均无内联正文 → after=6），从第 6 页继续推进 + 跨本续建
        self.assertEqual(self.engine.ensure_section(SID, 5),
                         len(PAGES[6:]) + len(NB_PAGES))
        self.assertTrue(wait_queue_drained(self.engine))
        self.assertEqual(self.engine._queue.qsize(), 0)

    def test_branch_confirm_skips_unselected_body(self):
        """分支确认后只补该分支正文：未选分支页不再入队"""
        script = parse_script('br', RAW_BRANCH)
        engine, _ = make_engine(self._tmp.name)
        with patch.object(engine, '_ensure_worker', lambda: None), \
             patch.object(engine, '_work'), \
             patch.object(engine._client, 'get_parsed_script', return_value=script):
            self.assertEqual(engine.ensure_section('br', 0), 2)    # 两条选项文本
            self.assertEqual(engine.ensure_section('br', 2), 2)    # 分支一正文 + 汇合页
            texts = [engine._queue.get_nowait()[1]
                     for _ in range(engine._queue.qsize())]
        self.assertIn(script.pages[3].text, texts)
        self.assertIn(script.pages[6].text, texts)
        self.assertNotIn(script.pages[5].text, texts)              # 未选分支二

    def test_end_of_script_enqueues_next_book(self):
        """跨本：当前本到末页 → 主动续建下一本第 0 页（只前进一本）"""
        first = parse_script('a', RAW_NB)
        first.next_script_id = 'b'
        second = parse_script('b', RAW)
        engine, _ = make_engine(self._tmp.name)
        with patch.object(engine, '_ensure_worker', lambda: None), \
             patch.object(engine, '_work'), \
             patch.object(engine._client, 'get_parsed_script',
                          side_effect={'a': first, 'b': second}.get):
            queued = engine.ensure_section('a', -1)
            self.assertEqual(queued, len(NB_PAGES) + len(PAGES[:6]))
            self.assertEqual(engine._section_id, 'b')
            self.assertEqual(engine._queue.qsize(), queued)        # 无 worker，队列可观察

    def test_jump_reensure_only_missing(self):
        """扩窗重确认（§16.7）：已缓存页跳过，缺失页补建"""
        self.engine.ensure_section(SID, 1)
        self.assertTrue(wait_queue_drained(self.engine))
        # 新实例清空内存缓存，仅删一个磁盘文件模拟缺失
        engine2, _ = make_engine(self._tmp.name)
        victim = audio_key(f'v-{PAGES[3].speaker}', 0, PAGES[3].text)
        pathlib.Path(self._tmp.name, 'cache', 'tts', 'JP', f'{victim}.mp3').unlink()
        self.assertEqual(engine2.ensure_section(SID, 1), 1)
        self.assertTrue(wait_queue_drained(engine2))
        self.assertTrue(pathlib.Path(self._tmp.name, 'cache', 'tts', 'JP', f'{victim}.mp3').exists())

    def test_stop_event_discards_queue(self):
        """打断（§16.6）：eisyouStop 置位 → worker 停止合成并丢弃队列"""
        stop = threading.Event()
        engine, _ = make_engine(self._tmp.name, stop=stop)
        stop.set()
        engine.ensure_section(SID, 1)
        self.assertTrue(wait_queue_drained(engine))
        self.assertFalse(list(pathlib.Path(self._tmp.name, 'cache', 'tts', 'JP').glob('*.mp3')))

    def test_section_switch_discards_old(self):
        """换剧本：旧节队列丢弃，不为已离开的剧本浪费合成"""
        engine, _ = make_engine(self._tmp.name)
        with patch.object(engine, '_ensure_worker', lambda: None), \
             patch.object(engine, '_work'):               # 不启动 worker，队列可观察
            engine.ensure_section(SID, 1)
            self.assertEqual(engine._queue.qsize(), len(PAGES[2:6]))  # 停在首个选项块
            engine.ensure_section('0100010401', 0)
            self.assertEqual(engine._queue.qsize(), len(NB_PAGES) - 1)  # 仅剩新节剩余页
            self.assertEqual(engine._section_id, '0100010401')


class TestLockedNow(unittest.TestCase):
    def test_locked_now_only_on_lock(self):
        """locked_now 仅在锁定确认那页为真（触发 ensure_section），jumped 页为假"""
        with tempfile.TemporaryDirectory() as d:
            al = AtlasAligner(AtlasClient(region='JP', cache_root=str(d),
                                          session=FakeSession(make_routes()),
                                          throttle=_Throttle(0), breaker=_Breaker(3, 60)),
                              background=False)   # 内联检索，锁定语义可确定性断言
            al.feed(*ocr_page(PAGES[1]))
            res = al.feed(*ocr_page(PAGES[2]))
            self.assertTrue(res.locked and res.locked_now)
            res2 = al.feed(*ocr_page(PAGES[3]))
            self.assertTrue(res2.locked and not res2.locked_now and not res2.jumped)
            res3 = al.feed(*ocr_page(PAGES[7]))           # 快进
            self.assertTrue(res3.jumped and not res3.locked_now)


class TestPlotReaderPreset(unittest.TestCase):
    """fgoTTS.edge_play 三态契约：命中直播 / 锁定未命中合成回填 / UNLOCKED 不回填"""

    def setUp(self):
        import numpy as np
        self.np = np
        from scripts.voice.tts import PlotReader, eisyouStop
        self.reader = PlotReader.get_instance()
        # 真实调用方都会传入 role；测试显式置空表（生疏角色走随机分配+signal，已 mock）
        self.reader.update_params(rate=0, volume=10, role={})
        # UNLOCKED 路径的 get_or_assign_voice 会经 _write_roles 回写 gui.json：桩掉防污染真实配置
        gui_set_stub = patch('scripts.voice.tts.gui_set')
        gui_set_stub.start()
        self.addCleanup(gui_set_stub.stop)
        self.reader._eisyou_active = False
        eisyouStop.clear()
        self.eisyouStop = eisyouStop

    def tearDown(self):
        self.reader._engine = None
        self.reader._aligner = None
        self.eisyouStop.clear()

    def _run(self, preset, atlas_enabled=True, engine=None):
        import asyncio
        from contextlib import ExitStack
        from types import SimpleNamespace
        from common.config import cfgGUI

        constructed = []

        class FakeComm:
            def __init__(self, **kw):
                constructed.append(kw)

            async def stream(self):
                yield {'type': 'audio', 'data': b'FAKE'}

        fake_sf = SimpleNamespace(read=lambda f, dtype=None: (self.np.zeros(8, dtype='float32'), 24000))
        fake_sd = SimpleNamespace(play=Mock(), wait=lambda: None)
        self.constructed = constructed
        self.sd_play = fake_sd.play
        with ExitStack() as stack:
            for p in (patch('scripts.voice.tts.Communicate', FakeComm),
                      patch('scripts.voice.tts.sf', fake_sf),
                      patch('scripts.voice.tts.sd', fake_sd),
                      patch('scripts.voice.tts.schedule', SimpleNamespace(sleep=lambda s: None)),
                      patch('scripts.voice.tts.signal',
                            SimpleNamespace(logText=Mock(), roleUpdated=Mock())),
                      patch.object(cfgGUI, 'atlasEnabled', SimpleNamespace(value=atlas_enabled))):
                stack.enter_context(p)
            asyncio.run(self.reader.edge_play('玛修', '文本', preset))

    def test_hit_plays_without_synth(self):
        self._run(('K1', 'voiceX', b'RIFFDATA'))
        self.assertEqual(self.constructed, [])          # 不合成
        self.assertEqual(self.sd_play.call_count, 1)    # 直接播放

    def test_miss_synths_with_preset_voice_and_backfills(self):
        engine = SimpleNamespace(store=Mock())
        self.reader._engine = engine
        self._run(('K2', 'voiceY', None))
        self.assertEqual(len(self.constructed), 1)
        self.assertEqual(self.constructed[0]['voice'], 'voiceY')     # 按预定 voice 合成
        self.assertEqual(set(self.constructed[0]), {'text', 'voice', 'rate', 'volume'})
        self.assertEqual(self.constructed[0]['rate'], '+0%')         # 语速取当前配置值
        engine.store.assert_called_once_with('K2', b'FAKE')          # 回填

    def test_unlocked_path_never_backfills(self):
        """UNLOCKED 现状路径：不入缓存（避免 OCR 误识污染持久缓存，§16.6）"""
        engine = SimpleNamespace(store=Mock())
        self.reader._engine = engine
        self._run(None)
        self.assertEqual(len(self.constructed), 1)      # 照常合成
        engine.store.assert_not_called()                # 不回填


class TestRegionResolve(unittest.TestCase):
    """region 取自 cfg 代理（任务上下文配置 → UI 配置），非 GUIConfig（真机回归）"""

    def setUp(self):
        from scripts.voice.tts import PlotReader
        self.reader = PlotReader.get_instance()
        self.reader.update_params(rate=0, volume=10, role={})
        self.reader._aligner = None
        self.reader._engine = None

    def tearDown(self):
        self.reader._aligner = None
        self.reader._engine = None
        self.reader._voice_ctx = None

    def test_voice_logging_follows_launch_context_even_in_same_region(self):
        import io
        import logging
        from common.logger import CommonLogFilter, ContextMatchFilter, ContextTagFilter
        from scripts.task.context import TaskContext, run_in_ctx
        from scripts.voice import tts

        outputs = {}
        for name in ('', '活动', '小号'):
            outputs[name] = io.StringIO()
            handler = logging.StreamHandler(outputs[name])
            handler.addFilter(ContextTagFilter())
            handler.addFilter(ContextMatchFilter(name) if name else CommonLogFilter())
            logging.root.addHandler(handler)
            self.addCleanup(logging.root.removeHandler, handler)

        def exercise():
            aligner = self.reader._get_aligner()
            engine = self.reader._engine
            tts._log_dialogue('观测装置', '测试台词')
            with patch.object(aligner, '_job_loop', lambda: tts.logger.info('测试检索')), \
                    patch.object(engine, '_work', lambda: tts.logger.info('测试合成')):
                aligner._ensure_job_worker()
                engine._ensure_worker()
                aligner._job_thread.join(2)
                engine._thread.join(2)
            return aligner

        with patch.object(tts, 'signal', Mock()), patch.object(
                tts, 'cfg_proxy', SimpleNamespace(region=SimpleNamespace(value='CN'))):
            previous = None
            for name in ('活动', '小号'):
                ctx = object.__new__(TaskContext)
                ctx.name = name
                current = run_in_ctx(ctx, exercise)()
                self.assertIsNot(current, previous)
                previous = current
        for name, output in outputs.items():
            for message in ('观测装置: 测试台词', '测试检索', '测试合成'):
                self.assertEqual(output.getvalue().count(message), int(bool(name)), name)

    def test_aligner_region_from_cfg_proxy(self):
        from unittest.mock import patch
        import scripts.voice.tts as tts
        fake_cfg = SimpleNamespace(region=SimpleNamespace(value='JP'))
        with patch.object(tts, 'cfg_proxy', fake_cfg):
            al = self.reader._get_aligner()
            self.assertEqual(al.region, 'JP')
            self.assertIs(self.reader._get_aligner(), al)      # 同服区复用
            fake_cfg.region = SimpleNamespace(value='CN')
            al3 = self.reader._get_aligner()
            self.assertEqual(al3.region, 'CN')                 # 切服区重建
            self.assertIsNot(al3, al)


class TestDialogueDedup(unittest.TestCase):
    """屏幕未翻页时同一句不重复朗读（真机回归：触摸未生效/动画未完即重 OCR）"""

    def setUp(self):
        from scripts.voice.tts import PlotReader
        self.reader = PlotReader.get_instance()
        self.reader.update_params(rate=0, volume=10, role={})
        self.reader._eisyou_active = False
        self.reader.reset_read_state()
        self.reads = []
        self.aligns = []
        self.sleeps = []
        self.reader.read = lambda role, text, preset=None: self.reads.append((role, text))
        self.reader.read_option = lambda role, text: self.reads.append((role, text))
        self.reader._align = lambda name, txt: self.aligns.append((name, txt))
        self.reader._aligner = None
        self.reader._engine = None
        self.state = {'name': '玛修', 'txt': '第一句台词内容'}
        from types import SimpleNamespace

        def lines():
            return self.state.get('lines') or [self.state['txt']]

        def bars():
            return [244 + 125 * i for i in range(len(lines()))]

        def rect(area):
            w, h = 1280, 720
            x1, y1, x2, y2 = area
            return (x1 * w, y1 * h, x2 * w, y2 * h)

        def ocr_coordinate(area, refresh=False, padding=0):
            _, y1, _, _ = rect(area)
            return [(line, (0, b - y1)) for line, b in zip(lines(), bars())]

        def fake_detect(*a, **k):
            return SimpleNamespace(
                _ocrSingleText=lambda r, refresh=False: self.state['name'],
                _ocrText=lambda r, refresh=False: self.state['txt'],
            )

        fake_detect.cache = SimpleNamespace(
            _ocrText=lambda r, refresh=False: self.state['txt'],
            isDailogue=lambda refresh=False: True,
            optionBars=lambda refresh=False: bars(),
            _ocrCoordinate=ocr_coordinate,
            _rect=rect,
        )
        self._patches = [
            patch('scripts.voice.tts.Detect', fake_detect),
            patch('scripts.voice.tts.schedule', SimpleNamespace(sleep=self.sleeps.append)),
        ]
        for p in self._patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self._patches])

    def test_same_text_not_read_twice(self):
        self.reader.detectDailogue()
        self.assertEqual(len(self.reads), 1)
        self.assertEqual(len(self.aligns), 1)
        self.reader.detectDailogue()                      # 屏幕未翻页
        self.assertEqual(len(self.reads), 1)              # 不重复朗读
        self.assertEqual(self.sleeps, [0.1])              # 略等翻页动画
        self.assertEqual(len(self.aligns), 1)             # 对齐器也不重复喂

    def test_advance_then_read_next(self):
        self.reader.detectDailogue()
        self.state['txt'] = '第二句台词内容'
        self.reader.detectDailogue()
        self.assertEqual(len(self.reads), 2)

    def test_option_dedup_independent(self):
        self.state['txt'] = '选项一的内容'
        self.reader.detectOption()
        self.reader.detectOption()                        # 选项面板未变
        self.assertEqual(len(self.reads), 1)
        self.state['txt'] = '完全不同的新选项'   # 相似度视角下的新面板（非一字之差）
        self.reader.detectOption()
        self.assertEqual(len(self.reads), 2)
        # 对话与选项去重互不影响
        self.state['txt'] = '第一句台词内容'
        self.reader.detectDailogue()
        self.assertEqual(len(self.reads), 3)

    def test_symbol_options_logged_in_order_without_audio(self):
        self.state['lines'] = ['？1：……', '？2：出发']
        with patch('scripts.voice.tts.signal') as signal:
            self.reader.detectOption()
            self.reader.detectOption()
            self.assertEqual([call.args for call in signal.logText.emit.call_args_list],
                             [('御主', '？1：……'), ('御主', '？2：出发')])
        self.assertEqual(self.reads, [('御主', '出发')])

    def test_multi_line_options_all_read(self):
        """多行选项逐行都读，且剥离 ？n： 编号前缀（真机回归）"""
        self.state['lines'] = ['？1：立刻出发', '？2：再等等']
        self.reader.detectOption()
        self.assertEqual(self.reads, [('御主', '立刻出发'), ('御主', '再等等')])
        self.reader.detectOption()                        # 面板未变不重读
        self.assertEqual(len(self.reads), 2)
        self.state['lines'] = ['？1：立刻出发', '？2：再等等', '？3：叫醒学妹']
        self.reader.detectOption()
        self.assertEqual(self.reads[-1], ('御主', '叫醒学妹'))
        self.assertEqual(len(self.reads), 5)              # 三行全部读取

    def test_locked_option_reads_authority(self):
        """锁定时读权威选项页（多行都读、剥编号前缀），OCR 杂字（如「口」）不读"""
        fake_pages = [SimpleNamespace(speaker='御主', text='？1：立刻出发'),
                      SimpleNamespace(speaker='御主', text='？2：再等等')]
        self.reader._aligner = SimpleNamespace(
            is_locked=True, option_pages=lambda limit=None: fake_pages)
        self.reader._engine = SimpleNamespace()       # _engine_ready 仅作开关+存在性判定
        self.state['lines'] = ['·(立刻出发', '口', '？2：再等等']
        self.reader.detectOption()
        self.assertEqual(self.reads, [('御主', '立刻出发'), ('御主', '再等等')])
        self.reader._aligner = None
        self.reader._engine = None

    def test_unlocked_single_char_garbage_read(self):
        """简化决策：不再按长度过滤，条内所有有文字行都读（含单字杂字）"""
        self.state['lines'] = ['口', '？1：有效选项内容']
        self.reader.detectOption()
        self.assertEqual(self.reads, [('御主', '口'), ('御主', '有效选项内容')])

    def test_option_authority_matching(self):
        """_option_authority：逐行匹配，只返回匹配上的权威文本；全不匹配回退 None"""
        fake_pages = [SimpleNamespace(speaker='御主', text='？1：立刻出发'),
                      SimpleNamespace(speaker='御主', text='？2：再等等')]
        self.reader._aligner = SimpleNamespace(
            is_locked=True, option_pages=lambda limit=None: fake_pages)
        self.reader._engine = SimpleNamespace()
        authority = self.reader._option_authority(['·(立刻出发', '口'], 2)
        self.assertEqual(authority, [('御主', '立刻出发')])   # 杂字「口」对不上，丢弃
        self.assertIsNone(self.reader._option_authority(['完全无关的面板', '口'], 2))
        self.reader._aligner = None
        self.reader._engine = None

    def test_option_never_feeds_aligner(self):
        """选项整板不入对齐器（多行拼接与单页字符流错配会误读，§16.7）"""
        self.state['lines'] = ['？1：立刻出发', '？2：再等等']
        self.reader.detectOption()
        self.assertEqual(self.aligns, [])


class TestPrefillAndBank(unittest.TestCase):
    """P4：配音表预填充数据源 / 本地角色名库 / 缓存清理 / 说话人集合"""

    def setUp(self):
        # test_canonical_role_via_bank 走 get_or_assign_voice → _remember_role 回写路径：
        # 桩掉 gui_set，防写真实 gui.json（断言只关心 resolver 返回值）
        gui_set_stub = patch('scripts.voice.tts.gui_set')
        gui_set_stub.start()
        self.addCleanup(gui_set_stub.stop)

    def test_speakers_after_lock(self):
        with tempfile.TemporaryDirectory() as d:
            al = make_aligner(FakeSession(make_routes()), d)
            self.assertEqual(al.speakers(), [])               # 未锁定
            al.feed(*ocr_page(PAGES[1]))
            al.feed(*ocr_page(PAGES[2]))
            self.assertEqual(al.speakers(), ['玛修', '达芬奇', '御主'])  # 去重保序

    def test_character_bank_roundtrip_and_lock_update(self):
        with tempfile.TemporaryDirectory() as d:
            session = FakeSession(make_routes())
            client = AtlasClient(region='JP', cache_root=str(d), session=session,
                                 throttle=_Throttle(0), breaker=_Breaker(3, 60))
            al = AtlasAligner(client, background=False)
            self.assertEqual(client.load_character_bank(), [])
            al.feed(*ocr_page(PAGES[1]))
            al.feed(*ocr_page(PAGES[2]))                      # 锁定 → charaSet 并入名库
            bank = client.load_character_bank()
            self.assertIn('玛修', bank)
            self.assertIn('达芬奇', bank)
            al2 = AtlasAligner(client, background=False)      # 新实例读盘（跨会话）
            self.assertIn('达芬奇', al2.name_bank())

    def test_engine_clear_cache(self):
        with tempfile.TemporaryDirectory() as d:
            engine, _ = make_engine(d)
            engine.ensure_section(SID, 0)                     # 无选项页全部入队
            self.assertTrue(wait_queue_drained(engine))
            before = len(list(pathlib.Path(d, 'cache', 'tts', 'JP').glob('*.mp3')))
            self.assertGreater(before, 0)
            count = engine.clear_cache()
            self.assertEqual(count, before)
            self.assertEqual(engine._mem, {})
            self.assertEqual(list(pathlib.Path(d, 'cache', 'tts', 'JP').glob('*.mp3')), [])

    def test_canonical_role_via_bank(self):
        """名库纠错：OCR 变体名（玛修K）→ 权威名（玛修）→ 配音表命中"""
        with tempfile.TemporaryDirectory() as d:
            session = FakeSession(make_routes())
            client = AtlasClient(region='JP', cache_root=str(d), session=session,
                                 throttle=_Throttle(0), breaker=_Breaker(3, 60))
            client.update_character_bank(['玛修'])
            al = AtlasAligner(client, background=False)
            from scripts.voice.tts import PlotReader
            reader = PlotReader.get_instance()
            reader.update_params(rate=0, volume=10, role={'玛修': '成女声音，自然'})
            reader._aligner = al
            try:
                self.assertEqual(reader.get_or_assign_voice('玛修K'),
                                 'zh-CN-XiaoxiaoNeural')
            finally:
                reader._aligner = None


class TestPrewarHint(unittest.TestCase):
    """进关钩子：Battle 空实现，Main 读标题直连（仅朗读模式，每关重置状态）"""

    def setUp(self):
        import scripts.battle.core as core
        self.core = core
        self.reader = Mock()
        self.addCleanup(lambda: [p.stop() for p in self._patches])

    def _run(self, cls, skip_plot, ap=40):
        from types import SimpleNamespace
        from unittest.mock import patch

        class FakeDetect:
            cache = SimpleNamespace(isQuestAP=lambda: ap,
                                    isTheWarehouseFull=lambda: False)

            def __init__(self, *a, **k):
                pass

            def isApEmpty(self):
                return False

            def isBattleTips(self):
                return False

        inst = object.__new__(cls)     # 跳过 __init__（依赖设备）
        inst._cfg = SimpleNamespace(skip_plot=SimpleNamespace(value=skip_plot))   # 进关钩子经 cfg.skip_plot 读取
        inst.questPos = 0
        self._patches = [
            patch.object(self.core, 'PlotReader',
                         SimpleNamespace(get_instance=lambda: self.reader)),
            patch.object(self.core, 'Detect', FakeDetect),
            patch.object(self.core, 'current_device', Mock()),
            patch.object(self.core, 'schedule', SimpleNamespace(sleep=Mock())),
        ]
        for p in self._patches:
            p.start()
        return inst.PrewarInspection()

    def test_main_hint_after_ap_recognized(self):
        self.assertTrue(self._run(self.core.Main, skip_plot=False) is True)
        self.reader.reset_read_state.assert_called_once()   # 每关重置去重/提示状态
        self.reader.try_quest_hint.assert_called_once()

    def test_main_skip_plot_no_hint(self):
        self.assertTrue(self._run(self.core.Main, skip_plot=True) is True)
        self.reader.reset_read_state.assert_not_called()
        self.reader.try_quest_hint.assert_not_called()

    def test_battle_never_hints(self):
        """Battle（日常本等）不读剧情：钩子为空实现"""
        self.assertTrue(self._run(self.core.Battle, skip_plot=False) is True)
        self.reader.reset_read_state.assert_not_called()
        self.reader.try_quest_hint.assert_not_called()

    def test_no_ap_no_hook(self):
        """AP 未识别到（弹窗不在屏）→ 钩子不触发"""
        self.assertTrue(self._run(self.core.Main, skip_plot=False, ap=None) is True)
        self.reader.reset_read_state.assert_not_called()
        self.reader.try_quest_hint.assert_not_called()


class TestDedupKey(unittest.TestCase):
    """去重键：锁定=页（同文本连页可读）/ 未锁定=角色+文本（不同角色同台词都读）"""

    def setUp(self):
        from scripts.voice.tts import PlotReader
        self.reader = PlotReader.get_instance()
        self.reader.update_params(rate=0, volume=10, role={})
        self.reader._eisyou_active = False
        self.reader.reset_read_state()
        self.reader._align = lambda name, txt: None   # 未锁定（无对齐结果）
        self.reader._aligner = None
        self.reader._engine = None
        self.reads = []
        self.reader.read = lambda role, text, preset=None: self.reads.append((role, text))
        self.state = {'name': '玛修', 'txt': '同一句台词'}
        from types import SimpleNamespace

        def fake_detect(*a, **k):
            return SimpleNamespace(
                _ocrSingleText=lambda r, refresh=False: self.state['name'],
                _ocrText=lambda r, refresh=False: self.state['txt'],
            )

        fake_detect.cache = SimpleNamespace(
            _ocrText=lambda r, refresh=False: self.state['txt'],
            isDailogue=lambda refresh=False: True,
        )
        self._patches = [
            patch('scripts.voice.tts.Detect', fake_detect),
            patch('scripts.voice.tts.schedule', SimpleNamespace(sleep=lambda s: None)),
        ]
        for p in self._patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self._patches])

    def test_same_text_diff_speaker_both_read(self):
        """不同角色说同一句台词：两次都读（去重键含角色）"""
        self.reader.detectDailogue()
        self.state['name'] = '达芬奇'
        self.reader.detectDailogue()
        self.assertEqual(self.reads, [('玛修', '同一句台词'), ('达芬奇', '同一句台词')])

    def test_locked_page_never_advances_on_timeout(self):
        """锁定：页号去重（同屏跳过）；未翻页时不能按游标强行推进"""
        from types import SimpleNamespace
        from unittest.mock import Mock
        page = SimpleNamespace(index=3, speaker='玛修', text='权威台词')
        res = SimpleNamespace(locked=True, script_id='S', page=page, speaker='玛修',
                              jumped=False, locked_now=False, progress=(4, 9),
                              unlocked_now=False)
        fake = SimpleNamespace(option_pages=lambda: [], mark_page_read=Mock(),
                               is_locked=True)
        fake.peek_same_page = lambda norm: fake.mark_page_read.call_count > 0  # 已读才同屏
        self.reader._aligner = fake
        self.reader._engine = SimpleNamespace()
        self.reader._align = lambda name, txt: res
        try:
            self.reader.detectDailogue()              # 首读
            self.assertEqual(len(self.reads), 1)
            fake.mark_page_read.assert_called_once_with('S', 3)
            self.reader.detectDailogue()              # 同屏（peek True）→ 跳过
            self.assertEqual(len(self.reads), 1)
            self.reader.detectDailogue()
            self.assertEqual(len(self.reads), 1)
        finally:
            self.reader._aligner = None
            self.reader._engine = None


class TestLogTextSingleLine(unittest.TestCase):
    """对话记录单行：Page.text 的 [r] 换行不得进入 logText（朗读文本保持原样）"""

    def setUp(self):
        from scripts.voice.tts import PlotReader
        self.reader = PlotReader.get_instance()
        self.reader.update_params(rate=0, volume=10, role={})
        self.reader.reset_read_state()
        self.reader._eisyou_active = False
        self.reader._aligner = None
        self.reader._engine = None
        self.reads, self.emits = [], []
        self._saved = {}

        def override(name, value):
            if name not in self._saved:
                self._saved[name] = (name in self.reader.__dict__, self.reader.__dict__.get(name))
            setattr(self.reader, name, value)
        self.override = override
        self.addCleanup(self._restore_overrides)
        self.override('read', lambda role, text, preset=None: self.reads.append((role, text)))

        self.state = {'name': '玛修', 'txt': '第一行\n第二行'}

        def fake_detect(*a, **k):
            return SimpleNamespace(
                _ocrSingleText=lambda r, refresh=False: self.state['name'],
                _ocrText=lambda r, refresh=False: self.state['txt'],
            )
        fake_detect.cache = SimpleNamespace(
            _ocrText=lambda r, refresh=False: self.state['txt'],
            isDailogue=lambda refresh=False: True,
        )
        log_text = Mock()
        log_text.emit.side_effect = lambda *a: self.emits.append(a)
        self._patches = [
            patch('scripts.voice.tts.Detect', fake_detect),
            patch('scripts.voice.tts.schedule', SimpleNamespace(sleep=lambda s: None)),
            patch('scripts.voice.tts.signal',
                  SimpleNamespace(ttsStatus=Mock(), ttsPage=Mock(), logText=log_text)),
        ]
        for p in self._patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self._patches])

    def _restore_overrides(self):
        for name, (had, value) in self._saved.items():
            if had:
                setattr(self.reader, name, value)
            else:
                self.reader.__dict__.pop(name, None)

    def test_locked_page_newline_removed_from_log(self):
        page = SimpleNamespace(index=0, speaker='玛修', text='第一行\n第二行')
        res = SimpleNamespace(locked=True, script_id='S', page=page, speaker='玛修',
                              jumped=False, locked_now=False, progress=(1, 3),
                              unlocked_now=False)
        aligner = SimpleNamespace(is_locked=True, peek_same_page=lambda norm: False,
                                  mark_page_read=Mock(), option_pages=lambda **k: [])
        self.override('_aligner', aligner)
        self.override('_align', lambda name, txt: res)
        self.reader.detectDailogue()
        self.assertEqual(self.emits, [('玛修', '第一行第二行')])      # 记录单行
        self.assertEqual(self.reads, [('玛修', '第一行\n第二行')])   # 朗读文本不变

    def test_identical_dialogue_after_option_is_read_again(self):
        self.override('_align', lambda name, txt: None)
        self.reader.detectDailogue()
        aligner = Mock()
        aligner.begin_branch.return_value = SimpleNamespace(locked=True, jumped=True, locked_now=False)
        self.override('_aligner', aligner)
        self.override('_click_block', SimpleNamespace(opts=[1, 2]))
        self.override('_click_bar', 0)
        self.reader._after_option_click()
        self.reader.detectDailogue()
        self.assertEqual(self.reads, [('玛修', self.state['txt'])] * 2)

    def test_punctuation_is_logged_once_per_distinct_line_without_alignment(self):
        align = Mock()
        self.override('_align', align)
        for text in ('……', '……', '？！', '   ', '——'):
            self.state['txt'] = text
            self.reader.detectDailogue()
        self.assertEqual(self.emits, [('玛修', '……'), ('玛修', '？！'), ('玛修', '——')])
        self.assertEqual(self.reads, [])
        align.assert_not_called()

    def test_ocr_fallback_newline_removed_from_log(self):
        self.override('_align', lambda name, txt: None)
        self.reader.detectDailogue()
        self.assertEqual(self.emits, [('玛修', '第一行第二行')])
        self.assertEqual(self.reads, [('玛修', '第一行\n第二行')])


class TestOptionLoopLiveness(unittest.TestCase):
    """选项分支活性：isOption 真 + 0 条 + 非对话框（残留条）不再让主循环无界停住"""

    def setUp(self):
        from scripts.voice.tts import PlotReader
        self.reader = PlotReader.get_instance()
        self.reader.update_params(rate=0, volume=10, role={})
        self.reader.reset_read_state()
        self.reader._aligner = None
        self.reader._engine = None
        self.reader._eisyou_active = False
        self.reads, self.touches = [], []
        # 单例上临时覆盖的属性统一登记并还原，避免污染后续测试类
        self._saved = {}

        def override(name, value):
            if name not in self._saved:
                self._saved[name] = (name in self.reader.__dict__, self.reader.__dict__.get(name))
            setattr(self.reader, name, value)
        self.override = override
        self.addCleanup(self._restore_overrides)
        self.override('read', lambda role, text, preset=None: self.reads.append((role, text)))

        class FakeDetect:
            cache = None
            option = True       # isOption：残留高亮条
            dialogue = False

            def isOption(self, refresh=False):
                return (209, 244) if self.option else False

            def isDailogue(self, refresh=False):
                return self.dialogue

            def __init__(self):
                import numpy as np
                self.im = np.zeros((720, 1280, 3), dtype=np.uint8)
                self.ocr_calls = 0

            def optionBars(self, refresh=False):
                return []       # 有 isOption 但没有任何条

            def _ocrCoordinate(self, rect, refresh=True, padding=20):
                self.ocr_calls += 1
                return []       # 也没有任何行

        self.detect = FakeDetect()
        FakeDetect.cache = self.detect
        factory = lambda *a, **k: self.detect
        factory.cache = self.detect
        self.dev = SimpleNamespace(touch=lambda pos, dur: self.touches.append(pos))
        self.override('_device', lambda: self.dev)
        self._patches = [
            patch('scripts.voice.tts.Detect', factory),
            patch('scripts.voice.tts.schedule', SimpleNamespace(sleep=lambda s: None)),
        ]
        for p in self._patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self._patches])

    def _restore_overrides(self):
        for name, (had, value) in self._saved.items():
            if had:
                setattr(self.reader, name, value)
            else:
                self.reader.__dict__.pop(name, None)

    def _run(self, n=1):
        for _ in range(n):
            self.reader.readDialogue()

    def test_confirmed_option_fixed_double_tap(self):
        """选项面板仍显示时补第二次点击"""
        self.override('detectOption', Mock(return_value=True))
        self._run(1)
        self.reader.detectOption.assert_called_once()
        self.assertEqual(self.touches, [(209, 244), (209, 244)])

    def test_empty_bars_confirms_and_double_taps_without_ocr(self):
        """无高亮条：跳过 OCR，直接确认并点击两次，不朗读"""
        self._run(1)
        self.assertEqual(self.touches, [(209, 244), (209, 244)])
        self.assertEqual(self.reads, [])
        self.assertEqual(self.detect.ocr_calls, 0)          # 快路径省掉整带 OCR

    def test_option_never_reads_old_dialogue_frame(self):
        self.override('detectDailogue', Mock())
        self.detect.dialogue = True
        self._run()
        self.reader.detectDailogue.assert_not_called()
        self.assertEqual(len(self.touches), 2)

    def test_no_second_tap_after_option_panel_disappears(self):
        def advance(pos, dur):
            self.touches.append(pos)
            self.detect.option = False
        self.dev.touch = advance
        self._run()
        self.assertEqual(len(self.touches), 1)


class TestOptionPanelFrameRegression(unittest.TestCase):
    """真机帧回归（0400020121 p0/p1 面板 → 锁定窗口已到 0400020120 末页）

    该帧实测：2 条高亮条 y=244/369、OCR 2 行绝对中心 y=215/339、
    与条中心差 -29/-30（≤ OPTION_ROW_TOL=36），几何全通过；
    锁定剧本 cursor 到末页时 option_pages 为空 → 降级 OCR 朗读并确认点击。
    """

    FRAME = pathlib.Path(__file__).resolve().parent / 'fixtures' / 'option_panel_0400020121_p0-p1.png'
    OCR_ROWS = [('(又有点晕了。)', (512, 43)), ('(总算是提供了援护', (468, 167))]
    FRAME_PUNCT = pathlib.Path(__file__).resolve().parent / 'fixtures' / 'option_panel_0400020121_p12.png'
    OCR_ROWS_PUNCT = [('……?', (512, 101))]

    @staticmethod
    def _ensure_templates():
        """测试从仓库根运行时 ASSETS_DIR 基准不对：按绝对路径重载模板（同名实例原地生效）"""
        import common.image as image
        if hasattr(image.IMG.BASE.value, 'OPTION'):
            return
        old = image.ASSETS_DIR
        image.ASSETS_DIR = str(pathlib.Path(__file__).resolve().parents[1] / 'assets' / 'images')
        try:
            image.reload_image_templates()
        finally:
            image.ASSETS_DIR = old

    def setUp(self):
        from scripts.detect.detector import XDetect
        from scripts.voice.tts import PlotReader
        self._ensure_templates()
        self._cache_before = getattr(XDetect._local, 'cache', None)
        self.addCleanup(lambda: setattr(XDetect._local, 'cache', self._cache_before))
        self.reader = PlotReader.get_instance()
        self.reader.reset_read_state()
        self.reader._engine = None
        self.reads = []
        self.reader.read_option = lambda speaker, text: self.reads.append((speaker, text))

    def _detect(self):
        import cv2
        import numpy as np
        from scripts.detect.detector import XDetectCN, XDetect
        img = cv2.imdecode(np.fromfile(str(self.FRAME), dtype=np.uint8), cv2.IMREAD_COLOR)
        d = object.__new__(XDetectCN)
        d.im = img
        d.ratio = 1.0
        d._ocrCoordinate = lambda rect, refresh=False, padding=0: list(self.OCR_ROWS)
        XDetect._local.cache = d
        return d

    def _detect_punct(self):
        import cv2
        import numpy as np
        from scripts.detect.detector import XDetectCN, XDetect
        img = cv2.imdecode(np.fromfile(str(self.FRAME_PUNCT), dtype=np.uint8), cv2.IMREAD_COLOR)
        d = object.__new__(XDetectCN)
        d.im = img
        d.ratio = 1.0
        d._ocrCoordinate = lambda rect, refresh=False, padding=0: list(self.OCR_ROWS_PUNCT)
        XDetect._local.cache = d
        return d

    def _aligner(self, pages):
        return SimpleNamespace(is_locked=True, option_pages=lambda limit=8: list(pages))

    @unittest.skipUnless(FRAME.exists(), '真机帧素材缺失')
    def test_frame_geometry_passes(self):
        from scripts.voice.tts import OPTION_OCR_AREA, OPTION_ROW_TOL, PlotReader
        d = self._detect()
        bars = d.optionBars(refresh=False)
        y1 = d._rect(OPTION_OCR_AREA)[1]
        rows = PlotReader._option_rows(list(self.OCR_ROWS), bars, y1)
        self.assertEqual(bars, [244, 369])
        self.assertEqual(rows, ['(又有点晕了。)', '(总算是提供了援护'])
        for y in (y1 + 43, y1 + 167):
            delta = min(abs(y - b) for b in bars)
            self.assertLessEqual(delta, OPTION_ROW_TOL)

    @unittest.skipUnless(FRAME.exists(), '真机帧素材缺失')
    def test_locked_window_exhausted_still_confirms(self):
        """锁定剧本窗口内已无选项页（跨章/末页）：照常确认并朗读，不再卡在选项分支"""
        self._detect()
        self.reader._aligner = self._aligner([])
        self.assertIsNone(self.reader._option_authority(['(又有点晕了。)', '(总算是提供了援护'], 2))
        self.reader.detectOption()
        self.assertEqual([t for _, t in self.reads], ['(又有点晕了。)', '(总算是提供了援护'])
        # 同一面板再次出现（日志里的"选项面板未变"）：不重读，但仍确认以放行点击
        self.reader.detectOption()
        self.assertEqual(len(self.reads), 2)

    @unittest.skipUnless(FRAME.exists(), '真机帧素材缺失')
    def test_locked_window_text_mismatch_falls_back_to_ocr(self):
        """锁定窗口内仍有选项页但对不上：降级为 OCR 原文现场朗读，照常确认点击"""
        pages = [SimpleNamespace(speaker='御主', text='？1：既然她有同伴遇袭，就该去救她们。'),
                 SimpleNamespace(speaker='御主', text='？2：我觉得还是等事态平息后再听她说明比较好。')]
        self._detect()
        self.reader._aligner = self._aligner(pages)
        self.assertIsNone(self.reader._option_authority(
            ['(又有点晕了。)', '(总算是提供了援护'], 2))
        self.reader.detectOption()
        self.assertEqual([t for _, t in self.reads], ['(又有点晕了。)', '(总算是提供了援护'])

    @unittest.skipUnless(FRAME.exists(), '真机帧素材缺失')
    def test_unchanged_panel_skips_read_but_confirms(self):
        """同面板不重复朗读，但仍返回确认以放行固定点击"""
        rows = ['(又有点晕了。)', '(总算是提供了援护']
        self._detect()
        self.reader._aligner = self._aligner([])
        self.reader._last_option_panel = list(rows)
        self.reader.detectOption()
        self.assertEqual(self.reads, [])

    @unittest.skipUnless(FRAME.exists(), '真机帧素材缺失')
    def test_locked_on_matching_block_reads_script_text(self):
        """锁定页正确时仍走剧本权威文本（第二条 OCR 截断也能补全）"""
        pages = [SimpleNamespace(speaker='御主', text='？1：（又有点晕了。）'),
                 SimpleNamespace(speaker='御主', text='？2：（总算是提供了援护……）')]
        self._detect()
        self.reader._aligner = self._aligner(pages)
        self.reader.detectOption()
        self.assertEqual([t for _, t in self.reads], ['（又有点晕了。）', '（总算是提供了援护……）'])

    @unittest.skipUnless(FRAME_PUNCT.exists(), '真机帧素材缺失')
    def test_punct_frame_geometry_passes(self):
        """纯标点帧：1 条高亮条 y=307，OCR 行绝对 y=273（差 -34，仍在 ±36 内）"""
        from scripts.voice.tts import OPTION_OCR_AREA, OPTION_ROW_TOL, PlotReader
        d = self._detect_punct()
        bars = d.optionBars(refresh=False)
        y1 = d._rect(OPTION_OCR_AREA)[1]
        rows = PlotReader._option_rows(list(self.OCR_ROWS_PUNCT), bars, y1)
        self.assertEqual(bars, [307])
        self.assertEqual(rows, ['……?'])
        self.assertLessEqual(abs(y1 + 101 - bars[0]), OPTION_ROW_TOL)

    @unittest.skipUnless(FRAME.exists(), '真机帧素材缺失')
    def test_empty_ocr_rows_confirms_without_read(self):
        """有条但整带 OCR 无行：直接确认点击，不朗读"""
        d = self._detect()
        d._ocrCoordinate = lambda rect, refresh=False, padding=0: []
        self.reader.detectOption()
        self.assertEqual(self.reads, [])

    @unittest.skipUnless(FRAME.exists(), '真机帧素材缺失')
    def test_geometry_filtered_rows_confirms_without_read(self):
        """有条有行但全部落在 ±36px 外：几何 0 行 → 直接确认点击，不朗读"""
        d = self._detect()
        d._ocrCoordinate = lambda rect, refresh=False, padding=0: [('远行', (512, 0))]
        self.reader.detectOption()
        self.assertEqual(self.reads, [])

    @unittest.skipUnless(FRAME_PUNCT.exists(), '真机帧素材缺失')
    def test_punct_frame_locked_confirms_without_read(self):
        """锁定 p12（剧本同样是纯标点）：行无文字 → 跳过匹配直接确认，不朗读"""
        page = SimpleNamespace(speaker='御主', text='？1：…………！？')
        self._detect_punct()
        self.reader._aligner = self._aligner([page])
        self.assertIsNone(self.reader._option_authority(['……?'], 1))   # 纯标点行不参与权威匹配
        self.reader.detectOption()
        self.assertEqual(self.reads, [])
        self.reader.detectOption()     # 面板未变：仍确认以放行点击
        self.assertEqual(self.reads, [])

    @unittest.skipUnless(FRAME_PUNCT.exists(), '真机帧素材缺失')
    def test_punct_frame_unlocked_confirms(self):
        """未锁定：无剧本可依，纯标点+条内几何放行（不朗读）"""
        self._detect_punct()
        self.reader._aligner = None
        self.reader.detectOption()
        self.assertEqual(self.reads, [])

    @unittest.skipUnless(FRAME_PUNCT.exists(), '真机帧素材缺失')
    def test_punct_frame_skips_matching_even_with_text_pages(self):
        """简化决策：行无文字时不看剧本，即使锁定页是普通文字也直接确认（不朗读）"""
        pages = [SimpleNamespace(speaker='御主', text='？1：既然她有同伴遇袭，就该去救她们。')]
        self._detect_punct()
        self.reader._aligner = self._aligner(pages)
        self.reader.detectOption()
        self.assertEqual(self.reads, [])

    @unittest.skipUnless(FRAME.exists(), '真机帧素材缺失')
    def test_frame_confirms_and_clicks(self):
        """末页帧走完整 readDialogue：确认后固定点击两次，并朗读 OCR 行"""
        d = self._detect()
        self.reader._aligner = self._aligner([])
        touches = []
        factory = lambda *a, **k: d
        factory.cache = d
        with patch.object(self.reader, '_device',
                          lambda: SimpleNamespace(touch=lambda pos, dur: touches.append(pos))), \
             patch('scripts.voice.tts.Detect', factory):
            self.reader.readDialogue()
        self.assertEqual(len(touches), 2)
        self.assertEqual([t for _, t in self.reads], ['(又有点晕了。)', '(总算是提供了援护'])

    @unittest.skipUnless(FRAME_PUNCT.exists(), '真机帧素材缺失')
    def test_punct_frame_confirms_and_clicks(self):
        """标点帧走完整 readDialogue：无文字行直接确认并点击两次，不朗读"""
        d = self._detect_punct()
        self.reader._aligner = None
        touches = []
        factory = lambda *a, **k: d
        factory.cache = d
        with patch.object(self.reader, '_device',
                          lambda: SimpleNamespace(touch=lambda pos, dur: touches.append(pos))), \
             patch('scripts.voice.tts.Detect', factory):
            self.reader.readDialogue()
        self.assertEqual(len(touches), 2)
        self.assertEqual(self.reads, [])

    @unittest.skipUnless(FRAME.exists(), '真机帧素材缺失')
    def test_single_char_row_read_without_length_filter(self):
        """简化决策：不再按去标点长度过滤，单字行也按 OCR 原文朗读"""
        d = self._detect()
        d._ocrCoordinate = lambda rect, refresh=False, padding=0: [
            ('口', (512, 43)), ('？1：有效选项内容', (468, 167))]
        self.reader._aligner = self._aligner([])
        self.reader.detectOption()
        self.assertEqual([t for _, t in self.reads], ['口', '有效选项内容'])

    @unittest.skipUnless(FRAME.exists(), '真机帧素材缺失')
    def test_authority_strips_punctuation_both_sides(self):
        """权威比对双方都去标点：剧本的「？1：……又是你？……」与 OCR 同形态可匹配"""
        page = SimpleNamespace(speaker='御主', text='？1：……又是你？……')
        self.reader._aligner = self._aligner([page])
        out = self.reader._option_authority(['……又是你？……'], 1)
        self.assertEqual(out, [('御主', '……又是你？……')])
        self.assertIsNone(self.reader._option_authority(['……?'], 1))   # 空串不参与匹配


class TestRoleWriteBack(unittest.TestCase):
    """音色确定即补写 gui 配音表：不覆盖已有 key、删行后能补回、失败不静默"""

    def setUp(self):
        from scripts.voice.tts import PlotReader
        self.reader = PlotReader.get_instance()
        self.reader.role = {}
        self.reader._voice_assign = {}

    def test_only_missing_keys_written(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        cfg = SimpleNamespace(role=SimpleNamespace(value={'希翁': '', '玛修': '非法值'}))

        def fake_set(item, value, save=True):
            cfg.role.value = dict(value)

        with patch('scripts.voice.tts.cfgGUI', cfg), \
             patch('scripts.voice.tts.gui_set', side_effect=fake_set) as gui_set:
            self.reader._remember_role('希翁2', '台湾女声，轻快')      # canonical '希翁' 已存在 → 不动
            self.reader._remember_role('玛修', '少女声音，甜美')        # 已存在（非法值也不动）
            self.reader._remember_role('达·芬奇', '台湾女声，温柔')     # 缺 → 写回
        gui_set.assert_called_once()
        merged = gui_set.call_args[0][1]
        self.assertEqual(merged['希翁'], '')
        self.assertEqual(merged['玛修'], '非法值')
        self.assertEqual(merged['达·芬奇'], '台湾女声，温柔')

    def test_deleted_role_restored_from_process_cache(self):
        """删行后同进程再次确定音色（_voice_assign 命中）也要补回并通知界面"""
        from unittest.mock import patch
        from types import SimpleNamespace
        cfg = SimpleNamespace(role=SimpleNamespace(value={}))
        emit = Mock()
        self.reader._voice_assign['表外角色丙'] = '成男声音，沉稳'

        def fake_set(item, value, save=True):
            cfg.role.value = dict(value)

        with patch('scripts.voice.tts.cfgGUI', cfg), \
             patch('scripts.voice.tts.gui_set', side_effect=fake_set), \
             patch.object(self.reader, '_canonical_role', side_effect=lambda r: r), \
             patch('scripts.voice.tts.signal', SimpleNamespace(roleUpdated=SimpleNamespace(emit=emit))):
            self.reader.get_or_assign_voice('表外角色丙')
        self.assertEqual(cfg.role.value['表外角色丙'], '成男声音，沉稳')
        emit.assert_called_once()
        self.assertEqual(emit.call_args[0][0]['表外角色丙'], '成男声音，沉稳')

    def test_same_role_written_once(self):
        """同一角色重复确定：写盘一次即已存在，不再重复写"""
        from unittest.mock import patch
        from types import SimpleNamespace
        cfg = SimpleNamespace(role=SimpleNamespace(value={}))

        def fake_set(item, value, save=True):
            cfg.role.value = dict(value)

        with patch('scripts.voice.tts.cfgGUI', cfg), \
             patch('scripts.voice.tts.gui_set', side_effect=fake_set) as gui_set, \
             patch('scripts.voice.tts.signal', SimpleNamespace(roleUpdated=Mock())):
            self.reader._remember_role('达·芬奇', '台湾女声，温柔')
            self.reader._remember_role('达·芬奇', '台湾女声，温柔')
        self.assertEqual(gui_set.call_count, 1)

    def test_write_failure_is_logged(self):
        """落盘失败不静默：打 warning，且不再通知界面"""
        from unittest.mock import patch
        from types import SimpleNamespace
        cfg = SimpleNamespace(role=SimpleNamespace(value={}))
        emit = Mock()
        with patch('scripts.voice.tts.cfgGUI', cfg), \
             patch('scripts.voice.tts.gui_set', side_effect=OSError('disk full')), \
             patch('scripts.voice.tts.logger') as logger, \
             patch('scripts.voice.tts.signal', SimpleNamespace(roleUpdated=SimpleNamespace(emit=emit))):
            self.reader._remember_role('达·芬奇', '台湾女声，温柔')
        logger.warning.assert_called_once()
        emit.assert_not_called()


class TestLockPrefill(unittest.TestCase):
    """锁定成功一次补齐：全本说话人汇总一次写盘、无缺失不写、重复锁定不重复写"""

    def setUp(self):
        from scripts.voice.tts import PlotReader
        self.reader = PlotReader.get_instance()
        self.reader.role = {}
        self.reader._voice_assign = {}
        self.reader._aligner = None
        self.addCleanup(lambda: setattr(self.reader, '_aligner', None))

    def _fake_aligner(self, speakers):
        from types import SimpleNamespace
        self.reader._aligner = SimpleNamespace(
            speakers=lambda: list(speakers), name_bank=lambda: [])

    def _run(self, speakers, value):
        from unittest.mock import patch
        from types import SimpleNamespace
        self._fake_aligner(speakers)
        cfg = SimpleNamespace(role=SimpleNamespace(value=dict(value)))

        def fake_set(item, value, save=True):
            cfg.role.value = dict(value)

        emit = Mock()
        with patch('scripts.voice.tts.cfgGUI', cfg), \
             patch('scripts.voice.tts.gui_set', side_effect=fake_set) as gui_set, \
             patch('scripts.voice.tts.signal',
                   SimpleNamespace(roleUpdated=SimpleNamespace(emit=emit))):
            self.reader._prefill_roles(None)
        return cfg, gui_set, emit

    def test_lock_prefill_fills_all_missing_in_one_write(self):
        """首次锁定：缺失 key 汇总成一次整表合并写（一次 gui_set / 一次 roleUpdated）"""
        cfg, gui_set, emit = self._run(['甲某', '乙某', '丙某'], {})
        self.assertEqual(gui_set.call_count, 1)
        self.assertEqual(set(cfg.role.value), {'甲某', '乙某', '丙某'})
        self.assertEqual(emit.call_count, 1)

    def test_no_missing_no_write(self):
        """全部 key 已在表内（空值也算存在）：不写盘、不通知"""
        cfg, gui_set, emit = self._run(['甲某', '乙某'],
                                       {'甲某': '', '乙某': '非法值'})
        gui_set.assert_not_called()
        emit.assert_not_called()
        self.assertEqual(cfg.role.value, {'甲某': '', '乙某': '非法值'})

    def test_repeated_lock_no_duplicate_write(self):
        """同一节重复锁定（重锁/扩窗重确认）：第二次无缺失，不再写盘"""
        self._fake_aligner(['甲某'])
        from unittest.mock import patch
        from types import SimpleNamespace
        cfg = SimpleNamespace(role=SimpleNamespace(value={}))

        def fake_set(item, value, save=True):
            cfg.role.value = dict(value)

        emit = Mock()
        with patch('scripts.voice.tts.cfgGUI', cfg), \
             patch('scripts.voice.tts.gui_set', side_effect=fake_set) as gui_set, \
             patch('scripts.voice.tts.signal',
                   SimpleNamespace(roleUpdated=SimpleNamespace(emit=emit))):
            self.reader._prefill_roles(None)
            self.reader._prefill_roles(None)
        self.assertEqual(gui_set.call_count, 1)
        self.assertEqual(emit.call_count, 1)
        self.assertEqual(list(cfg.role.value), ['甲某'])

    def test_existing_values_not_overwritten(self):
        """已有 key（含空值/非法值）一律不动，只补真正缺失的"""
        cfg, gui_set, emit = self._run(['希翁2', '玛修', '达·芬奇'],
                                       {'希翁': '', '玛修': '非法值'})
        self.assertEqual(gui_set.call_count, 1)
        self.assertEqual(cfg.role.value['希翁'], '')
        self.assertEqual(cfg.role.value['玛修'], '非法值')
        self.assertIn('达·芬奇', cfg.role.value)


class TestProgressSignal(unittest.TestCase):
    """状态区进度：仅页序号变化时发，同页不刷；未锁定显示 --/-- 页"""

    def setUp(self):
        from scripts.voice.tts import PlotReader
        self.reader = PlotReader.get_instance()
        self.reader._last_progress = None
        self.addCleanup(lambda: setattr(self.reader, '_last_progress', None))

    def test_emit_only_when_page_changes(self):
        emit = Mock()
        with patch('scripts.voice.tts.signal',
                   SimpleNamespace(ttsPage=SimpleNamespace(emit=emit))):
            self.reader._update_progress((57, 80))
            self.reader._update_progress((57, 80))   # 同页：不刷
            self.reader._update_progress((58, 80))
            self.reader._update_progress((0, 0))     # 解锁：--/-- 页
            self.reader._update_progress((0, 0))     # 仍不刷
        self.assertEqual([c.args[0] for c in emit.call_args_list],
                         ['57/80 页', '58/80 页', '--/-- 页'])


class TestManualAdvance(unittest.TestCase):
    """完整读屏路径，用内存画面和假音频模拟用户在不同时间点翻页。"""

    def setUp(self):
        import asyncio
        import numpy as np
        from scripts.voice import tts

        self.tts = tts
        reader = self.reader = object.__new__(tts.PlotReader)
        reader._aligner = reader._engine = None
        reader._eisyou_active = False
        reader.rate, reader.volume = 0, 5
        reader.loop = asyncio.new_event_loop()
        self.addCleanup(reader.loop.close)
        reader.reset_read_state()
        reader._device = Mock(return_value=Mock())
        reader._align = Mock(return_value=None)
        reader.get_or_assign_voice = Mock(return_value='voice')
        self.page = 0
        self.visible = True
        self.spoken = []
        self.stream = SimpleNamespace(active=False, abort=Mock())
        self.audio = Mock()
        self.audio.get_stream.return_value = self.stream
        self.audio.stop.side_effect = lambda: setattr(self.stream, 'active', False)

        def frame():
            index = self.page
            im = np.zeros((720, 1280, 3), dtype=np.uint8)
            x = 60 + 60 * index
            im[580:605, x:x+30] = 255
            return SimpleNamespace(im=im, isOption=lambda refresh: False,
                                   isDailogue=lambda refresh: self.visible,
                                   _ocrSingleText=lambda *a, **k: '角色' + str(index),
                                   _ocrText=lambda *a, **k: '台词' + str(index))

        async def synth(**kwargs):
            self.spoken.append(kwargs['text'])
            yield {'type': 'audio', 'data': b'audio'}

        for key, obj in dict(Detect=frame, schedule=Mock(), signal=Mock(), sd=self.audio,
                             sf=SimpleNamespace(read=lambda *a, **k: (np.zeros(8), 24000)),
                             Communicate=lambda **kw: SimpleNamespace(stream=lambda: synth(**kw))).items():
            mock = patch.object(tts, key, obj)
            mock.start()
            self.addCleanup(mock.stop)

    def _moving_background(self):
        original = self.tts.Detect
        positions = iter(range(400, 1100, 50))

        def frame():
            result = original()
            x = next(positions)
            result.im[620:645, x:x+30] = 255
            return result

        return patch.object(self.tts, 'Detect', frame)

    def test_moving_background_advances_same_line_once(self):
        with self._moving_background():
            self.reader.readDialogue()
        self.reader._device().touch.assert_called_once_with((0.1, 0.5), 100)
        self.reader._align.assert_called_once()
        self.tts.signal.logText.emit.assert_called_once()
        self.assertEqual(self.spoken, ['台词0'])

    def test_manual_skip_during_confirmation_blocks_tap(self):
        original = self.reader._dialogue_text
        def recognize(frame):
            result = original(frame)
            if self.spoken:
                self.page = 2
            return result
        with self._moving_background(), patch.object(self.reader, '_dialogue_text', recognize):
            self.reader.readDialogue()
        self.reader._device().touch.assert_not_called()
        self.reader.readDialogue()
        self.assertEqual(self.spoken, ['台词0', '台词2'])

    def test_option_during_confirmation_blocks_tap(self):
        original = self.tts.Detect
        option = original()
        option.isOption = lambda refresh: (640, 300)
        changed = original()
        changed.im[620:645, 400:430] = 255
        with patch.object(self.tts, 'Detect', side_effect=[original(), changed, option]):
            self.reader.readDialogue()
        self.reader._device().touch.assert_not_called()

    def _advance_near_end(self, next_page):
        self.reader.voice_lock = threading.Lock()
        self.reader._resolve_voice = Mock(return_value=('角色', self.tts.DEFAULT_VOICE_KEY))
        self.reader.get_or_assign_voice.return_value = self.tts.ALLVOICE[self.tts.DEFAULT_VOICE_KEY]

        def advance(*args):
            self.stream.active = True
            self.page = next_page
            self.reader.loop.call_later(0.35, setattr, self.stream, 'active', False)
        self.audio.play.side_effect = advance
        self.reader.readDialogue()
        self.audio.play.side_effect = None
        self.reader._device().touch.assert_not_called()
        self.assertEqual(self.tts.signal.logText.emit.call_count, 1)
        self.reader._align.assert_called_once_with('角色0', '台词0')

    def test_preview_reuses_ocr_and_audio_only_after_confirmation(self):
        with patch.object(self.reader, '_dialogue_text', wraps=self.reader._dialogue_text) as ocr:
            self._advance_near_end(3)
            self.assertEqual(self.spoken, ['台词0', '台词3'])
            self.assertEqual(self.audio.play.call_count, 1)
            self.reader.readDialogue()
            self.assertEqual(ocr.call_count, 2)
        self.assertEqual(self.spoken, ['台词0', '台词3'])
        self.assertEqual(self.audio.play.call_count, 2)
        self.tts.signal.logText.emit.assert_called_with('角色3', '台词3')
        self.assertIsNone(self.reader._preview)

    def test_stale_preview_is_not_logged_or_played(self):
        self._advance_near_end(3)
        self.page = 7
        self.reader.readDialogue()
        self.assertEqual(self.spoken, ['台词0', '台词3', '台词7'])
        self.assertEqual(self.audio.play.call_count, 2)
        self.assertEqual([c.args for c in self.tts.signal.logText.emit.call_args_list],
                         [('角色0', '台词0'), ('角色7', '台词7')])

    def test_rate_change_discards_preview_audio(self):
        self._advance_near_end(3)
        self.reader.rate = 20
        self.reader.readDialogue()
        self.assertEqual(self.spoken, ['台词0', '台词3', '台词3'])

    def test_pending_synthesis_is_not_awaited_at_end(self):
        import asyncio
        original = self.reader._synthesize
        async def slow(text, voice, rate):
            if text == '台词3':
                await asyncio.sleep(3)
            return await original(text, voice, rate)
        with patch.object(self.reader, '_synthesize', slow):
            start = time.monotonic()
            self._advance_near_end(3)
            self.assertLess(time.monotonic() - start, 2)
            self.assertIsNone(self.reader._preview.audio)
        self.reader.readDialogue()
        self.assertEqual(self.spoken, ['台词0', '台词3'])

    def test_skip_during_synthesis_does_not_starve_playback(self):
        import asyncio

        async def slow():
            for index in (1, 2, 3):
                self.page = index
                await asyncio.sleep(0.05)
            yield {'type': 'audio', 'data': b'first'}

        with patch.object(self.tts, 'Communicate', lambda **kw: SimpleNamespace(stream=slow)):
            self.reader.readDialogue()
        self.audio.play.assert_called_once()
        self.reader._device().touch.assert_not_called()
        self.reader.readDialogue()
        self.assertEqual(self.spoken, ['台词3'])
        self.reader._align.assert_called_with('角色3', '台词3')
        self.assertEqual(self.audio.play.call_count, 2)
        self.reader._device().touch.assert_called_once()

    def test_continuous_skip_finishes_each_line_then_reads_latest(self):
        finished = []

        def finish():
            self.stream.active = False
            finished.append(self.page)

        def skip(*args):
            self.stream.active = True
            for offset in range(1, 6):
                self.reader.loop.call_later(offset * 0.03, setattr, self, 'page', self.page + offset)
            self.reader.loop.call_later(0.18, finish)

        self.audio.play.side_effect = skip
        self.reader.readDialogue()
        self.reader.readDialogue()
        self.assertEqual(finished, [5, 10])
        self.stream.abort.assert_not_called()
        self.reader._device().touch.assert_not_called()
        self.audio.play.side_effect = None
        self.reader.readDialogue()
        self.assertEqual(self.spoken, ['台词0', '台词5', '台词10'])
        self.reader._device().touch.assert_called_once()

    def test_explicit_stop_still_aborts_playback(self):
        stop = threading.Event()
        self.reader._eisyou_active = True

        def stop_playing(*args):
            self.stream.active = True
            stop.set()
            self.reader.loop.call_later(1, setattr, self.stream, 'active', False)

        self.audio.play.side_effect = stop_playing
        with patch.object(self.tts, 'eisyouStop', stop):
            self.reader.readDialogue()
        self.stream.abort.assert_called_once()
        self.reader._device().touch.assert_not_called()

    def test_transient_dialogue_marker_does_not_repeat(self):
        self.audio.stop.side_effect = lambda: setattr(self, 'visible', False)
        self.reader.readDialogue()
        self.reader._device().touch.assert_not_called()
        self.reader.readDialogue()
        self.visible = True
        self.reader.readDialogue()
        self.assertEqual(self.spoken, ['台词0'])

    def test_skip_after_playback_suppresses_automatic_tap(self):
        self.audio.stop.side_effect = lambda: setattr(self, 'page', 2)
        self.reader.readDialogue()
        self.reader._device().touch.assert_not_called()
        self.reader.readDialogue()
        self.assertEqual(self.spoken, ['台词0', '台词2'])
        self.reader._device().touch.assert_called_once()


    def test_skip_during_alignment_keeps_snapshot_and_skips_tap(self):
        self.reader._align.side_effect = lambda *args: setattr(self, 'page', 4)
        self.reader.readDialogue()
        self.assertEqual(self.spoken, ['台词0'])
        self.reader._device().touch.assert_not_called()
        self.reader.readDialogue()
        self.assertEqual(self.spoken, ['台词0', '台词4'])

    def test_cached_audio_completes_without_extra_tap(self):
        from scripts.voice.aligner import AlignResult
        script = parse_script(SID, RAW)
        self.reader._align.return_value = AlignResult(
            locked=True, script_id=SID, page=script.pages[0], speaker='玛修', progress=(1, 9))
        self.reader._preset_audio = Mock(return_value=('cached', 'voice', b'cached'))
        self.reader._update_progress = Mock()
        def skip(*args):
            self.stream.active = True
            self.page = 1
            self.reader.loop.call_later(0.16, setattr, self.stream, 'active', False)
        self.audio.play.side_effect = skip
        self.reader.readDialogue()
        self.audio.play.assert_called_once()
        self.stream.abort.assert_not_called()
        self.assertEqual(self.spoken, [])
        self.reader._device().touch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
