# coding: utf-8
"""开机自启：Windows 任务计划程序（schtasks）注册与注销。

生成的任务以最高权限在用户登录（含锁定屏保解锁）时延迟运行启动器/主程序；
打包版与源码版的启动命令与打包探测在此集中定义（main.py 的自启
探测逻辑与本模块保持一致）。"""
import os
import sys
import ctypes

from PySide6.QtCore import QLocale

from common.config import cfgGUI
from common.logger import get_logger
from common.proc import safe_run

logger = get_logger('AutoStart')

def _get_windows_ui_locale():
    """获取 Windows 显示语言，失败则回退到系统区域格式"""
    try:
        kernel32 = ctypes.windll.kernel32
        buf = ctypes.create_unicode_buffer(85)
        size = kernel32.LCIDToLocaleName(
            kernel32.GetUserDefaultUILanguage(),
            buf, len(buf), 0
        )
        if size:
            return QLocale(buf.value)
    except Exception:
        pass
    return QLocale.system()


def set_auto_start(enabled: bool, task: str = None, delay: int = None):
    """ 设置开机自启（使用任务计划程序，支持UAC权限）

    Parameters
    ----------
    enabled: bool
        是否启用开机自启
    task: str, optional
        启动时自动执行的任务，如 'daily', 'kidou' 等
    delay: int, optional
        延迟启动时间（秒），默认使用配置值
    """
    if sys.platform != 'win32':
        return False

    if delay is None:
        delay = cfgGUI.autoStartDelay.value

    try:
        # Nuitka 打包检测方式
        try:
            __nuitka_binary_dir
            is_compiled = True
        except NameError:
            is_compiled = False
        
        # 其他打包工具检测
        is_frozen = getattr(sys, 'frozen', False)
        
        # Windows 路径不区分大小写，normcase 后再比对后缀（与 main.py 打包检测保持一致）
        if is_compiled or is_frozen or os.path.normcase(sys.argv[0]).endswith('.exe'):
            # 打包后的 exe 环境
            app_path = sys.argv[0]
            script_path = None
            logger.debug(f'Auto start: detected compiled environment (nuitka={is_compiled}, frozen={is_frozen}), app_path={app_path}')
        else:
            # 开发环境：使用 pythonw.exe 运行脚本
            python_exe = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')
            if not os.path.exists(python_exe):
                python_exe = sys.executable
            app_path = python_exe
            script_path = os.path.abspath(sys.argv[0])
            logger.debug(f'Auto start: detected development environment, app_path={app_path}, script_path={script_path}')
        
        task_name = "MoonCancer"
        
        if enabled:
            arguments = []
            if script_path:
                arguments.append(f'"{script_path}"')
            arguments.append('--auto-run')
            if task and task != 'none':
                arguments.append('--task')
                arguments.append(task)
            
            task_run_cmd = f'"{app_path}" {" ".join(arguments)}'
            
            logger.debug(f'Setting auto start: {task_run_cmd}')
            
            # 经 schtasks 导入 XML 创建任务：登录触发（LogonTrigger）、延迟启动
            # （ISO8601 PT[分]M[秒]S）、最高权限运行（RunLevel）；/F 强制覆盖
            minutes = delay // 60
            seconds = delay % 60
            
            current_user = os.environ.get('USERNAME', '')
            
            import tempfile
            import xml.etree.ElementTree as ET
            
            xml_root = ET.Element('Task', {
                'version': '1.4',
                'xmlns': 'http://schemas.microsoft.com/windows/2004/02/mit/task'
            })
            
            registration_info = ET.SubElement(xml_root, 'RegistrationInfo')
            from datetime import datetime
            ET.SubElement(registration_info, 'Date').text = datetime.now().strftime('%Y-%m-%dT%H:%M:%S')
            ET.SubElement(registration_info, 'Author').text = current_user
            
            triggers = ET.SubElement(xml_root, 'Triggers')
            logon_trigger = ET.SubElement(triggers, 'LogonTrigger')
            ET.SubElement(logon_trigger, 'Enabled').text = 'true'
            ET.SubElement(logon_trigger, 'UserId').text = current_user
            delay_element = ET.SubElement(logon_trigger, 'Delay')
            delay_element.text = f'PT{minutes}M{seconds}S'
            
            settings = ET.SubElement(xml_root, 'Settings')
            ET.SubElement(settings, 'MultipleInstancesPolicy').text = 'IgnoreNew'
            ET.SubElement(settings, 'DisallowStartIfOnBatteries').text = 'false'
            ET.SubElement(settings, 'StopIfGoingOnBatteries').text = 'false'
            ET.SubElement(settings, 'AllowHardTerminate').text = 'true'
            ET.SubElement(settings, 'StartWhenAvailable').text = 'false'
            ET.SubElement(settings, 'RunOnlyIfNetworkAvailable').text = 'false'
            idle_settings = ET.SubElement(settings, 'IdleSettings')
            ET.SubElement(idle_settings, 'StopOnIdleEnd').text = 'true'
            ET.SubElement(idle_settings, 'RestartOnIdle').text = 'false'
            ET.SubElement(settings, 'AllowStartOnDemand').text = 'true'
            ET.SubElement(settings, 'Enabled').text = 'true'
            ET.SubElement(settings, 'Hidden').text = 'false'
            ET.SubElement(settings, 'RunOnlyIfIdle').text = 'false'
            ET.SubElement(settings, 'DisallowStartOnRemoteAppSession').text = 'false'
            ET.SubElement(settings, 'UseUnifiedSchedulingEngine').text = 'true'
            ET.SubElement(settings, 'WakeToRun').text = 'false'
            ET.SubElement(settings, 'ExecutionTimeLimit').text = 'PT0S'
            
            principals = ET.SubElement(xml_root, 'Principals')
            principal = ET.SubElement(principals, 'Principal', {'id': 'Author'})
            ET.SubElement(principal, 'UserId').text = current_user
            ET.SubElement(principal, 'LogonType').text = 'InteractiveToken'
            ET.SubElement(principal, 'RunLevel').text = 'HighestAvailable'
            
            actions = ET.SubElement(xml_root, 'Actions', {'Context': 'Author'})
            exec_action = ET.SubElement(actions, 'Exec')
            ET.SubElement(exec_action, 'Command').text = app_path
            if script_path:
                ET.SubElement(exec_action, 'Arguments').text = f'"{script_path}" --auto-run{" --task " + task if task and task != "none" else ""}'
            else:
                ET.SubElement(exec_action, 'Arguments').text = f'--auto-run{" --task " + task if task and task != "none" else ""}'
            
            with tempfile.NamedTemporaryFile(mode='wb', suffix='.xml', delete=False) as f:
                xml_path = f.name
                ET.ElementTree(xml_root).write(f, encoding='utf-16', xml_declaration=True)
            
            cmd = [
                'schtasks', '/Create', '/F', '/TN', task_name,
                '/XML', xml_path
            ]
            result = safe_run(cmd, capture_output=True, text=True, shell=False)
            
            os.unlink(xml_path)

            if result.returncode != 0:
                logger.error(f'Failed to set auto start: {result.stderr}')
                logger.error(f'Command: {" ".join(cmd)}')
            else:
                logger.info(f'Auto start enabled with task: {task}')

            return result.returncode == 0
        else:
            check_cmd = ['schtasks', '/Query', '/TN', task_name]
            check_result = safe_run(check_cmd, capture_output=True, text=True, shell=False)

            if check_result.returncode != 0:
                logger.debug('Auto start task does not exist, skip delete')
                return True

            logger.info(f'Deleting auto start task: {task_name}')
            cmd = ['schtasks', '/Delete', '/F', '/TN', task_name]
            result = safe_run(cmd, capture_output=True, text=True, shell=False)

            if result.returncode == 0:
                logger.info('Auto start task deleted successfully')
            else:
                logger.warning(f'Failed to delete auto start task: {result.stderr}')

            return result.returncode == 0
    except Exception as e:
        logger.error(f"Error setting auto start: {e}")
        return False
