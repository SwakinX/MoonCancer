
from os import cpu_count
from functools import wraps
import sys
from pymem import Pymem
import pymem.memory
import pymem.ressources.structure
from pymem.exception import MemoryReadError
import time
from time import perf_counter, sleep
import threading
from scripts.battle import ce_cache
from common.signal import signal
from scripts.notify import ui_call, set_content as notify_set_content
from scripts.task.cancellation import StopKind
from scripts.task.context import in_api_thread, occupied_pids, recently_used_pids
from scripts.task.schedule import schedule, ScriptStop
from common.logger import get_logger
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Tuple, Dict
import struct

try:
    import regex as re
except ImportError:
    import re
logger = get_logger("Cheat")
# 跨上下文的附加锁：避免两个配置并发启动时同时枚举/选中同一模拟器进程
_attach_lock = threading.Lock()
# 进程选择重入哨兵（按线程）：_select_emulator_pid 执行期间置位，同线程再次
# 进入会无限等待自己持有的 _attach_lock（Lock 不可重入），入口处直接报错暴露
_selecting = threading.local()
PATTERNF = b"\xFF\xFF\xFF\xFF"
PATTERNR = b"\x00\x00\x00\x00\x1A\xC8\x06"
DEFAULT_ATK = 8000000
DEFAULT_HP = 10000000
DEFAULT_HPUL = 10000000
DEFAULT_NPL = 0

