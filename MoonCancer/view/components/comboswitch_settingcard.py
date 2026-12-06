# coding:utf-8
from qfluentwidgets import ComboBox, SettingCard, FluentIconBase, SwitchButton, IndicatorPosition
from typing import Union
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QIcon

class ComboSwitchSettingCard(SettingCard):
    """ 设置卡片，包含一个下拉框和一个开关按钮 """
    comboChanged = Signal(object)
    switchChanged = Signal(bool)

    def __init__(self, configname_combo, configname_switch, icon: Union[str, QIcon, FluentIconBase], title,
                 content=None, texts=None, parent=None):
        """texts 选项可为纯文本列表或 (显示文本, 实际值) 元组列表（存 userData）"""
        super().__init__(icon, title, content, parent)
        self.configname_combo = configname_combo
        self.configname_switch = configname_switch

        self.comboBox = ComboBox(self)
        self.hBoxLayout.addWidget(self.comboBox, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(8)

        if texts:
            if isinstance(texts[0], (tuple, list)):
                for text, option in texts:
                    self.comboBox.addItem(text, userData=option)
            else:
                for text in texts:
                    self.comboBox.addItem(text, userData=text)

        self.switchButton = SwitchButton(self, IndicatorPosition.RIGHT)
        self.switchButton.offText = self.tr('关闭')
        self.switchButton.onText = self.tr('开启')
        self.hBoxLayout.addWidget(self.switchButton, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(16)

        if configname_switch:
            self.setSwitchValue(configname_switch.value)
            configname_switch.valueChanged.connect(self.setSwitchValue)
        configname_combo.valueChanged.connect(self.setComboValue)
        if configname_combo:
            self.comboBox.setCurrentIndex(self.comboBox.findData(configname_combo.value))
            self.comboBox.currentIndexChanged.connect(self._onComboChanged)
        if configname_switch:
            self.switchButton.setChecked(configname_switch.value)
            self.switchButton.checkedChanged.connect(self._onSwitchChanged)

    def _onComboChanged(self, index: int):
        """ 下拉框选项改变时保存配置 """
        value = self.comboBox.itemData(index)
        if self.configname_combo:
            from common.config import cfgGUI
            cfgGUI.set(self.configname_combo, value)
        self.comboChanged.emit(value)

    def _onSwitchChanged(self, checked: bool):
        """ 开关状态改变时保存配置 """
        if self.configname_switch:
            from common.config import cfgGUI
            cfgGUI.set(self.configname_switch, checked)
        self.switchChanged.emit(checked)

    def setComboValue(self, value):
        index = self.comboBox.findData(value)
        if index >= 0:
            self.comboBox.setCurrentIndex(index)

    def setSwitchValue(self, checked: bool):
        self.switchButton.setChecked(checked)
