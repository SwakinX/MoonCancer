# coding: utf-8
"""任务生命周期与上下文解析（battle 子包的编排层）。

职责：当前线程上下文/停止事件解析（模块级 __getattr__ 提供 device/stopEvent）、
任务类型与计划查询、设备初始化（init，含误触保护与多开防串）、上下文级串行化
装饰器（serialize）、游戏启动/重启/守护（_launch_fgo_loop/restart_fgo/guardian/
open_fgo/skip_monitor）、任务入口（start_task，含辅助线程排空）。

战斗流程实现见 battle/core.py；本模块对 core 仅有的依赖是启动恢复循环中
"打完遗留战斗"一处（惰性导入，避免 runtime↔core 顶层环）。
"""
from PySide6.QtCore import QCoreApplication
from common.const import PlanType, TaskType
import logging,threading
from functools import wraps
from typing import Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.task.context import TaskContext
from scripts.detect.detector import XDetect as Detect
from scripts.notify import tray_notify as notify_tray, set_content as notify_set_content
from common.logger import get_logger, logit
from scripts.task.cancellation import StopKind
from scripts.task.schedule import schedule, ScriptStop
from common.config import build_config
from scripts.battle.cheat import DEFAULT_ATK, DEFAULT_HP, DEFAULT_NPL
from scripts.device.controller import Device, emulator_running
from scripts.task.context import current_ctx, resolve_ui_ctx, current_device, all_contexts

logger = get_logger('Runtime')
_ui_mutex = threading.Lock()  # 无上下文时（理论上不发生）的兜底锁

def _resolve_ctx() -> "TaskContext":
    """解析当前任务上下文：优先线程绑定，否则取/建当前 tab 配置的上下文"""
    return resolve_ui_ctx()

def _run_token():
    """当前线程上下文本轮任务的停止令牌（供模块内函数调用；辅助线程
    在任务启动时捕获，下一轮任务更换新令牌后旧线程轮询旧令牌恒
    cancelled，自然退出）"""
    ctx = current_ctx()
    if ctx is not None:
        return ctx.token
    from scripts.task.schedule import _ui_schedule
    return _ui_schedule.token

def __getattr__(name):
    # PEP 562：外部通过 fgoCore.device 访问时按上下文解析
    if name == 'device':
        return current_device()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

def get_current_task() -> str:
    """从TaskManager获取当前任务类型"""
    from scripts.task.manager import task_manager
    current = task_manager.current_task
    if current:
        return current.task_type.value
    last = task_manager.last_task
    if last:
        return last.task_type.value
    return ""
def get_plan_type() -> "str | PlanType":
    """从TaskManager获取当前计划类型"""
    from scripts.task.manager import task_manager
    current = task_manager.plan_type
    if current:
        return current
    return ""
def update_battle_result(result: dict) -> None:
    """更新战斗结果到TaskManager"""
    from scripts.task.manager import task_manager
    task_manager.update_battle_result(result)

