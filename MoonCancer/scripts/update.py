import os
import subprocess
import threading
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QEventLoop, QCoreApplication, QObject, QTimer, Signal
from common.const import VERSION
from common.logger import get_logger
from common.proc import safe_run

logger = get_logger('Update')

base_folder = os.path.dirname(os.getcwd())
updater_path = os.path.join(base_folder, 'Updater.exe')

# 更新 UI 回调（由 app 层启动时经 register_update_ui 注入，scripts 层不反向依赖 view）
_show_update_dialog = None          # fn(title, content) -> bool：更新确认弹窗，返回用户是否确认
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
        result = safe_run([updater, '--version'], encoding='utf-8', timeout=15)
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
    except subprocess.TimeoutExpired:
        logger.warning("Updater version check timed out after 15s")
        return None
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
    
_checking = False
_update_checker = None


class _UpdateChecker(QObject):
    finished = Signal(object, bool)

    def __init__(self):
        super().__init__()
        self.finished.connect(self._on_finished)

    def start(self, is_silent):
        threading.Thread(target=self._worker, args=(is_silent,), daemon=True).start()

    def _worker(self, is_silent):
        try:
            message = get_remote_version(updater_path)
        except Exception:
            logger.exception("Update check worker failed")
            message = None
        self.finished.emit(message, is_silent)

    def _on_finished(self, message, is_silent):
        global _checking
        _checking = False
        if not message:
            logger.error(f"Failed to get remote version (local={get_local_version(base_folder)}, no release or network unavailable)")
            check_assets_update()
            return

        local_version = get_local_version(base_folder)
        remote_version = message['version']
        description = message['description']
        logger.info(f"Local version: {local_version}")
        logger.info(f"Remote version: {remote_version}")

        if is_new_version(local_version, remote_version):
            logger.info(f"New version available: {remote_version}")
            title = QCoreApplication.translate("Updater", "检测到新版本 {remote_version} 是否更新？").format(remote_version=remote_version)
            if _show_update_dialog and _show_update_dialog(title, description):
                if os.path.exists(updater_path):
                    os.startfile(updater_path)
                    os._exit(0)
                else:
                    logger.error("Updater.exe not found.")
            check_assets_update()
        else:
            logger.info(f"It's already the latest version: {local_version}")
            if is_silent and _show_update_dialog:
                _show_update_dialog(
                    QCoreApplication.translate("Updater", "已经是最新版: {local_version}").format(local_version=local_version),
                    description)
            check_assets_update()


class _AssetsProgress(QObject):
    started = Signal()

    def __init__(self, create_bar):
        super().__init__()
        self._create_bar = create_bar
        self._bar = None
        self._closed = False
        self.started.connect(self._show)

    def _show(self):
        if self._closed or self._bar is not None or not self._create_bar:
            return
        self._bar = self._create_bar()
        QApplication.processEvents()

    def close(self):
        self._closed = True
        if self._bar is not None:
            self._bar.close()
            self._bar = None


def check_update(is_silent=False):
    global _checking, _update_checker
    if _checking:
        logger.info("Update check already running")
        return
    logger.info("Checking Update")
    if not os.path.exists(updater_path):
        msg = QCoreApplication.translate("Updater", "未找到 Updater.exe，跳过应用版本检查。源码运行或使用源码包时不会自动更新。")
        logger.warning(msg)
        if is_silent and _show_update_dialog:
            _show_update_dialog(None, msg)
        check_assets_update()
        return
    _checking = True
    if _update_checker is None:
        _update_checker = _UpdateChecker()
    _update_checker.start(is_silent)

def check_assets_update():
    from common.assets_sync import sync_assets
    from common.signal import signal
    result = None
    error = None
    fail_message = None
    title = QCoreApplication.translate("Updater", "资源更新")
    progress_ui = _AssetsProgress(_create_assets_progress_bar)
    started = False

    def on_progress(index, total, path):
        nonlocal started
        if not started:
            started = True
            progress_ui.started.emit()

    def do_update():
        nonlocal result, error
        try:
            result = sync_assets(base_folder, progress=on_progress)
        except Exception as e:
            error = e
        finally:
            loop.exit()

    try:
        logger.info("Checking Assets Update")

        loop = QEventLoop()
        timer = QTimer()
        timer.timeout.connect(lambda: QCoreApplication.processEvents())
        timer.start(100)

        from threading import Thread
        update_thread = Thread(target=do_update, daemon=True)
        update_thread.start()

        loop.exec()
        timer.stop()
        QCoreApplication.processEvents()
        progress_ui.close()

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
        progress_ui.close()
        if fail_message:
            signal.tray_notify.emit(title, fail_message, "error", 5000)
        manifest_path = os.path.join(base_folder, 'assets', 'manifest.json')
        if not os.path.exists(manifest_path):
            fail_message = QCoreApplication.translate("Updater", "资源未就绪（assets/manifest.json 缺失），请检查网络后重启")
            logger.error(fail_message)
            signal.tray_notify.emit(title, fail_message, "error", 5000)
