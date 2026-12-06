# coding:utf-8
from PySide6.QtCore import QPropertyAnimation, Qt, Signal, QTimer
from scripts.task.service import task_service, TaskRequest
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QWidget, QLabel, QVBoxLayout, QHBoxLayout, QGraphicsOpacityEffect, QSizePolicy, QFrame
from qfluentwidgets import (IconWidget, TextWrap, FlowLayout, CardWidget,FluentIcon, ScrollArea)
from common.style_sheet import StyleSheet
from qfluentwidgets.components.widgets.flip_view import ScrollButton

class SampleCard(CardWidget):

    def __init__(self, icon, title, content, routeKey, index, parent=None):
        super().__init__(parent=parent)
        self.index = index
        self.routekey = routeKey

        self._isDragging = False
        self._isLongPress = False
        self._dragStartPosition = None
        self._dragThreshold = 10  # 拖动阈值（像素）
        self._longPressThreshold = 500  # 长按阈值（毫秒）
        self._longPressTimer = QTimer()
        self._longPressTimer.timeout.connect(self._onLongPress)

        self.iconWidget = IconWidget(icon, self)
        self.iconOpacityEffect = QGraphicsOpacityEffect(self)
        self.iconOpacityEffect.setOpacity(1)
        self.iconWidget.setGraphicsEffect(self.iconOpacityEffect)

        self.titleLabel = QLabel(title, self)
        self.titleOpacityEffect = QGraphicsOpacityEffect(self)
        self.titleOpacityEffect.setOpacity(1)
        self.titleLabel.setGraphicsEffect(self.titleOpacityEffect)

        self.contentLabel = QLabel(TextWrap.wrap(content, 23, False)[0], self)

        self.hBoxLayout = QHBoxLayout(self)
        self.vBoxLayout = QVBoxLayout()

        self.setFixedSize(244, 90)
        self.iconWidget.setFixedSize(48, 48)

        self.hBoxLayout.setSpacing(28)
        self.hBoxLayout.setContentsMargins(20, 0, 0, 0)
        self.vBoxLayout.setSpacing(2)
        self.vBoxLayout.setContentsMargins(0, 0, 0, 0)
        self.vBoxLayout.setAlignment(Qt.AlignVCenter)

        self.hBoxLayout.setAlignment(Qt.AlignVCenter)
        self.hBoxLayout.addWidget(self.iconWidget)
        self.hBoxLayout.addLayout(self.vBoxLayout)
        self.vBoxLayout.addStretch(1)
        self.vBoxLayout.addWidget(self.titleLabel)
        self.vBoxLayout.addWidget(self.contentLabel)
        self.vBoxLayout.addStretch(1)

        self.titleLabel.setObjectName('titleLabel')
        self.contentLabel.setObjectName('contentLabel')
        StyleSheet.SAMPLE_CARD.apply(self)

    def _onLongPress(self):
        self._isLongPress = True
        self._longPressTimer.stop()

    def mousePressEvent(self, e):
        super().mousePressEvent(e)
        self._isDragging = False
        self._isLongPress = False
        self._dragStartPosition = e.pos()
        self._longPressTimer.start(self._longPressThreshold)

    def mouseMoveEvent(self, e):
        super().mouseMoveEvent(e)
        if not self._dragStartPosition:
            return

        distance = (e.pos() - self._dragStartPosition).manhattanLength()
        if distance > self._dragThreshold:
            self._isDragging = True
            self._longPressTimer.stop()  # 发生拖动时停止长按计时器

    def mouseReleaseEvent(self, e):
        super().mouseReleaseEvent(e)
        self._longPressTimer.stop()

        # 只有在没有拖动且不是长按的情况下才触发点击事件
        if not self._isDragging and not self._isLongPress:
            task_service.submit(TaskRequest(
                task=self.routekey, display_name=self.titleLabel.text()))

        self._isDragging = False
        self._isLongPress = False
        self._dragStartPosition = None

    def enterEvent(self, event):
        super().enterEvent(event)
        self.setCursor(Qt.PointingHandCursor)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.setCursor(Qt.ArrowCursor)
        self._longPressTimer.stop()