def init(auto_start: bool = True, task_type: str | None = None) -> "Device | bool":
    """初始化当前配置的设备。

    auto_start=False（界面功能路径）时若模拟器未运行不会自动拉起，
    由调用方提前用 emulator_running() 检测并提醒。

    task_type: 当前任务类型（TaskType 值字符串）；缺省按 TaskManager
        当前任务解析。除日常/启动/种苹果任务外，模拟器未运行时不自动拉起——
        防止误触点击意外启动模拟器（ScriptStop 消息直达任务 toast）。"""
    ctx = _resolve_ctx()
    # 熔断恢复+复位：上一轮可能处于挂起（挂机等待）或残留计数
    ctx.fuse.resume_counting()
    ctx.fuse.reset()
    ctx.schedule.reset()
    ctx.reload_config()
    # 误触保护：模拟器未运行时，仅日常/启动/种苹果任务允许自动拉起模拟器，
    # 其余任务直接终止并提醒，防止误触点击意外启动模拟器
    if task_type is None:
        task_type = get_current_task()
    if auto_start and task_type not in (TaskType.DAILY.value, TaskType.KIDOU.value,
                                        TaskType.PLANTING.value):
        if not emulator_running(ctx.cfg):
            logger.warning(f'模拟器未启动，取消 {task_type} 任务')
            raise ScriptStop('模拟器未启动', kind=StopKind.PRECHECK_FAIL)
    # 多开防串：目标模拟器已被其他配置的运行中任务占用时拒绝启动
    #（在初始化之前判断；空闲配置的目标声明不算占用）
    for other in all_contexts():
        if other is ctx or not other.is_running:
            continue
        if (other.cfg.device.value == ctx.cfg.device.value
                and other.cfg.simulatorType.value == ctx.cfg.simulatorType.value):
            raise ScriptStop(
                f'模拟器 {ctx.cfg.device.value} 已被配置"{other.name}"的运行中任务占用')
    notify_set_content(QCoreApplication.translate('fgoCore', '设备初始化'), None)
    dev = Device.getDevice(ctx.cfg, auto_start=auto_start)
    ctx.device = dev
    if not dev: return False
    # 战斗类任务：检测到模拟器已运行（run_simulator 已确认/拉起 VM 进程）即预附加
    # CheatEngine——不等 Android 系统就绪。多开在各自初始化早期完成进程选择与
    # 附加，不把选择/附加堆到 Android 就绪之后集中等待（多开场景体验差）；
    # KIDOU/PLANTING 仅启动游戏或种苹果，不需要 CE；纯连接路径（testGUI/界面
    # 功能）不经过 init 不受影响。Device.ce 的惰性附加仍作兜底（漏预附加的
    # 调用点首次访问触发）。
    if task_type not in (TaskType.KIDOU.value, TaskType.PLANTING.value):
        dev.ce
    if not dev.init(): return False
    # 连接成功后用现成的 isInGame 检测游戏是否前台运行（走已建立连接，零额外开销）：
    # 未运行则拦截，防止误触拉起游戏（日常/启动/种苹果任务豁免——它们本来就要
    # 拉起游戏；isInGame 返回 None 表示查询失败，宽容放行）
    if auto_start and task_type not in (TaskType.DAILY.value, TaskType.KIDOU.value,
                                        TaskType.PLANTING.value)             and dev.isInGame() is False:
        logger.warning(f'游戏未运行，取消 {task_type} 任务')
        raise ScriptStop('游戏未运行', kind=StopKind.PRECHECK_FAIL)
    logger.warning(f'Package: {dev.I.package}, Region: {ctx.cfg.region.value}')
    return dev

def serialize(func) -> "Callable":
    """上下文级串行化装饰器：同一配置内互斥，跨配置并行。

    各配置操作各自的模拟器，互斥只需配置内生效；等待锁期间照常响应
    本配置的暂停/停止（多开下不会把其他配置一起暂停/阻塞）。"""
    @wraps(func)
    def wrapper(*args,**kwargs):
        ctx = current_ctx()
        lock = ctx.mutex if ctx is not None else _ui_mutex
        while not lock.acquire(timeout=0.2):
            schedule.checkSuspend()
            schedule.checkStop()
        try:
            return func(*args,**kwargs)
        finally:
            lock.release()
    return wrapper

def enhance_from_screen():
    servant = Detect().getCurrentServantInfo()
    rows = []
    for se in servant:
        rows.append([se[0],se[1],None,se[2],DEFAULT_ATK,DEFAULT_HP,DEFAULT_NPL])
    return current_device().ce.alter_value(rows)

