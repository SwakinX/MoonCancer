# coding:utf-8
import sys
import os
import json
import threading
from pathlib import Path
from enum import Enum
from copy import deepcopy
from common.image import IMG
from common.signal import signal
from common.logger import logger, set_debug_log
from common.const import APPLE, SIMULATORS, ORDEALQUEST, REGION, DAILYQUEST
from common.hooks import get_context_by_name, get_current_ctx
from PySide6.QtCore import QLocale, QObject
from qfluentwidgets import (qconfig, QConfig, ConfigItem, OptionsConfigItem, BoolValidator,
                            OptionsValidator, RangeConfigItem, RangeValidator,ConfigValidator,
                             ConfigSerializer, ColorConfigItem)

class Language(Enum):

    CHINESE_SIMPLIFIED = QLocale(QLocale.Chinese, QLocale.China)
    CHINESE_TRADITIONAL = QLocale(QLocale.Chinese, QLocale.Taiwan)
    JAPANESE = QLocale(QLocale.Japanese, QLocale.Japan)
    ENGLISH = QLocale(QLocale.English)
    AUTO = QLocale()  

class LanguageSerializer(ConfigSerializer):

    def serialize(self, language):
        return language.value.name() if language != Language.AUTO else "Auto"

    def deserialize(self, value: str):
        return Language(QLocale(value)) if value != "Auto" else Language.AUTO

def is_win11():
    return sys.platform == 'win32' and sys.getwindowsversion().build >= 22000

class PositiveIntegerValidator(ConfigValidator):

    def validate(self, value):
        try:
            num = int(value)
            return num >= 0
        except (ValueError, TypeError):
            return False

    def correct(self, value):
        try:
            num = int(value)
            return str(num) if num >= 0 else '0'
        except (ValueError, TypeError):
            return '0'


def _clone_item(item: ConfigItem) -> ConfigItem:
    """按实例重建 ConfigItem（值与信号连接独立），用于多配置隔离。

    qfluentwidgets 子类构造签名不同，逐一适配；传入的 default 为已校正的
    defaultValue，再次经过 validator.correct 幂等不变。"""
    cls = type(item)
    if cls is ColorConfigItem:
        return cls(item.group, item.name, item.defaultValue, item.restart)
    return cls(item.group, item.name, item.defaultValue, item.validator, item.serializer, item.restart)


