# coding:utf-8
from qfluentwidgets import (SettingCardGroup, PushButton, RoundMenu, Action,
                            OptionsSettingCard, SwitchSettingCard,
                            HyperlinkCard, PrimaryPushSettingCard, ComboBoxSettingCard, ExpandLayout, CustomColorSettingCard,
                            setTheme, setThemeColor, InfoBar)
from qfluentwidgets import FluentIcon as FIF
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QWidget, QLabel
from common.const import HELP_URL, FEEDBACK_URL, AUTHOR, VERSION, YEAR, SIMULATORS, REGION
from common.config import cfg, is_win11, cfgGUI
from common.logger import set_debug_log, get_logger
from common.signal import signal
from common.style_sheet import StyleSheet
from .components.combobox_settingcard import ComboPushSettingCard
from .components.push_settingcard import PushSettingCardStr,PushSettingCardStrButton,CfgRangeSettingCard
from .components.autostart_settingcard import AutoStartSettingCard
from .components.api_settingcard import ApiTokenSettingCard
from .components.editablecombo_settingcard import EditableComboSettingCard
from .components.messagebox_custom import MessageComboBox
from .components.draggable_scroll_area import DraggableScrollArea
from .components.info_bar import run_in_background
from scripts.emulator_manager import SimulatorManager, MuMuManager, LDManager
from scripts.task.context import all_contexts, get_or_create_context
from .components.info_bar import Info_Bar, resolve_ui_parent

logger = get_logger("SettingInterface")


def _lan_addresses():
    import ipaddress
    import socket
    import psutil

    active = {name for name, stats in psutil.net_if_stats().items() if stats.isup}
    for name, entries in psutil.net_if_addrs().items():
        for entry in entries:
            if name in active and entry.family == socket.AF_INET:
                ip = ipaddress.ip_address(entry.address)
                if ip.is_private and not (ip.is_loopback or ip.is_link_local or ip.is_unspecified):
                    yield name, entry.address


def _reset_current_config_device():
    """只结束当前选中配置的任务并销毁其设备连接，其他配置不受影响"""
    ctx = get_or_create_context(cfgGUI.currentCfg.value)
    ctx.reset_device()

