from scripts.task.schedule import schedule, ScriptStop
from common.paths import extract_folder_path
from common.proc import safe_run
from scripts.device.base import DeviceBase
import numpy as np
import os.path,time
import ctypes
import sys
import cv2
import threading
from concurrent.futures import TimeoutError as FutureTimeoutError
from scripts.emulator_manager import MuMuManager
from common.logger import get_logger
from scripts.device.retry import RequestHumanTakeover, make_retry
logger = get_logger("Nemu")

class NemuIpcIncompatible(Exception):
    pass


class NemuIpcError(Exception):
    pass

class JobTimeout(Exception):
    pass

# 建连阶段可重试的瞬时故障：IPC 调用超时与会话级 IPC 失败。future.result 超时
# 在 3.11+ 即内建 TimeoutError，3.10 为 concurrent.futures 的独立类，两者都接
IPC_TRANSIENT = (TimeoutError, FutureTimeoutError, NemuIpcError)


# reference : [ https://github.com/LmeSzinc/AzurLaneAutoScript/blob/master/module/device/method/nemu_ipc.py ]
retry = make_retry(
    incompatible=(NemuIpcIncompatible,),
    reconnect=(NemuIpcError,),
    timeout=(JobTimeout, TimeoutError),
    screenshot_timeout=True,
    log=logger,
)
class CaptureStd:
    """
    Capture stdout and stderr from both python and C library
    https://stackoverflow.com/questions/5081657/how-do-i-prevent-a-c-shared-library-to-print-on-stdout-in-python/17954769

    ```
    with CaptureStd() as capture:
        # String wasn't printed
        print('whatever')
    # But captured in ``capture.stdout``
    print(f'Got stdout: "{capture.stdout}"')
    print(f'Got stderr: "{capture.stderr}"')
    ```
    """

    def __init__(self):
        self.stdout = b''
        self.stderr = b''

    def _redirect_stdout(self, to):
        sys.stdout.close()
        os.dup2(to, self.fdout)
        sys.stdout = os.fdopen(self.fdout, 'w')

    def _redirect_stderr(self, to):
        sys.stderr.close()
        os.dup2(to, self.fderr)
        sys.stderr = os.fdopen(self.fderr, 'w')

    def __enter__(self):
        self.fdout = sys.stdout.fileno()
        self.fderr = sys.stderr.fileno()
        self.reader_out, self.writer_out = os.pipe()
        self.reader_err, self.writer_err = os.pipe()
        self.old_stdout = os.dup(self.fdout)
        self.old_stderr = os.dup(self.fderr)

        file_out = os.fdopen(self.writer_out, 'w')
        file_err = os.fdopen(self.writer_err, 'w')
        self._redirect_stdout(to=file_out.fileno())
        self._redirect_stderr(to=file_err.fileno())
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self._redirect_stdout(to=self.old_stdout)
        self._redirect_stderr(to=self.old_stderr)
        os.close(self.old_stdout)
        os.close(self.old_stderr)

        self.stdout = self.recvall(self.reader_out)
        self.stderr = self.recvall(self.reader_err)
        os.close(self.reader_out)
        os.close(self.reader_err)

    @staticmethod
    def recvall(reader, length=1024) -> bytes:
        fragments = []
        while 1:
            chunk = os.read(reader, length)
            if chunk:
                fragments.append(chunk)
            else:
                break
        output = b''.join(fragments)
        return output


