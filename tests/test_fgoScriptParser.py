# coding:utf-8
"""fgoScriptParser 单元测试：fixture 为实测验证过的真实剧本片段（JP 0100010320 / CN）"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

from scripts.voice.script_parser import (MANIFEST_VERSION, MASTER, NARRATOR, ParsedScript,
                                         normalize, parse_script, strip_punct)

JP_SAMPLE = """＄01-00-01-03-2-0
[charaSet A 8001000 1 マシュ]
[charaSet B 1001000 1 アルトリア]
[charaFace A 1] [scene 20804 0] [bgm BGM_EVENT_2 0.1] [se ad25]
＠マシュ
全敵殲滅です。[r]お疲れ様でした。[k]
＠アルトリア
[tVoice ValVoice_100100 0_V010]
バレンタインの行事は知っています。[k]
？1：……聖杯の可能性が高い？
？2：……つぶ餡よりこし餡？
？！
＠マシュ
[mysteryTag]未知マーカー
　カスタム男は[se ad42]リンゴが好き。
"""

CN_SAMPLE = """＄01-00-01-03-2-0
[charaSet A 8001000 1 玛修]
＠玛修
敌方全灭。[r]辛苦了。[k]
"""

RUBY_SAMPLE = """＄00-0
＠玛修
给我[#平面之月:Paper Moon]的使用许可。[r]这是[#新:Novum]。
？1：[#隐匿者:Crypter]……？
？！
＠玛修
这是[#无底洞]啊。[&先生:小姐]你好。
"""


class TestParseScript(unittest.TestCase):
    def setUp(self):
        self.ps = parse_script('0100010320', JP_SAMPLE)

    def test_pages_speaker_and_text(self):
        pages = self.ps.pages
        self.assertEqual(len(pages), 5)
        self.assertEqual(pages[0].speaker, 'マシュ')
        self.assertEqual(pages[0].text, '全敵殲滅です。\nお疲れ様でした。')  # [r]→换行
        self.assertEqual(pages[1].speaker, 'アルトリア')
        self.assertEqual(pages[1].text, 'バレンタインの行事は知っています。')  # [tVoice] 整行剥离

    def test_option_pages(self):
        p2, p3 = self.ps.pages[2], self.ps.pages[3]
        self.assertEqual(p2.speaker, MASTER)
        self.assertTrue(p2.is_option)
        self.assertEqual(p2.text, '？1：……聖杯の可能性が高い？')
        self.assertEqual(p3.text, '？2：……つぶ餡よりこし餡？')

    def test_option_end_and_speaker_restore(self):
        last = self.ps.pages[4]
        self.assertEqual(last.speaker, 'マシュ')   # ？！后回到上一说话人
        self.assertEqual(last.text, '未知マーカー\nカスタム男はリンゴが好き。')  # 全角缩进与行内标记剥离

    def test_characters(self):
        self.assertEqual(self.ps.characters, ['マシュ', 'アルトリア'])

    def test_unknown_tags_collected(self):
        self.assertIn('mysteryTag', self.ps.unknown_tags)
        self.assertEqual(self.ps.unknown_raw.get('mysteryTag'), '[mysteryTag]')  # raw 供排查
        self.assertNotIn('tVoice', self.ps.unknown_tags)
        self.assertNotIn('se', self.ps.unknown_tags)

    def test_stream_and_spans(self):
        ps = self.ps
        norms = [normalize(p.text) for p in ps.pages]
        self.assertEqual(ps.stream, ''.join(norms))
        self.assertEqual(len(ps.spans), len(ps.pages))
        # 区间单调且无缝
        for (s1, e1), (s2, _) in zip(ps.spans, ps.spans[1:]):
            self.assertEqual(e1, s2)
        # page_at：流内偏移定位到所在页
        mid = (ps.spans[1][0] + ps.spans[1][1]) // 2
        self.assertEqual(ps.page_at(mid), 1)
        self.assertEqual(ps.page_at(0), 0)
        self.assertEqual(ps.page_at(len(ps.stream) + 100), len(ps.pages) - 1)

    def test_cn_sample(self):
        ps = parse_script('0100010320', CN_SAMPLE)
        self.assertEqual(len(ps.pages), 1)
        self.assertEqual(ps.pages[0].speaker, '玛修')
        self.assertEqual(ps.pages[0].text, '敌方全灭。\n辛苦了。')
        self.assertEqual(ps.characters, ['玛修'])

    def test_narration_before_speaker(self):
        ps = parse_script('x', '＄00-0\n开场旁白。[k]\n＠マシュ\n台词。')
        self.assertEqual(ps.pages[0].speaker, NARRATOR)
        self.assertEqual(ps.pages[0].text, '开场旁白。')
        self.assertEqual(ps.pages[1].speaker, 'マシュ')

    def test_tag_only_block_yields_no_page(self):
        ps = parse_script('x', '＠マシュ\n[bgm BGM_EVENT_2 0.1]\n[se ad25]\n＠アルトリア\n正文')
        self.assertEqual([p.text for p in ps.pages], ['正文'])

    def test_player_speaker_placeholder(self):
        """＠／＠＠ 玩家名占位 → 御主；空说话人 → 旁白"""
        ps = parse_script('x', '＠＠\n（玩家台词）\n＠\n无名台词')
        self.assertEqual(ps.pages[0].speaker, MASTER)
        self.assertEqual(ps.pages[1].speaker, NARRATOR)

    def test_player_speaker_placeholder_with_prefix(self):
        """＠[%1]／＠A：[%1]（带前缀的玩家名占位）→ 御主，不残留 A：/哨兵"""
        ps = parse_script('x', '＠[%1]\n玩家台词\n＠A：[%1]\n带前缀的玩家台词')
        self.assertEqual([p.speaker for p in ps.pages], [MASTER, MASTER])

    def test_speaker_display_prefix_stripped(self):
        """说话人显示前缀（I：/E：等）去掉后再归并"""
        ps = parse_script('x', '＠I：玛修\n你好\n＠E：孩子们\n嗯\n＠I：\n无名台词')
        self.assertEqual([p.speaker for p in ps.pages], ['玛修', '孩子们', NARRATOR])

    def test_empty_and_malformed(self):
        self.assertEqual(parse_script('x', '').pages, [])
        ps = parse_script('x', '未闭合[tag 文本')
        self.assertEqual(ps.pages[0].text, '未闭合[tag 文本')  # 残缺标记按正文保留

    def test_ruby_tag_keeps_base_speech_text(self):
        """[#基准:标注] 保留基准、丢标注；[#基准] 保留基准；[&基准:变体] 保留基准"""
        ps = parse_script('x', RUBY_SAMPLE)
        self.assertEqual([p.text for p in ps.pages], [
            '给我平面之月的使用许可。\n这是新。',
            '？1：隐匿者……？',
            '这是无底洞啊。先生你好。',
        ])
        self.assertEqual(ps.pages[1].speaker, MASTER)
        self.assertTrue(ps.pages[1].is_option)

    def test_ruby_tag_in_stream_and_unknown(self):
        """基准词进入对齐流；标签名不再记为未知标记"""
        ps = parse_script('x', RUBY_SAMPLE)
        self.assertIn('平面之月', ps.stream)
        self.assertIn('新', ps.stream)
        self.assertNotIn('Paper', ps.stream)
        self.assertNotIn('Novum', ps.stream)
        self.assertNotIn('#平面之月:Paper', ps.unknown_tags)
        self.assertNotIn('#隐匿者:Crypter', ps.unknown_tags)
        self.assertNotIn('&先生:小姐', ps.unknown_tags)

    def test_amp_tag_keeps_first_variant(self):
        """[&男:女] 默认男固定取第一段，第二段丢弃"""
        ps = parse_script('x', '＠玛修\n[&Mr.:Miss]的请求。[r][&他:她]和[&你:你]来了。')
        self.assertEqual(ps.pages[0].text, 'Mr.的请求。\n他和你来了。')

    def test_amp_tag_gender_selection(self):
        """显式男/女取段：男=第一段（与默认逐字节一致），女=第二段"""
        raw = '＠玛修\n[&Mr.:Miss]的请求。[r][&他:她]和[&你:你]来了。'
        male = parse_script('x', raw, '男').pages[0].text
        female = parse_script('x', raw, '女').pages[0].text
        self.assertEqual(male, parse_script('x', raw).pages[0].text)
        self.assertEqual(male, 'Mr.的请求。\n他和你来了。')
        self.assertEqual(female, 'Miss的请求。\n她和你来了。')

    def test_hash_tag_and_percent_sentinel_unaffected_by_gender(self):
        """[#基准:标注] 与 [%1] 哨兵不随性别变化"""
        raw = '＠玛修\n[%1]说[#隐匿者:Crypter]来了。'
        for g in ('男', '女'):
            ps = parse_script('x', raw, g)
            self.assertEqual(ps.pages[0].text, '\ue000说隐匿者来了。')


class TestManifest(unittest.TestCase):
    def test_round_trip(self):
        ps = parse_script('0100010320', JP_SAMPLE)
        loaded = ParsedScript.from_manifest(ps.to_manifest())
        self.assertEqual(loaded.script_id, '0100010320')
        self.assertEqual(loaded.characters, ps.characters)
        self.assertEqual([p.text for p in loaded.pages], [p.text for p in ps.pages])
        self.assertEqual([p.speaker for p in loaded.pages], [p.speaker for p in ps.pages])
        self.assertEqual([p.is_option for p in loaded.pages], [p.is_option for p in ps.pages])
        self.assertEqual(loaded.stream, ps.stream)
        self.assertEqual(loaded.spans, ps.spans)
        self.assertEqual(loaded.gender, '男')

    def test_gender_in_manifest(self):
        """清单记录性别：女模式往返后仍为女；性别参与新鲜度判断"""
        ps = parse_script('x', RUBY_SAMPLE, '女')
        m = ps.to_manifest()
        self.assertEqual(m['gender'], '女')
        self.assertEqual(ParsedScript.from_manifest(m).gender, '女')

    def test_envelope_tolerated(self):
        """信封额外字段（region/scriptSizeBytes/siblingScriptIds）不影响恢复"""
        envelope = {'region': 'CN', 'scriptSizeBytes': 9, 'siblingScriptIds': ['y'],
                    **parse_script('x', '＠玛修\n你好').to_manifest()}
        ps = ParsedScript.from_manifest(envelope)
        self.assertEqual(ps.script_id, 'x')
        self.assertEqual([p.text for p in ps.pages], ['你好'])
        self.assertEqual(ps.stream, '你好')


class TestNormalize(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize('敌 方\u3000全灭。\n辛苦了。'), '敌方全灭。辛苦了。')
        self.assertEqual(normalize(None), '')
        self.assertEqual(normalize('　'), '')

    def test_fullwidth_alnum_to_halfwidth(self):
        self.assertEqual(normalize('ＡＩ　１２３！？'), 'AI123！？')   # 只转字母/数字，标点不动
        self.assertEqual(strip_punct('ＡＩ！？、。：（）'), 'AI')       # 比较流：标点仍剔除


class TestFullwidthAlnum(unittest.TestCase):
    """全角字母/数字 → 半角；标点、假名、空白不动；Page 文本与字符流一致"""

    SAMPLE = """＄00-0
＠希翁
ＡＩ被创造出来基本都是为了某种职责。１２３
？1：ＡＩ！？、。：（）「」『』
＠マシュ
ひらがなカタカナＡＢＣ１２３
"""

    def test_page_text_and_stream(self):
        ps = parse_script('x', self.SAMPLE)
        self.assertEqual(ps.pages[0].text, 'AI被创造出来基本都是为了某种职责。123')
        self.assertEqual(ps.pages[1].text, '？1：AI！？、。：（）「」『』')  # 全角标点保持
        self.assertTrue(ps.pages[1].is_option)
        self.assertEqual(ps.pages[2].text, 'ひらがなカタカナABC123')         # 假名不动
        self.assertIn('AI', ps.stream)
        self.assertEqual(normalize(ps.pages[0].text), 'AI被创造出来基本都是为了某种职责。123')

    def test_manifest_version_8(self):
        self.assertEqual(parse_script('x', self.SAMPLE).to_manifest()['version'], 8)
        self.assertEqual(MANIFEST_VERSION, 8)


INLINE_SAMPLE = '''＄t
＠玛修
开场。[k]
？1：选一
＠玛修
分支一。[k]
？2：选二
＠玛修
分支二。[k]
？！
＠玛修
公共续页。[k]
'''

LABEL_SAMPLE = '''＄t
？1：选一
[branch sel_01]
？2：选二
[branch sel_02]
？！
[label sel_01]
分支一。[k]
[branch sel_end]
[label sel_02]
分支二。[k]
[label sel_end]
公共续页。[k]
'''


class TestBlockStructure(unittest.TestCase):
    """选项块结构：内联体 / [label] 体优先 / 分支区间 / 汇合点 after"""

    def test_inline_bodies_and_after(self):
        ps = parse_script('t', INLINE_SAMPLE)
        self.assertEqual(len(ps.blocks), 1)
        b = ps.blocks[0]
        self.assertEqual(b.opts, [1, 3])
        self.assertEqual(b.bodies, [[2, 3], [4, 5]])
        self.assertEqual(b.after, 5)
        self.assertEqual(ps.pages[1].next, 2)      # 选一 → 分支一首句
        self.assertEqual(ps.pages[3].next, 4)      # 选二 → 分支二首句
        self.assertEqual(ps.pages[2].block, 0)     # 分支正文也带块归属
        self.assertEqual(ps.pages[5].block, -1)    # 公共续页不属于块

    def test_label_body_preferred(self):
        ps = parse_script('t', LABEL_SAMPLE)
        b = ps.blocks[0]
        self.assertEqual(b.opts, [0, 1])
        self.assertEqual(b.bodies, [[2, 3], [3, 4]])   # 标签体优先于空的内联体
        self.assertEqual(b.after, 4)                    # 最后一个 _end 之后
        self.assertEqual(ps.pages[0].next, 2)
        self.assertEqual(ps.pages[1].next, 3)
        self.assertNotIn('label', ps.unknown_tags)
        self.assertNotIn('branch', ps.unknown_tags)

    def test_manifest_round_trip_keeps_blocks(self):
        ps = parse_script('t', LABEL_SAMPLE)
        m = ps.to_manifest()
        ps2 = ParsedScript.from_manifest(dict(m))
        self.assertEqual(ps2.blocks, ps.blocks)
        self.assertEqual([(p.block, p.bi, p.next) for p in ps2.pages],
                         [(p.block, p.bi, p.next) for p in ps.pages])

    def test_next_script_id_round_trip(self):
        ps = parse_script('t', INLINE_SAMPLE)
        ps.next_script_id = 'next1'
        m = ps.to_manifest()
        self.assertEqual(m['nextScriptId'], 'next1')
        self.assertEqual(ParsedScript.from_manifest(dict(m)).next_script_id, 'next1')


if __name__ == '__main__':
    unittest.main()
