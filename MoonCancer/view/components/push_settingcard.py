from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QIcon
from qfluentwidgets import (SettingCard, FluentIconBase, ConfigItem, SwitchButton,
                            IndicatorPosition, PushButton)
from qfluentwidgets import RangeSettingCard as RangeSettingCardBase
from .messagebox_custom import MessageBoxEdit, MessageBoxEditButton
from common.config import cfg
from typing import Union

# 说明：本模块的 CfgRangeSettingCard / CfgSwitchSettingCard / PushSettingCard* 为项目自定义版本，
# 与 qfluentwidgets 同名类的差异见各类定义；基类通过别名引用避免同名遮蔽。

class CfgRangeSettingCard(RangeSettingCardBase):
    def setValue(self, value):
        cfg.set(self.configItem, value)
        self.valueLabel.setNum(value)
        self.slider.setValue(value)


class CfgSwitchSettingCard(SettingCard):
    """ Setting card with switch button """

    checkedChanged = Signal(bool)

    def __init__(self, icon: Union[str, QIcon, FluentIconBase], title, content=None,
                 configItem: ConfigItem = None, parent=None):
        super().__init__(icon, title, content, parent)
        self.configItem = configItem
        self.switchButton = SwitchButton(
            self.tr('Off'), self, IndicatorPosition.RIGHT)

        if configItem:
            self.setValue(cfg.get(configItem))
            configItem.valueChanged.connect(self.setValue)

        self.hBoxLayout.addWidget(self.switchButton, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(16)

        self.switchButton.checkedChanged.connect(self.__onCheckedChanged)

    def __onCheckedChanged(self, isChecked: bool):
        self.setValue(isChecked)
        self.checkedChanged.emit(isChecked)

    def setValue(self, isChecked: bool):
        if self.configItem:
            cfg.set(self.configItem, isChecked)

        self.switchButton.setChecked(isChecked)
        self.switchButton.setText(
            self.tr('On') if isChecked else self.tr('Off'))

    def setChecked(self, isChecked: bool):
        self.setValue(isChecked)

    def isChecked(self):
        return self.switchButton.isChecked()


class PushSettingCard(SettingCard):
    clicked = Signal()

    def __init__(self, text, icon: Union[str, QIcon, FluentIconBase], title, configname, configvalue, parent=None):
        super().__init__(icon, title, configvalue, parent)
        self.title = title
        self.configname = configname
        self.button = PushButton(text, self)
        self.hBoxLayout.addWidget(self.button, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(16)


class PushSettingCardStr(PushSettingCard):
    def __init__(self, text, icon: Union[str, QIcon, FluentIconBase], title, configname, parent=None):
        self.configvalue = str(cfg.get(configname))
        super().__init__(text, icon, title, configname, self.configvalue, parent)
        self.button.clicked.connect(self.__onclicked)

    def __onclicked(self):
        message_box = MessageBoxEdit(self.title, self.configname.value, self.window())
        if message_box.exec():
            cfg.set(self.configname, message_box.getText())
            self.contentLabel.setText(message_box.getText())
class PushSettingCardStrButton(PushSettingCard):
    def __init__(self, text, icon: Union[str, QIcon, FluentIconBase], title, configname, parent=None):
        self.configvalue = str(cfg.get(configname))
        super().__init__(text, icon, title, configname, self.configvalue, parent)
        self.button.clicked.connect(self.__onclicked)

    def __onclicked(self):
        message_box = MessageBoxEditButton(self.title, self.configname.value, self.window())
        if message_box.exec():
            cfg.set(self.configname, message_box.getText())
            self.contentLabel.setText(message_box.getText())
class PushSettingCardInt(PushSettingCard):
    def __init__(self, text, icon: Union[str, QIcon, FluentIconBase], title, configname, parent=None):
        self.configvalue = str(cfg.get(configname))
        super().__init__(text, icon, title, configname, self.configvalue, parent)
        self.setContent(self._format_number(self.configvalue))
        self.button.clicked.connect(self.__onclicked)

    def _format_number(self, num):
        """格式化数字，添加千位分隔符"""
        try:
            num = int(num)
            return f"{num:,}" if num >= 0 else '0'
        except (ValueError, TypeError):
            return '0'

    def setValue(self, value):
        """设置数值并格式化显示"""
        self.configvalue = str(value)
        self.setContent(self._format_number(self.configvalue))

    def __onclicked(self):
        message_box = MessageBoxEdit(self.title, self.configname.value, self.window())
        if message_box.exec():
            text = message_box.getText()
            try:
                num = int(text.replace(',', ''))
                text = str(num) if num >= 0 else '0'
            except (ValueError, TypeError):
                text = '0'
            cfg.set(self.configname, text)
            self.setContent(self._format_number(text))
