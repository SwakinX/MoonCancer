# coding: utf-8
"""测试 GUI 共享上下文：设备连接、画面源管理、截图注入识别模块、实时画面线程"""
import logging
import os
import sys
import time
import threading
import traceback

from PySide6.QtCore import QObject, Signal

from common.logger import get_logger, log_dir

# 测试 GUI 专用日志：进主日志链(MC.TestGUI -> 终端/主界面) + 独立文件 ../logs/testGUI.log
logger = get_logger('TestGUI')
try:
    if not any(getattr(h, '_test_gui_file', False) for h in logger.handlers):
        from logging.handlers import TimedRotatingFileHandler
        _fh = TimedRotatingFileHandler(os.path.join(log_dir, 'testGUI.log'),
                                       when='midnight', backupCount=7, encoding='utf-8')
        _fh.setFormatter(logging.Formatter('[%(asctime)s][%(levelname)s] %(message)s'))
        _fh._test_gui_file = True
        logger.addHandler(_fh)
except Exception:
    pass


class SimpleDevice:
    """跳过 CheatEngine 的轻量设备门面，接口与 scripts.device.controller.Device 保持一致"""

    def __init__(self, I):
        self.I = I
        self.isInited = True

    def init(self):
        return True

    @property
    def available(self):
        try:
            return bool(self.I.available)
        except Exception:
            return False

    def touch(self, pos, wait=0):
        return self.I.touch(pos, wait)

    def swipe(self, p1, p2, duration=0.8, steps=5):
        return self.I.swipe(p1, p2, duration, steps)

    def press(self, key, wait=0):
        from common.const import KEYMAP
        return self.I.touch(KEYMAP[key], wait)

    def isRunning(self):
        return self.I.isRunning()

    def isInGame(self):
        return self.I.isInGame()

    def launch(self):
        return self.I.launch()


