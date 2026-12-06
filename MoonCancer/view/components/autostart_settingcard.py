# coding:utf-8
from typing import Union
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget, QApplication
from qfluentwidgets import (FluentStyleSheet, FluentIconBase, isDarkTheme, SwitchButton,
                            IndicatorPosition, ComboBox, ExpandGroupSettingCard, SettingCard, RangeSettingCard)
from qfluentwidgets import setting_card
from qfluentwidgets import FluentIcon as FIF
from qfluentwidgets.components.settings.expand_setting_card import ExpandButton
from common.config import cfgGUI


class AutoStartSettingCard(ExpandGroupSettingCard):
    """ 开机自启设置卡片，带开关和展开功能 """
    switchChanged = Signal(bool)
    
    def __init__(self, icon: Union[str, QIcon, FluentIconBase], title, content=None, parent=None):
        # 先创建内部的开关卡片
        self.switchCard = _AutoStartSwitchCard(icon, title, content)
        
        super().__init__(icon, title, content, parent)
        self.base_description = content
        # 移除默认的card，使用自定义的
        self.card.setParent(None)
        self.card.deleteLater()
        
        self.card = self.switchCard
        self.card.setParent(self)
        self.card.expandButton.clicked.connect(self.toggleExpand)
        self.card.switchButton.checkedChanged.connect(self._onSwitchChanged)

        self.setFixedHeight(self.card.height())
        self.setViewportMargins(0, self.card.height(), 0, 0)
        self.card.installEventFilter(self)

        # 让整个卡片可点击展开（除了开关按钮区域）
        self.card.setCursor(Qt.PointingHandCursor)
        self._expandClickableArea()

        self._createSettingCards()
        cfgGUI.configs.valueChanged.connect(self._onConfigsChanged)

        cfgGUI.autoStartCfg.valueChanged.connect(self._updateDescription)
        cfgGUI.autoStartTask.valueChanged.connect(self._updateDescription)
        cfgGUI.autoStartDelay.valueChanged.connect(self._updateDescription)

        self._updateDescription()

    def _onConfigsChanged(self, new_configs: list):
        # 获取旧的配置列表（当前下拉框中的选项，排除"当前配置"项）
        old_configs = []
        for i in range(self.configCard.comboBox.count()):
            value = self.configCard.comboBox.itemData(i)
            if value:  # 排除空字符串（当前配置）
                old_configs.append(value)

        current_value = cfgGUI.autoStartCfg.value

        added = [c for c in new_configs if c not in old_configs]
        removed = [c for c in old_configs if c not in new_configs]

        # 处理改名情况：如果当前项被删除，但新列表中有新项，视为改名
        if current_value in removed and len(added) == 1:
            current_value = added[0]
            cfgGUI.set(cfgGUI.autoStartCfg, current_value)
        elif current_value in removed:
            from common.config import get_current_config
            current_value = get_current_config()
            cfgGUI.set(cfgGUI.autoStartCfg, current_value)

        config_options = [(self.tr('当前配置'), '')] + [(name, name) for name in new_configs]
        self.configCard.updateOptions(config_options, current_value)

    def _createSettingCards(self):
        from common.config import get_config_list
        config_names = get_config_list()

        config_options = [(self.tr('当前配置'), '')] + [(name, name) for name in config_names]
        self.configCard = _SimpleComboBoxCard(
            FIF.SETTING,
            self.tr('使用配置'),
            self.tr('开机自启任务使用的配置'),
            options=config_options,
            current_value=cfgGUI.autoStartCfg.value,
            parent=self
        )
        self.configCard.valueChanged.connect(self._onConfigChanged)
        
        # 任务选择卡片（只显示日常任务和启动游戏）
        from common.const import TASK_TYPES
        task_options = [
            (self.tr('无任务'), 'none'),
            (self.tr(TASK_TYPES['daily']), 'daily'),
            (self.tr(TASK_TYPES['kidou']), 'kidou')
        ]
        current_task = cfgGUI.autoStartTask.value
        self.taskCard = _SimpleComboBoxCard(
            FIF.PLAY,
            self.tr('启动任务'),
            self.tr('开机后自动执行的任务'),
            options=task_options,
            current_value=current_task,
            parent=self
        )
        self.taskCard.valueChanged.connect(self._onTaskChanged)

        self.delayCard = RangeSettingCard(
            cfgGUI.autoStartDelay,
            FIF.DATE_TIME,
            self.tr('延迟启动（秒）'),
            self.tr('系统启动后延迟多少秒再运行程序'),
            parent=self
        )
        self.delayCard.valueChanged.connect(self._onDelayChanged)

        self.viewLayout.setContentsMargins(0, 0, 0, 0)
        self.viewLayout.setSpacing(0)

        self.addGroupWidget(self.configCard)
        self.addGroupWidget(self.taskCard)
        self.addGroupWidget(self.delayCard)
        
    def _expandClickableArea(self):
        """ 设置卡片可点击区域，点击时展开/收起 """
        self.card.mouseReleaseEvent = self._onCardClicked
        
    def _onCardClicked(self, event):
        pos = event.pos()

        switch_rect = self.card.switchButton.geometry()
        expand_rect = self.card.expandButton.geometry()

        if switch_rect.contains(pos) or expand_rect.contains(pos):
            return

        self.toggleExpand()
        
    def _onSwitchChanged(self, checked: bool):
        """ 开关状态改变 - 只更新配置和发送信号，由外部处理任务计划 """
        cfgGUI.set(cfgGUI.autoStart, checked)
        self.switchChanged.emit(checked)
        
    def _onConfigChanged(self, value: str):
        """ 配置改变 - 如果开机自启已启用，更新任务计划 """
        cfgGUI.set(cfgGUI.autoStartCfg, value)
        self._updateAutoStartTask()
        
    def _updateAutoStartTask(self):
        """ 更新开机自启任务计划 """
        if cfgGUI.autoStart.value:
            from common.auto_start import set_auto_start
            task = cfgGUI.autoStartTask.value
            if task == 'none':
                task = None
            set_auto_start(True, task)
        
    def _updateDescription(self):
        """ 更新卡片描述，显示当前设置的配置、任务和延迟 """
        config_value = cfgGUI.autoStartCfg.value
        if config_value:
            config_text = config_value
        else:
            config_text = self.tr('当前配置')

        from common.const import TASK_TYPES
        task_value = cfgGUI.autoStartTask.value
        if task_value == 'none':
            task_text = self.tr('无任务')
        elif task_value in TASK_TYPES:
            task_text = self.tr(TASK_TYPES[task_value])
        else:
            task_text = task_value

        delay_value = cfgGUI.autoStartDelay.value

        description = self.tr('配置: {0} | 任务: {1} | 延迟: {2}s | {3}').format(
            config_text, task_text, delay_value, self.base_description)
        self.card.contentLabel.setText(description)
        self.card.contentLabel.show()
        
    def _onTaskChanged(self, value: str):
        """ 任务改变 - 如果开机自启已启用，更新任务计划 """
        cfgGUI.set(cfgGUI.autoStartTask, value)
        self._updateAutoStartTask()

    def _onDelayChanged(self, value: int):
        """ 延迟时间改变 - 如果开机自启已启用，更新任务计划 """
        cfgGUI.set(cfgGUI.autoStartDelay, value)
        self._updateAutoStartTask()
        
    def addGroupWidget(self, widget: QWidget):
        widget.setFixedHeight(55)
        super().addGroupWidget(widget)

    def setExpand(self, isExpand: bool):
        if self.isExpand == isExpand:
            return

        self.isExpand = isExpand
        self.setProperty('isExpand', isExpand)
        self.setStyle(QApplication.style())

        contentHeight = self.view.sizeHint().height()
        if isExpand:
            self.expandAni.setStartValue(contentHeight)
            self.expandAni.setEndValue(0)
        else:
            self.expandAni.setStartValue(0)
            self.expandAni.setEndValue(contentHeight)

        self.expandAni.start()
        self.card.expandButton.setExpand(isExpand)


