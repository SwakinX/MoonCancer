# coding: utf-8
"""模拟器进程选择对话框：pymem 附加时存在多个同名进程时弹出，
已被其他配置占用的进程显示标记并禁选。"""
from typing import List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QListWidgetItem
from qfluentwidgets import MessageBoxBase, ListWidget

from .info_bar import resolve_ui_parent


def _resolve_parent(parent=None):
    """解析弹窗父级：MaskDialogBase 要求 parent 必须有 width()，
    主窗口失焦时 activeWindow() 可能返回 None，需按顶层窗口查找主窗口。"""
    return resolve_ui_parent(parent)


class ProcessSelectDialog(MessageBoxBase):
    """多模拟器进程选择对话框

    entries: 结构化候选 [{'pid', 'name', 'start', 'owner', 'last_used', 'enabled'}]
    显示文案在此用 self.tr() 组装（QObject 上下文，翻译标记正确）。
    config_name: 请求附加的配置名，以主题色大字号突出显示。"""

    def __init__(self, entries: List[dict], title: str = None, config_name: str = None, parent=None):
        from qfluentwidgets import SubtitleLabel, TitleLabel, themeColor
        super().__init__(_resolve_parent(parent))
        self._entries = entries
        self._selected_pid: Optional[int] = None

        base_title = title or self.tr("检测到多个模拟器进程，请选择要附加的进程")
        if config_name:
            # 配置名用主题色 + 加大字号突出显示，一眼分辨是哪个配置在请求附加
            self.configLabel = TitleLabel(config_name, self)
            self.configLabel.setStyleSheet(f'color: {themeColor().name()};')
            self.viewLayout.addWidget(self.configLabel)
        self.titleLabel = SubtitleLabel(base_title, self)
        self.viewLayout.addWidget(self.titleLabel)

        # 保证候选条目（PID/进程名/启动时间/占用标记）能完整显示
        self.widget.setMinimumWidth(640)

        self.listWidget = ListWidget(self)
        self.listWidget.setFixedHeight(min(40 + 28 * len(entries), 260))

        for e in entries:
            text = self.tr("PID {pid}   {name}   启动于 {start}").format(
                pid=e['pid'], name=e['name'], start=e['start'])
            if e.get('owner'):
                text += '   ' + self.tr("使用中：{name}").format(name=e['owner'])
            elif e.get('last_used'):
                text += '   ' + self.tr("上次使用：{name}").format(name=e['last_used'])
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, e['pid'])
            if not e.get('enabled', True):
                item.setFlags(item.flags() & ~Qt.ItemIsEnabled & ~Qt.ItemIsSelectable)
            self.listWidget.addItem(item)

        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.listWidget)

        self.yesButton.setText(self.tr("附加"))
        self.cancelButton.setText(self.tr("取消"))
        self.listWidget.currentRowChanged.connect(self._onRowChanged)
        self.listWidget.itemDoubleClicked.connect(lambda _: self.accept())

        # 默认选中第一个可用项
        for i in range(self.listWidget.count()):
            if self.listWidget.item(i).flags() & Qt.ItemIsEnabled:
                self.listWidget.setCurrentRow(i)
                break
        self._enableYes()

    def _onRowChanged(self, row):
        self._enableYes()

    def _enableYes(self):
        item = self.listWidget.currentItem()
        self.yesButton.setEnabled(item is not None and bool(item.flags() & Qt.ItemIsEnabled))

    def accept(self):
        item = self.listWidget.currentItem()
        if item is not None and item.flags() & Qt.ItemIsEnabled:
            self._selected_pid = item.data(Qt.UserRole)
        super().accept()

    def selected_pid(self) -> Optional[int]:
        return self._selected_pid


def show_process_select(entries: List[dict], config_name: str = None, on_created=None) -> Optional[int]:
    """弹出进程选择对话框，返回所选 pid；取消返回 None。

    配置名以主题色大字号突出显示；窗口强制置顶，确保被模拟器遮挡时也能看到。
    on_created：对话框创建后、进入模态循环前以对话框为入参调用（主线程）——
    等待方借此拿到句柄以便程序化关窗（停止令牌/外部代答）；其返回 False 表示
    关闭请求先于创建到达，此时不弹直接返回 None（QDialog.exec 会重置进入前
    的 reject，事后关窗不可靠，必须在 exec 前拦截）。"""
    dialog = ProcessSelectDialog(entries, config_name=config_name)
    base = ProcessSelectDialog.tr('检测到多个模拟器进程，请选择要附加的进程')
    dialog.setWindowTitle(f'[{config_name}] {base}' if config_name else base)
    dialog.setWindowFlags(dialog.windowFlags() | Qt.WindowStaysOnTopHint)
    if on_created is not None and on_created(dialog) is False:
        dialog.deleteLater()
        return None
    if dialog.exec():
        return dialog.selected_pid()
    return None
