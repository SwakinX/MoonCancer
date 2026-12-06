import time,logging,threading
from scripts.device.fastcap.adb import ADB
from scripts.device.fastcap.android import Android as Airtest
from scripts.device.fastcap.constant import CAP_METHOD
from scripts.device.fastcap.error import AdbError, DeviceConnectionError, ScreenError
from scripts.task.schedule import schedule
from common.logger import get_logger
from scripts.device.base import DeviceBase

logger=get_logger('Android')

class Android(DeviceBase):
    """Android设备控制类，继承自Airtest核心类"""
    def __init__(self, cfg):
        super().__init__(cfg)
        # 实例级操作锁：串行化本实例的输入/截图，防止 skip_monitor 与主循环操作交错；
        # 多开时不同实例互不阻塞
        self._operation_lock = threading.Lock()
        logger.debug(f'Adb PATH: {ADB.builtin_adb_path()}')
    def get_android_version(self):
        try:
            res = ADB(self.device).cmd(['shell', 'getprop', 'ro.build.version.sdk'], timeout=10)
            return int(res.strip())
        except Exception as e:
            logger.debug(f"获取Android版本失败：{e}")
            return 0

    def init(self):
        if self.device is None:
            return schedule.stop("Device not set")
        endtime = time.time() + self.cfg.connectionTimeout.value
        while time.time() < endtime:
            try:
                if not self.isRunning():
                    schedule.sleep(2)
                    continue
                api_level = self.get_android_version()
                if api_level >= 33:
                    self.client = Airtest(self.device, cap_method=CAP_METHOD.JAVACAP)
                    logger.info(f"Initializing Device (Android 13+): {self.device}")
                else:
                    self.client = Airtest(self.device)
                    logger.info(f"Initializing Device: {self.device}")
                self.connections[self.device] = self
                return self
            except Exception as e:
                logger.debug(f"连接设备失败：{e}")
            # server 重启同样可能撞上 adb 抖动：失败不中断重试循环
            try:
                ADB().cmd(['kill-server'], device=False)
            except Exception as e:
                logger.debug(e)
            schedule.sleep(2)
            try:
                ADB().cmd(['start-server'], device=False)
            except Exception as e:
                logger.debug(e)
        from scripts.notify import tray_notify
        from PySide6.QtCore import QCoreApplication
        tray_notify(QCoreApplication.translate('fgoAndroid', "设备连接失败"),
                    QCoreApplication.translate('fgoAndroid', "请检查设备连接"), "error", 3000)
        logger.warning(f"Device connect failure: {self.device}")

    def _cleanup(self):
        try:
            if self.client:
                self.client.disconnect()
        except Exception as e:
            logger.debug(e)
        self.client = None

    def isRunning(self):
        # adb server 重启 / 模拟器 adbd 未就绪时 connect 会以 protocol fault 等
        # 非零退出上抛 AdbError（真机 2026-11-30 实测打穿 run_simulator 等待循环）——
        # 探测失败按未运行处理，交由上层循环重试直至超时
        try:
            res = ADB().cmd(f'connect {self.device}',device=False)
        except Exception as e:
            logger.debug(f'connect probe failed: {e}')
            return False
        if 'connected' in res:
            return True
        else:
            logger.warning(res)
        return False
    @property
    def available(self):
        if not self.device:
            return False
        try:
            if self.client.touch_proxy.server_proc.poll() is None:
            # 再用 adb 检查设备是否还在线
                devices = self.enumDevices()
                if self.device in devices:
                    return True
        except Exception as e:
            logger.debug(e)
        return False

    @staticmethod
    def enumDevices():return[i for i,_ in ADB().devices('device')]
        
    def touch(self, pos, wait=0):
        with self._operation_lock:
            self.client.touch(pos)
        schedule.sleep(wait * .001)

    def swipe(self, begin, end, duration=0.5, steps=5, fingers=1):
        with self._operation_lock:
            self.client.swipe(begin, end, duration, steps, fingers)

    def screenshot(self):
        """获取屏幕截图

        底层快照链路（minicap 流 recv / adb 无超时命令）没有超时语义——
        adbd 半死或 VM 挂起时 recv 永久阻塞且不抛任何异常（真机 2026-11-30：
        MuMu 冷启动期整个任务静默卡死，与 protocol fault 崩溃是孪生问题）。
        用看门狗线程限时，超时按连接断裂走既有重试恢复路径。
        """
        for _ in range(5):
            try:
                raw_img = self._snapshot_bounded()
                if raw_img is None:
                    # 空帧：读帧超时（锁屏/画面无更新）或流已失效，重建后再取
                    logging.debug('screenshot returned None, retry after re-init')
                    if not self.init():
                        break
                    continue
                return raw_img
            # ScreenError/AdbError：截图方法探测失败或 adb 掉线（模拟器冷启动期常见），
            # 与连接断裂同样按可恢复处理，重连后重试
            except (ConnectionError, OSError, StopIteration, ScreenError, AdbError,
                    DeviceConnectionError) as e:
                logging.debug(f'Connection broken, retry init Android ERROR INFO: {e}')
                if self.simulator_is_running():
                    # 重连已耗尽 connectionTimeout 仍未成功，再重试只是重复等待
                    if not self.init():
                        break
                else:
                    schedule.stop('simulator closed')
                    schedule.sleep(0)
        raise RuntimeError('screenshot failed after retries')

    def _snapshot_bounded(self, timeout=30):
        """限时快照：client.snapshot() 无超时保护，放入守护线程限时等待。

        超时抛 ConnectionError 触发上层重连恢复；底层异常原样上抛
        （非连接类错误不属于本方法的重试范围，保持旧行为）。"""
        box = []

        def _work():
            try:
                with self._operation_lock:
                    box.append(self.client.snapshot())
            except BaseException as e:
                box.append(e)

        worker = threading.Thread(target=_work, daemon=True, name='MC-snapshot-watchdog')
        worker.start()
        worker.join(timeout)
        if not box:
            raise ConnectionError(f'snapshot watchdog timeout ({timeout}s)')
        item = box[0]
        if isinstance(item, BaseException):
            raise item
        return item

    def isInGame(self):
        "检查游戏是否运行"
        activities = self.client.get_top_activity()
        if activities:
            package = activities[0]
            if self.package in package:
                return True
        return False

    def launch(self):
        """启动游戏应用"""
        try:
            self.client.start_app(self.package)
        except Exception as e:
            logger.debug(e)
            return False
        schedule.sleep(1)
        return True