# coding: utf-8
"""任务上下文模块：多开支持的核心。

每个配置对应一个 TaskContext，持有独立的配置快照(cfg)、调度器(schedule)、
熔断器(fuse)、停止令牌(token)、设备(device)与任务管理器(task_manager)。

工作线程通过 run_in_ctx/bind_thread 绑定上下文，cfg/schedule/fuse 等代理对象
据此把调用转发到当前线程所属上下文；未绑定线程（主线程/UI）由各代理回退到
各自的全局实例，保持单任务时代的行为。

本模块顶层仅依赖标准库、common.logger 与 fgoSchedule；设备/检测/熔断等
组件一律延迟导入，避免循环导入。
"""
import functools
import threading
from typing import Dict, List, Optional

from common.hooks import set_context_lookup, set_context_provider
from common.logger import add_context_handler, remove_context_handler
from scripts.task.cancellation import StopKind, StopToken
from scripts.task.schedule import Schedule

_lock = threading.RLock()
_local = threading.local()
_contexts: Dict[str, 'TaskContext'] = {}


def bind_thread(ctx: 'TaskContext'):
    """把当前线程绑定到指定上下文"""
    _local.ctx = ctx


def unbind_thread():
    try:
        del _local.ctx
    except AttributeError:
        pass


def bound_ctx() -> Optional['TaskContext']:
    """当前线程绑定的上下文；主线程/UI 线程返回 None"""
    return getattr(_local, 'ctx', None)


_api_local = threading.local()


def mark_api_thread(on: bool = True):
    """置位/复位当前线程的「API 调用线程」标记（api.ctxbind.bind 进入/退出时调用）。

    与线程绑定分开记：bind 也被非 HTTP 的调用方复用，且标记要在嵌套绑定时
    由调用方保存恢复。scripts 层据此判断当前流程是否由外部 agent 驱动
    （如多开进程歧义时不弹人工选择窗——agent 看不见也点不到）。"""
    _api_local.on = bool(on)


def in_api_thread() -> bool:
    """当前线程是否为 API 调用线程（经 api.ctxbind.bind 进入）"""
    return getattr(_api_local, 'on', False)


# 兼容别名：代理对象按当前线程解析上下文
current_ctx = bound_ctx


def get_context(name: str) -> Optional['TaskContext']:
    with _lock:
        return _contexts.get(name)


def get_or_create_context(name: str) -> 'TaskContext':
    """获取指定配置的上下文，不存在则创建（含独立配置快照与日志）"""
    with _lock:
        ctx = _contexts.get(name)
        if ctx is None:
            ctx = TaskContext(name)
            _contexts[name] = ctx
        return ctx


def unregister_context(name: str):
    with _lock:
        _contexts.pop(name, None)


def all_contexts() -> List['TaskContext']:
    with _lock:
        return list(_contexts.values())


def run_in_ctx(ctx: 'TaskContext', fn):
    """线程包装器：执行期间把线程绑定到 ctx"""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        bind_thread(ctx)
        try:
            return fn(*args, **kwargs)
        finally:
            unbind_thread()
    return wrapper


def resolve_ui_ctx() -> 'TaskContext':
    """解析"UI 当前配置"对应的上下文：优先当前线程绑定，否则按当前 tab 配置名取/建。"""
    ctx = bound_ctx()
    if ctx is not None:
        return ctx
    from common.config import cfgGUI
    return get_or_create_context(cfgGUI.currentCfg.value)


def current_device():
    """当前线程上下文的设备实例；未绑定线程回退当前 tab 配置的上下文"""
    ctx = bound_ctx()
    if ctx is None:
        from common.config import cfgGUI
        ctx = get_context(cfgGUI.currentCfg.value)
    return ctx.device if ctx is not None else None


