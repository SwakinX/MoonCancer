from qfluentwidgets.components.widgets.combo_box import ComboBox, ComboBoxMenu
from qfluentwidgets.components.widgets.menu import MenuAnimationType
from typing import Iterable, Set, List, Union, Sequence

from PySide6.QtCore import Qt, QPoint,Signal,QSize
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QAbstractItemView

# 自定义菜单类：重写点击行为，避免关闭菜单 / 触发 QAction
class MultiSelectionComboBoxMenu(ComboBoxMenu):
    def __init__(self, parent=None):
        super().__init__(parent=parent)
        # 默认把 view 设为多选视觉模式
        try:
            # parent 可能是 MultiSelectionComboBox
            if getattr(parent, "_maxSelections", -1) == 0:
                return
            self.view.setSelectionMode(QAbstractItemView.MultiSelection)
        except Exception:
            pass

    def _onItemClicked(self, item):
        """Override to avoid closing menu and triggering action.
        Call parent._onMenuItemToggled if available to let Combo 控件维护状态."""
        action = item.data(Qt.UserRole)  # type: QAction
        # 如果 action 不在 action 列表或不可用则忽略（保持与 RoundMenu 行为一致）
        if action not in self._actions or not action.isEnabled():
            return

        # 如果是自定义 widget 且不可选，忽略
        try:
            widget = self.view.itemWidget(item)
        except Exception:
            widget = None
        if widget and not action.property('selectable'):
            return

        # 计算索引并回调父控件进行逻辑处理（父控件为 MultiSelectionComboBox）
        try:
            idx = self.view.row(item)
        except Exception:
            idx = -1

        parent = self.parent()
        if idx >= 0 and hasattr(parent, "_onMenuItemToggled"):
            try:
                # 由父控件处理选择逻辑，父控件返回 True 表示已切换选中状态，
                # 返回 False 表示被拒绝（例如达到最大选择数），此时不改变视觉。
                allowed = parent._onMenuItemToggled(idx)
                if allowed:
                    return
                else:
                    item.setSelected(not item.isSelected())
                    return
            except Exception:
                # fallback：仅切换选中视觉
                item.setSelected(not item.isSelected())
        else:
            item.setSelected(not item.isSelected())

    def exec(self, pos, ani=True, aniType=MenuAnimationType.DROP_DOWN):
        return super().exec(pos, ani, aniType)

