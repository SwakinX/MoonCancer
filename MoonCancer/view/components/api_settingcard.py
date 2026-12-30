# coding:utf-8
"""开放接口设置卡：访问令牌卡（掩码展示 config/api.json 的 token）。

token 权威存 config/api.json（api/auth.py），本卡只读展示 + 复制/重新生成，
不落盘 gui.json。开放接口组其余卡片（开关/端口/自动暂停/确认超时）直接用
qfluentwidgets 自带 SwitchSettingCard / RangeSettingCard 绑 cfgGUI 的 Api 组，
见 view/setting_interface.py。"""
from typing import Union

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication
from qfluentwidgets import (SettingCard, FluentIconBase, PushButton, MessageBox,
                            InfoBar)

from api import auth
from common.logger import get_logger

logger = get_logger('ApiTokenSettingCard')


class ApiTokenSettingCard(SettingCard):
    """访问令牌设置卡：显示掩码 token，支持复制到剪贴板与重新生成。

    - 未生成（无 config/api.json）：内容显示"未生成"；
    - 已生成：内容显示掩码（前4…后2，如 a3f9…c2），复制按钮写入完整 token；
    - 重新生成：确认弹窗 → api.auth.regenerate_token（旧 token 立即失效）。"""

    tokenChanged = Signal(str)

    def __init__(self, icon: Union[str, QIcon, FluentIconBase], title, content=None, parent=None):
        super().__init__(icon, title, content, parent)
        self.copyButton = PushButton(self.tr('复制'), self)
        self.regenerateButton = PushButton(self.tr('重新生成'), self)
        self.hBoxLayout.addWidget(self.copyButton, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(8)
        self.hBoxLayout.addWidget(self.regenerateButton, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(16)

        self.copyButton.clicked.connect(self._onCopy)
        self.regenerateButton.clicked.connect(self._onRegenerate)
        self.refresh()

    def refresh(self):
        """按 config/api.json 现状刷新掩码显示（开启接口生成 token 后调用）"""
        masked = auth.current_token_masked()
        self.setContent(masked or self.tr('未生成'))
        self.tokenChanged.emit(masked)

    def setContent(self, content: str):
        """基类 setContent 只切内容标签显隐、不调定高（定高仅构造时按有无
        content 设一次）；本卡构造时无 content、掩码由 refresh 事后填入，
        需随内容同步定高，否则两行文字挤在单行卡的 50px 里"""
        super().setContent(content)
        self.setFixedHeight(70 if content else 50)

    def _onCopy(self):
        token = auth.current_token()
        if not token:
            InfoBar.warning(
                self.tr('访问令牌'),
                self.tr('尚未生成访问令牌，先开启上方"启用 MCP 服务"'),
                duration=3000,
                parent=self._toast_parent())
            return
        QApplication.clipboard().setText(token)
        logger.info('访问令牌已复制到剪贴板')
        InfoBar.success(
            self.tr('已复制'),
            self.tr('访问令牌已复制到剪贴板'),
            duration=2000,
            parent=self._toast_parent())

    def _onRegenerate(self):
        box = MessageBox(
            self.tr('重新生成访问令牌'),
            self.tr('旧令牌将立即失效，使用旧令牌的客户端需要更换，是否继续？'),
            self.window())
        if not box.exec():
            return
        try:
            auth.regenerate_token()
        except Exception as e:
            logger.warning(f'访问令牌重新生成失败: {e!r}')
            InfoBar.error(
                self.tr('操作失败'),
                self.tr('访问令牌生成失败: {0}').format(repr(e)[:120]),
                duration=4000,
                parent=self._toast_parent())
            return
        self.refresh()
        logger.info('访问令牌已重新生成（旧令牌失效）')
        InfoBar.success(
            self.tr('已重新生成'),
            self.tr('访问令牌已更新，旧令牌已立即失效'),
            duration=3000,
            parent=self._toast_parent())

    def _toast_parent(self):
        """提示条父级：顶层窗口（测试等无窗口场景退回卡片自身）"""
        return self.window()
