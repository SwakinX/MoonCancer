# coding: utf-8
"""测试 GUI 通用组件：可过滤下拉框、画面画布、识别范围编辑器、模板选择器、参数表单"""
import ast
import inspect
import os

import cv2
import numpy as np
from PySide6.QtCore import Qt, Signal, QRect, QPoint, QPointF, QStringListModel, QCoreApplication
from PySide6.QtGui import (QPainter, QColor, QImage, QPixmap, QPen, QFont,
                           QPolygonF, QFontMetrics)
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QVBoxLayout, QGridLayout,
                               QFileDialog, QSizePolicy, QScrollArea, QFrame, QLabel,
                               QSplitter, QCompleter)
from qfluentwidgets import (EditableComboBox, BodyLabel, PushButton, ComboBox,
                            SpinBox, DoubleSpinBox, CheckBox, LineEdit, SmoothScrollArea, MenuAnimationType)

from common.image import cv_imread

_tr = QCoreApplication.translate


def make_splitter(orientation=Qt.Orientation.Horizontal):
    """统一风格的分割器：半透明灰条手柄，悬停/按下加深，子面板不可折叠到消失"""
    sp = QSplitter(orientation)
    sp.setHandleWidth(6)
    sp.setChildrenCollapsible(False)
    sp.setStyleSheet(
        'QSplitter::handle{background:rgba(128,128,128,50);}'
        'QSplitter::handle:hover{background:rgba(128,128,128,95);}'
        'QSplitter::handle:pressed{background:rgba(90,90,90,130);}')
    return sp


def make_left_panel(widget: QWidget, min_width: int = 420) -> QScrollArea:
    """左侧控制面板统一包装：Fluent 默认平滑滚动、透明背景融入底色、
    最小宽度(配合 QSplitter 可拖动调整宽度)"""
    widget.setObjectName(widget.metaObject().className() + 'Left')
    widget.setStyleSheet(f'QWidget#{widget.objectName()}{{background:transparent;}}')
    scroll = SmoothScrollArea()
    scroll.setWidget(widget)
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setMinimumWidth(min_width)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setStyleSheet(
        'QScrollArea,QScrollArea>QWidget>QWidget,QScrollArea>QWidget>QWidget>QWidget'
        '{background:transparent;border:none;}')
    return scroll


