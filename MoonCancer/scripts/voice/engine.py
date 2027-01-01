# coding:utf-8
"""整节预合成语音引擎（设计文档 §16.6 / §16.7）。

- 锁定确认（含扩窗重确认）后，后台 worker 按 cursor 顺序（先近后远）合成当前
  剧本全部剩余页；朗读循环照常推进，两者互不阻塞；
- 播放优先命中内存/磁盘缓存（零等待）；未命中由朗读线程同步合成并回填
  （仅锁定路径回填，UNLOCKED 现状路径不入缓存，避免 OCR 误识污染）；
- 音频 key = sha1(voice|rate|归一化text)：语速在合成期生效、入队即定（避免
  合成时重读导致缓存投毒）；音量不进 key（播放期统一增益）；mp3 持久化于
  cache/tts/{region}/{key}.mp3，跨会话/跨配置复用；建设改音色/语速自然 miss；
- 打断（§16.6）：eisyouStop 置位时 worker 停止合成并丢弃队列；切换剧本/服区
  时关闭旧 worker 并丢弃旧节队列；
- 线程（§16.10）：worker 为常驻守护线程（自主事件循环），预合成不进 UI 线程；
  resolver/入队仅在朗读线程调用。并发策略：_mem/_queued 依赖 GIL 单操作
  原子性，复合操作（入队扫描/清队）持 _lock。
"""
import asyncio
import hashlib
import os
import queue as queue_mod
import threading
import time
from typing import Callable, Dict, NamedTuple, Optional, Set, Tuple

from edge_tts import Communicate

from scripts.voice.atlas import AtlasClient, AtlasUnavailable
from scripts.voice.script_parser import atomic_write_bytes
from common.logger import get_logger
from scripts.voice import voice_worker
from scripts.voice.script_parser import normalize, option_spoken, render_master

logger = get_logger('fgoVoiceEngine')

WORKER_POLL = 1.0         # worker 空转轮询间隔（秒）
WORKER_GAP = 0.3          # 串行合成小间隔（秒，§16.11）
SYNTH_RETRIES = 2         # 预合成重试次数（播放路径另有 3 次重试）


def format_rate(rate: int) -> str:
    """edge-tts 语速参数格式化（引擎与播放路径共用）"""
    return ('+' + str(rate) if rate >= 0 else str(rate)) + '%'


def audio_key(voice: str, rate: int, text: str) -> str:
    """音频缓存 key（§16.6）：sha1(voice|rate|归一化text)，音量不进 key"""
    raw = f'{voice}|{rate}|{normalize(text)}'.encode('utf-8')
    return hashlib.sha1(raw).hexdigest()


class EnsureCtx(NamedTuple):
    """整节预合成上下文（值对象）：任一字段变化 → 合成 key 变 → 需重新入队"""
    script_id: str
    from_page: int          # 已确认读到的页（-1：跨本续建，从 0 起）
    master_name: str
    rate: int
    gender: str