class CheatEngine():
    _offsets = {
    'CN': {
        'ATK': 0x148,
        'HP': 0x154,
        'HPUL': 0x158,
        'NPL': 0x17C,
        'NPLO': 0x3C,
        'OUR': 0x16C,
        'OUR1': 0x1BC
        },
    'JP': {
        'ATK': 0x148,
        'HP': 0x154,
        'HPUL': 0x158,
        'NPL': 0x17C,
        'NPLO': 0x3C,
        'OUR': 0x16C,
        'OUR1': 0x1BC
        }
    }
    def __init__(self, pid=None, force=False, cfg=None):
        # 每个任务上下文持有独立的 CheatEngine（多开各自附加各自的模拟器进程）；
        # 进程搜索与选择在 get_or_create_cheat_engine 中完成，这里只按 pid 附加
        self._lock = threading.RLock()
        self._apendLock = threading.Lock()
        self._patterns = {}
        self._found = {}
        self._failure = []
        self._ctx = None
        self._cfg = cfg
        self._pid = pid
        self.pm = None
        self.init_engine(force)

    @property
    def cfg(self):
        """本引擎依赖的配置：优先显式注入，否则按所属上下文解析，最后回退全局代理"""
        if self._cfg is not None:
            return self._cfg
        ctx = self.ctx
        if ctx is not None:
            return ctx.cfg
        from common.config import cfg as cfg_proxy
        return cfg_proxy

    @property
    def ctx(self):
        """所属任务上下文：优先创建时所在上下文，否则按当前线程解析"""
        if self._ctx is not None:
            return self._ctx
        from scripts.task.context import current_ctx
        return current_ctx()

    def init_engine(self, force=False):
        """附加到构造时给定的模拟器进程 pid；pid 缺失仅记录错误"""
        if not force and getattr(self, '_init_attempted', False) and self.is_pymem_valid():
            return
        self._init_attempted = True
        if self._ctx is None:
            # 任务线程：取绑定上下文；主线程（cheat/alter 界面）：
            # 归属到当前 tab 配置的上下文，保证附加的 pid 能被其他配置的弹窗标记
            from scripts.task.context import current_ctx, resolve_ui_ctx
            self._ctx = current_ctx() or resolve_ui_ctx()
        with self._lock:
            try:
                self.region = self.cfg.region.value
                self.offsets = self._offsets[self.region]
                self.max_workers = int(cpu_count()/2) or 4
                if self._pid is None:
                    logger.error("CheatEngine 未指定模拟器进程 pid")
                    return
                # 已安装的 pymem 版本签名是 Pymem(process_name)，int 类型即按 pid 附加
                self.pm = Pymem(self._pid)
                if self.pm is not None:
                    # 提前登记占用，防止并发启动的另一配置选中同一进程
                    ctx = self.ctx
                    if ctx is not None:
                        ctx.ce_pid = self.pm.process_id
                        # 来源标记：附加成功落 'attach'（不覆盖选择流程已写的来源——
                        # 预登记/auto/dialog 的 ce_pid 与本处同一 pid，来源以选择时点为准）
                        if getattr(ctx, 'ce_pid_by', None) is None:
                            ctx.ce_pid_by = 'attach'
                    logger.info(f"Process {self.cfg.vmProcessName.value} process_id {self.pm.process_id}")
                    # 模拟器重启后 pid 变化，旧 pid 桶的地址已失效 → 自动清除
                    purge_stale_address_buckets()
            except ScriptStop:
                raise
            except Exception as e:
                logger.error("Error initializing CheatEngine: %s", e)
                self.pm = None

    def is_pymem_valid(self) -> bool:
        """检查 Pymem 实例是否仍有效"""
        if not hasattr(self, 'region') or self.region != self.cfg.region.value:
            return False
        try:
            if not self.pm: return False
            current_pid = self.pm.process_id
            import psutil
            process = psutil.Process(current_pid)
            if process.name() == self.cfg.vmProcessName.value:
                return True
            return False
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            return False
        except Exception:
            return False

    def _reattach(self):
        """重连到构造时给定的 pid（模拟器重启后 pid 失效则置空）"""
        self._init_attempted = False
        self.init_engine(force=True)
        return self.pm is not None

    # ---------- 地址缓存（按进程 pid 分桶，避免多开串地址） ----------
    def _pid_key(self) -> str:
        return str(self.pm.process_id) if self.pm is not None else ''

    def _stored_addresses(self) -> Dict[str, List[int]]:
        """本进程已缓存的地址 {key: [addr]}"""
        if self.pm is None:
            return {}
        return ce_cache.get(self._pid_key())

    def _save_addresses(self, result: Dict[str, List[int]]):
        if self.pm is None or not result:
            return
        pid = self._pid_key()
        ce_cache.update(pid, result)

    def log_write_error(func):
        """装饰器：处理内存写入错误并记录日志"""
        @wraps(func)
        def wrapper(self, address, value=None):
            if value is None:
                value = func.__defaults__[0] if func.__defaults__ else 0
            try:
                return func(self, address, value)
            except Exception as e:
                offset_name = func.__name__.replace('write_', '').upper()
                offset = self.offsets.get(offset_name, 0)
                logger.warning(f"Failed to write {offset_name} at address {address+offset}")
                logger.debug(f"{offset_name} write error: {str(e)}")
        return wrapper

    @log_write_error
    def write_atk(self, address, value = DEFAULT_ATK):
        self.pm.write_int(address+self.offsets['ATK'], value)
        logger.debug("Attack value set to: "+str(value))

    @log_write_error
    def write_hp(self, address, value = DEFAULT_HP):
        self.pm.write_int(address+self.offsets['HP'], value)
        logger.debug("HP value set to: "+str(value))

    @log_write_error
    def write_hpul(self, address, value = DEFAULT_HPUL):
        self.pm.write_int(address+self.offsets['HPUL'], value)
        logger.debug("HPUL value set to: "+str(value))

    @log_write_error
    def write_npl(self, address, value = DEFAULT_NPL):
        self.pm.write_int(address+self.offsets['NPL'], value)
        logger.debug("NPL value set to: "+str(value))

    def is_ourside(self, address):
        return self.pm.read_int(address + self.offsets['OUR']) == 0 and self.pm.read_int(address + self.offsets['OUR1']) <= 2

    def _clean_address(self, address):
        if self.pm.read_int(address + 0x8) == 444442:
            try:
                self.pm.write_int(address + 0x8, 444443)
            except Exception:
                logger.warning("Address %s mark error", str(hex(address)))
                return
            logger.debug("Address %s marked ", str(hex(address)))

    def clean_all_address(self):
        """清除本进程（pid 分桶）的地址缓存"""
        if self.pm is None:
            ce_cache.clear()
        else:
            pid = self._pid_key()
            ce_cache.remove(pid)
        logger.info("All addresses cleaned")
    
    def get_pattern(self, num=2):
        """生成特征码"""
        if num < 1:
            raise ValueError("输入的数字必须大于等于1")
        h = struct.pack('<I', num)  # 转换为4字节
        if num == 1:
            return re.escape(PATTERNF) + re.escape(h) + re.escape(PATTERNR)
        return re.escape(h) + re.escape(PATTERNR)

    def is_stored(self, patterns:Dict[str, bytes]) -> Tuple[Dict[str, List[int]], Dict[str, bytes]]:
        """查询已有内存地址"""
        stored = self._stored_addresses()
        stored_addres = {}
        not_stored_list = {}
        for key, value in patterns.items():
            address = stored.get(key)
            if address:
                if isinstance(address, list):
                    stored_addres.setdefault(key, []).extend(address)
                else:
                    stored_addres.setdefault(key, []).append(address)
            else:
                not_stored_list[key] = value
        return stored_addres, not_stored_list

    def find_address(self, nums):
        """串行化地址扫描，保护共享的 _found/_failure（RLock 可重入避免死锁）"""
        with self._lock:
            return self._scan_address(nums)

    def _scan_address(self, nums):
        self._found = {}
        nums_list = list(nums) if not isinstance(nums, list) else nums
        chunk_size = 20
        time_satrt = perf_counter()
        if not self.is_pymem_valid():
            self.init_engine(force=True)

        if len(nums_list) <= 30:
            self._patterns = {str(pat): self.get_pattern(pat) for pat in nums_list}
            with self._lock:
                self._found.update(self.scan_memory(self._patterns))
        else:
            for i in range(0, len(nums_list), chunk_size):
                chunk = nums_list[i:i + chunk_size]
                self._patterns = {str(pat): self.get_pattern(pat) for pat in chunk}
                with self._lock:
                    result = self.scan_memory(self._patterns)
                    self._found.update(result)
                    if self._failure:
                        break
        logger.info("Time used: %.2f seconds", perf_counter() - time_satrt)
        return self._found


    def scan_memory(self, patterns:Dict[str, bytes], max_retries=5) -> Dict[str, List[int]]:
        """扫描内存以查找给定的正则表达式模式"""
        stored_addres, not_stored_list = self.is_stored(patterns)
        if not_stored_list == {}:
            logger.info(f"Use storged patterns: {stored_addres.keys()}")
            return stored_addres
        else:
            retry_count = 0
            while retry_count < max_retries:
                try:
                    result = self.pattern_scan_all(patterns)
                    break
                except ScriptStop: raise
                except Exception as e:
                    logger.warning(f"Memory access failed (attempt {retry_count+1}/{max_retries}): {e}")
                    if retry_count == max_retries - 1:
                        raise e
                    retry_count += 1
                    sleep(0.2)
            if result: self._save_addresses(result) # 记录地址（按pid分桶）
            self._failure.clear()
            self._failure.extend(str(k) for k in patterns.keys() if k not in result.keys())
        if stored_addres:
            logger.info(f"Use storged address: {stored_addres.keys()}")
            if result:
                result = {**stored_addres,**result}
        if self._failure:
            logger.warning(f"not found Patterns: {self._failure}")
        return result
            
    def pattern_scan_all(self, patterns):
        """扫描整个地址空间以查找给定的正则表达式模式"""
        user_space_limit = 0x7FFFFFFF0000 if sys.maxsize > 2**32 else 0x7fff0000
        next_region = 0
        MEMORY_PROTECTIONS = [
            pymem.ressources.structure.MEMORY_PROTECTION.PAGE_EXECUTE,
            pymem.ressources.structure.MEMORY_PROTECTION.PAGE_EXECUTE_READ,
            pymem.ressources.structure.MEMORY_PROTECTION.PAGE_EXECUTE_READWRITE,
            pymem.ressources.structure.MEMORY_PROTECTION.PAGE_READWRITE,
            pymem.ressources.structure.MEMORY_PROTECTION.PAGE_READONLY,
        ]
        scan_results = {}

        # 准备扫描任务（池内线程绑定任务上下文，使 schedule.sleep/checkStop 按当前任务生效）
        initializer = None
        ctx = self.ctx
        if ctx is not None:
            from scripts.task.context import run_in_ctx
            initializer = run_in_ctx(ctx, lambda: None)
        with ThreadPoolExecutor(max_workers=self.max_workers, initializer=initializer) as executor:
            futures = {}
            while next_region < user_space_limit:
                try:
                    mbi = pymem.memory.virtual_query(self.pm.process_handle, next_region)
                    next_region = mbi.BaseAddress + mbi.RegionSize
                    if mbi.state == pymem.ressources.structure.MEMORY_STATE.MEM_COMMIT and mbi.protect in MEMORY_PROTECTIONS:
                        schedule.sleep(0)
                        future = executor.submit(self.scan_pattern_page, patterns, mbi.BaseAddress, next_region)
                        futures[future] = (mbi.BaseAddress, next_region)
                except MemoryReadError as e:
                    logger.critical(f"无法读取内存区域 {next_region}: {e}")
                    next_region += 0x1000

            for future in as_completed(futures):
                start, end = futures[future]
                try:
                    page_result = future.result()
                    for key, addresses in page_result.items():
                        if key not in scan_results:
                            scan_results[key] = []
                        scan_results[key].extend(addresses)
                except ScriptStop:
                    for future in futures:
                        future.cancel()
                    executor.shutdown(wait=False)
                    raise
                except Exception as e:
                    logger.warning(f"扫描内存区域 {start:X}-{end:X} 时出错: {e}")
        return scan_results

    def scan_pattern_page(self, patterns: Dict[str, bytes], start, end):
        """扫描内存页中是否存在特征码"""
        page_bytes = pymem.memory.read_bytes(self.pm.process_handle, start, end - start)
        page_results = {}

        for key, value in patterns.items():
            schedule.sleep(0)
            for match in re.finditer(value, page_bytes, re.DOTALL):
                found_address = start + match.span()[0]
                if key == '1':
                    found_address = found_address + 0x04    # 1号位加上偏移量
                if key not in page_results:
                    page_results[key] = []
                page_results[key].append(found_address)
        return page_results

    def modify(self, address, atk=None, hp=None, hpul=None, npl=None, isourside = False):
        modified = False
        for add in address:
            self._clean_address(add)
            if isourside and not self.is_ourside(add): continue
            modified  = True
            self.write_atk(add, atk) if atk is not None else None
            self.write_hp(add, hp) if hp is not None else None
            self.write_hpul(add, hpul) if hpul is not None else None
            self.write_npl(add, npl) if npl is not None else None
        return modified 
    def fast_enhance(self, num = 2):
        """快速增强从者"""
        logger.info(f"Fast enhance {num} start")
        result = self.find_address([num])
        if result:
            for key, address in result.items():
                self.modify(address, atk=DEFAULT_ATK, hp=DEFAULT_HP, hpul=DEFAULT_HPUL, npl=DEFAULT_NPL, isourside=True)
                logger.info("Enhance success")
                return True
        else:
            logger.info("No address found")
            return False

    def kill_allEnemy(self, s, max_enemies):
        """杀死所有敌人"""
        logger.info("Kill all enemy start")
        logger.debug(f"servant count: {s}; enemie value: {max_enemies}")
        if s < 1 or max_enemies < 1:
            logger.warning("Invalid servant count or enemie  value")
            return False, []
        start = s +1
        end = start + max_enemies
        result = self.find_address(range(start, end))
        if result:
            ourside = []
            enemys = []
            nex = max(int(key) for key in result.keys() if key.isdigit())
            for key, address in result.items():
                for add in address:
                    self._clean_address(add)
                    if int(key)<=6 and self.is_ourside(add): 
                        ourside.append(int(key))
                        continue
                    self.pm.write_int(add + self.offsets['HP'], 0)
                    self.pm.write_int(add + self.offsets['HPUL'], 0)
                    self.pm.write_int(add + self.offsets['ATK'], 0)
                    enemys.append(int(key))
            if enemys: logger.info("Kill Position: %s to %s", min(enemys), max(enemys))
            ourside = [x for x in ourside if x not in enemys]
            logger.debug(f"Kill all enemy success, kill {len(enemys)} enemies, skip {len(ourside)} servants")
            return nex, ourside
        else:
            logger.info("No address found for : %s to %s", str(start), str(end-1))
            return False, []

    def modify_value(self, start=1, end=3, atk=None, hp=None, hpul=None, npl=None, isourside = False):
        """自定义修改值"""
        if start > end:
            logger.warning("start value should be less than end value")
            return False
        logger.info("Modify Position: %s to %s", str(start), str(end))
        result = self.find_address(range(start, end+1))
        if result:
            modified = []
            for key, address in result.items():
                if self.modify(address, atk=atk, hp=hp, hpul=hpul, npl=npl, isourside=isourside):
                    modified.append(key)
            logger.info(f"modified patterns: {sorted(modified)}")
            return True
        else:
            logger.info("No patterns found")
            return False
    
    def alter_value(self, rows):
        """根据给定的行数据修改值（全程持锁：模式填充/扫描/pymem 写入是同一
        共享 pm 句柄上的序列，并发方（任务线程 modify_value 与守护重启线程
        enhance_from_screen）交错写会命中错误地址）"""
        with self._lock:
            self._patterns = {}
            self._found = {}
            for row in rows:
                if len(row) < 7 or row[1] is None or (row[2] is None and row[3] is None):
                    logger.warning("Row %s is incomplete", str(row[0]))
                    continue
                if row[5] is None and row[6] is None and row[4] is None:
                    logger.warning("Row %s is no modification item exists", str(row[0]))
                    continue
                logger.info("Alter %s start", str(row[0]))
                lv = struct.pack('<I', row[1])
                atk = struct.pack('<I', row[2]) if row[2] is not None else None
                hp = struct.pack('<I', row[3]) if row[3] is not None else None
                pattern_parts = [
                    re.escape(lv),
                    b'....',  # 4字节通配符
                    re.escape(atk) if atk is not None else b'....',  # 4字节通配符
                    b'....',  # 4字节通配符
                    re.escape(b'\x00\x00\x00\x00'),  # 4字节零值
                    re.escape(hp) if hp is not None else b'....'  # 4字节通配符
                ]
                self._patterns[row[0]] = b''.join(pattern_parts)
            result = self.scan_memory(self._patterns)
            if result:
                res = [(row, result.get(row[0])) for row in rows if result.get(row[0])]
                for row, address in res:
                    for add in address:
                        self.pm.write_int(add + 0x8, row[4]) if row[4] is not None else None
                        self.pm.write_int(add + 0x14, row[5]) if row[5] is not None else None
                        self.pm.write_int(add + 0x18, row[5]) if row[5] is not None else None
                        self.pm.write_int(add + self.offsets['NPLO'], row[6]) if row[6] is not None else None
                    logger.info("Row %s modified", str(row[0]))
            return result.keys(), self._failure


