# coding: utf-8
"""截图预览：基于 qfluentwidgets/qframelesswindow 现成组件替代 opencv highgui 的独立工具窗口。

opencv-python-headless（rapidocr 新版依赖）不含 highgui，cv2.imshow 不可用。
- 独立非模态窗口：不阻塞脚本与界面，可同时查看主窗口日志；标题栏/背景随应用明暗主题
- 视图直接构建在 ImageLabel 上：视口固定大小，渲染"源图裁剪区"到视口，
  缩放以鼠标为锚点、左键拖动平移、右键拾取坐标、红色十字参考线贯穿画板
- 交互：S 保存 / 右键拾取 / 左键拖动 / 滚轮与 ± 缩放 / R 重置 / F 刷新截图 / Esc 关闭
回调注入保持组件与脚本层解耦：on_save 保存当前帧，on_refresh 重新截图，
on_click 上报图像坐标。"""
import math

import cv2
import numpy as np
from PySide6.QtCore import Qt, QPointF
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPen, QPixmap, QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout
from qfluentwidgets import (BodyLabel, ImageLabel, PrimaryPushButton, TransparentToolButton,
                            isDarkTheme, qconfig)
from qfluentwidgets import FluentIcon as FIF
from qframelesswindow import FramelessWindow
from common.image import IMGUI
from common.logger import get_logger
from common.style_sheet import StyleSheet


logger = get_logger("ImagePreviewWindow")

# 持有当前预览窗口引用：非模态窗口若无引用会被 Python 回收导致闪退
_active_preview = None


