# coding:utf-8
"""Task Management Module for MoonCancer - Centralized task execution and plan management."""

import threading
import time
from common.const import TaskType, PlanType
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, Tuple
from datetime import datetime
from PySide6.QtCore import QObject

from scripts.task.schedule import schedule, ScriptStop
from common.logger import get_logger
from common.signal import signal
from scripts.notify import set_content as notify_set_content

logger = get_logger('TaskManager')

# ==================== 全局计划（关机/休眠/挂机，跨任务共享） ====================
_plan_lock = threading.Lock()
_plan_type: PlanType = PlanType.NONE


def set_plan_global(plan_type: PlanType) -> None:
    global _plan_type
    with _plan_lock:
        _plan_type = plan_type
    logger.info(f"Plan set: {plan_type.name}")


def get_plan_global() -> PlanType:
    with _plan_lock:
        return _plan_type



@dataclass
class TaskResult:
    success: bool
    task_type: TaskType
    message: str
    duration: float = 0.0
    data: Dict[str, Any] = field(default_factory=dict)


@dataclass
class TaskInfo:
    task_type: TaskType
    args: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)


class TaskManager(QObject):
    """Centralized task management with plan execution and idle mode.

    多开：每个任务上下文持有独立实例；计划（关机/休眠/挂机）为全局共享，
    关机/休眠延迟到最后一个任务结束后执行。"""

    IDLE_WAIT_SECONDS = 1 * 60
    IDLE_UPDATE_INTERVAL = 10
    IDLE_SLEEP_INTERVAL = 2
    # 关机/休眠前倒计时：Toast 展示与等待轮询共用；期间取消（Toast 关闭按钮清零
    # 计划 / 任务令牌取消）即中止执行
    SHUTDOWN_COUNTDOWN_SECONDS = 30

    def __init__(self, ctx=None):
        super().__init__()
        self._ctx = ctx
        self._lock = threading.Lock()
        self._current_task: Optional[TaskInfo] = None
        self._last_task: Optional[TaskInfo] = None

        self._idle_wait_start_time: Optional[float] = None

        self._battle_result: Optional[Dict[str, Any]] = None
        self._total_battles = 0
        self._total_drops = 0
        self._start_time: Optional[float] = None

    
    def _get_plan_names(self):
        return {
            PlanType.SHUTDOWN: self.tr("关机"),
            PlanType.SLEEP: self.tr("休眠"), 
            PlanType.HALT: self.tr("挂机"),
            PlanType.NONE: self.tr("无")
        }
    
    # ==================== Properties ====================
    
    @property
    def current_task(self) -> Optional[TaskInfo]:
        return self._current_task
    @property
    def plan_type(self) -> PlanType:
        return get_plan_global()
    @property
    def last_task(self) -> Optional[TaskInfo]:
        return self._last_task

    # ==================== Battle Result Management ====================

    def init_battle_tracking(self) -> None:
        with self._lock:
            self._battle_result = None
        self._total_battles = 0
        self._total_drops = 0
        self._start_time = time.time()

    def update_battle_result(self, result: Dict[str, Any]) -> None:
        """更新战斗结果（调用方传单场增量；累计快照供任务收尾日志）"""
        with self._lock:
            if 'battles' in result:
                self._total_battles += result['battles']
            if 'drop' in result:
                self._total_drops += result['drop']
            self._battle_result = {'battles': self._total_battles, 'drop': self._total_drops}
        logger.debug(f"Battle result updated: {result}, accumulated: battles={self._total_battles}, drops={self._total_drops}")
        # 事件流 task.progress（契约 §4，阶段 2）：增量 + 累计上报。惰性导入
        # 避免 manager←api 反向依赖；事件层异常不得影响任务主流程。
        try:
            from api.events import get_bus
            get_bus().emit_task_progress(
                self._ctx.name if self._ctx is not None else None,
                battles_delta=result.get('battles', 0), drop_delta=result.get('drop', 0),
                total_battles=self._total_battles, total_drops=self._total_drops)
        except Exception as e:
            logger.debug(f'task.progress 事件发射失败（忽略）: {e!r}')

    def get_accumulated_result(self) -> Dict[str, Any]:
        """获取累计战斗结果（用于挂机模式）"""
        elapsed = time.time() - self._start_time if self._start_time else 0
        if self._ctx is not None:
            elapsed -= self._ctx.schedule.paused_seconds()  # 扣除暂停时长
        current_task = self._current_task
        h, rem = divmod(int(elapsed), 3600)
        m, s = divmod(rem, 60)
        return {
            'task': current_task.task_type.value if current_task else '',
            # H:MM:SS（小时不封顶，跨天任务不混入英文 "1 day,"）
            'time': f'{h}:{m:02d}:{s:02d}',
            'battles': self._total_battles,
            'drop': self._total_drops,
        }

    def log_battle_result(self) -> None:
        with self._lock:
            if self._battle_result:
                logger.info(f"Result: {self._battle_result}")
            else:
                accumulated = self.get_accumulated_result()
                logger.info(f"Result: {accumulated}")

    # ==================== Plan Management ====================
    
    def set_plan(self, plan_type: PlanType) -> None:
        set_plan_global(plan_type)

    def get_plan(self) -> PlanType:
        return get_plan_global()

    def _execute_plan(self, plan_type: PlanType, task_info: TaskInfo) -> Tuple[bool, str]:
        if plan_type == PlanType.NONE:
            return True, "No plan"

        # 多开：关机/休眠延迟到最后一个任务结束后执行。
        # 本 ctx 置"收尾中"并从判定中排除——A/B 近同时完成时二者互相看见对方
        # is_running 为真会双双延后、再无完成事件驱动，计划滞留永不落地；
        # 排除后"最后进入收尾的执行者"必然看见 others 为空并落地。
        if plan_type in (PlanType.SHUTDOWN, PlanType.SLEEP):
            if self._ctx is not None:
                self._ctx._finalizing = True
            try:
                from scripts.task.context import all_contexts
                with _plan_lock:
                    others = [c for c in all_contexts()
                              if c is not self._ctx and c.is_running and not getattr(c, '_finalizing', False)]
                if others:
                    names = '、'.join(c.name for c in others)
                    logger.info(f"Plan {plan_type.name} deferred: {names} still running")
                    notify_set_content(self.tr("等待其他任务结束: {names}").format(names=names), None)
                    # 计划不清零：最后一个完成的任务会再次进入 _execute_plan 并落地
                    return True, self.tr("等待其他任务结束")
            finally:
                if self._ctx is not None:
                    self._ctx._finalizing = False

        logger.warning(f"Executing plan: {plan_type.name}")
        plan_names = self._get_plan_names()
        notify_set_content(self.tr("执行计划: {plan}").format(plan=plan_names.get(plan_type, self.tr('未知'))), None)

        try:
            match plan_type:
                case PlanType.SHUTDOWN:
                    result = self._exec_shutdown()
                case PlanType.SLEEP:
                    result = self._exec_sleep()
                case PlanType.HALT:
                    result = self._exec_halt(task_info)
                case _:
                    result = (False, self.tr("未知计划: {plan}").format(plan=plan_type))

            # SHUTDOWN/SLEEP 执行后清零计划（防止残留计划触发下次任务完成时的二次关机）
            if plan_type in (PlanType.SHUTDOWN, PlanType.SLEEP):
                set_plan_global(PlanType.NONE)

            return result

        except Exception as e:
            error_msg = self.tr("计划执行失败: {e}").format(e=e)
            logger.error(error_msg)
            return False, error_msg
    
    def _countdown_wait(self, plan_type: PlanType) -> bool:
        """关机/休眠前可取消倒计时。返回 True 表示倒计时完成应执行。

        取消途径（任一命中即中止，计划清零防残留）：
        - Toast 关闭按钮：UI 侧 set_plan_global(NONE)，轮询发现计划被清零
        - 任务令牌取消（强制结束等）"""
        seconds = self.SHUTDOWN_COUNTDOWN_SECONDS
        deadline = time.time() + seconds
        while time.time() < deadline:
            if get_plan_global() != plan_type:
                logger.info(f"Plan {plan_type.name} cancelled during countdown")
                notify_set_content(self.tr("计划已取消"), None)
                set_plan_global(PlanType.NONE)
                return False
            token = getattr(self._ctx, 'token', None) if self._ctx is not None else None
            if token is not None and token.is_cancelled:
                logger.info(f"Plan {plan_type.name} aborted: task token cancelled")
                set_plan_global(PlanType.NONE)
                return False
            time.sleep(1)
        return True

    def _exec_shutdown(self) -> Tuple[bool, str]:
        signal.show_countdown.emit(self.tr("即将关机"), self.SHUTDOWN_COUNTDOWN_SECONDS, 'shutdown')
        notify_set_content(self.tr("即将关机"), None)
        # 倒计时结束后直接关机（不依赖 MainWindow 存活；Toast 仅展示，取消经计划清零生效）
        if not self._countdown_wait(PlanType.SHUTDOWN):
            return False, self.tr("关机已取消")
        from common.proc import safe_run
        safe_run(['shutdown', '/s', '/t', '0'])
        return True, self.tr("关机已执行")

    def _exec_sleep(self) -> Tuple[bool, str]:
        signal.show_countdown.emit(self.tr("即将休眠"), self.SHUTDOWN_COUNTDOWN_SECONDS, 'sleep')
        notify_set_content(self.tr("即将休眠"), None)
        # 与关机同款倒计时
        if not self._countdown_wait(PlanType.SLEEP):
            return False, self.tr("休眠已取消")
        from common.proc import safe_run
        safe_run(['shutdown', '/h'])
        return True, self.tr("休眠已执行")
    
    def _exec_halt(self, task_info: TaskInfo) -> Tuple[bool, str]:
        """执行挂机等待 - 在任务循环中被调用"""
        if task_info.task_type in (TaskType.KIDOU, TaskType.DAILY):
            logger.warning("任务不支持挂机模式")
            return False, self.tr("任务不支持挂机模式")
        logger.info("计划任务: 执行挂机等待")
        notify_set_content(self.tr("挂机模式"), None)
        
        # 调用等待函数，保持_plan_type为HALT以维持循环
        if self._idle_wait():
            notify_set_content(self.tr("挂机等待完成 - 继续下一轮"), None)
            return True, self.tr("挂机等待完成")
        else:
            notify_set_content(self.tr("挂机等待被中断"), None)
            return False, self.tr("挂机等待被中断")
    
    # ==================== Task Execution ====================
    
    def start_task(self, task_type: TaskType, **kwargs) -> Tuple[bool, str]:
        """Start a task asynchronously with optional idle mode loop.
        返回:
            (True, msg): 任务成功完成
            (False, msg): 任务失败
            (None, msg): 任务无法继续（仓库满、道具不足等）
        """
        # if self.is_running:
        #     return False, "任务已在运行"

        logger.info(f"Starting task: {task_type.value}")

        with self._lock:
            self._current_task = TaskInfo(task_type=task_type, args=kwargs)

        result = self._task_wrapper(self._current_task)
        if result is None:
            return False, self.tr("任务执行失败")
        return result.success, result.message

    def _task_wrapper(self, task_info: TaskInfo) -> TaskResult:
        """Task execution wrapper with idle mode loop support."""
        start_time = time.time()
        cycle_count = 0

        self.init_battle_tracking()
        try:
            # 主执行循环：使用_plan_type == PlanType.HALT作为挂机条件
            while True:
                cycle_count += 1
                cycle_start = time.time()

                result = self._execute_task(task_info)
                # result = TaskResult(True, task_info.task_type, "任务已停止", time.time() - start_time)

                with self._lock:
                    self._last_task = task_info

                # 检查是否激活挂机模式（_plan_type == HALT）
                with self._lock:
                    is_halt = get_plan_global() == PlanType.HALT
                # result.success: True=成功, False=失败, None=无法继续
                if result.success is False and not is_halt:
                    return result
                elif result.success is None:
                    # 无法继续的情况（仓库满、道具不足等）
                    return result

                if not is_halt:
                    self._execute_plan(get_plan_global(), task_info)
                    return result

                logger.info(f"Idle cycle {cycle_count} completed: {result.message}")
                success, halt_msg = self._exec_halt(task_info)
                if not success:
                    logger.info("Halt execution interrupted")
                    return TaskResult(None, task_info.task_type, halt_msg, time.time() - start_time)
                logger.info(f"=== Cycle {cycle_count} ended | Duration: {time.time() - cycle_start:.0f}s ===")
        except ScriptStop as e:
            logger.info(f"Task stopped: {e}")
            # 现场截图按停止种类判定：用户主动结束/强制结束/设备重置/预检失败不截图
            if e.kind.screenshot:
                self._save_scene_snapshot()
            result = TaskResult(None, task_info.task_type, self.tr("任务已停止"), time.time() - start_time)
            return result
        except Exception as e:
            logger.exception("Task error")
            self._save_scene_snapshot()
            return TaskResult(False, task_info.task_type, self.tr("执行错误: {e}").format(e=e), time.time() - start_time)
        finally:
            self.log_battle_result()
            with self._lock:
                self._current_task = None
            logger.info("Task ended")

    def _save_scene_snapshot(self):
        """异常停止时保存当前画面截图，便于快速定位问题出现的界面。

        使用本上下文的检测帧（XDetect._last 是全局最后写者胜，多开下
        可能存到别的配置画面）——从 ctx 取当前帧消除跨 ctx 泄漏。"""
        try:
            if self._ctx is None or self._ctx.device is None:
                return
            from scripts.detect.detector import XDetect as Detect
            d = Detect.cache
            if d is not None:
                d.save('../logs/Stop')
                logger.info('已保存停止时的画面截图')
        except Exception:
            # 设备重置/退出流程中设备可能已断开，截图失败仅记录，不影响停止
            logger.debug('保存停止画面截图失败（设备可能已重置）')

    def _execute_task(self, task_info: TaskInfo) -> TaskResult:
        from scripts.battle import core
        from scripts.battle import runtime

        start_time = time.time()
        task_type, args = task_info.task_type, task_info.args
        result = None
        msg = ""

        result = False
        msg = self.tr("初始化失败")
        # 本任务上下文的配置快照，注入给流程类（多开各任务使用各自的配置）
        cfg = self._ctx.cfg if self._ctx is not None else None

        # HALT 挂机循环第二轮起不再经过 runtime.init（唯一恢复点），在此恢复——
        # _idle_wait 每轮挂起计数，不恢复则挂机模式熔断看门狗整体失效
        if self._ctx is not None:
            self._ctx.fuse.resume_counting()

        if runtime.device is None:
            raise RuntimeError(self.tr("设备未初始化（应由 TaskService 完成 init）"))
        # Execute task
        match task_type:
            case TaskType.DAILY:
                stormCanisters, loc = core.daily(cfg)
                if stormCanisters == 0:
                    result = None
                    msg = self.tr("风暴罐为0，日常任务终止")
                elif loc == '种苹果':
                    # 种苹果在日常流程内已完成，不进入战斗
                    result = True
                    msg = self.tr("每日任务完成")
                elif isinstance(loc, int) and stormCanisters is not None:
                    logger.info(f"当前风暴罐数：{stormCanisters}")
                    result = core.Battle(cfg).__call__(loc, stormCanisters)
                    msg = self.tr("每日任务完成") if result is True else (self.tr("任务终止") if result is None else self.tr("每日任务失败"))
                else:
                    result = None
                    msg = self.tr("无日常任务") if loc is None else str(loc)
            case TaskType.BATTLE:
                battle = core.Battle(cfg)
                run = getattr(self._ctx, 'run', None)
                if run is not None:
                    # HALT 可有多个周期；统计属于本轮 run，不从重挂时的活动配置回读。
                    battle.summary = run.summary
                    run.summary.update(ap_exhausted=False, ap_required=None)
                    run.summary.setdefault('battles_completed', 0)
                    run.summary.setdefault('refill_confirmations', 0)
                result = battle.__call__(args.get('questPos'), args.get('count'))
                msg = self.tr("战斗完成") if result is True else (self.tr("任务终止") if result is None else self.tr("战斗失败"))
            case TaskType.MAIN:
                result = core.Main(cfg).__call__(args.get('count'))
                msg = self.tr("主线任务完成") if result is True else (self.tr("任务终止") if result is None else self.tr("主线任务失败"))
            case TaskType.FREE:
                result = core.FreeQuest(cfg).__call__(args.get('count'))
                msg = self.tr("自由本完成") if result is True else (self.tr("任务终止") if result is None else self.tr("自由本失败"))
            case TaskType.FIRST:
                result = core.FirstPass(cfg).__call__(args.get('count'))
                msg = self.tr("首通完成") if result is True else (self.tr("任务终止") if result is None else self.tr("首通失败"))
            case TaskType.KIDOU:
                result = runtime.open_fgo()
                msg = self.tr("FGO启动完成") if result is True else self.tr("FGO启动失败")
            case TaskType.PLANTING:
                # 种苹果需要游戏主界面；未运行时按日常流程拉起
                if (not runtime.current_device().isInGame()
                        or not runtime.Detect().isMenu()):
                    if not runtime.open_fgo():
                        result = None
                        msg = self.tr("种苹果失败")
                        logger.info(msg)
                        return TaskResult(result, task_type, msg, time.time() - start_time)
                # 无苹果可种时函数返回 None，同样视为正常结束
                result = core.planting_apples() is not False
                msg = self.tr("种苹果完成") if result else self.tr("种苹果失败")
            case _:
                msg = self.tr("未知任务: {task}").format(task=task_type)
        logger.info(msg)
        return TaskResult(result, task_type, msg, time.time() - start_time)
    
    # ==================== Idle Mode (挂机模式) ====================
    
    def _idle_wait(self) -> bool:
        """挂机等待至下一轮可执行：默认等 IDLE_WAIT_SECONDS，已知 quest AP 时按
        体力回复速度动态缩短等待。期间轮询停止令牌与计划变更，False=被中断。"""
        from scripts.detect.detector import XDetect as Detect
        logger.info("Waiting for terminal...")
        # 挂机等待期间画面无可匹配模板：挂起熔断计数（本任务结束由 runtime.init 的
        # resume_counting 恢复；FGO 崩溃仍由守护线程 isInGame 兜底）
        if self._ctx is not None:
            self._ctx.fuse.suspend_counting()
        while not Detect().isMenu():
            schedule.sleep(5)
        schedule.sleep(3)
        qAP = Detect().isQuestAP()
        wait_seconds = self.IDLE_WAIT_SECONDS
        if isinstance(qAP, int):
            res = Detect().getCurrentAP()
            if not isinstance(res, tuple):
                logger.warning(f"Failed to get current AP, Wait time: {self.IDLE_WAIT_SECONDS:.0f}s")
            else:
                cAP, ap_max = res
                if ap_max < qAP:
                    logger.warning(f"Quest AP is higher than max AP, Wait time: {self.IDLE_WAIT_SECONDS:.0f}s")
                    return False
                AP = qAP - cAP
                if AP<= 0: return True
                elif AP > 40: AP = 40
                wait_seconds = AP * 60 * 5
                logger.info(f"Quest AP: {qAP}, Current AP: {cAP}, Wait time: {wait_seconds:.0f}s")
        else:
            logger.info("Quest AP not found, using default wait time")
        start_time = time.time()
        end_time = start_time + wait_seconds
        
        with self._lock:
            self._idle_wait_start_time = start_time
        
        logger.info(f"Waiting started: {datetime.fromtimestamp(start_time):%H:%M:%S}")
        last_update = 0
        while time.time() < end_time:
            if schedule.is_cancelled():
                logger.info('Schedule stop detected, stopping idle wait')
                return False
            # 检查计划变更（原子性检查）
            with self._lock:
                current_plan = get_plan_global()
            
            if current_plan != PlanType.HALT:
                logger.info('Plan changed, stopping idle wait')
                return False
            
            current = time.time()
            remaining = end_time - current
            
            if current - last_update >= self.IDLE_UPDATE_INTERVAL:
                mins, secs = divmod(int(remaining), 60)
                notify_set_content(self.tr("等待中 - 剩余 {mins}分{secs}秒").format(mins=mins, secs=secs), None)
                last_update = current

            time.sleep(self.IDLE_SLEEP_INTERVAL)
        # Precision adjustment
        while time.time() < end_time:
            time.sleep(0.05)
        
        actual = time.time() - start_time
        logger.info(f"Wait ended | Actual: {actual:.1f}s | Error: {abs(actual - self.IDLE_WAIT_SECONDS):.2f}s")
        with self._lock:
            self._idle_wait_start_time = None
        
        return True
    