def purge_stale_address_buckets():
    """清除 pid 已失效（进程不存在）的地址缓存桶。

    模拟器重启后模拟器进程 pid 会变化，旧 pid 桶的地址全部失效，
    且 clean_all_address 只能清除当前附加进程的桶——孤儿桶只能在此清理。"""
    cache = ce_cache.get_all()
    if not cache:
        return
    import psutil
    stale = []
    for pid_key in list(cache.keys()):
        try:
            psutil.Process(int(pid_key))
        except (ValueError, psutil.NoSuchProcess, psutil.AccessDenied,
                psutil.ZombieProcess):
            stale.append(pid_key)  # 非数字键（旧格式）或进程已死 → 桶失效
        except Exception:
            continue
    if stale:
        ce_cache.remove_stale(stale)
        logger.info(f'Cleaned stale address buckets: {stale}')


def _enumerate_candidates(name):
    """枚举指定名称的模拟器进程。

    不用 psutil.process_iter：其内部 _pmap 会跨调用复用缓存的 Process 实例，
    而 Windows 上 Process.name 首次调用后将结果永久缓存在实例上（见 psutil
    __init__.py 的 name 属性）——模拟器重启后新 VM 进程首次被枚举时名称查询
    可能拿到暂时性的错误值，此后进程实际存在却始终匹配不到，只能重启脚本
    恢复。这里对每个 pid 全新建 Process 实例重新查询，确保名称实时。"""
    import psutil
    result = []
    for pid in psutil.pids():
        try:
            proc = psutil.Process(pid)  # 全新实例，绕过 process_iter 的实例/名称缓存
            if proc.name() == name:
                # 填充 info 字典，保持与 process_iter(attrs) 相同的调用约定
                #（_select_emulator_pid 的多候选路径依赖 p.info['name']）
                proc.info = {'pid': pid, 'name': name}
                result.append(proc)
        except Exception:
            continue  # 进程已退出/权限不足等，跳过
    return result