class Config(QObject):
    region = OptionsConfigItem("Device", "Region", "CN", OptionsValidator([*REGION]))
    packageName = ConfigItem("Device", "PackgeName", 'com.bilibili.fatego', )
    simulatorType = OptionsConfigItem("Device", "SimulatorType", "mumu", OptionsValidator([*SIMULATORS]))
    launchCmdline = ConfigItem("Device", "LaunchCmdline", "")
    vmProcessName = ConfigItem("Device", "VirtualmachineProcess", "MuMuVMMHeadless.exe")
    device = ConfigItem("Device", "Device", "127.0.0.1:7555")
    instanceID = ConfigItem("Device", "InstanceID", 0)
    connectionTimeout = RangeConfigItem("Device", "ConnectionTimeout", 30, RangeValidator(1, 120))
    battleCount = RangeConfigItem("Scripts", "BattleCount", 1, RangeValidator(1, 200))
    fuseFrames = RangeConfigItem("Scripts", "FuseFrames", 300, RangeValidator(30, 600))   # 熔断阈值按方案可调（契约附录 C）
    questStuckTurns = RangeConfigItem("Scripts", "QuestStuckTurns", 5, RangeValidator(0, 30))   # 卡关阈值：同一面超过 N 回合未推进即停（设计 §9.1），0=关闭
    eatApple = OptionsConfigItem("Scripts", "EatApple", "铜苹果")
    reisou = OptionsConfigItem("Scripts", "Reisou", ["teatime"])
    dailyQuest = OptionsConfigItem("Scripts", "DailyQuest", "无任务", OptionsValidator(DAILYQUEST))
    ordealQuest = OptionsConfigItem("Scripts", "OrdealQuest", "月光核双晶(90⭐⭐)", OptionsValidator([*ORDEALQUEST]))
    grandQuest = OptionsConfigItem("Scripts", "GrandQuest", "berserker", OptionsValidator([*IMG.GRANDDUEL.value]))
    freeDaily = ConfigItem("Scripts", "FreeDaily", True, BoolValidator())
    skip_plot = ConfigItem("Scripts", "SkipPlot", True, BoolValidator())
    useUpAP = ConfigItem("Scripts", "UseUpAP", False, BoolValidator())
    useTeapot = ConfigItem("Scripts", "UseTeapot", False, BoolValidator())
    eventPoints = ConfigItem("Scripts", "EventPoints", 0, PositiveIntegerValidator())
    questNotes = ConfigItem("Scripts", "QuestNotes", "")   # 关卡攻略备注：恢复/代打注入 prompt（不可信输入标注），API 可读写

    @property
    def APPLEKIND(self):
        return APPLE[self.eatApple.value]

    def __init__(self):
        super().__init__()
        self.file = Path("config/config.json")
        self._file_loaded = False   # load() 指定过路径才置位；未加载即 save 一律拒绝（见 save）
        # 按实例克隆类级 ConfigItem：多个 Config 实例的值互不影响（多开的基础）。
        # 克隆项遮蔽同名类属性，实例属性查找优先命中本实例的独立 item。
        self._items = {}
        cls = type(self)
        for name in dir(cls):
            item = getattr(cls, name)
            if isinstance(item, ConfigItem):
                new_item = _clone_item(item)
                setattr(self, name, new_item)
                self._items[new_item.key] = new_item

    def get(self, item):
        return item.value

    def set(self, item, value, save=True, copy=True):
        """ set the value of config item

        Parameters
        ----------
        item: ConfigItem
            config item

        value:
            the new value of config item

        save: bool
            whether to save the change to config file

        copy: bool
            whether to deep copy the new value
        """
        if item.value == value:
            return

        try:
            item.value = deepcopy(value) if copy else value
        except Exception:
            item.value = value

        if save:
            self.save()

    def toDict(self, serialize=True):
        items = {}
        for item in self._items.values():
            value = item.serialize() if serialize else item.value
            if not items.get(item.group):
                if not item.name:
                    items[item.group] = value
                else:
                    items[item.group] = {}

            if item.name:
                items[item.group][item.name] = value

        return items

    def save(self):
        # 未 load 即 save 一律拒绝：默认 file 是 CWD 相对路径（config/config.json），
        # 落笔位置随工作目录漂移——测试进程里未加载的 _ui_cfg 被 set(save=True) 触发
        # 时会向 CWD 排泄默认值转储（真机回归：config/ 与 MoonCancer/config 双杂物）。
        # 合法路径必先 load（build_config/load_config），未加载即 save 必为缺陷
        if not self._file_loaded:
            logger.warning(f'Config 未 load 即 save，跳过写盘: {type(self).__name__}')
            return
        self.file.parent.mkdir(parents=True, exist_ok=True)
        with open(self.file, "w", encoding="utf-8") as f:
            json.dump(self.toDict(), f, ensure_ascii=False, indent=4)

    def load(self, file=None, config=None, *, strict=False):
        """ load config

        Parameters
        ----------
        file: str or Path
            the path of json config file

        config: Config
            deprecated, kept for signature compatibility
        strict: bool
            读取失败时抛出异常，供启动前核对配置使用
        """
        if isinstance(file, (str, Path)):
            self.file = Path(file)
            self._file_loaded = True

        try:
            with open(self.file, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            if strict:
                raise
            data = {}

        # map config items'key to item and update the value
        for k, v in data.items():
            if not isinstance(v, dict) and self._items.get(k) is not None:
                self._items[k].deserializeFrom(v)
            elif isinstance(v, dict):
                for key, value in v.items():
                    key = k + "." + key
                    if self._items.get(key) is not None:
                        self._items[key].deserializeFrom(value)
class GUIConfig(QConfig):

    scanInfo = ConfigItem("Info", "ScanInfo",[])
    # tts
    role = OptionsConfigItem("TTS", "Role", {})
    volume = RangeConfigItem("TTS", "Volume", 10, RangeValidator(0, 10))
    rate = RangeConfigItem("TTS", "Rate", 0, RangeValidator(-50, 200))
    atlasEnabled = ConfigItem("TTS", "AtlasEnabled", True, BoolValidator())
    masterName = ConfigItem("TTS", "MasterName", "御主")   # 朗读时替换 [%1]；可填游戏内自定义名
    gender = OptionsConfigItem("TTS", "Gender", "男", OptionsValidator(["男", "女"]))   # 剧本 [&男:女] 分支

    configs = ConfigItem("ConfInfo", "Configs", [])
    currentCfg = ConfigItem("ConfInfo", "CurrentCfg", "default")
    inferenceEngine = OptionsConfigItem("ConfInfo", "InferenceEngine", "onnxruntime", OptionsValidator(['onnxruntime', 'openvino']))
    # main window
    micaEnabled = ConfigItem("MainWindow", "MicaEnabled", is_win11(), BoolValidator())
    closeToTray = ConfigItem("MainWindow", "CloseToTray", True, BoolValidator())
    logDockHeight = RangeConfigItem("MainWindow", "LogDockHeight", 320, RangeValidator(150, 2000))
    dpiScale = OptionsConfigItem(
        "MainWindow", "DpiScale", "Auto", OptionsValidator([1, 1.25, 1.5, 1.75, 2, "Auto"]), restart=True)
    language = OptionsConfigItem(
        "MainWindow", "Language", Language.AUTO, OptionsValidator(Language), LanguageSerializer(), restart=True)
    themeColor = ColorConfigItem("QFluentWidgets", "ThemeColor", '#33a8f6')

    # software update
    checkUpdateAtStartUp = ConfigItem("Update", "CheckUpdateAtStartUp", True, BoolValidator())

    # debug
    debugLog = ConfigItem("Basic", "DebugLog", bool(os.getenv('MC_DEBUG_LOG')), BoolValidator())

    # AI 接入：MCP 服务，默认仅回环，局域网开启后所有请求均需令牌。
    # token 权威存 config/api.json（apiEnable 首次开启时生成 48 位 hex 落盘，
    # apiToken 仅作内存回填展示）；apiIdleResumeMin 为 task/pause 介入暂停后的
    # 空闲自动恢复阈值（分钟，0=关闭）。
    apiLan = ConfigItem("Api", "ApiLan", False, BoolValidator())
    apiEnable = ConfigItem("Api", "ApiEnable", False, BoolValidator())
    apiPort = RangeConfigItem("Api", "ApiPort", 18765, RangeValidator(1, 65535))
    apiToken = ConfigItem("Api", "ApiToken", "")
    apiIdleResumeMin = RangeConfigItem("Api", "ApiIdleResumeMin", 10, RangeValidator(0, 120))
    
    # auto start
    autoStart = ConfigItem("MainWindow", "AutoStart", False, BoolValidator())
    autoStartTask = OptionsConfigItem("MainWindow", "AutoStartTask", "none", OptionsValidator(["none", "kidou", "daily"]))
    autoStartCfg = ConfigItem("MainWindow", "AutoStartCfg", "")
    autoStartDelay = RangeConfigItem("MainWindow", "AutoStartDelay", 10, RangeValidator(0, 120)) 
    # window position
    rememberWindowPosition = ConfigItem("MainWindow", "RememberWindowPosition", False, BoolValidator())
    windowX = ConfigItem("MainWindow", "WindowX", -1)
    windowY = ConfigItem("MainWindow", "WindowY", -1)
    windowScreenName = ConfigItem("MainWindow", "WindowScreenName", "")  # 保存屏幕名称用于多屏幕识别
# 配置根目录：与 main.py 的 chdir 约定对齐——config 与程序包的上一级
# （源码=仓库根，打包=dist 上级）同级，即本文件向上三级；绝对路径不依赖进程
# 工作目录，托盘自启/启动器等 cwd 漂移场景不丢配置
config_dir: str = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'config')

