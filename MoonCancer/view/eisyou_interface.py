import resource  # noqa: F401  注册 :/qss、:/imagesUI 资源，样式文件依赖
from qfluentwidgets import (ScrollArea, ComboBox, FluentIcon as FIF, TableWidget, BodyLabel, InfoBarPosition,
                            PlainTextEdit, PushButton, PrimaryPushButton, Slider, HeaderCardWidget, LineEdit)
from PySide6.QtCore import Qt, Signal, QSize, QTimer
from PySide6 import QtWidgets
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QGridLayout
from common.style_sheet import StyleSheet
from common.config import cfgGUI
from common.signal import signal
from common.option_texts import tr_option
from common.const import ALLVOICE
import csv
from scripts.task.service import task_service, TaskRequest
from scripts.battle.runtime import init
from scripts.task.schedule import ScriptStop
from .components.combobox_settingcard import set_combo_by_data
from scripts.voice.tts import read_plot, eisyouStop, PlotReader
from common.logger import get_logger
logger = get_logger("EisyouInterface")


class eisyou_interface(ScrollArea):
    """ EISYOU 界面：qfluent 卡片风格，布局直接在代码中构建 """

    finish = Signal(tuple)
    def __init__(self, parent=None):
        super().__init__(parent=parent)
        signal.logText.connect(self.add_log_entry)
        signal.roleUpdated.connect(self.sync_role_table)
        signal.ttsPage.connect(self.update_tts_page)
        self.finish.connect(self.finish_task)
        self.__initWidget()

    def __initWidget(self):
        self.setObjectName('eisyouInterface')
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        StyleSheet.CHEAT_INTERFACE.apply(self)

        self.view = QWidget(self)
        self.setWidget(self.view)
        self.setWidgetResizable(True)

        self.vBoxLayout = QVBoxLayout(self.view)
        self.vBoxLayout.setContentsMargins(20, 20, 20, 20)
        self.vBoxLayout.setSpacing(12)

        contentRow = QHBoxLayout()
        contentRow.setSpacing(12)
        contentRow.addWidget(self.__createVoiceCard())
        contentRow.addWidget(self.__createLogCard(), 1)
        self.vBoxLayout.addLayout(contentRow, 1)
        self.vBoxLayout.addLayout(self.__createButtonRow())
        self.load_config()

    def __createVoiceCard(self):
        """ 语音配置卡片：角色配音表与音量/速率滑块 """
        card = HeaderCardWidget(self.view)
        card.setTitle(self.tr('语音配置'))
        # 最小宽度按最小窗口 760x600 反推，保证低分辨率下右侧日志卡不被裁切
        card.setMinimumWidth(340)
        card.viewLayout.setContentsMargins(16, 6, 16, 12)
        card.viewLayout.setSpacing(10)

        self.tableWidget = TableWidget(card)
        self.tableWidget.setColumnCount(2)
        self.tableWidget.setHorizontalHeaderLabels([self.tr('name'), self.tr('voice')])
        self.tableWidget.setBorderVisible(True)
        self.tableWidget.setBorderRadius(8)
        self.tableWidget.setSelectRightClickedRow(True)
        self.tableWidget.setMinimumHeight(240)

        self.RateSlider = Slider(card)
        self.RateSlider.setOrientation(Qt.Horizontal)
        self.RateSlider.setRange(-50, 200)
        self.RateSlider.setSingleStep(25)
        self.RateSlider.setPageStep(25)
        self.RateSlider.setValue(0)
        self.RateLabel = BodyLabel(self.tr('合成语速：') + '+0%', card)
        self.VolumeSlider = Slider(card)
        self.VolumeSlider.setOrientation(Qt.Horizontal)
        self.VolumeSlider.setRange(0, 10)
        self.VolumeSlider.setSingleStep(1)
        self.VolumeSlider.setPageStep(1)
        self.VolumeSlider.setValue(10)
        self.VolumeLabel = BodyLabel(self.tr('音量：') + '10', card)
        # 拖动/滚轮/键盘调整时只更新标签，防抖 400ms 后统一落盘，避免逐次写配置
        self._saveTimer = QTimer(card)
        self._saveTimer.setSingleShot(True)
        self._saveTimer.setInterval(400)
        self._saveTimer.timeout.connect(self._saveTtsSettings)
        self.RateSlider.valueChanged.connect(self.updateRate)
        self.RateSlider.valueChanged.connect(lambda _: self._saveTimer.start())
        self.VolumeSlider.valueChanged.connect(self.updateVolume)
        self.VolumeSlider.valueChanged.connect(lambda _: self._saveTimer.start())
        self.MasterLabel = BodyLabel(self.tr('御主名：'), card)
        self.MasterNameEdit = LineEdit(card)
        self.MasterNameEdit.setPlaceholderText('御主')
        self.MasterNameEdit.editingFinished.connect(self._saveMasterName)
        self.GenderLabel = BodyLabel(self.tr('剧本性别分支：'), card)
        self.GenderCombo = ComboBox(card)
        self.GenderCombo.addItems(['男', '女'])
        self.GenderCombo.setToolTip('男：取第一段（先生/他）；女：取第二段（小姐/她）')
        self.GenderCombo.currentIndexChanged.connect(self._saveGender)

        sliderGrid = QGridLayout()
        sliderGrid.setContentsMargins(0, 0, 0, 0)
        sliderGrid.setHorizontalSpacing(12)
        sliderGrid.setVerticalSpacing(10)
        sliderGrid.setColumnStretch(1, 1)
        sliderGrid.addWidget(self.RateLabel, 0, 0)
        sliderGrid.addWidget(self.RateSlider, 0, 1)
        sliderGrid.addWidget(self.VolumeLabel, 1, 0)
        sliderGrid.addWidget(self.VolumeSlider, 1, 1)
        sliderGrid.addWidget(self.MasterLabel, 2, 0)
        sliderGrid.addWidget(self.MasterNameEdit, 2, 1)
        sliderGrid.addWidget(self.GenderLabel, 3, 0)
        sliderGrid.addWidget(self.GenderCombo, 3, 1)

        # HeaderCardWidget.viewLayout 是水平布局，内容需套一层垂直布局
        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(10)
        content.addWidget(self.tableWidget, 1)
        content.addLayout(sliderGrid)
        card.viewLayout.addLayout(content)
        return card

    def __createLogCard(self):
        """ 运行日志卡片：TTS 输出记录 """
        card = HeaderCardWidget(self.view)
        card.setTitle(self.tr('对话记录'))
        card.viewLayout.setContentsMargins(12, 6, 13, 12)
        card.viewLayout.setSpacing(10)

        self.TextRecord = PlainTextEdit(card)
        self.TextRecord.setReadOnly(True)
        self.TextRecord.setMaximumBlockCount(10000)
        self.TextRecord.setMinimumWidth(240)
        self.TextRecord.ensureCursorVisible()

        # 本节朗读进度（单行）；运行状态改走日志面板
        self.StatusLabel = BodyLabel(self.tr('--/-- 页'), card)
        self.StatusLabel.setWordWrap(False)
        self.StatusLabel.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)

        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.addWidget(self.TextRecord, 1)
        content.addWidget(self.StatusLabel)
        card.viewLayout.addLayout(content)
        return card

    def __createButtonRow(self):
        """ 底部操作行：删除/保存/导入 + 开始（沿用原排布，开始靠右） """
        self.DelButton = PushButton(self.tr('删除'), self.view)
        self.DelButton.setMinimumWidth(105)
        self.DelButton.setIcon(FIF.DELETE)
        self.DelButton.setIconSize(QSize(14, 14))
        self.DelButton.clicked.connect(self.deleteCfg)
        self.ExpButton = PushButton(self.tr('保存配置'), self.view)
        self.ExpButton.setMinimumWidth(105)
        self.ExpButton.setIcon(FIF.SAVE)
        self.ExpButton.setIconSize(QSize(14, 14))
        self.ExpButton.clicked.connect(self.exportCfg)
        self.ImpButton = PushButton(self.tr('导入配置'), self.view)
        self.ImpButton.setMinimumWidth(105)
        self.ImpButton.setIcon(FIF.DOWNLOAD)
        self.ImpButton.setIconSize(QSize(14, 14))
        self.ImpButton.clicked.connect(self.importCfg)
        self.ClearCacheButton = PushButton(self.tr('清理缓存'), self.view)
        self.ClearCacheButton.setMinimumWidth(105)
        self.ClearCacheButton.setIcon(FIF.DELETE)
        self.ClearCacheButton.setIconSize(QSize(14, 14))
        self.ClearCacheButton.clicked.connect(self.clearVoiceCache)
        self.EisyouButton = PrimaryPushButton(self.tr('开始'), self.view)
        self.EisyouButton.setMinimumWidth(105)
        self.EisyouButton.setIcon(FIF.PLAY)
        self.EisyouButton.setIconSize(QSize(14, 14))
        self.EisyouButton.clicked.connect(self.eisyou)

        buttonLayout = QHBoxLayout()
        buttonLayout.setContentsMargins(0, 0, 0, 0)
        buttonLayout.setSpacing(12)
        buttonLayout.addWidget(self.DelButton)
        buttonLayout.addWidget(self.ExpButton)
        buttonLayout.addWidget(self.ImpButton)
        buttonLayout.addWidget(self.ClearCacheButton)
        buttonLayout.addStretch(1)
        buttonLayout.addWidget(self.EisyouButton)
        return buttonLayout

    def load_config(self):
        self.VolumeSlider.setValue(cfgGUI.volume.value)
        self.RateSlider.setValue(cfgGUI.rate.value)
        self.MasterNameEdit.setText(cfgGUI.masterName.value)
        self.GenderCombo.blockSignals(True)     # 初始化回显不触发保存
        self.GenderCombo.setCurrentIndex(1 if cfgGUI.gender.value == '女' else 0)
        self.GenderCombo.blockSignals(False)
        self.tableWidget.setRowCount(0)
        for key,val in cfgGUI.role.value.items():
            self.addRow(key,val)

    def onComboBoxChanged(self, combo):
        """ComboBox变化时更新配置（按控件反查行号，删除行后行号位移不会写错键）"""
        row = -1
        for r in range(self.tableWidget.rowCount()):
            if self.tableWidget.cellWidget(r, 1) is combo:
                row = r
                break
        name_item = self.tableWidget.item(row, 0) if row >= 0 else None
        if name_item:
            name = name_item.text()
            combo.setProperty('legacyValue', None)  # 用户已手动选择，旧值暂存失效
            cfgGUI.set(cfgGUI.role,  {**cfgGUI.role.value, name: combo.currentData()})
    def _saveGender(self, index):
        """剧本性别分支：切换即保存；下次加载章节时清单性别不符 → 重解析"""
        cfgGUI.set(cfgGUI.gender, '女' if index == 1 else '男')

    def add_log_entry(self, role, text):
        logger = get_logger('Eisyou')
        logger.info(f"{role}: {text}")
        self.TextRecord.appendPlainText(f"{role}: {text}")
        self.TextRecord.verticalScrollBar().setValue(self.TextRecord.verticalScrollBar().maximum())
        self.TextRecord.update()

    def update_tts_page(self, text):
        """本节朗读进度（当前页/总页数）；未锁定显示 --/-- 页"""
        self.StatusLabel.setText(str(text))
        self.StatusLabel.setToolTip(self.tr('当前锁定剧本的朗读进度（页序号/总页数）'))

    def sync_role_table(self, roles):
        """运行期回写 → 只补缺失行，已有行不覆盖（复用现有表控件）"""
        existing = {self.tableWidget.item(r, 0).text()
                    for r in range(self.tableWidget.rowCount())}
        for name, voice in (roles or {}).items():
            if name not in existing:
                self.addRow(name, voice)

    def clearVoiceCache(self):
        """清理语音缓存（磁盘 mp3 + 内存热缓存，§16.8 P4）"""
        from qfluentwidgets import InfoBar
        n = PlotReader.get_instance().clear_voice_cache()
        InfoBar.success(title=self.tr('清理缓存'),
                        content=self.tr('已删除 {} 个语音缓存文件').format(n),
                        orient=Qt.Horizontal, isClosable=True,
                        position=InfoBarPosition.TOP, duration=3000,
                        parent=self.window())

    def addRow(self, name, value):
        if not name:
            name = "？？？"
        row = self.tableWidget.rowCount()
        self.tableWidget.insertRow(row)
        # 第一列：名称（不可编辑）
        item = QtWidgets.QTableWidgetItem(name)
        self.tableWidget.setItem(row, 0, item)
        combo = ComboBox()
        for key, val in ALLVOICE.items():
            # 显示经 tr_option 翻译，userData 存原始键（配置存储值不受翻译影响）
            combo.addItem(tr_option(key), userData=key)
        set_combo_by_data(combo, value)
        if value and combo.currentData() != value:
            # 兼容旧配置/旧 CSV 中存的是翻译后的显示文本：
            # 同语言下按显示文本回退选中（选中后 currentData 即原始键，写回自动升级）
            idx = combo.findText(value)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            else:
                # 跨语言匹配不上（setCurrentText 会置 index -1 导致丢值）：
                # 暂存原值，写回时原样保留，用户手动改动后失效
                combo.setProperty('legacyValue', value)
        combo.setFocusPolicy(Qt.NoFocus)
        combo.currentTextChanged.connect(lambda _text, combo=combo: self.onComboBoxChanged(combo))
        self.tableWidget.setCellWidget(row, 1, combo)
        self.tableWidget.resizeColumnsToContents()
        self.updateConfigFromTable()

    def updateConfigFromTable(self):
        voice_config = {}
        for row in range(self.tableWidget.rowCount()):
            name_item = self.tableWidget.item(row, 0)
            combo = self.tableWidget.cellWidget(row, 1)
            if name_item and combo:
                name = name_item.text()
                # 配置存 userData 原始键，不能存翻译后的显示文本；
                # 跨语言匹配不上的旧值按暂存原值保留（legacyValue），避免被覆写成默认项
                legacy = combo.property('legacyValue')
                value = legacy if legacy is not None else combo.currentData()
                voice_config[name] = value
        cfgGUI.set(cfgGUI.role, voice_config)

    def deleteCfg(self):
        selected_rows = set()
        for ranges in self.tableWidget.selectedRanges():
            for row in range(ranges.topRow(), ranges.bottomRow()+1):
                selected_rows.add(row)
        if not selected_rows:
            return
        # 按行号从大到小排序，避免删除行后索引变化的问题
        sorted_rows = sorted(selected_rows, reverse=True)
        voice_config = cfgGUI.role.value.copy()
        for row in sorted_rows:
            name_item = self.tableWidget.item(row, 0)
            if name_item:
                name = name_item.text()
                if name in voice_config:
                    del voice_config[name]
            self.tableWidget.removeRow(row)
        self.tableWidget.clearSelection()
        self.tableWidget.clearFocus()
        cfgGUI.set(cfgGUI.role, voice_config)

    def exportCfg(self):
        """导出配置为CSV文件"""
        file_path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            self.tr("导出配置"),
            "",
            self.tr("CSV文件 (*.csv);;所有文件 (*)")
        )
        if not file_path:
            return
        try:
            with open(file_path, 'w', newline='', encoding='utf-8-sig') as csvfile:
                writer = csv.writer(csvfile)
                writer.writerow(['name', 'voice'])
                for row in range(self.tableWidget.rowCount()):
                    name_item = self.tableWidget.item(row, 0)
                    combo = self.tableWidget.cellWidget(row, 1)
                    if name_item and combo:
                        name = name_item.text()
                        # 导出原始键，跨语言环境仍可导入
                        voice = combo.currentData()
                        writer.writerow([name, voice])
            logger.info(f"Config exported to: {file_path}")
        except Exception as e:
            logger.error(f"Failed to export config: {str(e)}")

    def importCfg(self):
        """从CSV文件导入配置"""
        file_path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            self.tr("导入配置"),
            "",
            self.tr("CSV文件 (*.csv);;所有文件 (*)")
        )
        if not file_path:
            return
        try:
            with open(file_path, 'r', encoding='utf-8-sig') as csvfile:
                reader = csv.reader(csvfile)
                next(reader)  # 跳过表头
                self.tableWidget.setRowCount(0)
                for row in reader:
                    if len(row) >= 2:
                        name, voice = row[0], row[1]
                        self.addRow(name, voice)
                # addRow 已按原始键写入配置，这里统一同步一次（含空文件情况）
                self.updateConfigFromTable()
            logger.info(f"Config imported from {file_path}")
        except Exception as e:
            logger.error(f"Failed to import config: {str(e)}")

    def finish_task(self, msg):
        self.EisyouButton.setText(self.tr("开始"))
        self.EisyouButton.setIcon(FIF.PLAY)
        if msg[1] == 1:
            signal.tray_notify.emit("EISYOU", self.tr("EISYOU完成"),"info", 5000)
        elif msg[1] == 2:
            signal.tray_notify.emit("EISYOU", self.tr("EISYOU终止"), "warning", 5000)
        elif msg[1] == 3:
            signal.tray_notify.emit("EISYOU", self.tr("EISYOU停止"), "error", 5000)

    def updateVolume(self):
        self.VolumeLabel.setText(self.tr("音量：") + str(self.VolumeSlider.value()))

    def updateRate(self):
        value = self.RateSlider.value()
        value = ('+' + str(value) if value >= 0 else str(value)) + '%'
        self.RateLabel.setText(self.tr("合成语速：") + value)

    def _saveTtsSettings(self):
        """滑块停稳后统一写入配置（语速在合成期生效，改后新句子重合成）"""
        cfgGUI.set(cfgGUI.volume, self.VolumeSlider.value())
        cfgGUI.set(cfgGUI.rate, self.RateSlider.value())

    def _saveMasterName(self):
        """失焦/回车时写入配置；空值回落默认“御主”"""
        name = self.MasterNameEdit.text().strip() or '御主'
        if name != self.MasterNameEdit.text():
            self.MasterNameEdit.setText(name)
        if name != cfgGUI.masterName.value:
            cfgGUI.set(cfgGUI.masterName, name)

    def _read_plot_job(self):
        """剧情朗读任务体（由 TaskService 任务线程调用）：被动初始化 + 朗读 + 收尾"""
        msg = ("Done", 1)
        try:
            if not init(auto_start=False):
                msg = (self.tr("设备未运行"), 3)
                return msg
            read_plot()
        except ScriptStop as e:
            logger.critical(e)
            msg = (str(e), 2)
        except BaseException as e:
            logger.exception(e)
            msg = (repr(e), 3)
        else:
            msg = ("Done", 1)
        finally:
            eisyouStop.set()
            self.finish.emit(msg)
        return msg


    def eisyou(self):
        """启动/停止TTS"""
        from scripts.task.context import get_or_create_context
        from scripts.device.controller import emulator_running
        ctx = get_or_create_context(cfgGUI.currentCfg.value)
        self._ctx = ctx
        # 模拟器未运行时提醒，不自动拉起
        if ctx.device is None and not emulator_running():
            from qfluentwidgets import InfoBar
            InfoBar.warning(
                title=self.tr('警告'),
                content=self.tr('模拟器未运行，请先启动模拟器后再使用该功能'),
                orient=Qt.Horizontal, isClosable=True,
                position=InfoBarPosition.TOP, duration=4000, parent=self.window())
            return
        if task_service.is_running(cfgGUI.currentCfg.value):
            # 只停朗读：不能用 ctx.stop()，那是整个配置任务的停止开关，
            # 会连带结束同配置下正在跑的任务，且任务收尾 reset 后朗读线程再也收不到停止信号
            import sounddevice as sd
            eisyouStop.set()
            sd.stop()  # 立即中断正在播放的语音
        else:
            self.EisyouButton.setText(self.tr("停止"))
            self.EisyouButton.setIcon(FIF.PAUSE)
            eisyouStop.clear()
            task_service.submit(TaskRequest(
                func=self._read_plot_job, display_name=self.tr("剧情朗读"),
                config_name=cfgGUI.currentCfg.value,
                auto_start=False, show_bar=False, silent=True))