class _PlanFacade:
    """主线程（无任务上下文）使用的门面：计划设置生效，任务查询返回空、任务操作为空操作。

    查询访问器（current_task/plan_type/last_task/update_battle_result）与
    TaskManager 同名属性对齐——core.get_current_task()/get_plan_type() 在
    主线程（界面「截图测试」等无任务边界路径）经代理落到本门面，缺了会
    AttributeError。"""

    def set_plan(self, plan_type: PlanType) -> None:
        set_plan_global(plan_type)

    def get_plan(self) -> PlanType:
        return get_plan_global()

    def stop(self) -> None:
        logger.debug('stop() ignored: no task context on this thread')

    def pause(self) -> None:
        logger.debug('pause() ignored: no task context on this thread')

    @property
    def current_task(self) -> Optional[TaskInfo]:
        return None

    @property
    def plan_type(self) -> PlanType:
        return get_plan_global()

    @property
    def last_task(self) -> Optional[TaskInfo]:
        return None

    def update_battle_result(self, result: Dict[str, Any]) -> None:
        logger.debug('update_battle_result() ignored: no task context on this thread')


class _TaskManagerProxy:
    """task_manager 代理：任务线程转发到所属上下文的实例，主线程转发到计划门面"""

    def __getattr__(self, name):
        from scripts.task.context import current_ctx
        ctx = current_ctx()
        target = ctx.task_manager if ctx is not None and ctx.task_manager is not None else _plan_facade
        return getattr(target, name)


_plan_facade = _PlanFacade()

# Global instance（代理，按线程上下文转发）
task_manager = _TaskManagerProxy()

