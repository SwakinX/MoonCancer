# -*- coding: utf-8 -*-
"""标题栏配置切换标签：任意页面顶部都能切换/新建/重命名/删除配置。

切换语义：load_config 写 currentCfg、换 UI 配置快照、emit fresh_settings，
多开运行中的任务不受切换影响。"""
from typing import Union

from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QWidget
from qfluentwidgets import (FluentIconBase, TabBar, TabCloseButtonDisplayMode,
                            TabItem, RoundMenu, Action, MenuAnimationType,
                            FluentIcon as FIF, qrouter, MessageBox, Theme, theme)
import regex as re

from .messagebox_custom import MessageBoxEdit
from .info_bar import Info_Bar, resolve_ui_parent
from common.config import load_config, delete_config, rename_config, cfgGUI, get_config_list, get_current_config
from common.signal import signal
from common.style_sheet import StyleSheet


class SettingTabItem(TabItem):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def contextMenuEvent(self, a0):
        menu = RoundMenu(parent=self)
        menu.addAction(Action(FIF.EDIT, self.tr('重命名'), triggered=self._showRenameDialog))
        menu.addAction(Action(FIF.DELETE, self.tr('删除'), triggered=self._deleteTab))
        menu.exec(a0.globalPos(), aniType=MenuAnimationType.DROP_DOWN)

    def _deleteTab(self):
        """右键删除配置项：复用 closed 信号链，走统一的确认删除流程"""
        self.closed.emit()

    def _showRenameDialog(self):
        rename_dialog = MessageBoxEdit(self.tr('重命名'), self.text(), parent=resolve_ui_parent())
        if not rename_dialog.exec(): return
        oldtext = self.text()
        text = rename_dialog.getText()
        illegal_chars = r'[<>:"|?*\\\/]'
        if re.search(illegal_chars, text):
            Info_Bar.createWarningInfoBar(resolve_ui_parent(), self.tr('配置名称包含非法字符, 已去除'))
            text = re.sub(illegal_chars,'',text).strip()
        if not text:
            return  # 清洗后为空（纯非法字符输入）：放弃重命名，避免空名污染配置列表
        if not rename_config(oldtext, text):
            Info_Bar.createWarningInfoBar(resolve_ui_parent(), self.tr('重命名失败'))
            return
        self.setText(text)
        signal.fresh_settings.emit()


