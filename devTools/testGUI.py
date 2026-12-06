# coding: utf-8
"""MoonCancer 功能测试 GUI 入口

用法: .venv/Scripts/python.exe devTools/testGUI.py
无论从哪里启动都会自动把工作目录切换到 MoonCancer/，
(模板/配置均为相对路径 ../assets ../config，强依赖 cwd)
"""
import os
import sys
import traceback

_here = os.path.dirname(os.path.abspath(__file__))
_root = os.path.dirname(_here)                  # 仓库根目录
_mc = os.path.join(_root, 'MoonCancer')         # 程序目录

os.chdir(_mc)
for p in (_root, _mc):
    if p not in sys.path:
        sys.path.insert(0, p)

# 标记独立测试进程：common/logger 不挂主 log.log 文件（与主程序各持句柄，跨天
# 轮转 rename 竞争 WinError 32）；测试日志只写 testGUI.log。须在首次 import
# common.* 之前设置
os.environ['MC_TEST_GUI'] = '1'


def handle_exception(exc_type, exc_value, exc_tb):
    if issubclass(exc_type, KeyboardInterrupt):
        sys.exit(0)
    sys.__stderr__.write(''.join(traceback.format_exception(exc_type, exc_value, exc_tb)))


sys.excepthook = handle_exception

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

# DPI 设置与主程序保持一致
from common.config import cfgGUI

if cfgGUI.get(cfgGUI.dpiScale) == "Auto":
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
else:
    os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"
    os.environ["QT_SCALE_FACTOR"] = str(cfgGUI.get(cfgGUI.dpiScale))

from devTools.test_gui.main_window import TestWindow


def _ensure_admin():
    """默认以管理员权限启动：CheatEngine(pymem) 需要 PROCESS_ALL_ACCESS 打开
    模拟器虚拟机进程，非管理员会被拒绝访问(错误 5)。
    已是管理员时直接继续；用户拒绝 UAC 时按普通权限继续(仅内存修改功能不可用)。"""
    import ctypes
    try:
        if ctypes.windll.shell32.IsUserAnAdmin():
            return
    except Exception:
        return  # 非 Windows 环境不处理
    params = f'"{os.path.abspath(__file__)}"'
    ret = ctypes.windll.shell32.ShellExecuteW(
        None, 'runas', sys.executable, params, _mc, 1)  # SW_SHOWNORMAL
    if ret > 32:
        sys.exit(0)  # 已拉起管理员实例，当前实例退出
    print('未获得管理员权限(已取消 UAC)，按普通权限继续；'
          'CheatEngine/内存修改相关功能将不可用，截图/触摸/识别不受影响。')


def main():
    _ensure_admin()
    import ctypes
    is_admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    app = QApplication(sys.argv)
    app.setApplicationName('MoonCancerTestGUI')
    app.setOrganizationDomain('Swakin')
    window = TestWindow()
    window.show()
    window.ctx.log(f'管理员权限: {"是" if is_admin else "否"}'
                   + ('' if is_admin else ' (CheatEngine/内存修改不可用，可重新启动并同意 UAC)'))
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
