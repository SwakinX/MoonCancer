# coding:utf-8
"""剧本对齐器：OCR 文本 → 权威剧本页定位（设计文档 §16.5）。

状态机：
  UNLOCKED ──攒≥2页 OCR 且检索+验证通过──► LOCKED(scriptId, cursor)
      ▲                                          │
      │      失配 → 扩窗重对齐（cursor 前向 → 剩余 → 全剧本，命中即跳转）
      └────────────── 连续 3 页全剧本无命中 ──────┘

- 对齐在「字符流」上滑窗（SequenceMatcher.ratio），页是流上的区间标注；
  滑窗按 step 采样（性能取舍，step ≤ L/6），由 0.6 阈值的容错余量覆盖采样偏差；
- 两档归一化对称作用于查询与流：一档去空白，二档再去标点（OCR 丢/错标点容错）；
- OCR 名牌作第二评分信号（权重低，仅参与过阈值判定，不改变窗口选择）；
- 战斗/插播后优先在相邻剧本内本地验证（秒重锁，零网络）；
- 线程模型（§16.10）：feed 仅在朗读线程调用且只做本地操作（滑窗/缓冲/邻居验证），
  **UNLOCKED 检索与候选下载在后台 worker 执行**（_state_lock 串行化状态变更），
  朗读循环永不等待网络——锁定在后台落地，下一页起自动切权威文本；
- 网络失败一律静默降级，朗读不受影响（§16.8）。
"""
import queue as queue_mod
import threading
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import List, Optional, Tuple

from scripts.voice.atlas import AtlasClient, AtlasUnavailable
from common.logger import get_logger
from scripts.voice.script_parser import Page, ParsedScript, OptionBlockView, normalize, strip_punct

logger = get_logger('fgoAligner')

RATIO_THRESHOLD = 0.6      # 接受阈值（OCR 错字容错）
NAME_BONUS = 0.05          # 名牌命中的评分加成（第二信号，权重低）
NAME_RATIO = 0.7           # 名牌命中判定阈值
LOOKAHEAD = 1500           # LOCKED 前向搜索窗口（字符）
UNLOCK_MISS = 3            # 连续全剧本失配 N 页 → 回 UNLOCKED（OCR 乱码容错）
BUFFER_SIZE = 3            # UNLOCKED 滚动缓冲页数
SEARCH_EVERY = 2           # UNLOCKED 每 N 页最多检索一次
SEARCH_CANDIDATES = 3      # 每次检索最多解析验证的候选数（限速下控制成本）
MIN_QUERY_LEN = 6          # 检索查询最小归一化长度
MIN_VALID_LEN = 2          # 有效对齐文本的最小去标点长度（"……"等纯标点页跳过）
MAX_OPTION_PAGES = 8       # 单个选项块的页数上界（防御异常剧本）
OPTION_LOOKAHEAD = 20      # 选项定位就近窗口（页）：避免全本选项文本误配
WORKER_POLL = 1.0          # 检索 worker 空转轮询间隔（秒）

_SKIP_NAME_QUERIES = {'旁白', '？？？', '御主', ''}


@dataclass
class AlignResult:
    """feed 的对齐结果；locked=False 时调用方走 OCR 原文（§16.7）"""
    locked: bool = False
    script_id: str = ''
    page: Optional[Page] = None          # 锁定时命中的权威页
    speaker: str = ''                    # 权威说话人
    jumped: bool = False                 # 非常规推进（快进/回翻）后的重对齐命中
    locked_now: bool = False             # 本次 feed 刚完成锁定确认（触发整节预合成）
    unlocked_now: bool = False           # 本次 feed 刚因连续失配解锁（状态栏提示用）
    progress: Tuple[int, int] = (0, 0)   # (当前页, 总页数)


