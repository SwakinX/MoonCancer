# coding:utf-8
"""剧本对齐器：OCR 文本 → 权威剧本页定位（设计文档 §16.5）。

先用标题、相邻剧本和后台检索候选定位，再逐页验证当前画面。
无法确认时由调用方朗读 OCR；网络结果只可写入发起检索的会话。
"""
import queue as queue_mod
import threading
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import List, Optional, Tuple

from scripts.voice.atlas import AtlasClient, AtlasUnavailable
from common.logger import get_logger
from scripts.voice import voice_worker
from scripts.voice.script_parser import Page, ParsedScript, OptionBlockView, normalize, strip_punct

logger = get_logger('fgoAligner')

RATIO_THRESHOLD = 0.6      # 接受阈值（OCR 错字容错）
NAME_BONUS = 0.05          # 名牌命中的评分加成（第二信号，权重低）
NAME_RATIO = 0.7           # 名牌命中判定阈值
FIRST_QUERY_LEN = 14       # 足够长的首句直接发起正文检索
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
        self._generation = 0
        self._candidates = []
        self._script: Optional[ParsedScript] = None
        self._cursor = 0                            # 当前页序号
        self._miss_streak = 0                       # 连续全剧本失配页数
        self._neighbors: List[ParsedScript] = []    # 相邻剧本预解析（秒重锁）
        self._hints: List[ParsedScript] = []        # 关卡标题直连候选（§16.5 P4）
        self._name_bank: List[str] = []             # 本地角色名库（charaSet 累积，§16.7）
        self._just_locked = False                   # 待随下一枚锁定结果上抛（§16.6）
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
        LOCKED 末页使用已预取的相邻剧本"""
        ocr = normalize(text)
        if len(strip_punct(ocr)) < MIN_VALID_LEN:
            return AlignResult(locked=False)
        entry = (normalize(name or ''), ocr)
        with self._state_lock:
            if self.state != self.LOCKED:
                return self._feed_unlocked(entry)
            # 末页优先使用已预取的邻居，播放线程不等网络。
            need_next = (self._pending_branch is None
                         and self._cursor + 1 >= len(self._script.pages)
                         and getattr(self._script, 'next_script_id', ''))
        nxt = self._available_script(need_next) if need_next else None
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

    def _available_script(self, sid):
        if not self.background:
            return self._fetch_script(sid)
        return next((s for s in self._neighbors if s.script_id == sid), None)

    def jump_script(self, script_id: str, page: int = 0) -> AlignResult:
        """跨本主动切换：加载下一本并锁定到指定页；失败保持原状态（朗读回落 OCR）"""
        if self._script is not None and self._script.script_id == script_id:
            return self.jump_to(page, '跨本复位')
        script = self._available_script(script_id)
        if script is None or not script.pages:
            logger.warning(f'下一本剧本 {script_id} 不可用，保持当前对齐')
            return AlignResult(locked=False)
        with self._state_lock:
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
        # 用户可能手动选择了另一支，先比较所有分支起始页。
        hit_page = self._match(script, entry, [start for _, start in cands])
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
            return strip_punct(text) == strip_punct(page.text)

    def mark_page_read(self, script_id: str, index: int) -> None:
        """朗读层回写：该页音频已播出（peek 同屏判断的基准，§16.7）"""
        with self._state_lock:
            self._read_mark = (script_id, index)

    @property
    def is_locked(self) -> bool:
        with self._state_lock:
            return self.state == self.LOCKED

    def reset(self) -> None:
        """开始新的朗读会话，作废旧候选与在途检索。"""
        with self._state_lock:
            self._neighbors = []
            self._generation += 1
            self._buffer.clear()
            self._hints = []
            self._candidates = []
            self._pages_since_search = 0
            self._unlock()

    def _unlock(self):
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
        script, prev = self._script, self._cursor
        expected = prev + 1
        # 逐页精确命中优先于附近的模糊命中，快进后不能被相似的下一句截住。
        page = self._match(script, entry, range(expected, min(expected + 6, len(script.pages))),
                           expected=expected, exact=True)
        if page is None and expected == len(script.pages) and nxt and nxt.script_id == script.next_script_id:
            page = self._match(nxt, entry, range(len(nxt.pages)), expected=0)
            if page is not None:
                self._lock_on(nxt, page)
                return self._result(jumped=True)
        if page is None:
            # 先扫描完整页的精确命中。快进几十页也无需逐句做模糊比对。
            indices = range(len(script.pages))
            page = self._match(script, entry, indices, expected=expected, exact=True)
            if page is None:
                page = self._match(script, entry, indices, expected=expected)
        if page is None:
            self._buffer.append(entry)
            del self._buffer[:-BUFFER_SIZE]
            return self._register_miss()
        if self._miss_streak:
            self._candidates = []
            self._buffer.clear()
            self._generation += 1
        self._cursor = page
        self._miss_streak = 0
        if page != expected:
            logger.debug(f'按当前画面重新定位：{script.script_id} {prev + 1} → {page + 1}')
        return self._result(jumped=page != expected)

    def _register_miss(self) -> AlignResult:
        """失配计数；连续 UNLOCK_MISS 次熔断回 UNLOCKED（§16.5.4）"""
        self._miss_streak += 1
        logger.info(f'剧本对齐失配 {self._miss_streak}/{UNLOCK_MISS}，本页不推进')
        if self._miss_streak == 2 and self.background:
            self._submit_search()
        if self._miss_streak >= UNLOCK_MISS:
            # 已提交的检索可用最新失配页验证；显式 reset 才丢弃整个会话。
            self._unlock()
            return AlignResult(locked=False, unlocked_now=True)
        return AlignResult(locked=False)

    # ---- UNLOCKED：攒页 → 邻居秒重锁 / 后台检索（§16.5.1-16.5.3）----

    def _feed_unlocked(self, entry: Tuple[str, str]) -> AlignResult:
        self._buffer.append(entry)
        del self._buffer[:-BUFFER_SIZE]
        self._pages_since_search += 1
        if self._try_lock_from(self._hints, single_min=8) or self._try_lock_from(self._neighbors):
            return self._result()
        if self._try_lock_from(self._candidates):
            return self._result()
        early = (len(self._buffer) == 1 and not self._hints and not self._neighbors
                 and len(strip_punct(entry[1])) >= FIRST_QUERY_LEN)
        if early or self._pages_since_search >= SEARCH_EVERY:
            self._pages_since_search = 0
            self._submit_search()
        return self._result()

    def _try_lock_from(self, scripts, single_min=None):
        if not scripts or not self._buffer:
            return False
        matches = []
        for script in scripts:
            page = self._verify(script, self._buffer)
            if page is not None:
                matches.append((script, page))
        if len(matches) == 1:
            script, page = matches[0]
        elif not matches and single_min and len(scripts) == 1:
            script = scripts[0]
            entry = self._buffer[-1]
            if len(strip_punct(entry[1])) < single_min:
                return False
            page = self._match(script, entry, range(len(script.pages)), exact=True)
            if page is None:
                return False
        else:
            return False
        self._lock_on(script, page)
        return True

    def _verify(self, script, entries):
        # 必须匹配最新一屏，不能用两条已过期的历史命中朗读当前页。
        if len(entries) < 2:
            return None
        current = self._match(script, entries[-1], range(len(script.pages)))
        if current is not None and any(self._match(script, old, range(current)) is not None
                                       for old in entries[:-1]):
            return current
        return None

    def _submit_search(self) -> None:
        """检索任务交后台 worker（不阻塞朗读）；background=False 时内联（测试）"""
        entries = (self._generation, list(self._buffer))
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
            self._job_thread = voice_worker(self._job_loop, 'AtlasSearch')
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

    def _run_job(self, job: tuple) -> None:
        kind, payload = job
        if kind == 'search':
            self._search_lock(*payload)    # 网络+验证在 worker，不持状态锁
        elif kind == 'hint':
            self._resolve_hint(*payload)
        elif kind == 'neighbors':
            self._load_neighbors(payload)

    def set_quest_hint(self, title: str) -> None:
        """关卡入口标题直连（§16.5 P4）：标题 → 任务索引 → 候选剧本

        解析在后台 worker（background=False 时内联）；候选经 _verify 优先
        于邻居/检索使用，锁定后清空"""
        title = normalize(title)
        if len(title) < 4:
            return
        payload = (self._generation, title)
        if self.background:
            self._ensure_job_worker()
            self._jobs.put(('hint', payload))
        else:
            self._run_job(('hint', payload))

    def _resolve_hint(self, generation, title: str) -> None:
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
            if generation != self._generation or self.is_locked or self._shutdown.is_set():
                return
            self._hints = hints
            self._try_lock_from(hints, single_min=8)
        logger.info(f'标题直连：{len(hints)} 个候选剧本待验证')

    def _search_obsolete(self, generation):
        with self._state_lock:
            return (generation != self._generation or self._shutdown.is_set()
                    or (self.state == self.LOCKED and self._miss_streak < 2))

    def _search_lock(self, generation, entries):
        if self._search_obsolete(generation):
            return
        query = max((ocr for _, ocr in entries), key=len, default='')
        ids = self._query_ids(query) if len(query) >= MIN_QUERY_LEN else []
        unique = len(set(ids)) == 1
        name = entries[-1][0]
        if not ids and name not in _SKIP_NAME_QUERIES and len(name) >= 2:
            ids = self._query_ids(name)
        candidates = []
        for sid in list(dict.fromkeys(ids))[:SEARCH_CANDIDATES]:
            if self._search_obsolete(generation):
                return
            script = self._fetch_script(sid)
            if script is not None:
                candidates.append(script)
        with self._state_lock:
            if self._search_obsolete(generation):
                return
            self._candidates = candidates
            # 检索期间若已翻页，仅接受能覆盖最新画面的连续证据。
            single = unique and entries == self._buffer
            self._try_lock_from(candidates, FIRST_QUERY_LEN if single else None)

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

    def _load_neighbors(self, script: ParsedScript) -> None:
        """先交付明确的下一本，再加载数量受限的同关卡候选。"""
        with self._state_lock:
            # 同一本中 OCR 短暂失配也会作废检索代次，但不应取消预取。
            if self._script is not script or self._shutdown.is_set():
                return
            sid = script.next_script_id
            nxt = next((s for s in self._neighbors if s.script_id == sid), None)
        if sid and nxt is None:
            nxt = self._fetch_script(sid)
            with self._state_lock:
                if self._script is not script or self._shutdown.is_set():
                    return
                if nxt is not None:
                    self._neighbors = [nxt]
        try:
            neighbors = self.client.neighbor_scripts(script.script_id)
        except Exception as e:
            logger.warning(f'邻居剧本获取异常: {e}')
            neighbors = []
        with self._state_lock:
            if self._script is script and not self._shutdown.is_set():
                if nxt is not None and all(s.script_id != sid for s in neighbors):
                    neighbors = [nxt, *neighbors]
                self._neighbors = neighbors

    def _lock_on(self, script: ParsedScript, cursor: int) -> None:
        """锁定或跨本后更新预取任务，旧会话的结果不得覆盖新剧本。"""
        self._script = script
        self._cursor = cursor
        self.state = self.LOCKED
        self._miss_streak = 0
        self._just_locked = True
        self._read_mark = ('', -1)
        self._pending_branch = None
        self._buffer.clear()          # 锁定后缓冲使命完成
        self._pages_since_search = 0
        self._update_name_bank(script.characters)
        self._generation += 1
        self._hints = []
        self._candidates = []
        if self.background:
            self._ensure_job_worker()
            self._jobs.put(('neighbors', script))
        else:
            self._load_neighbors(script)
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

    @staticmethod
    def _critical_chars(text):
        return ''.join(c for c in text if c.isdigit() or c in '不没无未别勿非')

    def _match(self, script, entry, indices, expected=None, exact=False):
        name, text = entry
        query = strip_punct(text)
        if len(query) < MIN_VALID_LEN:
            return None
        candidates = []
        critical = self._critical_chars(query)
        for i in indices:
            page = script.pages[i]
            start, end = script.plain_spans[i]
            target = script.plain_stream[start:end]
            near = expected is not None and abs(i - expected) <= 4
            if target == query:
                ratio = 1.0
            elif exact or min(len(query), len(target)) < 7:
                continue
            else:
                threshold = max(self.ratio_threshold, 0.85 if near else 0.94)
                if 2 * min(len(query), len(target)) < threshold * (len(query) + len(target)):
                    continue
                # 数字、否定词差异可能改变语义，不能仅因其余字符相似而替换原文。
                if critical != self._critical_chars(target):
                    continue
                matcher = SequenceMatcher(None, query, target, autojunk=False)
                if matcher.quick_ratio() < threshold:
                    continue
                ratio = matcher.ratio()
                if ratio < threshold:
                    continue
            named = name not in _SKIP_NAME_QUERIES
            agrees = named and SequenceMatcher(None, name, normalize(page.speaker)).ratio() >= NAME_RATIO
            if named and not agrees and page.speaker not in _SKIP_NAME_QUERIES:
                continue
            if ratio == 1 and i == expected:
                return i
            if len(query) < 5 and not near and not agrees:
                continue
            score = ratio + (NAME_BONUS if agrees else 0)
            candidates.append((score, i))
        if not candidates:
            return None
        candidates.sort(reverse=True)
        if len(candidates) > 1 and candidates[0][0] - candidates[1][0] < 0.04:
            return None
        return candidates[0][1]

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
