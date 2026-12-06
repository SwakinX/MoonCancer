import asyncio, threading
from difflib import SequenceMatcher
from typing import Optional, Tuple
from scripts.detect.detector import XDetect as Detect
from scripts.voice.aligner import AtlasAligner, AlignResult
from scripts.voice.atlas import AtlasClient, AtlasUnavailable
from scripts.voice.engine import VoiceEngine, format_rate
from scripts.voice.script_parser import (normalize, strip_punct, OPTION_PREFIX_RE,
                                     option_spoken, render_master)
from common.config import cfgGUI, gui_set
from common.config import cfg as cfg_proxy
from common.signal import signal
from common.const import ALLVOICE, DEFAULT_VOICE_KEY
from scripts.voice import roles
from scripts.task.schedule import schedule,ScriptStop
from common.logger import get_logger
logger = get_logger("fgoTTS")
# 注意：PlotReader 为单例且部分状态（去重/对齐器/引擎）跨会话共享，
# 多配置并发朗读会互相干扰（去重跳读/引擎随 region 重建），多开听书不支持（§16.10）。
VOICE_MATCH_RATIO = 0.7   # 配音表/名库模糊匹配阈值（本模块内统一）
VOICE_KEYS = tuple(sorted(ALLVOICE))   # 表外兜底的稳定取模序列
OPTION_PANEL_RATIO = 0.8  # 选项面板同一性：逐位置行相似度均值下限（容忍 OCR 错字/尾部差异）
OPTION_LINE_RATIO = 0.6   # 选项面板同一性：任一行下限（与对齐器 RATIO_THRESHOLD 同量级）
OPTION_OCR_AREA = (0.1, 0.24, 0.88, 0.55)  # 选项带整带：仅 OCR 一次，行框再按高亮条筛选
OPTION_ROW_TOL = 36       # 行框中心与高亮条中心的最大纵向偏差（像素，1280×720）
                          # 实测：条中心 244/369（间距 125），选项正文中心 214/339（偏 30）；
                          # 第二选项的「Paper Moon」注音小字中心 314（距条 55，必须丢弃）
OPTION_TAP_WAIT_MS = 100     # 点击后等待（毫秒）：touch 的 wait 不是按压时长，按压固定 10ms
OPTION_TAP_INTERVAL_S = 0.2  # 两次固定点击的间隔（秒）：估算值，避免过快/过长，真机再调


def _nearest_bar(y: float, bars) -> Optional[int]:
    """与 y 最近且纵向偏差 ≤OPTION_ROW_TOL 的高亮条序号；无则 None

    精确落点（readDialogue）与行框归属（_option_rows）共用的就近判定"""
    if not bars:
        return None
    idx = min(range(len(bars)), key=lambda i: abs(y - bars[i]))
    return idx if abs(y - bars[idx]) <= OPTION_ROW_TOL else None
import regex as re
import soundfile as sf
import sounddevice as sd
from edge_tts import Communicate
import io
import time

eisyouStop = threading.Event()
# 注意：eisyouStop 为全局事件，多任务同时跳剧情时会互相影响（后续可按上下文拆分）
def tts_monitor():
    """剧情跳过监控线程：战斗提示时按 K 翻页；检测到菜单（剧情结束）置位 eisyouStop"""
    from scripts.task.context import current_device
    while not eisyouStop.is_set():
        try:
            dev = current_device()
            if dev is None:
                schedule.sleep(2); continue
            if Detect(0.4,1).isBattleTips():
                dev.press('K')
                logger.info("The next paragraph")
            if Detect.cache.isMenu():
                eisyouStop.set()
                logger.info('Eisyou finished')
            schedule.sleep(2)
        except ScriptStop:
            break
        except Exception as e:
            logger.debug(f'tts_monitor error: {e}')

