# coding: utf-8
"""统一任务服务：所有任务（脚本/界面函数）的唯一编排入口。

UI 只 submit 一个 TaskRequest；确认对话框等 UI 交互经 register_ui 注入的
回调完成（scripts 层不依赖 view）；任务条等 UI 呈现订阅 submitted/finished
信号。

线程模型：submit 在主线程完成幂等检查/确认/建条，随后 ctx.spawn 出唯一
的任务线程执行 _run_task（设备初始化 → 守护线程 → TaskManager.execute /
func 直调），战斗全程内联于该线程；guardian/skip_monitor 为并行辅助线程。
"""
import threading
import uuid
import time
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Callable, Optional

from PySide6.QtCore import QCoreApplication, QObject, Signal

from common.config import cfgGUI
from common.const import TaskType
from common.logger import get_logger
from scripts.task.cancellation import StopKind   # 终态 kind 恢复（脚本任务 ScriptStop 被 manager 消费，经本轮令牌读取）
from scripts.task.schedule import ScriptStop

logger = get_logger('TaskService')


@dataclass
class TaskRequest:
    """一次任务提交的全部参数。

    task: 脚本任务类型串（TaskType 值），与 func 二选一
    func: 界面函数任务（cheat/alter/eisyou 等），在任务线程内直调
    display_name: 任务条与通知显示名；空串回退 'Working'
    config_name: 配置方案名；None 取当前 tab 选中的配置
    end_signal: func 任务结束结果的回流信号（如 signal.cheat_end）；
        脚本任务的结果走 finished/toast，无需设置
    auto_start: 透传 init——False 时不自动拉起模拟器（被动检查）
    show_bar: 是否创建任务条（eisyou 等自带 UI 的任务可关）
    skip_confirm: 跳过主线程业务确认弹窗（API 路径专用，契约 §3.16：API
        不弹模态确认，资源消耗等策略判断由调用方/插件侧负责；main/free/first
        每次提交经 config_override 预置 skip_plot=true（随任务收尾恢复，不残留）；
        UI main 弹窗"否"仅本回合 False，API 显式覆盖后应用者胜）
    quest_pos: API 覆盖初始关卡位（None=0）
    config_override: 临时配置覆盖 {ConfigItem 属性名: 值}（api 层从蛇形名换好；
        None=不覆盖）。仅本轮任务生效：_run_task 换新令牌后应用（内存覆盖
        save=False 不落盘）、收尾 finished.emit 前恢复原值，磁盘重读/崩溃
        恢复路径经 ctx 重放保持全程一致。
    source: 任务发起方——'api'（外部 agent 提交：无人在场，流程中不得依赖人工
        交互，如多开进程歧义不弹选择窗而是触发即停）| 'ui'（界面按钮）。
        _run_task 起始写入 ctx.task_source，scripts 层据此分流。
    """
    task: Optional[str] = None
    func: Optional[Callable] = None
    display_name: str = ''
    config_name: Optional[str] = None
    parent: object = None
    end_signal: object = None
    silent: bool = False            # 静默收尾：无 toast/无错误灯（eisyou 等自带通知链的任务）
    auto_start: bool = True
    show_bar: bool = True
    skip_confirm: bool = False      # API 路径不弹业务确认框（契约 §3.16）
    quest_pos: Optional[int] = None # API 覆盖初始关卡位（None=0）
    config_override: Optional[dict] = None  # 临时配置覆盖（{ConfigItem 属性名: 值}，None=不覆盖）
    source: str = 'ui'              # 任务发起方（'api' | 'ui'）：scripts 层区分无人在场的流程

    def __post_init__(self):
        if self.task is None and self.func is None:
            raise ValueError('TaskRequest 需要 task 或 func 之一')


@dataclass
class TaskRun:
    thread: threading.Thread
    task: str | None
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    started: float = field(default_factory=time.time)
    done: Future = field(default_factory=Future)
    force_stop: bool = False
    finished: float = 0
    code: int = 3
    stop: dict = field(default_factory=dict)
    candidates: list = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    terminal: dict | None = None
    result_lock: threading.Lock = field(default_factory=threading.Lock)