# 进程选择弹窗回调（由 app 层启动时注入，scripts 层不反向依赖 view）
_process_select_dialog = None


def register_process_select_dialog(fn):
    """注入模拟器进程选择弹窗（签名 (entries, config_name, on_created=None) -> pid|None）。

    on_created：主线程对话框创建后、进入模态循环前被调用，入参为对话框句柄；
    其返回 False 表示等待方已请求关闭（停止令牌/外部代答先于创建到达），此时
    不得进入模态循环，直接返回 None。"""
    global _process_select_dialog
    _process_select_dialog = fn


# ---- 多开进程归属：按配置绑定的实例确定性解析（设计文档 §5.5 四级链） ----
# VM 进程的父进程是系统服务（MuMuVMMSVC）而非播放器，父子关系不能用于归属。
# 两条相互独立的依据（实测 MuMu 12，双实例）：
#   cmdline —— VM 进程命令行携带实例号：
#       MuMuVMMHeadless.exe --comment MuMuPlayer-12.0-<N> --startvm <uuid>-00000000000<N>
#   adb_port —— 监听该配置 ADB 端口（cfg.device，如 127.0.0.1:16384）的就是 VM 进程：
#       MuMuManager 对实例 0 报 adb_port=16384，netstat 显示 16384 由 MuMuVMMHeadless
#       监听；实例 1 为 16416。不依赖命令行格式，对模拟器类型无假设。
_MUMU_COMMENT_RE = re.compile(r'MuMuPlayer-(?:[\d.]+-)?(\d+)$')
_STARTVM_RE = re.compile(r'-([0-9A-Fa-f]{12})$')