class CaptureNemuIpc(CaptureStd):
    instance = None
    _lock = threading.Lock()   # 进程级：重定向的是全局 fd 1/2，跨实例（多开）关键段串行化

    def __init__(self, logger):
        super().__init__()
        self.logger = logger
        self._active = False   # 本次实例是否真正执行了重定向（no-op 重入的对称退出依据）

    def is_capturing(self):
        """
        Only capture at the topmost wrapper to avoid nested capturing
        If a capture is ongoing, this instance does nothing
        """
        cls = self.__class__
        return isinstance(cls.instance, cls) and cls.instance != self

    def __enter__(self):
        # 锁只包住「检查+重定向+登记」关键段，避免跨实例同时重定向全局 fd 1/2
        # 导致恢复链交错、fd 落到已丢弃的管道（控制台输出永久丢失）。窗口
        # （IPC 调用体）不持锁——其他实例按既有语义整体 no-op，DLL 输出随当前
        # 重定向进对方管道被丢弃，错误重试罕见可接受。
        with self._lock:
            if self.is_capturing():
                self._active = False
                return self
            super().__enter__()
            CaptureNemuIpc.instance = self
            self._active = True
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        # 对称退出依据自身 _active，而非 instance 现态：no-op enter 后若顶层
        # 已先恢复（instance=None），按 is_capturing 判断会误入恢复分支——
        # old_stdout 等快照不存在（AttributeError）或 fd 污染。
        with self._lock:
            if not self._active:
                return

            CaptureNemuIpc.instance = None
            self._active = False
            super().__exit__(exc_type, exc_val, exc_tb)

            self.check_stdout()
            self.check_stderr()

    def check_stdout(self):
        if not self.stdout:
            return
        self.logger.info(f'NemuIpc stdout: {self.stdout}')

    def check_stderr(self):
        if not self.stderr:
            return
        self.logger.error(f'NemuIpc stderr: {self.stderr}')

        # Calling an old MuMu12 player
        # Tested on 3.4.0
        # b'nemu_capture_display rpc error: 1783\r\n'
        # Tested on 3.7.3
        # b'nemu_capture_display rpc error: 1745\r\n'
        if b'error: 1783' in self.stderr or b'error: 1745' in self.stderr:
            raise NemuIpcIncompatible(
                'NemuIpc requires MuMu12 version >= 3.8.13, please check your version')
        # contact_id incorrect
        # b'nemu_capture_display cannot find rpc connection\r\n'
        if b'cannot find rpc connection' in self.stderr:
            raise NemuIpcError(self.stderr)
        # Emulator died
        # b'nemu_capture_display rpc error: 1722\r\n'
        # MuMuVMMSVC.exe died
        # b'nemu_capture_display rpc error: 1726\r\n'
        # No idea how to handle yet
        if b'error: 1722' in self.stderr or b'error: 1726' in self.stderr:
            raise NemuIpcError('Emulator instance is probably dead')


