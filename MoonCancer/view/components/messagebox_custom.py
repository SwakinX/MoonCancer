from PySide6.QtCore import Qt, QUrl
from PySide6.QtWidgets import QLabel,QFileDialog, QApplication
from PySide6.QtGui import QPixmap, QDesktopServices, QTextOption
from qfluentwidgets import MessageBox, LineEdit, BodyLabel, EditableComboBox, FluentStyleSheet, PushButton, TextBrowser
from common.const import VERSION, FEEDBACK_URL, AUTHOR_URL, AUTHOR, SPONSOR_URL
from common.logger import get_logger
from scripts.task.schedule import ScriptStop
logger = get_logger('MessageBox')
from typing import Optional

class MessageBoxImage(MessageBox):
    def __init__(self, title: str, content: str, image: Optional[str | QPixmap], parent=None):
        super().__init__(title, content, parent)
        if image is not None:
            self.imageLabel = QLabel(parent)
            if isinstance(image, QPixmap):
                self.imageLabel.setPixmap(image)
            elif isinstance(image, str):
                self.imageLabel.setPixmap(QPixmap(image))
            else:
                raise ValueError("Unsupported image type.")
            self.imageLabel.setScaledContents(True)

            imageIndex = self.vBoxLayout.indexOf(self.textLayout) + 1
            self.vBoxLayout.insertWidget(imageIndex, self.imageLabel, 0, Qt.AlignCenter)


class MessageBoxHtml(MessageBox):
    def __init__(self, title: str, content: str, parent=None):
        super().__init__(title, content, parent)

        self.buttonLayout.removeWidget(self.yesButton)
        self.buttonLayout.removeWidget(self.cancelButton)
        self.textLayout.removeWidget(self.contentLabel)
        self.contentLabel.clear()

        self.contentLabel = BodyLabel(content, parent)
        self.contentLabel.setObjectName("contentLabel")
        self.contentLabel.setOpenExternalLinks(True)
        self.contentLabel.linkActivated.connect(self.open_url)
        self.contentLabel.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        FluentStyleSheet.DIALOG.apply(self.contentLabel)

        self.buttonLayout.addWidget(self.cancelButton, 1, Qt.AlignVCenter)
        self.buttonLayout.addWidget(self.yesButton, 1, Qt.AlignVCenter)
        self.textLayout.addWidget(self.contentLabel, 0, Qt.AlignTop)

    def open_url(self, url):
        QDesktopServices.openUrl(QUrl(url))


class MessageBoxEdit(MessageBox):
    def __init__(self, title: str, content: str, parent=None):
        if parent is None:
            parent = QApplication.activeWindow()
        super().__init__(title, content, parent)

        self.textLayout.removeWidget(self.contentLabel)
        self.contentLabel.clear()
        self.contentLabel.hide()

        self.yesButton.setText(self.tr('确认'))
        self.cancelButton.setText(self.tr('取消'))

        self.lineEdit = LineEdit(self)
        self.lineEdit.setText(self.content)
        self.textLayout.addWidget(self.lineEdit, 0, Qt.AlignTop)

        self.buttonGroup.setMinimumWidth(480)
        self.lineEdit.textChanged.connect(self._on_text_changed)
        # 初始状态下检查按钮状态
        self._on_text_changed(self.content)

    def _on_text_changed(self, text: str):
        """根据文本内容启用/禁用确认按钮"""
        self.yesButton.setEnabled(bool(text.strip()))
    def getText(self):
        return self.lineEdit.text()


class MessageComboBox(MessageBox):
    def __init__(self, title: str, items: list | tuple, parent=None):
        if parent is None:
            parent = QApplication.activeWindow()
        super().__init__(title, "", parent)
        self.textLayout.removeWidget(self.contentLabel)
        self.contentLabel.clear()
        self.contentLabel.hide()

        self.yesButton.setText(self.tr('确认'))
        self.cancelButton.setText(self.tr('取消'))
        self.buttonGroup.setMinimumWidth(350)

        self.charComboBox = EditableComboBox()
        self.charComboBox.setMaximumWidth(400)
        self.charComboBox.setMinimumWidth(250)
        self.charComboBox.addItems(items)
        # 空列表防御：允许无选项弹出（调用方应自行处理空结果的语义）
        if items:
            self.charComboBox.setCurrentText(items[0])

        self.textLayout.addWidget(self.charComboBox, 0, Qt.AlignCenter)

    def getText(self):
        return self.charComboBox.currentIndex(),self.charComboBox.currentText()