class _AutoStartSwitchCard(QFrame):
    """ 内部使用的开关卡片 """
    
    def __init__(self, icon: Union[str, QIcon, FluentIconBase], title, content=None):
        super().__init__()

        self.iconLabel = setting_card.SettingIconWidget(icon, self)
        self.titleLabel = QLabel(title, self)
        self.contentLabel = QLabel(content or '', self)

        self.hBoxLayout = QHBoxLayout(self)
        self.vBoxLayout = QVBoxLayout()
        
        if not content:
            self.contentLabel.hide()
            
        self.setFixedHeight(70 if content else 50)
        self.iconLabel.setFixedSize(16, 16)

        self.hBoxLayout.setSpacing(0)
        self.hBoxLayout.setContentsMargins(16, 0, 16, 0)
        self.hBoxLayout.setAlignment(Qt.AlignVCenter)
        self.vBoxLayout.setSpacing(0)
        self.vBoxLayout.setContentsMargins(0, 0, 0, 0)
        self.vBoxLayout.setAlignment(Qt.AlignVCenter)
        
        self.hBoxLayout.addWidget(self.iconLabel, 0, Qt.AlignLeft)
        self.hBoxLayout.addSpacing(16)
        self.hBoxLayout.addLayout(self.vBoxLayout)
        self.vBoxLayout.addWidget(self.titleLabel, 0, Qt.AlignLeft)
        self.vBoxLayout.addWidget(self.contentLabel, 0, Qt.AlignLeft)
        
        self.hBoxLayout.addStretch(1)

        self.switchButton = SwitchButton(self, IndicatorPosition.RIGHT)
        self.switchButton.offText = self.tr('关闭')
        self.switchButton.onText = self.tr('开启')
        self.switchButton.setChecked(cfgGUI.autoStart.value)
        self.hBoxLayout.addWidget(self.switchButton, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(8)

        self.expandButton = ExpandButton(self)
        self.hBoxLayout.addWidget(self.expandButton, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(8)
        
        FluentStyleSheet.SETTING_CARD.apply(self)
        self.contentLabel.setObjectName('contentLabel')
        self.titleLabel.setObjectName("titleLabel")
        
    def setContent(self, text: str):
        self.contentLabel.setText(text)
        self.contentLabel.setVisible(bool(text))
        
    def paintEvent(self, e):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing)
        
        if isDarkTheme():
            painter.setBrush(QColor(255, 255, 255, 13))
            painter.setPen(QColor(0, 0, 0, 50))
        else:
            painter.setBrush(QColor(255, 255, 255, 170))
            painter.setPen(QColor(0, 0, 0, 19))
            
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 6, 6)
        painter.end()


