# coding:utf-8
"""fgoAligner 单元测试：FakeSession 全离线验证状态机（锁定/推进/快进/秒重锁/降级）"""
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from test_fgoAtlas import FakeResponse, FakeSession  # noqa: E402

from scripts.voice.aligner import (AlignResult, AtlasAligner, BUFFER_SIZE)  # noqa: E402
from scripts.voice.atlas import AtlasClient, _Breaker, _Throttle  # noqa: E402
from scripts.voice.script_parser import normalize, parse_script, strip_punct  # noqa: E402

SID = '0100010400'
NB_ID = '0100010401'
RAW = '''＄01-00-01-04-0-0
[charaSet A 8001000 1 玛修]
[charaSet B 3001000 1 达芬奇]
＠玛修
第一节开场白，迦勒底一如既往地忙碌。[k]
＠达芬奇
来吧，今天的出击准备完成了吗？[k]
＠玛修
前辈，请注意前面的敌人配置。[k]
＠达芬奇
灵子转移准备好了。[k]
？1：立刻出发
？2：再等等
？！
＠玛修
转移完成，欢迎来到特异点。[k]
＠达芬奇
这里的空气的味道和现代完全不同呢。[k]
＠玛修
请多加小心，前辈。[k]
'''
RAW_NB = '''＄01-00-01-04-1-0
＠玛修
第二节开始，新的战场在眼前展开。[k]
＠达芬奇
观测数据已经记录完毕。[k]
'''
PAGES = parse_script(SID, RAW).pages          # 9 页：0-3 正文 4/5 选项 6-8 正文
NB_PAGES = parse_script(NB_ID, RAW_NB).pages  # 2 页


def meta_for(script_id, raw, nb=False):
    m = {'scriptId': script_id, 'scriptSizeBytes': len(raw.encode('utf-8')),
         'script': f'https://static.atlasacademy.io/JP/Script/01/{script_id}.txt'}
    if not nb:
        m['quests'] = [{'phaseScripts': [{'phase': 1, 'scripts': [{'scriptId': script_id}]},
                                         {'phase': 2, 'scripts': [{'scriptId': NB_ID}]}]}]
    return m


def make_routes(with_search=True):
    routes = {
        f'/script/{SID}': [FakeResponse(meta_for(SID, RAW))],
        f'/script/{NB_ID}': [FakeResponse(meta_for(NB_ID, RAW_NB, nb=True))],
        f'{SID}.txt': [FakeResponse(text=RAW)],
        f'{NB_ID}.txt': [FakeResponse(text=RAW_NB)],
    }
    if with_search:
        routes['/script/search'] = [FakeResponse([{'scriptId': SID, 'score': 4.0,
                                                   'script': '', 'snippets': []}])]
    return routes


def make_aligner(session, tmp, background=False):
    # 独立限速/熔断器：避免用例间经 fgoAtlas 全局单例相互污染
    # background=False：检索在调用线程内联执行（默认后台 worker，仅异步用例开启）
    client = AtlasClient(region='JP', cache_root=str(tmp), session=session,
                         throttle=_Throttle(0), breaker=_Breaker(3, 60))
    return AtlasAligner(client, background=background)


def ocr_page(page):
    """模拟 OCR：正文按显示文本；返回 (说话人, 文本)"""
    return page.speaker, page.text