cfgGUI = GUIConfig()
# cfgGUI.themeMode.value = Theme.AUTO
qconfig.load(os.path.join(config_dir, 'gui.json'), cfgGUI)

# 应用调试日志开关（GUI 配置优先，未配置时回退环境变量 MC_DEBUG_LOG）
set_debug_log(cfgGUI.debugLog.value or bool(os.getenv('MC_DEBUG_LOG')))

# cfgGUI 并发写入锁：多任务线程可能同时保存 gui.json
_gui_lock = threading.Lock()


def gui_set(item, value, save=True):
    """线程安全地写入全局 GUI 配置"""
    with _gui_lock:
        cfgGUI.set(item, value, save=save)


def build_config(config_name: str, *, strict=False) -> Config:
    """为指定配置构建独立的 Config 实例（多开用，不触碰全局 UI 配置）"""
    c = Config()
    c.load(os.path.join(config_dir, config_name, 'config.json'), strict=strict)
    return c


# 主线程/UI 使用的全局配置实例（由 load_config 加载当前 tab 的配置）
_ui_cfg = Config()


class _CfgProxy:
    """cfg 代理：任务线程转发到所属上下文的配置快照，其余线程使用全局 UI 配置。

    保持 ``cfg.xxx.value`` / ``cfg.set(cfg.xxx, v)`` 的既有用法不变。"""

    def _target(self) -> Config:
        ctx = get_current_ctx()
        return ctx.cfg if ctx is not None else _ui_cfg

    def __getattr__(self, name):
        return getattr(self._target(), name)

    def __setattr__(self, name, value):
        setattr(self._target(), name, value)


