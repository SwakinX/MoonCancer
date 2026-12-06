# coding:utf-8
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout, QWidget, QHBoxLayout

from qfluentwidgets import IconWidget, FluentIcon, SingleDirectionScrollArea
from common.style_sheet import StyleSheet


class LinkCard(QFrame):

    def __init__(self, icon, title, content, url, parent=None):
        super().__init__(parent=parent)
        self.url = QUrl(url)
        self.setFixedSize(150, 180)
        self.iconWidget = IconWidget(icon, self)
        self.titleLabel = QLabel(title, self)
        # 按卡片实际宽度自动换行（替代原 18 字符硬折行），文字尽量铺满行宽
        self.contentLabel = QLabel(content, self)
        self.contentLabel.setWordWrap(True)
        self.contentLabel.setToolTip(content)
        self.urlWidget = IconWidget(FluentIcon.LINK, self)

        self.__initWidget()

    def __initWidget(self):
        self.setCursor(Qt.PointingHandCursor)

        self.iconWidget.setFixedSize(65, 65)
        self.urlWidget.setFixedSize(16, 16)

        self.vBoxLayout = QVBoxLayout(self)
        self.vBoxLayout.setSpacing(0)
        self.vBoxLayout.setContentsMargins(10, 10, 8, 10)
        self.vBoxLayout.addWidget(self.iconWidget)
        self.vBoxLayout.addSpacing(10)
        self.vBoxLayout.addWidget(self.titleLabel)
        self.vBoxLayout.addSpacing(6)
        self.vBoxLayout.addWidget(self.contentLabel, 1)
        self.urlWidget.move(125, 145)

        self.titleLabel.setObjectName('titleLabel')
        self.contentLabel.setObjectName('contentLabel')

    def resizeEvent(self, e):
        # 链接图标跟随卡片右下角（不写死坐标）
        self.urlWidget.move(self.width() - 25, self.height() - 25)
        super().resizeEvent(e)

    def mouseReleaseEvent(self, e):
        super().mouseReleaseEvent(e)
        QDesktopServices.openUrl(self.url)


class LinkCardView(SingleDirectionScrollArea):

    def __init__(self, parent=None):
        super().__init__(parent, Qt.Horizontal)
        self.view = QWidget(self)
        self.hBoxLayout = QHBoxLayout(self.view)

        self.hBoxLayout.setContentsMargins(36, 0, 0, 0)
        self.hBoxLayout.setSpacing(12)
        self.hBoxLayout.setAlignment(Qt.AlignLeft)

        self.setWidget(self.view)
        self.setWidgetResizable(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        self.view.setObjectName('view')
        StyleSheet.LINK_CARD.apply(self)

    def addCard(self, icon, title, content, url):
        card = LinkCard(icon, title, content, url, self.view)
        self.hBoxLayout.addWidget(card, 0, Qt.AlignLeft)