def occupied_pids() -> Dict[int, str]:
    """正在运行任务的上下文所占用的模拟器进程 {pid: 配置名}。

    任务未运行的配置不视为占用：其附加过的模拟器进程可直接被
    其他配置新启动的任务附加（ce_pid 残留不拦截）。"""
    import psutil
    result: Dict[int, str] = {}
    for ctx in all_contexts():
        if not ctx.is_running:
            continue
        # 优先读取附加阶段提前登记的 pid（并发启动时 device 可能尚未挂到 ctx）
        pid = getattr(ctx, 'ce_pid', None)
        if pid is None:
            dev = ctx.device
            # 读 _ce 原始属性而非 ce property：本函数在 _attach_lock 持锁期间被
            # 调用，property 的惰性附加会同线程重入等待这把锁
            ce = getattr(dev, '_ce', None) if dev is not None else None
            pid = getattr(ce, 'pm', None) and getattr(ce.pm, 'process_id', None)
        if pid is None:
            continue
        try:
            psutil.Process(pid)
            result[pid] = ctx.name
        except Exception:
            continue
    return result


def recently_used_pids() -> Dict[int, str]:
    """所有上下文（含空闲）最近附加过且进程仍存活的 {pid: 配置名}。

    用于弹窗的信息性"上次使用"标记：空闲配置不占用，但用户可借此
    判断进程归属。"""
    import psutil
    result: Dict[int, str] = {}
    for ctx in all_contexts():
        pid = getattr(ctx, 'ce_pid', None)
        if pid is None:
            dev = ctx.device
            # 同 occupied_pids：读 _ce 原始属性，不触发惰性附加
            ce = getattr(dev, '_ce', None) if dev is not None else None
            pm = getattr(ce, 'pm', None)
            pid = getattr(pm, 'process_id', None) if pm is not None else None
        if pid is None:
            continue
        try:
            psutil.Process(pid)
            result[pid] = ctx.name
        except Exception:
            continue
    return result


def shutdown_all(wait: bool = True, timeout: float = 30):
    """停止并清理所有上下文（应用退出时调用）"""
    for ctx in all_contexts():
        try:
            ctx.reset_device(wait=wait, timeout=timeout)
        except Exception:
            pass
    for ctx in all_contexts():
        try:
            ctx.dispose()
        except Exception:
            pass


def reset_runtime_state():
    """重置已初始化的类级运行时状态（出错后可重新初始化）：
    设备连接池、MuMu IPC 连接池与线程池、检测缓存、全局调度器等"""
    try:
        from scripts.device.base import DeviceBase
        with DeviceBase._pool_lock:
            DeviceBase.connections.clear()
    except Exception:
        pass
    try:
        from scripts.device.nemu import NemuClient
        NemuClient.connections.clear()
        if NemuClient._executor is not None:
            try:
                NemuClient._executor.shutdown(wait=False)
            except Exception:
                pass
            NemuClient._executor = None
    except Exception:
        pass
    try:
        from scripts.device.ld_opengl import LDOpenGLImpl
        LDOpenGLImpl.connections.clear()
    except Exception:
        pass
    for ctx in all_contexts():
        try:
            ctx.fuse.reset()
        except Exception:
            pass
    try:
        from scripts.detect.detector import XDetect
        XDetect._last = None
    except Exception:
        pass
    try:
        from scripts.task.schedule import _ui_schedule
        _ui_schedule.reset()
    except Exception:
        pass
    try:
        from scripts.battle.fuse import _ui_fuse
        _ui_fuse.reset()
    except Exception:
        pass


def runtime_state_dirty() -> bool:
    """是否存在已初始化的运行时状态（设备连接、IPC 池等），用于判断"仅重置"是否有意义"""
    try:
        for ctx in all_contexts():
            if ctx.device is not None or ctx._pending_cleanup:
                return True
    except Exception:
        pass
    try:
        from scripts.device.base import DeviceBase
        if DeviceBase.connections:
            return True
    except Exception:
        pass
    try:
        from scripts.device.nemu import NemuClient
        if NemuClient.connections or NemuClient._executor is not None:
            return True
    except Exception:
        pass
    return False