cfg = _CfgProxy()


def get_config_list():
    config_names = cfgGUI.configs.value.copy()
    if os.path.exists(config_dir):
        for item in os.listdir(config_dir):
            if os.path.isdir(os.path.join(config_dir, item)) and item not in config_names:
                config_names.append(item)
    if not config_names:
        config_names = ['default']
    return config_names


def get_current_config():
    return cfgGUI.currentCfg.value


def load_config(set_current_config: str = None):
    """
    加载配置到全局 UI 配置（主线程使用；任务上下文请使用 TaskContext.reload_config）
    """
    config_names = get_config_list()
    current_config = set_current_config if set_current_config else get_current_config()

    # 确保至少有一个默认配置
    if current_config not in config_names:
        config_names.append(current_config)
        newcfg = build_config(current_config)
        newcfg.save()

    cfgGUI.set(cfgGUI.configs, config_names)
    cfgGUI.set(cfgGUI.currentCfg, current_config)

    _ui_cfg.load(os.path.join(config_dir, current_config, 'config.json'))

    signal.fresh_settings.emit()
    logger.debug(f'Load config {current_config}')

    return config_names, current_config


def delete_config(config_name: str):
    """删除指定配置"""
    # 先销毁该配置的任务上下文（停止任务并释放设备；经 hooks 钩子按名查找）
    ctx = get_context_by_name(config_name)
    if ctx is not None:
        ctx.dispose()

    default_config = cfgGUI.currentCfg.defaultValue
    config_names = cfgGUI.configs.value.copy()
    current_config = cfgGUI.currentCfg.value

    if config_name in config_names:
        config_names.remove(config_name)
    if not config_names:
        config_names.append(default_config)
    cfgGUI.set(cfgGUI.configs, config_names)

    if current_config == config_name:
        cfgGUI.set(cfgGUI.currentCfg, config_names[-1])
    config_path = os.path.join(config_dir, config_name)
    if os.path.exists(config_path):
        try:
            import shutil
            shutil.rmtree(config_path)
            logger.info(f'Delete config {config_name}')
        except Exception:
            logger.exception(f'删除目录{config_name}失败: {Exception}')
    return True

def rename_config(old_name: str, new_name: str):
    """重命名配置（目录统一用模块级 config_dir，避免形参遮蔽导致路径分叉）"""
    if new_name in cfgGUI.configs.value:
        return False

    # 先销毁旧名称的任务上下文（停止任务并释放设备；经 hooks 钩子按名查找）
    ctx = get_context_by_name(old_name)
    if ctx is not None:
        ctx.dispose()

    config_names = cfgGUI.configs.value.copy()
    current_config = cfgGUI.currentCfg.value

    if old_name in config_names:
        config_names.remove(old_name)
        config_names.append(new_name)

        if current_config == old_name:
            current_config = new_name

    cfgGUI.set(cfgGUI.configs, config_names)
    cfgGUI.set(cfgGUI.currentCfg, current_config)

    old_path = os.path.join(config_dir, old_name)
    new_path = os.path.join(config_dir, new_name)

    try:
        if os.path.exists(old_path):
            os.rename(old_path, new_path)
            logger.info(f'Rename config {old_name} to {new_name}')
        return True
    except Exception:
            logger.exception(f'重命名目录{old_name}失败: {Exception}')