class _ImageView(ImageLabel):
    """固定尺寸画板：滚轮缩放（鼠标锚点）、左键拖动平移、右键拾取坐标、
    鼠标处绘制贯穿画板的红色十字参考线"""

    def __init__(self, image_bgr, on_click, on_wheel, parent=None):
        super().__init__(parent)
        self._src = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)  # headless 下 cvtColor 可用（仅 highgui 缺失）
        self._h, self._w = self._src.shape[:2]
        self._on_click = on_click
        self._on_wheel = on_wheel
        self._scale = 1.0
        self._offset = QPointF(0, 0)   # 可视区左上角在源图中的坐标（图像像素）
        self._cursor_pos = None        # 十字参考线位置（画板坐标）
        self._pan_start = None         # 左键按下位置（画板坐标）
        self._pan_origin = None        # 按下时的偏移
        self._cached = QPixmap()       # 渲染结果缓存：paintEvent 直接 blit，鼠标移动不重采样整图
        self._render_origin = QPointF(0, 0)   # 渲染原点：画板(0,0)对应的源图坐标（拾取与渲染同源）
        self.setMouseTracking(True)    # 无按键移动也刷新十字线
        self.setCursor(Qt.CrossCursor)

    @property
    def image_size(self):
        """源图尺寸 (宽, 高)，供外部换算相对坐标（替代访问 _w/_h 私有成员）"""
        return self._w, self._h

    def set_viewport(self, w, h, scale):
        """设定画板尺寸与初始缩放（必须同步，否则首次锚定缩放会按陈旧倍率换算）"""
        self.setFixedSize(w, h)
        self._scale = scale
        self._render()

    def set_source(self, image_bgr):
        """替换源图（刷新截图）：保持当前缩放与偏移，越界部分自动钳制"""
        self._src = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)
        self._h, self._w = self._src.shape[:2]
        self._render()

    def set_zoom(self, scale, anchor=None):
        """缩放到 scale；anchor（画板坐标）处的图像点缩放后保持在原位"""
        if anchor is None:
            anchor = QPointF(self.width() / 2, self.height() / 2)
        img_pt = self._to_image(anchor)
        self._scale = scale
        # 锚点的图像点缩放后应回到锚点屏幕位置
        self._offset = QPointF(img_pt.x() - anchor.x() / scale,
                               img_pt.y() - anchor.y() / scale)
        self._render()

    def _to_image(self, pos):
        """画板坐标 → 源图坐标"""
        return QPointF(self._offset.x() + pos.x() / self._scale,
                       self._offset.y() + pos.y() / self._scale)

    def _clamp_offset(self):
        """可视区不超出源图边界（整图小于视口时由渲染层居中）"""
        vw, vh = self.width(), self.height()
        max_x = max(0.0, self._w - vw / self._scale)
        max_y = max(0.0, self._h - vh / self._scale)
        self._offset = QPointF(min(max(0.0, self._offset.x()), max_x),
                               min(max(0.0, self._offset.y()), max_y))

    def _render(self):
        """把源图中可视区渲染为视口大小的像素图。

        放大（scale > 1）用逐像素最近邻采样，采样下标公式与右键拾取严格同源，
        十字线对准的像素即上报的像素；缩小（scale ≤ 1）整图 INTER_AREA 重采样
        后按偏移贴入画布（超出源图的部分为黑边）。"""
        vw, vh = self.width(), self.height()
        if vw <= 0 or vh <= 0:
            return
        canvas = np.zeros((vh, vw, 3), np.uint8)
        sw, sh = round(self._w * self._scale), round(self._h * self._scale)
        if self._scale <= 1:
            disp = cv2.resize(self._src, (sw, sh), interpolation=cv2.INTER_AREA)
            px, py = round(-self._offset.x() * self._scale), round(-self._offset.y() * self._scale)
            x_from, y_from = max(0, px), max(0, py)
            x_to, y_to = min(vw, px + sw), min(vh, py + sh)
            if x_to > x_from and y_to > y_from:
                canvas[y_from:y_to, x_from:x_to] = disp[y_from - py:y_to - py, x_from - px:x_to - px]
            self._render_origin = QPointF(self._offset.x(), self._offset.y())
        else:
            # 放大：逐像素最近邻采样（像素级精确，拾取公式 = 采样下标公式）
            ox, oy = self._offset.x(), self._offset.y()
            xs = np.floor(ox + np.arange(vw) / self._scale).astype(np.int64)
            ys = np.floor(oy + np.arange(vh) / self._scale).astype(np.int64)
            vx, vy = (xs >= 0) & (xs < self._w), (ys >= 0) & (ys < self._h)
            if vx.any() and vy.any():
                canvas[np.ix_(vy.nonzero()[0], vx.nonzero()[0])] = \
                    self._src[np.ix_(ys[vy], xs[vx])]
            self._render_origin = QPointF(ox, oy)
        # copy() 深拷贝像素：canvas 是局部 ndarray，返回后即被回收，
        # QImage 不拷贝会留下悬空引用
        self.setImage(QImage(canvas.data, vw, vh, vw * 3, QImage.Format_RGB888).copy())
        self._cached = QPixmap.fromImage(self.image)   # 缓存位图供 paintEvent 快速 blit

    def wheelEvent(self, e):
        self._on_wheel(1.25 if e.angleDelta().y() > 0 else 1 / 1.25, e.position())
        e.accept()   # 消费事件，不透传下层页面的滚动

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._pan_start = e.position()
            self._pan_origin = QPointF(self._offset)
        elif e.button() == Qt.RightButton and self._on_click is not None:
            # 与渲染采样严格同源：上报的坐标 = 十字线处显示的那个像素
            ix = math.floor(self._render_origin.x() + e.position().x() / self._scale)
            iy = math.floor(self._render_origin.y() + e.position().y() / self._scale)
            self._on_click(ix, iy)

    def mouseMoveEvent(self, e):
        self._cursor_pos = e.position()
        self.update()
        if self._pan_start is not None and (e.buttons() & Qt.MouseButton.LeftButton):
            d = e.position() - self._pan_start
            offset = QPointF(self._pan_origin.x() - d.x() / self._scale,
                             self._pan_origin.y() - d.y() / self._scale)
            # 平移范围限制：最多留出一个视口的黑边
            offset.setX(min(max(offset.x(), -self.width() / self._scale), float(self._w)))
            offset.setY(min(max(offset.y(), -self.height() / self._scale), float(self._h)))
            self._offset = offset
            self._render()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._pan_start = None

    def leaveEvent(self, e):
        self._cursor_pos = None
        self.update()

    def paintEvent(self, e):
        """直接 blit 缓存位图（不走 ImageLabel 的整图 Smooth 重采样），
        再叠加红色十字参考线——鼠标移动时只做位图拷贝，十字线实时跟手"""
        painter = QPainter(self)
        if not self._cached.isNull():
            painter.drawPixmap(0, 0, self._cached)
        if self._cursor_pos is not None:
            painter.setPen(QPen(QColor(255, 40, 40, 210), 0))   # 宽度 0 = cosmetic pen，恒 1px
            cx, cy = int(self._cursor_pos.x()), int(self._cursor_pos.y())
            painter.drawLine(0, cy, self.width(), cy)
            painter.drawLine(cx, 0, cx, self.height())


