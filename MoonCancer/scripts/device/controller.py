"""
FGO 设备控制模块，负责管理游戏设备连接和基础操作

主要功能:
- 设备连接管理(支持多模拟器类型)
- 输入设备控制(点击、滑动等操作)
- 多设备模式支持(输入/输出分离)
- 任务上下文级设备实例管理（多开：每个配置持有独立 Device）
"""
from scripts.device.android import Android
from common.const import KEYMAP
from common.logger import get_logger, logit
from scripts.device.nemu import NemuControl
from scripts.device.ld_opengl import LDControl
from scripts.task.schedule import schedule,ScriptStop
import os
import logging
import time
from itertools import zip_longest
from scripts.task.context import current_ctx
logger = get_logger('Device')


def emulator_running(cfg=None) -> bool:
    """检测配置绑定的模拟器实例是否正在运行。

    MuMu/雷电按实例查询（多开实例共享 VM 进程名，按进程名匹配会把其他
    实例误判为本配置已运行，导致防误触拦截失效）；其余类型回退按
    vmProcessName 进程名匹配。判定标准与是否需要拉起模拟器一致。"""
    from common.config import cfg as cfg_proxy
    c = cfg if cfg is not None else cfg_proxy
    sim = c.simulatorType.value
    try:
        if sim in ('mumu', 'mumu_global'):
            from scripts.emulator_manager import MuMuManager
            return bool(MuMuManager().is_running(int(c.instanceID.value)))
        if sim in ('leidian', 'leidian14'):
            from scripts.emulator_manager.manager import _ld_manager_path, LDManager
            console = _ld_manager_path('9' if sim == 'leidian' else '14')
            mgr = LDManager(os.path.dirname(console), int(c.instanceID.value))
            return bool(mgr.is_running(int(c.instanceID.value)))
    except Exception as e:
        logger.debug(f'实例级运行检测失败，回退进程名匹配: {e}')
    name = c.vmProcessName.value
    if not name:
        return False
    import psutil
    try:
        return any(p.info['name'] == name for p in psutil.process_iter(['pid', 'name']))
    except Exception:
        return False


