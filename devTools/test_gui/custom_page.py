# coding: utf-8
"""页面3：自定义方法测试 —— 通用反射调用器
识别类(XDetectBase/CN/JP)、设备类(Device/I)、模拟器管理器。
(XDetect 工厂与 OCR 单例不在此列出：前者本身无可枚举方法，后者已有识别测试页)"""
import inspect
import threading
import time
import traceback

from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QVBoxLayout, QGridLayout)
from qfluentwidgets import (BodyLabel, StrongBodyLabel, PushButton, PrimaryPushButton,
                            TextBrowser, CardWidget, InfoBar, CheckBox)

from devTools.test_gui.components import (ImageCanvas, ParamForm, FilterComboBox, make_left_panel,
                                          make_splitter)
from devTools.test_gui.context import TestContext

# 识别类(XDetectBase/CN/JP)的下划线基础方法(_find/_compare/_select 等)由识别测试页
# 覆盖，此处只枚举公开方法(is*/get*/find* 等)

OBJECTS = [
    ('detect_auto', '识别类 XDetect(按配置地区)'),
    ('detect_base', '识别类 XDetectBase(仅基础模板)'),
    ('detect_cn', '识别类 XDetectCN'),
    ('detect_jp', '识别类 XDetectJP'),
    ('device', '设备 Device(完整)'),
    ('device_i', '设备 I(底层控制)'),
    ('core', 'fgoCore 模块函数'),
    ('battle', 'fgoCore.Battle 战斗控制'),
    ('main', 'fgoCore.Main 主线战斗'),
    ('freequest', 'fgoCore.FreeQuest 清理Free'),
    ('firstpass', 'fgoCore.FirstPass 首通关卡'),
    ('mumu', '管理器 MuMuManager'),
    ('ld', '管理器 LDManager'),
    ('sim', '管理器 SimulatorManager'),
]

DETECT_CLS = {'detect_base': 'XDetectBase', 'detect_cn': 'XDetectCN', 'detect_jp': 'XDetectJP'}
DETECT_KEYS = set(DETECT_CLS)
# fgoCore 战斗类(实例化使用，__call__ 入口会实际执行任务，慎跑)
CORE_CLASSES = {'battle': 'Battle', 'main': 'Main', 'freequest': 'FreeQuest', 'firstpass': 'FirstPass'}
# fgoCore 模块级函数(选"fgoCore 模块函数"对象时枚举这些；含 core+runtime 两模块)
CORE_FUNCTIONS = ['get_current_task', 'get_plan_type', 'init', 'restart_fgo',
                  'daily_gacha', 'planting_apples', 'open_fgo', 'skip_plot', 'daily',
                  'back_to_home', 'navigate_ordeal_call', 'navigate_grand_duel',
                  'update_battle_result']




def _core_ns():
    """fgoCore 组合命名空间：战斗流程在 battle/core.py，任务生命周期在 battle/runtime.py。

    供 CORE_FUNCTIONS 枚举的模块级函数与 CORE_CLASSES 的战斗类经同一入口 getattr。
    """
    import types
    import importlib
    core = importlib.import_module('scripts.battle.core')
    runtime = importlib.import_module('scripts.battle.runtime')
    ns = types.SimpleNamespace()
    for mod in (core, runtime):
        for k in dir(mod):
            if not k.startswith("_"):
                setattr(ns, k, getattr(mod, k))
    return ns
def list_methods(cls):
    """枚举类上可测试的公开方法(跳过协程与下划线方法)"""
    out = []
    for name, fn in inspect.getmembers(cls, inspect.isfunction):
        if name.startswith('_'):
            continue
        out.append(name)
    return sorted(out)


