# coding: utf-8
"""可编辑下拉数值设置卡：预设项 + 自由输入（替代 RangeSettingCard 滑条——
滑条在滚动/点选时极易误触改值；端口/超时这类精确数值改用下拉+输入组合）。

显示与存储均为整数字符串；非法输入（非数字/越界）静默回退当前配置值。
"""
from typing import Union

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QIcon
from qfluentwidgets import EditableComboBox, FluentIconBase, SettingCard

from common.config import cfg


class EditableComboSettingCard(SettingCard):
    """数值设置卡：可编辑下拉框（userData 存 int，显示 str(value)）。

    valueChanged 在配置值实际变更时发射（cfg.set 经 validator 校正后回读）。
    """

    valueChanged = Signal(int)

    def __init__(self, configItem, icon: Union[str, QIcon, FluentIconBase], title,
                 content=None, presets=(), lo=None, hi=None, parent=None):
        super().__init__(icon, title, content, parent)
        self.configItem = configItem
        self._lo = lo
        self._hi = hi
        self._updating = False
        self.comboBox = EditableComboBox(self)
        self.comboBox.setMinimumWidth(96)
        self.comboBox.setMaximumWidth(150)
        self.comboBox.setMaxVisibleItems(10)
        self.hBoxLayout.addWidget(self.comboBox, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(16)

        for v in presets:
            self.comboBox.addItem(str(v), userData=v)
        self._refresh(cfg.get(configItem))
        configItem.valueChanged.connect(self._onConfigChanged)
        # 预设项点选与自由输入完成两条提交路径（输入中途不提交）
        self.comboBox.currentIndexChanged.connect(lambda _: self._commit(self.comboBox.currentData()))
        self.comboBox.editingFinished.connect(lambda: self._commit_text(self.comboBox.currentText()))

    def _refresh(self, value):
        """按存储值回填显示（不在预设中则插入为首项）"""
        self._updating = True
        try:
            index = self.comboBox.findData(value)
            if index < 0:
                self.comboBox.insertItem(0, str(value), userData=value)
                index = 0
            self.comboBox.setCurrentIndex(index)
        finally:
            self._updating = False

    def _onConfigChanged(self, value):
        if not self._updating:
            self._refresh(value)
            self.valueChanged.emit(int(value))

    def _commit(self, value):
        """预设项提交（_updating 期间为回填，不重复提交）"""
        if self._updating or value is None:
            return
        old = cfg.get(self.configItem)
        cfg.set(self.configItem, int(value))
        if cfg.get(self.configItem) != old:
            self.valueChanged.emit(cfg.get(self.configItem))

    def _commit_text(self, text):
        """自由输入提交：非数字/越界静默回退当前配置值"""
        try:
            value = int(str(text).strip())
        except (TypeError, ValueError):
            return self._refresh(cfg.get(self.configItem))
        if self._lo is not None and value < self._lo:
            return self._refresh(cfg.get(self.configItem))
        if self._hi is not None and value > self._hi:
            return self._refresh(cfg.get(self.configItem))
        self._commit(value)

    def setCurrentValue(self, value):
        """程序化设值（同步写配置并回填显示）"""
        cfg.set(self.configItem, int(value))
