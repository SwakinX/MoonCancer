import ctypes
import os
from scripts.emulator_manager import LDManager
import time
from scripts.task.schedule import schedule, ScriptStop
from common.logger import get_logger
from scripts.device.android import Android
from common.paths import extract_folder_path
import cv2
import numpy as np
logger = get_logger("ldopengl")
from scripts.device.retry import RequestHumanTakeover, make_retry

class LDOpenGLIncompatible(Exception):
    pass


class LDOpenGLError(Exception):
    pass


retry = make_retry(incompatible=(LDOpenGLIncompatible,), reconnect=(LDOpenGLError,), log=logger)
class IScreenShotClass:
    def __init__(self, ptr):
        self.ptr = ptr

        # Define in class since ctypes.WINFUNCTYPE is windows only
        cap_type = ctypes.WINFUNCTYPE(ctypes.c_void_p)
        release_type = ctypes.WINFUNCTYPE(None)
        self.class_cap = cap_type(1, "IScreenShotClass_Cap")
        # Keep reference count
        # so __del__ won't have an empty IScreenShotClass_Cap
        self.class_release = release_type(2, "IScreenShotClass_Release")

    def cap(self):
        return self.class_cap(self.ptr)

    def release(self):
        self.class_release(self.ptr)


class LDOpenGLImpl:
    connections = dict()
    def get_instance(manager: LDManager):
        for (k, v) in LDOpenGLImpl.connections.items():
            if v.ld_folder == manager.ld_folder and v.instance_id == manager.instance_id:
                # 复用已有连接，管理器以最新注入的实例为准
                v.manager = manager
                v.console = manager
                return v
        key = manager.ld_folder + str(manager.instance_id)
        LDOpenGLImpl.connections[key] = LDOpenGLImpl(manager)
        return LDOpenGLImpl.connections[key]
    @staticmethod
    def release_instance(ld_folder, instance_id):
        for (k, v) in LDOpenGLImpl.connections.items():
            if v.ld_folder == ld_folder and v.instance_id == instance_id:
                # v.disconnect()
                del LDOpenGLImpl.connections[k]
                return
    def __init__(self, manager: LDManager):
        """
        Args:
            manager: LDManager 实例（由 LDControl 创建并注入，全链路共享同一实例）
        """
        self.manager = manager
        self.ld_folder = manager.ld_folder
        self.instance_id = manager.instance_id
        ldopengl_dll = os.path.abspath(os.path.join(manager.ld_folder, './ldopengl64.dll'))
        logger.info('LDOpenGL init, ')
        logger.info(f'ld_folder={self.ld_folder}, ')
        logger.info(f'ldopengl_dll={ldopengl_dll}, ')
        logger.info(f'instance_id={self.instance_id}')
        try:
            self.lib = ctypes.WinDLL(ldopengl_dll)
        except OSError as e:
            logger.error(e)
            if not os.path.exists(ldopengl_dll):
                raise LDOpenGLIncompatible(
                    f'ldopengl_dll={ldopengl_dll} does not exist, '
                    f'ldopengl requires LDPlayer >= 9.0.78, please check your version'
                )
            else:
                raise LDOpenGLIncompatible(
                    f'ldopengl_dll={ldopengl_dll} exist, '
                    f'but cannot be loaded'
                )
        # Get info after loading DLL, so DLL existence can act as a version check
        self.console = manager
        self.info = self.get_player_info_by_index(self.instance_id)

        self.lib.CreateScreenShotInstance.restype = ctypes.c_void_p

        instance_ptr = ctypes.c_void_p(self.lib.CreateScreenShotInstance(self.instance_id, self.info.playerpid))
        self.screenshot_instance = IScreenShotClass(instance_ptr)
    def disconnect(self):
        if self.screenshot_instance:
            try:
                import threading
                threading.Thread(target=self.screenshot_instance.release).start()
            except Exception as e:
                logger.warning(f"释放 screenshot_instance 时异常: {e}")
            self.screenshot_instance = None
    def reconnect(self):
        """重建截图实例：模拟器重启（pid 变化）或分辨率变更后旧实例失效"""
        self.disconnect()
        self.info = self.get_player_info_by_index(self.instance_id)
        instance_ptr = ctypes.c_void_p(self.lib.CreateScreenShotInstance(self.instance_id, self.info.playerpid))
        self.screenshot_instance = IScreenShotClass(instance_ptr)
    def get_player_info_by_index(self, instance_id: int):
        """按实例号查找 LDPlayerInfo；未找到或未开机抛 LDOpenGLError"""
        for info in self.console.list2():
            if info.index == instance_id:
                logger.info(f'Match LDPlayer instance: {info}')
                if not info.sysboot:
                    raise LDOpenGLError('Trying to connect LDPlayer instance but emulator is not running')
                return info
        raise LDOpenGLError(f'No LDPlayer instance with index {instance_id}')
    @retry
    def screenshot(self):
        """
        Returns:
            np.ndarray: Image array in BGR color space
                Note that image is upside down
        """
        width, height = self.info.width, self.info.height

        img_ptr = self.screenshot_instance.cap()
        # ValueError: NULL pointer access
        if img_ptr is None:
            raise LDOpenGLError('Empty image pointer')

        img = ctypes.cast(img_ptr, ctypes.POINTER(ctypes.c_ubyte * (height * width * 3))).contents

        image = np.ctypeslib.as_array(img).reshape((height, width, 3))
        return image