class SettingInterface(DraggableScrollArea):

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.scrollWidget = QWidget()
        self.expandLayout = ExpandLayout(self.scrollWidget)
        self.settingLabel = QLabel(self.tr("设置"), self)

        self.usersetting = SettingCardGroup(
            self.tr("连接设置"), self.scrollWidget)
        self.simulatordevice = ComboPushSettingCard(
            (cfg.simulatorType,cfg.device),
            FIF.GAME,
            self.tr('模拟器设备'),
            texts=[*SIMULATORS],
            button_text=self.tr('搜索'),
            parent=self.usersetting
        )
        self.server = ComboPushSettingCard(
            (cfg.region,cfg.packageName),
            FIF.GLOBE,
            self.tr('服务器和包名'),
            texts=[*REGION],
            button_text=self.tr('设置'),
            parent=self.usersetting
        )
        self.simulatorFile = PushSettingCardStrButton(
            self.tr('选择'),
            FIF.ALIGNMENT,
            self.tr("模拟器位置"),
            cfg.launchCmdline,
            parent=self.usersetting
        )
        self.simulator = PushSettingCardStr(
            self.tr('修改'),
            FIF.APPLICATION,
            self.tr("模拟器虚拟机进程名称"),
            cfg.vmProcessName,
            parent=self.usersetting
        )
        self.inferenceEngine = ComboBoxSettingCard(
            cfgGUI.inferenceEngine,
            FIF.IOT,
            self.tr('推理引擎'),
            self.tr('设置OCR推理引擎，onnxruntime内存占用少，openvino速度快占用内存多'),
            texts=['onnxruntime', 'openvino'],
            parent=self.usersetting
        )
        self.connectionTimeout = CfgRangeSettingCard(
            cfg.connectionTimeout,
            FIF.DATE_TIME,
            self.tr("连接等待时间（秒）"),
            self.tr("模拟器启动速度慢时可增加等待时间"),
            parent=self.usersetting
        ) 
        
        self.personalGroup = SettingCardGroup(
            self.tr('个性化'), self.scrollWidget)
        
        self.autoStartCard = AutoStartSettingCard(
            FIF.POWER_BUTTON,
            self.tr('开机自启'),
            self.tr('应用随系统启动自动运行，展开可配置启动任务'),
            parent=self.personalGroup
        )
        self.autoStartCard.switchChanged.connect(self.__onAutoStartSwitchChanged)
        
        self.rememberPositionCard = SwitchSettingCard(
            FIF.PIN,
            self.tr('记住窗口位置'),
            self.tr('启动时恢复上次关闭时的窗口位置'),
            configItem=cfgGUI.rememberWindowPosition,
            parent=self.personalGroup
        )
        self.micaCard = SwitchSettingCard(
            FIF.TRANSPARENT,
            self.tr('云母效果'),
            self.tr('窗口和表面显示半透明'),
            cfgGUI.micaEnabled,
            self.personalGroup
        )
        self.closeToTrayCard = SwitchSettingCard(
            FIF.MINIMIZE,
            self.tr('关闭时最小化到托盘'),
            self.tr('关闭窗口后隐藏到托盘继续运行；关闭后点关闭按钮将直接退出'),
            configItem=cfgGUI.closeToTray,
            parent=self.personalGroup
        )
        self.themeCard = OptionsSettingCard(
            cfgGUI.themeMode,
            FIF.BRUSH,
            self.tr('应用主题'),
            self.tr("设置应用主题"),
            texts=[
                self.tr('浅色'), self.tr('深色'),
                self.tr('使用系统设置')
            ],
            parent=self.personalGroup
        )
        self.themeColorCard = CustomColorSettingCard(
            cfgGUI.themeColor,
            FIF.PALETTE,
            self.tr('主题色'),
            self.tr('设置应用主题色'),
            self.personalGroup
        )
        self.zoomCard = OptionsSettingCard(
            cfgGUI.dpiScale,
            FIF.ZOOM,
            self.tr("界面缩放"),
            self.tr("设置界面缩放"),
            texts=[
                "100%", "125%", "150%", "175%", "200%",
                self.tr("使用系统设置")
            ],
            parent=self.personalGroup
        )
        self.languageCard = ComboBoxSettingCard(
            cfgGUI.language,
            FIF.LANGUAGE,
            self.tr('语言'),
            self.tr('设置界面语言'),
            texts=['简体中文', '繁體中文', '日本語', 'English', self.tr('使用系统设置')],
            parent=self.personalGroup
        )

        self.updateSoftwareGroup = SettingCardGroup(
            self.tr("软件更新"), self.scrollWidget)
        self.updateOnStartUpCard = SwitchSettingCard(
            FIF.UPDATE,
            self.tr('应用启动时检查更新'),
            self.tr('检查新版本，发现新功能和修复问题'),
            configItem=cfgGUI.checkUpdateAtStartUp,
            parent=self.updateSoftwareGroup
        )
        self.debugLogCard = SwitchSettingCard(
            FIF.HISTORY,
            self.tr('调试日志'),
            self.tr('在主页终端实时显示全部检测调用及其调用方位置（文件日志始终完整记录，立即生效）'),
            configItem=cfgGUI.debugLog,
            parent=self.updateSoftwareGroup
        )
        self.debugLogCard.checkedChanged.connect(set_debug_log)

        self.apiGroup = SettingCardGroup(self.tr('MCP 服务'), self.scrollWidget)
        self.apiEnableCard = SwitchSettingCard(
            FIF.LINK,
            self.tr('启用 MCP 服务'),
            self.tr('默认仅限本机，免令牌。客户端可修改模拟器启动命令和连接参数'),
            configItem=cfgGUI.apiEnable,
            parent=self.apiGroup
        )
        self.apiLanCard = SwitchSettingCard(
            FIF.CONNECT,
            self.tr('允许局域网访问'),
            self.tr('开启后所有客户端均须提供令牌。HTTP 明文传输，仅在可信网络开启'),
            configItem=cfgGUI.apiLan,
            parent=self.apiGroup
        )
        self.apiPortCard = EditableComboSettingCard(
            cfgGUI.apiPort,
            FIF.CONNECT,
            self.tr('服务地址与端口'),
            self.tr('修改端口后重启 MCP 服务生效'),
            presets=(18765, 28765, 8765, 9000),
            lo=1, hi=65535,
            parent=self.apiGroup
        )
        self.apiCopyButton = PushButton(self.tr('复制地址'), self.apiPortCard)
        layout = self.apiPortCard.hBoxLayout
        layout.insertSpacing(layout.count() - 1, 8)
        layout.insertWidget(layout.count() - 1, self.apiCopyButton, 0, Qt.AlignRight)
        self.apiIdleResumeCard = EditableComboSettingCard(
            cfgGUI.apiIdleResumeMin,
            FIF.PAUSE,
            self.tr('介入后空闲自动恢复（分钟）'),
            self.tr('task_pause 介入暂停任务后，该时长内无 API 请求则自动恢复运行（0 = 关闭）'),
            presets=(5, 10, 30),
            lo=0, hi=120,
            parent=self.apiGroup
        )
        self.apiTokenCard = ApiTokenSettingCard(
            FIF.CERTIFICATE,
            self.tr('局域网访问令牌'),
            parent=self.apiGroup
        )

        self.aboutGroup = SettingCardGroup(self.tr('关于'), self.scrollWidget)
        self.helpCard = HyperlinkCard(
            HELP_URL,
            self.tr('打开帮助页面'),
            FIF.HELP,
            self.tr('帮助'),
            self.tr(
                '发现新功能并学习有关MoonCancer的使用技巧'),
            self.aboutGroup
        )
        self.feedbackCard = PrimaryPushSettingCard(
            self.tr('提供反馈'),
            FIF.FEEDBACK,
            self.tr('提供反馈'),
            self.tr('提供反馈帮助我们改进MoonCancer'),
            self.aboutGroup
        )
        self.aboutCard = PrimaryPushSettingCard(
            self.tr('检查更新'),
            FIF.INFO,
            self.tr('关于'),
            '© ' + self.tr('版权所有') + f" {YEAR}, {AUTHOR}. " +
            self.tr('当前版本') + " " + VERSION,
            self.aboutGroup
        )

        self.__initWidget()

    def __initWidget(self):
        self.resize(1000, 800)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setViewportMargins(0, 80, 0, 20)
        self.setWidget(self.scrollWidget)
        self.setWidgetResizable(True)
        self.setObjectName('settingInterface')

        self.scrollWidget.setObjectName('scrollWidget')
        self.settingLabel.setObjectName('settingLabel')
        StyleSheet.SETTING_INTERFACE.apply(self)

        self.micaCard.setEnabled(is_win11())

        self.__initLayout()
        self.__connectSignalToSlot()

    def __initLayout(self):
        self.settingLabel.move(36, 30)

        self.usersetting.addSettingCard(self.simulatordevice)
        self.usersetting.addSettingCard(self.server)
        self.usersetting.addSettingCard(self.simulatorFile)
        self.usersetting.addSettingCard(self.simulator)
        self.usersetting.addSettingCard(self.inferenceEngine)
        self.usersetting.addSettingCard(self.connectionTimeout)

        self.personalGroup.addSettingCard(self.autoStartCard)
        self.personalGroup.addSettingCard(self.rememberPositionCard)
        self.personalGroup.addSettingCard(self.micaCard)
        self.personalGroup.addSettingCard(self.closeToTrayCard)
        self.personalGroup.addSettingCard(self.themeCard)
        self.personalGroup.addSettingCard(self.themeColorCard)
        self.personalGroup.addSettingCard(self.zoomCard)
        self.personalGroup.addSettingCard(self.languageCard)

        self.updateSoftwareGroup.addSettingCard(self.updateOnStartUpCard)
        self.updateSoftwareGroup.addSettingCard(self.debugLogCard)

        self.apiGroup.addSettingCard(self.apiEnableCard)
        self.apiGroup.addSettingCard(self.apiLanCard)
        self.apiGroup.addSettingCard(self.apiPortCard)
        self.apiGroup.addSettingCard(self.apiIdleResumeCard)
        self.apiGroup.addSettingCard(self.apiTokenCard)

        self.aboutGroup.addSettingCard(self.helpCard)
        self.aboutGroup.addSettingCard(self.feedbackCard)
        self.aboutGroup.addSettingCard(self.aboutCard)

        self.expandLayout.setSpacing(28)
        self.expandLayout.setContentsMargins(36, 10, 36, 0)
        self.expandLayout.addWidget(self.usersetting)
        self.expandLayout.addWidget(self.personalGroup)
        self.expandLayout.addWidget(self.apiGroup)
        self.expandLayout.addWidget(self.updateSoftwareGroup)
        self.expandLayout.addWidget(self.aboutGroup)

    def __showRestartTooltip(self):
        InfoBar.success(
            self.tr('更新成功'),
            self.tr('配置将在应用重启后生效'),
            duration=1500,
            parent=self
        )

    def _run_in_background(self, work, on_done, busy_text):
        """后台线程执行 work()，完成后回主线程回调 on_done(result)；期间显示忙碌提示"""
        run_in_background(self, work, on_done, self.tr('处理中'), busy_text)

    def __onDeviceClicked(self):
        sType = cfg.simulatorType.value
        self._run_in_background(
            lambda: self._scan_devices(sType),
            lambda res: self.__onDeviceScanDone(res, sType),
            self.tr('正在扫描模拟器设备，请稍候…'))

    def __onDeviceScanDone(self, res, sType):
        """扫描完成：失败给出可见错误，成功进入设备选择"""
        if res[0] == 'err':
            Info_Bar.createErrorInfoBar(self, self.tr('扫描设备失败: {0}').format(res[1]))
            return
        self.__pickDevice(res[1][0], res[1][1], sType)

    def _scan_devices(self, sType):
        """扫描设备实例（外部进程调用放后台线程，避免界面冻结）"""
        match sType:
            case "mumu":
                scan = MuMuManager()
                devices = scan.find_instances()
            case "leidian":
                scan = LDManager()
                devices = scan.find_instances(version="9")
            case "leidian14":
                scan = LDManager()
                devices = scan.find_instances(version="14")
            case _:
                scan = SimulatorManager()
                devices = scan.find_adb_addresses()
        return scan, devices

    def __pickDevice(self, scan, devices, sType):
        if not devices:
            Info_Bar.createWarningInfoBar(self,self.tr('未找到设备,使用默认值'))
            # 回退到当前配置的设备，保证选择框仍有可用选项
            devices = [cfg.device.value]
        # 多开：已被其他配置占用的实例标记并禁止选择
        occupied = self._occupied_identifiers(sType)
        box = MessageComboBox(self.tr("选择设备"), devices, parent=resolve_ui_parent())
        if box.exec(): res = box.getText()
        else: return
        if sType == 'other':
            select_id = res[1]
        else:
            select_id = str(res[0])
        if select_id in occupied and occupied[select_id] != cfgGUI.currentCfg.value:
            Info_Bar.createWarningInfoBar(self, self.tr('该设备已被配置 "{0}" 占用').format(occupied[select_id]))
            return
        launchCmdline = ''
        instance = 0
        vm_name = ''
        match sType:
            case "mumu":
                device_info = scan.get_device_info(res[1])
                instance = device_info.get("instance_id", res[0])
                android_version = device_info.get("android_version", "12.0")
                cfg.set(cfg.instanceID, instance)
                device = scan.get_adb_port(instance)# 启动绕过manager, 新版本不支持
                launchCmdline = f'"{scan.manager_path}" control -v {instance} launch'
                sim_type, index, _ = SIMULATORS.get(sType, ("other", 6, ""))
                vm_name = scan.get_vm_process_name(android_version)
            case "leidian":
                instance = res[0]
                cfg.set(cfg.instanceID, instance)
                device = scan.get_adb_port(instance)
                launchCmdline = f'"{scan.manager_path}" launch --index {instance}'
                sim_type, index, vm_name = SIMULATORS.get(sType, ("other", 6, ""))
            case "leidian14":
                instance = res[0]
                cfg.set(cfg.instanceID, instance)
                device = scan.get_adb_port(instance)
                launchCmdline = f'"{scan.manager_path}" launch --index {instance}'
                sim_type, index, vm_name = SIMULATORS.get(sType, ("other", 6, ""))
            case _:
                device = res[1]
                for simulator, cmdlines in scan.cmdline_dict.items():
                    for addr, cmd, ins in cmdlines:
                        if addr == device:
                            launchCmdline = cmd
                            instance = ins
                            sim_type, index, vm_name = SIMULATORS.get(simulator, ("other", 6, ""))
                            break
        cfg.set(cfg.device, device)
        if launchCmdline: cfg.set(cfg.launchCmdline, launchCmdline)
        cfg.set(cfg.instanceID, int(instance))
        if vm_name: cfg.set(cfg.vmProcessName, vm_name)
        # 多开：只重置当前配置的设备连接，其他配置任务不受影响
        _reset_current_config_device()
        signal.fresh_settings.emit()
        return res[1]

    def _occupied_identifiers(self, sType: str) -> dict:
        """收集已被其他任务上下文占用的设备标识
        - mumu/leidian 系：实例ID -> 配置名
        - other：adb 地址 -> 配置名"""
        occupied = {}
        current = cfgGUI.currentCfg.value
        for ctx in all_contexts():
            if ctx.device is None:
                continue
            if ctx.name == current:
                continue
            if sType == 'other':
                addr = getattr(ctx.device.I, 'device', None)
                if addr:
                    occupied[addr] = ctx.name
            elif ctx.cfg.simulatorType.value == sType:
                occupied[str(ctx.cfg.instanceID.value)] = ctx.name
        return occupied

    def __onpackgeClicked(self):
        self._run_in_background(
            self._scan_packages,
            lambda res: self.__pickPackage(res[1][0], res[1][1]),
            self.tr('正在搜索包名，请稍候…'))

    def _scan_packages(self):
        """搜索已安装包名（外部进程调用放后台线程，避免界面冻结）"""
        from scripts.device.controller import emulator_running
        running = emulator_running(cfg)
        pakages = []
        if running:
            pakages = SimulatorManager().find_packages(cfg.simulatorType.value, cfg.instanceID.value, cfg.device.value)
        return running, pakages

    def __pickPackage(self, running, pakages):
        name = ['com.aniplex.fategrandorder'] if cfg.region.value == 'JP' else [cfg.packageName.defaultValue]
        if not running:
            Info_Bar.createWarningInfoBar(self,self.tr('模拟器未运行, 使用默认配置'))
        elif not pakages:
            Info_Bar.createWarningInfoBar(self,self.tr('未找到包名, 使用默认配置'))
        else:
            name = pakages
        box = MessageComboBox(self.tr("选择或修改包名"), name, parent=resolve_ui_parent())
        if box.exec(): res = box.getText()
        else: return
        cfg.set(cfg.packageName,res[1])
        self.server.setContent(cfg.packageName.value)
        _reset_current_config_device()
        
    def _refreshApiAddress(self):
        from api.server import api_port
        port = api_port()
        hosts = list(_lan_addresses()) if cfgGUI.apiLan.value else [('', '127.0.0.1')]
        urls = [(name, f'http://{host}:{port}/mcp') for name, host in hosts]
        if len(urls) == 1:
            content = urls[0][1]
        elif urls:
            content = self.tr('点击复制地址选择网卡')
        else:
            content = self.tr('未检测到局域网 IPv4 地址')
        if port != cfgGUI.apiPort.value:
            content += self.tr('（新端口重启服务后生效）')
        self.apiPortCard.setContent(content)
        return urls

    def _copyApiAddress(self):
        def copy(url):
            QApplication.clipboard().setText(url)
            InfoBar.success(self.tr('已复制地址'), url, duration=2000, parent=self)

        urls = self._refreshApiAddress()
        if len(urls) == 1:
            copy(urls[0][1])
        elif urls:
            button = self.apiCopyButton
            menu = RoundMenu(parent=button)
            menu.closedSignal.connect(menu.deleteLater)
            for name, url in urls:
                menu.addAction(Action(FIF.LINK, f'{name}  {url}', menu, triggered=lambda _, u=url: copy(u)))
            menu.exec(button.mapToGlobal(button.rect().bottomLeft()))

    def __onApiLanChanged(self, lan: bool):
        self.apiTokenCard.setEnabled(lan)
        if self.apiEnableCard.isChecked():
            self.__onApiEnableChanged(True, restart=True)
        else:
            self._refreshApiAddress()

    def __onApiEnableChanged(self, checked: bool, restart=False):
        if not self.apiEnableCard.isEnabled():
            return
        self.apiEnableCard.setEnabled(False)
        self.apiLanCard.setEnabled(False)
        self.apiPortCard.setEnabled(False)
        self.apiTokenCard.setEnabled(False)

        def switch():
            from api.server import start_server, stop_server
            if restart or not checked:
                stop_server()
            if checked and not start_server():
                raise RuntimeError('MCP 服务未启动')

        self._run_in_background(switch, lambda res: self.__onApiSwitched(checked, res),
                                self.tr('正在切换 MCP 服务，请稍候…'))

    def __onApiSwitched(self, checked, result):
        self.apiEnableCard.setEnabled(True)
        self.apiLanCard.setEnabled(True)
        self.apiPortCard.setEnabled(True)
        self.apiTokenCard.setEnabled(cfgGUI.apiLan.value)
        self._refreshApiAddress()
        status, detail = result
        if status != 'ok':
            InfoBar.warning(
                self.tr('MCP 服务'),
                self.tr('服务切换失败，请稍后重试: {0}').format(str(detail)[:120]),
                duration=5000,
                parent=self
            )
            return
        if checked:
            # 首次开启已在启动前生成 token（auth.ensure_api_config），刷新掩码显示
            self.apiTokenCard.refresh()
            InfoBar.success(
                self.tr('已开启'),
                self.apiPortCard.contentLabel.text(),
                duration=3000,
                parent=self
            )
        else:
            InfoBar.success(
                self.tr('已关闭'),
                self.tr('MCP 服务已停止'),
                duration=2000,
                parent=self
            )

    def __onAutoStartSwitchChanged(self, checked: bool):
        from common.auto_start import set_auto_start
        task = cfgGUI.autoStartTask.value if checked else None
        success = set_auto_start(checked, task)
        if success:
            if checked:
                InfoBar.success(
                    self.tr('已启用'),
                    self.tr('应用将随系统启动自动运行'),
                    duration=1500,
                    parent=self
                )
            else:
                InfoBar.success(
                    self.tr('已禁用'),
                    self.tr('应用不会随系统启动自动运行'),
                    duration=1500,
                    parent=self
                )
        else:
            InfoBar.error(
                self.tr('操作失败'),
                self.tr('无法修改开机自启设置'),
                duration=3000,
                parent=self
            )

    def __onInferenceEngineChanged(self):
        def work():
            from scripts.detect.ocr import ocr
            # OCR 引擎为全局共享，切换时停止所有配置的任务并重置设备
            for ctx in all_contexts():
                ctx.reset_device()
            ocr.reset_engine()
            ocr.init(cfgGUI.inferenceEngine.value)
        self._run_in_background(work, lambda res: None, self.tr('正在切换推理引擎，请稍候…'))

    def __connectSignalToSlot(self):
        cfgGUI.appRestartSig.connect(self.__showRestartTooltip)
        signal.fresh_settings.connect(self.__freshUserSetting)
        self.simulatordevice.clicked.connect(self.__onDeviceClicked)
        self.server.clicked.connect(self.__onpackgeClicked)

        self.themeCard.optionChanged.connect(lambda ci: setTheme(ci.value))
        self.themeColorCard.colorChanged.connect(lambda c: setThemeColor(c))
        self.micaCard.checkedChanged.connect(signal.micaEnableChanged)
        self.inferenceEngine.comboBox.currentIndexChanged.connect(self.__onInferenceEngineChanged)
        self.apiTokenCard.setEnabled(cfgGUI.apiLan.value)
        self._refreshApiAddress()
        self.apiCopyButton.clicked.connect(self._copyApiAddress)
        self.apiPortCard.valueChanged.connect(self._refreshApiAddress)
        self.apiLanCard.checkedChanged.connect(self.__onApiLanChanged)
        self.apiEnableCard.checkedChanged.connect(self.__onApiEnableChanged)

        self.feedbackCard.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(FEEDBACK_URL)))
        from scripts.update import check_update
        self.aboutCard.clicked.connect(lambda:check_update(True))
        
    def __freshUserSetting(self):
        self.simulatordevice.setCurrentValue(cfg.simulatorType.value,cfg.device.value)
        self.server.setCurrentValue(cfg.region.value,cfg.packageName.value)
        self.simulatorFile.setContent(cfg.launchCmdline.value)
        self.simulator.setContent(cfg.vmProcessName.value)
        self.connectionTimeout.setValue(cfg.connectionTimeout.value)