class CustomPage(QWidget):
    _run_done = Signal(int, str, list, object, bool)   # seq, 结果文本, 叠加, 帧, 是否RGB
    _frame_captured = Signal(object)   # 截一帧后回显到画布

    RUN_TIMEOUT_MS = 30000   # 超时看门狗：超时后恢复按钮，后台线程继续执行

    def __init__(self, ctx: TestContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName('customPage')
        self._running = False
        self._run_seq = 0        # 运行序号：丢弃超时恢复后的迟到结果

        self._init_left()
        self._init_right()
        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        splitter = make_splitter()
        splitter.addWidget(self._left_scroll)
        splitter.addWidget(self._right_frame)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([560, 800])
        root.addWidget(splitter)

        self._run_done.connect(self._on_run_done)
        self._frame_captured.connect(lambda f: self.canvas.set_frame(f, self.ctx.source_is_rgb()))
        ctx.rect_selected.connect(self._on_canvas_rect)

    # ------------------------------------------------------------------
    def _init_left(self):
        left = QWidget()
        lay = QVBoxLayout(left)
        lay.setContentsMargins(0, 8, 10, 16)
        lay.setSpacing(12)

        # --- 目标对象 ---
        obj_card = CardWidget(left)
        o = QGridLayout(obj_card)
        o.setContentsMargins(14, 10, 14, 10)
        o.setHorizontalSpacing(8)
        o.setVerticalSpacing(6)
        o.addWidget(StrongBodyLabel('目标对象'), 0, 0, 1, 2)
        self.obj_combo = FilterComboBox(obj_card)
        self.obj_combo.set_items([label for _, label in OBJECTS],
                                 {label: key for key, label in OBJECTS})
        self.obj_combo.setText(OBJECTS[0][1])
        self.obj_combo.currentTextChanged.connect(lambda _: self._refresh_methods())
        o.addWidget(self.obj_combo, 1, 0)
        self.btn_frame = PushButton('截一帧', obj_card)
        self.btn_frame.setToolTip('按当前画面源重新截取一帧(重建识别实例时使用)')
        self.btn_frame.clicked.connect(self._on_frame_clicked)
        o.addWidget(self.btn_frame, 1, 1)
        self.target_label = BodyLabel('目标: -', obj_card)
        o.addWidget(self.target_label, 2, 0, 1, 2)
        lay.addWidget(obj_card)

        # --- 方法调用 ---
        call_card = CardWidget(left)
        c = QVBoxLayout(call_card)
        c.setContentsMargins(14, 10, 14, 10)
        c.setSpacing(6)
        c.addWidget(StrongBodyLabel('方法调用'))
        mrow = QHBoxLayout()
        mrow.addWidget(BodyLabel('方法'))
        self.method_combo = FilterComboBox(call_card)
        self.method_combo.currentTextChanged.connect(lambda _: self._refresh_form())
        mrow.addWidget(self.method_combo, 1)
        c.addLayout(mrow)
        self.param_form = ParamForm(skip_names=('self', 'img', 'imgs'),
                                    with_template=True, parent=call_card)
        c.addWidget(self.param_form)
        self.batch_box = CheckBox('批量执行全部 is* 方法(仅识别类)', call_card)
        self.batch_get_box = CheckBox('批量时包含 get* 方法', call_card)
        c.addWidget(self.batch_box)
        c.addWidget(self.batch_get_box)
        self.btn_run = PrimaryPushButton('运行', call_card)
        self.btn_run.clicked.connect(self._run)
        c.addWidget(self.btn_run)
        self.btn_stop = PushButton('停止', call_card)
        self.btn_stop.setToolTip('调用 schedule.stop() 中断卡在等待循环里的调用(如等待模拟器启动)')
        self.btn_stop.clicked.connect(self._stop)
        c.addWidget(self.btn_stop)
        self.result_browser = TextBrowser(call_card)
        self.result_browser.setMinimumHeight(220)
        c.addWidget(self.result_browser)
        lay.addWidget(call_card)
        lay.addStretch(1)

        self._left_scroll = make_left_panel(left, 480)
        # 初始信号连接晚于赋值；识别类默认按配置地区选择 CN/JP(国服模板在 CN 组)
        default_label = next(label for key, label in OBJECTS
                             if key == self._detect_default_key())
        self.obj_combo.setText(default_label)
        self._refresh_methods()

    def _init_right(self):
        self._right_frame = QWidget()
        right = QVBoxLayout(self._right_frame)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(6)
        self.canvas = ImageCanvas(self._right_frame)
        self.canvas.rect_selected.connect(self._on_canvas_rect)
        right.addWidget(self.canvas, 1)
        hint = BodyLabel('滚轮缩放 右键拖拽平移 双击复位 | Ctrl+单击打印坐标 Ctrl+拖拽框选范围')
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        right.addWidget(hint)

    # ------------------------------------------------------------------
    def _detect_cls(self, key):
        import sys
        fd = sys.modules.get('scripts.detect.detector')
        if fd is None:
            import scripts.detect.detector as fd   # 首次使用时导入(热刷新后 sys.modules 里也是新的)
        return getattr(fd, DETECT_CLS[key])

    def _detect_default_key(self):
        """按配置地区返回默认识别类：CN->XDetectCN, JP->XDetectJP"""
        from common.config import cfg
        return 'detect_cn' if cfg.region.value == 'CN' else 'detect_jp'

    def _on_canvas_rect(self, rect):
        self.canvas_rect_feedback(rect)
        # 同步到参数表单里的 rect 编辑器
        for name, (kind, w) in getattr(self.param_form, '_rows', {}).items():
            if kind == 'rect':
                w.set_rect_rel(rect)

    def canvas_rect_feedback(self, rect):
        x1, y1, x2, y2 = [v * d for v, d in zip(rect, (1280, 720, 1280, 720))]
        self.canvas.set_shapes([{'x1': x1, 'y1': y1, 'x2': x2, 'y2': y2, 'color': '#3498db'}])

    def _current_key(self):
        return self.obj_combo.current_payload() or self._detect_default_key()

    def _list_cls(self):
        """方法枚举所用的类(不做任何实例化)"""
        key = self._current_key()
        if key == 'detect_auto':
            key = self._detect_default_key()
        if key in DETECT_KEYS:
            try:
                return self._detect_cls(key)
            except Exception:
                return None
        try:
            if key == 'device':
                return type(self.ctx.device) if self.ctx.device else None
            if key == 'device_i':
                return type(self.ctx.device.I) if self.ctx.device else None
            if key == 'core':
                core = _core_ns()
                return core
            if key in CORE_CLASSES:
                core = _core_ns()
                return getattr(core, CORE_CLASSES[key])
            if key == 'mumu':
                from scripts.emulator_manager import MuMuManager
                return MuMuManager
            if key == 'ld':
                from scripts.emulator_manager import LDManager
                return LDManager
            if key == 'sim':
                from scripts.emulator_manager import SimulatorManager
                return SimulatorManager
        except Exception:
            return None
        return None

    def _build_instance(self, key):
        """构建被调用对象实例"""
        if key == 'detect_auto':
            key = self._detect_default_key()
        if key in DETECT_KEYS:
            return self.ctx.make_detect(DETECT_CLS[key])
        if key == 'core':
            core = _core_ns()
            return core    # 模块对象：getattr(core, name) 即模块级函数
        if key in CORE_CLASSES:
            if not self.ctx.device:
                raise RuntimeError('fgoCore 战斗类需要先连接设备(构造会经 device.ce 惰性附加 '
                                   'CheatEngine——多模拟器进程时会请求选择进程)')
            core = _core_ns()
            cls = getattr(core, CORE_CLASSES[key])
            return cls()   # Battle 等构造仅取 ce 引用（惰性附加），不会执行任务
        if key == 'device':
            if not self.ctx.device:
                raise RuntimeError('未连接设备')
            return self.ctx.device
        if key == 'device_i':
            if not self.ctx.device:
                raise RuntimeError('未连接设备')
            return self.ctx.device.I
        if key == 'mumu':
            from scripts.emulator_manager import MuMuManager
            return MuMuManager()
        if key == 'ld':
            from scripts.emulator_manager import LDManager
            return LDManager()
        if key == 'sim':
            from scripts.emulator_manager import SimulatorManager
            return SimulatorManager()
        raise RuntimeError(f'未知对象: {key}')

    def _refresh_methods(self):
        key = self._current_key()
        if key == 'core':
            # 模块对象：按白名单枚举模块级函数
            self.method_combo.set_items(CORE_FUNCTIONS)
            if CORE_FUNCTIONS:
                self.method_combo.setText(CORE_FUNCTIONS[0])
            self.target_label.setText(f'目标: fgoCore 模块 ({len(CORE_FUNCTIONS)} 个函数)')
            self.param_form.set_func(None)
            return
        cls = self._list_cls()
        if cls is None:
            self.method_combo.set_items([])
            why = '需要连接设备' if key in ('device', 'device_i') else '目标不可用'
            self.target_label.setText(f'目标: 不可用({why})')
            return
        methods = list_methods(cls)
        self.method_combo.set_items(methods)
        if methods:
            self.method_combo.setText(methods[0])
        self.target_label.setText(f'目标: {cls.__name__} ({len(methods)} 个方法)')

    def _refresh_form(self):
        if self._current_key() == 'core':
            # fgoCore 模块函数：直接取模块级函数的签名
            core = _core_ns()
            func = getattr(core, self.method_combo.currentText(), None)
            self.param_form.set_func(func if callable(func) else None)
            return
        cls = self._list_cls()
        if cls is None:
            self.param_form.set_func(None)
            return
        name = self.method_combo.currentText()
        func = getattr(cls, name, None)
        # DetectBase 把 _compare/_find 等覆写成 *args/**kwargs(加熔断)，
        # 具名签名在基类上——表单沿 MRO 找回原始签名，运行时仍走子类方法
        try:
            if func is not None and not self._has_named_params(func):
                for base in cls.__mro__:
                    if name in base.__dict__:
                        f2 = base.__dict__[name]
                        if self._has_named_params(f2):
                            func = f2
                            break
        except (TypeError, ValueError):
            pass
        self.param_form.set_func(func)

    @staticmethod
    def _has_named_params(func):
        """跳过 self 后是否还有具名参数(排除 *args/**kwargs 风格的覆写)"""
        try:
            params = list(inspect.signature(func).parameters.values())[1:]
        except (TypeError, ValueError):
            return False
        return any(p.kind not in (inspect.Parameter.VAR_POSITIONAL,
                                  inspect.Parameter.VAR_KEYWORD) for p in params)

    def _on_frame_clicked(self):
        """按当前画面源重新截取一帧(刷新冻结帧)并回显到画布"""
        def f():
            try:
                frame = self.ctx.run_frame()
                self.ctx.log('已截取新帧')
                self._frame_captured.emit(frame)
            except Exception as e:
                self.ctx.alert('warning', '截帧失败', str(e))
        threading.Thread(target=f, daemon=True, name='TestGUIFrame').start()

    # ---------------- 运行 ----------------
    def _run(self):
        if self._running:
            InfoBar.warning('正在运行', '方法仍在后台执行(卡住时可点连接页"断开"中断)',
                            duration=2500, parent=self)
            return
        name = self.method_combo.currentText()
        if not name:
            InfoBar.warning('未选择方法', '请先选择要调用的方法', duration=1500, parent=self)
            return
        self._run_seq += 1
        seq = self._run_seq
        self._running = True
        self.btn_run.setEnabled(False)
        self.btn_run.setText('运行中...')
        key = self._current_key()
        batch = self.batch_box.isChecked()
        batch_get = self.batch_get_box.isChecked()
        threading.Thread(target=self._worker, args=(seq, key, name, batch, batch_get),
                         daemon=True, name='TestGUICustomRun').start()
        # 超时看门狗：设备调用卡死时恢复按钮，后台线程继续执行
        QTimer.singleShot(self.RUN_TIMEOUT_MS, lambda: self._run_watchdog(seq))

    def _run_watchdog(self, seq):
        if seq != self._run_seq or not self._running:
            return
        self._running = False
        self.btn_run.setEnabled(True)
        self.btn_run.setText('运行')
        InfoBar.warning('执行超时',
                        '方法仍在后台执行(可能卡在设备调用上)。按钮已恢复，完成后结果仍会输出到结果框',
                        duration=6000, parent=self)

    def _stop(self):
        """中断当前执行：schedule.stop() 会让卡在 schedule.sleep/checkStop 检查点
        的调用抛 ScriptStop(结果框可见)；对纯 DLL/子进程阻塞无效果，等看门狗恢复按钮"""
        try:
            from scripts.task.schedule import schedule
            schedule.stop('用户停止(方法测试)')
            self.ctx.log('已请求停止(等待调用进入 schedule 检查点)')
            InfoBar.info('已请求停止', '若方法卡在无法中断的设备调用上，请等待超时恢复',
                         duration=3000, parent=self)
        except Exception as e:
            self.ctx.log(f'停止失败: {e!r}')

    def _worker(self, seq, key, name, batch, batch_get):
        lines = []
        shapes = []
        frame = None
        is_rgb = self.ctx.source_is_rgb()
        try:
            if key == 'detect_auto':
                key = self._detect_default_key()
            target = self._build_instance(key)
            if batch and key in DETECT_KEYS:
                # OCR 数值方法依赖引擎，先确保初始化
                self.ctx.ensure_ocr()
                lines.extend(self._batch(target, batch_get))
                frame = target.im
            else:
                func = getattr(target, name, None)
                if func is None and key in DETECT_KEYS:
                    func = getattr(self._detect_cls(key), name, None)
                if func is None:
                    raise RuntimeError(f'方法不存在: {name}')
                kwargs = self.param_form.get_kwargs()
                # 用到 OCR 的识别方法先确保引擎初始化(getTurn/_ocrText/_findText 等)
                if key in DETECT_KEYS and (name.startswith('_ocr')
                                           or name.startswith('get')
                                           or name.startswith('_findText')):
                    self.ctx.ensure_ocr()
                # 识别方法带模板+范围时，先校验范围不小于模板
                tmpl = kwargs.get('img') or (kwargs.get('imgs') or [None])[0]
                if tmpl is not None and 'rect' in kwargs and hasattr(target, '_rect'):
                    from devTools.test_gui.components import ensure_rect_fits
                    ensure_rect_fits(target, tmpl, kwargs)
                t0 = time.perf_counter()
                result = func(**kwargs)
                dt = (time.perf_counter() - t0) * 1000
                lines.append(f'{name}({", ".join(f"{k}={v!r}"[:80] for k, v in kwargs.items())})')
                lines.append(f'-> {result!r}')
                lines.append(f'耗时 {dt:.1f} ms')
                if tmpl is not None and hasattr(target, 'ratio'):
                    try:
                        from devTools.test_gui.components import build_match_overlays
                        shapes = build_match_overlays(target, name, result, tmpl, kwargs)
                    except Exception:
                        shapes = []
                frame = getattr(target, 'im', None)
        except BaseException as e:   # 兜底：任何异常都保证按钮恢复
            self.ctx.notify_error('方法执行失败', e, tb_limit=4)
            lines.append(f'运行失败: {e!r}')
            lines.append(traceback.format_exc(limit=6))
        finally:
            self._run_done.emit(seq, '\n'.join(lines), shapes, frame, is_rgb)

    def _batch(self, detect, include_get):
        """在当前帧上批量执行 is*(可选 get*)，要求方法无必填参数"""
        lines = [f'—— 批量执行(同一帧 {detect.im.shape[1]}x{detect.im.shape[0]}) ——']
        names = [n for n in list_methods(type(detect))
                 if n.startswith('is') or (include_get and n.startswith('get'))]
        for n in names:
            try:
                sig = inspect.signature(getattr(type(detect), n))
                required = [p for p in sig.parameters.values()
                            if p.name != 'self' and p.default is inspect.Parameter.empty
                            and p.kind not in (inspect.Parameter.VAR_POSITIONAL,
                                               inspect.Parameter.VAR_KEYWORD)]
                if required:
                    continue
            except (TypeError, ValueError):
                continue
            t0 = time.perf_counter()
            try:
                r = getattr(detect, n)()
                dt = (time.perf_counter() - t0) * 1000
                lines.append(f'{n}: {r!r}  ({dt:.1f} ms)')
            except Exception as e:
                lines.append(f'{n}: 错误 {e!r}')
        self.ctx._defuse()
        return lines

    def _on_run_done(self, seq, text, shapes, frame, is_rgb):
        if seq != self._run_seq:
            # 看门狗已恢复按钮，这是迟到的结果：仅展示，不影响按钮状态
            self.result_browser.setPlainText('(迟到的结果)\n' + text)
            return
        self._running = False
        self.btn_run.setEnabled(True)
        self.btn_run.setText('运行')
        self.result_browser.setPlainText(text)
        self.canvas.set_shapes(shapes)
        if frame is not None:
            self.canvas.set_frame(frame, is_rgb)