class LDControl(Android):

    ldclient = None

    def __init__(self, cfg):
        super().__init__(cfg = cfg)
        self.EmulatorInfo_path = os.path.dirname(extract_folder_path(self.startCmdline))
        self.manager = LDManager(self.EmulatorInfo_path, self.instance_id)
    def init(self):
        if not super().init(): return False
        if self.instance_id is not None:
            try:
                # 等待模拟器就绪须有超时：ldconsole 查询持续失败时 isRunning()
                # 恒为 False，无界循环会表现为任务卡死
                endtime = time.time() + self.cfg.connectionTimeout.value
                while not self.isRunning():
                    if time.time() > endtime:
                        logger.warning('Wait emulator startup timeout. LDControl init failure.')
                        return None
                    schedule.sleep(2)
                schedule.sleep(1)
                old_client = self.ldclient
                self.ldclient = LDOpenGLImpl.get_instance(self.manager)
                if old_client is self.ldclient and not self.check_connection():
                    # 复用的池中实例可能仍指向已重启的进程或旧分辨率（缓存 info
                    # 不会随 get_instance 刷新），释放后重建截图实例
                    logger.warning('LDOpenGL instance stale, recreating screenshot instance.')
                    LDOpenGLImpl.release_instance(self.EmulatorInfo_path, self.instance_id)
                    self.ldclient = LDOpenGLImpl.get_instance(self.manager)
                self.connections[self.device] = self
                return self
            except Exception as e:
                logger.warning(e.__str__())
                logger.warning("Emulator info incorrect.")
        else:
            logger.warning("Invalid serial. Unable to use Init NemuControl.")

    def _cleanup(self):
        super()._cleanup()
        try:
            if self.ldclient:
                self.ldclient.release_instance(self.EmulatorInfo_path,self.instance_id)
        except Exception as e:
            logger.debug(e)
        self.ldclient = None 
    def isRunning(self):
        return self.manager.is_running(self.instance_id)

    def check_connection(self):
        """检查 LDOpenGL 截图实例是否仍指向存活的模拟器进程与当前分辨率
        （任务再次启动时判断是否需要重新初始化）"""
        client = self.ldclient
        if client is None:
            return False
        try:
            info = self._current_instance_info()
        except Exception as e:
            logger.debug(f'LD connection check failed: {e}')
            return False
        if info is None:
            return False
        cached = client.info
        return (info.sysboot == 1
                and info.playerpid == cached.playerpid
                and (info.width, info.height) == (cached.width, cached.height))

    def _current_instance_info(self):
        for info in self.manager.list2():
            if info.index == self.instance_id:
                return info
        return None

    def screenshot(self):
        try:
            with self._operation_lock:
                image = self.ldclient.screenshot()
        except RequestHumanTakeover:
            # 重试耗尽且模拟器确认已退出时给出明确停止原因
            if not self.isRunning():
                raise ScriptStop('模拟器已退出') from None
            raise
        # flip image, also copy image array (no dst=image)
        if self.manager.orientation == 2:
            # You may randomly get orientation=2 on ldplayer, but emulators can't be upside-down
            # If device is upside-down, image is 180 degree rotated (flipped both vertically and horizontally)
            # plus the different pixel order, we only need to flip it horizontally
            image = cv2.flip(image, 1)
        else:
            # Normal case
            # Pointer data has different pixel order (positive y-axis upwards)
            # we need to flip it vertically to the image pixel order (positive y-axis downwards)
            image = cv2.flip(image, 0)
        height, width = image.shape[:2]
        # 模板与匹配管线均为 BGR，此处不要做色彩转换
        if height>width:
            image = cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE)
        return image
    @property
    def available(self):
        return self.isRunning()

    def touch(self, pos,wait=0):
        return super().touch(pos,wait)

    def swipe(self, p1, p2, duration=0.8, steps=5):
        return super().swipe(p1, p2, duration, steps)

    def isInGame(self):
        return self.manager.is_app_foreground(self.package)

    def launch(self):
        if not self.manager.is_package_installed(self.package):
            return logger.warning('FGO not install')
        self.manager.launch_app(self.package)
        return True
