import os
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QEventLoop, QCoreApplication, QTimer
from common.const import VERSION
from common.logger import get_logger
from common.proc import safe_run

logger = get_logger('Update')

base_folder = os.path.dirname(os.getcwd())
updater_path = os.path.join(base_folder, 'Updater.exe')

# 更新 UI 回调（由 app 层启动时经 register_update_ui 注入，scripts 层不反向依赖 view）
_show_update_dialog = None          # fn(message) -> bool：更新确认弹窗，返回用户是否确认
_create_assets_progress_bar = None  # fn() -> bar：资源更新进度条（含 close()，父级由 view 侧解析）


def register_update_ui(show_update_dialog, create_assets_progress_bar):
    """注入更新相关 UI 回调（app.py 启动时调用）"""
    global _show_update_dialog, _create_assets_progress_bar
    _show_update_dialog = show_update_dialog
    _create_assets_progress_bar = create_assets_progress_bar

def assets_manifest_exists() -> bool:
    """检测模板/OCR 配置等资源是否就绪（以 assets/manifest.json 为准）"""
    return os.path.exists(os.path.join(base_folder, 'assets', 'manifest.json'))

def get_local_version(base_folder):
    version_file = os.path.join(base_folder, 'version.ini')
    try:
        with open(version_file, 'r', encoding='utf-8') as f:
            content = f.read().strip()
            if content.startswith('version='):
                return content.split('=')[1].strip()
    except (IOError, OSError) as e:
        logger.warning(f"Failed to read version file: {e}")
    return VERSION.split(" ")[0]

def get_remote_version(updater):
    if not os.path.exists(updater):
        logger.warning(f"Updater not found, skip version check: {updater}")
        return None
    try:
        result = safe_run([updater, '--version'], encoding='utf-8')
        if result.returncode != 0:
            return None
        output = result.stdout.strip()
        lines = output.split('\n')
        if not lines or not lines[0].startswith('Version:'):
            return None
        version = lines[0].split(':', 1)[1].strip()
        description = ''
        if len(lines) > 1 and lines[1].strip() == 'Description:':
            description = '\n'.join(lines[2:]).strip()
        return {
            'version': version,
            'description': description
        }
    except Exception as e:
        logger.exception(f"Error getting version: {e}")
        return None

def is_new_version(local, remote):
    local_parts = [int(part) for part in local.split('.')]
    remote_parts = [int(part) for part in remote.split('.')]
    max_len = max(len(local_parts), len(remote_parts))
    local_parts.extend([0] * (max_len - len(local_parts)))
    remote_parts.extend([0] * (max_len - len(remote_parts)))
    for i in range(max_len):
        if remote_parts[i] > local_parts[i]:
            return True
        elif remote_parts[i] < local_parts[i]:
            return False
    return False
    
def check_update(is_silent=False):
    logger.info("Checking Update")
    local_version = get_local_version(base_folder)
    if not os.path.exists(updater_path):
        msg = QCoreApplication.translate("Updater", "未找到 Updater.exe，无法检查更新。源码运行或使用源码包时不会自动更新。")
        logger.warning(msg)
        if is_silent and _show_update_dialog:
            _show_update_dialog(msg)
        return False
    message = get_remote_version(updater_path)
    if not message:
        logger.error("Failed to get remote version")
    else:
        remote_version = message['version']
        description = message['description']
        logger.info(f"Local version: {local_version}")
        logger.info(f"Remote version: {remote_version}")

        if is_new_version(local_version, remote_version):
            logger.info(f"New version available: {remote_version}")
            if _show_update_dialog(QCoreApplication.translate("Updater", "检测到新版本 {remote_version} 是否更新？\n\n{description}").format(remote_version=remote_version, description=description)):
                if os.path.exists(updater_path):
                    os.startfile(updater_path)
                    os._exit(0)
                else:
                    logger.error("Updater.exe not found.")
            check_assets_update()
            return True
        else:
            logger.info(f"It's already the latest version: {local_version}")
            if is_silent: _show_update_dialog(QCoreApplication.translate("Updater", "已经是最新版: {local_version}").format(local_version=local_version))
    check_assets_update()
    return False

def check_assets_update():
    from common.assets_sync import sync_assets
    from common.signal import signal
    result = None
    error = None
    fail_message = None
    title = QCoreApplication.translate("Updater", "资源更新")

    def do_update():
        nonlocal result, error
        try:
            result = sync_assets(base_folder)
        except Exception as e:
            error = e
        finally:
            loop.exit()

    try:
        logger.info("Checking Assets Update")
        progress_bar = _create_assets_progress_bar()
        QApplication.processEvents()

        loop = QEventLoop()
        timer = QTimer()
        timer.timeout.connect(lambda: QCoreApplication.processEvents())
        timer.start(100)

        from threading import Thread
        update_thread = Thread(target=do_update, daemon=True)
        update_thread.start()

        loop.exec()
        timer.stop()
        progress_bar.close()

        if error:
            fail_message = QCoreApplication.translate("Updater", "资源更新失败: {}").format(error)
            logger.warning(fail_message)
        elif result is None or result < 0:
            fail_message = QCoreApplication.translate("Updater", "资源更新失败，请检查网络")
            logger.warning(fail_message)
        elif result > 0:
            signal.tray_notify.emit(title, QCoreApplication.translate("Updater", "资源文件更新完成"), "success", 5000)
        else:
            logger.info("Assets are already up to date")
    except Exception as e:
        fail_message = QCoreApplication.translate("Updater", "资源更新检查失败: {}").format(e)
        logger.error(fail_message)
    finally:
        if fail_message:
            signal.tray_notify.emit(title, fail_message, "error", 5000)
        manifest_path = os.path.join(base_folder, 'assets', 'manifest.json')
        if not os.path.exists(manifest_path):
            fail_message = QCoreApplication.translate("Updater", "资源未就绪（assets/manifest.json 缺失），请检查网络后重启")
            logger.error(fail_message)
            signal.tray_notify.emit(title, fail_message, "error", 5000)
