# coding:utf-8
"""Atlas Academy API 客户端与本地缓存（设计文档 §16.2 / §16.6 / §16.8）。

- 全局限速 1 req/s、连续失败熔断（10min 冷却）；熔断期请求抛 AtlasUnavailable，
  调用方据此回退纯 OCR 路径；
- 剧本元数据 / 剧本 txt immutable 永久缓存，txt 以 scriptSizeBytes 校验（不符重下一次）；
- 对应表清单（manifest）优先读盘：含 region、性别分支、scriptSizeBytes、pages、相邻剧本 id；
- basic_war 章节索引按日刷新（任务上下文直连用，P4）；
- 网络（requests）只发生在调用方线程（朗读 / 预合成 worker），本模块不建线程。

缓存布局：{cache_root}/{region}/（cache_root 默认 <config_dir 同级>/cache，所有配置档
共用；首次使用时把旧 cache/atlas_cache 与 <config_dir>/atlas_cache 下各区域缓存
搬过来、配置档留在原地；MC_ATLAS_CACHE 可覆盖）
  meta/{scriptId}.json       剧本元数据
  raw/{scriptId}.txt         剧本原文
  scripts/{scriptId}.json    对应表清单（manifest）
  quests.json                任务索引（nice_war 展平，带 fetched_at）
  characters.json            本地角色名库
  tts/{key}.mp3              配音音频（MC_TTS_CACHE 可覆盖 cache/tts 基目录，
                             区域目录直接挂其下，与 MC_ATLAS_CACHE 同构）
"""
import json
import os
import threading
import time
from difflib import SequenceMatcher
from typing import Any, Callable, List, Optional, Tuple

import requests

from common.config import config_dir
from common.const import REGION
from common.logger import get_logger
from scripts.voice.script_parser import (MANIFEST_VERSION, ParsedScript, atomic_write_text, normalize, parse_script)

logger = get_logger('fgoAtlas')

API_BASE = 'https://api.atlasacademy.io'
# 剧本缓存根见 default_cache_root()/get_cache_root()：<config_dir 同级>/cache
# TTS 音频根：<config_dir 同级>/cache/tts；MC_TTS_CACHE 覆盖 cache/tts 基目录
# （区域目录直接挂其下，与 MC_ATLAS_CACHE 同构——env 指到的目录下就是各 region）
TTS_CACHE_ROOT = os.getenv('MC_TTS_CACHE', os.path.join(os.path.dirname(config_dir), 'cache', 'tts'))
REQUEST_INTERVAL = 1.0        # 全局请求间隔（秒）
BREAKER_THRESHOLD = 3         # 连续失败 N 次 → 熔断
BREAKER_COOLDOWN = 600.0      # 熔断冷却（秒）
HTTP_TIMEOUT = (5, 15)        # API (连接超时, 读取超时) 秒
DOWNLOAD_TIMEOUT = (15, 30)   # 静态剧本 txt 下载：连接/TLS 与慢速传输更宽松
DOWNLOAD_RETRIES = 2          # 静态 txt 幂等 GET 重试次数（0.5s/1.5s 退避）
RETRY_DELAYS = (0.5, 1.5)     # 重试退避（秒）
WAR_TTL = 86400.0             # basic_war 每日刷新


def default_cache_root(base_dir: str = config_dir) -> str:
    """剧本缓存根：<config_dir 同级>/cache（所有配置档共用，不带配置名层级）"""
    return os.path.join(os.path.dirname(base_dir), 'cache')