def _vm_instance_index(proc, sim_type: str):
    """VM 进程对应的模拟器实例号；无法解析（命令行不可读 / 格式不符）
    返回 None，调用方走其他依据。只对格式经过实机验证的模拟器类型解析——
    未验证的类型宁可判为歧义，不可猜（附加错实例 = 内存改到别的游戏上）。"""
    if sim_type in ('leidian', 'leidian14'):
        # 真机验证（2026-11-29，雷电9/14 双开+独占两态）：Ld9BoxHeadless cmdline
        # `--comment leidian<N>` 即安装内实例号。startvm GUID 尾段恒 000000000000，
        # 不可作回退依据；两安装内部编号独立，同号 VM 同跑时解析出多候选 →
        # 上层按歧义处理（宁可弹窗不猜）。
        try:
            cmd = proc.cmdline()
        except Exception:
            return None
        if not isinstance(cmd, (list, tuple)):
            return None
        for i, tok in enumerate(cmd[:-1]):
            if tok == '--comment':
                m = re.search(r'leidian(\d+)$', str(cmd[i + 1]))
                if m:
                    return int(m.group(1))
        return None
    if sim_type not in ('mumu', 'mumu_global'):
        return None
    try:
        cmd = proc.cmdline()
    except Exception:
        return None
    if not isinstance(cmd, (list, tuple)):
        return None
    startvm = None
    for i, tok in enumerate(cmd[:-1]):
        try:
            nxt = str(cmd[i + 1])
        except Exception:
            continue
        if tok == '--comment':
            m = _MUMU_COMMENT_RE.search(nxt)
            if m:
                return int(m.group(1))
        elif tok == '--startvm':
            m = _STARTVM_RE.search(nxt)
            if m:
                startvm = int(m.group(1), 16)
    return startvm


def _config_adb_port(ctx):
    """配置 ADB 地址里的端口（cfg.device，如 '127.0.0.1:16384' → 16384）；
    配置不可读 / 地址不带端口（如 'emulator-5554'）返回 None。"""
    try:
        m = re.search(r':(\d+)$', str(ctx.cfg.device.value).strip())
        return int(m.group(1)) if m else None
    except Exception:
        return None


def _adb_port_pids(ctx, candidates) -> set:
    """候选集中监听该配置 ADB 端口的进程 pid 集合。

    psutil.net_connections 在个别平台/权限下不可用 → 空集（跳过该依据）。
    监听者若不是候选 VM 进程（别的模拟器由服务进程代持端口等）同样为空集——
    该依据只做"能对上就用"，不做任何推断。"""
    port = _config_adb_port(ctx)
    if port is None:
        return set()
    cand_pids = {p.pid for p in candidates}
    try:
        import psutil
        return {c.pid for c in psutil.net_connections(kind='tcp')
                if c.status == psutil.CONN_LISTEN and c.laddr is not None
                and c.laddr.port == port and c.pid in cand_pids}
    except Exception as e:
        logger.debug(f'ADB 端口监听查询失败（跳过 adb_port 依据）: {e!r}')
        return set()


def _resolve_instance_pid(ctx, candidates):
    """按配置绑定的实例在候选集中定位 VM 进程；返回 (pid, 依据) 或 (None, None)。

    cmdline 与 adb_port 两条依据（见上方注释）任一恰好给出唯一候选即采用；
    两条都给出但指向不同进程，说明配置的 instance_id 与 device 指向了不同的
    实例（改绑后没同步），视为无法解析——宁可判为歧义也不猜。"""
    try:
        sim_type = ctx.cfg.simulatorType.value
        instance = int(ctx.cfg.instanceID.value)
    except Exception:
        return None, None
    by_cmd = {p.pid for p in candidates if _vm_instance_index(p, sim_type) == instance}
    by_adb = _adb_port_pids(ctx, candidates)
    if len(by_cmd) > 1 or len(by_adb) > 1:
        return None, None
    cmd_pid = next(iter(by_cmd), None)
    adb_pid = next(iter(by_adb), None)
    if cmd_pid is not None and adb_pid is not None and cmd_pid != adb_pid:
        logger.warning(f"[{getattr(ctx, 'name', None)}] instance_id={instance} 对应进程 {cmd_pid}，"
                       f"但配置的 ADB 端口由进程 {adb_pid} 监听——配置的实例与连接地址不一致，"
                       f"不自动选定")
        return None, None
    if cmd_pid is not None:
        return cmd_pid, 'cmdline'
    return adb_pid, 'adb_port' if adb_pid is not None else None


