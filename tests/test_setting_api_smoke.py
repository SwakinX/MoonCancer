# coding:utf-8
"""设置页「开放接口」组冒烟测试：offscreen 构建真实 SettingInterface，程序化断言。

覆盖：
- 四个控件存在且绑定 cfgGUI 的 Api 组（apiEnable/apiPort/apiIdleResumeMin
  直接 configItem 同一性；token 卡为自定义 ApiTokenSettingCard）；
- 端口/空闲恢复可编辑下拉数值卡：预设与 RangeValidator 一致
  （1~65535 / 0~120）；
- token 卡三态：未生成（无 api.json）→ 已生成（掩码显示，复制=完整 token）→
  重新生成后掩码变化且文件 token 更新（旧 token 失效）；
- 开关切换调用 api.server.start_server/stop_server（monkeypatch，不起真服务）。

隔离：api.auth 的 api.json 定位 patch 到临时目录（不污染真实 config/）；
qconfig.save 打桩为 no-op（开关切换只改内存值，不回写用户 gui.json）。
约定：sys.path 指向 MoonCancer 包目录。
运行：QT_QPA_PLATFORM=offscreen uv run pytest tests/test_setting_api_smoke.py -q
"""
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])      # noqa: E402

from api import auth, server  # noqa: E402
from common.config import cfgGUI  # noqa: E402
from qfluentwidgets import qconfig  # noqa: E402
from view.setting_interface import SettingInterface  # noqa: E402
from view.components.api_settingcard import ApiTokenSettingCard  # noqa: E402

TOKEN1 = 'ab' * 24      # 48 位 hex
TOKEN2 = 'cd' * 24


def _masked(token: str) -> str:
    return f'{token[:4]}…{token[-2:]}'