class MultiSelectionComboBox(ComboBox):
    """ 多选下拉框
    - 继承自 qfluentwidgets.components.widgets.combo_box.ComboBox
    - 支持多选 API：setCurrentIndex / setCurrentText / findText 接受单值或可迭代值
    - 单选模式：self._maxSelections == 0 时保持原有单选行为（直接调用父类）
    """
    currentIndexChanged = Signal(object)
    currentTextChanged = Signal(object)
    def __init__(self, parent=None, maxSelections: int = -1):
        super().__init__(parent=parent)
        self._selected: Set[int] = set()
        self._maxSelections = maxSelections

    def _createComboMenu(self):
        menu = MultiSelectionComboBoxMenu(self)
        menu.view.setIconSize(QSize(24, 24))  # 礼装模板图放大（菜单默认 14px 看不清）
        return menu

    def setMaxSelections(self, n: int):
        self._maxSelections = n

    def maxSelections(self) -> int:
        return self._maxSelections

    def selectedIndices(self) -> List[int]:
        return sorted(self._selected)

    def selectedTexts(self) -> List[str]:
        return [self.itemText(i) for i in self.selectedIndices()]

    def selectedData(self) -> List:
        """选中项的存储值（显示文本经翻译后配置应存 userData 而非文本）"""
        return [self.itemData(i) for i in self.selectedIndices()]

    def setCurrentData(self, values) -> None:
        """按存储值设置选中项（与 setCurrentText 的按文本匹配相对）"""
        indices = []
        for v in values:
            for i in range(self.count()):
                if self.itemData(i) == v:
                    indices.append(i)
                    break
        self.setCurrentIndex(indices)

    def clearSelection(self):
        self._selected.clear()
        self._updateDisplayText()
        # 同步视图（若菜单仍打开）
        if self.dropMenu:
            try:
                for i in range(self.count()):
                    it = self.dropMenu.view.item(i)
                    if it:
                        it.setSelected(False)
            except Exception:
                pass

    def setSelectedIndices(self, indices: Iterable[int]):
        self.setCurrentIndex(indices)

    def _updateDisplayText(self):
        if not self._selected:
            # 无选择时显示 placeholder（或空）
            text = getattr(self, "_placeholderText", "")
            self._updateTextState(True)
            self.setText(text)
        else:
            texts = [self.itemText(i) for i in self.selectedIndices()]
            self._updateTextState(False)
            self.setText(", ".join(texts))

    def findText(self, text: Union[str, Sequence]) -> Union[int, List[int]]:
        """ 支持传入单个字符串或可迭代字符串列表，返回对应索引或索引列表 """
        if isinstance(text, (list, tuple, set)):
            return [super().findText(t) for t in text]
        return super().findText(text)

    # 支持传入单索引或索引序列；单值且单选模式直接调用父类
    def setCurrentIndex(self, index: Union[int, Iterable[int]]):
        if isinstance(index, int):
            if index < 0 or self._maxSelections == 0:
                return super().setCurrentIndex(index)

            # multi-mode single int -> toggle selection
            if index >= self.count():
                return 
            if not self.items[index].isEnabled:
                return

            if index in self._selected:
                self._selected.remove(index)
                if self.dropMenu:
                    try:
                        it = self.dropMenu.view.item(index)
                        if it:
                            it.setSelected(False)
                    except Exception:
                        pass
            else:
                if self._maxSelections > 0 and len(self._selected) >= self._maxSelections:
                    # 拒绝新增
                    return
                self._selected.add(index)
                if self.dropMenu:
                    try:
                        it = self.dropMenu.view.item(index)
                        if it:
                            it.setSelected(True)
                    except Exception:
                        pass
            self.currentIndexChanged.emit(self.selectedIndices())
            self.currentTextChanged.emit(self.selectedTexts())
            # 更新按钮上的文本，但不关闭菜单
            self._updateDisplayText()
            return

        # iterable -> set selection set (replace)
        if isinstance(index, (list, tuple, set)):
            indices = [i for i in index if 0 <= i < self.count() and self.items[i].isEnabled]
            if self._maxSelections > 0 and len(indices) > self._maxSelections:
                indices = indices[:self._maxSelections]
            self._selected = set(indices)
            if self.dropMenu:
                try:
                    for i in range(self.count()):
                        it = self.dropMenu.view.item(i)
                        if it:
                            it.setSelected(i in self._selected)
                except Exception:
                    pass
            self._updateDisplayText()
            return

        # fallback: ignore invalid types
        return

    # 支持传入单字符串或字符串序列
    def setCurrentText(self, text: Union[str, Sequence]):
        if isinstance(text, (list, tuple, set)):
            indices = []
            for t in text:
                idx = super().findText(t)
                if idx >= 0:
                    indices.append(idx)
            self.setCurrentIndex(indices)
        else:
            idx = super().findText(text)
            if idx < 0:
                return
            self.setCurrentIndex(idx)
    def addItems(self, texts: Iterable[str]):
        super().addItems(texts)
        if self._maxSelections != 0:
            self.clearSelection()
    # 统一走 setCurrentIndex 入口
    def _onMenuItemToggled(self, idx: int) -> bool:
        """Called by menu. 返回 True 表示已处理（包括切换），False 表示拒绝（例如达到上限）"""
        if idx < 0 or idx >= self.count():
            return False
        if not self.items[idx].isEnabled:
            return False
        
        # 单选模式：委托给父类的单选行为（父类会更新文本和信号）
        if self._maxSelections == 0:
            super().setCurrentIndex(idx)
            return True
        if idx in self._selected:
            self.setCurrentIndex(idx)
            return True
        else:
            if self._maxSelections > 0 and len(self._selected) >= self._maxSelections:
                # 达到最大选择，拒绝这次切换
                return False
            self.setCurrentIndex(idx)
            return True

    def _showComboMenu(self):
        """ 重写下拉菜单构建逻辑，使用自定义菜单类 """
        if not self.items:
            return

        menu = self._createComboMenu()
        # 添加普通 QAction（不要 setCheckable，这样不引入复选框视觉）
        for i, item in enumerate(self.items):
            action = QAction(item.icon, item.text, menu)
            action.setEnabled(item.isEnabled)
            menu.addAction(action)

        # 同步初始已选到 view（menu.view.item(i) 假定存在 QListWidgetItem 风格接口）
        try:
            for idx in self._selected:
                it = menu.view.item(idx)
                if it:
                    it.setSelected(True)
        except Exception:
            pass

        if menu.view.width() < self.width():
            menu.view.setMinimumWidth(self.width())
            menu.adjustSize()

        menu.setMaxVisibleItems(self.maxVisibleItems())
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.closedSignal.connect(self._onDropMenuClosed)
        self.dropMenu = menu

        # 使用原 ComboBox 的坐标计算与弹出动画逻辑
        x = -menu.width()//2 + menu.layout().contentsMargins().left() + self.width()//2
        pd = self.mapToGlobal(QPoint(x, self.height()))
        hd = menu.view.heightForAnimation(pd, MenuAnimationType.DROP_DOWN)

        pu = self.mapToGlobal(QPoint(x, 0))
        hu = menu.view.heightForAnimation(pu, MenuAnimationType.PULL_UP)

        if hd >= hu:
            menu.view.adjustSize(pd, MenuAnimationType.DROP_DOWN)
            menu.exec(pd, aniType=MenuAnimationType.DROP_DOWN)
        else:
            menu.view.adjustSize(pu, MenuAnimationType.PULL_UP)
            menu.exec(pu, aniType=MenuAnimationType.PULL_UP)