# ==================================================================
# 可输入过滤下拉框
# ==================================================================
class FilterComboBox(EditableComboBox):
    """可输入下拉框：输入时按子串自动过滤，前缀匹配优先置顶"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._all_items = []
        self._payloads = {}
        self._model = QStringListModel(self)
        completer = QCompleter(self._model, self)
        completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setMaxVisibleItems(14)
        self.setCompleter(completer)
        self.textEdited.connect(self._update_completer_items)
        self.setPlaceholderText(_tr('FilterComboBox', '输入以筛选...'))

    def set_items(self, items, payloads=None):
        """items: 文本列表; payloads: {文本: 任意负载} 可选"""
        self._all_items = [str(i) for i in items]
        self._payloads = dict(payloads or {})
        self.clear()
        self.addItems(self._all_items)
        self._update_completer_items(self.text())

    def _update_completer_items(self, text):
        self._model.setStringList(self._rank(text))

    def _rank(self, text):
        if not text:
            return list(self._all_items)
        t = text.lower()
        starts, contains = [], []
        for it in self._all_items:
            low = it.lower()
            if low.startswith(t):
                starts.append(it)
            elif t in low:
                contains.append(it)
        return starts + contains

    def current_payload(self):
        return self._payloads.get(self.currentText())


# ==================================================================
# 画面画布
# ==================================================================
class ImageCanvas(QWidget):
    """画面显示与交互：十字定位、坐标换算(1280x720 基准/相对/原始像素)、
    单击打印坐标、拖拽框选(相对坐标)、预设标记与识别结果叠加"""

    BASE_W, BASE_H = 1280, 720
    coord_changed = Signal(dict)      # {px:(x,y) 1280基准, rel:(fx,fy), raw:(x,y) 原始分辨率}
    clicked = Signal(dict)
    rect_selected = Signal(tuple)     # 相对坐标 (x1, y1, x2, y2) 0~1

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(420, 320)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self._qimg = None
        self._frame = None
        self._raw_w, self._raw_h = self.BASE_W, self.BASE_H
        self._mouse_pos = None
        self._press_pos = None
        self._dragging = False
        self._pan_press = None          # 右键拖拽平移
        self._zoom = 1.0                # 滚轮缩放
        self._pan = QPoint(0, 0)
        self._markers = []      # (label, rx, ry) 相对坐标
        self._shapes = []       # 叠加图形 dict(x1,y1,x2,y2,color,label) 或 dict(points,color,text,score)
        self.show_markers = False
        self.overlay_text = ''  # 左上角信息(如实测帧率)

    # ---------- 数据 ----------
    def set_frame(self, frame, is_rgb=False):
        """frame: np.ndarray 原始分辨率; is_rgb: 是否已是 RGB(MuMu)"""
        if frame is None or not isinstance(frame, np.ndarray):
            return
        rgb = frame if is_rgb else cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        rgb = np.ascontiguousarray(rgb)
        if rgb.ndim == 2:
            rgb = cv2.cvtColor(rgb, cv2.COLOR_GRAY2RGB)
        h, w = rgb.shape[:2]
        self._raw_w, self._raw_h = w, h
        self._qimg = QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888)
        self._frame = rgb
        self.update()

    def set_markers(self, markers):
        self._markers = list(markers)
        self.update()

    def set_shapes(self, shapes):
        self._shapes = list(shapes)
        self.update()

    def set_show_markers(self, on):
        self.show_markers = bool(on)
        self.update()

    # ---------- 坐标换算(画面 16:9 等比缩放居中 + 滚轮缩放/右键平移) ----------
    def _display_rect(self):
        """画面在控件内的显示区域：等比缩放 * 缩放倍率、居中、加平移"""
        w, h = max(1, self.width()), max(1, self.height())
        fit = min(w / self.BASE_W, h / self.BASE_H)
        es = fit * self._zoom
        ox = (w - self.BASE_W * es) / 2 + self._pan.x()
        oy = (h - self.BASE_H * es) / 2 + self._pan.y()
        return ox, oy, es

    def _to_base(self, pos):
        """控件坐标 -> 1280x720 基准坐标；在画面区域外时返回 None"""
        ox, oy, es = self._display_rect()
        x, y = pos.x() - ox, pos.y() - oy
        if x < 0 or y < 0 or x > self.BASE_W * es or y > self.BASE_H * es:
            return None
        return (x / es, y / es)

    def _info(self, bx, by):
        fx, fy = bx / self.BASE_W, by / self.BASE_H
        rx = bx * self._raw_w / self.BASE_W
        ry = by * self._raw_h / self.BASE_H
        return {'px': (int(bx), int(by)), 'rel': (fx, fy), 'raw': (int(rx), int(ry))}

    # ---------- 事件(无画面时不响应坐标交互；坐标拾取需按住 Ctrl) ----------
    def _ctrl(self, e):
        return bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)

    def wheelEvent(self, e):
        """滚轮缩放(以光标为中心)"""
        if self._frame is None:
            return
        delta = e.angleDelta().y()
        if delta == 0:
            return
        ox, oy, es = self._display_rect()
        pos = e.position()
        bx = (pos.x() - ox) / es
        by = (pos.y() - oy) / es
        self._zoom = max(0.5, min(10.0, self._zoom * (1.2 if delta > 0 else 1 / 1.2)))
        nox, noy, nes = self._display_rect()
        # 保持光标下的画面点不动
        self._pan += QPoint(int(round(bx * nes + nox - pos.x())),
                            int(round(by * nes + noy - pos.y())))
        self.update()

    def mousePressEvent(self, e):
        if self._frame is None:
            return
        if e.button() == Qt.MouseButton.RightButton:
            self._pan_press = e.position().toPoint()
            return
        # 坐标拾取/框选仅在按住 Ctrl 时启用
        if e.button() == Qt.MouseButton.LeftButton and self._ctrl(e) \
                and self._to_base(e.position().toPoint()) is not None:
            self._press_pos = e.position().toPoint()
            self._dragging = False

    def mouseMoveEvent(self, e):
        if self._frame is None:
            if self._mouse_pos is not None:
                self._mouse_pos = None
                self.update()
            return
        # 右键拖拽平移
        if self._pan_press is not None and (e.buttons() & Qt.MouseButton.RightButton):
            self._pan += e.position().toPoint() - self._pan_press
            self._pan_press = e.position().toPoint()
            self.update()
            return
        # 十字线/读数需要按住 Ctrl；进行中的框选拖拽除外
        if not (self._ctrl(e) or self._press_pos is not None):
            if self._mouse_pos is not None:
                self._mouse_pos = None
                self.update()
            return
        p = self._to_base(e.position().toPoint())
        if p is None:
            if self._mouse_pos is not None:
                self._mouse_pos = None
                self.update()
            return
        self._mouse_pos = e.position().toPoint()
        if self._press_pos is not None and (e.buttons() & Qt.MouseButton.LeftButton):
            self._dragging = True
        self.coord_changed.emit(self._info(*p))
        self.update()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.RightButton:
            self._pan_press = None
            return
        if self._frame is None or self._press_pos is None:
            self._press_pos = None
            self._dragging = False
            return
        p = self._to_base(e.position().toPoint())
        if p is None:
            self._press_pos = None
            self._dragging = False
            return
        start = self._press_pos
        self._press_pos = None
        bx, by = p
        sx, sy = self._to_base(start)
        if self._dragging and (abs(sx - bx) > 5 or abs(sy - by) > 5):
            rect = (min(sx, bx) / self.BASE_W, min(sy, by) / self.BASE_H,
                    max(sx, bx) / self.BASE_W, max(sy, by) / self.BASE_H)
            self.rect_selected.emit(rect)
        else:
            self.clicked.emit(self._info(bx, by))
        self.update()

    def mouseDoubleClickEvent(self, e):
        """双击复位缩放与平移"""
        self._zoom = 1.0
        self._pan = QPoint(0, 0)
        self.update()

    def leaveEvent(self, e):
        self._mouse_pos = None
        self.update()
        super().leaveEvent(e)

    # ---------- 绘制 ----------
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform |
                        QPainter.RenderHint.Antialiasing |
                        QPainter.RenderHint.TextAntialiasing)
        w = self.width()
        p.fillRect(self.rect(), QColor(24, 24, 24))
        ox, oy, es = self._display_rect()
        dw, dh = self.BASE_W * es, self.BASE_H * es
        if self._qimg is not None:
            p.drawImage(QRect(int(ox), int(oy), int(dw), int(dh)), self._qimg)
            p.setPen(QPen(QColor(90, 90, 90), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRect(int(ox), int(oy), int(dw), int(dh)))
        else:
            p.setPen(QColor(160, 160, 160))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       '无画面\n连接设备后开启实时画面，或截取一帧 / 加载图片')

        sx, sy = es, es

        # 叠加图形：带 points 的多边形 = 半透明涂色(OCR 区域，可带文字/置信度)；否则为矩形线框
        for s in self._shapes:
            color = QColor(s.get('color', '#f1c40f'))
            if 'points' in s:
                poly = QPolygonF([QPointF(ox + px * sx, oy + py * sy) for px, py in s['points']])
                fill = QColor(color)
                fill.setAlpha(60)
                p.setBrush(fill)
                p.setPen(QPen(color, 1))
                p.drawPolygon(poly)
                xs = [pt.x() for pt in poly]
                ys = [pt.y() for pt in poly]
                rx, ry = min(xs), min(ys)
                rw, rh = max(xs) - rx, max(ys) - ry
                text = s.get('text') or ''
                if text and rw > 8 and rh > 8:
                    size = max(6, int(rh * 0.72))
                    fm = QFontMetrics(QFont('Microsoft YaHei', size))
                    while size > 6 and (fm.horizontalAdvance(text) > rw * 0.92 or fm.height() > rh * 0.8):
                        size -= 1
                        fm = QFontMetrics(QFont('Microsoft YaHei', size))
                    p.setFont(QFont('Microsoft YaHei', size))
                    p.setPen(QColor(255, 255, 255))
                    p.drawText(QRect(int(rx), int(ry), int(rw), int(rh)),
                               Qt.AlignmentFlag.AlignCenter, text)
                score = s.get('score')
                if score is not None:
                    label = f'{score:.2f}'
                    fsize = max(6, min(11, int(rh / 4)))
                    p.setFont(QFont('Consolas', fsize))
                    fm = QFontMetrics(p.font())
                    tw, th = fm.horizontalAdvance(label) + 6, fm.height() + 2
                    chip_x = min(ox + dw - tw - 1, rx + rw - tw)
                    chip_y = max(oy, ry + rh - th - 1)
                    p.fillRect(int(chip_x), int(chip_y), int(tw), int(th), QColor(0, 0, 0, 160))
                    p.setPen(color)
                    p.drawText(int(chip_x) + 3, int(chip_y) + th - 4, label)
                continue
            x1, y1 = ox + s['x1'] * sx, oy + s['y1'] * sy
            x2, y2 = ox + s['x2'] * sx, oy + s['y2'] * sy
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(color, 2))
            p.drawRect(int(min(x1, x2)), int(min(y1, y2)),
                       int(abs(x2 - x1)), int(abs(y2 - y1)))
            label = s.get('label')
            if label:
                p.setFont(QFont('Microsoft YaHei', 9))
                fm = QFontMetrics(p.font())
                tw = fm.horizontalAdvance(str(label)) + 8
                lx = int(min(x1, x2))
                ly = int(min(y1, y2)) - fm.height() - 6
                if ly < oy:  # 框贴顶时放框内左上角
                    ly = int(min(y1, y2)) + 3
                p.fillRect(lx, ly, tw, fm.height() + 4, QColor(0, 0, 0, 150))
                p.setPen(color)
                p.drawText(lx + 4, ly + fm.height() - 2, str(label))

        # 预设点击位置标记
        if self.show_markers:
            p.setPen(QPen(QColor(231, 76, 60), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            f = QFont('Microsoft YaHei', 8)
            p.setFont(f)
            for label, rx, ry in self._markers:
                cx, cy = ox + rx * self.BASE_W * sx, oy + ry * self.BASE_H * sy
                p.drawEllipse(int(cx) - 9, int(cy) - 9, 18, 18)
                fm = QFontMetrics(f)
                tw = fm.horizontalAdvance(str(label)) + 6
                lx, ly = int(cx) + 10, int(cy) - fm.height() // 2 - 3
                p.fillRect(lx, ly, tw, fm.height() + 5, QColor(0, 0, 0, 140))
                p.setPen(QColor(231, 76, 60))
                p.drawText(lx + 3, int(cy) + 4, str(label))
                p.setPen(QPen(QColor(231, 76, 60), 2))

        # 橡皮筋框选
        if self._dragging and self._mouse_pos is not None and self._press_pos is not None:
            p.setPen(QPen(QColor(52, 152, 219), 2, Qt.PenStyle.DashLine))
            p.drawRect(QRect(self._press_pos, self._mouse_pos).normalized())

        # 鼠标十字定位(限制在画面区域内)
        if self._mouse_pos is not None and self._frame is not None:
            mx, my = self._mouse_pos.x(), self._mouse_pos.y()
            p.setPen(QPen(QColor(0, 255, 255, 170), 1))
            p.drawLine(int(ox), my, int(ox + dw), my)
            p.drawLine(mx, int(oy), mx, int(oy + dh))
            bx, by = self._to_base(self._mouse_pos)
            if bx is not None:
                info = self._info(bx, by)
                fx, fy = info['rel']
                text = f'1280x720: {info["px"][0]}, {info["px"][1]}   相对: {fx:.4f}, {fy:.4f}   原始: {info["raw"][0]}, {info["raw"][1]}'
                p.setPen(QColor(0, 255, 255))
                p.setFont(QFont('Consolas', 9))
                tw = p.fontMetrics().horizontalAdvance(text) + 10
                tx = int(ox) if mx + tw > w else mx + 6
                ty = my - 8 if my > int(oy) + 24 else my + 18
                p.fillRect(tx - 2, ty - 14, tw, 18, QColor(0, 0, 0, 150))
                p.drawText(tx, ty, text)

        # 左上角信息叠加(实测帧率等)
        if self.overlay_text:
            p.setFont(QFont('Consolas', 9, QFont.Weight.Bold))
            tw = p.fontMetrics().horizontalAdvance(self.overlay_text) + 12
            p.fillRect(6, 6, tw, 22, QColor(0, 0, 0, 150))
            p.setPen(QColor(80, 220, 100))
            p.drawText(12, 22, self.overlay_text)
        p.end()


# ==================================================================
# 识别范围编辑器
# ==================================================================
def parse_numbers(text, n):
    """解析逗号分隔的数字文本，返回 n 个 float；失败抛 ValueError"""
    parts = [p.strip() for p in str(text).replace('，', ',').split(',')]
    vals = [float(p) for p in parts if p]
    if len(vals) != n:
        raise ValueError(f'需要 {n} 个数字(逗号分隔)，实际 {len(vals)} 个: {text!r}')
    return vals


class RectEditor(QWidget):
    """识别范围 (x1, y1, x2, y2) 逗号分隔文本输入，可切换 相对(0~1)/像素(1280×720)
    rect_rel() 始终返回相对坐标(传给识别方法最稳妥)"""

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.mode_combo = ComboBox(self)
        self.mode_combo.addItems(['相对(0~1)', '像素'])
        self.mode_combo.setCurrentIndex(0)
        self.mode_combo.setMaximumWidth(96)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        lay.addWidget(self.mode_combo)
        self.edit = LineEdit(self)
        self.edit.setPlaceholderText('x1, y1, x2, y2')
        self.edit.setText('0, 0, 1, 1')
        lay.addWidget(self.edit, 1)

    def is_rel(self):
        return self.mode_combo.currentIndex() == 0

    def _parse(self):
        return parse_numbers(self.edit.text(), 4)

    def rect_rel(self):
        vals = self._parse()
        if self.is_rel():
            return tuple(vals)
        div = (1280, 720, 1280, 720)
        return tuple(vals[i] / div[i] for i in range(4))

    def set_rect_rel(self, r):
        try:
            x1, y1, x2, y2 = [float(v) for v in r]
        except (TypeError, ValueError):
            return
        if self.is_rel():
            self.edit.setText(', '.join(f'{v:.4f}' for v in (x1, y1, x2, y2)))
        else:
            div = (1280, 720, 1280, 720)
            self.edit.setText(', '.join(f'{v * d:.0f}' for v, d in zip((x1, y1, x2, y2), div)))

    def _on_mode_changed(self, idx):
        try:
            vals = self._parse()
        except ValueError:
            return
        div = (1280, 720, 1280, 720)
        if idx == 1:   # 相对 -> 像素
            self.edit.setText(', '.join(f'{v * d:.0f}' for v, d in zip(vals, div)))
        else:          # 像素 -> 相对
            self.edit.setText(', '.join(f'{v / d:.4f}' for v, d in zip(vals, div)))


# ==================================================================
# 模板选择器
# ==================================================================
def normalize_template(value):
    """模板值归一化: (BGR 3通道 uint8, 同尺寸 uint8 掩码或 None)
    兼容模板库里混入的灰度/16位/调色板 PNG(否则 matchTemplate 断言崩溃)"""
    import cv2 as _cv2
    img, mask = value
    if img is None:
        raise ValueError('模板图像为空(None)')
    if img.ndim == 2:
        img = _cv2.cvtColor(img, _cv2.COLOR_GRAY2BGR)
    if img.dtype != np.uint8:
        img = (img / 257).astype(np.uint8) if img.dtype == np.uint16 \
            else np.clip(img, 0, 255).astype(np.uint8)
    if mask is not None:
        if mask.ndim == 3:
            mask = _cv2.cvtColor(mask, _cv2.COLOR_BGR2GRAY)
        if mask.shape[:2] != img.shape[:2]:
            mask = None
        elif mask.dtype != np.uint8:
            mask = (mask / 257).astype(np.uint8) if mask.dtype == np.uint16 \
                else np.clip(mask, 0, 255).astype(np.uint8)
    return img, mask


def template_pixmap(value, height=36, max_width=240):
    """模板值 (BGR, alpha掩码) -> 占满行高的 QPixmap（等比缩放，限制最大宽度）"""
    try:
        bgr, mask = value
        h, w = bgr.shape[:2]
        if h <= 0 or w <= 0:
            return None
        scale = min(height / h, max_width / w)
        tw, th = max(1, int(w * scale)), max(1, int(h * scale))
        img = cv2.resize(bgr, (tw, th), interpolation=cv2.INTER_AREA)
        if mask is not None:
            m = cv2.resize(mask, (tw, th), interpolation=cv2.INTER_AREA)
            rgba = np.dstack([img, m])
        else:
            rgba = np.dstack([img, np.full((th, tw), 255, np.uint8)])
        rgb = cv2.cvtColor(rgba, cv2.COLOR_BGRA2RGBA)
        qimg = QImage(rgb.data, tw, th, 4 * tw, QImage.Format.Format_RGBA8888)
        return QPixmap.fromImage(qimg.copy())
    except Exception:
        return None


class TemplateRowWidget(QWidget):
    """模板下拉行：名称文本 + 紧随其后的模板图片(占满行高、宽度自适应)"""

    def __init__(self, text, pixmap, height, on_click=None, parent=None):
        super().__init__(parent)
        self._on_click = on_click
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet('TemplateRowWidget{background:transparent;}'
                           'TemplateRowWidget:hover{background:rgba(0,0,0,25);}')
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 6, 12, 6)
        lay.setSpacing(12)
        lay.addWidget(BodyLabel(text, self))
        if pixmap is not None and not pixmap.isNull():
            img = QLabel(self)
            img.setPixmap(pixmap)
            img.setFixedSize(pixmap.width(), pixmap.height())
            lay.addWidget(img)
        lay.addStretch(1)
        self.setFixedHeight(height)
        self.adjustSize()

    def mouseReleaseEvent(self, e):
        """setItemWidget 的控件会拦截菜单点击，选中逻辑在这里处理"""
        if e.button() == Qt.MouseButton.LeftButton and self._on_click:
            self._on_click()
        super().mouseReleaseEvent(e)


class TemplateComboBox(FilterComboBox):
    """模板下拉：选项行 = 名称文本 + 模板图片(占满行高、宽度不固定、放在文字后面)"""
    ROW_HEIGHT = 48

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pixmaps = []

    def set_items(self, items, payloads=None, pixmaps=None):
        super().set_items(items, payloads)
        self._pixmaps = list(pixmaps or [])

    def _select_row(self, text):
        idx = self.findText(text)
        if idx >= 0:
            self.setCurrentIndex(idx)
        if self.dropMenu:
            self.dropMenu.close()

    def _showComboMenu(self):
        """用自定义控件行替换默认 QAction 菜单，实现文字后跟图片的行样式"""
        if not self.items:
            return
        menu = self._createComboMenu()
        pixmaps = getattr(self, '_pixmaps', [])
        for i, item in enumerate(self.items):
            pm = pixmaps[i] if i < len(pixmaps) else None
            row = TemplateRowWidget(item.text, pm, self.ROW_HEIGHT,
                                    on_click=lambda t=item.text: self._select_row(t),
                                    parent=menu)
            menu.addWidget(row, selectable=False)

        if menu.view.width() < self.width():
            menu.view.setMinimumWidth(self.width())
            menu.adjustSize()

        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.closedSignal.connect(self._onDropMenuClosed)
        self.dropMenu = menu

        x = -menu.width() // 2 + menu.layout().contentsMargins().left() + self.width() // 2
        pd = self.mapToGlobal(QPoint(x, self.height()))
        hd = menu.view.heightForAnimation(pd, MenuAnimationType.DROP_DOWN)
        pu = self.mapToGlobal(QPoint(x, 0))
        hu = menu.view.heightForAnimation(pu, MenuAnimationType.PULL_UP)
        if hd >= hu:
            menu.view.adjustSize(pd, MenuAnimationType.DROP_DOWN)
            menu.exec(pd, aniType=MenuAnimationType.DROP_DOWN)
        else:
            menu.view.adjustSize(pu, MenuAnimationType.PULL_UP)
            menu.exec(pu, aniType=MenuAnimationType.PULL_UP)


def list_templates():
    """枚举 IMG 模板库全部条目，返回 (显示名列表, {显示名: 解析函数})"""
    from common.image import IMG
    names, resolvers = [], {}

    def add(name, resolver):
        names.append(name)
        resolvers[name] = resolver

    # 新架构：IMG.BASE/IMG_CN/IMG_JP 为 _TemplateGroup(属性=大写 stem, 值=(BGR, ALPHA))；
    # cn/jp 缺模板时经 __getattr__ 回退 BASE，枚举各组自身 __dict__ 避免误列回退项
    for group_name in ('BASE', 'IMG_CN', 'IMG_JP'):
        try:
            group = getattr(IMG, group_name).value
        except Exception:
            continue
        prefix = '' if group_name == 'BASE' else ('CN/' if group_name == 'IMG_CN' else 'JP/')
        for n, v in vars(group).items():
            if n.startswith('_') or not isinstance(v, tuple) or len(v) != 2 or v[0] is None:
                continue
            add(prefix + n, (lambda g, n: lambda: getattr(IMG, g).value.__dict__[n])(group_name, n))
    for key, attr in (('REISOU/', 'REISOU'), ('GRANDDUEL/', 'GRANDDUEL')):
        d = getattr(IMG, attr).value
        for n, v in d.items():
            if v is not None:
                add(key + n, (lambda a, n: lambda: getattr(IMG, a).value[n])(attr, n))
    return names, resolvers


class TemplateSelector(QWidget):
    """模板选择：可输入下拉(选项行带模板图片) + 从图片文件选择
    多选模式：逗号分隔多个模板名(供 _select 等列表参数使用)"""

    def __init__(self, parent=None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)
        lay = QHBoxLayout()
        lay.setSpacing(6)
        self.combo = TemplateComboBox(self)
        self.combo.setMinimumWidth(230)
        lay.addWidget(self.combo, 1)
        self.btn_add = PushButton('添加', self)
        self.btn_add.setToolTip('把当前下拉选中的模板追加到下方多选列表(_select 用)')
        self.btn_add.clicked.connect(self._add_current)
        lay.addWidget(self.btn_add)
        self.btn_file = PushButton('图片...', self)
        self.btn_file.setToolTip('从本地图片文件选择模板(支持中文路径)')
        self.btn_file.clicked.connect(self._pick_file)
        lay.addWidget(self.btn_file)
        self.btn_reload = PushButton('刷新', self)
        self.btn_reload.setToolTip('重载模板库列表与缩略图(热刷新代码后使用)')
        self.btn_reload.clicked.connect(self.reload_items)
        lay.addWidget(self.btn_reload)
        outer.addLayout(lay)
        mrow = QHBoxLayout()
        mrow.setSpacing(6)
        mrow.addWidget(BodyLabel('多选'))
        self.multi_edit = LineEdit(self)
        self.multi_edit.setPlaceholderText('模板1, 模板2, ...(_select 用，留空则用上方单选)')
        self.multi_edit.setClearButtonEnabled(True)
        mrow.addWidget(self.multi_edit, 1)
        self.btn_multi_clear = PushButton('清空', self)
        self.btn_multi_clear.setFixedWidth(52)
        self.btn_multi_clear.clicked.connect(lambda: self.multi_edit.setText(''))
        mrow.addWidget(self.btn_multi_clear)
        outer.addLayout(mrow)
        self._file_tmpl = None
        self.reload_items()

    def _add_current(self):
        name = self.combo.currentText()
        if not name or name.startswith('文件:'):
            return
        cur = [p.strip() for p in self.multi_edit.text().split(',') if p.strip()]
        if name not in cur:
            cur.append(name)
        self.multi_edit.setText(', '.join(cur))

    def reload_items(self):
        names, self._resolvers = list_templates()
        pixmaps = [template_pixmap(resolver()) for resolver in self._resolvers.values()]
        self.combo.set_items(names, pixmaps=pixmaps)

    def _pick_file(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择模板图片', '',
                                              '图片 (*.png *.jpg *.jpeg *.bmp)')
        if not path:
            return
        img = cv_imread(path)
        if img is None:
            raise ValueError(f'图片读取失败: {path}')
        mask = None
        if img.ndim == 3 and img.shape[2] == 4:
            mask = img[..., 3]
            img = img[..., :3]
        if img.ndim == 2:   # 灰度图 -> 3 通道 BGR(匹配管线要求类型一致)
            img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        if img.dtype != np.uint8:   # 16 位/浮点图 -> uint8
            img = (img / 257).astype(np.uint8) if img.dtype == np.uint16 \
                else np.clip(img, 0, 255).astype(np.uint8)
        if mask is not None and mask.dtype != np.uint8:
            mask = (mask / 257).astype(np.uint8) if mask.dtype == np.uint16 \
                else np.clip(mask, 0, 255).astype(np.uint8)
        self._file_tmpl = (img, mask)
        self.combo.setText('文件:' + os.path.basename(path))

    def get_value(self):
        """返回单个模板 (BGR 数组, alpha 掩码或 None)，统一归一化后返回"""
        text = self.combo.currentText()
        if text.startswith('文件:'):
            if self._file_tmpl is None:
                raise ValueError('未选择模板图片文件')
            return normalize_template(self._file_tmpl)
        resolver = self._resolvers.get(text)
        if resolver is None:
            raise ValueError(f'未知模板: {text}')
        return normalize_template(resolver())

    def get_values(self):
        """返回模板列表(供 _select 等列表参数)：优先多选框，空则回退单选"""
        names = [p.strip() for p in self.multi_edit.text().replace('，', ',').split(',')
                 if p.strip()]
        if not names:
            return [self.get_value()]
        out = []
        for name in names:
            if name.startswith('文件:'):
                if self._file_tmpl is None:
                    raise ValueError(f'多选中引用了未加载的文件模板: {name}')
                out.append(normalize_template(self._file_tmpl))
                continue
            resolver = self._resolvers.get(name)
            if resolver is None:
                raise ValueError(f'未知模板: {name} (多选列表中)')
            out.append(normalize_template(resolver()))
        return out


# ==================================================================
# 参数表单(按函数签名自动生成)
# ==================================================================
TARGET_POS = [('LEFTUP', 1), ('UP', 2), ('RIGHTUP', 3), ('LEFT', 4), ('MID', 5),
              ('RIGHT', 6), ('LEFTDOWN', 7), ('DOWN', 8), ('RIGHTDOWN', 9)]


class ParamForm(QWidget):
    """根据函数签名自动生成参数编辑行

    - rect      -> RectEditor(相对坐标)
    - pos       -> TargetPos 下拉
    - img/imgs  -> TemplateSelector(imgs 会被包装为单元素列表)
    - bool/int/float/str/其余 -> 对应控件，tuple/list 用字面量输入
    """

    def __init__(self, skip_names=('img',), with_template=False, parent=None):
        super().__init__(parent)
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(10)
        self._grid.setVerticalSpacing(5)
        self._grid.setColumnStretch(1, 1)
        self._grid.setColumnMinimumWidth(0, 76)
        self._rows = {}
        self._required = set()   # 无默认值的必填参数
        self._func = None
        self._skip = set(skip_names)
        self._with_template = with_template

    def set_func(self, func):
        self._func = func
        while self._grid.count():
            item = self._grid.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        self._rows = {}
        if func is None:
            return
        try:
            sig = inspect.signature(func)
        except (TypeError, ValueError):
            edit = LineEdit(self)
            edit.setPlaceholderText('无法解析签名，输入 kwargs JSON 字典')
            self._rows['__kwargs__'] = ('json', edit)
            self._grid.addWidget(BodyLabel('参数', self), 0, 0)
            self._grid.addWidget(edit, 0, 1)
            return
        row = 0
        for name, param in sig.parameters.items():
            if name == 'self' or name in self._skip or param.kind in (
                    inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
                continue
            widget, kind = self._make_editor(name, param)
            if param.default is inspect.Parameter.empty and kind == 'literal':
                self._required.add(name)
            self._grid.addWidget(BodyLabel(name, self), row, 0)
            self._grid.addWidget(widget, row, 1)
            self._rows[name] = (kind, widget)
            row += 1

    def _make_editor(self, name, param):
        default = param.default if param.default is not inspect.Parameter.empty else None
        if name == 'rect':
            w = RectEditor(self)
            if isinstance(default, (tuple, list)) and len(default) == 4:
                all_le1 = all(0 <= v <= 1 for v in default)
                if all_le1:
                    w.set_rect_rel(default)
                else:
                    w.mode_combo.setCurrentIndex(1)
                    w.set_rect_rel((default[0] / 1280, default[1] / 720, default[2] / 1280, default[3] / 720))
            return w, 'rect'
        if name == 'pos':
            combo = ComboBox(self)
            for label, val in TARGET_POS:
                combo.addItem(label, userData=val)
            combo.setCurrentIndex(4)  # MID
            if isinstance(default, int) and 1 <= default <= 9:
                combo.setCurrentIndex(default - 1)
            return combo, 'pos'
        if name in ('img', 'imgs'):
            if self._with_template:
                return TemplateSelector(self), ('imgs' if name == 'imgs' else 'img')
            edit = LineEdit(self)
            edit.setPlaceholderText('模板键名(如 MENU)或留空')
            return edit, 'literal'
        if isinstance(default, bool) or (default is None and param.annotation is bool):
            w = CheckBox(self)
            w.setChecked(bool(default))
            return w, 'bool'
        if isinstance(default, int) and not isinstance(default, bool):
            w = SpinBox(self)
            w.setRange(-10 ** 9, 10 ** 9)
            w.setValue(default if default is not None else 0)
            return w, 'int'
        if isinstance(default, float):
            w = DoubleSpinBox(self)
            w.setRange(-1e9, 1e9)
            w.setDecimals(4)
            w.setValue(default)
            return w, 'float'
        if isinstance(default, str):
            w = LineEdit(self)
            w.setText(default)
            return w, 'str'
        # tuple/list/无默认值/其他类型：字面量输入
        w = LineEdit(self)
        if default is not None:
            w.setText(repr(default))
        else:
            w.setPlaceholderText('Python 字面量，如 (0.4, 1.4)')
        return w, 'literal'

    def get_kwargs(self):
        """收集全部参数，返回 kwargs 字典；解析失败抛 ValueError"""
        out = {}
        for name, (kind, w) in self._rows.items():
            if kind == 'json':
                txt = w.text().strip()
                out.update(ast.literal_eval(txt) if txt else {})
                continue
            if kind == 'rect':
                out[name] = w.rect_rel()
            elif kind == 'bool':
                out[name] = w.isChecked()
            elif kind == 'int':
                out[name] = int(w.value())
            elif kind == 'float':
                out[name] = float(w.value())
            elif kind == 'pos':
                out[name] = w.currentData()
            elif kind in ('img', 'imgs'):
                if kind == 'imgs' and hasattr(w, 'get_values'):
                    out[name] = w.get_values()
                else:
                    out[name] = w.get_value()
            elif kind == 'str':
                out[name] = w.text()
            else:  # literal
                txt = w.text().strip()
                if txt == '':
                    if name in self._required:
                        raise ValueError(f'必填参数 {name} 未填写')
                    continue
                try:
                    out[name] = ast.literal_eval(txt)
                except (ValueError, SyntaxError):
                    # 不静默回退成字符串：避免 str 传给需要坐标/元组的参数
                    raise ValueError(f'参数 {name} 的值 {txt!r} 不是有效的 Python 字面量'
                                     '（元组/列表要带括号，如 (0.5, 0.5)）')
        return out


# ==================================================================
# OCR 结果调色板
# ==================================================================
PALETTE = ['#e6194b', '#3cb44b', '#4363d8', '#f58231', '#911eb4', '#0f9d9d',
           '#f032e6', '#9a9a00', '#fabebe', '#008080', '#9a6324', '#800000',
           '#808000', '#000075', '#e65100']


def ocr_region_color(index):
    return PALETTE[index % len(PALETTE)]


class OcrTextCanvas(QWidget):
    """OCR 文字结果画布：无原图，识别框按原位置布局，
    文字自适应大小显示在框中，置信度标注在框右下角，与主画面的涂色区域一一对应。
    滚轮缩放(以光标为中心)、右键拖拽平移、双击复位。"""

    BASE_W, BASE_H = 1280, 720

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(200)
        self.setMouseTracking(True)
        self._regions = []
        self._zoom = 1.0
        self._pan = QPoint(0, 0)
        self._pan_press = None

    def set_regions(self, regions):
        self._regions = list(regions)
        self.update()

    def reset_view(self):
        self._zoom = 1.0
        self._pan = QPoint(0, 0)
        self.update()

    def _content_rect(self):
        w, h = max(1, self.width()), max(1, self.height())
        fit = min(w / self.BASE_W, h / self.BASE_H)
        es = fit * self._zoom
        ox = (w - self.BASE_W * es) / 2 + self._pan.x()
        oy = (h - self.BASE_H * es) / 2 + self._pan.y()
        return ox, oy, es

    def wheelEvent(self, e):
        delta = e.angleDelta().y()
        if delta == 0 or not self._regions:
            return
        ox, oy, es = self._content_rect()
        pos = e.position()
        bx = (pos.x() - ox) / es
        by = (pos.y() - oy) / es
        self._zoom = max(0.5, min(10.0, self._zoom * (1.2 if delta > 0 else 1 / 1.2)))
        nox, noy, nes = self._content_rect()
        self._pan += QPoint(int(round(bx * nes + nox - pos.x())),
                            int(round(by * nes + noy - pos.y())))
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.RightButton:
            self._pan_press = e.position().toPoint()

    def mouseMoveEvent(self, e):
        if self._pan_press is not None and (e.buttons() & Qt.MouseButton.RightButton):
            self._pan += e.position().toPoint() - self._pan_press
            self._pan_press = e.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, e):
        self._pan_press = None

    def mouseDoubleClickEvent(self, e):
        self.reset_view()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing |
                        QPainter.RenderHint.TextAntialiasing)
        p.fillRect(self.rect(), QColor(255, 255, 255))
        ox, oy, es = self._content_rect()
        if not self._regions:
            p.setPen(QColor(170, 170, 170))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       '识别结果文字图(与上方涂色区域一一对应)')
            p.end()
            return
        # 画面边界参考线
        p.setPen(QPen(QColor(220, 220, 220), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(QRect(int(ox), int(oy), int(self.BASE_W * es), int(self.BASE_H * es)))

        for r in self._regions:
            pts = [QPointF(ox + px * es, oy + py * es) for px, py in r['points']]
            if not pts:
                continue
            color = QColor(r.get('color', '#3cb44b'))
            fill = QColor(color)
            fill.setAlpha(70)
            poly = QPolygonF(pts)
            p.setBrush(fill)
            p.setPen(QPen(color, 1))
            p.drawPolygon(poly)

            xs = [pt.x() for pt in pts]
            ys = [pt.y() for pt in pts]
            rx, ry = min(xs), min(ys)
            rw, rh = max(xs) - rx, max(ys) - ry
            text = r.get('text') or ''
            if text and rw > 8 and rh > 8:
                size = max(6, int(rh * 0.72))
                fm = QFontMetrics(QFont('Microsoft YaHei', size))
                while size > 6 and (fm.horizontalAdvance(text) > rw * 0.92 or fm.height() > rh * 0.8):
                    size -= 1
                    fm = QFontMetrics(QFont('Microsoft YaHei', size))
                p.setFont(QFont('Microsoft YaHei', size))
                p.setPen(QColor(30, 30, 30))
                p.drawText(QRect(int(rx), int(ry), int(rw), int(rh)),
                           Qt.AlignmentFlag.AlignCenter, text)
            score = r.get('score')
            if score is not None:
                label = f'{score:.2f}'
                fsize = max(6, min(11, int(rh / 4)))
                p.setFont(QFont('Consolas', fsize))
                fm = QFontMetrics(p.font())
                tw, th = fm.horizontalAdvance(label) + 6, fm.height() + 2
                chip_x = min(ox + self.BASE_W * es - tw - 1, rx + rw - tw)
                chip_y = max(oy, ry + rh - th - 1)
                p.fillRect(int(chip_x), int(chip_y), int(tw), int(th), QColor(0, 0, 0, 160))
                p.setPen(QColor(color))
                p.drawText(int(chip_x) + 3, int(chip_y) + th - 4, label)
        p.end()


# ==================================================================
# 模板匹配结果叠加构建
# ==================================================================
def ensure_rect_fits(detect, tmpl, kwargs):
    """校验搜索范围不小于模板尺寸，否则给出可读错误(避免 cv2 断言崩溃)
    tmpl 支持单个 (bgr, mask) 或 [(bgr, mask), ...] 列表"""
    try:
        first = tmpl
        if isinstance(tmpl, (list, tuple)) and tmpl and isinstance(tmpl[0], (list, tuple)):
            first = tmpl[0]
        tmpl_shape = first[0].shape[:2]
    except Exception:
        return
    rect = kwargs.get('rect', (0, 0, 1, 1))
    try:
        r = tuple(detect._rect(rect))
        x1, y1, x2, y2 = [int(v) for v in r]
    except Exception:
        return
    rw, rh = x2 - x1, y2 - y1
    th, tw = tmpl_shape
    if rw < tw or rh < th:
        raise ValueError(f'搜索范围 {rw}x{rh} 小于模板 {tw}x{th}，请扩大范围或更换更小的模板')


def build_match_overlays(detect, method_name, result, tmpl, kwargs):
    """根据识别方法返回值构建画布叠加图形(1280x720 像素空间)
    绿框 = 搜索范围，红框 = 匹配结果位置"""
    shapes = []
    rect = kwargs.get('rect', (0, 0, 1, 1))
    r = detect._rect(rect)
    x1, y1, x2, y2 = tuple(r)
    shapes.append({'x1': x1, 'y1': y1, 'x2': x2, 'y2': y2, 'color': '#2ecc71'})
    try:
        first = tmpl
        if isinstance(tmpl, (list, tuple)) and tmpl and isinstance(tmpl[0], (list, tuple)):
            first = tmpl[0]
        th, tw = first[0].shape[:2]
    except Exception:
        return shapes

    def box(cx, cy, color='#e74c3c', label=None):
        return {'x1': cx - tw / 2, 'y1': cy - th / 2, 'x2': cx + tw / 2,
                'y2': cy + th / 2, 'color': color, 'label': label}

    ratio = getattr(detect, 'ratio', 1) or 1
    try:
        if method_name == '_loc':
            min_val, _, min_loc, _ = result
            if min_val is not None and min_loc is not None and np.isfinite(min_val):
                shapes.append(box(x1 + min_loc[0] + tw / 2, y1 + min_loc[1] + th / 2,
                                  label=f'差值{min_val:.4f} 置信度{1 - min_val:.3f}'))
        elif method_name == '_locs':
            keep, _raw = result
            for pt in np.array(keep).reshape(-1, 2):
                shapes.append(box(x1 + pt[0] + tw / 2, y1 + pt[1] + th / 2))
        elif method_name == '_find':
            if result:
                shapes.append(box(result[0] / ratio, result[1] / ratio))
        elif method_name == '_findAllMatches':
            for p in result or []:
                shapes.append(box(p[0] / ratio, p[1] / ratio))
        elif method_name == '_select':
            if result:
                shapes.append(box(result[0] / ratio, result[1] / ratio))
    except Exception:
        pass
    return shapes