class ApiSettingCardsSmoke(unittest.TestCase):
    """设置页开放接口组：控件绑定 / token 三态 / 开关启停（全部离线）"""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._patchers = [
            mock.patch.object(auth, '_config_dir', lambda: cls._tmp.name),
            mock.patch.object(qconfig, 'save', lambda: None),   # 不回写用户 gui.json
        ]
        for p in cls._patchers:
            p.start()
        # 隔离用户真实 gui.json 中可能残留的历史回填 token（api.json 才是权威，
        # apiToken 仅展示——不能让宿主机状态影响用例假设）
        cfgGUI.set(cfgGUI.apiToken, '', save=False)
        cls.ui = SettingInterface()

    @classmethod
    def tearDownClass(cls):
        for p in cls._patchers:
            p.stop()
        cls._tmp.cleanup()

    def setUp(self):
        # 普通绑定测试同步执行，实际后台切换在专门的线程测试中覆盖。
        self.background = mock.patch.object(self.ui, '_run_in_background',
                                            lambda work, done, text: done(('ok', work())))
        self.background.start()
        self.addCleanup(self.background.stop)

    # ---- 控件存在与绑定 ----

    def test_cards_exist_and_bound(self):
        ui = self.ui
        self.assertIs(ui.apiEnableCard.configItem, cfgGUI.apiEnable)
        self.assertIs(ui.apiPortCard.configItem, cfgGUI.apiPort)
        self.assertIs(ui.apiIdleResumeCard.configItem, cfgGUI.apiIdleResumeMin)
        self.assertIsInstance(ui.apiTokenCard, ApiTokenSettingCard)
        # 卡片已加入「开放接口」分组
        cards = [ui.apiEnableCard, ui.apiPortCard, ui.apiIdleResumeCard, ui.apiTokenCard]
        for card in cards:
            self.assertEqual(card.parent(), ui.apiGroup)
        # 卡片初值与配置一致
        self.assertEqual(ui.apiEnableCard.isChecked(), bool(cfgGUI.apiEnable.value))
        self.assertEqual(int(ui.apiPortCard.comboBox.currentData()), int(cfgGUI.apiPort.value))

    def test_numeric_cards_presets_and_input(self):
        """可编辑下拉数值卡（防误触替代滑条）：预设项/自由输入/非法回退"""
        ui = self.ui
        # 预设含默认值且按 userData 存 int
        port = ui.apiPortCard.comboBox
        self.assertGreaterEqual(port.findData(18765), 0)
        # 空闲自动恢复卡预设 5/10/30 含默认
        idle = ui.apiIdleResumeCard.comboBox
        for preset in (5, 10, 30):
            self.assertGreaterEqual(idle.findData(preset), 0)
        # 自由输入合法值 → 写回配置并回填显示
        ui.apiPortCard._commit_text('20000')
        self.assertEqual(int(cfgGUI.apiPort.value), 20000)
        self.assertEqual(int(port.currentData()), 20000)
        if not cfgGUI.apiLan.value:
            self.assertEqual(ui.apiPortCard.contentLabel.text(), 'http://127.0.0.1:20000/mcp')
        # 非法输入（非数字/越界）→ 静默回退当前配置值
        ui.apiPortCard._commit_text('abc')
        self.assertEqual(int(cfgGUI.apiPort.value), 20000)
        ui.apiPortCard._commit_text('70000')
        self.assertEqual(int(cfgGUI.apiPort.value), 20000)   # hi=65535 拦截
        # 空闲恢复：0=关闭合法（lo=0），越界回退
        ui.apiIdleResumeCard._commit_text('0')
        self.assertEqual(int(cfgGUI.apiIdleResumeMin.value), 0)
        ui.apiIdleResumeCard._commit_text('300')
        self.assertEqual(int(cfgGUI.apiIdleResumeMin.value), 0)        # hi=120 拦截
        ui.apiIdleResumeCard._commit_text('20')
        self.assertEqual(int(cfgGUI.apiIdleResumeMin.value), 20)
        # 复位（不影响其他用例）
        ui.apiPortCard.setCurrentValue(19999)
        ui.apiIdleResumeCard.setCurrentValue(cfgGUI.apiIdleResumeMin.defaultValue)

    # ---- token 卡三态 ----

    def test_token_not_generated_state(self):
        # 无 api.json → 未生成（其余用例可能已写入，先删除保证本测试前置成立）
        pathlib.Path(auth.config_path()).unlink(missing_ok=True)
        self.assertEqual(auth.current_token(), '')
        self.assertEqual(auth.current_token_masked(), '')
        self.ui.apiTokenCard.refresh()          # 卡片按当前文件状态刷新
        self.assertEqual(self.ui.apiTokenCard.contentLabel.text(), '未生成')
        # 未生成时复制：不写剪贴板（打桩 InfoBar 防止 toast 干扰后续断言）
        QApplication.clipboard().clear()
        with mock.patch('view.components.api_settingcard.InfoBar'):
            self.ui.apiTokenCard._onCopy()
        self.assertEqual(QApplication.clipboard().text(), '')

    def test_token_generated_and_regenerated(self):
        # 已生成：掩码显示 + 复制写入完整 token
        auth.write_api_config(TOKEN1, 18765)
        self.ui.apiTokenCard.refresh()
        self.assertEqual(self.ui.apiTokenCard.contentLabel.text(), _masked(TOKEN1))
        with mock.patch('view.components.api_settingcard.InfoBar'):
            self.ui.apiTokenCard._onCopy()
        self.assertEqual(QApplication.clipboard().text(), TOKEN1)

        # 重新生成（弹窗确认）：文件 token 更新、掩码变化 → 旧 token 失效
        self.assertNotEqual(TOKEN1, TOKEN2)
        with mock.patch.object(auth, 'generate_token', return_value=TOKEN2), \
                mock.patch('view.components.api_settingcard.MessageBox') as Box, \
                mock.patch('view.components.api_settingcard.InfoBar'):
            Box.return_value.exec.return_value = True
            self.ui.apiTokenCard._onRegenerate()
        data = auth.read_api_config()
        self.assertEqual(data['token'], TOKEN2)
        self.assertEqual(data['port'], 18765)       # 端口沿用 api.json
        self.assertNotEqual(data['token'], TOKEN1)
        self.assertEqual(auth.current_token_masked(), _masked(TOKEN2))
        self.assertEqual(self.ui.apiTokenCard.contentLabel.text(), _masked(TOKEN2))

        # 取消弹窗：不做任何生成
        with mock.patch.object(auth, 'generate_token', return_value='ee' * 24), \
                mock.patch('view.components.api_settingcard.MessageBox') as Box, \
                mock.patch('view.components.api_settingcard.InfoBar'):
            Box.return_value.exec.return_value = False
            self.ui.apiTokenCard._onRegenerate()
        self.assertEqual(auth.read_api_config()['token'], TOKEN2)

    def test_regen_keeps_gui_token_backfill(self):
        # regenerate_token 回填 cfgGUI.apiToken（内存，不落盘——qconfig.save 已打桩）
        auth.write_api_config(TOKEN1, 18765)
        with mock.patch.object(auth, 'generate_token', return_value=TOKEN2):
            auth.regenerate_token()
        self.assertEqual(cfgGUI.apiToken.value, TOKEN2)
        self.assertEqual(auth.read_api_config()['token'], TOKEN2)

    # ---- 开关切换调用 start/stop（monkeypatch，不起真服务） ----

    def test_copy_mcp_address(self):
        from view import setting_interface as settings
        button = self.ui.apiCopyButton
        self.assertIs(button.parent(), self.ui.apiPortCard)
        clipboard = QApplication.clipboard()
        with mock.patch.object(server, 'start_server'), mock.patch.object(server, 'stop_server'), \
                mock.patch.object(settings, 'InfoBar'), mock.patch.object(settings, '_lan_addresses') as hosts, \
                mock.patch.object(server, 'api_port', return_value=28765):
            self.ui.apiLanCard.setChecked(False)
            button.click()
            self.assertEqual(clipboard.text(), 'http://127.0.0.1:28765/mcp')
            hosts.return_value = [('Wi-Fi', '192.168.1.20')]
            self.ui.apiLanCard.setChecked(True)
            button.click()
            self.assertEqual(clipboard.text(), 'http://192.168.1.20:28765/mcp')
            hosts.return_value.append(('Ethernet', '10.0.0.8'))
            with mock.patch.object(settings.RoundMenu, 'exec'), \
                    mock.patch.object(settings.RoundMenu, 'addAction') as add:
                button.click()
                add.call_args_list[1].args[0].trigger()
            self.assertEqual(clipboard.text(), 'http://10.0.0.8:28765/mcp')
            hosts.return_value = []
            button.click()
            self.assertEqual(clipboard.text(), 'http://10.0.0.8:28765/mcp')
            self.ui.apiLanCard.setChecked(False)

    def test_restart_runs_off_ui_thread_and_recovers_on_error(self):
        from PySide6.QtCore import QObject, Qt, Slot
        from PySide6.QtTest import QTest
        from common.signal import signal

        class Receiver(QObject):
            @Slot(object)
            def finish(self, callback):
                callback()

        receiver = Receiver()
        entered, resume = threading.Event(), threading.Event()
        calls = []

        def stop():
            calls.append(('stop', threading.current_thread()))
            entered.set()
            resume.wait(3)

        def start():
            calls.append(('start', threading.current_thread()))
            raise RuntimeError('port busy')

        ui = self.ui
        with mock.patch.object(server, 'start_server', return_value=True), mock.patch.object(server, 'stop_server'), \
                mock.patch('view.setting_interface.InfoBar') as bar:
            ui.apiEnableCard.setChecked(True)
            ui.apiLanCard.setChecked(False)
            self.background.stop()
            signal.ui_request.connect(receiver.finish, Qt.QueuedConnection)
            try:
                with mock.patch.object(server, 'stop_server', stop), mock.patch.object(server, 'start_server', start):
                    ui.apiLanCard.setChecked(True)
                    self.assertTrue(entered.wait(2))
                    self.assertFalse(ui.apiEnableCard.isEnabled())
                    self.assertFalse(ui.apiLanCard.isEnabled())
                    self.assertFalse(ui.apiPortCard.isEnabled())
                    resume.set()
                    for _ in range(200):
                        if ui.apiEnableCard.isEnabled():
                            break
                        QTest.qWait(10)
                    self.assertTrue(ui.apiEnableCard.isEnabled())
                    self.assertTrue(ui.apiLanCard.isEnabled())
                    self.assertTrue(ui.apiPortCard.isEnabled())
                    self.assertEqual([name for name, _ in calls], ['stop', 'start'])
                    self.assertTrue(all(t is not threading.main_thread() for _, t in calls))
                    bar.warning.assert_called_once()
            finally:
                resume.set()
                signal.ui_request.disconnect(receiver.finish)
                self.background.start()
                ui.apiLanCard.setChecked(False)

    def test_lan_switch_restarts_enabled_service(self):
        with mock.patch.object(server, 'start_server') as start, mock.patch.object(server, 'stop_server') as stop, \
                mock.patch('view.setting_interface.InfoBar'):
            self.ui.apiEnableCard.setChecked(True)
            self.ui.apiLanCard.setChecked(False)
            start.reset_mock()
            stop.reset_mock()
            self.assertFalse(self.ui.apiTokenCard.isEnabled())
            self.ui.apiLanCard.setChecked(True)
            self.assertTrue(cfgGUI.apiLan.value)
            self.assertTrue(self.ui.apiTokenCard.isEnabled())
            stop.assert_called_once()
            start.assert_called_once()
            self.ui.apiLanCard.setChecked(False)
            self.assertFalse(cfgGUI.apiLan.value)

    def test_enable_toggle_calls_server(self):
        with mock.patch.object(server, 'start_server', return_value=True) as m_start, \
                mock.patch.object(server, 'stop_server', return_value=False) as m_stop, \
                mock.patch('view.setting_interface.InfoBar'):
            # 归一化到开启态（用户 gui.json 当前值可能为开或关）
            self.ui.apiEnableCard.setChecked(True)
            m_start.reset_mock()
            m_stop.reset_mock()

            # 开 → 关：调用 stop_server，不再调用 start_server
            self.ui.apiEnableCard.setChecked(False)
            m_stop.assert_called_once_with()
            m_start.assert_not_called()
            self.assertFalse(cfgGUI.apiEnable.value)

            # 关 → 开：调用 start_server
            self.ui.apiEnableCard.setChecked(True)
            m_start.assert_called_once_with()
            self.assertTrue(cfgGUI.apiEnable.value)


if __name__ == '__main__':
    unittest.main()