class AtlasAligner:
    """UNLOCKED ⇄ LOCKED 状态机；feed 不阻塞（网络在后台 worker），失败静默降级"""
    UNLOCKED, LOCKED = 0, 1

    def __init__(self, client: AtlasClient, ratio: float = RATIO_THRESHOLD,
                 background: bool = True):
        self.client = client
        self.ratio_threshold = ratio
        self.background = background      # False：检索在调用线程内联执行（测试用）
        self.state = self.UNLOCKED
        self._buffer: List[Tuple[str, str]] = []   # [(名牌, 归一化正文)] 滚动缓冲
        self._pages_since_search = 0
        self._script: Optional[ParsedScript] = None
        self._cursor = 0                            # 当前页序号
        self._miss_streak = 0                       # 连续全剧本失配页数
        self._neighbors: List[ParsedScript] = []    # 相邻剧本预解析（秒重锁）
        self._hints: List[ParsedScript] = []        # 关卡标题直连候选（§16.5 P4）
        self._name_bank: List[str] = []             # 本地角色名库（charaSet 累积，§16.7）
        self._just_locked = False                   # 待随下一枚锁定结果上抛（§16.6）
        self._last_entry: Optional[Tuple[str, str]] = None  # 最近一次 feed（锁定锚定当前屏）
        self._read_mark: Tuple[str, int] = ('', -1)  # 最近已朗读页（peek 同屏基准）
        # 分支待确认：点击某条后乐观跳转，下一屏用 (选项序号, 分支起点) 候选验证
        self._pending_branch: Optional[Tuple[str, int, List[Tuple[int, int]]]] = None
        try:
            self._name_bank = client.load_character_bank()
        except Exception as e:
            logger.debug(f'角色名库加载失败: {e}')
        self._state_lock = threading.RLock()        # 串行化状态变更（feed/worker/关停）
        self._jobs: 'queue_mod.Queue' = queue_mod.Queue()
        self._job_thread: Optional[threading.Thread] = None
        self._shutdown = threading.Event()

    @property
    def region(self) -> str:
        return self.client.region

    def close(self) -> None:
        """关停检索 worker（换服区重建前调用，防线程泄漏）"""
        self._shutdown.set()
        thread = self._job_thread
        # 等待在途任务收尾：worker 可能仍在写剧本缓存，join 后再返回避免释放目录时冲突
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)

    # ---- 对外主入口（朗读线程）----

    def feed(self, name: str, text: str) -> AlignResult:
        """喂入一页 OCR（名牌, 正文）；纯标点等无效文本不改变状态

        本地操作即时返回；UNLOCKED 检索交后台 worker，不阻塞朗读；
        LOCKED 末页的跨本取剧本在锁外进行（§16.10：持锁仅本地操作）"""
        ocr = normalize(text)
        if len(strip_punct(ocr)) < MIN_VALID_LEN:
            return AlignResult(locked=False)
        entry = (normalize(name or ''), ocr)
        self._last_entry = entry
        with self._state_lock:
            if self.state != self.LOCKED:
                return self._feed_unlocked(entry)
            # 末页且无待验证分支：预取下一本（锁外联网/读盘，持锁仅本地操作）
            need_next = (self._pending_branch is None
                         and self._cursor + 1 >= len(self._script.pages)
                         and getattr(self._script, 'next_script_id', ''))
        nxt = self._fetch_script(need_next) if need_next else None
        with self._state_lock:
            if self.state != self.LOCKED or self._script is None:
                return AlignResult(locked=False)   # 取剧本期间被 reset/换本：放弃本轮
            if self._pending_branch is not None:
                res = self._resolve_pending(entry)
                if res is not None:
                    return res
            return self._feed_locked(entry, nxt)

    # ---- 分支跳转（点击选项后）----

    def jump_to(self, page: int, reason: str = '') -> AlignResult:
        """直接把 cursor 移到指定页（O(1)，不走滑窗）；供分支/跨本跳转使用"""
        with self._state_lock:
            if self.state != self.LOCKED or self._script is None:
                return AlignResult(locked=False)
            page = max(0, min(int(page), len(self._script.pages) - 1))
            self._cursor = page
            self._miss_streak = 0
            self._read_mark = ('', -1)
            logger.info(f'页跳转：{self._script.script_id} 第 {page + 1} 页'
                        f'{("（" + reason + "）") if reason else ""}')
            return self._result(jumped=True)

    def jump_script(self, script_id: str, page: int = 0) -> AlignResult:
        """跨本主动切换：加载下一本并锁定到指定页；失败保持原状态（朗读回落 OCR）"""
        if self._script is not None and self._script.script_id == script_id:
            return self.jump_to(page, '跨本复位')
        script = self._fetch_script(script_id)
        if script is None or not script.pages:
            logger.warning(f'下一本剧本 {script_id} 不可用，保持当前对齐')
            return AlignResult(locked=False)
        with self._state_lock:
            self._last_entry = None      # 禁止旧屏锚点校正，严格从指定页开始
            self._lock_on(script, min(max(page, 0), len(script.pages) - 1))
            self._pending_branch = None
            return self._result(jumped=True)

    def current_block(self) -> Optional[OptionBlockView]:
        """cursor 之后最近的选项块（附 opts 页对象与 script_id），供选项权威比对与分支跳转"""
        with self._state_lock:
            if self.state != self.LOCKED or self._script is None:
                return None
            for b in self._script.blocks:
                if not b.opts:
                    continue
                if b.opts[0] >= self._cursor and b.opts[0] <= self._cursor + OPTION_LOOKAHEAD:
                    return OptionBlockView(b.id, b.opts, b.after, b.bodies,
                                           script_id=self._script.script_id,
                                           pages=[self._script.pages[i] for i in b.opts])
            return None

    def begin_branch(self, block: OptionBlockView, bi: int) -> AlignResult:
        """点击第 bi 条后乐观跳转到该分支首句，并登记全部分支起点待下一屏验证

        不在此时预合成：等 _resolve_pending 用 OCR 确认分支后以 jumped=True 触发；
        末块无正文的跨本切换先出锁再取剧本（§16.10：持锁仅本地操作）"""
        cross_id = ''
        with self._state_lock:
            if self.state != self.LOCKED or self._script is None:
                return AlignResult(locked=False)
            script = self._script
            if block.script_id != script.script_id:
                return AlignResult(locked=False)
            cands: List[Tuple[int, int]] = []
            for i, body in enumerate(block.bodies):
                start = body[0] if body else -1
                if start < 0:
                    start = block.after
                if 0 <= start < len(script.pages):
                    cands.append((i, start))
            target = -1
            for i, start in cands:
                if i == bi:
                    target = start
            if target < 0:
                target = block.after
            self._pending_branch = (script.script_id, block.id, cands)
            if target < 0:
                self._pending_branch = None
                nid = getattr(script, 'next_script_id', '')
                if not nid:
                    self._cursor = len(script.pages) - 1
                    self._miss_streak = 0
                    return self._result()
                cross_id = nid                # 末块无正文 → 主动切入下一本（出锁后取剧本）
            else:
                self._cursor = target
                self._miss_streak = 0
                self._read_mark = ('', -1)
                logger.info(f'分支跳转：{script.script_id} 第 {target + 1} 页（点击第 {bi + 1} 条）')
                return self._result(jumped=True)
        # 锁外：取剧本并提交切换（联网不持锁，避免阻塞其他线程）
        return self.jump_script(cross_id, 0)

    def _resolve_pending(self, entry: Tuple[str, str]) -> Optional[AlignResult]:
        """下一屏 OCR 验证分支：优先点击的那条，失败依次试同块其它分支

        全部不匹配返回 None（清 pending，交 _feed_locked 原路径兜底）"""
        name, ocr = entry
        pend = self._pending_branch
        if not pend:
            return None
        sid, _, cands = pend
        script = self._script
        if script is None or sid != script.script_id:
            self._pending_branch = None
            return None
        hit_page = None
        for _, start in cands:
            if start >= len(script.pages):
                continue
            hit = self._locate_from_page(script, ocr, name, start, LOOKAHEAD)
            if hit is not None and self._passes(hit[0]) \
                    and self._page_matches(script, ocr, hit[1]):
                hit_page = hit[1]
                break
        self._pending_branch = None
        if hit_page is None:
            return None
        self._cursor = hit_page
        self._miss_streak = 0
        self._read_mark = ('', -1)
        logger.info(f'分支确认：{script.script_id} 第 {hit_page + 1} 页')
        return self._result(jumped=True)

    def option_pages(self, max_ahead: int = OPTION_LOOKAHEAD,
                     limit: int = MAX_OPTION_PAGES) -> List[Page]:
        """当前 cursor 之后窗口内前 limit 个选项页（允许中间夹对白）

        扁平剧本里选项页可能被分支对白隔开（如第 13/18 页），不能只取连续段；
        limit 取检测到的条数，避免把下一个面板的选项一起收进来"""
        with self._state_lock:
            if self.state != self.LOCKED or self._script is None:
                return []
            pages = self._script.pages
            i, stop = self._cursor, min(len(pages), self._cursor + max_ahead)
            out: List[Page] = []
            while i < stop and len(out) < limit:
                if pages[i].is_option:
                    out.append(pages[i])
                i += 1
            return out

    def peek_same_page(self, text: str) -> bool:
        """锁定同屏判断：OCR 文本是否仍是「已读 cursor 页」（不推进状态，§16.7）。

        cursor 页尚未读过（如刚锁定）时恒 False——该页仍需朗读"""
        with self._state_lock:
            if self.state != self.LOCKED or self._script is None:
                return False
            if self._read_mark != (self._script.script_id, self._cursor):
                return False
            page = self._script.pages[self._cursor]
            r = SequenceMatcher(None, normalize(text), normalize(page.text)).ratio()
            return r >= RATIO_THRESHOLD

    def mark_page_read(self, script_id: str, index: int) -> None:
        """朗读层回写：该页音频已播出（peek 同屏判断的基准，§16.7）"""
        with self._state_lock:
            self._read_mark = (script_id, index)

    def force_step(self, n: int = 1) -> AlignResult:
        """切句等待超时的自愈：不检索，按一次触摸=一页直接前进 n 页（§16.7）

        超时说明触摸已发出但正文未稳定；直接推进避免整本扫描的耗时。
        若触摸实际未生效，会读早一页，下一屏由 peek 同屏判断纠回，不重复朗读"""
        with self._state_lock:
            if self.state != self.LOCKED or self._script is None:
                return AlignResult(locked=False)
            self._cursor = min(self._cursor + n, len(self._script.pages) - 1)
            self._miss_streak = 0
            return self._result()

    @property
    def is_locked(self) -> bool:
        with self._state_lock:
            return self.state == self.LOCKED

    def reset(self) -> None:
        """回 UNLOCKED；保留邻居剧本，便于秒重锁"""
        with self._state_lock:
            if self.state == self.LOCKED:
                logger.info('剧本对齐失配，回退 OCR 模式')
            self.state = self.UNLOCKED
            self._script = None
            self._cursor = 0
            self._miss_streak = 0
            self._read_mark = ('', -1)
            self._just_locked = False
            self._pending_branch = None

    # ---- LOCKED：本地增量对齐 + 逐步扩窗（§16.5.2/16.5.4）----

    def _feed_locked(self, entry: Tuple[str, str],
                     nxt: Optional[ParsedScript] = None) -> AlignResult:
        name, ocr = entry
        script, prev = self._script, self._cursor
        # 1) 下一页起前向 LOOKAHEAD（一档→二档）：同文本连页（角色轮替复述等）
        #    也能正确推进；同屏重 OCR 由朗读层 peek 拦截，不会走到这里
        if prev + 1 < len(script.pages):
            hit = self._locate_from_page(script, ocr, name, prev + 1, LOOKAHEAD)
            if hit is None or not self._passes(hit[0]):
                hit = self._locate_range(script, ocr, name, prev + 1)
        else:
            hit = None
        # 2) 已读至末页且仍对不上 → 主动切入下一本验证（只前进一本，失败回落原路径）
        #    nxt 由 feed 在锁外预取传入；确为本剧本的下一本才使用（防取剧本期间换本）
        if (hit is None or not self._passes(hit[0])) and prev + 1 >= len(script.pages):
            if (nxt is not None and nxt.pages
                    and nxt.script_id == getattr(script, 'next_script_id', '')):
                h2 = self._locate_from_page(nxt, ocr, name, 0, LOOKAHEAD)
                if h2 is None or not self._passes(h2[0]):
                    h2 = self._locate_range(nxt, ocr, name, 0)
                if (h2 is not None and self._passes(h2[0])
                        and self._page_matches(nxt, ocr, h2[1])):
                    logger.info(f'跨本切换：{script.script_id} 已读至末页 → '
                                f'{nxt.script_id} 第 {h2[1] + 1} 页')
                    self._lock_on(nxt, h2[1])
                    return self._result(jumped=True)
        # 3) 扩窗：全剧本（含回退区域与末页，覆盖回翻）
        if hit is None or not self._passes(hit[0]):
            hit = self._locate_range(script, ocr, name, 0)
        if hit is None or not self._passes(hit[0]):
            return self._register_miss()
        _, page, _ = hit
        if not self._page_matches(script, ocr, page):
            logger.debug(f'命中页与屏上文本不符（第 {page + 1} 页），不推进')
            return self._register_miss()
        jumped = page != prev + 1     # 非常规推进（快进/回翻）才算跳转
        self._cursor = page
        self._miss_streak = 0
        return self._result(jumped=jumped)

    def _register_miss(self) -> AlignResult:
        """失配计数；连续 UNLOCK_MISS 次熔断回 UNLOCKED（§16.5.4）"""
        self._miss_streak += 1
        logger.info(f'剧本对齐失配 {self._miss_streak}/{UNLOCK_MISS}，本页不推进')
        if self._miss_streak >= UNLOCK_MISS:
            self.reset()
            return AlignResult(locked=False, unlocked_now=True)
        return AlignResult(locked=False)

    # ---- UNLOCKED：攒页 → 邻居秒重锁 / 后台检索（§16.5.1-16.5.3）----

    def _feed_unlocked(self, entry: Tuple[str, str]) -> AlignResult:
        self._buffer.append(entry)
        del self._buffer[:-BUFFER_SIZE]
        self._pages_since_search += 1
        if self._try_lock_from(self._hints, clear_hints=True):   # 标题直连优先（免检索）
            return self._result()
        if self._try_lock_from(self._neighbors):                 # 邻居本地验证（零网络）
            return self._result()
        if self._pages_since_search >= SEARCH_EVERY:
            self._pages_since_search = 0
            self._submit_search()
        return self._result()

    def _try_lock_from(self, scripts: List[ParsedScript],
                       clear_hints: bool = False) -> bool:
        """候选组逐个验证（≥2 页单调），命中即锁定；hints 命中后清空。

        邻居刷新交后台 worker（'neighbors' 任务）——feed 全程零网络（§16.10）"""
        for s in scripts:
            cursor = self._verify(s, self._buffer)
            if cursor is not None:
                with self._state_lock:
                    self._lock_on(s, cursor)
                if clear_hints:
                    self._hints = []
                if self.background:
                    self._ensure_job_worker()
                    self._jobs.put(('neighbors', s.script_id))
                else:
                    self._load_neighbors(s.script_id)   # 内联模式（测试）
                return True
        return False

    def _verify(self, script: ParsedScript,
                entries: List[Tuple[str, str]]) -> Optional[int]:
        """缓冲页在该剧本中 ≥2 页单调命中才认可；返回最后一页序号（§16.5.3）"""
        last, hits = None, 0
        for name, ocr in entries:
            hit = self._locate_range(script, ocr, name, 0)
            if hit is None or not self._passes(hit[0]):
                continue
            page = hit[1]
            if last is not None and page <= last:
                continue   # 非单调（重复句等）不计入
            last, hits = page, hits + 1
        return last if hits >= 2 else None

    def _submit_search(self) -> None:
        """检索任务交后台 worker（不阻塞朗读）；background=False 时内联（测试）"""
        entries = list(self._buffer)
        if self.background:
            self._ensure_job_worker()
            if self._jobs.qsize() >= 1:   # 已有待处理检索：本页跳过，下轮再试
                logger.debug('已有检索任务排队，本页跳过检索')
                return
            self._jobs.put(('search', entries))
        else:
            self._run_job(('search', entries))

    def _ensure_job_worker(self) -> None:
        if self._job_thread is None or not self._job_thread.is_alive():
            self._job_thread = threading.Thread(target=self._job_loop, daemon=True,
                                                name='AtlasSearch')
            self._job_thread.start()

    def _job_loop(self) -> None:
        while not self._shutdown.is_set():
            try:
                job = self._jobs.get(timeout=WORKER_POLL)
            except queue_mod.Empty:
                continue
            try:
                self._run_job(job)
            except Exception as e:
                logger.warning(f'检索任务异常: {e}')

    def _run_job(self, job: Tuple[str, list]) -> None:
        kind, payload = job
        if kind == 'search':
            self._search_lock(payload)    # 网络+验证在 worker，不持状态锁
        elif kind == 'hint':
            self._resolve_hint(payload)
        elif kind == 'neighbors':
            self._load_neighbors(payload)

    def set_quest_hint(self, title: str) -> None:
        """关卡入口标题直连（§16.5 P4）：标题 → 任务索引 → 候选剧本

        解析在后台 worker（background=False 时内联）；候选经 _verify 优先
        于邻居/检索使用，锁定后清空"""
        title = normalize(title)
        if len(title) < 4:
            return
        if self.background:
            self._ensure_job_worker()
            self._jobs.put(('hint', title))
        else:
            self._run_job(('hint', title))

    def _resolve_hint(self, title: str) -> None:
        try:
            matches = self.client.match_quests(title)
        except AtlasUnavailable as e:
            logger.debug(f'任务索引不可用，标题直连跳过: {e}')
            return
        if not matches:
            logger.info(f'标题直连：标题「{title}」未命中任务')
            return
        hints = []
        for sid, qname in matches:
            logger.info(f'标题直连候选：《{qname}》 {sid}')
            script = self._fetch_script(sid)
            if script is not None:
                hints.append(script)
        with self._state_lock:
            self._hints = hints
        logger.info(f'标题直连：{len(hints)} 个候选剧本待验证')

    def _search_lock(self, entries: List[Tuple[str, str]]) -> None:
        """两路查询（正文最长句 + 名牌）→ 候选按本地相似度重排 → 逐个验证锁定"""
        query = max((ocr for _, ocr in entries), key=len, default='')
        sids: List[str] = []
        if len(query) >= MIN_QUERY_LEN:
            sids += self._query_ids(query)
        name = entries[-1][0] if entries else ''
        if name not in _SKIP_NAME_QUERIES and len(name) >= 2:
            sids += self._query_ids(name)          # 名牌第二路查询
        # 去重保序，仅取前 N 个候选解析（限速下控制下载成本）
        seen, uniq = set(), []
        for sid in sids:
            if sid and sid not in seen:
                seen.add(sid)
                uniq.append(sid)
        scored = []
        for sid in uniq[:SEARCH_CANDIDATES]:
            script = self._fetch_script(sid)
            if script is not None:
                scored.append((self._local_similarity(script), sid, script))
        scored.sort(key=lambda x: x[0], reverse=True)   # 本地相似度重排
        if scored:
            logger.info('检索候选：' + ', '.join(f'{sid}({r:.2f})' for r, sid, _ in scored))
        for _, sid, script in scored:
            cursor = self._verify(script, entries)
            if cursor is not None:
                with self._state_lock:
                    self._lock_on(script, cursor)
                self._load_neighbors(sid)   # 已在 worker：邻居预解析直接做
                return
        logger.info(f'检索未锁定：{len(scored)} 个候选均未通过验证')

    def _query_ids(self, query: str) -> List[str]:
        try:
            return [c.get('scriptId') for c in self.client.search_script(query, limit=10)
                    if c.get('scriptId')]
        except AtlasUnavailable as e:
            logger.debug(f'检索不可用，继续 OCR 模式: {e}')
            return []

    def _fetch_script(self, script_id: str) -> Optional[ParsedScript]:
        try:
            return self.client.get_parsed_script(script_id)
        except AtlasUnavailable as e:
            logger.warning(f'剧本 {script_id} 获取失败: {e}')
            return None

    def _load_neighbors(self, script_id: str) -> None:
        """相邻剧本预解析（worker 调用；清单缓存后仅读盘）"""
        try:
            neighbors = self.client.neighbor_scripts(script_id)
        except Exception as e:
            logger.warning(f'邻居剧本获取异常: {e}')
            neighbors = []
        with self._state_lock:
            self._neighbors = neighbors

    def _local_similarity(self, script: ParsedScript) -> float:
        """候选重排用：缓冲页在该剧本内的最高 score（不做阈值判定）"""
        best = 0.0
        for name, ocr in self._buffer:
            hit = self._locate_range(script, ocr, name, 0)
            if hit is not None:
                best = max(best, hit[0])
        return best

    def _lock_on(self, script: ParsedScript, cursor: int) -> None:
        """状态变更（调用方持/自行获取 _state_lock；邻居加载由调用方负责）"""
        self._script = script
        self._cursor = cursor
        self.state = self.LOCKED
        self._miss_streak = 0
        self._just_locked = True
        self._pending_branch = None
        self._buffer.clear()          # 锁定后缓冲使命完成
        self._pages_since_search = 0
        self._update_name_bank(script.characters)
        # 检索在后台完成，期间屏面可能已前进：以最近一次 feed 为锚校正 cursor
        last = self._last_entry
        if last:
            hit = self._locate_range(script, last[1], last[0], 0)
            if (hit is not None and self._passes(hit[0]) and hit[1] > self._cursor
                    and self._page_matches(script, last[1], hit[1])):
                self._cursor = hit[1]
        logger.info(f'已锁定剧本 {script.script_id}（{len(script.pages)} 页），'
                    f'从第 {self._cursor + 1} 页继续朗读')

    def _update_name_bank(self, characters: List[str]) -> None:
        """出场角色并入本地角色名库（磁盘持久，跨剧本共享，§16.7 P4）"""
        try:
            self.client.update_character_bank(characters)
            bank = set(self._name_bank)
            bank.update(characters)
            self._name_bank = sorted(bank)
        except Exception as e:
            logger.debug(f'角色名库更新失败: {e}')

    def name_bank(self) -> List[str]:
        """本地角色名库（未锁定时 OCR 名字纠错用）"""
        return list(self._name_bank)

    def speakers(self) -> List[str]:
        """当前剧本全部说话人（锁定时；配音表预填充用，§16.7 P4）"""
        with self._state_lock:
            if self.state != self.LOCKED or self._script is None:
                return []
            seen, out = set(), []
            for p in self._script.pages:
                if p.speaker and p.speaker not in seen:
                    seen.add(p.speaker)
                    out.append(p.speaker)
            return out

    # ---- 匹配核心 ----

    def _passes(self, score: float) -> bool:
        return score >= self.ratio_threshold

    def _page_matches(self, script: ParsedScript, ocr: str, page: int) -> bool:
        """朗读前校验：屏上 OCR 与命中页全文一致（防 cursor 跳到屏后页）"""
        return SequenceMatcher(None, normalize(ocr),
                               normalize(script.pages[page].text)).ratio() >= self.ratio_threshold

    def _locate_from_page(self, script: ParsedScript, ocr: str, name: str,
                          page: int, lookahead: int) -> Optional[Tuple[float, int, bool]]:
        """自指定页起前向滑窗，一档→二档"""
        hit = self._locate(script, ocr, name,
                           self._page_start(script, page, plain=False),
                           self._page_start(script, page, plain=False) + lookahead)
        if hit is None:
            p_start = self._page_start(script, page, plain=True)
            hit = self._locate(script, ocr, name, p_start, p_start + lookahead, plain=True)
        return hit

    def _locate_range(self, script: ParsedScript, ocr: str, name: str,
                      from_page: int) -> Optional[Tuple[float, int, bool]]:
        """自指定页起到剧本末尾滑窗，一档→二档"""
        hit = self._locate(script, ocr, name,
                           self._page_start(script, from_page, plain=False),
                           len(script.stream))
        if hit is None:
            p_start = self._page_start(script, from_page, plain=True)
            hit = self._locate(script, ocr, name, p_start,
                               len(script.plain_stream), plain=True)
        return hit

    def _locate(self, script: ParsedScript, ocr: str, name: str, start: int, end: int,
                plain: bool = False) -> Optional[Tuple[float, int, bool]]:
        """字符流 [start, end) 滑窗取最佳 (score, 页, plain)；score = ratio + 名牌加成，
        阈值由调用方判定"""
        stream, spans = ((script.plain_stream, script.plain_spans) if plain
                         else (script.stream, script.spans))
        if plain:
            ocr = strip_punct(ocr)    # 二档对称：查询同样去标点
        end = min(end, len(stream))
        L = len(ocr)
        if L < MIN_VALID_LEN or end - start < L:
            return None
        step = max(2, L // 6)
        best_ratio, best_end = 0.0, -1
        for pos in range(start, end - L + 1, step):
            r = SequenceMatcher(None, ocr, stream[pos:pos + L]).ratio()
            if r > best_ratio:
                best_ratio, best_end = r, pos + L
        if best_end < 0:
            return None
        page, best_ov = script.page_at(best_end - L, plain=plain), -1
        for i, (s, e) in enumerate(spans):
            ov = min(e, best_end) - max(s, best_end - L)
            if ov > best_ov:
                best_ov, page = ov, i
        score = best_ratio
        if name:
            speaker = script.pages[page].speaker
            if SequenceMatcher(None, name, normalize(speaker)).ratio() >= NAME_RATIO:
                score += NAME_BONUS
        return (score, page, plain)

    @staticmethod
    def _page_start(script: ParsedScript, page: int, plain: bool) -> int:
        """页序号 → 该页在（一/二档）字符流中的起始偏移"""
        spans = script.plain_spans if plain else script.spans
        return spans[page][0] if 0 <= page < len(spans) else 0

    def _result(self, jumped: bool = False) -> AlignResult:
        with self._state_lock:
            if self.state != self.LOCKED or self._script is None:
                return AlignResult(locked=False)   # _just_locked 保留至锁定结果消费
            page = self._script.pages[self._cursor]
            res = AlignResult(locked=True, script_id=self._script.script_id, page=page,
                              speaker=page.speaker, jumped=jumped,
                              locked_now=self._just_locked,
                              progress=(self._cursor + 1, len(self._script.pages)))
            self._just_locked = False
            return res
