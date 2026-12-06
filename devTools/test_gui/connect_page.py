# coding: utf-8
"""页面1：连接测试 —— 连接设置(复用主程序卡片)、实时画面、坐标测量、
KEYMAP 预设标记、触摸测试(填参数运行)、日志面板"""
import threading
import time

import numpy as np
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QVBoxLayout, QGridLayout)
from qfluentwidgets import (BodyLabel, StrongBodyLabel, PushButton, PrimaryPushButton,
                            ComboBox, CompactSpinBox, CompactDoubleSpinBox, CheckBox,
                            SwitchButton, LineEdit, TextBrowser, CardWidget, InfoBar,
                            FluentIcon as FIF)
from qfluentwidgets import ComboBoxSettingCard, SettingCardGroup

from common.config import cfg, cfgGUI, get_config_list, load_config
from common.signal import signal
from common.const import SIMULATORS, REGION
from view.components.combobox_settingcard import ComboPushSettingCard
from view.components.push_settingcard import PushSettingCardStr, PushSettingCardStrButton, CfgRangeSettingCard
from view.components.messagebox_custom import MessageComboBox

from devTools.test_gui.components import (ImageCanvas, FilterComboBox, make_left_panel,
                                          make_splitter)
from devTools.test_gui.context import TestContext

# KEYMAP 按键的可读名称
VK_NAMES = {
    0x70: 'F1', 0x71: 'F2', 0x72: 'F3', 0x73: 'F4', 0x74: 'F5', 0x75: 'F6',
    0x76: 'F7', 0x77: 'F8', 0x78: 'F9', 0x79: 'F10',
    0x08: 'BackSpace', 0xBB: '=', 0xDC: '\\', 0xBA: ';', 0xDE: "'",
    0xBC: ',', 0xBE: '.', 0xBF: '/', 0x1B: 'Esc', 0x20: 'Space',
    0x25: '←', 0x26: '↑', 0x27: '→', 0x28: '↓',
    0x64: 'NUM4', 0x65: 'NUM5', 0x66: 'NUM6', 0x67: 'NUM7', 0x68: 'NUM8', 0x69: 'NUM9',
}


def key_label(key):
    """KEYMAP 键名转可读标签：\x70 等控制字符是 VK 码，优先查 VK 表"""
    o = ord(key) if len(key) == 1 else None
    if o is not None and o in VK_NAMES:
        return VK_NAMES[o]
    if o is not None and (key.isalnum() or key == ' '):
        return 'Space' if key == ' ' else key
    return f'0x{o:02X}' if o is not None else repr(key)


def keymap_markers():
    """KEYMAP 全部按键 -> 画布标记 (label, rx, ry)"""
    from common.const import KEYMAP
    return [(key_label(k), x, y) for k, (x, y) in KEYMAP.items()]