def read_plot(is_monitor=True):
    """eisyou 手动听书入口：可选起 tts_monitor 监控线程，循环朗读直到 eisyouStop 置位"""
    plot_reader = PlotReader.get_instance(
        rate=cfgGUI.rate.value,
        volume=cfgGUI.volume.value,
        role=cfgGUI.role.value.copy()
    )
    
    if is_monitor:
        from scripts.task.context import bound_ctx
        ctx = bound_ctx()
        if ctx is not None:
            t = ctx.spawn(tts_monitor, name='tts_monitor')
        else:
            t = threading.Thread(target=tts_monitor, daemon=True, name='tts_monitor')
        t.start()
        
    # eisyou 朗读路径专属：edge_play 仅在朗读循环激活时响应 eisyouStop，
    # 避免过主线等直接调用方被残留的 eisyouStop 状态静音
    plot_reader._eisyou_active = True
    plot_reader.reset_read_state()
    try:
        while not eisyouStop.is_set():
            plot_reader.update_params(
                rate=cfgGUI.rate.value,
                volume=cfgGUI.volume.value,
                role=cfgGUI.role.value.copy()
            )
            plot_reader.readDialogue()
    finally:
        plot_reader._eisyou_active = False

class PlotReader():
    _instance = None
    _lock = threading.Lock()
    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance
    def __init__(self, rate=0, volume=0, role=None):
        if self._initialized:
            return
        self.voice_lock = threading.Lock()
        self._eisyou_active = False
        self._aligner = None    # Atlas 对齐器（懒加载，随服区切换重建）
        self._engine = None     # 语音预合成引擎（随对齐器一同重建）
        self._last_read = ''    # 上一句已读正文的归一化文本（切句等待基准）
        self._pending_text = None  # 上一轮等待已识别的稳定正文（下一轮直接复用）

        self._voice_assign = {}  # 本进程内已分配角色→音色键（防同一角色每次解析随机换音色）
        self._last_progress = None  # 上一枚状态区进度（当前页, 总页数），用于同页不刷
        self._last_key = None   # 上一句去重键：锁定=页 / 未锁定=角色+文本（§16.7）
        self._last_option_panel = None  # 上一次已朗读面板的 OCR 行（相似度去重基准）
        self._force_next = False  # 切句等待超时的自愈：强制喂入（同文本下一页）
        self._click_bar = None    # 本轮点击的是第几条（0 起；None=未能定位）
        self._click_block = None  # 点击所属选项块（含分支起止，点击后据此跳转）
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self._initialized = True
        self.update_params(rate, volume, role)
    def update_params(self, rate=None, volume=None, role=None):
        if rate is not None:
            self.rate = rate
        if volume is not None:
            self.volume = volume
        if role is not None:
            self.role = role.copy() if hasattr(role, 'copy') else role
    @classmethod
    def get_instance(cls, rate=None, volume=None, role=None):
        instance = cls()
        instance.update_params(rate, volume, role)
        return instance

    def _device(self):
        """动态获取当前线程上下文的设备（多开各任务操作各自的模拟器）"""
        from scripts.task.context import current_device
        return current_device()

    def readDialogue(self):
        detect = Detect()          # 本帧唯一截图：选项/对话框/名牌/正文共用同一帧
        pending = self._pending_text
        self._pending_text = None
        option = detect.isOption(refresh=False)
        if option:
            # detectOption 恒确认（无内容也直接点）；坐标用 isOption 的返回值
            bars = detect.optionBars(refresh=False)   # 本帧唯一一次条匹配：下传共用
            self.detectOption(bars)
            tap = option
            bi = _nearest_bar(option[1], bars)
            if bi is not None:
                self._click_bar = bi                       # isOption 落点在第几条
                tap = (option[0], bars[bi])                # 按「第几条」精确落点
            # 固定两次短按：首次可能落在动画期被吃掉，第二次兜底；
            # wait 是点击后等待，按压本身仅 10ms，不会触发长按
            self._device().touch(tap, OPTION_TAP_WAIT_MS)
            schedule.sleep(OPTION_TAP_INTERVAL_S)
            self._device().touch(tap, OPTION_TAP_WAIT_MS)
            self._after_option_click()
        schedule.sleep(0.1)
        if detect.isDailogue(refresh=False):
            self.detectDailogue(detect, pending)
            self._device().touch((0.1, 0.5),500)
            self._pending_text = self._wait_text_change()   # 等切句+稳定，文本留给下一轮
        
    def has_text(self, txt):
        """检查文本是否包含可读内容"""
        return bool(re.search(r'[\u4e00-\u9fa5A-Za-z]', txt))

    def _get_aligner(self) -> AtlasAligner:
        """按当前服区懒加载对齐器与语音引擎（cfg.region 切换时重建）

        region 在任务配置 Config 上（GUIConfig 无此字段）：经 cfg 代理取
        任务上下文配置，主线程回退 UI 配置——与 fgoDetect 的区域选择同链路"""
        region = cfg_proxy.region.value
        if self._aligner is None or self._aligner.region != region:
            if self._engine is not None:
                self._engine.close()      # 旧 worker 退出，防线程泄漏
            if self._aligner is not None:
                self._aligner.close()     # 旧检索 worker 退出
            self._aligner = AtlasAligner(AtlasClient(
                region, gender_provider=lambda: cfgGUI.gender.value))
            self._engine = VoiceEngine(
                self._aligner.client,
                resolver=self.get_or_assign_voice,
                stop_event=eisyouStop,
                rate_provider=lambda: self.rate,
            )
        return self._aligner

    def _engine_ready(self) -> bool:
        """引擎就绪且开关开启；未就绪时一律走现状路径"""
        return self._engine is not None and cfgGUI.atlasEnabled.value

    def _align(self, name: str, txt: str) -> Optional[AlignResult]:
        """Atlas 对齐；开关关闭/网络失败/异常时返回 None，走 OCR 原文（§16.7）。

        仅在朗读线程调用（§16.10：feed 仅本地操作；检索在对齐器后台 worker）"""
        if not cfgGUI.atlasEnabled.value:
            return None
        try:
            return self._get_aligner().feed(name, txt)
        except AtlasUnavailable as e:
            logger.debug(f'atlas 不可用，走 OCR 原文: {e}')
        except Exception as e:
            logger.warning(f'atlas 对齐异常，走 OCR 原文: {e}')
        return None

    def try_quest_hint(self) -> None:
        """关卡入口标题直连（§16.5 P4）：OCR 弹窗标题 → 任务索引 → 候选剧本。

        调用时机：仅过主线 PrewarInspection（AP 识别成功后弹窗在屏）；
        eisyou 手动听书不触发（弹窗早已不在屏），未锁定时靠检索兜底；
        弹窗不在/识别失败/索引不可用均静默跳过"""
        if not cfgGUI.atlasEnabled.value:
            return
        try:
            title = Detect().getQuestTitle()
            if title and self.has_text(title):
                self._get_aligner().set_quest_hint(title)
                logger.info(f'关卡标题提示：{title.strip()}')
        except Exception as e:
            logger.debug(f'关卡标题直连跳过: {e}')

    def _canonical_role(self, role: str) -> str:
        """本地角色名库纠错（§16.7 P4）：OCR 名模糊映射到权威名，
        使同一角色在不同 OCR 变体下命中同一配音表条目"""
        if self._aligner is None or not role:
            return role
        best, best_r = role, 0.0
        for name in self._aligner.name_bank():
            r = SequenceMatcher(None, role.strip(), name).ratio()
            if r > best_r:
                best, best_r = name, r
        return best if best_r >= VOICE_MATCH_RATIO else role

    def _prefill_roles(self, res: AlignResult) -> None:
        """锁定成功：全本 pages 说话人一次补齐（单次整表合并写盘）"""
        try:
            with self.voice_lock:
                current = dict(cfgGUI.role.value or {})
                added = {}
                for speaker in self._aligner.speakers():
                    role, voice = self._resolve_voice(speaker)
                    name = roles.canonical(role)
                    if name and name not in current and name not in added:
                        added[name] = voice
                self._write_roles(added)
        except Exception as e:
            logger.warning(f'配音表预填充异常: {e}')

    def _update_progress(self, progress):
        """本节进度 → 状态区（当前页/总页数）；仅页序号变化时发；(0,0) 表示未锁定"""
        if progress == self._last_progress:
            return
        self._last_progress = progress
        current, total = progress
        signal.ttsPage.emit(f'{current}/{total} 页' if total else '--/-- 页')

    def clear_voice_cache(self) -> int:
        """清理语音缓存（磁盘 mp3 + 内存热缓存），返回删除文件数（§16.8 P4）"""
        count = 0
        if self._engine is not None:
            count = self._engine.clear_cache()
        else:
            try:
                count = AtlasClient(cfg_proxy.region.value).clear_tts_cache()
            except Exception as e:
                logger.warning(f'语音缓存清理异常: {e}')
        if count:
            logger.info(f'语音缓存已清理：{count} 个文件')
        return count

    def _prefetch(self, res: AlignResult) -> None:
        """锁定确认/扩窗重确认 → 后台续建整节缓存（§16.6/16.7）"""
        if not self._engine_ready() or not (res.locked_now or res.jumped):
            return
        if res.locked_now:
            self._prefill_roles(res)
            logger.info(f'已锁定 {res.script_id}（{res.progress[1]} 页）')
        else:
            logger.info(f'快进接续：{res.progress[0]}/{res.progress[1]} 页')
        try:
            queued = self._engine.ensure_section(res.script_id, res.page.index,
                                                cfgGUI.masterName.value)
            if queued:
                logger.info(f'预合成入队 {queued} 页')
        except Exception as e:
            logger.warning(f'预合成调度异常: {e}')

    def _preset_audio(self, speaker: str, text: str) -> Optional[Tuple[str, str, Optional[bytes]]]:
        """锁定路径缓存查找：命中 (key, voice, bytes)，未命中 (key, voice, None)"""
        if not self._engine_ready():
            return None
        try:
            return self._engine.get_audio(speaker, text)
        except Exception as e:
            logger.warning(f'语音缓存读取异常: {e}')
            return None

    def _store_audio(self, key: Optional[str], data: bytes) -> None:
        """同步合成结果回填（§16.6：未命中同步合成并回填）"""
        if key and self._engine is not None and data:
            try:
                self._engine.store(key, data)
            except Exception as e:
                logger.warning(f'语音缓存回填异常: {e}')

    def reset_read_state(self):
        """清空去重/提示状态（新一次听书从干净状态开始）"""
        self._last_read = ''
        self._last_key = None
        self._last_option_panel = None
        self._force_next = False
        self._click_bar = None
        self._click_block = None
        self._pending_text = None

    def _wait_text_change(self, timeout_s: float = 8.0) -> Optional[str]:
        """触摸后等待下一句文字显示完成（§16.7：严格点一句读一句）。

        完成标志沿用旧循环的对话框菱形（DIALOGUE 模板，右下角 ROI）：
        触摸后本页标志先消失、新一页文字打完后再出现；等待阶段只做模板
        匹配（每轮一次整屏截图，不上正文 OCR），标志出现后只做一次正文
        OCR。标志始终不消失视为触摸未生效，交下一轮重拍；超时且锁定态
        时置 _force_next"""
        _t0 = time.monotonic()
        deadline = _t0 + timeout_s
        gone = False
        while time.monotonic() < deadline:
            schedule.sleep(0.12)
            dlg = Detect.cache.isDailogue()          # 完成标志：刷新截图 + 模板匹配
            if dlg:
                if gone:
                    txt = Detect.cache._ocrText((0.02, 0.765, 0.93, 0.98), refresh=False)
                    if txt and normalize(txt) != self._last_read:
                        return txt                   # 唯一一次正文 OCR，直接用于朗读
                    return None                      # 仍是上一句：交下一轮重拍
                if time.monotonic() - _t0 > 1.5:
                    return None                      # 标志始终未消失：触摸未生效
            else:
                gone = True
                if Detect.cache.isOption(refresh=False):
                    return None                      # 选项面板交下一轮 detectOption
        try:
            if self._aligner is not None and self._aligner.is_locked:
                self._force_next = True
        except Exception:
            pass
        return None

    def _aligner_same_screen(self, norm: str) -> bool:
        """锁定态同屏判断（页级去重）：OCR 文本仍对应当前已读页"""
        try:
            aligner = self._aligner
            return bool(aligner and aligner.peek_same_page(norm))
        except Exception as e:
            logger.debug(f'同屏判断异常: {e}')
            return False

    def detectDailogue(self, detect=None, pending=None):
        """检测对话文本；detect 为本轮唯一帧，pending 为上一轮等待已识别的稳定正文"""
        detect = detect or Detect()
        name = detect._ocrSingleText((0.02,0.68,0.3,0.77), refresh=False)
        if not self.has_text(name):
            name = "？？？" if "？" in name or "?" in name else '旁白'

        txt = pending if pending is not None else \
            detect._ocrText((0.02,0.765,0.93,0.98), refresh=False)
        if txt and self.has_text(txt):
            norm = normalize(txt)
            forced = self._force_next
            self._force_next = False
            if not forced and self._aligner_same_screen(norm):
                logger.debug('屏幕未翻页，跳过重复朗读')
                schedule.sleep(0.3)
                return
            key = ('O', normalize(name), norm)   # 未锁定键可先算：角色+文本（不同角色同台词都要读）
            if key == self._last_key and not forced:
                logger.debug('同句同角色去重，跳过朗读（不重复喂对齐器）')
                schedule.sleep(0.3)
                return
            if forced and self._aligner is not None and self._aligner.is_locked:
                res = self._aligner.force_step(1)   # 超时只推进一页，不做整本检索
            else:
                res = self._align(name, txt)

            if res is not None and res.unlocked_now:
                logger.info('剧本对齐失配，已切回 OCR')   # 别让状态栏停留在旧「已锁定」
                self._update_progress((0, 0))                  # 未锁定：显示 --/-- 页
            if res is not None and res.locked:
                self._update_progress(res.progress)             # 状态区：当前节页序号/总页数
                key = ('P', res.script_id, res.page.index)
                if key == self._last_key and not forced:
                    logger.debug('同页去重，跳过朗读')
                    return
                spoken = render_master(res.page.text, cfgGUI.masterName.value)   # [%1] → 配置名，对齐流不受影响
                signal.logText.emit(res.speaker, spoken.replace('\n', ''))   # 权威文本入对话记录（单行）
                self._prefetch(res)
                self.read(res.speaker, spoken,
                          preset=self._preset_audio(res.speaker, spoken))
                try:
                    self._aligner.mark_page_read(res.script_id, res.page.index)
                except Exception as e:
                    logger.debug(f'已读标记失败: {e}')
            else:
                signal.logText.emit(name, txt.replace('\n', ''))
                self.read(name, txt)
            self._last_key = key
            self._last_read = norm

    def _option_authority(self, lines, bar_count):
        """锁定态逐行比对就近剧本选项块：只返回匹配上的行（一行对一页）

        条数允许 ±1（OCR 拆/合行）；对不上的行丢弃，不朗读。未锁定返回 None"""
        if self._aligner is None or not self._aligner.is_locked:
            return None
        pages = self._aligner.option_pages(limit=bar_count)
        if not pages:
            return None
        if abs(bar_count - len(pages)) > 1:
            logger.debug(f'选项条数 {bar_count} 与剧本 {len(pages)} 不一致（允许 ±1）')
            return None
        matched = self._match_pages(lines, pages)
        if not matched:
            return None
        return [(speaker, spoken) for _, speaker, spoken in matched]

    @staticmethod
    def _match_pages(lines, pages):
        """逐行 ↔ 页一对一文本相似度匹配（保留原判定口径），返回 [(序号, speaker, 读白)]"""
        used, out = set(), []
        for line in lines:
            l_norm = strip_punct(normalize(line))   # 双方都去标点再比，标点差异不参与相似度
            if not l_norm:
                continue
            best_i, best_r = None, 0.0
            for i, page in enumerate(pages):
                if i in used:
                    continue
                p_norm = strip_punct(normalize(option_spoken(page.text)))
                if not p_norm:
                    continue                        # 剧本页同样无文字：无可比内容
                r = SequenceMatcher(None, l_norm, p_norm).ratio()
                if (r >= 0.45 or l_norm in p_norm or p_norm in l_norm) and r > best_r:
                    best_i, best_r = i, r
            if best_i is not None:
                used.add(best_i)
                page = pages[best_i]
                out.append((best_i, page.speaker or '御主',
                            render_master(option_spoken(page.text), cfgGUI.masterName.value)))
        return out or None

    def _block_near_cursor(self):
        """锁定态取 cursor 之后最近的选项块（含分支起止）；不可用返回 None"""
        if self._aligner is None:
            return None
        try:
            if not self._aligner.is_locked:
                return None
            return self._aligner.current_block()
        except Exception as e:
            logger.debug(f'选项块获取异常: {e}')
            return None

    def _after_option_click(self):
        """点击后按「第几条」乐观跳转到该分支，并登记其余分支待下一屏验证；
        不在此预合成：等 _resolve_pending 用 OCR 确认分支后由 _prefetch 补"""
        if self._click_bar is None or self._click_block is None or self._aligner is None:
            return
        block, bi = self._click_block, self._click_bar
        self._click_block = None
        self._click_bar = None
        try:
            if bi >= len(block.opts):
                return
            res = self._aligner.begin_branch(block, bi)
            if res is not None and res.locked_now:
                self._prefetch(res)     # 末块无正文 → 已主动切入下一本，续建缓存
        except Exception as e:
            logger.debug(f'分支跳转异常: {e}')

    def _same_option_panel(self, lines) -> bool:
        """面板同一性（相似度判定，非精确哈希）：行数一致 + 逐位置行相似度
        全部 ≥ OPTION_LINE_RATIO 且均值 ≥ OPTION_PANEL_RATIO。

        位置参与比较：同一问题换了选项/顺序 → 对应行相似度骤降，判为新面板；
        OCR 错字与尾部差异 → 仍判同一面板（阈值见模块常量）"""
        prev = self._last_option_panel
        if not prev or len(prev) != len(lines):
            return False
        # 去标点后比较：短选项的「？」等共用标点会虚高相似度（掩盖换选项）
        ratios = [SequenceMatcher(None, strip_punct(normalize(a)),
                                  strip_punct(normalize(b))).ratio()
                  for a, b in zip(prev, lines)]
        return min(ratios) >= OPTION_LINE_RATIO and sum(ratios) / len(ratios) >= OPTION_PANEL_RATIO

    @staticmethod
    def _option_rows(items, bars, origin_y):
        """OCR 行框 → 每条高亮条一行：行框中心在条中心 ±OPTION_ROW_TOL 内才保留

        同一行被 OCR 拆成多框时合并；落在条外/条间的杂字直接丢弃；
        返回行数不超过高亮条数"""
        groups = [[] for _ in bars]
        for text, (_, cy) in items:
            text = (text or '').strip()
            if not text:
                continue
            y = origin_y + cy
            idx = _nearest_bar(y, bars)
            if idx is not None:
                groups[idx].append(text)
        return [''.join(g).strip() for g in groups if g]

    def detectOption(self, bars=None) -> None:
        """识别选项面板：整带仅 OCR 一次，再用高亮条纵向中心筛掉条外行

        bars 由调用方传入（readDialogue 已匹配，本帧不重复匹配）；直呼（测试）
        不传时自查一次。无返回值：点击坐标由调用方 isOption 提供，三种"无内容"
        情况（无条/无 OCR 行/几何 0 行）与纯标点/空行一样直接确认点击、不朗读；
        有文字时锁定态优先剧本权威文本，对不上则降级为 OCR 文本现场朗读"""
        self._click_bar = None
        self._click_block = None
        detect = Detect.cache
        if bars is None:
            bars = detect.optionBars(refresh=False)
        if not bars:
            # 快路径：无高亮条直接确认，连整带 OCR 都省掉
            logger.debug('选项无高亮条，直接确认点击')
            return
        items = detect._ocrCoordinate(OPTION_OCR_AREA, refresh=False, padding=0) or []
        if not items:
            logger.debug('选项整带 OCR 无行，直接确认点击')
            return
        _, y1, _, _ = detect._rect(OPTION_OCR_AREA)
        rows = self._option_rows(items, bars, y1)
        if not rows:
            logger.debug('选项几何筛选 0 行，直接确认点击')
            return
        if all(not strip_punct(normalize(line)) for line in rows):
            # 几何已通过但没有任何可读文字（纯标点/空行）：不比对剧本/长度，
            # 直接确认放行点击；无可读内容故不朗读
            logger.info('选项行无文字（纯标点/空行），跳过匹配直接确认点击')
            self._last_option_panel = list(rows)
            schedule.sleep(0.1)
            return
        forced = self._force_next
        self._force_next = False
        if not forced and self._same_option_panel(rows):
            # 同一面板仍在上屏：不重复朗读，但仍返回确认让调用方照常点击
            logger.debug('选项面板未变，跳过重复朗读')
            schedule.sleep(0.3)
            return
        block = self._block_near_cursor()
        authority = None
        if block is not None:
            matched = self._match_pages(rows, block.pages)
            if matched:
                authority = [(speaker, spoken) for _, speaker, spoken in matched]
                self._click_block = block     # 权威命中：点击后按序号跳转该分支
        if authority is None:
            authority = self._option_authority(rows, len(bars))
        if authority:
            for speaker, spoken in authority:
                signal.logText.emit(speaker, spoken.replace('\n', ''))
                self.read_option(speaker, spoken)
        else:
            # 权威对不上（锁定窗口有页但失配）、未锁定、或窗口无页：
            # 降级为 OCR 原文现场朗读，然后照常点击，避免"不读不点"卡住
            for line in rows:
                signal.logText.emit('御主', line.replace('\n', ''))
                spoken = OPTION_PREFIX_RE.sub('', line).strip()
                self.read_option('御主', spoken or line)
        self._last_option_panel = list(rows)

    def read_option(self, speaker, text):
        """选项独立播放（§16.7）：复用 edge_play 的合成/播放，不占用对话播放锁；
        预设 key 与 ensure_section 预合成一致（option_spoken），命中即零合成等待"""
        preset = self._preset_audio(speaker, text)
        try:
            self.loop.run_until_complete(self.edge_play(speaker, text, preset))
        except Exception as e:
            logger.debug(e)


    def read(self, role, text, preset=None):
        """朗读文本；preset=(key, voice, bytes|None) 走缓存链路（见 edge_play）"""
        with self._lock:
            try:
                if self.loop.is_running():
                    future = asyncio.run_coroutine_threadsafe(
                        self.edge_play(role, text, preset),
                        self.loop
                    )
                    future.result()
                else:
                    self.loop.run_until_complete(self.edge_play(role, text, preset))
            except Exception as e:
                logger.debug(e)

    def amplitude_map_logarithmic(self, value, min_gain=-40.0, max_gain=0.0):
        """线性控制值(0-10) → 线性增益系数(0.0-1.0)；对数曲线映射更接近分贝感知，
        min_gain/max_gain 单位 dB"""
        normalized = max(0.0, min(10.0, value)) / 10.0
        import math
        # 对数映射：添加1e-9避免log(0)错误
        gain_db = min_gain + (max_gain - min_gain) * math.log10(1e-9 + 10 * normalized) / 1.0
        
        return 10.0 ** (gain_db / 20.0)

    async def edge_play(self, role, text, preset=None):
        """执行语音合成和播放；preset=(key, voice, bytes|None) 走缓存链路（§16.6）

        合成语速取当前配置值（入缓存 key），音量恒为 '+0%'：音量不进 key，
        播放期统一增益（2×对数映射，与原 data*2 + edge 音量在默认值下等效）"""
        max_retries = 3
        retry_count = 0
        while retry_count < max_retries:
            try:
                rate = format_rate(self.rate)   # 合成期语速；播放期不做变速
                if preset is not None and preset[2] is not None:
                    # 缓存/预合成命中：直接播放（零等待）
                    key, voice, audio_bytes = preset
                    audio_bytes = bytearray(audio_bytes)
                else:
                    backfill = preset is not None   # 锁定路径未命中：合成后回填
                    if backfill:
                        key, voice, _ = preset      # 缓存未命中：按预定 voice 合成
                    else:
                        # UNLOCKED 现状路径：不入缓存（避免 OCR 误识污染持久缓存）
                        voice = self.get_or_assign_voice(role)
                    communicate = Communicate(text=text, voice=voice,
                                              rate=rate, volume='+0%')
                    audio_bytes = bytearray()
                    async for chunk in communicate.stream():
                        if chunk["type"] == "audio":
                            audio_bytes += chunk["data"]
                    if not audio_bytes:
                        raise Exception("获取音频数据为空")
                    # 回填缓存（§16.6）；打断丢弃播放前也先入库
                    if backfill:
                        self._store_audio(key, bytes(audio_bytes))
                # 停止请求可能发生在合成期间：仅 eisyou 朗读路径响应，不播放该句
                if self._eisyou_active and eisyouStop.is_set():
                    return
                schedule.sleep(0)
                with io.BytesIO(audio_bytes) as f:
                    data, samplerate = sf.read(f, dtype='float32')
                    gain = 2 * self.amplitude_map_logarithmic(self.volume)
                    sd.play(data * gain, samplerate)
                    sd.wait()
                schedule.sleep(0)
                break
            except ScriptStop:
                return
            except Exception as e:
                retry_count += 1
                logger.warning(f"语音合成或播放失败，尝试第 {retry_count} 次重试: {str(e)}")
                if retry_count >= max_retries:
                    logger.error(f"语音合成或播放失败，已达最大重试次数 {max_retries}: {str(e)}")
                    return
                schedule.sleep(0.1)  

    def _resolve_voice(self, role):
        """角色 → (纠错后角色名, 音色键)；不写盘（供锁定批量与朗读路径共用）"""
        role = self._canonical_role(role or '')    # 名库纠错：OCR 名 → 权威名
        voice = roles.resolve(
            role, self.role, roles.default(VOICE_KEYS), self._voice_assign,
            VOICE_KEYS, DEFAULT_VOICE_KEY)[0]
        return role, voice

    def get_or_assign_voice(self, role):
        """角色 → 音色键：UI 精确 → UI 归一化 → 内置表 → 进程缓存 → 确定性兜底"""
        with self.voice_lock:
            role, voice = self._resolve_voice(role)
            if voice not in ALLVOICE:
                # gui.json 手填坏键防御：不炸线程、坏值不落盘
                logger.warning(f'角色 {role!r} 音色 {voice!r} 不在 ALLVOICE，回落默认')
                voice = DEFAULT_VOICE_KEY
            self._remember_role(role, voice)           # 只补缺，不覆盖 UI 已有音色
            return ALLVOICE[voice]

    def _write_roles(self, added):
        """新增角色一次性合并写盘 + 通知界面；已有 key 一律不动，无新增不写"""
        if not added:
            return
        current = dict(cfgGUI.role.value or {})
        added = {k: v for k, v in added.items() if k not in current}
        if not added:
            return
        merged = {**current, **added}
        try:
            gui_set(cfgGUI.role, merged)
        except Exception as e:
            logger.warning(f'配音表回写失败: {e}')   # 不静默；下次确定音色会自然重试
            return
        signal.roleUpdated.emit(merged)

    def _remember_role(self, role, voice):
        """朗读路径：确定单个角色音色即补写（删行后下次解析立刻补回）"""
        name = roles.canonical(role)
        if not name or name in (cfgGUI.role.value or {}):
            return
        self._write_roles({name: voice})