class MessageBoxUpdate(MessageBox):
    def __init__(self, title: Optional[str], content: str, parent=None):
        if parent is None:
            parent = QApplication.activeWindow()
        super().__init__(title or self.tr("更新"), content, parent)
        self.textLayout.removeWidget(self.contentLabel)
        self.contentLabel.clear()
        self.contentLabel.hide()

        self.markdownBrowser = TextBrowser(self)
        self.markdownBrowser.setMarkdown(content)
        self.markdownBrowser.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.markdownBrowser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.markdownBrowser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.markdownBrowser.setOpenExternalLinks(True)
        self.markdownBrowser.setMinimumSize(480, 240)
        self.markdownBrowser.setMaximumSize(700, 500)
        self.textLayout.addWidget(self.markdownBrowser, 0, Qt.AlignmentFlag.AlignTop)
        self.yesButton.setText(self.tr('确定'))
        self.cancelButton.setText(self.tr('取消'))

class MessageBoxAbout(MessageBox):
    def __init__(self,  parent=None):
        from common.image import IMGUI
        if parent is None:
            parent = QApplication.activeWindow()
        tr_overview = self.tr('总体说明')
        tr_moon = self.tr('Moon界面说明')
        tr_cancer = self.tr('Cancer界面说明')
        tr_alter = self.tr('Alter界面说明')
        tr_eisyou = self.tr('Eisyou界面说明')
        tr_version = self.tr('当前版本')
        tr_author = self.tr('作者')
        tr_feedback = self.tr('问题反馈')
        tr_feedback_link = self.tr('提交 Issue')
        tr_support = self.tr('赞助与支持')
        tr_support_link = self.tr('前往赞助页面')

        texts = f'''
<h2>MoonCancer <img src="{IMGUI.BB.path()}" align="right"></h2>
<a href="{AUTHOR_URL}/posts/mooncancer0/">{tr_overview}</a><br/>
<a href="{AUTHOR_URL}/posts/mooncancer1/">{tr_moon}</a><br/>
<a href="{AUTHOR_URL}/posts/mooncancer2/">{tr_cancer}</a><br />
<a href="{AUTHOR_URL}/posts/mooncancer3/">{tr_alter}</a><br />
<a href="{AUTHOR_URL}/posts/mooncancer4/">{tr_eisyou}</a><br />
<table border="0">
  <tr><td>{tr_version}</td><td>{VERSION}</td></tr>
  <tr><td>{tr_author}</td><td><a href="{AUTHOR_URL}">{AUTHOR}</a></td></tr>
  <tr><td>{tr_feedback}</td><td><a href="{FEEDBACK_URL}">{tr_feedback_link}</a></td></tr>
</table>
{tr_support}：<a href="{SPONSOR_URL}">{tr_support_link}</a>
'''
        super().__init__(self.tr("关于"), texts, parent)
        self.contentLabel.adjustSize()
        self.contentLabel.setMaximumSize(700,500)
        self.contentLabel.setTextFormat(Qt.RichText)
        self.contentLabel.setOpenExternalLinks(True)
        self.yesButton.setText(self.tr('确定'))
        self.cancelButton.setText(self.tr('截图测试'))

        self.cancelButton.clicked.connect(self.__screenshot)
    def __screenshot(self):
        from scripts.battle.runtime import init
        from scripts.detect.detector import XDetect as Detect
        from scripts.device.controller import emulator_running
        from .image_preview_window import open_image_preview
        if not emulator_running():
            logger.warning('模拟器未运行，跳过截图测试')
            return
        try:
            init(auto_start=False)  # 主线程无任务边界，ScriptStop 在此转为日志
        except ScriptStop as e:
            logger.warning(f'截图测试初始化失败: {e}')
            return
        Detect().snapshotTest()
        Detect.cache.show(preview=open_image_preview)


class MessageBoxEditButton(MessageBox):
    def __init__(self, title: str, content: str, parent=None):
        super().__init__(title, content, parent)

        self.textLayout.removeWidget(self.contentLabel)
        self.contentLabel.clear()
        self.contentLabel.hide()
       
        self.yesButton.setText(self.tr('确认'))
        self.yesButton.setMaximumWidth(150)
        self.cancelButton.setText(self.tr('取消'))
        self.cancelButton.setMaximumWidth(150)
        self.lineEdit = LineEdit(self)
        self.lineEdit.setText(self.content)
        self.lineEdit.setMinimumWidth(self.window().width()*0.7)
        self.textLayout.addWidget(self.lineEdit, 0, Qt.AlignTop)
        self.selectButton = PushButton(self)
        self.selectButton.setText(self.tr("选择"))
        self.selectButton.setMaximumWidth(150)
        self.selectButton.clicked.connect(self.__selectFile)
        self.buttonLayout.addWidget(self.selectButton, 1, Qt.AlignVCenter)
        self.buttonLayout.insertStretch(0)

        self.buttonGroup.setMinimumWidth(480)

    def getText(self):
        return self.lineEdit.text()
    
    def __selectFile(self):
        path, i  = QFileDialog.getOpenFileName(
            self, self.tr("选择"), "./","Executable Files (*.exe);;All Files (*.*)")
        if path:
            if path.__contains__(" "):path = '"'+path+'"'
            self.lineEdit.setText(path)