class TaskService(QObject):
    """任务编排单例：submit → 任务线程 → finished。UI 呈现经信号订阅。"""

    submitted = Signal(str, str, object, bool)   # (配置名, 显示名, parent, 是否建条)
    finished = Signal(str, str, int)       # (config_name, msg, code)  code: 1 完成/2 终止/3 失败

    def __init__(self):
        super().__init__()
        self._lifecycle = threading.Lock()
        self._ui_confirm: Optional[Callable[[str, str], bool]] = None
        self._ui_warn: Optional[Callable[[str], None]] = None
        self._parent_resolver: Optional[Callable[[], object]] = None

    def register_ui(self, confirm, warn) -> None:
        """注入 UI 回调（app 启动时调用一次）。

        confirm(title, content) -> bool：同步确认对话框（主线程阻塞）
        warn(msg)：非阻塞警告条
        """
        self._ui_confirm = confirm
        self._ui_warn = warn

    # ---- 查询 ----

    def is_running(self, config_name: str) -> bool:
        from scripts.task.context import get_context
        ctx = get_context(config_name)
        return ctx is not None and ctx.is_running

    # ---- 编排 ----

    def submit(self, request: TaskRequest) -> bool:
        """提交任务（必须在主线程调用：确认对话框与建条均为同步 UI 操作）。

        返回 True=已受理；False=被幂等检查/确认取消。"""
        from scripts.task.context import get_context, get_or_create_context

        config = request.config_name or cfgGUI.currentCfg.value
        request.config_name = config

        # 幂等：该配置已有任务线程在跑（含"正在停止"窗口）则拒绝
        ctx = get_context(config)
        if ctx is not None and ctx.is_running:
            logger.warning(f'配置 "{config}" 任务仍在运行，忽略重复提交')
            if self._ui_warn:
                self._ui_warn(QCoreApplication.translate(
                    'TaskService', '配置 "{0}" 正在运行或停止中，请稍候').format(config))
            return False

        ctx = get_or_create_context(config)

        display = request.display_name or 'Working'

        # 业务确认（主线程同步弹窗；UI 未注册回调时跳过并记日志）。
        # skip_confirm=True（API 路径，契约 §3.16）：彩苹果确认整个
        # 跳过（外化为确认门）。
        if not request.skip_confirm and ctx.cfg.APPLEKIND == 4:
            if not self._ask(
                    QCoreApplication.translate('TaskService', "警告"),
                    QCoreApplication.translate('TaskService', "确认使用肾结石补充体力？？？")):
                logger.info(f'配置 "{config}" 取消任务（肾结石确认未通过）')
                return False

        # 跳剧情按任务逐次预置（per-run override：经 _run_task 的 apply/restore
        # 配对生效并随任务恢复原值，绝不直接写 ctx.cfg）。
        # 消费方 main/free/first 缺省 True（首通/自由本默认跳剧情，main 同）；
        # UI main 弹窗"否"→仅本回合 False；API 显式 config_override.skip_plot
        # 后应用者胜（想看剧情是显式意图）。
        preset = {}
        if request.task in (TaskType.MAIN.value, TaskType.FREE.value, TaskType.FIRST.value):
            preset['skip_plot'] = True
            if not request.skip_confirm and request.task == TaskType.MAIN.value:
                if not self._ask(
                        QCoreApplication.translate('TaskService', "提示"),
                        QCoreApplication.translate('TaskService', "是否跳过剧情？")):
                    preset['skip_plot'] = False
        if preset:
            request.config_override = {**preset, **(request.config_override or {})}

        if not self._lifecycle.acquire(blocking=False):
            return False
        try:
            if ctx.is_running:
                return False

            def execute():
                try:
                    self._run_task(request, ctx)
                finally:
                    run.done.set_result(None)

            th = ctx.spawn(execute, name=f'{config}:{request.task or display}')
            ctx.run = run = TaskRun(th, request.task)
            if request.source != 'api':
                ctx.last_api_task = None
            ctx.set_thread(th)
            self.submitted.emit(config, display, request.parent, request.show_bar)
            try:
                th.start()
            except RuntimeError:
                run.stop = {'reason': '任务线程启动失败'}
                run.finished = time.time()
                run.done.set_result(None)
                self.finished.emit(config, run.stop['reason'], 3)
                raise
            return True
        finally:
            self._lifecycle.release()

    def stop(self, config_name: str, reason: str = 'End voluntarily', kind=None) -> None:
        """停止指定配置的任务（任务条结束按钮/强制结束调用）。

        UI 冻结由 TaskbarManager.stop 负责；此处只做令牌/调度置位。"""
        from scripts.task.cancellation import StopKind
        from scripts.task.context import get_context
        ctx = get_context(config_name)
        if ctx is not None:
            ctx.stop(reason, StopKind.GENERIC if kind is None else kind)

    def force_stop_all(self) -> dict:
        """与提交互斥。只有任务线程负责发射 finished，超时不能伪造终态。"""
        from scripts.task.context import force_stop_all
        with self._lifecycle:
            return force_stop_all()

    # ---- 内部 ----

    def _ask(self, title: str, content: str) -> bool:
        """业务确认；UI 未注册回调时记日志并默认放行"""
        if self._ui_confirm is None:
            logger.warning('ui_confirm 未注册，跳过确认对话框')
            return True
        return bool(self._ui_confirm(title, content))

    def _run_task(self, request: TaskRequest, ctx) -> None:
        """任务线程主体：设备初始化 → 截图校验 → 守护线程 → 任务执行 → 结果归一。

        msg/code 供 finished 信号与托盘；result 为 end_signal 回流载荷——
        异常/无有效返回时兜底 (False, display)，与旧 f() 的 _results 兜底语义一致
        （cheat/alter 的 _finish 按 res[0] 真值区分成败，不得回流异常串）。
        silent=request.silent 时无 toast/无错误灯（eisyou 等自带通知链的任务）。"""
        from scripts.battle.runtime import (
            _drain_aux_threads, guardian, init, skip_monitor)
        from scripts.detect.detector import XDetect as Detect
        from scripts.notify import tray_notify as notify_tray
        from scripts.task.manager import task_manager

        config = request.config_name
        display = request.display_name or 'Working'
        started = time.time()
        msg = ('Done', 1)             # 状态消息（finished/托盘）
        result = (False, display)     # end_signal 回流载荷（异常/无有效返回时兜底）
        silent = request.silent
        stop_record = None            # 终态停止记录（ScriptStop 携带 kind；其余路径 kind=None）
        round_token = None            # 本轮停止令牌引用（收尾恢复停止种类——ctx.token 已被内层 finally 换新）
        logger.info(f'===== 任务开始: {display} =====')
        try:
            _drain_aux_threads(ctx)   # 取消旧令牌并排空上一轮辅助线程
            ctx.token = ctx.schedule.new_token()   # 开启新一轮停止令牌（init/func 都需要新鲜令牌）
            round_token = ctx.token
            if getattr(getattr(ctx, 'run', None), 'force_stop', False):
                raise ScriptStop('Force stop', StopKind.FORCE_STOP)
            ctx.task_source = request.source       # 发起方（'api'：流程中不得依赖人工交互）
            ctx.last_attach_ambiguous = None       # 本轮进程歧义记录（触发时写入，终态读取）
            # 临时配置覆盖：换新令牌后、init/func 之前应用——内存生效不落盘，
            # 全程一致性（init 的 reload 与崩溃恢复补打）由 ctx 的重放机制保证
            if request.config_override:
                ctx.apply_config_override(request.config_override)
            if request.task is not None:
                try:
                    task_type = TaskType(request.task)
                    if not init(auto_start=request.auto_start, task_type=task_type.value):
                        msg = ('初始化失败', 3)
                        return
                    Detect().snapshotTest()
                    if not Detect.cache.save(appendTime=False, refresh=False):
                        notify_tray(
                            f'{task_type.value}' + QCoreApplication.translate('TaskService', "失败"),
                            QCoreApplication.translate('TaskService', "获取截图失败"), "warning", 3000)
                        logger.error('Screenshot failure.')
                        msg = (False, 'start_task')   # 兜底：静默收尾（旧语义）
                        return
                    t = ctx.spawn(guardian, name=f'{ctx.name}:Guardian')
                    ctx.guardian_thread = t
                    t.start()
                    if task_type in (TaskType.MAIN, TaskType.FIRST):
                        s = ctx.spawn(skip_monitor, name=f'{ctx.name}:skip_monitor')
                        ctx.skip_thread = s
                        s.start()
                    # 临时覆盖已应用到本轮配置
                    count = ctx.cfg.battleCount.value
                    success, smsg = task_manager.start_task(
                        task_type, count=count, questPos=request.quest_pos or 0)
                    code = 1 if success is True else (2 if success is None else 3)
                    msg = (smsg, code)
                    result = msg
                except ValueError:
                    msg = (f'未知任务: {request.task}', 3)
                    result = msg
                finally:
                    ctx.token.cancel('任务结束')   # 回收守护/监控线程（已停止则首个 cancel 生效）
                    # 换新令牌：任务结束后 ctx 不得残留已取消令牌——API 层（截图/
                    # 设备/动作）经 checkpoint（schedule.sleep/checkStop）会在同一
                    # 上下文上抛 ScriptStop（真机回归：任务结束→该配置 API 全挂）
                    ctx.token = ctx.schedule.new_token()
            else:
                raw = request.func()
                if raw is None:
                    msg = (False, display)
                    result = msg
                    silent = True
                elif isinstance(raw, tuple) and len(raw) == 2 and isinstance(raw[1], int):
                    result = raw
                    msg = raw
                else:
                    result = raw
                    msg = (raw, 1)
                    silent = True
        except ScriptStop as e:
            logger.critical(e)
            msg = (str(e), 2)
            result = (False, display)
            # 停止终态记录（设计 §4 监督模型：触发即停 + 同步终态返回）——
            # kind 随异常透传（如 FUSED/STALL），经 ctx 属性供 API wait 终态与
            # events.task.finished 富化读取；reason 为停止原因原文
            stop_record = {'kind': e.kind.name, 'reason': e.reason}
        except BaseException as e:
            logger.exception(e)
            msg = (repr(e), 3)
            result = (False, display)
        finally:
            code = msg[1] if isinstance(msg[1], int) else (1 if msg[0] else 3)
            status = {1: '完成', 2: '终止', 3: '失败'}.get(code, '结束')
            elapsed = time.time() - started - ctx.schedule.paused_seconds()
            h, rem = divmod(int(elapsed), 3600)
            m, s = divmod(rem, 60)
            logger.info(f'===== 任务结束: {display} | {status}: {msg[0]} | 耗时 {h}:{m:02d}:{s:02d} =====')
            # 终态记录（设计 §4 监督模型：触发即停 + 同步终态返回）。必须先于
            # finished.emit 写入——wait 等待方在事件置位后立即读取该属性。
            # 优先直接到达本层的 ScriptStop（func 任务直抛/启动检查点）；
            # 脚本任务的 ScriptStop 被 manager._task_wrapper 消费为
            # TaskResult(None, '任务已停止')，kind/reason 经本轮停止令牌恢复
            # （cancel 首次生效语义——FUSED/STALL/USER_STOP 等停止站点均先经
            # schedule.stop 置位令牌；GENERIC（含未取消）→ kind=None）
            if stop_record is not None:
                ctx.last_stop = stop_record
            elif (code == 2 and round_token is not None
                  and round_token.kind not in (StopKind.GENERIC,)):
                ctx.last_stop = {'kind': round_token.kind.name,
                                 'reason': round_token.reason or str(msg[0])}
            else:
                ctx.last_stop = {'kind': None, 'reason': str(msg[0])}
            if code == 3 and not silent:
                from common.signal import signal
                signal.task_error_for.emit(config, msg[0])
            if request.end_signal is not None:
                request.end_signal.emit(result)
            elif not silent:
                self._toast(config, display, (str(msg[0]), code))
            # 恢复原值必须先于 finished.emit——wait 等待方在事件置位后立即读取，
            # 随后的 plan_get 应见原值；恢复异常不得吞掉 emit（wait 方会永久悬挂）
            if request.config_override:
                try:
                    ctx.restore_config_override()
                except Exception as e:
                    logger.exception(f'临时配置覆盖恢复失败（继续收尾）: {e!r}')
            run = getattr(ctx, 'run', None)
            if run is not None:
                run.code = code
                run.stop = ctx.last_stop.copy()
                run.finished = time.time()
                run.candidates = (getattr(ctx, 'last_attach_ambiguous', None) or {}).get('candidates', [])
            self.finished.emit(config, str(msg[0]), code)
    def _toast(self, config_name: str, display: str, msg) -> None:
        """脚本任务完成/终止/失败的托盘通知（cheat/alter 走各自的 end_signal）"""
        from common.signal import signal
        title = f'[{config_name}] {display}'
        if msg[1] == 1:
            signal.tray_notify.emit(title, QCoreApplication.translate('TaskService', "执行完成") + f" {msg[0]}", "info", 5000)
        elif msg[1] == 2:
            signal.tray_notify.emit(title, QCoreApplication.translate('TaskService', "执行终止") + f" {msg[0]}", "warning", 5000)
        elif msg[1] == 3:
            signal.tray_notify.emit(title, QCoreApplication.translate('TaskService', "执行失败") + f" {msg[0]}", "error", 5000)


task_service = TaskService()