def _migrate_regions(src_root: str, dst_root: str,
                     moved: List[Tuple[str, str]]) -> bool:
    """把 src_root 下各区域缓存目录（CN/JP）搬入 dst_root。

    只搬区域目录；config.json 等混入旧位置的文件不跟搬。新目录已有同名
    条目时跳过（仅空占位目录可接管）；失败回滚本批条目并返回 False。搬空后仅删除空目录。"""
    entries = [name for name in REGION
               if os.path.isdir(os.path.join(src_root, name))]
    if not entries:
        return True
    batch: List[Tuple[str, str]] = []
    try:
        os.makedirs(dst_root, exist_ok=True)
        for name in entries:
            src = os.path.join(src_root, name)
            dst = os.path.join(dst_root, name)
            if os.path.exists(dst):
                if os.path.isdir(dst) and not os.listdir(dst):
                    os.rmdir(dst)              # 空占位目录：直接接管旧缓存
                else:
                    logger.debug(f'缓存条目已存在，跳过迁移：{dst}')
                    continue
            os.rename(src, dst)
            batch.append((src, dst))
    except OSError as e:
        for src, dst in reversed(batch):
            try:
                os.rename(dst, src)
            except OSError:
                pass
        logger.warning(f'缓存目录搬迁失败，继续使用旧目录 {src_root}: {e}')
        return False
    moved.extend(batch)
    try:
        os.rmdir(src_root)                    # 有配置档等残留时不删目录
    except OSError:
        pass
    return True


def migrate_cache_root(base_dir: str = config_dir) -> str:
    """把旧缓存位置一次性搬入 <config_dir 同级>/cache。

    两个旧位置依次处理：`cache/atlas_cache`（上一版带配置名层）和
    `config/atlas_cache`（更早版本）。只搬区域目录，配置/连接档留在原地；
    幂等（新位置已有同名条目则跳过）；任一来源搬迁失败时回滚该批条目并
    回退该旧路径继续读，避免崩溃或静默重新下载剧本。"""
    new = default_cache_root(base_dir)
    move_root = os.path.dirname(base_dir)     # cache/ 的父目录
    legacy_roots = [
        os.path.join(move_root, 'cache', 'atlas_cache'),
        os.path.join(base_dir, 'atlas_cache'),
    ]
    moved: List[Tuple[str, str]] = []
    for src_root in legacy_roots:
        if not os.path.isdir(src_root):
            continue
        if not _migrate_regions(src_root, new, moved):
            return src_root
    if moved:
        logger.info(f'剧本缓存已迁移：{[m[0] for m in moved]} → {new}')
    return new


_resolved_cache_root: Optional[str] = None
_cache_root_lock = threading.Lock()


def get_cache_root() -> str:
    """缓存根（进程内只解析一次）：MC_ATLAS_CACHE 优先，否则首次使用时尝试搬迁"""
    global _resolved_cache_root
    if _resolved_cache_root is None:
        with _cache_root_lock:
            if _resolved_cache_root is None:
                _resolved_cache_root = os.getenv('MC_ATLAS_CACHE') or migrate_cache_root()
    return _resolved_cache_root


class AtlasUnavailable(Exception):
    """网络不可用 / 熔断开启——调用方应回退纯 OCR 路径（§16.8）"""


class _Throttle:
    """全局限速；默认跨实例共享（多开共用一个节奏）"""

    def __init__(self, interval: float = REQUEST_INTERVAL):
        self.interval = interval
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        """阻塞到下一次请求时刻（距上次请求不足间隔时补齐等待）"""
        if self.interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            delay = self._next - now
            self._next = max(now, self._next) + self.interval
        if delay > 0:
            time.sleep(delay)


class _Breaker:
    """连续失败熔断：开启期间拒绝请求，冷却结束后放行试探"""

    def __init__(self, threshold: int = BREAKER_THRESHOLD, cooldown: float = BREAKER_COOLDOWN):
        self.threshold = threshold
        self.cooldown = cooldown
        self._fails = 0
        self._opened_at = 0.0
        self._lock = threading.Lock()

    @property
    def open(self) -> bool:
        """熔断是否生效中"""
        with self._lock:
            if self._fails < self.threshold:
                return False
            if time.monotonic() - self._opened_at >= self.cooldown:
                self._fails = 0     # 冷却结束，放行一次试探
                return False
            return True

    def record(self, ok: bool) -> None:
        """记录一次请求结果；连续失败达到阈值即开启熔断"""
        with self._lock:
            if ok:
                self._fails = 0
                return
            self._fails += 1
            if self._fails >= self.threshold:
                self._opened_at = time.monotonic()
                logger.warning(f'Atlas 请求连续失败 {self._fails} 次，熔断 {self.cooldown:.0f}s')