class RightTabBar(TabBar):
    """项目版 TabBar：宽度参数与日志面板同款（max 180 / min 90，库默认 sizeHint
    =maximumWidth——单 tab 即 180px，与日志"主日志"tab 视觉一致）；TabBar 自身
    Expanding 拿满标题栏空余，tab 富余时靠左紧凑、放不下时自动收缩均分。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setTabMaximumWidth(180)
        self.setTabMinimumWidth(90)
        self.setSelectedBackgroundColor(cfgGUI.themeColor.value)
        self.setCloseButtonDisplayMode(TabCloseButtonDisplayMode.ON_HOVER)
        cfgGUI.themeColorChanged.connect(self.setSelectedBackgroundColor)

    def setSelectedBackgroundColor(self, value):
        self.setTabSelectedBackgroundColor(value, value)

    def addSettingTab(self, routeKey: str, text: str, icon: Union[QIcon, str, FluentIconBase] = None):
        return self.insertSettingTab(-1, routeKey, text, icon)

    def insertSettingTab(self, index: int, routeKey: str, text: str,
                      icon: Union[QIcon, str, FluentIconBase] = None):
        if routeKey in self.itemMap:
            raise ValueError(f"The route key `{routeKey}` is duplicated.")
        if index == -1:
            index = len(self.items)
        if index <= self.currentIndex() and self.currentIndex() >= 0:
            self._currentIndex += 1

        item = SettingTabItem(text, self.view, icon)
        item.setRouteKey(routeKey)
        _w = self.tabMaximumWidth() if self.isScrollable() else self.tabMinimumWidth()
        item.setMinimumWidth(_w)
        item.setMaximumWidth(self.tabMaximumWidth())
        item.setShadowEnabled(self.isTabShadowEnabled())
        item.setCloseButtonDisplayMode(self.closeButtonDisplayMode)
        item.setSelectedBackgroundColor(
            self.lightSelectedBackgroundColor, self.darkSelectedBackgroundColor)
        item.pressed.connect(self._onItemPressed)
        item.closed.connect(lambda: self.tabCloseRequested.emit(self.items.index(item)))
        # 不设 stretch：tab 保持自身 sizeHint（tabMaximumWidth）——配置少时紧凑靠左，
        # 配置多到 sizeHint 总和超出标签区宽度时由布局收缩均分、正好占满
        self.itemLayout.insertWidget(index, item)
        self.items.insert(index, item)
        self.itemMap[routeKey] = item
        if len(self.items) == 1:
            self.setCurrentIndex(0)
        return item

    def removeTab(self, index: int):
        if not 0 <= index < len(self.items):
            return
        if index < self.currentIndex():
            self._currentIndex -= 1
        elif index == self.currentIndex():
            if self.currentIndex() > 0:
                self.setCurrentIndex(self.currentIndex() - 1)
            elif len(self.items) == 1:
                self._currentIndex = -1
            else:
                self.setCurrentIndex(1)
                self._currentIndex = 0
        item = self.items.pop(index)
        self.itemMap.pop(item.routeKey())
        qrouter.remove(item.routeKey())
        item.deleteLater()

        self.currentChanged.emit(self.currentIndex())
        self.update()


class ConfigTabBar(QWidget):
    """标题栏配置切换宿主：RightTabBar + 增删改切换逻辑。

    主题响应拆分为两条：明暗切换（themeChanged）只重刷 tab 文字颜色，
    不触发 load_config 重载配置。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tabBar = RightTabBar(self)
        # 标题栏无自身底色：TabBar 是 ScrollArea，透明化样式走 qss
        # （config_tab_bar.qss，压掉库 TAB_VIEW 的视口背景与边框，apply 注册后随主题自动重载）
        StyleSheet.CONFIG_TAB_BAR.apply(self.tabBar)
        # Ignored：sizeHint 不参与布局需求计算——TabBar 默认 sizeHint（432+，随
        # tab 数增长）会把整个标题栏布局的 sizeHint 需求撑到超过窗口宽，布局进入
        # 压缩模式、stretch 失效，本组件只按 sizeHint 取宽、加号右侧留大片空白。
        # 置 Ignored 后布局始终处于扩展模式，剩余空间由外层 stretch=1 全部交给
        # 本组件，TabBar 内部按库默认机制排 tab（富余靠左、放不下收缩均分）
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.tabBar, 1)

        self.tabBar.tabCloseRequested.connect(self.removeTab)
        self.tabBar.currentChanged.connect(self.onTabChanged)
        self.tabBar.tabAddRequested.connect(self.onTabAddRequested)
        # 明暗主题切换：仅重刷文字颜色（不重载配置）
        cfgGUI.themeChanged.connect(self.onThemeChanged)
        self.initConfig()

    def initConfig(self):
        config_names, current_config = get_config_list(), get_current_config()
        for config in config_names:
            self.addTab(config, config, None)
        self.setCurrentTab(current_config)

    def _applyTabColors(self):
        """按明暗主题与选中态刷新各 tab 文字颜色"""
        currentIndex = self.tabBar.currentIndex()
        normalColor = QColor(0, 0, 0) if theme() == Theme.LIGHT else QColor(255, 255, 255)
        for i in range(self.tabBar.count()):
            if i == currentIndex:
                self.tabBar.setTabTextColor(i, QColor(255, 255, 255))
            else:
                self.tabBar.setTabTextColor(i, normalColor)

    def onThemeChanged(self):
        self._applyTabColors()

    def setCurrentTab(self, routeKey: str):
        """编程式切换：与点击 tab 同语义，照常走 load_config"""
        self.tabBar.setCurrentTab(routeKey)
        self.onTabChanged()

    def addTab(self, routeKey: str, text: str, icon=None):
        self.tabBar.addSettingTab(routeKey, text, icon)

    def removeTab(self, index: int):
        if self.tabBar.count() > 1:
            config_name = self.tabBar.items[index].text()
            message_box = MessageBox(self.tr('确认删除'), self.tr('确定要删除配置 "{0}" 吗？').format(config_name), resolve_ui_parent())
            if message_box.exec():
                delete_config(config_name)
                self.tabBar.removeTab(index)
        else:
            Info_Bar.createWarningInfoBar(resolve_ui_parent(), self.tr('必需保留至少一个配置'))

    def onTabChanged(self):
        self._applyTabColors()
        if self.tabBar.count() > 0:
            load_config(self.tabBar.currentTab().text())

    def onTabAddRequested(self):
        """新建配置：仅建 UI 标签并切换——磁盘落盘由 load_config 首次切换时完成"""
        dialog = MessageBoxEdit(self.tr('添加配置'), '', self.window())
        if not dialog.exec(): return
        text = dialog.getText()
        if not text.strip():
            return
        for item in self.tabBar.items:
            if item.text() == text:
                Info_Bar.createWarningInfoBar(resolve_ui_parent(), self.tr('配置名称已存在'))
                return
        illegal_chars = r'[<>:"|?*\\\/]'
        if re.search(illegal_chars, text):
            Info_Bar.createWarningInfoBar(resolve_ui_parent(), self.tr('配置名称包含非法字符, 已去除'))
            text = re.sub(illegal_chars, '', text).strip()
        if not text:
            return
        self.addTab(text, text, None)
        self.setCurrentTab(text)
