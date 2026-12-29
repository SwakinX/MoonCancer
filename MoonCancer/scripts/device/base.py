
import json
import os
import subprocess
import threading
from typing import Any, Optional

from PySide6.QtCore import QCoreApplication

from common.const import SIMULATORS
from common.logger import get_logger, logit
from common.paths import extract_folder_path
from common.proc import safe_check_output, safe_popen
from scripts.notify import set_content as notify_set_content
from scripts.task.schedule import schedule, ScriptStop

logger = get_logger("Subprocess")

class DeviceBase:
    """设备后端基类：模拟器连接生命周期与游戏内操作的最小接口。

    子类（nemu/ld_opengl/android）按各自控制方式实现 isRunning/launch/
    touch/swipe/screenshot 等；连接复用按 device+instance_id 键控
    （多开各任务独立），get_instance 持锁防并发竞态。
    """
    connections: dict = dict()
    _pool_lock = threading.Lock()
    startCmdline: Optional[str] = None
    device: Optional[str] = None
    package: Optional[str] = None
    instance_id: Optional[int] = None
    client: Optional[Any] = None

    @classmethod
    def get_instance(cls, cfg, owner=None) -> "DeviceBase":
        key = (cfg.device.value, cfg.instanceID.value)
        with cls._pool_lock:
            for backend in list(cls.connections.values()):
                if isinstance(backend, cls) and (backend.device, backend.instance_id) == key:
                    backend.hydrate(cfg)
                    break
            else:
                backend = cls(cfg)
                cls.connections[key] = backend
            # 模拟器就绪前 Device 尚未挂到上下文，先登记正在使用的后端。
            if owner is not None:
                owner._connecting_backend = backend
            return backend

    def hydrate(self, cfg) -> None:
        """从配置快照刷新连接级字段（复用/构造共用，消除三处重复复制）"""
        self.cfg = cfg
        self.device = cfg.device.value
        self.package = cfg.packageName.value
        self.startCmdline = cfg.launchCmdline.value
        self.instance_id = cfg.instanceID.value
        self.simulatorType = cfg.simulatorType.value

    def __init__(self, cfg):
        self.hydrate(cfg)

    def reset(self) -> None:
        """仅重置本实例的连接（多开：不影响其他上下文的设备）"""
        self._cleanup()

    def _cleanup(self) -> None:
        pass

    def init(self) -> bool:
        return False

    def check_connection(self) -> bool:
        """检查底层连接是否仍然可用（子类按需重写；默认无持久连接，视为可用）"""
        return True

    @property
    def available(self) -> bool:
        return False

    def run_simulator(self, auto_start: bool = True) -> int:
        # 说明：本方法在任务主线程调用栈内，失败用 raise ScriptStop 立即中断
        #（消息直达任务 toast）；不要改为 schedule.stop()——那会设置跨线程标志
        # 并返回 None，调用方还会多执行到下一个检查点
        if self.isRunning():
            return 1
        if not auto_start:
            # 不自动拉起：仅等待已运行的模拟器就绪（应对 adb 就绪延迟），超时失败
            notify_set_content(QCoreApplication.translate('fgoDevice', '等待模拟器就绪'), None)
            import time
            endtime = time.time() + self.cfg.connectionTimeout.value
            while not self.isRunning():
                if time.time() > endtime:
                    raise ScriptStop('模拟器连接超时')
                schedule.sleep(1)
            return 1
        if not self.startCmdline:
            raise ScriptStop("Simulator Path not set")
        notify_set_content(QCoreApplication.translate('fgoDevice', '启动模拟器'), None)
        if start(self.startCmdline, self.simulatorType,
                 self.cfg.connectionTimeout.value):
            schedule.sleep(5)
            return 2
        raise ScriptStop('Run Simulator failure')

    def isRunning(self) -> bool:
        return False

    def isInGame(self) -> "bool | None":
        """游戏是否前台运行：True/False/None（未实现或查询失败）。

        调用方（runtime.init 的误触保护）以 `is False` 判定拦截——
        None 宽容放行，避免查询故障误拦任务。"""
        return None

    def launch(self) -> bool:
        return False

    def touch(self, pos, wait: float = 0) -> None:
        pass

    def swipe(self, begin, end, duration: float = 0.5, steps: int = 5, fingers: int = 1) -> None:
        pass

    def screenshot(self):
        pass

    def simulator_is_running(self) -> bool:
        # 会被任意检测线程调用：保持 schedule.stop 跨线程通知（勿改 raise）
        vmName = self.cfg.vmProcessName.value
        if not vmName:
            schedule.stop("vm Process Name not set")
            return False
        output = safe_check_output(['tasklist'], shell=True)
        if vmName in output: return True
        return False


@logit(logger)
def start(cmd: str, simulatorType: str, timeout: float = 10) -> bool:
    """启动模拟器并按后端类型校验启动结果（MuMu 走 Manager JSON，雷电按输出判空）。

    timeout 取配置的连接等待时间（connectionTimeout）：冷启动时 launch 命令可能
    阻塞到模拟器启动完成，不能用固定短超时误判失败。"""
    logger.info(f'启动模拟器: {cmd}')
    try:
        proc = safe_popen(cmd, text=True, cwd=os.path.dirname(extract_folder_path(cmd)))
    except FileNotFoundError as e:
        logger.warning(f'启动出错: {str(e)}')
        return False
    except Exception as e:
        logger.exception(f"启动出错: {e}")
        return False
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        _, index, _ = SIMULATORS.get(simulatorType, ("other", 6, ""))
        if index == 0:
            if stdout:
                try:
                    result = json.loads(stdout)
                    logger.info(f'启动结果：{result}')
                    if result["errcode"] == 0:
                        return True
                except json.JSONDecodeError:
                    logger.debug(f'启动结果：\n{stdout}')
            return False
        if index in [1, 2]:
            if stdout:
                logger.debug(f'启动结果：\n{stdout}')
                return False
            return True
        if stdout:
            logger.debug(f'启动结果：\n{stdout}')
        return True
    except subprocess.TimeoutExpired:
        # 超时说明启动命令仍未返回，但模拟器通常已被拉起（VM 进程已存在）：
        # 不判失败，交给上层 run_simulator 的 isRunning 等待（冷启动 180s 预算）
        # 决定是否真正启动成功。
        logger.warning(f'启动命令未在 {timeout:g}s 内返回，继续等待模拟器就绪: {cmd}')
        try:
            proc.kill()
        except Exception:
            pass
        return True
    except Exception as e:
        logger.exception(f"启动出错: {e}")
        return False