class NemuClient:
    connections = dict()
    _pool_lock = threading.RLock()
    _min_operation_interval = 0.02  # 最小操作间隔（秒），操作锁与计时为实例级以支持多开并行
    # 会话建立调用的专用超时（秒）：模拟器冷启动后首次握手可能明显慢于稳态 IPC
    # （系统负载下会超过热路径的 0.15s 默认值），沿用默认会把慢握手误判为失败
    CONNECT_TIMEOUT = 5
    _executor = None
    @staticmethod
    def get_instance(nemu_folder, instance_id: int, logger):
        with NemuClient._pool_lock:
            for (k, v) in NemuClient.connections.items():
                if v.nemu_folder == nemu_folder and v.instance_id == instance_id:
                    return v
            key = nemu_folder + str(instance_id)
            NemuClient.connections[key] = NemuClient(nemu_folder, instance_id, logger)
            return NemuClient.connections[key]

    @staticmethod
    def get_executor():
        if NemuClient._executor is None:
            from concurrent.futures import ThreadPoolExecutor
            NemuClient._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='NemuWorker')
        return NemuClient._executor

    @staticmethod
    def release_instance(nemu_folder, instance_id):
        with NemuClient._pool_lock:
            for (k, v) in NemuClient.connections.items():
                if v.nemu_folder == nemu_folder and v.instance_id == instance_id:
                    del NemuClient.connections[k]
                    v.disconnect()
                    return

    def __init__(self, nemu_folder, instance_id, logger, display_id=0):
        self.lib = None
        self._operation_lock = threading.Lock()
        self._last_operation_time = 0.0
        self.nemu_folder = nemu_folder
        self.instance_id = instance_id
        self.logger = logger
        self.display_id = display_id
        # 依次尝试各版本 MuMu12 的 dll 路径
        list_dll = [
            # MuMuPlayer12
            os.path.abspath(os.path.join(nemu_folder, './shell/sdk/external_renderer_ipc.dll')),
            # MuMuPlayer12 5.0
            os.path.abspath(os.path.join(nemu_folder, './nx_main/sdk/external_renderer_ipc.dll')),
            os.path.abspath(os.path.join(nemu_folder, './nx_device/12.0/shell/sdk/external_renderer_ipc.dll')),
            # MuMuPlayer12 6.0
            os.path.abspath(os.path.join(nemu_folder, './nx_device/15.0/shell/sdk/external_renderer_ipc.dll')),
        ]
        ipc_dll = ''
        for ipc_dll in list_dll:
            if not os.path.exists(ipc_dll):
                continue
            try:
                self.lib = ctypes.CDLL(ipc_dll)
                break
            except OSError as e:
                self.logger.error(e.__str__())
                self.logger.error(f'ipc_dll={ipc_dll} exists, but cannot be loaded')
                continue
        if not self.lib:
            self.logger.error("NemuIpc requires MuMu12 version >= 3.8.13, please check your version.")
            self.logger.error('None of the following path exists')
            for path in list_dll:
                self.logger.error(f'{path}')
            schedule.stop("Please check your MuMu Player 12 version and install path in MoonCaner settings.")

        self.logger.info('NemuIpcImpl init')
        self.logger.info(f'nemu_folder = {nemu_folder}')
        self.logger.info(f'ipc_dll     = {ipc_dll}')
        self.logger.info(f'instance_id = {instance_id}')
        self.logger.info(f'display_id  = {display_id}')

        self.connect_id: int = 0
        self.width = 0
        self.height = 0

    def connect(self):
        if self.connect_id > 0:
            return

        connect_id = self.ev_run_sync(
            self.lib.nemu_connect,
            self.nemu_folder, self.instance_id,
            timeout=self.CONNECT_TIMEOUT,
        )
        if connect_id == 0:
            # 连接失败必须抛异常中止：schedule.stop 只设置标志不中断当前调用栈，
            # 若继续往下执行 get_resolution()，会因 connect_id==0 再次 connect()，
            # 形成 connect↔get_resolution 无限递归重试（模拟器已退出时刷屏重连）
            raise NemuIpcError(
                'Connection failed, please check if nemu_folder is correct and emulator is running')

        self.connect_id = connect_id
        self.get_resolution()  # 分辨率在会话内基本不变，连接时缓存以省去每次截图的一次 IPC 往返

        # NemuClient.connections[self.connect_id] = self
        # logger.info(f'NemuIpc connected: {self.connect_id}')

    def disconnect(self):
        if self.connect_id == 0:
            return

        self.ev_run_sync(
            self.lib.nemu_disconnect,
            self.connect_id
        )

        # logger.info(f'NemuIpc disconnected: {self.connect_id}')
        self.connect_id = 0

        # executor 为所有实例共享，仅最后一个实例断开时才回收，
        # 否则多开场景下会破坏其它实例正在使用的资源（池锁可重入，release_instance 持锁调用不会死锁）
        with NemuClient._pool_lock:
            if NemuClient.connections:
                return

            if NemuClient._executor is not None:
                try:
                    NemuClient._executor.shutdown(wait=False)
                except Exception:
                    pass
                NemuClient._executor = None

    def reconnect(self):
        self.disconnect()
        self.connect()

    def is_alive(self):
        """轻量探测当前 IPC 会话是否存活（任务重启时判断是否需要重连，不改变连接状态）

        模拟器重启/崩溃后旧会话失效，nemu_capture_display 会返回非零或超时，
        借此以一次廉价的分辨率查询代替盲用旧连接。"""
        if self.connect_id == 0:
            return False
        try:
            self.get_resolution()
            return self.width > 0 and self.height > 0
        except Exception:
            return False

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.disconnect()
    def _wait_for_operation_interval(self):
        """等待操作间隔"""
        current_time = time.time()
        if current_time - self._last_operation_time < self._min_operation_interval:
            time.sleep(self._min_operation_interval - (current_time - self._last_operation_time))
        self._last_operation_time = time.time()

    def ev_run_sync(self, func, *args, **kwargs):
        """在线程池中执行阻塞的 MuMu IPC 调用并施加超时。

        说明：IPC 调用本身是纯阻塞的 ctypes 调用，用 concurrent.futures
        做超时控制（多线程并发安全，无需事件循环）。

        Args:
            func: Sync function to call
            *args:
            **kwargs:
                timeout (float): 调用超时（秒），默认 0.15

        Raises:
            TimeoutError: If function call timeout（由 retry_wrapper 捕获后重试）
            NemuIpcIncompatible:
            NemuIpcError
        """
        with self._operation_lock:
            self._wait_for_operation_interval()
            timeout = kwargs.pop('timeout', 0.15)
            executor = NemuClient.get_executor()
            future = executor.submit(func, *args, **kwargs)
            # 超时后底层 ctypes 调用仍在工作线程中运行（与原事件循环实现一致），
            # 抛出 TimeoutError 交给上层 retry_wrapper 重试
            result = future.result(timeout=timeout)

            err = False
            if func.__name__ == 'nemu_connect':
                if result == 0:
                    err = True
            else:
                if result > 0:
                    err = True

            if err:
                self.logger.warning(f'Failed to call {func.__name__}, result={result}')
                with CaptureNemuIpc(self.logger):
                    future = executor.submit(func, *args, **kwargs)
                    result = future.result(timeout=timeout)

            return result

    def get_resolution(self):
        """
        Get emulator resolution, `self.width` and `self.height` will be set
        """
        if self.connect_id == 0:
            self.connect()

        width_ptr = ctypes.pointer(ctypes.c_int(0))
        height_ptr = ctypes.pointer(ctypes.c_int(0))
        nullptr = ctypes.POINTER(ctypes.c_int)()

        ret = self.ev_run_sync(
            self.lib.nemu_capture_display,
            self.connect_id, self.display_id, 0, width_ptr, height_ptr, nullptr
        )
        if ret > 0:
            raise NemuIpcError('nemu_capture_display failed during get_resolution()')
        self.width = width_ptr.contents.value
        self.height = height_ptr.contents.value
    @retry
    def screenshot(self, timeout=0.15):
        """
        Returns:
            np.ndarray: Image array in RGBA color space
                Note that image is upside down
        """
        if self.connect_id == 0:
            self.connect()
        if self.height == 0:
            self.get_resolution()

        width_ptr = ctypes.pointer(ctypes.c_int(self.width))
        height_ptr = ctypes.pointer(ctypes.c_int(self.height))
        length = self.width * self.height * 4
        pixels_pointer = ctypes.pointer((ctypes.c_ubyte * length)())

        ret = self.ev_run_sync(
            self.lib.nemu_capture_display,
            self.connect_id, self.display_id, length, width_ptr, height_ptr, pixels_pointer,
            timeout=timeout,
        )
        if ret > 0:
            raise NemuIpcError('nemu_capture_display failed during screenshot()')

        # image = np.ctypeslib.as_array(pixels_pointer, shape=(self.height, self.width, 4))
        image = np.ctypeslib.as_array(pixels_pointer.contents).reshape((self.height, self.width, 4))
        image = cv2.cvtColor(image, cv2.COLOR_BGRA2RGB)
        cv2.flip(image, 0, dst=image)
        return image
    @retry
    def down(self, x, y):
        """
        Contact down, continuous contact down will be considered as swipe
        """
        if self.connect_id == 0:
            self.connect()
        if self.height == 0:
            self.get_resolution()

        ret = self.ev_run_sync(
            self.lib.nemu_input_event_touch_down,
            self.connect_id, self.display_id, x, y
        )
        if ret > 0:
            raise NemuIpcError('nemu_input_event_touch_down failed')
    @retry
    def up(self):
        """
        Contact up
        """
        if self.connect_id == 0:
            self.connect()

        ret = self.ev_run_sync(
            self.lib.nemu_input_event_touch_up,
            self.connect_id, self.display_id
        )
        if ret > 0:
            raise NemuIpcError('nemu_input_event_touch_up failed')