def _launch_fgo_loop(finish_battle: bool) -> "bool | None":
    """启动/重启共用的游戏恢复循环。

    逐帧识别游戏状态并分发，直至达到当前模式的目标状态：
    - 任务列表+主界面：目标达成。启动模式直接成功；重启模式下非日常任务
      出现在主界面意味着进行中的战斗已丢失，停止任务
    - 战斗界面（回合开始/编队/选择助战）：启动模式进入 Battle 以战斗次数=1
      自动打完这场未完成的战斗（单场模式，不做体力耗尽连打），战斗结束后
      回到本循环继续走向任务列表；重启模式仅在回合开始时补一次屏幕强化，
      随后把战斗交还主任务线程
    - 设置/剧情界面：重启模式交还主任务线程；其余状态按原有方式处理
      弹窗、更新提示与掉线重启
    参数:
        finish_battle: True=启动模式（KIDOU），False=重启模式（guardian）
    """
    current_task = get_current_task()
    token = _run_token()
    while not token.is_cancelled:
        # 状态1: 任务列表 + 主界面
        if Detect(1, 1).isQuestList() and Detect.cache.isMenu():
            if finish_battle or current_task == TaskType.DAILY.value:
                logger.info('FGO已启动')
                return True
            return schedule.stop('Retstart on the homepage')
        # 状态2: 战斗相关界面
        if Detect.cache.isTurnBegin() or Detect.cache.isBattleFormation() or Detect.cache.isChooseFriend():
            if finish_battle:
                logger.info('检测到未完成的战斗，自动完成本次战斗')
                # 复制当前配置并关闭"体力耗尽继续"后传入：只打这一场，不连战
                ctx = _resolve_ctx()
                battle_cfg = build_config(ctx.name)
                # 本轮任务的临时配置覆盖重放到快照（R2：build_config 读磁盘值，
                # 不含内存覆盖——补打的遗留战斗与主流程同参）；useUpAP=False 的
                # 恢复兜底随后写入（最后生效，恢复场景单场不打体力）
                ctx.replay_config_override(battle_cfg)
                battle_cfg.set(battle_cfg.useUpAP, False, save=False)
                from scripts.battle.core import Battle  # 惰性导入：打遗留战斗（避免 runtime↔core 顶层环）
                if not Battle(cfg=battle_cfg)(count=1):
                    return schedule.stop('完成未完成战斗失败')
                continue  # 战斗已结束，回到循环继续走向任务列表
            if Detect.cache.isTurnBegin():
                enhance_from_screen()  # 崩溃后 CE 修改丢失，从屏幕信息补强化
            logger.info('FGO已启动')
            return True
        # 状态3: 重启模式下的设置/剧情界面——交还主任务线程处理
        if not finish_battle and (Detect.cache.isOption() or Detect.cache.isDailogue()):
            logger.info('FGO已启动')
            return True
        # 通用处理: 弹窗、更新提示与掉线重启
        current_device().touch((0.998, 0.047), 500)
        current_device().touch((0.998, 0.047))
        if current_device().isInGame() is False:
            current_device().launch()
        if Detect().isUpdate() or Detect.cache.isBattleTips():
            if Detect().isAppUpdate():
                return schedule.stop('FGO需要更新')
            current_device().press('K')
        if (p := Detect(.5).isPopClose()):
            if Detect().isUpdate():
                current_device().press('K')
            else:
                current_device().touch(p)
        elif Detect.cache.isQuestClose():
            current_device().press('\x1B')
        schedule.sleep(2)
    return None

@logit(logger, logging.INFO)
def restart_fgo():
    """重启FGO：战斗任务崩溃后由 guardian 调起。

    与启动流程共用 _launch_fgo_loop，只负责把游戏恢复到战斗可继续的状态，
    战斗本身交还主任务线程继续。"""
    ctx = _resolve_ctx()
    notify_set_content(QCoreApplication.translate('fgoCore', '重启游戏'), None)
    try:
        current_device().ce.clean_all_address()
        if not current_device().launch():
            logger.warning("模拟器内可能未安装fgo")
            notify_tray(QCoreApplication.translate('fgoCore', "启动fgo失败"), QCoreApplication.translate('fgoCore', "模拟器内可能未安装fgo"), "warning", 3000)
            schedule.sleep(3)
            return schedule.stop("Retstart FGO failure")
        logger.info("重新启动FGO")
        if get_current_task() == TaskType.KIDOU.value:
            return  # 启动任务由主线程的恢复循环自行推进，避免双流程同时操作
        return _launch_fgo_loop(finish_battle=False)
    except ScriptStop:
            pass
    except Exception as e:
        logger.error(e)
    finally:
        ctx.restart_thread = None
