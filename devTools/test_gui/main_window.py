# coding: utf-8
"""测试 GUI 主窗口：MSFluentWindow + 五个功能页"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QShortcut, QKeySequence
from PySide6.QtWidgets import QApplication
from qfluentwidgets import (MSFluentWindow, FluentIcon as FIF, InfoBar,
                            InfoBarPosition)

from common.image import IMGUI
import resource  # noqa: F401  注册 Qt 资源(:/imagesUI/...)，Logo 图标依赖它
from devTools.test_gui.context import TestContext
from devTools.test_gui.connect_page import ConnectPage
from devTools.test_gui.detect_page import DetectPage
from devTools.test_gui.custom_page import CustomPage
from devTools.test_gui.snippet_page import SnippetPage
from devTools.test_gui.tools_page import ToolsPage
from devTools.test_gui.api_page import ApiPage


class TestWindow(MSFluentWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('MoonCancer 功能测试')
        # 与原脚本一致：使用 Logo 图标(Qt 资源)
        self.setWindowIcon(IMGUI.LOGO_ICO.icon())
        geo = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1360, geo.width() - 80), min(860, geo.height() - 80))
        size = self.size()
        self.move(max(0, geo.x() + (geo.width() - size.width()) // 2),
                  max(0, geo.y() + (geo.height() - size.height()) // 2))

        # 与主程序一致：启动即加载当前配置(cfgGUI.currentCfg)的设备参数
        from common.config import load_config, get_current_config
        load_config(get_current_config())

        self.ctx = TestContext()
        self.connectPage = ConnectPage(self.ctx)
        self.detectPage = DetectPage(self.ctx)
        self.customPage = CustomPage(self.ctx)
        self.snippetPage = SnippetPage(self.ctx)
        self.apiPage = ApiPage(self.ctx)
        self.toolsPage = ToolsPage(self.ctx)

        self.addSubInterface(self.connectPage, FIF.LINK, '连接测试')
        self.addSubInterface(self.detectPage, FIF.SEARCH, '识别测试')
        self.addSubInterface(self.customPage, FIF.DEVELOPER_TOOLS, '自定义方法')
        self.addSubInterface(self.snippetPage, FIF.CODE, '代码片段')
        self.addSubInterface(self.apiPage, FIF.ROBOT, 'API 工具')
        self.addSubInterface(self.toolsPage, FIF.DEVELOPER_TOOLS, '维护工具')

        # F5 全局热刷新
        sc = QShortcut(QKeySequence('F5'), self)
        sc.activated.connect(self.connectPage.refresh_code)

        self.ctx.code_refreshed.connect(self._on_code_refreshed)
        self.ctx.notify.connect(self._on_notify)

        # pymem 多进程选择等 ui_call 回调：在工作线程发起、必须在主线程执行
        # (scripts.notify.ui_request -> TrayApp 在主程序中接线，测试 GUI 自己接)
        from common.signal import signal
        signal.ui_request.connect(lambda fn: fn())

    def _on_notify(self, level, title, content):
        """context 上报的失败/异常 -> 顶部消息框提醒"""
        maker = {'error': InfoBar.error, 'warning': InfoBar.warning,
                 'success': InfoBar.success, 'info': InfoBar.info}.get(level, InfoBar.info)
        maker(title=title, content=content, orient=Qt.Orientation.Horizontal,
              isClosable=True, position=InfoBarPosition.TOP,
              duration=8000 if level == 'error' else 4000, parent=self)

    def _on_code_refreshed(self, ok):
        if ok:
            InfoBar.success('刷新完成', '代码已热重载，点击"连接"重新初始化设备',
                            duration=3000, parent=self)
        else:
            InfoBar.error('刷新失败', '部分模块重载出错，详见连接页日志',
                          duration=5000, parent=self)