class ConnectPage(QWidget):
    _scan_done = Signal(str, object, list)   # sType, scan对象, 设备列表
    _connect_done = Signal(bool)
    _status_text = Signal(str)               # 后台状态轮询 -> GUI 文本

    def __init__(self, ctx: TestContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName('connectPage')
        self._connecting = False
        self._refreshing = False
        self._scanning = False

        self._init_left()
        self._init_right()
        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        splitter = make_splitter()
        splitter.addWidget(self._left_scroll)
        splitter.addWidget(self._right_frame)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([520, 800])
        root.addWidget(splitter)

        self._scan_done.connect(self._show_device_dialog)
        self._connect_done.connect(self._on_connect_done)
        self._status_text.connect(self._apply_status_text)
        ctx.log_line.connect(self._append_log)
        ctx.connected_changed.connect(self._on_connected_changed)
        ctx.frame_received.connect(self._on_live_frame)
        ctx.code_refreshed.connect(lambda ok: self.btn_refresh.setEnabled(True))

        # 状态轮询放后台线程：isRunning/isInGame 会起 ldconsole/ld.exe 子进程，
        # 在 GUI 线程执行会阻塞画面重绘(表现为实时画面周期性卡顿)
        threading.Thread(target=self._status_loop, daemon=True, name='TestGUIStatus').start()
        self._append_log('提示: 按住 Ctrl 单击画面打印坐标，Ctrl+拖拽框选识别区域(同步到识别/自定义页)')

    # ------------------------------------------------------------------
    def _init_left(self):
        left = QWidget()
        lay = QVBoxLayout(left)
        lay.setContentsMargins(0, 8, 10, 16)
        lay.setSpacing(12)

        # --- 配置切换(读取 config/ 下现有配置) ---
        cfg_card = CardWidget(left)
        cfg_lay = QHBoxLayout(cfg_card)
        cfg_lay.setContentsMargins(14, 10, 14, 10)
        cfg_lay.setSpacing(8)
        cfg_lay.addWidget(StrongBodyLabel('配置'))
        self.config_combo = ComboBox(cfg_card)
        self.config_combo.addItems(get_config_list())
        self.config_combo.setCurrentText(str(cfgGUI.get(cfgGUI.currentCfg)))
        self.config_combo.setToolTip('切换 config/ 目录下的现有配置，切换后断开当前连接')
        self.config_combo.currentIndexChanged.connect(self._on_config_changed)
        cfg_lay.addWidget(self.config_combo, 1)
        self.btn_cfg_reload = PushButton('刷新', cfg_card)
        self.btn_cfg_reload.setToolTip('重新读取配置列表')
        self.btn_cfg_reload.clicked.connect(self._reload_config_combo)
        cfg_lay.addWidget(self.btn_cfg_reload)
        lay.addWidget(cfg_card)

        # --- 连接设置(与主程序设置互通) ---
        group = SettingCardGroup('连接设置', left)
        self.simulatordevice = ComboPushSettingCard(
            (cfg.simulatorType, cfg.device), FIF.GAME, '模拟器设备',
            texts=[*SIMULATORS], button_text='搜索', parent=group)
        self.simulatordevice.clicked.connect(self._on_device_clicked)
        self.server = ComboPushSettingCard(
            (cfg.region, cfg.packageName), FIF.GLOBE, '服务器和包名',
            texts=[*REGION], button_text='设置', parent=group)
        self.server.clicked.connect(self._on_package_clicked)
        self.simulatorFile = PushSettingCardStrButton(
            '选择', FIF.ALIGNMENT, '模拟器位置', cfg.launchCmdline, parent=group)
        self.simulator = PushSettingCardStr(
            '修改', FIF.APPLICATION, '模拟器虚拟机进程名称', cfg.vmProcessName, parent=group)
        self.inferenceEngine = ComboBoxSettingCard(
            cfgGUI.inferenceEngine, FIF.IOT, '推理引擎',
            '设置OCR推理引擎(与主程序一致)', texts=['onnxruntime', 'openvino'], parent=group)
        self.inferenceEngine.comboBox.currentIndexChanged.connect(self._on_engine_changed)
        self.connectionTimeout = CfgRangeSettingCard(
            cfg.connectionTimeout, FIF.DATE_TIME, '连接等待时间（秒）', '', parent=group)
        for card in (self.simulatordevice, self.server, self.simulatorFile,
                     self.simulator, self.inferenceEngine, self.connectionTimeout):
            group.addSettingCard(card)
        lay.addWidget(group)

        signal.fresh_settings.connect(self._fresh_settings)

        # --- 连接控制 ---
        conn_card = CardWidget(left)
        conn_lay = QVBoxLayout(conn_card)
        conn_lay.setContentsMargins(14, 10, 14, 10)
        conn_lay.setSpacing(6)
        conn_lay.addWidget(StrongBodyLabel('连接', conn_card))
        self.skipCEBox = CheckBox('跳过 CheatEngine 直连(仅截图/触摸，不校验 pymem)', conn_card)
        self.autoRefreshBox = CheckBox('连接前自动刷新代码(热重载)', conn_card)
        btn_row = QHBoxLayout()
        self.btn_connect = PrimaryPushButton('连接', conn_card)
        self.btn_connect.clicked.connect(self._on_connect)
        self.btn_disconnect = PushButton('断开', conn_card)
        self.btn_disconnect.clicked.connect(lambda: self.ctx.disconnect())
        self.btn_refresh = PushButton(FIF.SYNC, '刷新代码 (F5)', conn_card)
        self.btn_refresh.clicked.connect(self.refresh_code)
        btn_row.addWidget(self.btn_connect, 1)
        btn_row.addWidget(self.btn_disconnect)
        btn_row.addWidget(self.btn_refresh)
        conn_lay.addWidget(self.skipCEBox)
        conn_lay.addWidget(self.autoRefreshBox)
        conn_lay.addLayout(btn_row)
        self.status_label = BodyLabel('状态: 未连接', conn_card)
        conn_lay.addWidget(self.status_label)
        lay.addWidget(conn_card)

        # --- 实时画面 ---
        live_card = CardWidget(left)
        live_lay = QGridLayout(live_card)
        live_lay.setContentsMargins(14, 10, 14, 10)
        live_lay.setHorizontalSpacing(8)
        live_lay.setVerticalSpacing(6)
        live_lay.addWidget(StrongBodyLabel('实时画面'), 0, 0, 1, 3)
        self.live_switch = SwitchButton('开启', live_card)
        self.live_switch.checkedChanged.connect(self._on_live_switch)
        live_lay.addWidget(self.live_switch, 1, 0)
        live_lay.addWidget(BodyLabel('帧率(FPS)'), 1, 1)
        self.fps_combo = ComboBox(live_card)
        self.fps_combo.addItems(['1', '2', '3', '5', '10', '15', '20', '30'])
        self.fps_combo.setCurrentIndex(2)
        self.fps_combo.setToolTip('实时画面的截图帧率，过高会增加模拟器负担')
        self.fps_combo.currentIndexChanged.connect(self._on_fps_changed)
        live_lay.addWidget(self.fps_combo, 1, 2)
        self.marker_switch = SwitchButton('KEYMAP 标记', live_card)
        self.marker_switch.checkedChanged.connect(self._on_marker_switch)
        live_lay.addWidget(self.marker_switch, 3, 0, 1, 2)
        self.btn_keymap_refresh = PushButton('重载标记', live_card)
        self.btn_keymap_refresh.setToolTip('热刷新代码后重读 KEYMAP')
        self.btn_keymap_refresh.clicked.connect(self._reload_markers)
        live_lay.addWidget(self.btn_keymap_refresh, 3, 2)
        lay.addWidget(live_card)

        # --- 触摸测试 ---
        touch_card = CardWidget(left)
        t = QGridLayout(touch_card)
        t.setContentsMargins(14, 10, 14, 10)
        t.setHorizontalSpacing(6)
        t.setVerticalSpacing(6)
        t.addWidget(StrongBodyLabel('触摸测试(填参数直接运行)'), 0, 0, 1, 5)

        self.touch_mode = ComboBox(touch_card)
        self.touch_mode.addItems(['相对(0~1)', '像素'])
        self.touch_mode.setMaximumWidth(92)
        self.touch_edit = LineEdit(touch_card)
        self.touch_edit.setText('0.5, 0.5')
        self.touch_edit.setPlaceholderText('x, y')
        self.touch_edit.setClearButtonEnabled(True)
        self.twait = CompactSpinBox(touch_card); self.twait.setRange(0, 60000); self.twait.setValue(0); self.twait.setFixedWidth(88)
        self.twait.setToolTip('点击后等待(毫秒)')
        t.addWidget(BodyLabel('点击'), 1, 0)
        t.addWidget(self.touch_mode, 1, 1)
        t.addWidget(self.touch_edit, 1, 2, 1, 2)
        t.addWidget(BodyLabel('等待ms'), 2, 0)
        t.addWidget(self.twait, 2, 1)
        self.btn_touch = PrimaryPushButton('运行', touch_card)
        self.btn_touch.clicked.connect(self._run_touch)
        t.addWidget(self.btn_touch, 2, 2, 1, 2)

        self.swipe_edit = LineEdit(touch_card)
        self.swipe_edit.setText('0.3, 0.5, 0.7, 0.5')
        self.swipe_edit.setPlaceholderText('x1, y1, x2, y2')
        self.swipe_edit.setClearButtonEnabled(True)
        t.addWidget(BodyLabel('滑动'), 3, 0)
        t.addWidget(self.swipe_edit, 3, 1, 1, 3)
        self.sdur = CompactDoubleSpinBox(touch_card); self.sdur.setRange(0.05, 10); self.sdur.setSingleStep(0.1); self.sdur.setValue(0.8); self.sdur.setFixedWidth(78)
        self.ssteps = CompactSpinBox(touch_card); self.ssteps.setRange(1, 100); self.ssteps.setValue(5); self.ssteps.setFixedWidth(66)
        t.addWidget(BodyLabel('时长s'), 4, 0); t.addWidget(self.sdur, 4, 1)
        t.addWidget(BodyLabel('步数'), 4, 2); t.addWidget(self.ssteps, 4, 3)
        self.btn_swipe = PrimaryPushButton('运行', touch_card)
        self.btn_swipe.clicked.connect(self._run_swipe)
        t.addWidget(self.btn_swipe, 4, 4)

        self.key_combo = FilterComboBox(touch_card)
        self._reload_key_combo()
        self.kwait = CompactSpinBox(touch_card); self.kwait.setRange(0, 60000); self.kwait.setValue(0); self.kwait.setFixedWidth(88)
        t.addWidget(BodyLabel('按键'), 5, 0)
        t.addWidget(self.key_combo, 5, 1, 1, 3)
        t.addWidget(BodyLabel('等待ms'), 6, 0)
        t.addWidget(self.kwait, 6, 1)
        self.btn_press = PrimaryPushButton('运行', touch_card)
        self.btn_press.clicked.connect(self._run_press)
        t.addWidget(self.btn_press, 6, 2, 1, 2)
        lay.addWidget(touch_card)
        lay.addStretch(1)

        self._left_scroll = make_left_panel(left, 440)

    def _init_right(self):
        self._right_frame = QWidget()
        right = QVBoxLayout(self._right_frame)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(6)
        hint = BodyLabel('Ctrl+单击=打印坐标 Ctrl+拖拽=框选区域 | 滚轮缩放 右键拖拽平移 双击复位')
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        right.addWidget(hint)
        # 画面/日志纵向分割(可拖动)
        vsplitter = make_splitter(Qt.Orientation.Vertical)
        self.canvas = ImageCanvas(self._right_frame)
        self.canvas.clicked.connect(self._on_canvas_click)
        self.canvas.rect_selected.connect(self._on_canvas_rect)
        vsplitter.addWidget(self.canvas)
        # 日志(画面下方)
        self.log_browser = TextBrowser(self._right_frame)
        self.log_browser.setMinimumHeight(80)
        self.log_browser.setReadOnly(True)
        vsplitter.addWidget(self.log_browser)
        vsplitter.setStretchFactor(0, 1)
        vsplitter.setStretchFactor(1, 0)
        vsplitter.setSizes([620, 160])
        right.addWidget(vsplitter, 1)

    # ------------------------------------------------------------------
    def _append_log(self, msg):
        self.log_browser.append(f'[{time.strftime("%H:%M:%S")}] {msg}')

    def _fresh_settings(self):
        self.simulatordevice.setCurrentValue(cfg.simulatorType.value, cfg.device.value)
        self.server.setCurrentValue(cfg.region.value, cfg.packageName.value)
        self.simulatorFile.setContent(cfg.launchCmdline.value)
        self.simulator.setContent(cfg.vmProcessName.value)
        self.connectionTimeout.setValue(cfg.connectionTimeout.value)

    # ---------------- 配置切换 ----------------
    def _on_engine_changed(self):
        """推理引擎切换后重载 OCR 引擎(仅当已初始化)"""
        def f():
            try:
                from scripts.detect.ocr import ocr
                from common.config import cfgGUI
                if getattr(ocr, '_engine', None) is None:
                    return
                ocr.reset_engine()
                ocr.init(cfgGUI.inferenceEngine.value)
                self.ctx.log(f'OCR 引擎已切换为 {cfgGUI.inferenceEngine.value}')
            except Exception as e:
                self.ctx.notify_error('OCR 引擎切换失败', e, tb_limit=4)
        threading.Thread(target=f, daemon=True, name='TestGUIEngine').start()

    def _reload_config_combo(self):
        names = get_config_list()
        current = str(cfgGUI.get(cfgGUI.currentCfg))
        self.config_combo.blockSignals(True)
        self.config_combo.clear()
        self.config_combo.addItems(names)
        self.config_combo.setCurrentText(current)
        self.config_combo.blockSignals(False)

    def _on_config_changed(self):
        name = self.config_combo.currentText()
        if not name or name == str(cfgGUI.get(cfgGUI.currentCfg)):
            return
        # 切换前取旧配置的 ctx：load_config 会改 currentCfg，断开时
        # resolve_ui_ctx 解析到的将是新配置，旧配置的设备连接会滞留
        from scripts.task.context import resolve_ui_ctx
        old_ctx = resolve_ui_ctx()
        try:
            load_config(name)
        except Exception:
            self.ctx.notify_error('切换配置失败', tb_limit=4)
            self._reload_config_combo()
            return
        # 配置里的设备参数已变化，断开旧连接
        self.ctx.disconnect()
        try:
            old_ctx.device = None
            old_ctx.reset_device(wait=False, timeout=0)
        except Exception:
            pass
        self.ctx.log(f'已切换配置: {name} (旧连接已断开，请重新连接)')

    # ---------------- 连接 ----------------
    def _on_connect(self):
        if self._connecting:
            InfoBar.warning('正在连接', '请等待当前连接结束(可先点"断开"中断卡住的连接)',
                            duration=2000, parent=self)
            return
        self._connecting = True
        self.btn_connect.setEnabled(False)
        self.btn_connect.setText('连接中...')
        threading.Thread(target=self._connect_worker, daemon=True, name='TestGUIConnect').start()

    def _connect_worker(self):
        ok = False
        try:
            ok = self.ctx.connect(skip_ce=self.skipCEBox.isChecked(),
                                  auto_refresh=self.autoRefreshBox.isChecked())
        except Exception:
            self.ctx.notify_error('连接线程异常', tb_limit=4)
        finally:
            self._connect_done.emit(ok)

    def _on_connect_done(self, ok):
        self._connecting = False
        self.btn_connect.setEnabled(True)
        self.btn_connect.setText('连接')
        if ok and self.live_switch.isChecked():
            self.ctx.start_live(1.0 / self._fps())

    def _on_connected_changed(self, connected):
        if not connected:
            self.canvas.set_show_markers(False)
            self.marker_switch.setChecked(False)

    def _status_loop(self):
        """后台轮询设备状态(每 3 秒)，子进程调用不占用 GUI 线程"""
        while True:
            time.sleep(3.0)
            if not self.ctx.device:
                text = '状态: 未连接'
            else:
                parts = ['状态: 已连接']
                for name, fn in (('模拟器运行', 'isRunning'), ('游戏内', 'isInGame')):
                    try:
                        v = getattr(self.ctx.device, fn)
                        v = v() if callable(v) else v
                        parts.append(f'{name}: {"✓" if v else "✗"}')
                    except Exception:
                        parts.append(f'{name}: ?')
                text = ' | '.join(parts)
            self._status_text.emit(text)

    def _apply_status_text(self, text):
        if text != self.status_label.text():
            self.status_label.setText(text)

    # ---------------- 设备搜索(与主程序 setting_interface 逻辑一致) ----------------
    def _on_device_clicked(self):
        if self._scanning:
            InfoBar.warning('正在扫描', '请等待当前扫描完成', duration=1500, parent=self)
            return
        self._scanning = True
        threading.Thread(target=self._scan_worker, daemon=True, name='TestGUIScan').start()

    def _scan_worker(self):
        from scripts.emulator_manager import SimulatorManager, MuMuManager, LDManager
        sType = cfg.simulatorType.value
        scan, devices = None, []
        try:
            match sType:
                case "mumu":
                    scan = MuMuManager()
                    devices = list(scan.find_instances() or [])
                case "leidian":
                    scan = LDManager()
                    devices = list(scan.find_instances(version="9") or [])
                case "leidian14":
                    scan = LDManager()
                    devices = list(scan.find_instances(version="14") or [])
                case _:
                    scan = SimulatorManager()
                    devices = list(scan.find_adb_addresses() or [])
        except Exception:
            self.ctx.notify_error('扫描模拟器失败', tb_limit=4)
        finally:
            self._scan_done.emit(sType, scan, devices)

    def _show_device_dialog(self, sType, scan, devices):
        self._scanning = False
        if scan is None:
            InfoBar.error('扫描失败', '详见日志面板', duration=3000, parent=self)
            return
        if not devices:
            InfoBar.warning('未找到设备', f'{sType} 未扫描到任何设备', duration=2500, parent=self)
            return
        box = MessageComboBox('选择设备', devices)
        if not box.exec():
            return
        res = box.getText()
        launchCmdline = ''
        instance = 0
        vm_name = ''
        device = None
        try:
            match sType:
                case "mumu":
                    device_info = scan.get_device_info(res[1])
                    instance = device_info.get("instance_id", res[0])
                    android_version = device_info.get("android_version", "12.0")
                    cfg.set(cfg.instanceID, instance)
                    device = scan.get_adb_port(instance)
                    launchCmdline = f'"{scan.manager_path}" control -v {instance} launch'
                    _, _, _ = SIMULATORS.get(sType, ("other", 6, ""))
                    vm_name = scan.get_vm_process_name(android_version)
                case "leidian" | "leidian14":
                    instance = res[0]
                    cfg.set(cfg.instanceID, instance)
                    device = scan.get_adb_port(instance)
                    launchCmdline = f'"{scan.manager_path}" launch --index {instance}'
                    _, _, vm_name = SIMULATORS.get(sType, ("other", 6, ""))
                case _:
                    device = res[1]
                    for simulator, cmdlines in scan.cmdline_dict.items():
                        for addr, cmd, ins in cmdlines:
                            if addr == device:
                                launchCmdline = cmd
                                instance = ins if ins not in (None, '') else 0
                                _, _, vm_name = SIMULATORS.get(simulator, ("other", 6, ""))
                                break
            cfg.set(cfg.device, device)
            if launchCmdline:
                cfg.set(cfg.launchCmdline, launchCmdline)
            cfg.set(cfg.instanceID, int(instance))
            if vm_name:
                cfg.set(cfg.vmProcessName, vm_name)
            from scripts.device.controller import Device
            Device.reset_all()
            signal.fresh_settings.emit()
            self.ctx.log(f'已选择设备: {device} (实例 {instance})')
        except Exception:
            self.ctx.notify_error('应用设备配置失败', tb_limit=4)

    def _on_package_clicked(self):
        try:
            name = ['com.aniplex.fategrandorder'] if cfg.region.value == 'JP' else [cfg.packageName.defaultValue]
            if self.ctx.device and self.ctx.device.isRunning():
                from scripts.emulator_manager import SimulatorManager
                pakages = SimulatorManager().find_packages(
                    cfg.simulatorType.value, cfg.instanceID.value, cfg.device.value)
                if not pakages:
                    InfoBar.warning('未找到包名', '使用默认配置', duration=2000, parent=self)
                else:
                    name = pakages
            else:
                InfoBar.warning('模拟器未运行', '使用默认配置', duration=2000, parent=self)
            box = MessageComboBox('选择或修改包名', name)
            if not box.exec():
                return
            res = box.getText()
            cfg.set(cfg.packageName, res[1])
            self.server.setContent(cfg.packageName.value)
            from scripts.device.controller import Device
            Device.reset_all()
            self.ctx.log(f'包名已设置为 {res[1]}')
        except Exception as e:
            self.ctx.log(f'搜索包名失败: {e!r}')

    # ---------------- 热刷新 ----------------
    def refresh_code(self):
        if self._refreshing:
            InfoBar.warning('正在刷新', '请等待当前热刷新结束', duration=1500, parent=self)
            return
        self._refreshing = True
        self.btn_refresh.setEnabled(False)
        self.ctx.log('刷新代码(热重载)...')
        threading.Thread(target=self._refresh_worker, daemon=True, name='TestGUIRefresh').start()

    def _refresh_worker(self):
        from devTools.test_gui.hotreload import reload_modules, clear_device_pools
        ok = False
        try:
            self.ctx.stop_live()
            self.ctx.disconnect(quiet=True)
            results = reload_modules(self.ctx.log)
            clear_device_pools(self.ctx.log)
            fails = [r for r in results if str(r[1]).startswith('FAIL')]
            ok = not fails
            for name, status in results:
                self.ctx.log(f'  重载 {name}: {status if status != "OK" else "OK"}')
            self.ctx.update_injection()
        except Exception:
            self.ctx.notify_error('刷新代码异常', tb_limit=6)
        finally:
            # 无论是否异常都恢复按钮(经信号回 GUI 线程)
            self._refreshing = False
            self.ctx.code_refreshed.emit(ok)

    # ---------------- 实时画面 ----------------
    def _fps(self):
        try:
            return float(self.fps_combo.currentText())
        except (ValueError, TypeError):
            return 3.0

    def _on_fps_changed(self):
        """切换帧率立即生效(实时循环每帧读取 live_interval)"""
        self.ctx.live_interval = 1.0 / self._fps()
        if self.live_switch.isChecked():
            self.ctx.log(f'帧率已切换为 {self._fps():.0f} FPS(即时生效)')

    def _on_live_frame(self, frame):
        if frame is None or not isinstance(frame, np.ndarray):
            return
        self.canvas.set_frame(frame, self.ctx.is_rgb())
        fps = self.ctx.live_fps
        self.canvas.overlay_text = f'实时 {fps:.1f} FPS' if fps > 0 else '实时'

    def _on_live_switch(self, checked):
        if checked:
            self.ctx.start_live(1.0 / self._fps())
        else:
            self.ctx.stop_live()
            self.ctx.live_fps = 0.0
            self.canvas.overlay_text = ''
            self.ctx.log('实时画面已关闭')

    def _on_marker_switch(self, checked):
        if checked:
            self.canvas.set_markers(keymap_markers())
        self.canvas.set_show_markers(checked)

    def _reload_markers(self):
        self.canvas.set_markers(keymap_markers())
        self.ctx.log(f'KEYMAP 标记已重载({len(self.canvas._markers)} 个)')

    def _reload_key_combo(self):
        from common.const import KEYMAP
        labels = [f'{key_label(k)}' for k in KEYMAP]
        payloads = {key_label(k): k for k in KEYMAP}
        self.key_combo.set_items(labels, payloads)

    # ---------------- 画布交互 ----------------
    def _on_canvas_click(self, info):
        px, rel, raw = info['px'], info['rel'], info['raw']
        self._append_log(f'点击坐标: 1280x720({px[0]}, {px[1]})  '
                         f'相对({rel[0]:.4f}, {rel[1]:.4f})  原始({raw[0]}, {raw[1]})')

    def _on_canvas_rect(self, rect):
        fx1, fy1, fx2, fy2 = rect
        self._append_log(f'框选区域(相对): ({fx1:.4f}, {fy1:.4f}, {fx2:.4f}, {fy2:.4f})')
        self.ctx.rect_selected.emit(rect)

    # ---------------- 触摸测试 ----------------
    def _need_device(self):
        if not self.ctx.device:
            InfoBar.warning('未连接', '请先连接设备', duration=1500, parent=self)
            return False
        return True

    def _touch_pos(self):
        """解析点击坐标文本 -> (x, y)，相对模式传浮点，像素模式传整数"""
        from devTools.test_gui.components import parse_numbers
        vals = parse_numbers(self.touch_edit.text(), 2)
        if self.touch_mode.currentIndex() == 0:
            return (vals[0], vals[1])
        return (int(vals[0]), int(vals[1]))

    def _run_touch(self):
        if not self._need_device():
            return
        try:
            pos, wait = self._touch_pos(), self.twait.value()
        except ValueError as e:
            InfoBar.warning('坐标无效', str(e), duration=2500, parent=self)
            return
        device = self.ctx.device
        def f():
            try:
                r = device.touch(pos, wait)
                self.ctx.log(f'touch({pos}, {wait}) -> {r}')
            except Exception as e:
                self.ctx.alert('error', '触摸测试失败', repr(e))
        threading.Thread(target=f, daemon=True, name='TestGUITouch').start()

    def _run_swipe(self):
        if not self._need_device():
            return
        from devTools.test_gui.components import parse_numbers
        try:
            vals = parse_numbers(self.swipe_edit.text(), 4)
        except ValueError as e:
            InfoBar.warning('坐标无效', str(e), duration=2500, parent=self)
            return
        if self.touch_mode.currentIndex() == 0:
            p1, p2 = (vals[0], vals[1]), (vals[2], vals[3])
        else:
            p1 = (int(vals[0]), int(vals[1]))
            p2 = (int(vals[2]), int(vals[3]))
        dur, steps = self.sdur.value(), self.ssteps.value()
        device = self.ctx.device
        def f():
            try:
                r = device.swipe(p1, p2, dur, steps)
                self.ctx.log(f'swipe({p1}, {p2}, {dur}, {steps}) -> {r}')
            except Exception as e:
                self.ctx.alert('error', '滑动测试失败', repr(e))
        threading.Thread(target=f, daemon=True, name='TestGUISwipe').start()

    def _run_press(self):
        if not self._need_device():
            return
        key = self.key_combo.current_payload()
        if key is None:
            InfoBar.warning('未选择按键', '请从下拉框选择或输入按键名', duration=1500, parent=self)
            return
        wait = self.kwait.value()
        device = self.ctx.device
        def f():
            try:
                r = device.press(key, wait)
                self.ctx.log(f'press({key_label(key)!r}, {wait}) -> {r}')
            except Exception as e:
                self.ctx.alert('error', '按键测试失败', repr(e))
        threading.Thread(target=f, daemon=True, name='TestGUIPress').start()