# ---- 待应答的进程选择弹窗登记（API 可查询；停止/迟到的预登记可关窗） ----
_pending_lock = threading.Lock()
_pending_selects: Dict[str, '_PendingSelect'] = {}


class _PendingSelect:
    """一次待人工应答的进程选择弹窗（主线程模态框）的登记项。

    选择流程所在线程在 ui_call 等待期间轮询（见 _select_emulator_pid_impl）：
    外部预登记命中空闲候选即关窗采用——agent 可能在弹窗出现后才
    device/connect，因此代答逻辑不依赖预登记先于建窗；停止令牌置位即关窗退出。
    关窗请求可能先于对话框创建到达（主线程尚未执行 run）：以 _closing 记录，
    on_created 据此不进入模态循环。"""

    def __init__(self, cfg, entries, free_pids):
        self.cfg = cfg
        self.entries = entries
        self.free_pids = list(free_pids)
        self._lock = threading.Lock()
        self._dlg = None
        self._closing = False
        self._close_sent = False

    def on_created(self, dlg):
        """主线程对话框创建后、模态循环前调用：登记句柄；已请求关闭返回 False"""
        with self._lock:
            self._dlg = dlg
            return not self._closing

    def close(self):
        """请求关闭弹窗（任意线程可调，幂等）：已创建则投递主线程 reject，
        未创建则标记为不弹出"""
        with self._lock:
            self._closing = True
            dlg = self._dlg
            send = dlg is not None and not self._close_sent
            self._close_sent = True
        if not send:
            return

        def _reject():
            try:
                dlg.reject()
            except Exception:
                pass    # 已被用户关闭并销毁：无需再关

        # ui_request 跨线程投递；模态循环内嵌的事件循环会处理投递的槽
        signal.ui_request.emit(_reject)

    def snapshot(self) -> dict:
        return {'kind': 'process_select', 'cfg': self.cfg,
                'candidates': [dict(e) for e in self.entries]}


def pending_select(cfg=None):
    """待应答的进程选择弹窗快照（契约 §3.1 device.pending_dialog）；无则 None。
    cfg 省略取任一（_attach_lock 全局单弹窗互斥，同一时刻至多一个）。"""
    with _pending_lock:
        pend = (_pending_selects.get(cfg) if cfg is not None
                else next(iter(_pending_selects.values()), None))
    return pend.snapshot() if pend is not None else None


def answer_pending_select(cfg, pid) -> bool:
    """以 pid 代答某配置待应答的进程选择弹窗（device/connect 预登记时调用）。

    pid 须在其空闲候选内（调用方已完成进程校验）；关窗后选择流程读到预登记
    的 ce_pid 即采用。无待应答弹窗/ pid 不在候选内返回 False（普通预登记）。"""
    with _pending_lock:
        pend = _pending_selects.get(cfg)
    if pend is None or pid not in pend.free_pids:
        return False
    pend.close()
    return True


def _ambiguous_reason(entries) -> str:
    """进程歧义的可读原因（终态 reason；候选清单供 agent 选 pid 后预登记）"""
    cand = '、'.join(f"PID {e['pid']}（启动 {e['start']}{'，' + e['owner'] + ' 占用' if e.get('owner') else '，空闲'}）"
                     for e in entries)
    return (f'多个空闲模拟器进程且无法按实例号解析，需指定附加目标：{cand}。'
            f'处理：POST /device/connect 带候选 pid 预登记，再 POST /task/restart')


def _select_emulator_pid(ctx):
    """搜索同名模拟器进程并（必要时）弹窗选择；全局排队，同一时间只有一个弹窗。

    - 进程未就绪时轮询等待：模拟器刚启动/重启时 MuMuManager 可能先报告
      "已启动"而 VM 进程尚未出现在进程列表（实测有 2 分钟以上的窗口），
      只枚举一次会报"找不到进程"且重置连接无法恢复
    - 归属判定依次：显式预登记（device/connect 的 pid）→ 按配置绑定的实例
      解析（VM 进程命令行实例号 / 配置 ADB 端口的监听者，两条独立依据）→
      上次附加的残留（仍存活且空闲则沿用）；命中即直接附加不弹窗
    - 唯一候选 / 唯一空闲：直接返回 pid，不弹窗
    - 仍有多个空闲：API/agent 驱动的流程（任务由 /task/start 提交，或本线程即
      API 调用线程）**不弹人工选择窗**——agent 看不见也点不到 MoonCancer 自己
      的窗口，任务线程会永久卡死在弹窗里；改为触发即停（StopKind.CE_AMBIGUOUS，
      终态携带候选清单，预登记 pid 后 restart）。界面启动的任务弹窗选择
      （启动时间显示 + 占用标记，强制置顶，提醒一次）——等待可被停止令牌
      中断（关窗退出），弹窗期间到达的预登记视为代答
    - 全部被其他配置占用：ScriptStop 干净终止
    等待其他配置的弹窗时 debug 级记录、不超时，仅响应主动结束。"""
    myself = ctx.name if ctx is not None else None
    if getattr(_selecting, 'active', False):
        # 同线程重入（如附加流程内部误触发 dev.ce property）：不递归等待
        # 自己持有的 _attach_lock，直接报错暴露调用点
        raise ScriptStop('模拟器进程选择重入（附加流程内部不应再次触发进程搜索）')
    _selecting.active = True
    try:
        return _select_emulator_pid_impl(ctx, myself)
    finally:
        _selecting.active = False


