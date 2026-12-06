# coding: utf-8
"""页面2：识别测试 —— 模板匹配与 OCR 测试，结果显示与画面框选叠加"""
import threading
import time
import traceback

import cv2
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QVBoxLayout, QGridLayout)
from qfluentwidgets import (BodyLabel, StrongBodyLabel, PushButton, PrimaryPushButton,
                            ComboBox, TextBrowser, CardWidget, InfoBar)

from common.image import cv_imread
from devTools.test_gui.components import (ImageCanvas, RectEditor, TemplateSelector,
                                          ParamForm, FilterComboBox, build_match_overlays,
                                          make_left_panel, ocr_region_color, OcrTextCanvas,
                                          ensure_rect_fits, make_splitter)
from devTools.test_gui.context import TestContext

TEMPLATE_METHODS = ['_loc', '_locs', '_find', '_compare', '_select',
                    '_findAllMatches', '_count']
OCR_METHODS = ['ocrText', 'ocrInt', 'ocrAllInt', 'ocrSingleText', 'ocrArea',
               'ocrCoordinate', 'ocrSingle', 'pandingOcr']


class DetectPage(QWidget):
    _tpl_done = Signal(str, list, object, bool)          # 结果文本, 叠加图形, 使用帧, 是否RGB
    _ocr_done = Signal(str, list, object, bool, list)    # 结果文本, 叠加图形, 帧, 是否RGB, 识别区域
    _ocr_state = Signal()                                # 引擎状态刷新(GUI 线程)

    def __init__(self, ctx: TestContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName('detectPage')
        self._tpl_running = False
        self._ocr_running = False
        self._ocr_initting = False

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

        self._tpl_done.connect(self._on_tpl_done)
        self._ocr_done.connect(self._on_ocr_done)
        self._ocr_state.connect(self._update_ocr_status)
        ctx.rect_selected.connect(self._sync_rect)
        ctx.frame_source_changed.connect(self._sync_source_combo)
        self._sync_source_combo(ctx.frame_source)
        self._update_ocr_status()

    def _sync_rect(self, rect):
        """连接页框选的区域同步到模板匹配与 OCR 的范围输入"""
        for name, (kind, w) in self.tpl_form._rows.items():
            if kind == 'rect':
                w.set_rect_rel(rect)
        self.ocr_rect.set_rect_rel(rect)

    # ------------------------------------------------------------------
    def _init_left(self):
        left = QWidget()
        lay = QVBoxLayout(left)
        lay.setContentsMargins(0, 8, 10, 16)
        lay.setSpacing(12)

        # --- 帧源 ---
        src_card = CardWidget(left)
        s = QGridLayout(src_card)
        s.setContentsMargins(14, 10, 14, 10)
        s.setHorizontalSpacing(8)
        s.setVerticalSpacing(6)
        s.addWidget(StrongBodyLabel('画面源'), 0, 0, 1, 2)
        self.source_combo = ComboBox(src_card)
        self.source_combo.addItems(['实时(每次运行截图)', '冻结帧'])
        self.source_combo.setCurrentIndex(0)
        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        s.addWidget(self.source_combo, 1, 0)
        self.btn_grab = PushButton('截取一帧', src_card)
        self.btn_grab.clicked.connect(self._grab_frame)
        s.addWidget(self.btn_grab, 1, 1)
        self.btn_load = PushButton('加载图片...', src_card)
        self.btn_load.clicked.connect(self._load_image)
        s.addWidget(self.btn_load, 2, 0)
        self.size_label = BodyLabel('画面: 无', src_card)
        s.addWidget(self.size_label, 2, 1)
        lay.addWidget(src_card)

        # --- 模板匹配 ---
        tpl_card = CardWidget(left)
        t = QVBoxLayout(tpl_card)
        t.setContentsMargins(14, 10, 14, 10)
        t.setSpacing(6)
        t.addWidget(StrongBodyLabel('模板匹配'))
        self.template_selector = TemplateSelector(tpl_card)
        t.addWidget(self.template_selector)
        mrow = QHBoxLayout()
        mrow.addWidget(BodyLabel('方法'))
        self.method_combo = FilterComboBox(tpl_card)
        self.method_combo.set_items(TEMPLATE_METHODS)
        self.method_combo.setText('_find')
        self.method_combo.currentTextChanged.connect(lambda _: self._refresh_tpl_form())
        mrow.addWidget(self.method_combo, 1)
        t.addLayout(mrow)
        self.tpl_form = ParamForm(skip_names=('img', 'imgs'), with_template=False, parent=tpl_card)
        self._refresh_tpl_form()
        t.addWidget(self.tpl_form)
        self.btn_run_tpl = PrimaryPushButton('运行模板匹配', tpl_card)
        self.btn_run_tpl.clicked.connect(self._run_template)
        t.addWidget(self.btn_run_tpl)
        self.tpl_result = TextBrowser(tpl_card)
        self.tpl_result.setFixedHeight(150)
        t.addWidget(self.tpl_result)
        lay.addWidget(tpl_card)

        # --- OCR ---
        ocr_card = CardWidget(left)
        o = QVBoxLayout(ocr_card)
        o.setContentsMargins(14, 10, 14, 10)
        o.setSpacing(6)
        o.addWidget(StrongBodyLabel('OCR 识别'))
        orow = QHBoxLayout()
        orow.addWidget(BodyLabel('范围'))
        self.ocr_rect = RectEditor(ocr_card)
        orow.addWidget(self.ocr_rect, 1)
        o.addLayout(orow)
        orow2 = QHBoxLayout()
        orow2.addWidget(BodyLabel('方法'))
        self.ocr_combo = FilterComboBox(ocr_card)
        self.ocr_combo.set_items(OCR_METHODS)
        self.ocr_combo.setText('ocrText')
        self.ocr_combo.currentTextChanged.connect(lambda _: self._refresh_ocr_form())
        orow2.addWidget(self.ocr_combo, 1)
        o.addLayout(orow2)
        self.ocr_form = ParamForm(skip_names=('img',), with_template=False, parent=ocr_card)
        self._refresh_ocr_form()
        o.addWidget(self.ocr_form)
        orow3 = QHBoxLayout()
        self.btn_ocr_init = PushButton('初始化引擎', ocr_card)
        self.btn_ocr_init.setToolTip('加载 OCR 模型(首次较慢)；切换推理引擎后会自动重载')
        self.btn_ocr_init.clicked.connect(self._init_ocr)
        orow3.addWidget(self.btn_ocr_init)
        self.ocr_status = BodyLabel('引擎: 未初始化', ocr_card)
        orow3.addWidget(self.ocr_status, 1)
        o.addLayout(orow3)
        self.btn_run_ocr = PrimaryPushButton('运行 OCR', ocr_card)
        self.btn_run_ocr.clicked.connect(self._run_ocr)
        o.addWidget(self.btn_run_ocr)
        self.ocr_result = TextBrowser(ocr_card)
        self.ocr_result.setFixedHeight(150)
        o.addWidget(self.ocr_result)
        lay.addWidget(ocr_card)
        lay.addStretch(1)

        self._left_scroll = make_left_panel(left, 480)

    def _init_right(self):
        self._right_frame = QWidget()
        right = QVBoxLayout(self._right_frame)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(6)
        # 主画面/识别结果文字图 纵向分割(可拖动)
        vsplitter = make_splitter(Qt.Orientation.Vertical)
        self.canvas = ImageCanvas(self._right_frame)
        self.canvas.rect_selected.connect(self._on_canvas_rect)
        vsplitter.addWidget(self.canvas)
        # 识别结果文字图：与主画面涂色区域一一对应(位置相同、无原图)
        self.result_canvas = OcrTextCanvas(self._right_frame)
        self.result_canvas.setMinimumHeight(120)
        vsplitter.addWidget(self.result_canvas)
        vsplitter.setStretchFactor(0, 1)
        vsplitter.setStretchFactor(1, 1)
        vsplitter.setSizes([520, 300])
        right.addWidget(vsplitter, 1)
        hint = BodyLabel('Ctrl+单击=打印坐标 Ctrl+拖拽=框选范围 | 滚轮缩放 右键拖拽平移 双击复位')
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        right.addWidget(hint)

    # ------------------------------------------------------------------
    def _on_source_changed(self, idx):
        self.ctx.set_frame_source('live' if idx == 0 else 'frozen')

    def _sync_source_combo(self, source):
        """外部切换截图源(如开启实时画面)时同步下拉，避免界面与实际不一致"""
        idx = 0 if source == 'live' else 1
        if self.source_combo.currentIndex() != idx:
            self.source_combo.blockSignals(True)
            self.source_combo.setCurrentIndex(idx)
            self.source_combo.blockSignals(False)

    def _grab_frame(self):
        def f():
            try:
                frame = self.ctx.device.I.screenshot() if self.ctx.device else None
                if frame is None:
                    self.ctx.alert('warning', '截取失败', '未连接设备，无法截取一帧')
                    return
                self.ctx.frozen_frame = frame
                self.ctx.frozen_is_rgb = self.ctx.is_rgb()
                self.ctx.set_frame_source('frozen')
                self.ctx.log(f'已截取一帧 {frame.shape[1]}x{frame.shape[0]}')
                self._show_frame(frame, self.ctx.frozen_is_rgb)
            except Exception as e:
                self.ctx.alert('error', '截取失败', repr(e))
        threading.Thread(target=f, daemon=True, name='TestGUIGrab').start()

    def _load_image(self):
        from PySide6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getOpenFileName(self, '加载画面图片', '',
                                              '图片 (*.png *.jpg *.jpeg *.bmp)')
        if not path:
            return
        try:
            img = cv_imread(path)
            if img is None:
                raise ValueError(f'图片读取失败: {path}')
            if img.ndim == 2:   # 灰度图 -> 3 通道 BGR
                img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
            elif img.ndim == 3 and img.shape[2] == 4:
                img = img[..., :3]
            self.ctx.frozen_frame = img
            self.ctx.frozen_is_rgb = False   # 本地图片为 BGR
            self.ctx.set_frame_source('frozen')
            self._show_frame(img, False)
            self.ctx.log(f'已加载图片 {path}')
        except Exception as e:
            InfoBar.error('加载失败', str(e), duration=3000, parent=self)

    def _show_frame(self, frame, is_rgb):
        self.canvas.set_frame(frame, is_rgb)
        h, w = frame.shape[:2]
        self.size_label.setText(f'画面: {w}x{h}')

    def _on_canvas_rect(self, rect):
        x1, y1, x2, y2 = [v * d for v, d in zip(rect, (1280, 720, 1280, 720))]
        self.canvas.set_shapes([{'x1': x1, 'y1': y1, 'x2': x2, 'y2': y2, 'color': '#3498db'}])

    # ------------------------------------------------------------------
    def _refresh_tpl_form(self):
        name = self.method_combo.currentText()
        try:
            fd = __import__('scripts.detect.detector', fromlist=['XDetectBase'])
            func = getattr(fd.XDetectBase, name, None)
        except Exception:
            func = None
        self.tpl_form.set_func(func)

    def _refresh_ocr_form(self):
        name = self.ocr_combo.currentText()
        try:
            from scripts.detect.ocr import Ocr
            func = getattr(Ocr, name, None)
        except Exception:
            func = None
        self.ocr_form.set_func(func)

    # ---------------- 模板匹配 ----------------
    def _run_template(self):
        if self._tpl_running:
            InfoBar.warning('正在运行', '请等待当前模板匹配结束', duration=1500, parent=self)
            return
        method = self.method_combo.currentText()
        try:
            # _select 接收模板列表(支持多选)，其余方法用单个模板
            tmpl = self.template_selector.get_values() if method == '_select' \
                else self.template_selector.get_value()
        except ValueError as e:
            InfoBar.warning('模板无效', str(e), duration=3000, parent=self)
            return
        kwargs = self.tpl_form.get_kwargs()
        cls_name = self._detect_cls_name()
        self._tpl_running = True
        self.btn_run_tpl.setEnabled(False)
        threading.Thread(target=self._tpl_worker, args=(method, tmpl, kwargs, cls_name),
                         daemon=True, name='TestGUITpl').start()

    def _detect_cls_name(self):
        """按当前配置区域自动选择 CN/JP 实现，isXxx/getXxx 方法与实际脚本一致"""
        from common.config import cfg
        return 'XDetectCN' if cfg.region.value == 'CN' else 'XDetectJP'

    def _tpl_worker(self, method, tmpl, kwargs, cls_name):
        try:
            detect = self.ctx.make_detect(cls_name)
            ensure_rect_fits(detect, tmpl, kwargs)   # 搜索范围小于模板时给出可读错误
            func = getattr(detect, method)
            t0 = time.perf_counter()
            result = func(tmpl, **kwargs)
            dt = (time.perf_counter() - t0) * 1000
            shapes = build_match_overlays(detect, method, result, tmpl, kwargs)
            text = (f'{method}({", ".join(f"{k}={v!r}" for k, v in kwargs.items())})\n'
                    f'-> {result!r}\n耗时 {dt:.1f} ms')
            if method == '_loc' and isinstance(result, tuple) and result[0] is not None:
                text += f'\n解读: 差值 {result[0]:.4f} → 置信度 {1 - result[0]:.4f}'
            elif method == '_compare':
                text += f'\n解读: {"匹配" if result else "不匹配"}'
            elif method == '_count':
                text += f'\n解读: 连通域计数 {result}'
            self._tpl_done.emit(text, shapes, detect.im, self.ctx.source_is_rgb())
        except Exception as e:
            self.ctx.alert('error', '模板匹配运行失败', repr(e))
            self._tpl_done.emit(f'运行失败: {e!r}\n{traceback.format_exc(limit=6)}', [], None, False)

    def _on_tpl_done(self, text, shapes, frame, is_rgb):
        self._tpl_running = False
        self.btn_run_tpl.setEnabled(True)
        self.tpl_result.setPlainText(text)
        self.canvas.set_shapes(shapes)
        if frame is not None:
            self._show_frame(frame, is_rgb)

    # ---------------- OCR ----------------
    def _update_ocr_status(self):
        try:
            from scripts.detect.ocr import ocr
            ready = getattr(ocr, '_engine', None) is not None
        except Exception:
            ready = False
        self.ocr_status.setText(f'引擎: {"已就绪" if ready else "未初始化"}')
        self.btn_ocr_init.setEnabled(ready is False and not self._ocr_initting)

    def _init_ocr(self):
        """手动初始化 OCR 引擎(后台线程加载模型)"""
        if self._ocr_initting:
            return
        self._ocr_initting = True
        self.ocr_status.setText('引擎: 初始化中...(首次加载模型较慢)')
        self.btn_ocr_init.setEnabled(False)
        def f():
            try:
                from scripts.detect.ocr import ocr
                from common.config import cfgGUI
                ocr.init(cfgGUI.inferenceEngine.value)
                self.ctx.alert('success', 'OCR 引擎已就绪', cfgGUI.inferenceEngine.value)
            except Exception as e:
                self.ctx.notify_error('OCR 引擎初始化失败', e, tb_limit=4)
            finally:
                self._ocr_initting = False
                self._ocr_state.emit()
        threading.Thread(target=f, daemon=True, name='TestGUIOcrInit').start()

    def _run_ocr(self):
        if self._ocr_running:
            InfoBar.warning('正在运行', '请等待当前 OCR 结束', duration=1500, parent=self)
            return
        method = self.ocr_combo.currentText()
        kwargs = self.ocr_form.get_kwargs()
        cls_name = self._detect_cls_name()
        self._ocr_running = True
        self.btn_run_ocr.setEnabled(False)
        threading.Thread(target=self._ocr_worker, args=(method, kwargs, cls_name),
                         daemon=True, name='TestGUIOcr').start()

    def _ocr_worker(self, method, kwargs, cls_name):
        try:
            from scripts.detect.ocr import ocr
            self.ctx.ensure_ocr()   # 引擎未初始化时自动加载(失败会抛出并提醒)
            detect = self.ctx.make_detect(cls_name)
            rect = kwargs.pop('rect', None)
            if rect is None:
                rect = self.ocr_rect.rect_rel()
            crop = detect._crop(rect, refresh=False)
            t0 = time.perf_counter()
            result = getattr(ocr, method)(crop, **kwargs)
            dt = (time.perf_counter() - t0) * 1000

            # 原始检测框用于叠加显示
            shapes = []
            r = detect._rect(rect)
            x1, y1, x2, y2 = tuple(r)
            padding = int(kwargs.get('padding', 0) or 0)
            shapes.append({'x1': x1, 'y1': y1, 'x2': x2, 'y2': y2, 'color': '#2ecc71'})
            raw = None
            regions = []
            if method not in ('ocrSingle',):
                try:
                    raw = ocr.pandingOcr(crop, padding)
                except Exception:
                    raw = None
            boxes = getattr(raw, 'boxes', None) if raw is not None else None
            if boxes is not None and len(boxes) > 0:
                for i, (txt, score, box) in enumerate(zip(raw.txts, raw.scores, boxes)):
                    color = ocr_region_color(i)
                    # 区域涂到主画面(1280 坐标系)，文本/置信度只画在结果画布
                    pts = [[float(x1 + p[0] - padding), float(y1 + p[1] - padding)] for p in box]
                    regions.append({'points': pts, 'color': color,
                                    'text': str(txt), 'score': float(score)})
            text = (f'ocr.{method}({", ".join(f"{k}={v!r}" for k, v in kwargs.items())})\n'
                    f'-> {result!r}\n耗时 {dt:.1f} ms')
            txts = getattr(raw, 'txts', None) if raw is not None else None
            if txts:
                text += '\n原始: ' + ' | '.join(
                    f'{t}({s:.2f})' for t, s in zip(txts, raw.scores))
            self._ocr_done.emit(text, shapes, detect.im, self.ctx.source_is_rgb(), regions)
        except Exception as e:
            self.ctx.alert('error', 'OCR 运行失败', repr(e))
            self._ocr_done.emit(f'运行失败: {e!r}\n{traceback.format_exc(limit=6)}',
                                [], None, False, [])

    def _on_ocr_done(self, text, shapes, frame, is_rgb, regions):
        self._ocr_running = False
        self.btn_run_ocr.setEnabled(True)
        self.ocr_result.setPlainText(text)
        # 主画面只涂色；文字单独拼在下方结果图(位置一一对应)
        self.canvas.set_shapes(shapes + [{'points': r['points'], 'color': r['color']}
                                         for r in regions])
        self.result_canvas.set_regions(regions)
        if frame is not None:
            self._show_frame(frame, is_rgb)
        self._update_ocr_status()
