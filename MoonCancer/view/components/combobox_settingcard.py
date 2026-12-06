from qfluentwidgets import (ComboBox, SettingCard, FluentIconBase, PushButton)
from typing import Union
from PySide6.QtCore import Qt,Signal,QSize
from PySide6.QtGui import QIcon
from common.config import cfg
from common.option_texts import tr_option

class TemplateIconComboBox(ComboBox):
    """下拉列表项图标放大版（qfluentwidgets 菜单图标默认 14px，模板图看不清）"""

    def _createComboMenu(self):
        menu = super()._createComboMenu()
        menu.view.setIconSize(QSize(24, 24))
        return menu

def set_combo_item(combox, texts, icons=None):
    """icons 与 texts 逐项对应时为选项附加图标（下拉列表项带图）。收起态
    按钮不 setIcon：PushButton 原生 icon+text 布局会把文字挤向底边，
    与其他下拉框的渲染不一致"""
    combox.clear()
    for i, item in enumerate(texts):
        text, option = item if isinstance(item, (tuple, list)) else (item, item)
        if icons:
            combox.addItem(tr_option(text), icons[i], userData=option)
        else:
            combox.addItem(tr_option(text), userData=option)


def set_combo_by_data(combox, value):
    """按存储值回填下拉框选中项（显示文本经翻译后不能再用 setCurrentText 匹配）"""
    index = combox.findData(value)
    if index >= 0:
        combox.setCurrentIndex(index)

class DualComboBoxSettingCard(SettingCard):
    """ Setting card with two combo box """

    def __init__(self, configname: Union[str, tuple, list], icon: Union[str, QIcon, FluentIconBase], title,
                 content=None, texts: Union[tuple, list] = None, parent=None):
        super().__init__(icon, title, content, parent)

        if isinstance(configname, (tuple, list)):
            self.configname1, self.configname2 = configname[:2]
        else:
            self.configname1 = configname
            self.configname2 = None
        self._initWidget(texts)

    def _initWidget(self, texts):
        self.comboBox1 = ComboBox(self)
        # 限制宽度范围，避免低分辨率下长文本把卡片撑出视口
        self.comboBox1.setMinimumWidth(90)
        self.comboBox1.setMaximumWidth(150)
        self.hBoxLayout.addWidget(self.comboBox1, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(8)
        self.comboBox2 = TemplateIconComboBox(self)
        self.comboBox2.setMaxVisibleItems(9)
        self.comboBox2.setMinimumWidth(90)
        self.comboBox2.setMaximumWidth(240)
        self.hBoxLayout.addWidget(self.comboBox2, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(16)

        if texts:
            if isinstance(texts, (tuple, list)):
                texts1, texts2 = texts[:2]
            else:
                raise ValueError("texts must be a tuple or list containing two elements")
            if texts1:
                set_combo_item(self.comboBox1, texts1)
            if texts2:
                set_combo_item(self.comboBox2, texts2)

        if self.configname1:
            set_combo_by_data(self.comboBox1, cfg.get(self.configname1))
        if self.configname2:
            set_combo_by_data(self.comboBox2, cfg.get(self.configname2))

        self.comboBox1.currentIndexChanged.connect(self._onComboBox1IndexChanged)
        self.comboBox2.currentIndexChanged.connect(self._onComboBox2IndexChanged)

    def _onComboBox1IndexChanged(self, index: int):
        if self.configname1:
            cfg.set(self.configname1, self.comboBox1.currentData())

    def _onComboBox2IndexChanged(self, index: int):
        if self.configname2:
            cfg.set(self.configname2, self.comboBox2.currentData())

    def setCurrentValue(self, value1 = None, value2 = None):
        """ 设置下拉框当前选中的值（按存储值匹配） """
        if value1 is not None:
            set_combo_by_data(self.comboBox1, value1)
        if value2 is not None:
            set_combo_by_data(self.comboBox2, value2)

class ComboPushSettingCard(SettingCard):
    """ 设置卡片，包含一个下拉框和一个按钮 """
    clicked = Signal()
    currentIndexChanged = Signal()
    def __init__(self, configname: Union[str, tuple, list], icon: Union[str, QIcon, FluentIconBase], title, 
                 texts: Union[tuple, list] = None, button_text: str = "", parent=None):
        """configname 可为单个配置项或 (下拉框配置, 按钮配置) 二元组；
        texts 选项可为纯文本列表或 (显示文本, 实际值) 元组列表（存 userData）"""
        if isinstance(configname, (tuple, list)):
            if len(configname) == 2:
                self.configname_combo, self.configname_button = configname
            else:
                raise ValueError("configname must be a string or a tuple/list containing two elements")
        else:
            self.configname_combo = configname
            self.configname_button = None

        super().__init__(icon, title, self.configname_button.value, parent)

        self.comboBox = ComboBox(self)
        self.hBoxLayout.addWidget(self.comboBox, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(8)
        self.button = PushButton(button_text, self)
        self.hBoxLayout.addWidget(self.button, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(16)

        if texts:
            set_combo_item(self.comboBox,texts)
        if self.configname_combo:
            set_combo_by_data(self.comboBox, cfg.get(self.configname_combo))
        self.button.clicked.connect(self.clicked)
        self.comboBox.currentIndexChanged.connect(self.currentIndexChanged)
        self.comboBox.currentIndexChanged.connect(self._onCurrentIndexChanged)

    def _onCurrentIndexChanged(self, index: int):
        if self.configname_combo:
            cfg.set(self.configname_combo, self.comboBox.itemData(index))

    def setCurrentValue(self, value1,value2):
        """设置当前选中值（按存储值匹配）"""
        index = self.comboBox.findData(value1)
        if index >= 0:
            self.comboBox.setCurrentIndex(index)
        if value1: self.setContent(value2)

    def currentValue(self):
        return self.comboBox.currentData()