def guardian() -> None:
    """网络守护线程
    """
    ctx = _resolve_ctx()
    try:
        logger=get_logger('Guardian')
        schedule.sleep(10)
        while current_device() is None: schedule.sleep(1)
        token = ctx.token  # 捕获本轮令牌：任务结束后 service 置 cancelled，守护线程随之退出
        while not token.is_cancelled:
            # 同一帧完成全部弹窗检测，减少守护循环的截图次数
            d = Detect(1)
            if d.isNetworkError():
                logger.warning('Reconnecting')
                current_device().press('K')
            if d.isMaintian():
                logger.warning("Under maintenance")
                schedule.stop("Under maintenance", kind=StopKind.MAINTENANCE)
            if current_device().isInGame() is False:
                schedule.sleep(5)
                if (ctx.restart_thread is None or not ctx.restart_thread.is_alive()) and current_device().isInGame() is False:
                    logger.warning("FGO crashed, try restart")
                    ctx.restart_thread = ctx.spawn(restart_fgo, name=f'{ctx.name}:restart_fgo')
                    ctx.restart_thread.start()
                    schedule.sleep(5)
                elif current_device().isInGame() is False: current_device().launch()
                schedule.sleep(5)
            if ctx.cfg.region.value == 'JP' and Detect(0,1).isDataUpdate(): schedule.stop("Data Update", kind=StopKind.DATA_UPDATE)
            schedule.sleep(2)
    except ScriptStop:
        pass
    except Exception as e:
        logger.error(f'guardian ERROR: {e}')

@serialize
def open_fgo() -> "bool | None":
    """打开FGO（启动任务）。

    与重启流程共用 _launch_fgo_loop：启动时若遇到未完成的战斗（重启恢复、
    上次异常退出遗留），以战斗次数=1自动打完这场战斗（单场模式，不做体力
    耗尽连打），战斗结束后继续启动流程，直至回到任务列表主界面。"""
    logger.info("启动FGO")
    notify_set_content(QCoreApplication.translate('fgoCore', '启动游戏'), None)
    if not current_device().launch():
        logger.warning("模拟器内可能未安装fgo")
        notify_tray(QCoreApplication.translate('fgoCore', "启动fgo失败"), QCoreApplication.translate('fgoCore', "模拟器内可能未安装fgo"), "warning", 3000)
        schedule.sleep(3)
        return logger.info("启动FGO失败")
    return _launch_fgo_loop(finish_battle=True)

def skip_monitor() -> None:
    """剧情选项监控线程"""
    ctx = _resolve_ctx()
    try:
        while current_device() is None: schedule.sleep(1)
        token = ctx.token  # 捕获本轮令牌
        while not token.is_cancelled:
            while Detect().isForward():
                current_device().perform(' ',(500,))
            d = Detect(1)
            if x:= d.isCloseTips():
                current_device().touch(x)
            if (p:=d.isPopClose()) and not d.isMenu():
                current_device().touch(p)
            if ctx.cfg.skip_plot.value:
                if x:=d.isOption():current_device().touch(x)
            schedule.sleep(1)
    except ScriptStop:
        pass
    except Exception as e:
        logger.error(f"skip_monitor error: {e}")

def _drain_aux_threads(ctx: "TaskContext", timeout: float = 15) -> None:
    """重启任务前排空上一轮 guardian/skip_monitor 线程。

    快速重启时旧线程可能尚未退出，若先不取消旧令牌，旧线程会因观察到
    "未停止"状态而继续运行，与新任务的守护线程互相干扰。"""
    for attr in ('guardian_thread', 'skip_thread'):
        old = getattr(ctx, attr, None)
        if old is not None and old.is_alive():
            ctx.token.cancel('新一轮任务启动')  # 旧辅助线程轮询旧令牌恒 cancelled，自然退出
            old.join(timeout=timeout)