def force_stop_all(timeout: float = 15) -> dict:
    """先广播停止。仍有在用连接时保留共享池，允许稍后再次重置。"""
    contexts = all_contexts()
    running = [c for c in contexts if c.is_running]
    for ctx in running:
        if ctx.run is not None:
            ctx.run.force_stop = True  # 排空上一轮辅助线程期间可能尚未创建新令牌
        ctx.schedule.stop('Force stop', kind=StopKind.FORCE_STOP)
    for ctx in running:
        ctx._thread.join(timeout=timeout)
    pending = [c.name for c in running if c.is_running]
    reset, failed = [], []
    for ctx in contexts:
        if ctx.name in pending:
            continue
        try:
            ok = ctx.reset_device(wait=False, timeout=0)
            (failed if ok is False else reset).append(ctx.name)
        except Exception:
            failed.append(ctx.name)
    if not pending and not failed:
        reset_runtime_state()
    return {'success': not pending and not failed, 'still_running': pending,
            'stopped': [c.name for c in running if c.name not in pending],
            'reset': reset, 'reset_failed': failed}


class TaskContext:
    """单配置任务上下文：捆绑该配置运行所需的全部可变状态"""

    def __init__(self, name: str):
        self.name = name
        from common.config import build_config
        import os
        from common.config import config_dir
        self.cfg = build_config(name)
        # 配置快照落盘时间：reload_config 据此去重（TaskService 每轮启动的重载对
        # 新建上下文是重复读盘——磁盘未变即跳过；外部编辑 config.json 后 mtime
        # 变化，重载照常生效）
        try:
            self._cfg_mtime = os.path.getmtime(os.path.join(config_dir, name, 'config.json'))
        except OSError:
            self._cfg_mtime = None
        self.schedule = Schedule()
        self.token = StopToken()
        self.schedule.bind_token(lambda: self.token)
        from scripts.battle.fuse import Fuse
        # 熔断阈值按方案可调（cfg.fuseFrames，契约附录 C；缺省 300 与 Fuse 签名默认一致）
        self.fuse = Fuse(fv=self.cfg.fuseFrames.value)
        from scripts.task.manager import TaskManager
        self.task_manager = TaskManager(self)
        self.device = None
        self._connecting_backend = None
        self._cleanup_lock = threading.Lock()
        self._pending_cleanup = []
        self.restart_thread = None
        self.ce_pid = None  # CheatEngine 附加的模拟器进程 pid（提前登记用）
        self.ce_pid_by = None  # ce_pid 来源（'pre_registered'/'auto'/'dialog'/'attach'；status device.process.resolved_by 读端）
        self.cheat_engine = None  # 本配置统一的 CheatEngine（cheat 界面与设备层共享）
        self.mutex = threading.Lock()  # 本配置的串行化锁（serialize 装饰器用，跨配置并行）
        self.last_stop = None  # 最近一轮任务终态 {'kind','reason'}（service._run_task 收尾写入；API wait/事件富化读取）
        self.task_source = None  # 当前/最近任务的发起方：'api'（外部 agent，无人在场）| 'ui'（界面按钮）| None（未运行过）
        self.last_attach_ambiguous = None  # CE_AMBIGUOUS 触发时的候选清单 {'candidates','reason'}（选择流程写；终态/事件读取）
        self.last_stuck = None  # 最近一次卡关存档摘要 {'reason','turn','stage','shots'}（QUEST_STUCK 触发点写入；api quest.stuck 事件读取）
        self.api_paused_at = None  # API task/pause 介入暂停时刻（None=非 API 暂停，api.server 空闲自动恢复凭据）
        self._active_override = None        # 本轮任务的临时配置覆盖 {ConfigItem 属性名: 值}（None=无）
        self._override_backup = None        # 覆盖应用前的旧值备份（restore 用）
        self._override_fuse_backup = None   # 覆盖应用前的 fuse.max（fuseFrames 覆盖时恢复用）
        self._finalizing = False  # 任务收尾中（执行收尾计划前置位）：全局计划延迟判定时排除自己
        self.guardian_thread = None
        self.skip_thread = None
        self._thread = None
        self.run = None
        self.last_api_task = None
        self._log_handler = None
        self._attach_log_handler()

    # ---------- 基础 ----------
    @property
    def is_running(self) -> bool:
        t = self._thread
        return t is not None and t.is_alive()

    def spawn(self, fn, name: str = None, daemon: bool = True) -> threading.Thread:
        """创建绑定本上下文的工作线程（不启动）"""
        return threading.Thread(
            target=run_in_ctx(self, fn),
            daemon=daemon,
            name=name or getattr(fn, '__name__', 'ctxWorker')
        )

    def set_thread(self, thread: threading.Thread):
        """登记本上下文的主任务线程（reset_device/停止任务依赖它等待退出）"""
        self._thread = thread

    def reload_config(self):
        """从磁盘重载本配置的配置快照（mtime 无变化时跳过，避免启动链重复读盘）

        识别声明热重载也挂在此处（每轮任务启动必经）：detect.json/覆盖文件
        mtime 变化即重读重挂，失败保旧表不中断任务（scripts/detect/defs.py）。
        就地刷新（复用 Config.load），不替换实例：已注入给设备/流程类的
        cfg 引用在重载后依然有效，重载后的值对其可见。
        磁盘重读不得冲掉本轮任务的临时覆盖（R1）：Config.load 就地刷新同一批
        ConfigItem 实例（对象不变、值变化），load 完成后重放激活覆盖恢复覆盖
        值；未覆盖字段照常取磁盘新值。fuse.max 不经 load 刷新，覆盖含
        fuseFrames 时一并同步。"""
        from scripts.detect.defs import reload_if_changed
        reload_if_changed()
        import os
        from common.config import config_dir
        path = os.path.join(config_dir, self.name, 'config.json')
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = None
        if mtime is not None and mtime == self._cfg_mtime:
            return
        self.cfg.load(path)
        self._cfg_mtime = mtime
        if self._active_override:
            self.replay_config_override(self.cfg)
            if 'fuseFrames' in self._active_override:
                self.fuse.max = self._active_override['fuseFrames']

    # ---------- 临时配置覆盖（契约 config_override：仅本轮任务生效） ----------

    def apply_config_override(self, overrides: dict):
        """应用本轮任务的临时配置覆盖（{ConfigItem 属性名: 值}，api 层换好名）。

        内存生效（save=False：不落盘、不通知 UI），任务结束由 restore 恢复。
        备份先于写入就位——中途异常也会被 finally 的 restore 完整恢复；
        fuse 阈值在 ctx 创建时定格（reload 不刷新），覆盖含 fuseFrames 时
        同步 fuse.max。"""
        if not overrides:
            return
        self.release_if_changed(overrides)
        self._override_backup = {attr: getattr(self.cfg, attr).value for attr in overrides}
        self._override_fuse_backup = self.fuse.max if 'fuseFrames' in overrides else None
        self._active_override = dict(overrides)
        for attr, value in overrides.items():
            # 现取 ConfigItem 而非缓存引用：覆盖期间的 reload 会刷新实例
            self.cfg.set(getattr(self.cfg, attr), value, save=False)
        if 'fuseFrames' in overrides:
            self.fuse.max = overrides['fuseFrames']

    def restore_config_override(self):
        """恢复覆盖前的原值（service._run_task 收尾调用；无激活覆盖时 no-op）。

        按备份逐项恢复（而非"再写一遍覆盖的逆操作"）：覆盖期间磁盘可能被
        外部编辑，恢复必须回到任务开始时的快照。"""
        overrides, backup, fuse_max = (self._active_override, self._override_backup,
                                       self._override_fuse_backup)
        if not overrides:
            return
        self.release_if_changed(backup)
        self._active_override = None
        self._override_backup = None
        self._override_fuse_backup = None
        for attr, value in backup.items():
            self.cfg.set(getattr(self.cfg, attr), value, save=False)
        if 'fuseFrames' in overrides and fuse_max is not None:
            self.fuse.max = fuse_max

    def replay_config_override(self, cfg):
        """把激活覆盖重放到任意 Config 实例（save=False，不落盘）。

        崩溃恢复补打遗留战斗用（R2）：build_config 新建的快照读磁盘值，
        不含本轮内存覆盖，重放后与主任务流程同参。"""
        if not self._active_override:
            return
        for attr, value in self._active_override.items():
            cfg.set(getattr(cfg, attr), value, save=False)

    def stop(self, msg: str = 'Stopped', kind=None):
        from scripts.task.cancellation import StopKind
        self.schedule.stop(msg, StopKind.GENERIC if kind is None else kind)

    # ---------- 设备 ----------
    def reset_device(self, wait: bool = True, timeout: float = 30):
        """停止本配置任务并销毁设备连接（含 pymem 句柄）；不影响其他配置"""
        if self.is_running:
            self.schedule.stop('Device reset', kind=StopKind.DEVICE_RESET)
            if wait:
                self._thread.join(timeout=timeout)
                if self._thread.is_alive():
                    print(f'[Context] config {self.name} task thread did not exit in {timeout}s')
                    return False
        return self.release_device()

    def release_if_changed(self, values):
        """启动或连接目标变化时，防止后续操作沿用上一实例的连接和进程。"""
        keys = ('device', 'instanceID', 'simulatorType', 'launchCmdline', 'packageName', 'vmProcessName')
        if any(k in values and values[k] != getattr(self.cfg, k).value for k in keys):
            self.release_device()

    def finish_connection(self, device):
        """将连接登记移交给已构造的设备，失败时由最后的使用方负责清理。"""
        from scripts.device.base import DeviceBase
        with self._cleanup_lock:
            with DeviceBase._pool_lock:
                backend, self._connecting_backend = self._connecting_backend, None
                if device is not None:
                    self.device = device
                    return
                if backend is None:
                    return
                self._queue_backend_reset(backend)
            self._run_pending_cleanup()

    def _queue_backend_reset(self, backend):
        """调用方持有连接池锁，实际 reset 在锁外执行。"""
        from scripts.device.base import DeviceBase
        for ctx in all_contexts():
            if getattr(ctx, '_connecting_backend', None) is backend or getattr(ctx.device, 'I', None) is backend:
                return
        for key, pooled in list(DeviceBase.connections.items()):
            if pooled is backend:
                del DeviceBase.connections[key]
        self._pending_cleanup.append(backend.reset)

    def release_device(self):
        with self._cleanup_lock:
            dev = self.device
            if dev is not None:
                from scripts.device.base import DeviceBase
                with DeviceBase._pool_lock:
                    self.device = None
                    self._queue_backend_reset(dev.I)

            self.restart_thread = None
            self.ce_pid = self.ce_pid_by = None
            # 只读已有句柄，不能触发 ce 属性的惰性附加。
            ce = getattr(dev, '_ce', None) or self.cheat_engine
            self.cheat_engine = None
            pm = getattr(ce, 'pm', None)
            if pm is not None:
                close = getattr(pm, 'close_process', None) or getattr(pm, 'close', None)
                if close:
                    self._pending_cleanup.insert(0, close)

            return self._run_pending_cleanup()

    def _run_pending_cleanup(self):
        # 失败资源只保留清理回调，不再放回连接池，也不重复关闭成功的句柄。
        failed = []
        for cleanup in self._pending_cleanup:
            try:
                cleanup()
            except Exception:
                failed.append(cleanup)
        self._pending_cleanup = failed
        return not failed

    # ---------- 执行状态 ----------
    def reset_execution_state(self):
        """任务收尾：复位熔断计数与调度状态"""
        self.fuse.reset()
        self.schedule.reset()

    # ---------- 日志 ----------
    def _attach_log_handler(self):
        self._log_handler = add_context_handler(self.name)

    # ---------- 生命周期 ----------
    def dispose(self):
        """彻底销毁上下文（停止任务、释放设备、注销、移除日志）"""
        self.reset_device()
        unregister_context(self.name)
        if self._log_handler is not None:
            remove_context_handler(self._log_handler)
            self._log_handler = None


# 注册到 common.hooks：config 线程代理/日志过滤器按线程解析上下文、
# 删除/重命名配置按名清理上下文（common 层不反向依赖本模块）
set_context_provider(current_ctx)
set_context_lookup(get_context)