class NemuControl(DeviceBase):
    def __init__(self, cfg):
        super().__init__(cfg)
        # 实例级操作锁：多开时不同实例互不阻塞
        self._operation_lock = threading.Lock()
        self.mumu = MuMuManager()

    def init(self):
        if not self.checkMuMuBackgroundKeepAlive():
            return
        self.nemu_folder = os.path.dirname(os.path.dirname(extract_folder_path(self.startCmdline)))
        if self.instance_id is not None:
            try:
                # 等待模拟器就绪须有超时：MuMuManager 查询持续失败时 isRunning()
                # 返回 None，无界循环会表现为任务卡死（与 fgoAndroid.init 一致）
                endtime = time.time() + self.cfg.connectionTimeout.value
                while not self.isRunning():
                    if time.time() > endtime:
                        logger.warning('Wait emulator startup timeout. NemuControl init failure.')
                        return None
                    schedule.sleep(2)
                # 建连须有重试：isRunning 只保证 Android 已启动，渲染 IPC 未必就绪
                # （冷启动后首次握手偏慢/失败），单次失败即判初始化失败会让重开
                # 模拟器偶发连不上。连接阶段单独计时，预算内重试；模拟器确认已
                # 退出则不再重试。只重试瞬时故障（IPC_TRANSIENT）——其余异常与
                # 原先一致直接上抛，持久性故障（如 DLL 未加载）不占用整个预算
                endtime = time.time() + self.cfg.connectionTimeout.value
                while True:
                    try:
                        old_client = self.client
                        self.client = NemuClient.get_instance(self.nemu_folder, self.instance_id, logger)
                        if old_client is self.client:
                            self.client.reconnect()
                        self.setOrientation()
                        return self
                    except IPC_TRANSIENT as e:
                        if time.time() > endtime or self.isRunning() is False:
                            raise
                        logger.warning(f'Emulator connect failed, retrying: {e!r}')
                        schedule.sleep(1)
            except Exception as e:
                # repr 而非 str：TimeoutError 等异常的 str 为空，日志只剩一行空白
                # 无从定位（重开模拟器后连接失败的实际表现）
                logger.warning(repr(e))
                logger.warning("Emulator connect failure.")
                self._cleanup()
        else:
            logger.warning("Invalid serial. Unable to use Init NemuControl.")
    def checkMuMuBackgroundKeepAlive(self):
        if self.mumu.is_keep_alive_enabled(self.instance_id) is True:
            logger.warning('Detect Background Keep Alive is True.')
            self.mumu.set_keep_alive(self.instance_id, 'false')
            return logger.warning('Background Keep Alive closed. Please restart MuMu.')
        return True
        
    def _cleanup(self):
        try:
            if self.client:
                self.client.release_instance(self.nemu_folder,self.instance_id)
        except Exception as e:
            logger.debug(e)
        self.client = None
        # NemuClient.connections.clear()
    def setOrientation(self):
        self.client.get_resolution()
        rotates = 0
        while self.client.width < self.client.height:
            # 旋转工具持续失效时会无限循环调用 rotate，限制次数后明确失败
            if rotates >= 3:
                raise NemuIpcError('Emulator rotate failure, please set landscape resolution manually')
            safe_run([self.mumu.manager_path, "control", "-v", str(self.instance_id), "tool", "func", "-n", "rotate"])
            self.client.get_resolution()
            self.client.reconnect()
            rotates += 1

    def isRunning(self):
        res = self.mumu.is_running(self.instance_id)
        if res is not None:
            return res
        logger.warning('Get MuMu status falure.')

    def check_connection(self):
        """检查 Nemu IPC 连接是否仍可用（任务再次启动时判断是否需要重新初始化）"""
        client = self.client
        if client is None:
            return False
        try:
            return client.is_alive()
        except Exception as e:
            logger.debug(f'Nemu connection check failed: {e}')
            return False

    def _ipc(self, func, *args, **kwargs):
        """调用 NemuClient 方法；重试耗尽且模拟器确认已退出时转为 ScriptStop，
        给出明确的停止原因，而不是让任务以模糊的 IPC 异常结束"""
        try:
            return func(*args, **kwargs)
        except RequestHumanTakeover:
            if self.isRunning() is False:
                raise ScriptStop('模拟器已退出') from None
            raise

    def swipe(self, p1, p2, duration=0.8, steps=5):
        p1 = self.get_absolute_coordinate(p1)
        p2 = self.get_absolute_coordinate(p2)
        points = self.__swipe_move(p1, p2, steps=steps)
        interval = float(duration) / (steps + 1)
        with self._operation_lock:
            self._ipc(self.client.down, *p1)
            time.sleep(.1)
            for point in points:
                self._ipc(self.client.down, *point)
                time.sleep(interval)
            self._ipc(self.client.down, *p2)
            self._ipc(self.client.up)
        schedule.sleep(0.050)
        return p1, p2

    def screenshot(self):
        with self._operation_lock:
            return self._ipc(self.client.screenshot)
    @property
    def available(self):
        return self.isRunning()

    def touch(self, pos,wait=0):
        pos = self.get_absolute_coordinate(pos)
        with self._operation_lock:
            self._ipc(self.client.down, pos[0], pos[1])
            time.sleep(0.01)
            self._ipc(self.client.up)
        schedule.sleep(wait*0.001)
        return pos

    def isInGame(self):
        state = self.mumu.get_app_state(self.instance_id, self.package)
        match state:
            case None: return logger.debug("获取应用信息失败")
            case 'not_installed': return logger.warning("未检测到FGO，请手动打开游戏")
            case "stopped": return False
            case "running": return True
    
    def launch(self):
        if self.mumu.launch_app(self.instance_id, self.package):
            return True
        return False

    def get_absolute_coordinate(self, coord):
        assert isinstance(coord, (tuple, list)) and len(coord) == 2, "Coordinates must be a tuple or list of length 2"
        assert all(isinstance(i, (int, float)) for i in coord), f"Coordinates must contain only numbers (int or float), but got {coord}"

        if coord[0] <= 1 and coord[1] <= 1:
            if self.client.height == 0:
                self.client.get_resolution()
            w, h = (self.client.width, self.client.height)
            return (int(coord[0] * w), int(coord[1] * h))
        return (int(coord[0]),int(coord[1]))
    def __swipe_move(self, tuple_from_xy, tuple_to_xy, steps=5):
        """
        Return a sequence of swipe motion events (only MoveEvent)
        Args:
            tuple_from_xy: start point
            tuple_to_xy: end point
            steps: size of swipe step, default is 5

        Returns:
            [[from_x, from_y], ..., [to_x, to_y]]
        """
        from_x, from_y = tuple_from_xy
        to_x, to_y = tuple_to_xy

        ret = []
        for i in range(1, steps):
            ret.append([int(from_x + (to_x - from_x) * i / steps),
                                  int(from_y + (to_y - from_y) * i / steps)])
        ret.append([to_x, to_y])
        return ret