class Device:
    """设备控制核心类（每个任务上下文持有独立实例）
    """
    types = {
    "mumu": NemuControl,
    "leidian": LDControl,
    "leidian14": LDControl,
    "other":Android
}
    def getDevice(cfg, auto_start=True):
        """获取当前上下文的设备实例；同一上下文内复用，跨上下文相互独立"""
        ctx = current_ctx()
        if ctx is None:
            # 主线程/UI 调用（如改连接设置、cheat 界面）：绑定到当前 tab 配置的上下文
            from scripts.task.context import resolve_ui_ctx
            ctx = resolve_ui_ctx()
        old = ctx.device
        if old is not None:
            if (old.simulatorType == cfg.simulatorType.value and old.I.device == cfg.device.value
                    and old.I.instance_id == cfg.instanceID.value and old.I.startCmdline == cfg.launchCmdline.value
                    and old.available):
                # 复用已建立的连接，但配置可能已被修改，刷新快照字段
                old.I.hydrate(cfg)
                return old
            # 连接目标变化时清理旧连接及其进程句柄，不停止当前任务。
            ctx.release_device()
        values = {
            'device': cfg.device.value,
            'launchCmdline': cfg.launchCmdline.value,
            'reisou': cfg.reisou.value
        }

        empty_values = [k for k, v in values.items() if not v]
        if empty_values:
            logger.warning(f"以下配置值不能为空: {', '.join(empty_values)}")
            return None
        try:
            v = Device(cfg, auto_start=auto_start, owner=ctx)
            ctx.device = v
        finally:
            ctx._connecting_backend = None
        if v._ce is not None and not v._ce.pm:
            return None
        return v
    @classmethod
    def reset_all(cls):
        """停止所有上下文的任务并销毁全部设备连接（应用退出等全局场景）"""
        from scripts.task.context import all_contexts
        for ctx in all_contexts():
            ctx.reset_device()

    def __init__(self, cfg, auto_start=True, owner=None):
        """初始化设备实例

        auto_start=False 时不自动拉起模拟器（仅等待已运行的实例就绪），
        用于界面功能路径——避免误启动模拟器。"""
        self.cfg = cfg
        self.simulatorType = cfg.simulatorType.value
        self.key = KEYMAP
        self.I = self.types.get(self.simulatorType, Android).get_instance(cfg, owner)
        self.isInited = False
        self._ce = None
        self.run_simulator(auto_start)

    def init(self):
        try:
            # 复用设备时配置/进程可能仍可用但底层连接已失效（如模拟器重启导致
            # IPC 会话作废），重启任务前先探测连接健康，失效则重新初始化
            if not self.isInited or not self.available or not self.I.check_connection():
                if not self.I.init():
                    self.isInited = False
                    return False
                self.isInited = True
            return True
        # ScriptStop 不捕：子后端 raise 的停止原因/kind 经此上抛归一进任务收尾通道
        except Exception as e:
            logger.exception(e)
            self.isInited = False
            try:
                self.I.reset()
            except Exception:
                pass
            return False

    @property
    def available(self):
        # CE 未附加（懒创建前）不参与判定——纯连接路径不触发附加
        return self.I.available and (self._ce is None or self._ce.is_pymem_valid())

    @property
    def ce(self):
        """CheatEngine 惰性附加：首次访问（战斗流程开始改内存）才搜索/选择进程"""
        if self._ce is None:
            from scripts.battle.cheat import get_or_create_cheat_engine
            self._ce = get_or_create_cheat_engine()
        return self._ce

    @ce.setter
    def ce(self, v):
        self._ce = v

    @logit(logger, logging.DEBUG)
    def touch(self, pos, wait=0):
        """点击操作
        
        参数:
            pos: 点击位置坐标
            wait: 点击后等待时间(毫秒)
        """
        return self.I.touch(pos,wait)
    
    def swipe(self, p1, p2, duration=0.8, steps=5):
        return self.I.swipe(p1, p2, duration, steps)
    
    @logit(logger, logging.DEBUG)
    def isInGame(self):
        "检查游戏是否运行"
        return self.I.isInGame()
    @logit(logger, logging.DEBUG)
    def isRunning(self):
        "检查模拟器是否运行"
        return self.I.isRunning()
    @logit(logger, logging.INFO)
    def run_simulator(self, auto_start=True):
        if (t := self.I.run_simulator(auto_start)) == 2 and self.isInited:
            self.I.reset()
        # 等待模拟器就绪须有超时：避免模拟器启动失败/查询持续失败时的无界等待。
        # 刚拉起的模拟器（t == 2）需要完整安卓启动（实测 35~60s+），connectionTimeout
        # （默认 30s，定位为附加就绪等待）不够——冷启动按 180s 下限等待；
        # 模拟器已在运行（t == 1 / auto_start=False 的附加场景）维持原超时
        budget = max(self.cfg.connectionTimeout.value, 180) if t == 2 \
            else self.cfg.connectionTimeout.value
        endtime = time.time() + budget
        while not self.isRunning():
            if time.time() > endtime:
                raise ScriptStop('模拟器连接超时')
            schedule.sleep(2)
        return t
    @logit(logger, logging.INFO)
    def launch(self):
        """启动游戏应用"""
        return self.I.launch()
    
    def press(self, key, wait=0):
        return self.I.touch(self.key[key], wait)
    
    def perform(self, pos, waits: list | tuple):
        """执行连续操作

        参数:
            pos: 操作序列字符串
            waits: 等待时间序列（毫秒），短于操作序列时用最后一个值补齐
        """
        fill = waits[-1] if waits else 100
        for i, j in zip_longest(pos, waits, fillvalue=fill):
            self.press(i, j)