class ImagePreviewWindow(FramelessWindow):
    """独立工具窗口（无边框、随应用明暗主题）：不阻塞脚本与界面，
    S 保存 / 右键拾取坐标（窗口内回显）/ 左键拖动平移 / 滚轮与±缩放 / R 重置 / F 刷新截图 / Esc 关闭，
    置顶默认关闭、可按钮切换"""

    def __init__(self, image, title='Screenshot', on_save=None, on_refresh=None, on_click=None):
        super().__init__()
        self.setObjectName('ImagePreviewWindow')
        self._min_scale, self._max_scale = 0.2, 20   # 上限 20x：1 图像像素 ≈ 20 屏幕像素（像素级）
        self._on_save = on_save
        self._on_refresh = on_refresh
        self._on_click = on_click
        self._fit_scale = self._calc_fit_scale(image)
        self._scale = self._fit_scale
        self.setWindowTitle(title)

        # 无边框窗口自带标题栏（拖动/最小化/关闭），插入应用图标与标题文本
        #（FramelessWindow 标题栏不含图标，setWindowIcon 只作用于任务栏）
        self._iconLabel = QLabel(self.titleBar)
        self._iconLabel.setPixmap(IMGUI.BB_ICO.icon().pixmap(18, 18))
        self._iconLabel.setFixedSize(18, 18)
        self._iconLabel.setScaledContents(True)
        self.titleBar.hBoxLayout.insertSpacing(0, 10)   # 图标与窗口左缘的间隔
        self.titleBar.hBoxLayout.insertWidget(1, self._iconLabel, 0, Qt.AlignLeft | Qt.AlignVCenter)
        self._title = BodyLabel(title, self.titleBar)
        self._title.setObjectName('previewTitleLabel')
        self.titleBar.hBoxLayout.insertWidget(2, self._title, 0, Qt.AlignLeft | Qt.AlignVCenter)
        self.titleBar.hBoxLayout.insertSpacing(2, 8)

        # 视口固定为适配屏幕的尺寸：窗口不随缩放变化，缩放/平移都在画板内完成
        self.view = _ImageView(image, self._handle_click, self._on_wheel, self)
        self.view.set_viewport(int(image.shape[1] * self._fit_scale),
                               int(image.shape[0] * self._fit_scale), self._fit_scale)

        self.coordLabel = BodyLabel('', self)   # 右键拾取后回显坐标
        # 水平 Ignored：长坐标文本不抬高布局最小宽度（否则布局会覆盖窗口固定尺寸）
        self.coordLabel.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

        # 工具行：坐标回显 + 刷新/缩放控制 + 置顶切换 + 保存（关闭由标题栏与 Esc 承担）
        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(self.coordLabel, 0, Qt.AlignVCenter)
        bar.addStretch(1)
        self.refreshBtn = TransparentToolButton(FIF.UPDATE, self)
        self.refreshBtn.setToolTip(self.tr('刷新截图 (F)'))
        self.zoomOutBtn = TransparentToolButton(FIF.ZOOM_OUT, self)
        self.zoomOutBtn.setToolTip(self.tr('缩小 (滚轮 / -)'))
        self.zoomLabel = BodyLabel('100%', self)
        self.zoomLabel.setFixedWidth(56)
        self.zoomLabel.setAlignment(Qt.AlignCenter)
        self.zoomInBtn = TransparentToolButton(FIF.ZOOM_IN, self)
        self.zoomInBtn.setToolTip(self.tr('放大 (滚轮 / +)'))
        self.resetBtn = TransparentToolButton(FIF.SYNC, self)
        self.resetBtn.setToolTip(self.tr('重置缩放 (R)'))
        self.pinBtn = TransparentToolButton(FIF.PIN, self)
        self.pinBtn.setToolTip(self.tr('窗口置顶'))
        self.pinBtn.clicked.connect(self._toggle_top)
        self.saveBtn = PrimaryPushButton(self.tr('保存'), self, FIF.SAVE.icon())
        self.saveBtn.clicked.connect(self._save)
        for b, fn in ((self.refreshBtn, self._refresh),
                      (self.zoomOutBtn, lambda: self._zoom(1 / 1.25)),
                      (self.zoomInBtn, lambda: self._zoom(1.25)),
                      (self.resetBtn, self._reset)):
            b.clicked.connect(fn)
        bar.addWidget(self.refreshBtn, 0, Qt.AlignRight)
        bar.addWidget(self.zoomOutBtn, 0, Qt.AlignRight)
        bar.addWidget(self.zoomLabel, 0, Qt.AlignRight)
        bar.addWidget(self.zoomInBtn, 0, Qt.AlignRight)
        bar.addWidget(self.resetBtn, 0, Qt.AlignRight)
        bar.addWidget(self.pinBtn, 0, Qt.AlignRight)
        bar.addWidget(self.saveBtn, 0, Qt.AlignRight)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.titleBar, 0, Qt.AlignTop)
        content = QVBoxLayout()
        content.setContentsMargins(12, 12, 12, 12)
        content.setSpacing(8)
        content.addWidget(self.view)
        content.addLayout(bar)
        lay.addLayout(content)

        # 键盘交互（Esc 关闭由 keyPressEvent 处理——基座是 QWidget 而非 QDialog）
        QShortcut(QKeySequence('S'), self, activated=self._save)
        QShortcut(QKeySequence('F'), self, activated=self._refresh)
        QShortcut(QKeySequence('+'), self, activated=lambda: self._zoom(1.25))
        QShortcut(QKeySequence('='), self, activated=lambda: self._zoom(1.25))
        QShortcut(QKeySequence('-'), self, activated=lambda: self._zoom(1 / 1.25))
        QShortcut(QKeySequence('R'), self, activated=self._reset)

        self.layout().activate()
        self.setFixedSize(self.sizeHint())   # 窗口固定：不随缩放变化
        self.setWindowIcon(IMGUI.BB_ICO.icon())   # 与主窗口一致的图标
        self._center_to_screen()

        # 背景与标题文字走 qss（image_preview_window.qss，apply 注册后随主题自动重载）；
        # 标题栏按钮色是 qframelesswindow API，仍手动切换
        StyleSheet.IMAGE_PREVIEW_WINDOW.apply(self)
        self._apply_theme()
        qconfig.themeChanged.connect(self._apply_theme)

    def _center_to_screen(self):
        """居中到激活窗口所在屏幕（无激活窗口时回退主屏），避免默认出现在角落"""
        screen = None
        active = QApplication.activeWindow()
        if active is not None:
            screen = active.screen()
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else None
        if avail is None:
            return
        self.move(avail.center().x() - self.width() // 2,
                  avail.center().y() - self.height() // 2)

    def _calc_fit_scale(self, image):
        """初始缩放：完整显示在屏幕可用区域内（不超过 100%，不放大）"""
        h, w = image.shape[:2]
        screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else None
        avail_w = (avail.width() - 120) if avail else 1200
        avail_h = (avail.height() - 260) if avail else 700
        return max(0.2, min(1.0, avail_w / w, avail_h / h))

    def _apply_theme(self):
        """标题栏按钮颜色随应用明暗主题切换（窗口背景/标题文字走 qss：
        image_preview_window.qss，apply 注册后主题切换自动重载）"""
        dark = isDarkTheme()
        color = QColor(255, 255, 255) if dark else QColor(0, 0, 0)
        for btn in (self.titleBar.minBtn, self.titleBar.maxBtn, self.titleBar.closeBtn):
            try:
                btn.setNormalColor(color)
                btn.setHoverColor(color)
                btn.setPressedColor(color)
            except Exception as exc:
                logger.debug(f'标题栏按钮配色失败: {exc}')

    def _handle_click(self, x, y):
        """右键拾取：窗口内回显坐标（含相对比例），并回调外部（写日志）"""
        w, h = self.view.image_size
        rel_x, rel_y = x / w, y / h
        self.coordLabel.setText(self.tr('坐标 ({x}, {y}) · 相对 ({rx:.4f}, {ry:.4f})')
                                .format(x=x, y=y, rx=rel_x, ry=rel_y))
        if self._on_click is not None:
            self._on_click(x, y)

    def _save(self):
        if self._on_save is not None:
            self._on_save()

    def _refresh(self):
        if self._on_refresh is None:
            return
        img = self._on_refresh()
        if img is not None:
            self.view.set_source(img)

    def _toggle_top(self):
        """切换窗口置顶（保持无边框标志，重设 flags 后需重新 show）"""
        on = not (self.windowFlags() & Qt.WindowStaysOnTopHint)
        flags = (self.windowFlags() & ~Qt.WindowStaysOnTopHint) | Qt.FramelessWindowHint
        if on:
            flags |= Qt.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.pinBtn.setIcon(FIF.UNPIN.icon() if on else FIF.PIN.icon())
        self.show()

    def _zoom(self, factor, anchor=None):
        # 乘法缩放：大倍率下步进成比例（0.2 加法步进到像素级要上百次）
        self._scale = max(self._min_scale, min(self._max_scale, self._scale * factor))
        self._apply_zoom(anchor)

    def _reset(self):
        self._scale = self._fit_scale
        self._apply_zoom()

    def _apply_zoom(self, anchor=None):
        self.view.set_zoom(self._scale, anchor)
        self.zoomLabel.setText(f'{int(round(self._scale * 100))}%')

    def wheelEvent(self, e):
        # 窗口内（工具行/边距）滚轮统一缩放并消费，不透传下层页面滚动
        self._zoom(1.25 if e.angleDelta().y() > 0 else 1 / 1.25)
        e.accept()

    def _on_wheel(self, factor, anchor=None):
        """_ImageView 的滚轮缩放回调（anchor=鼠标在画板内的位置）"""
        self._zoom(factor, anchor)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:   # 基座是 QWidget（非 QDialog），Esc 手动关闭
            self.close()
        super().keyPressEvent(e)

    def closeEvent(self, e):
        try:
            qconfig.themeChanged.disconnect(self._apply_theme)
        except Exception as exc:
            logger.debug(f'themeChanged 断开失败（可能未连接）: {exc}')
        super().closeEvent(e)


def open_image_preview(image, title='Screenshot', on_save=None, on_refresh=None, on_click=None):
    """打开非模态预览窗口（立即返回，不阻塞调用方）；重复打开会替换旧窗口"""
    global _active_preview
    dlg = ImagePreviewWindow(image, title=title, on_save=on_save,
                             on_refresh=on_refresh, on_click=on_click)
    _active_preview = dlg   # 持引用防回收
    dlg.show()
    dlg.raise_()
    dlg.activateWindow()
    return dlg