class TestContext(QObject):
    frame_received = Signal(object)        # np.ndarray 原始帧(设备色彩空间)；截图失败时发 None
    connected_changed = Signal(bool)
    log_line = Signal(str)
    rect_selected = Signal(tuple)          # 相对坐标 (x1, y1, x2, y2) 0~1
    code_refreshed = Signal(bool)          # 热刷新完成(是否全部成功)
    notify = Signal(str, str, str)         # 消息框提醒 (级别 error/warning/success, 标题, 内容)
    frame_source_changed = Signal(str)     # 识别截图源切换('live'/'frozen')

    def __init__(self):
        super().__init__()
        self.device = None                 # Device 门面或 SimpleDevice
        self.skip_ce = False
        self.connected = False
        self.frame_source = 'frozen'       # 'live' 每次运行实时截图 | 'frozen' 使用冻结帧
        self.raw_frame = None              # 最近一帧原始截图
        self.frozen_frame = None           # 冻结帧(截取一帧或本地图片)
        self.frozen_is_rgb = False
        self.display_rgb = None            # None=按模拟器类型自动，True/False 强制
        self.live_interval = 1.0 / 3       # 实时画面截图间隔(秒)
        self.live_fps = 0.0                # 实测帧率(指数平滑)
        self._live_thread = None
        self._live_stop = threading.Event()

    # ---------------- 基础 ----------------
    def ensure_ocr(self):
        """确保 OCR 引擎已初始化(识别类方法用到 OCR 时先调用)"""
        from scripts.detect.ocr import ocr
        from common.config import cfgGUI
        if getattr(ocr, '_engine', None) is None:
            self.log('OCR 引擎初始化中(首次加载模型较慢)...')
            try:
                if ocr.init(cfgGUI.inferenceEngine.value) is False:
                    # 新版 init 资源缺失时返回 False 且 _engine 保持 None
                    raise RuntimeError(
                        'OCR 初始化失败: 模型/配置资源缺失，'
                        f'请检查 {getattr(__import__("common.const", fromlist=["OCR_CONFIG_PATH"]), "OCR_CONFIG_PATH", "../assets/config/config.yaml")}'
                        ' 与 ../models 目录是否完整')
                self.log('OCR 引擎已就绪')
            except Exception as e:
                self.notify_error('OCR 引擎初始化失败', e, tb_limit=4)
                raise

    def log(self, msg):
        msg = str(msg)
        try:
            logger.info(msg)
        except Exception:
            pass
        self.log_line.emit(msg)

    def alert(self, level, title, content=''):
        """弹出消息框提醒(跨线程安全)，同时写入日志"""
        self.log(f'[{title}] {content}' if content else title)
        self.notify.emit(level, title, str(content)[:300])

    def notify_error(self, title, err=None, tb_limit=0):
        """错误提醒：err 为异常时附加信息与可选堆栈"""
        import traceback as _tb
        content = str(err) if err is not None else ''
        if tb_limit:
            content = content + '\n' + _tb.format_exc(limit=tb_limit) if err is not None \
                else _tb.format_exc(limit=tb_limit)
        self.alert('error', title, content)

    def is_rgb(self):
        """所有设备驱动产出的帧实际均为 BGR(与 cv2.imread 模板一致)：
        - MuMu: nemu_capture_display 缓冲为 RGBA，代码里的 COLOR_BGRA2RGB 连续
          交换两次通道，净结果即 BGR
        - 雷电: ldopengl cap() 直接输出 BGR
        - ADB: airtest snapshot 为 BGR
        """
        return False

    def source_is_rgb(self):
        if self.frame_source == 'frozen' and self.frozen_frame is not None:
            return self.frozen_is_rgb
        return self.is_rgb()

    # ---------------- 截图源 ----------------
    def _frozen_screenshot(self):
        return self.frozen_frame

    def screenshot_func(self):
        """当前帧源对应的截图函数(用于注入 XDetectBase.screenshot)"""
        if self.device is not None and self.frame_source == 'live':
            return self.device.I.screenshot
        if self.frozen_frame is not None:
            return self._frozen_screenshot
        return None

    def set_frame_source(self, source, quiet=False):
        """切换识别截图源；切到实时即取消冻结（丢弃冻结帧）"""
        self.frame_source = 'live' if source == 'live' else 'frozen'
        if self.frame_source == 'live':
            self.frozen_frame = None
            self.frozen_is_rgb = False
        self.update_injection(quiet=quiet)
        self.frame_source_changed.emit(self.frame_source)

    def update_injection(self, quiet=False):
        """把当前截图源接到识别模块

        新架构下 XDetectBase.screenshot 是 property(经 current_device() 按线程解析)，
        设备连接(Device.getDevice)后 live 模式无需注入，依赖 property 自动解析；
        仅冻结帧/本地图片模式才做类级注入(优先于 property)，断开时清理恢复 property。
        """
        try:
            fd = sys.modules.get('scripts.detect.detector')
            if fd is None:
                return
            func = self.screenshot_func()
            if func is not None and (self.frame_source != 'live' or self.device is None):
                # frozen/图片：保存原 property 后类级注入覆盖（清理时按保存引用恢复，
                # 不能 del——del 移除的是 property 本体，live 模式识别即 AttributeError）
                if not hasattr(fd.XDetectBase, '_orig_screenshot_property'):
                    fd.XDetectBase._orig_screenshot_property = fd.XDetectBase.__dict__.get('screenshot')
                fd.XDetectBase.screenshot = func  # frozen/图片：类级注入覆盖 property
            else:
                # live 或无源：恢复原 property 的多开解析（无注入历史时跳过）
                orig = getattr(fd.XDetectBase, '_orig_screenshot_property', None)
                if orig is not None:
                    fd.XDetectBase.screenshot = orig
            if not quiet:
                if func is None:
                    self.log('识别截图源 -> 无(未连接且无冻结帧)')
                else:
                    src = '设备实时截图' if (self.device and self.frame_source == 'live') else '冻结帧'
                    self.log(f'识别截图源 -> {src}')
        except Exception as e:
            self.log(f'注入截图函数失败: {e!r}')

    def run_frame(self):
        """按当前帧源取一帧原始画面；无冻结帧时自动从设备截取一张。
        总是同步刷新 frozen_frame(方法页"截一帧"后的下一次运行要拿到新帧)"""
        if self.device is None and self.frozen_frame is None:
            raise RuntimeError('没有可用画面源：请先连接设备、截取一帧或加载本地图片')
        if self.device is not None:
            frame = self.device.I.screenshot()
            self.raw_frame = frame
            self.frozen_frame = frame
            self.frozen_is_rgb = self.is_rgb()
            self.update_injection(quiet=True)
            return frame
        return self.frozen_frame

    # ---------------- 识别实例 ----------------
    def make_detect(self, cls_name='XDetectBase'):
        """按当前帧源创建识别实例(走真实代码路径，hot reload 后自动使用新代码)"""
        try:
            # 未绑定线程的停止态在全局 ui_schedule 上（schedule.reset 不清停止态）：
            # 上一次"停止"残留的 cancelled 令牌会让 DetectBase 实例化即抛 ScriptStop，
            # 此处续发（健康令牌不动，不干扰并发运行的其他测试）
            from scripts.task.schedule import ui_schedule
            if ui_schedule.is_cancelled():
                ui_schedule.new_token()
        except Exception:
            pass
        fd = sys.modules.get('scripts.detect.detector')
        if fd is None:
            raise RuntimeError('scripts.detect.detector 未加载')
        # 当前没有画面帧时自动从设备截取一张；完全无来源则给出可读错误
        if self.screenshot_func() is None:
            if self.device is not None:
                self.run_frame()
            else:
                raise RuntimeError('没有可用画面源：请先连接设备、截取一帧或加载本地图片')
        self.update_injection(quiet=True)
        cls = getattr(fd, cls_name, None)
        if cls is None:
            raise RuntimeError(f'识别类不存在: {cls_name}')
        inst = cls()
        self._defuse()
        return inst

    @staticmethod
    def _defuse():
        """重置熔断计数，测试中频繁实例化 DetectBase 不应触发熔断"""
        try:
            from scripts.battle.fuse import fuse
            fuse.value = 0
        except Exception:
            pass

    # ---------------- 连接 ----------------
    def _refresh_task_binding(self):
        """手动连接路径的任务令牌/绑定刷新（不在 TaskService 生命周期内，无人发新令牌）。

        disconnect 的 schedule.stop('用户断开') 会让 ctx.token 永久 cancelled
        （token 化后 reset 明确不清停止态）——残留的 cancelled 态会让连接流程里
        任何 schedule.sleep 立即抛 ScriptStop。清线程绑定（配置可能已切换，旧绑定
        会污染 resolve_ui_ctx 的解析）并给当前 UI 配置的 ctx 发新令牌：
        任务运行中（token 健康）不受影响，占用检查照常拦截。"""
        from scripts.task.context import unbind_thread, resolve_ui_ctx
        from scripts.task.schedule import ui_schedule
        unbind_thread()
        ui_schedule.reset()
        # 全局实例令牌恢复：disconnect 的 stop 会 cancel 全局实例令牌（未绑定
        # 线程经代理落到它），重连时换新让未绑定线程恢复正常
        ui_schedule.new_token()
        ctx = resolve_ui_ctx()
        if ctx.token.is_cancelled:
            ctx.token = ctx.schedule.new_token()
        return ctx

    def connect(self, skip_ce=False, auto_refresh=False):
        """连接设备(阻塞，应在后台线程调用)"""
        if auto_refresh:
            from devTools.test_gui.hotreload import reload_modules
            self.stop_live()
            self.disconnect(quiet=True)
            reload_modules(self.log)
        self.disconnect(quiet=not self.connected)
        from common.config import cfg
        self._refresh_task_binding()
        self.skip_ce = skip_ce
        self.log(f'开始连接 {cfg.simulatorType.value} {cfg.device.value} ...')
        try:
            if skip_ce:
                device = self._connect_direct(cfg)
            else:
                from scripts.device.controller import Device
                Device.reset_all()
                device = Device.getDevice(cfg)
                if device is None:
                    self.alert('warning', '连接失败',
                               'Device.getDevice 返回 None，原因见上方 CheatEngine 错误。'
                               + self._ce_diagnose(cfg))
                    return False
                if not device.init():
                    self.alert('error', '连接失败', 'device.init() 失败')
                    return False
            self.device = device
            self.connected = True
            self.connected_changed.emit(True)
            self.update_injection()
            # 连接后立即截取一帧：截图注入马上生效，画布也有内容
            try:
                frame = device.I.screenshot()
                self.raw_frame = frame
                self.frozen_frame = frame
                self.frozen_is_rgb = self.is_rgb()
                self.update_injection(quiet=True)
                self.frame_received.emit(frame)
                self.log(f'已自动截取一帧 {frame.shape[1]}x{frame.shape[0]}')
            except Exception as e:
                self.log(f'连接后截取首帧失败(可手动截取): {e!r}')
            self.log(f'连接成功: {cfg.device.value} ({cfg.simulatorType.value})')
            # 把连接工作线程绑定到当前配置的上下文：后续在该线程创建的识别实例、
            # task_manager 代理等都会解析到真实上下文(而非 _PlanFacade/无设备回退)
            try:
                from scripts.task.context import resolve_ui_ctx, bind_thread
                bind_thread(resolve_ui_ctx())
                from common.config import cfgGUI as _cfgGUI
                self.log(f'工作线程已绑定上下文: {_cfgGUI.currentCfg.value}')
            except Exception as e:
                self.log(f'绑定上下文失败(不影响连接): {e!r}')
            # 连接成功后预初始化 OCR 引擎(首次加载模型约数秒)，
            # 后续识别/OCR 测试与片段无需再等待
            try:
                self.ensure_ocr()
            except Exception:
                pass  # 失败已在 ensure_ocr 内弹窗+记录，不阻断连接
            return True
        except Exception as e:
            self.log(f'连接失败: {e!r}')
            self.log(traceback.format_exc(limit=6))
            self.alert('error', '连接失败', repr(e))
            return False

    @staticmethod
    def _ce_diagnose(cfg):
        """CheatEngine(pymem) 不可用时的原因诊断"""
        name = cfg.vmProcessName.value
        try:
            import psutil
            running = any(p.info['name'] == name for p in psutil.process_iter(['name']))
        except Exception:
            running = None
        if running is False:
            return (f'诊断: 虚拟机进程 {name} 未运行——请先启动模拟器，'
                    '或在连接设置中修改"模拟器虚拟机进程名称"。')
        if running:
            return (f'诊断: 虚拟机进程 {name} 在运行但 pymem 打开失败'
                    '(Could not open process)，通常是权限不足——'
                    '以管理员身份运行本工具即可启用内存修改；'
                    '勾选"跳过 CheatEngine 直连"不影响截图/触摸/识别测试。')
        return '诊断: 无法确认虚拟机进程状态，详见日志。'

    def _connect_direct(self, cfg):
        """跳过 CheatEngine，直连底层设备类(仅截图/触摸测试)。
        同样挂到当前配置的 TaskContext 上：XDetectBase.screenshot property
        经 current_device() 解析设备，不挂上下文则识别类截图会解析失败"""
        from scripts.device.controller import Device
        Device.reset_all()
        self._refresh_task_binding()
        cls = Device.types.get(cfg.simulatorType.value, Device.types['other'])
        inst = cls.get_instance(cfg)
        if not inst.init():
            raise RuntimeError(f'{cls.__name__}.init() 失败')
        device = SimpleDevice(inst)
        try:
            from scripts.task.context import resolve_ui_ctx
            resolve_ui_ctx().device = device
        except Exception as e:
            self.log(f'设备挂载到上下文失败(识别类截图可能不可用): {e!r}')
        return device

    def disconnect(self, quiet=False):
        """断开设备并清空连接池"""
        self.stop_live()
        # 中断卡在 schedule.sleep 循环里的后台操作(如一直等模拟器启动的连接)。
        # 必须 stop 到当前配置 ctx 的 schedule（绑定线程经代理转发到它）——直接
        # stop 模块级代理在 UI 线程会落到全局 _ui_schedule，中断所有未绑定线程
        # （模板测试/live 截图/OCR worker 等）
        try:
            from scripts.task.context import resolve_ui_ctx
            resolve_ui_ctx().schedule.stop('用户断开')
        except Exception:
            pass
        if self.device is not None or self.connected:
            # 从上下文摘除设备(property 链不再指向它)，再清运行态
            try:
                from scripts.task.context import resolve_ui_ctx, reset_runtime_state
                resolve_ui_ctx().device = None
                reset_runtime_state()
            except Exception:
                pass
            self.device = None
            self.connected = False
            self.connected_changed.emit(False)
            if not quiet:
                self.log('已断开')
        self.update_injection(quiet=True)

    # ---------------- 实时画面 ----------------
    def start_live(self, interval=None):
        if self.device is None:
            self.alert('warning', '未连接设备', '请先连接设备再开启实时画面')
            return False
        if self._live_thread and self._live_thread.is_alive():
            return True
        if interval:
            self.live_interval = interval
        self._live_stop.clear()
        self._live_thread = threading.Thread(target=self._live_loop, daemon=True, name='TestGUILive')
        self._live_thread.start()
        # 开启实时画面即取消画面冻结：识别改用设备实时截图
        self.set_frame_source('live')
        self.log(f'实时画面已开启 ({1 / self.live_interval:.1f} FPS)')
        return True

    def stop_live(self):
        self._live_stop.set()
        t = self._live_thread
        if t and t.is_alive():
            t.join(timeout=2)
        self._live_thread = None

    def _live_loop(self):
        from scripts.task.schedule import ScriptStop
        last = None
        fail_notified = False
        while not self._live_stop.is_set():
            t0 = time.time()
            try:
                if self.device is None:
                    break
                frame = self.device.I.screenshot()
                self.raw_frame = frame
                now = time.time()
                if last is not None:
                    dt = now - last
                    if dt > 0:
                        fps = 1.0 / dt
                        self.live_fps = fps if self.live_fps <= 0 else self.live_fps * 0.7 + fps * 0.3
                last = now
                fail_notified = False
                self.frame_received.emit(frame)
            except ScriptStop as e:
                self.log(f'实时画面停止: {e}')
                break
            except Exception as e:
                self.frame_received.emit(None)
                self.log(f'截图失败: {e!r}')
                if not fail_notified:   # 连续失败只提醒一次，恢复后重置
                    fail_notified = True
                    self.alert('warning', '实时画面截图失败', repr(e))
                if self._live_stop.wait(1.0):
                    break
                continue
            self._live_stop.wait(max(0.02, self.live_interval - (time.time() - t0)))