_THROTTLE = _Throttle()
_BREAKER = _Breaker()            # API JSON（搜索/元数据/任务索引）
_DOWNLOAD_BREAKER = _Breaker()   # 静态剧本 txt（与 API 失败分开计数）


class AtlasClient:
    """按区域访问 Atlas Academy；region 取 cfg.region.value（'CN'/'JP'）"""

    def __init__(self, region: str = 'CN', cache_root: Optional[str] = None,
                 session: Optional[Any] = None, throttle: Optional[_Throttle] = None,
                 breaker: Optional[_Breaker] = None,
                 gender_provider: Optional[Callable[[], str]] = None):
        self.region = region
        self.cache_root = os.path.join(cache_root or get_cache_root(), region)
        self._session = session if session is not None else requests.Session()  # 可注入测试替身
        self._throttle = throttle or _THROTTLE
        self._breaker = breaker or _BREAKER
        self._gender = gender_provider or (lambda: '男')   # 剧本性别分支（默认男）

    @property
    def tts_cache_root(self) -> str:
        """配音缓存目录 cache/tts/{region}（运行时生成，不随 assets 分发；
        MC_TTS_CACHE 覆盖 cache/tts 基目录，不额外拼一层 tts）"""
        return os.path.join(TTS_CACHE_ROOT, self.region)

    # ---- 高层接口 ----

    def search_script(self, query: str, limit: int = 20) -> List[dict]:
        """剧本全文检索：OCR 文本反查 scriptId（§16.5 锁定用）

        返回 [{scriptId, script, score, snippets}, ...]"""
        return self._request(f'{API_BASE}/nice/{self.region}/script/search',
                             params={'query': query, 'limit': limit})

    def get_script_meta(self, script_id: str) -> dict:
        """剧本元数据（scriptSizeBytes、剧本 txt 静态 URL），永久缓存"""
        path = self._cache_path('meta', f'{script_id}.json')
        cached = self._read(path)
        if cached is not None:
            return json.loads(cached)
        data = self._request(f'{API_BASE}/nice/{self.region}/script/{script_id}')
        atomic_write_text(path, json.dumps(data, ensure_ascii=False))
        return data

    def get_script_text(self, script_id: str, meta: Optional[dict] = None) -> str:
        """剧本原文：meta → static txt，永久缓存；scriptSizeBytes 不符时重下一次

        meta 可由调用方透传（get_parsed_script 链路内避免重复读取）"""
        path = self._cache_path('raw', f'{script_id}.txt')
        if meta is None:
            try:
                meta = self.get_script_meta(script_id)
            except AtlasUnavailable as e:
                if not os.path.exists(path):
                    raise     # 无缓存且网络不可用：交给调用方回退
                logger.debug(f'script meta 不可用，使用缓存原文 {script_id}: {e}')
                meta = {}
        text = self._read(path)
        expect = meta.get('scriptSizeBytes') if meta else None
        if text is not None and (expect is None or len(text.encode('utf-8')) == expect):
            return text
        url = meta.get('script') if meta else None
        if not url:
            # §16.2：URL 一律取自 API 返回值，不自行拼接——meta 异常时直接上抛
            raise AtlasUnavailable(f'script meta 缺少 txt URL: {script_id}')
        logger.debug(f'剧本 {script_id} 缓存缺失/大小不符（expect={expect}），重新下载')
        text = self._request(url, as_json=False, timeout=DOWNLOAD_TIMEOUT,
                             breaker=_DOWNLOAD_BREAKER, retries=DOWNLOAD_RETRIES)
        atomic_write_text(path, text)
        if expect is not None and len(text.encode('utf-8')) != expect:
            logger.warning(f'剧本 {script_id} 与元数据大小不符，内容可能已更新')
        return text

    def get_parsed_script(self, script_id: str) -> ParsedScript:
        """对应表清单优先读盘（§16.8）；过期则下载解析并回写清单

        清单含 region / scriptSizeBytes / pages / 相邻剧本 id（§16.6）；
        未知标记在此统一打 debug 日志（§16.4）；
        meta 不可用时暂缓写清单（避免 size 缺失的残缺清单被永久放行），下次重试补全"""
        meta = self._meta_or_none(script_id)
        manifest = self._load_manifest(script_id)
        gender = self._gender()
        if manifest is not None and self._manifest_fresh(manifest, meta, gender):
            return ParsedScript.from_manifest(manifest)
        parsed = parse_script(script_id, self.get_script_text(script_id, meta=meta), gender)
        if meta is None:
            # get_script_text 内部可能已重试并缓存 meta——回读一次（命中缓存，零网络）
            meta = self._meta_or_none(script_id)
        if meta is None:
            logger.debug(f'剧本 {script_id} meta 不可用，暂缓写清单（下次重试补全）')
        else:
            self._save_manifest(script_id, parsed, meta)
        if parsed.unknown_tags:
            logger.debug(f'剧本 {script_id} 未知标记（已剥离）: {parsed.unknown_raw}')
        return parsed

    def _read_cache_entry(self, path: str, ttl: float) -> Optional[Any]:
        """读带 fetched_at 的 JSON 缓存条目；缺失/过期/损坏返回 None"""
        cached = self._read(path)
        if cached is not None:
            try:
                entry = json.loads(cached)
                if time.time() - entry.get('fetched_at', 0) < ttl:
                    return entry['data']
            except (ValueError, KeyError):
                pass
        return None

    def _write_cache_entry(self, path: str, data: Any) -> None:
        atomic_write_text(path, json.dumps({'fetched_at': time.time(), 'data': data},
                                           ensure_ascii=False))

    def load_character_bank(self) -> List[str]:
        """本地角色名库（charaSet 累积，§16.7 P4）：未锁定时 OCR 名字纠错用"""
        data = self._read(self._cache_path('characters.json'))
        if data is None:
            return []
        try:
            parsed = json.loads(data)
            return parsed if isinstance(parsed, list) else []
        except ValueError:
            return []

    def update_character_bank(self, names: List[str]) -> None:
        """合并剧本出场角色到本地名库（幂等，原子写）"""
        bank = set(self.load_character_bank())
        added = [n for n in names if n and n not in bank]
        if not added:
            return
        bank.update(added)
        atomic_write_text(self._cache_path('characters.json'),
                          json.dumps(sorted(bank), ensure_ascii=False, indent=1))

    def clear_tts_cache(self) -> int:
        """清理语音缓存（cache/tts/{region}/*.mp3），返回删除文件数（§16.8 清理入口）"""
        tts_dir = self.tts_cache_root
        count = 0
        if os.path.isdir(tts_dir):
            for name in os.listdir(tts_dir):
                if name.endswith('.mp3'):
                    try:
                        os.remove(os.path.join(tts_dir, name))
                        count += 1
                    except OSError:
                        pass
        return count

    def neighbor_scripts(self, script_id: str, limit: int = 8) -> List[ParsedScript]:
        """同 quest 相邻剧本的解析结果（战斗/插播后秒重锁用，§16.5）

        逐个走清单缓存，通常零网络；单个失败不影响其余"""
        out: List[ParsedScript] = []
        for sid in self._sibling_ids(script_id, self._meta_or_none(script_id))[:limit]:
            try:
                out.append(self.get_parsed_script(sid))
            except AtlasUnavailable as e:
                logger.debug(f'邻居剧本 {sid} 获取失败: {e}')
        return out

    def get_quests(self, ttl: float = WAR_TTL) -> list:
        """全任务索引（关卡标题直连锁定用，§16.5）

        线上无 quests 导出文件（nice_quests/nice_quest 实测 404），改由
        nice_war.json（war→spots→quests，JP ~24MB）展平出任务条目；
        首次/每日下载一次，缓存只存展平结果"""
        path = self._cache_path('quests.json')
        cached = self._read_cache_entry(path, ttl)
        if cached is not None:
            return cached
        data = self._request(f'{API_BASE}/export/{self.region}/nice_war.json')
        quests = []
        for war in data if isinstance(data, list) else []:
            for spot in (war.get('spots') or []):
                for q in (spot.get('quests') or []):
                    if isinstance(q, dict) and q.get('name'):
                        quests.append({'name': q['name'],
                                       'phaseScripts': q.get('phaseScripts')
                                                       or q.get('scripts') or []})
        self._write_cache_entry(path, quests)
        return quests

    def match_quests(self, title: str, top: int = 3) -> List[Tuple[str, str]]:
        """关卡入口标题 → 候选 [(剧本id, 任务名)]（标题与任务名模糊匹配，§16.5 直连锁定）"""
        t = normalize(title)
        if len(t) < 4:
            return []
        ranked = []
        for q in self.get_quests():
            if not isinstance(q, dict):
                continue
            name = normalize(q.get('name') or '')
            if not name:
                continue
            r = SequenceMatcher(None, t, name).ratio()
            if t in name or name in t:
                r = max(r, 0.9)
            if r >= 0.5:
                ranked.append((r, q, q.get('name') or ''))
        ranked.sort(key=lambda x: x[0], reverse=True)
        out: List[Tuple[str, str]] = []
        seen = set()
        for _, q, raw_name in ranked[:top]:
            for phase in (q.get('phaseScripts') or q.get('scripts') or []):
                if not isinstance(phase, dict):
                    continue
                blocks = list(phase.get('scripts') or [])
                if phase.get('scriptId'):
                    blocks.append({'scriptId': phase['scriptId']})
                for block in blocks:
                    sid = block.get('scriptId')
                    if sid and sid not in seen:
                        seen.add(sid)
                        out.append((sid, raw_name))
        return out[:12]   # 候选上限：verify 双页单调兜底正确性，此处仅控成本

    # ---- 对应表清单（§16.6）----

    def _manifest_path(self, script_id: str) -> str:
        """清单缓存路径：{cache}/{region}/scripts/{scriptId}.json"""
        return self._cache_path('scripts', f'{script_id}.json')

    def _load_manifest(self, script_id: str) -> Optional[dict]:
        """读取清单；缺失/损坏返回 None（损坏时告警，等待重解析回写）"""
        cached = self._read(self._manifest_path(script_id))
        if cached is None:
            return None
        try:
            data = json.loads(cached)
        except ValueError:
            logger.warning(f'剧本 {script_id} 清单损坏，重新生成')
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _manifest_fresh(manifest: dict, meta: Optional[dict], gender: str) -> bool:
        """清单版本 + 性别 + scriptSizeBytes 一致才视为新鲜；版本/性别不符清单一律重解析"""
        if manifest.get('version') != MANIFEST_VERSION:
            return False
        if manifest.get('gender') != gender:
            return False
        expect = manifest.get('scriptSizeBytes')
        meta_size = meta.get('scriptSizeBytes') if meta else None
        return expect is None or meta_size is None or expect == meta_size

    def _meta_or_none(self, script_id: str) -> Optional[dict]:
        """获取剧本元数据；失败或结构异常返回 None（调用方按缓存降级）"""
        try:
            meta = self.get_script_meta(script_id)
        except AtlasUnavailable as e:
            logger.debug(f'script meta 不可用: {e}')
            return None
        return meta if isinstance(meta, dict) else None

    def _save_manifest(self, script_id: str, parsed: ParsedScript,
                       meta: Optional[dict]) -> None:
        """写入完整清单（信封 = region + scriptSizeBytes + 核心字段 + 相邻剧本 id）

        meta 缺失或无 scriptSizeBytes 时不写——残缺清单会被 _manifest_fresh 永久放行"""
        size = meta.get('scriptSizeBytes') if meta else None
        if size is None:
            logger.debug(f'剧本 {script_id} meta 无 scriptSizeBytes，暂缓写清单')
            return
        parsed.next_script_id = self._next_script_id(script_id, meta)
        manifest = {'region': self.region, 'scriptSizeBytes': size,
                    **parsed.to_manifest(),
                    'siblingScriptIds': self._sibling_ids(script_id, meta)}
        atomic_write_text(self._manifest_path(script_id),
                          json.dumps(manifest, ensure_ascii=False, indent=1))

    @staticmethod
    def _phase_order(meta: Optional[dict]) -> List[str]:
        """quests[*].phaseScripts 按 phase 顺序 + scripts 顺序展平（含 phase.scriptId）"""
        order: List[str] = []
        if not meta:
            return order
        for quest in meta.get('quests') or []:
            for phase in quest.get('phaseScripts') or []:
                if phase.get('scriptId'):
                    order.append(phase['scriptId'])
                for block in phase.get('scripts') or []:
                    sid = block.get('scriptId')
                    if sid:
                        order.append(sid)
        return order

    def _next_script_id(self, script_id: str, meta: Optional[dict]) -> str:
        """同 quest 顺序下一本（跨本顺序推进用）；末位或缺失返回空"""
        order = self._phase_order(meta)
        try:
            i = order.index(script_id)
        except ValueError:
            return ''
        return order[i + 1] if i + 1 < len(order) else ''

    def _sibling_ids(self, script_id: str, meta: Optional[dict]) -> List[str]:
        """同 quest 相邻剧本 id（战斗/插播后秒重锁用，§16.5）

        真实结构：quests[*].phaseScripts[*] = {phase, scripts: [{scriptId, ...}]}"""
        siblings: List[str] = []
        if not meta:
            return siblings
        for quest in meta.get('quests') or []:
            for phase in quest.get('phaseScripts') or []:
                for block in phase.get('scripts') or []:
                    sid = block.get('scriptId')
                    if sid and sid != script_id and sid not in siblings:
                        siblings.append(sid)
        return siblings

    # ---- 内部 ----

    def _request(self, url: str, params: Optional[dict] = None, as_json: bool = True,
                 timeout: Tuple[float, float] = HTTP_TIMEOUT, breaker: Optional[_Breaker] = None,
                 retries: int = 0) -> Any:
        """限速执行 GET；重试只在最后一次失败计入熔断，统一抛 AtlasUnavailable"""
        br = breaker or self._breaker
        if br.open:
            raise AtlasUnavailable('熔断中，跳过 Atlas 请求')
        last = None
        for attempt in range(retries + 1):
            self._throttle.wait()
            try:
                resp = self._session.get(url, params=params, timeout=timeout)
                resp.raise_for_status()
                br.record(True)
                return resp.json() if as_json else resp.text
            except Exception as e:
                last = e
                if attempt < retries:
                    time.sleep(RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)])
                    continue
                br.record(False)
                raise AtlasUnavailable(f'{url} 请求失败: {last}') from last
        raise AtlasUnavailable(f'{url} 请求失败: {last}')

    def _cache_path(self, *parts: str) -> str:
        """缓存文件路径（含目录创建）"""
        path = os.path.join(self.cache_root, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        return path

    @staticmethod
    def _read(path: str) -> Optional[str]:
        """读取缓存文本；不存在/不可读返回 None"""
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return f.read()
        except OSError:
            return None