class VoiceEngine:
    """预合成队列 + 持久化缓存 + 播放取用；合成失败永不影响朗读（回退同步合成）"""

    def __init__(self, client: AtlasClient, resolver: Callable[[str], str],
                 stop_event: threading.Event, rate_provider: Callable[[], int]):
        self._client = client
        self._resolver = resolver          # speaker → voice（含既有模糊匹配语义）
        self._stop = stop_event            # eisyouStop：置位即暂停/丢弃
        self._rate = rate_provider         # 当前合成语速（UI 配置，入队即定）
        self._mem: Dict[str, bytes] = {}   # 热缓存（磁盘为唯一事实源，§16.8）
        self._queue: 'queue_mod.Queue[Tuple[str, str, str, int]]' = queue_mod.Queue()
        self._queued: Set[str] = set()     # 在队/在合成的 key（防重复入队）
        self._pending_section = None
        self._request_lock = threading.Lock()
        self._section_id: str = ''         # 当前预合成剧本
        self._ensured: Set[EnsureCtx] = set()   # 已确认的预合成上下文（去重）
        self._selected: Dict[int, int] = {}   # 已确认分支：块序号 → 选中正文序号（跳过其余分支）
        self._thread: Optional[threading.Thread] = None
        self._shutdown = threading.Event() # 引擎关闭（换服区/换引擎时置位）
        self._lock = threading.Lock()

    def close(self) -> None:
        """关闭引擎：worker 在下次轮询时退出（换服区重建前调用，防线程泄漏）"""
        self._shutdown.set()

    # ---- 播放路径（朗读线程调用）----

    def has_audio_or_pending(self, voice: str, rate: int, text: str) -> bool:
        key = audio_key(voice, rate, text)
        return key in self._queued or self._cached(key)

    def get_audio(self, speaker: str, text: str) -> Tuple[str, str, Optional[bytes]]:
        """缓存查找；未命中返回 (key, voice, None)，调用方同步合成后 store 回填"""
        voice = self._resolver(speaker)
        key = audio_key(voice, self._rate(), text)
        data = self._mem.get(key)
        if data is None:
            data = self._read_disk(key)
            if data is not None:
                self._mem[key] = data
        return key, voice, data

    def store(self, key: str, data: bytes) -> None:
        """合成结果回填（内存 + 磁盘，§16.6）"""
        self._mem[key] = data
        try:
            atomic_write_bytes(self._disk_path(key), data)
        except OSError as e:
            logger.warning(f'语音缓存写入失败: {e}')

    # ---- 预合成（§16.6）----

    def request_section(self, script_id, from_page, master_name):
        """朗读线程只交接最新位置，剧本加载和跨本下载不阻塞播放。"""
        with self._request_lock:
            self._pending_section = (script_id, from_page, master_name)
            self._ensure_worker()
            if self._queue.empty():
                self._queue.put(('', '', '', 0))  # 唤醒空闲 worker

    def ensure_section(self, script_id: str, from_page: int,
                       master_name: str = '御主') -> int:
        """锁定确认（含扩窗重确认）后续建整节缓存；返回本次入队页数

        master_name 与播放路径共用：[%1] 在此渲染，预合成 key 与播放 key 必须一致"""
        try:
            script = self._client.get_parsed_script(script_id)
        except AtlasUnavailable as e:
            logger.debug(f'预合成跳过（剧本不可得）: {e}')
            return 0
        self._ensure_worker()
        rate = self._rate()                         # 语速入队即定（合成期生效）
        queued = 0
        with self._lock:
            if self._section_id != script_id:      # 换剧本：丢弃旧节队列
                self._drain()
                self._section_id = script_id
                self._selected.clear()
                self._ensured.clear()
            ctx = EnsureCtx(script_id, from_page, master_name, rate, script.gender)
            if ctx in self._ensured:
                return 0                            # 同起点/同名/同语速/同性别重复确认：跳过重复扫描
            self._ensured.add(ctx)
            self._mark_selected(script, from_page)  # 从分支页续建：记录已选分支，跳过其余分支
            queued, stop_block, start = self._enqueue_path(script, ctx)
        if queued:
            if stop_block is not None:
                logger.debug(f'剧本 {script_id} 预合成入队 {queued} 页'
                             f'（自第 {start + 1} 页起，停在选项块 {stop_block}）')
            else:
                logger.debug(f'剧本 {script_id} 预合成入队 {queued} 页'
                             f'（自第 {start + 1} 页起至剧本末）')
        # 跨本：当前本已推进到 [end]，主动续建下一本第 0 页（只前进一本，不递归）
        if stop_block is None and getattr(script, 'next_script_id', ''):
            queued += self._enqueue_next_script(script.next_script_id, ctx)
        return queued

    def _enqueue_next_script(self, script_id: str, base: EnsureCtx) -> int:
        """跨本续建：切到下一本第 0 页路径推进（失败静默，朗读回落 OCR）"""
        try:
            script = self._client.get_parsed_script(script_id)
        except AtlasUnavailable as e:
            logger.debug(f'下一本剧本 {script_id} 不可得，跳过跨本预合成: {e}')
            return 0
        ctx = EnsureCtx(script_id, -1, base.master_name, base.rate, script.gender)
        with self._lock:
            self._section_id = script_id
            self._ensured.clear()
            self._selected.clear()                 # 分支选择按剧本隔离
            self._ensured.add(ctx)
            queued, stop_block, start = self._enqueue_path(script, ctx)
        if queued:
            logger.debug(f'跨本预合成：切入剧本 {script_id}，入队 {queued} 页'
                         + (f'（停在选项块 {stop_block}）' if stop_block is not None else '（至剧本末）'))
        return queued

    # ---- 内部 ----

    def _mark_selected(self, script, page_index: int) -> None:
        """分支页落在某块正文区间 → 记录该块的选中分支（其余分支后续跳过）"""
        if page_index < 0 or page_index >= len(script.pages):
            return
        page = script.pages[page_index]
        if page.block < 0 or page.is_option or page.block >= len(script.blocks):
            return
        for j, body in enumerate(script.blocks[page.block].bodies):
            if body and body[0] <= page_index < body[1]:
                self._selected[page.block] = j
                return

    def _is_unselected_branch_page(self, script, index: int, page) -> bool:
        """该页属于已确认块的未选中分支正文（不做预合成）"""
        if page.is_option or page.block < 0 or page.block not in self._selected:
            return False
        bodies = script.blocks[page.block].bodies
        j = self._selected[page.block]
        if j >= len(bodies) or not bodies[j]:
            return True
        body = bodies[j]
        return not (body[0] <= index < body[1])

    def _enqueue_path(self, script, ctx: EnsureCtx) -> Tuple[int, Optional[int], int]:
        """路径推进：自 ctx.from_page 的下一页起顺序入队，遇选项块只入队全部选项文本即停（分支未定）

        返回 (入队页数, 停止块 id（None=到末页）, 起点页)"""
        pages, blocks = script.pages, script.blocks
        first = max(0, ctx.from_page + 1)
        queued = 0
        for i in range(first, len(pages)):
            page = pages[i]
            if page.is_option and page.bi == 0:
                opts = blocks[page.block].opts if 0 <= page.block < len(blocks) else [i]
                for j in opts:
                    queued += self._enqueue_page(pages[j], ctx)
                return queued, page.block, first
            if page.is_option:
                continue
            if self._is_unselected_branch_page(script, i, page):
                continue                            # 未走的分支正文：不预合成
            queued += self._enqueue_page(page, ctx)
        return queued, None, first

    def _enqueue_page(self, page, ctx: EnsureCtx) -> int:
        """单页入队（选项页按读白文本剥编号）：key 必须与播放路径一致"""
        text = option_spoken(page.text) if page.is_option else page.text
        text = render_master(text, ctx.master_name)
        if not any(c.isalnum() for c in text):
            return 0
        voice = self._resolver(page.speaker)
        key = audio_key(voice, ctx.rate, text)
        if key in self._queued or self._mem.get(key) or self._disk_exists(key):
            return 0
        self._queued.add(key)
        self._queue.put((key, text, voice, ctx.rate))
        return 1

    def _ensure_worker(self) -> None:
        """懒启动常驻合成线程（守护线程，随进程退出）"""
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = voice_worker(self._work, 'VoicePrefetch')
        self._thread.start()

    def _work(self) -> None:
        while not self._shutdown.is_set():
            # 取最新请求优先于音频队列，即使换本清队列时唤醒标记也被清掉。
            with self._request_lock:
                request, self._pending_section = self._pending_section, None
            if request is not None:
                with self._lock:
                    self._drain()
                    self._ensured.clear()
                    self._selected.clear()
                if not self._stop.is_set():
                    try:
                        self.ensure_section(*request)
                    except Exception as e:
                        logger.warning(f'预合成调度异常: {e}')
                continue
            try:
                key, text, voice, rate = self._queue.get(timeout=WORKER_POLL)
            except queue_mod.Empty:
                continue
            if not key:
                continue
            if self._stop.is_set():
                # 打断（§16.6）：停止合成、丢弃剩余队列
                self._discard(key)
                with self._lock:
                    self._drain()
                continue
            try:
                if not self._cached(key):
                    data = self._synthesize(voice, text, rate)
                    if data:
                        self.store(key, data)
                    time.sleep(WORKER_GAP)   # 串行小间隔（§16.11）
            finally:
                self._queued.discard(key)

    def _synthesize(self, voice: str, text: str, rate: int) -> Optional[bytes]:
        """edge-tts 合成（语速随队列项传入；音量中性 '+0%'，播放期统一增益）"""
        rate_s = format_rate(rate)

        async def run() -> bytes:
            buf = bytearray()
            comm = Communicate(text=text, voice=voice, rate=rate_s, volume='+0%')
            async for chunk in comm.stream():
                if chunk['type'] == 'audio':
                    buf += chunk['data']
            return bytes(buf)

        for attempt in range(SYNTH_RETRIES + 1):
            if self._stop.is_set() or self._shutdown.is_set():
                return None
            try:
                data = asyncio.run(run())
                if data:
                    return data
                logger.debug('预合成音频为空')
            except Exception as e:
                logger.debug(f'预合成失败（第 {attempt + 1} 次）: {e}')
        return None

    def clear_cache(self) -> int:
        """清空内存热缓存并删除磁盘 mp3（§16.8 清理入口）。

        语义：清理后正在进行的合成至多回填一个文件，属可接受残留"""
        with self._lock:
            self._mem.clear()
            self._drain()
        return self._client.clear_tts_cache()

    def _discard(self, key: str) -> None:
        with self._lock:
            self._queued.discard(key)

    def _drain(self) -> None:
        """清空队列（换剧本/打断时丢弃未合成项）"""
        while True:
            try:
                key, _, _, _ = self._queue.get_nowait()
            except queue_mod.Empty:
                return
            self._queued.discard(key)

    def _cached(self, key: str) -> bool:
        return key in self._mem or self._disk_exists(key)

    def _disk_path(self, key: str) -> str:
        return os.path.join(self._client.tts_cache_root, f'{key}.mp3')

    def _read_disk(self, key: str) -> Optional[bytes]:
        try:
            with open(self._disk_path(key), 'rb') as f:
                return f.read()
        except OSError:
            return None

    def _disk_exists(self, key: str) -> bool:
        return os.path.exists(self._disk_path(key))