def _select_emulator_pid_impl(ctx, myself):
    name = ctx.cfg.vmProcessName.value

    # 进程就绪等待不持锁：等待可达 connectionTimeout（180s+），锁内等待会阻塞
    # 其他配置的全部 CE 请求
    endtime = time.time() + max(ctx.cfg.connectionTimeout.value, 180)
    waited = 0
    while not (candidates := _enumerate_candidates(name)):
        if time.time() > endtime:
            logger.error(f"Process {name} not found")
            return None
        elapsed = waited * 2
        if waited % 5 == 0:
            logger.warning(f"模拟器进程 {name} 尚未就绪，等待模拟器完成启动...")
        # 等待进度进任务条/摘要（多开启动阶段用户可见）
        notify_set_content(f'等待模拟器进程就绪 ({elapsed}s)', None)
        waited += 1
        schedule.sleep(2)

    # 选择/claim 关键区持锁（全局单弹窗互斥）；排队时 debug 级记录、不超时，仅响应主动结束
    queue_wait = 0
    while not _attach_lock.acquire(timeout=0.5):
        if queue_wait % 10 == 0:  # acquire 已阻塞 0.5s，约每 5s 一条
            logger.debug(f'[{myself}] 等待其他配置的模拟器进程选择...')
        queue_wait += 1
        schedule.checkSuspend()
        schedule.checkStop()
    try:
        def _claim(pid: int, by: str) -> int:
            """选定即登记占用：ce_pid 原本要等 Pymem 附加完成后才登记，若在锁释放
            后才登记，排队中的下一个配置的弹窗会在空窗期枚举不到占用标记，导致
            同一进程在相邻两个弹窗里都显示为可选。by 记来源（status
            device.process.resolved_by 读端）：'pre_registered'=命中预登记、
            'cmdline'/'adb_port'=按实例解析（命令行实例号 / 配置 ADB 端口监听者）、
            'sticky'=沿用上次附加的进程、
            'auto'=单候选/唯一空闲直选、'dialog'=弹窗选择。"""
            ctx.ce_pid = pid
            ctx.ce_pid_by = by
            return pid

        # 就绪等待期间/锁外枚举后状态可能已变，锁内重枚举一次定夺
        candidates = _enumerate_candidates(name)
        if not candidates:
            raise ScriptStop(f'模拟器进程 {name} 已退出（等待期间进程状态变化）')

        # 归属判定顺序（设计文档 §5.5 四级链的落地子集）——每一步都要求目标进程
        # 在候选集内且未被其他配置占用，不满足则落到下一步：
        #   ① 显式预登记（device/connect 的 pid，ce_pid_by='pre_registered'）最优先
        #   ② 按配置绑定的实例解析：命令行实例号 / 配置 ADB 端口的监听者（两条独立
        #      依据，见 _resolve_instance_pid）——配置绑定哪个实例就是哪个进程
        #   ③ 上次附加的残留（该进程仍存活且空闲）：粘性沿用
        # ②必须先于③：残留来自上一轮的弹窗/直选结果，可能与配置当前绑定的实例
        # 不符——沿用残留会把内存修改打到别的游戏实例上。
        # 之后才是单候选/唯一空闲直选、API 触发即停、人工弹窗。
        # 竞态说明：预登记（api.tools._claim_pid 写 ctx.ce_pid）与本选择流程
        # （各 _claim）的占用判定同源 occupied_pids（ce_pid 即登记凭据）；
        # 本流程全程持 _attach_lock，弹窗/直选之间不会双占。
        cand_pids = {p.pid for p in candidates}
        occupied = occupied_pids()      # 运行中占用：禁选

        def _free(pid) -> bool:
            return pid in cand_pids and occupied.get(pid) in (None, myself)

        pre_pid = getattr(ctx, 'ce_pid', None)
        if pre_pid is not None and getattr(ctx, 'ce_pid_by', None) == 'pre_registered':
            if _free(pre_pid):
                logger.info(f"[{myself}] 命中预登记 pid {pre_pid}，直接附加（跳过进程选择）")
                return _claim(pre_pid, 'pre_registered')
            logger.warning(f"[{myself}] 预登记 pid {pre_pid} 已失效"
                           f"（不在候选集或已被配置'{occupied.get(pre_pid)}'占用），按正常流程选择")

        inst_pid, inst_by = _resolve_instance_pid(ctx, candidates)
        if inst_pid is not None and _free(inst_pid):
            logger.info(f"[{myself}] 按实例解析到进程 PID {inst_pid}（依据 {inst_by}），直接附加")
            return _claim(inst_pid, inst_by)

        if pre_pid is not None and _free(pre_pid):
            logger.info(f"[{myself}] 沿用上次附加的进程 PID {pre_pid}")
            return _claim(pre_pid, 'sticky')

        if len(candidates) == 1:
            if not _free(candidates[0].pid):
                raise ScriptStop(f'模拟器进程已被配置"{occupied[candidates[0].pid]}"占用')
            logger.info(f"Single {name} process (PID {candidates[0].pid}), attach directly")
            return _claim(candidates[0].pid, 'auto')

        last_used = recently_used_pids()  # 历史使用：信息性标记（不禁选）

        def fmt_start(ct):
            """进程启动时间（本地时间），供用户判断进程归属"""
            try:
                return time.strftime('%H:%M:%S', time.localtime(ct))
            except Exception:
                return '?'

        entries = []
        free_pids = []
        for p in candidates:
            owner = occupied.get(p.pid)
            last = last_used.get(p.pid)
            try:
                start_time = fmt_start(p.create_time())
            except Exception:
                start_time = '?'
            enabled = not (owner is not None and owner != myself)
            if enabled:
                free_pids.append(p.pid)
            last_used_by = last if (last is not None and last != owner) else None
            entries.append({'pid': p.pid, 'name': p.info['name'],
                            'start': start_time, 'owner': owner,
                            'last_used': last_used_by, 'enabled': enabled})

        # 只有一个未被其他配置占用的进程：直接附加，无需选择
        if len(free_pids) == 1:
            logger.info(f"[{myself}] single free process (PID {free_pids[0]}), attach directly")
            return _claim(free_pids[0], 'auto')
        if not free_pids:
            logger.error(f"[{myself}] no free {name} process, all occupied: {occupied}")
            raise ScriptStop('没有可附加的空闲模拟器进程（全部被其他配置占用）')

        logger.info(f"Select process for [{myself}]: "
                    f"candidates={[(p.pid, fmt_start(p.create_time())) for p in candidates]}, "
                    f"free={free_pids}, occupied={occupied}")

        # 多个空闲且前述归属判定均未命中（未预登记、无法按实例号解析、无可用残留）。
        # API/agent 驱动：不弹人工选择窗（见 _select_emulator_pid 文档）。
        # 任务线程（/task/start 提交的任务）：先置停止令牌再抛——ScriptStop 会被
        # manager._task_wrapper 消费，kind 经本轮令牌恢复到终态（STALL/QUEST_STUCK
        # 同款）；API 调用线程（空闲配置直接调 cheat）：不动令牌，只带候选抛出，
        # 由 api/cheat 映射为带候选清单的错误——预登记后原地重试即可，不必停任务
        api_thread = in_api_thread()
        if api_thread or getattr(ctx, 'task_source', None) == 'api':
            reason = _ambiguous_reason(entries)
            try:
                ctx.last_attach_ambiguous = {'candidates': [dict(e) for e in entries],
                                             'reason': reason}
            except Exception:
                pass
            logger.warning(f"[{myself}] API 驱动的流程遇到进程歧义，不弹窗触发即停: "
                           f"free={free_pids}")
            if not api_thread:
                schedule.stop(reason, kind=StopKind.CE_AMBIGUOUS)
            raise ScriptStop(reason, kind=StopKind.CE_AMBIGUOUS)

        if _process_select_dialog is None:
            # 独立进程（如 testGUI）未注册选择弹窗：明确报错而非 None 调用的 TypeError
            raise ScriptStop('需要选择模拟器进程，但当前环境未注册进程选择对话框'
                             '（请勾选"跳过 CheatEngine 直连"或在主程序中使用）')

        # 人工选择窗：登记在册（status 可见），等待可中断
        pending = _PendingSelect(myself, entries, free_pids)
        with _pending_lock:
            _pending_selects[myself] = pending

        def ask():
            return _process_select_dialog(entries, config_name=myself,
                                          on_created=pending.on_created)

        def watch():
            """弹窗等待期间的检查（ui_call 每 0.2s 在本线程调用一次）"""
            claimed = getattr(ctx, 'ce_pid', None)
            if claimed in free_pids:
                pending.close()         # 弹窗期间到达的预登记 = 对弹窗的代答
                return
            schedule.checkStop()        # 主动结束：中断弹窗等待（关窗见 except）

        try:
            # 弹窗提醒：仅在需要用户选择时提示一次
            from scripts.notify import tray_notify as _ntray
            _ntray('请选择模拟器进程',
                   f'[{myself}] 请在弹窗中选择要附加的进程',
                   'info', 5000)
            pid = ui_call(ask, interrupt=watch)
        except BaseException:
            pending.close()     # 主动结束/异常：必须关窗，否则模态框留在主线程阻塞界面
            raise
        finally:
            with _pending_lock:
                if _pending_selects.get(myself) is pending:
                    del _pending_selects[myself]
        claimed = getattr(ctx, 'ce_pid', None)
        if claimed in free_pids:
            logger.info(f"[{myself}] 弹窗期间命中预登记 pid {claimed}，采用")
            return _claim(claimed, 'pre_registered')
        if pid is None:
            raise ScriptStop('Process selection cancelled')
        return _claim(pid, 'dialog')
    finally:
        _attach_lock.release()


def get_or_create_cheat_engine() -> "CheatEngine":
    """获取当前配置统一的 CheatEngine（按上下文缓存）。

    未实例化或 pymem 失效时：先搜索/（必要时弹窗）选择模拟器进程，
    再以 pid 初始化。进程枚举超时/附加失败直接抛 ScriptStop（携带可读原因），
    不缓存无效实例——否则每次 Battle 构造都重走一遍完整的等待循环。"""
    from scripts.task.context import resolve_ui_ctx
    ctx = resolve_ui_ctx()
    ce = getattr(ctx, 'cheat_engine', None)
    if ce is not None and ce.is_pymem_valid():
        return ce
    pid = _select_emulator_pid(ctx)
    if pid is None:
        raise ScriptStop(
            f'未找到模拟器进程 "{ctx.cfg.vmProcessName.value}"'
            f'（请核对连接设置中的"模拟器进程名"与任务管理器里的实际进程名是否一致）')
    ce = CheatEngine(pid=pid, cfg=ctx.cfg)
    if not ce.is_pymem_valid():
        raise ScriptStop(f'附加模拟器进程 {pid} 失败（权限不足或进程已退出）')
    ce._ctx = ctx
    ctx.cheat_engine = ce
    return ce