class TestLockAndAdvance(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.session = FakeSession(make_routes())
        self.al = make_aligner(self.session, self._tmp.name)

    def _lock(self):
        self.al.feed(*ocr_page(PAGES[1]))
        res = self.al.feed(*ocr_page(PAGES[2]))
        return res

    def test_lock_via_search(self):
        res = self._lock()
        self.assertTrue(res.locked)
        self.assertEqual(res.script_id, SID)
        self.assertEqual(res.speaker, '玛修')
        self.assertEqual(res.page.text, PAGES[2].text)
        self.assertEqual(res.progress, (3, len(PAGES)))
        self.assertTrue(any('/script/search' in u for u, _ in self.session.calls))

    def test_rate_limit_search_every_two_pages(self):
        self.al.feed(*ocr_page(PAGES[1]))            # 第 1 页不检索
        self.assertFalse(any('/script/search' in u for u, _ in self.session.calls))

    def test_incremental_advance(self):
        self._lock()
        res = self.al.feed(*ocr_page(PAGES[3]))
        self.assertTrue(res.locked)
        self.assertEqual(res.page.text, PAGES[3].text)
        self.assertFalse(res.jumped)

    def test_ocr_error_tolerance(self):
        self._lock()
        bad = PAGES[3].text.replace('准备', '准务')   # OCR 错字
        res = self.al.feed('达芬奇', bad)
        self.assertTrue(res.locked)
        self.assertEqual(res.page.text, PAGES[3].text)  # 权威文本纠正

    def test_dropped_punctuation(self):
        self._lock()
        res = self.al.feed('玛修', '转移完成欢迎来到特异点')   # 无标点（含二档兜底）
        self.assertTrue(res.locked)
        self.assertEqual(res.page.text, PAGES[6].text)

    def test_jump_forward(self):
        self._lock()
        res = self.al.feed(*ocr_page(PAGES[7]))
        self.assertTrue(res.locked)
        self.assertTrue(res.jumped)
        self.assertEqual(res.page.text, PAGES[7].text)

    def test_option_page_alignment(self):
        self._lock()
        res = self.al.feed('御主', PAGES[4].text)
        self.assertTrue(res.locked)
        self.assertTrue(res.page.is_option)

    def test_unlock_after_garbage(self):
        self._lock()
        for _ in range(3):
            res = self.al.feed('？？？', '完全无关的乱码文字内容啊')
        self.assertFalse(res.locked)
        self.assertEqual(self.al.state, AtlasAligner.UNLOCKED)


class TestNeighborRelock(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.session = FakeSession(make_routes())
        self.al = make_aligner(self.session, self._tmp.name)
        # 主剧本经检索锁定（此时邻居已预解析入缓存），再失配回 UNLOCKED
        self.al.feed(*ocr_page(PAGES[1]))
        self.al.feed(*ocr_page(PAGES[2]))
        self.assertEqual(self.al.state, AtlasAligner.LOCKED)
        for _ in range(3):
            self.al.feed('？？？', '完全无关的乱码文字内容啊')
        self.assertEqual(self.al.state, AtlasAligner.UNLOCKED)
        self.calls_before = len(self.session.calls)

    def test_neighbor_relock_without_search(self):
        """战斗/插播后：邻居剧本本地验证秒重锁，零网络请求"""
        self.al.feed(*ocr_page(NB_PAGES[0]))
        res = self.al.feed(*ocr_page(NB_PAGES[1]))
        self.assertTrue(res.locked)
        self.assertEqual(res.script_id, NB_ID)
        self.assertEqual(res.page.text, NB_PAGES[1].text)
        self.assertEqual(len(self.session.calls), self.calls_before)   # 零网络


class TestDegradation(unittest.TestCase):
    def test_network_failure_never_raises(self):
        with tempfile.TemporaryDirectory() as d:
            session = FakeSession({'/script/': [FakeResponse(status=500)]})
            al = make_aligner(session, d)
            for _ in range(4):
                res = al.feed('玛修', '随便一句足够长的话用来触发检索与下载')
            self.assertFalse(res.locked)

    def test_short_punct_text_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            session = FakeSession(make_routes())
            al = make_aligner(session, d)
            res = al.feed('旁白', '…………')       # 纯标点页不进缓冲不检索
            self.assertFalse(res.locked)
            self.assertFalse(any('/script/search' in u for u, _ in session.calls))


class TestStripPunct(unittest.TestCase):
    def test_strip_punct(self):
        self.assertEqual(strip_punct('转移完成，欢迎来到特异点。'), '转移完成欢迎来到特异点')
        self.assertEqual(strip_punct('……！！？？'), '')
        self.assertEqual(strip_punct(None), '')


class TestSearchRhythm(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        routes = make_routes()
        routes['/script/search'] = [FakeResponse([])]   # 检索恒空：只统计节奏
        self.session = FakeSession(routes)
        self.al = make_aligner(self.session, self._tmp.name)

    def _search_count(self):
        return sum(1 for u, _ in self.session.calls if '/script/search' in u)

    def test_search_every_two_pages(self):
        for p in PAGES[:5]:
            self.al.feed('旁白', p.text)   # 旁白跳过名牌二路查询，只统计正文路
        self.assertEqual(self._search_count(), 3)          # 长首句提前检索，后续仍间隔两页

    def test_buffer_trimmed(self):
        for p in PAGES[:5]:
            self.al.feed('旁白', p.text)
        self.assertEqual(len(self.al._buffer), BUFFER_SIZE)

    def test_single_hit_no_lock(self):
        """缓冲仅 1 页命中（另一页乱码）→ 不锁定（≥2 页单调验证的负例）"""
        self.al.feed(*ocr_page(PAGES[1]))
        self.al.feed('？？？', '完全无关的乱码文字内容啊')   # 触发检索
        self.assertEqual(self.al.state, AtlasAligner.UNLOCKED)

    def test_non_monotonic_no_lock(self):
        """倒序喂两页真实文本：命中但非单调 → 不锁定"""
        self.al.feed(*ocr_page(PAGES[2]))
        self.al.feed(*ocr_page(PAGES[1]))
        self.assertEqual(self.al.state, AtlasAligner.UNLOCKED)


    def test_long_first_page_locks_immediately(self):
        al = make_aligner(FakeSession(make_routes()), self._tmp.name)
        self.assertTrue(al.feed(*ocr_page(PAGES[0])).locked_now)

    def test_old_search_cannot_lock_after_reset(self):
        al = self.al
        entry = ocr_page(PAGES[0])
        al._buffer = [entry]
        def delayed_fetch(sid):
            al.reset()
            al._buffer = [entry]
            return parse_script(SID, RAW)
        al._query_ids = lambda q: [SID]
        al._fetch_script = delayed_fetch
        al._search_lock(al._generation, [entry])
        self.assertFalse(al.is_locked)

    def test_last_page_must_match(self):
        script = parse_script(SID, RAW)
        entries = [ocr_page(p) for p in PAGES[:2]] + [('玛修', '屏幕已经换到其它场景')]
        self.assertIsNone(self.al._verify(script, entries))

    def test_repeated_first_sentence_is_ambiguous(self):
        script = parse_script(SID, RAW + RAW)
        self.al._hints = [script]
        self.assertFalse(self.al.feed(*ocr_page(PAGES[0])).locked)

    def test_name_does_not_override_body_mismatch(self):
        self.al._lock_on(parse_script(SID, RAW), 1)
        self.assertFalse(self.al.feed('玛修', '前辈，请留神后面的敌人阵容。').locked)

    def test_changed_negation_or_number_falls_back_to_ocr(self):
        script = parse_script(SID, '＠甲\n开头。[k]\n＠甲\n我们今天需要搬运20份物资到基地。[k]')
        self.al._lock_on(script, 0)
        for text in ('我们今天不需要搬运20份物资到基地。', '我们今天需要搬运30份物资到基地。'):
            self.assertFalse(self.al.feed('甲', text).locked)
            self.assertEqual(self.al._cursor, 0)

    def test_skip_to_exact_page_over_similar_next(self):
        script = parse_script(SID, '＠甲\n开头。[k]\n＠甲\n欢迎大家明天再来这里观看演出。[k]\n'
                                   '＠甲\n中间一页。[k]\n＠甲\n欢迎大家今天再来这里观看演出。[k]')
        self.al._lock_on(script, 0)
        self.assertEqual(self.al.feed('甲', script.pages[3].text).page.index, 3)


class TestBackwardJump(unittest.TestCase):
    def test_backward_jump_sets_jumped(self):
        with tempfile.TemporaryDirectory() as d:
            session = FakeSession(make_routes())
            al = make_aligner(session, d)
            al.feed(*ocr_page(PAGES[1]))
            al.feed(*ocr_page(PAGES[2]))          # locked, cursor=2
            res = al.feed(*ocr_page(PAGES[1]))    # 回翻
            self.assertTrue(res.locked)
            self.assertTrue(res.jumped)
            self.assertEqual(res.page.text, PAGES[1].text)


class TestPlotReaderAlign(unittest.TestCase):
    """fgoTTS._align 接入路径：开关/兜底/透传（mock，不触配置落盘）"""

    def setUp(self):
        from scripts.voice.tts import PlotReader
        self.reader = PlotReader.get_instance()

    def _patch(self, enabled, aligner):
        from types import SimpleNamespace
        from unittest.mock import patch
        from common.config import cfgGUI
        return (patch.object(cfgGUI, 'atlasEnabled', SimpleNamespace(value=enabled)),
                patch.object(self.reader, '_get_aligner', return_value=aligner))

    def test_disabled_returns_none(self):
        from types import SimpleNamespace
        p1, p2 = self._patch(False, SimpleNamespace(feed=lambda n, t: None))
        with p1, p2:
            self.assertIsNone(self.reader._align('玛修', '任意文本'))

    def test_enabled_passes_through(self):
        from types import SimpleNamespace
        sentinel = AlignResult(locked=True)
        fake = SimpleNamespace(feed=lambda n, t: sentinel, region='CN')
        p1, p2 = self._patch(True, fake)
        with p1, p2:
            self.assertIs(self.reader._align('玛修', '任意文本'), sentinel)

    def test_exception_returns_none(self):
        from types import SimpleNamespace

        def boom(n, t):
            raise RuntimeError('boom')

        p1, p2 = self._patch(True, SimpleNamespace(feed=boom, region='CN'))
        with p1, p2:
            self.assertIsNone(self.reader._align('玛修', '任意文本'))


class TestBackgroundSearch(unittest.TestCase):
    def test_follow_next_script_beyond_neighbor_limit(self):
        import threading
        from unittest.mock import Mock
        scripts = [parse_script(str(i), f'＠玛修\n这是第{i}本剧本的对白。[k]') for i in range(10)]
        for current, nxt in zip(scripts, scripts[1:]):
            current.next_script_id = nxt.script_id
        client = Mock()
        client.load_character_bank.return_value = []
        workers = []
        ready = threading.Event()

        def fetch(sid):
            workers.append(threading.current_thread())
            return scripts[int(sid)]

        def neighbors(sid):
            ready.set()
            return [s for s in scripts if s.script_id != sid][:8]

        client.get_parsed_script.side_effect = fetch
        client.neighbor_scripts.side_effect = neighbors
        al = AtlasAligner(client, background=True)
        self.addCleanup(al.close)
        with al._state_lock:
            al._lock_on(scripts[0], 0)
        for script in scripts[1:]:
            self.assertTrue(ready.wait(3))
            ready.clear()
            if script is scripts[-2]:
                result = al.jump_script(script.script_id)
            else:
                result = al.feed(*ocr_page(script.pages[0]))
            self.assertEqual(result.script_id, script.script_id)
        self.assertNotIn(threading.current_thread(), workers)

    def test_lock_lands_in_background(self):
        """background=True：feed 即时返回未锁定，锁定在 worker 落地（不阻塞朗读）"""
        import time
        with tempfile.TemporaryDirectory() as d:
            al = make_aligner(FakeSession(make_routes()), d, background=True)
            al.feed(*ocr_page(PAGES[1]))
            res = al.feed(*ocr_page(PAGES[2]))
            self.assertFalse(res.locked)                  # 检索不阻塞本页朗读
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and al.state != AtlasAligner.LOCKED:
                time.sleep(0.05)
            self.assertEqual(al.state, AtlasAligner.LOCKED)
            self.assertEqual(al._cursor, 2)
            al.close()

    def test_option_pages_after_cursor(self):
        with tempfile.TemporaryDirectory() as d:
            al = make_aligner(FakeSession(make_routes()), d)
            self.assertEqual(al.option_pages(), [])       # 未锁定
            al.feed(*ocr_page(PAGES[1]))
            al.feed(*ocr_page(PAGES[2]))                  # 锁定，cursor=2
            self.assertEqual(al.option_pages(), [PAGES[4], PAGES[5]])


class TestQuestHint(unittest.TestCase):
    """标题直连锁定：hint 候选优先验证，免检索（P4）"""

    def test_hint_lock_skips_search(self):
        session = FakeSession({
            '/export/JP/nice_war.json': [FakeResponse([{'spots': [{'quests': [
                {'name': '关卡入口测试任务',
                 'phaseScripts': [{'phase': 1, 'scripts': [{'scriptId': SID}]}]},
            ]}]}])],
            f'/script/{SID}': [FakeResponse(meta_for(SID, RAW))],
            f'{SID}.txt': [FakeResponse(text=RAW)],
        })
        with tempfile.TemporaryDirectory() as d:
            al = make_aligner(session, d)
            al.set_quest_hint('关卡入口测试任务')        # background=False：内联解析
            self.assertEqual(len(al._hints), 1)
            self.assertTrue(al.feed(*ocr_page(PAGES[1])).locked_now)
            res = al.feed(*ocr_page(PAGES[2]))
            self.assertTrue(res.locked)
            self.assertEqual(res.script_id, SID)
            self.assertFalse(any('/script/search' in u for u, _ in session.calls))  # 免检索
            self.assertEqual(al._hints, [])              # 锁定后清空


class TestIdenticalPages(unittest.TestCase):
    def test_identical_consecutive_pages_advance(self):
        """同文本连续页（角色轮替复述）：锁定对齐从 cursor+1 起搜，正确推进"""
        raw = '＠玛修\n同样的话。[k]\n＠玛修\n同样的话。[k]\n＠玛修\n不同的话。[k]'
        with tempfile.TemporaryDirectory() as d:
            al = make_aligner(FakeSession({}), d)
            script = parse_script('dup', raw)
            self.assertEqual(len(script.pages), 3)
            al._lock_on(script, 0)
            res = al.feed('玛修', '同样的话。')      # 同文本 → 推进到第 2 页
            self.assertTrue(res.locked)
            self.assertEqual(res.page.index, 1)
            res = al.feed('玛修', '不同的话。')
            self.assertTrue(res.locked)
            self.assertEqual(res.page.index, 2)

    def test_peek_same_page(self):
        with tempfile.TemporaryDirectory() as d:
            al = make_aligner(FakeSession(make_routes()), d)
            al.feed(*ocr_page(PAGES[1]))
            al.feed(*ocr_page(PAGES[2]))             # 锁定，cursor=2
            # cursor 页尚未读过（刚锁定）→ 不算同屏，仍需朗读
            self.assertFalse(al.peek_same_page(normalize(PAGES[2].text)))
            al.mark_page_read(al._script.script_id, 2)
            self.assertTrue(al.peek_same_page(normalize(PAGES[2].text)))
            self.assertFalse(al.peek_same_page(normalize(PAGES[6].text)))


RAW_BRANCH = '''＄test
＠玛修
开场。[k]
？1：选一
＠玛修
前方有敌人，准备战斗。[k]
＠玛修
全体注意，保持阵型。[k]
？2：选二
＠玛修
先原地休整，观察敌情。[k]
？！
＠玛修
战斗结束后返回迦勒底。[k]
'''
RAW_LAST = '''＄last
＠玛修
开场。[k]
？1：选一
？2：选二
？！
'''


class TestBranchJump(unittest.TestCase):
    """分支跳转：点击后乐观跳、下一屏验证、对不上改试另一分支、跨本切换"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.session = FakeSession(make_routes())
        self.al = make_aligner(self.session, self._tmp.name)
        self.script = parse_script('br', RAW_BRANCH)

    def _lock_branch(self, script=None):
        self.al._lock_on(script or self.script, 0)
        return self.al.current_block()

    def test_current_block_and_bodies(self):
        block = self._lock_branch()
        self.assertEqual(block.id, 0)
        self.assertEqual(block.opts, [1, 4])
        self.assertEqual(block.after, 6)
        self.assertEqual([p.index for p in block.pages], [1, 4])
        self.assertEqual(self.al._script.blocks[0].bodies, [[2, 4], [5, 6]])

    def test_click_jumps_to_own_branch(self):
        block = self._lock_branch()
        res = self.al.begin_branch(block, 0)
        self.assertTrue(res.locked)
        self.assertEqual(self.al._cursor, 2)          # 分支一首句
        res2 = self.al.feed('', self.script.pages[2].text)
        self.assertTrue(res2.locked)
        self.assertEqual(res2.page.index, 2)

    def test_wrong_branch_retries_other_candidates(self):
        block = self._lock_branch()
        self.al.begin_branch(block, 0)                # 乐观认为走分支一
        res = self.al.feed('', self.script.pages[5].text)  # 实际屏上是分支二首句
        self.assertTrue(res.locked)
        self.assertEqual(res.page.index, 5)           # 立刻切到另一分支，不等 4 屏 OCR
        self.assertIsNone(self.al._pending_branch)

    def test_no_branch_match_falls_back(self):
        block = self._lock_branch()
        self.al.begin_branch(block, 0)
        res = self.al.feed('', '完全无关的一句话，用来触发原路径兜底')
        self.assertFalse(res.locked)
        self.assertIsNone(self.al._pending_branch)

    def test_last_block_switches_next_script(self):
        last = parse_script('last', RAW_LAST)
        last.next_script_id = NB_ID
        block = self._lock_branch(last)
        self.assertEqual(block.after, -1)
        res = self.al.begin_branch(block, 0)
        self.assertTrue(res.locked_now)               # 主动切入下一本
        self.assertEqual(self.al._script.script_id, NB_ID)
        self.assertEqual(self.al._cursor, 0)

    def test_end_page_switches_next_script_proactively(self):
        """当前本读至末页且下一屏对不上 → 主动切下一本第 0 页（不用等 3 屏失配）"""
        last = parse_script('last', RAW_LAST)
        last.next_script_id = NB_ID
        self.al._lock_on(last, len(last.pages) - 1)
        nb = parse_script(NB_ID, RAW_NB)
        res = self.al.feed('玛修', nb.pages[0].text)
        self.assertTrue(res.locked_now)
        self.assertTrue(res.jumped)
        self.assertEqual(res.script_id, NB_ID)
        self.assertEqual(res.page.index, 0)


if __name__ == '__main__':
    unittest.main()