class SampleCardView(QWidget):

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.vBoxLayout = QVBoxLayout(self)
        self.flowLayout = FlowLayout()

        self.vBoxLayout.setContentsMargins(36, 0, 36, 0)
        self.vBoxLayout.setSpacing(10)
        self.flowLayout.setContentsMargins(0, 0, 0, 0)
        self.flowLayout.setHorizontalSpacing(12)
        self.flowLayout.setVerticalSpacing(12)

        self.vBoxLayout.addLayout(self.flowLayout, 1)


    def addSampleCard(self, icon, title, content, routeKey, index):
        card = SampleCard(icon, title, content, routeKey, index, self)
        self.flowLayout.addWidget(card)

class CarouselWidget(QWidget):
    """ 循环滚动布局组件 """
    
    currentIndexChanged = Signal(int)
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self._currentIndex = 0
        self._widgets = []
        self._spacing = 10
        self._isLoop = True
        self.isHover = False
        self._isAnimating = False
        self._isDragging = False
        self._dragStartPos = None
        self._dragStartScroll = 0
        self._dragThreshold = 10  # 拖动阈值

        self._initUI()

    def _initUI(self):
        self.mainLayout = QHBoxLayout(self)
        self.mainLayout.setContentsMargins(0, 0, 0, 0)
        self.mainLayout.setSpacing(0)

        self.preButton = ScrollButton(FluentIcon.CARE_LEFT_SOLID, self)
        self.preButton.setFixedSize(16, 38)
        self.preButton.clicked.connect(self.scrollPrevious)
        self.preButton.setOpacity(0)

        self.scrollArea = ScrollArea(self)
        self.scrollArea.setFrameShape(QFrame.NoFrame)
        self.scrollArea.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scrollArea.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scrollArea.setWidgetResizable(True)

        self.contentWidget = QWidget()
        self.contentLayout = QHBoxLayout(self.contentWidget)
        self.contentLayout.setContentsMargins(0, 0, 0, 0)
        self.contentLayout.setSpacing(self._spacing)

        self.scrollArea.setWidget(self.contentWidget)

        self.nextButton = ScrollButton(FluentIcon.CARE_RIGHT_SOLID, self)
        self.nextButton.setFixedSize(16, 38)
        self.nextButton.clicked.connect(self.scrollNext)
        self.nextButton.setOpacity(0)

        self.mainLayout.addWidget(self.scrollArea, 1)

        self.scrollAnimation = QPropertyAnimation(self.scrollArea.horizontalScrollBar(), b"value")
        self.scrollAnimation.setDuration(500)
        self.scrollAnimation.finished.connect(self._onScrollFinished)
        self.preButton.raise_()  # 确保按钮在最上层
        self.nextButton.raise_()  # 确保按钮在最上层

        
    def addWidget(self, widget: QWidget):
        widget.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._widgets.append(widget)
        self.contentLayout.addWidget(widget)

        self._updateHeight()

        if len(self._widgets) == 1:
            self._currentIndex = 0
            self.currentIndexChanged.emit(0)
            self._updateButtonVisibility()

    def removeWidget(self, widget: QWidget):
        if widget in self._widgets:
            index = self._widgets.index(widget)
            self._widgets.remove(widget)
            self.contentLayout.removeWidget(widget)
            widget.deleteLater()

            if index < self._currentIndex:
                self._currentIndex -= 1
            elif index == self._currentIndex and self._currentIndex >= len(self._widgets):
                self._currentIndex = len(self._widgets) - 1

            self._updateHeight()
            self._updateButtonVisibility()

    def setCurrentIndex(self, index: int):
        if not self._widgets or not 0 <= index < len(self._widgets):
            return

        self._currentIndex = index
        self._scrollToIndex(index)
        self.currentIndexChanged.emit(index)
        self._updateButtonVisibility()

    def scrollPrevious(self):
        if not self._widgets or self._isAnimating:
            return

        current_scroll = self.scrollArea.horizontalScrollBar().value()
        max_scroll = self.contentWidget.width() - self.scrollArea.viewport().width()

        if current_scroll == 0:
            # 滚动到最右侧
            self._scrollToIndex(len(self._widgets) - 1)
            return
        if current_scroll >= max_scroll:
            # 计算当前视图中第一个可见的卡片索引
            first_visible_index = 0
            for i, widget in enumerate(self._widgets):
                widget_pos = widget.pos()
                if widget_pos.x() >= max_scroll:
                    first_visible_index = i
                    break
        else: first_visible_index = self._currentIndex
        # 计算前一个未完全显示的卡片索引
        prev_index = max(0, first_visible_index - 1)

        self._scrollToIndex(prev_index)

    def scrollNext(self):
        if not self._widgets or self._isAnimating:
            return

        max_scroll = self.contentWidget.width() - self.scrollArea.viewport().width()
        current_scroll = self.scrollArea.horizontalScrollBar().value()

        if current_scroll >= max_scroll:
            # 滚动到最左侧
            self._scrollToIndex(0)
        elif self._currentIndex < len(self._widgets) - 1:
            self._scrollToIndex(self._currentIndex + 1)

    def _scrollToIndex(self, index: int):
        if not 0 <= index < len(self._widgets):
            return

        self._currentIndex = index
        widget = self._widgets[index]

        current_scroll = self.scrollArea.horizontalScrollBar().value()
        viewport_width = self.scrollArea.viewport().width()

        widget_pos = widget.pos()
        widget_width = widget.width()

        scroll_value = widget_pos.x()  # 默认滚动到widget的左边缘

        if widget_pos.x() < current_scroll:
            scroll_value = widget_pos.x()
        elif widget_pos.x() + widget_width > current_scroll + viewport_width:
            scroll_value = widget_pos.x() + widget_width - viewport_width
        else:
            # Widget已经在可见区域内，仍然执行滚动到widget的左边缘
            scroll_value = widget_pos.x()

        max_scroll = self.contentWidget.width() - viewport_width
        scroll_value = max(0, min(scroll_value, max_scroll))

        self._isAnimating = True
        self.scrollAnimation.setEndValue(scroll_value)
        self.scrollAnimation.start()

    def _onScrollFinished(self):
        self._isAnimating = False
        self.currentIndexChanged.emit(self._currentIndex)
        self._updateButtonVisibility()

    def _updateHeight(self):
        if self._widgets:
            max_height = max(w.height() for w in self._widgets)
            self.setFixedHeight(max_height)
            self.scrollArea.setFixedHeight(max_height)

            h = self.height()
            bw = self.preButton.width()
            self.preButton.setFixedHeight(h)
            self.nextButton.setFixedHeight(h)

            # 按钮位置调整到滚动区域边缘内侧
            scroll_x = self.scrollArea.x()
            scroll_width = self.scrollArea.width()
            self.preButton.move(scroll_x, 0)
            self.nextButton.move(scroll_x + scroll_width - bw, 0)

    def _updateButtonVisibility(self):
        if not self._widgets:
            self.preButton.fadeOut()
            self.nextButton.fadeOut()
            return
            
        if self._isLoop:
            if self.isHover:
                self.preButton.fadeIn()
                self.nextButton.fadeIn()
            else:
                self.preButton.fadeOut()
                self.nextButton.fadeOut()
        else:
            if self._currentIndex > 0:
                self.preButton.fadeIn() if self.isHover else self.preButton.fadeOut()
            else:
                self.preButton.fadeOut()
                
            if self._currentIndex < len(self._widgets) - 1:
                self.nextButton.fadeIn() if self.isHover else self.nextButton.fadeOut()
            else:
                self.nextButton.fadeOut()
                
    def setSpacing(self, spacing: int):
        self._spacing = spacing
        self.contentLayout.setSpacing(spacing)

    def setLoop(self, loop: bool):
        self._isLoop = loop
        self._updateButtonVisibility()

    def currentIndex(self) -> int:
        return self._currentIndex

    def count(self) -> int:
        return len(self._widgets)

    def widget(self, index: int) -> QWidget:
        if 0 <= index < len(self._widgets):
            return self._widgets[index]
        return None

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._isDragging = True
            self._dragStartPos = e.pos()
            self._dragStartScroll = self.scrollArea.horizontalScrollBar().value()
            if self._isAnimating:
                self.scrollAnimation.stop()
                self._isAnimating = False

    def mouseMoveEvent(self, e):
        if not self._isDragging or not self._dragStartPos:
            return

        distance = self._dragStartPos.x() - e.pos().x()
        if abs(distance) > self._dragThreshold:
            new_scroll = self._dragStartScroll + distance
            max_scroll = self.contentWidget.width() - self.scrollArea.viewport().width()
            new_scroll = max(0, min(new_scroll, max_scroll))
            self.scrollArea.horizontalScrollBar().setValue(new_scroll)


    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self._isDragging:
            self._isDragging = False
            self._dragStartPos = None

            current_scroll = self.scrollArea.horizontalScrollBar().value()
            max_scroll = self.contentWidget.width() - self.scrollArea.viewport().width()

            current_scroll = max(0, min(current_scroll, max_scroll))

            # 计算最近的卡片位置
            widget_positions = []
            for widget in self._widgets:
                widget_pos = widget.pos().x()
                widget_width = widget.width()
                left_edge = widget_pos
                right_edge = widget_pos + widget_width
                widget_positions.append((left_edge, right_edge))

            # 找到最接近当前滚动位置的卡片位置
            min_distance = float('inf')
            target_scroll = current_scroll

            for left, right in widget_positions:
                distance_left = abs(current_scroll - left)
                distance_right = abs(current_scroll - right)

                if distance_left < min_distance:
                    min_distance = distance_left
                    target_scroll = left
                if distance_right < min_distance:
                    min_distance = distance_right
                    target_scroll = right

            target_scroll = max(0, min(target_scroll, max_scroll))

            self._isAnimating = True
            self.scrollAnimation.setEndValue(target_scroll)
            self.scrollAnimation.start()

            for i, widget in enumerate(self._widgets):
                widget_pos = widget.pos().x()
                if abs(target_scroll - widget_pos) < widget.width() / 2:
                    self._currentIndex = i
                    break


    def wheelEvent(self, e: QWheelEvent):
        if self._isAnimating or self._isDragging:
            return

        if e.angleDelta().y() < 0:
            self.scrollNext()
        else:
            self.scrollPrevious()

    def enterEvent(self, e):
        super().enterEvent(e)
        self.isHover = True
        self._updateButtonVisibility()

    def leaveEvent(self, e):
        super().leaveEvent(e)
        self.isHover = False
        self._updateButtonVisibility()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._widgets:
            self._scrollToIndex(self._currentIndex)
            self._updateHeight()

    def showEvent(self, e):
        super().showEvent(e)
        # 确保按钮在显示时处于正确的透明度状态
        if self._widgets:
            self._updateButtonVisibility()

class CarouselCardView(QWidget):

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.vBoxLayout = QVBoxLayout(self)
        self.flipView = CarouselWidget()

        self.vBoxLayout.setContentsMargins(36, 0, 36, 0)
        self.vBoxLayout.addWidget(self.flipView, 1)
        StyleSheet.SAMPLE_CARD.apply(self)

    def addSampleCard(self, icon, title, content, routeKey, index):
        card = SampleCard(icon, title, content, routeKey, index, self)
        self.flipView.addWidget(card)
        self.setFixedHeight(self.flipView.preButton.height())