class _SimpleComboBoxCard(SettingCard):
    """ 简单的下拉框设置卡片 """
    valueChanged = Signal(str)
    
    def __init__(self, icon: Union[str, QIcon, FluentIconBase], title, content=None, 
                 options=None, current_value=None, parent=None):
        super().__init__(icon, title, content, parent)
        
        self.comboBox = ComboBox(self)
        self.hBoxLayout.addWidget(self.comboBox, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(16)

        self._value_to_index = {}
        if options:
            for i, (text, value) in enumerate(options):
                self.comboBox.addItem(text, userData=value)
                self._value_to_index[value] = i

        if current_value is not None and current_value in self._value_to_index:
            self.comboBox.setCurrentIndex(self._value_to_index[current_value])

        self.comboBox.currentIndexChanged.connect(self._onIndexChanged)
        
    def _onIndexChanged(self, index: int):
        value = self.comboBox.itemData(index)
        self.valueChanged.emit(value)
        
    def updateOptions(self, options, current_value=None):
        self.comboBox.clear()
        self._value_to_index = {}

        for i, (text, value) in enumerate(options):
            self.comboBox.addItem(text, userData=value)
            self._value_to_index[value] = i

        if current_value is not None and current_value in self._value_to_index:
            self.comboBox.setCurrentIndex(self._value_to_index[current_value])
        elif self.comboBox.count() > 0:
            self.comboBox.setCurrentIndex(0)
