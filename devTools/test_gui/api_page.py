# coding: utf-8
"""页面6：API 工具 —— MoonCancer.api 注册表驱动的能力验证面板（阶段 1 完成标志，
阶段 3 dsh 外部 agent 联调前的人肉调试面板）。

- 左侧工具树：api.list_tools() 按 scope 分组，显示名称 + desc；
- 右侧调用面板：配置方案下拉（默认 UI 当前配置）+ 按工具签名动态生成的参数表单
  （pos/begin/end 给 [0.5, 0.5] 样例、names 给谓词样例、key 用附录 A 别名下拉），
  高级模式可直接编辑 JSON kwargs；
- 执行 → api.invoke(name, cfg=选中配置, **kwargs)，后台线程运行；
- 结果：dict/list 归一化后格式化 JSON；bytes 按 PNG 写临时文件并用 ImageCanvas
  预览；ApiError 红色错误码 + message + detail（DEVICE_NOT_READY 附友好提示）。
"""
import ast
import html
import inspect
import json
import os
import tempfile
import threading
import time

import cv2
import numpy as np
from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QVBoxLayout, QGridLayout,
                               QPlainTextEdit, QTreeWidget, QTreeWidgetItem,
                               QStackedWidget)
from qfluentwidgets import (BodyLabel, StrongBodyLabel, PushButton, PrimaryPushButton,
                            CardWidget, InfoBar, CheckBox, LineEdit, SpinBox,
                            DoubleSpinBox, TextBrowser, ComboBox)

from api import KEY_ALIASES, ApiError, DEVICE_NOT_READY, TOOL_REGISTRY, invoke, list_tools
from common.config import cfgGUI, get_config_list
from devTools.test_gui.components import (FilterComboBox, ImageCanvas, make_left_panel,
                                          make_splitter)
from devTools.test_gui.context import TestContext

SCOPE_ORDER = ['observe', 'navigate', 'task']
SCOPE_LABELS = {'observe': '观察 observe（只读）', 'navigate': '导航动作 navigate（会操作模拟器）',
                'task': '任务 task'}
POS_PARAMS = ('pos', 'begin', 'end')       # 坐标参数：[0.5, 0.5] 样例
NAMES_SAMPLE = 'isMenu,isTurnBegin'        # query_state 谓词样例（附录 D 白名单内）
KEY_DEFAULT = 'ESC'                        # press 按键别名默认值（附录 A）


def _jsonify(v):
    """结果值归一化为可 JSON 序列化的对象（numpy/tuple/set 等先转换）"""
    if isinstance(v, dict):
        return {str(k): _jsonify(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set, frozenset)):
        return [_jsonify(x) for x in v]
    if isinstance(v, np.ndarray):
        return _jsonify(v.tolist())
    if isinstance(v, np.generic):
        return _jsonify(v.item())
    if isinstance(v, (bytes, bytearray)):
        try:
            return v.decode('utf-8')
        except UnicodeDecodeError:
            return f'<bytes {len(v)} B>'
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return repr(v)


class ApiParamForm(QWidget):
    """按 API 工具函数签名自动生成参数编辑行（跳过首参 ctx）

    - pos/begin/end  -> LineEdit 预填 [0.5, 0.5]（Python 字面量解析）
    - names          -> LineEdit 预填谓词样例（逗号分隔原样传给 invoke）
    - key            -> FilterComboBox 附录 A 别名下拉
    - bool/int/float/str -> 对应控件；无默认值的必填参数留空时报错
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(10)
        self._grid.setVerticalSpacing(5)
        self._grid.setColumnStretch(1, 1)
        self._grid.setColumnMinimumWidth(0, 76)
        self._rows = {}
        self._required = set()   # 无默认值的必填参数
        self._tool = None

    def set_tool(self, name):
        """按注册表工具名重建表单；name 无效时清空"""
        td = TOOL_REGISTRY.get(name)
        self._tool = td
        self._rows = {}
        self._required = set()
        while self._grid.count():
            item = self._grid.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        if td is None:
            return
        sig = inspect.signature(td.fn)
        row = 0
        for pname, param in sig.parameters.items():
            if pname == 'ctx' or param.kind in (
                    inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
                continue
            if param.default is inspect.Parameter.empty:
                self._required.add(pname)
            widget, kind = self._make_editor(pname, param)
            self._grid.addWidget(BodyLabel(pname, self), row, 0)
            self._grid.addWidget(widget, row, 1)
            self._rows[pname] = (kind, widget)
            row += 1

    def _make_editor(self, name, param):
        default = param.default if param.default is not inspect.Parameter.empty else None
        if name in POS_PARAMS:
            edit = LineEdit(self)
            edit.setText('[0.5, 0.5]')
            edit.setToolTip('相对坐标 [x, y]，取值 0~1（契约 §1.3）')
            return edit, 'pos'
        if name == 'names':
            edit = LineEdit(self)
            edit.setText(NAMES_SAMPLE)
            edit.setToolTip('逗号分隔的谓词名（只读白名单见接口契约附录 D）')
            return edit, 'names'
        if name == 'key':
            combo = FilterComboBox(self)
            combo.set_items(sorted(KEY_ALIASES))
            combo.setText(KEY_DEFAULT)
            combo.setToolTip('按键别名（接口契约附录 A）：F1~F10 编队、1~8 选卡、'
                             'QWER 御主技能、ESC/SPACE/BACK、方向键、NUM4~9 选敌人等')
            return combo, 'key'
        if isinstance(default, bool):
            w = CheckBox(self)
            w.setChecked(bool(default))
            return w, 'bool'
        if isinstance(default, int) and not isinstance(default, bool):
            w = SpinBox(self)
            w.setRange(0, 10 ** 6)
            w.setValue(default)
            return w, 'int'
        if isinstance(default, float):
            w = DoubleSpinBox(self)
            w.setRange(0, 1e6)
            w.setDecimals(2)
            w.setValue(default)
            return w, 'float'
        if isinstance(default, str):
            edit = LineEdit(self)
            edit.setText(default)
            return edit, 'str'
        # 无默认值或默认 None（source 等）：文本输入，空值按可选跳过
        edit = LineEdit(self)
        if name in self._required:
            edit.setPlaceholderText('必填，如 组/名: base/MENU' if name == 'ref'
                                    else '必填参数')
        elif default is None:
            edit.setPlaceholderText('留空=省略该参数')
        return edit, 'text'

    def get_kwargs(self):
        """收集全部参数，返回 kwargs 字典；解析失败抛 ValueError"""
        out = {}
        for name, (kind, w) in self._rows.items():
            if kind in ('bool', 'int', 'float'):
                out[name] = (w.isChecked() if kind == 'bool' else w.value())
                continue
            txt = w.text().strip()
            if txt == '':
                if name in self._required:
                    raise ValueError(f'必填参数 {name} 未填写')
                continue      # 可选参数留空 -> 省略（用 invoke 侧默认值）
            if kind == 'pos':
                try:
                    val = ast.literal_eval(txt)
                except (ValueError, SyntaxError):
                    raise ValueError(f'参数 {name} 的值 {txt!r} 不是有效的 Python 字面量'
                                     '（坐标形如 [0.5, 0.5]）')
                if not (isinstance(val, (list, tuple)) and len(val) == 2
                        and all(isinstance(v, (int, float)) for v in val)):
                    raise ValueError(f'参数 {name} 需为 [x, y] 二元坐标: {txt!r}')
                out[name] = list(val)
            elif kind == 'key':
                out[name] = txt.upper() if txt.upper() in KEY_ALIASES else txt
            else:             # names / str / text：原样传字符串
                out[name] = w.text() if kind == 'str' else txt
        return out


class ApiPage(QWidget):
    _done = Signal(int, str, bool, object, object)   # seq, 工具名, 是否成功, 结果, 异常
    RUN_TIMEOUT_MS = 60000   # 超时看门狗：被动连接/识别较慢；超时后恢复按钮，线程继续

    def __init__(self, ctx: TestContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName('apiPage')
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
        splitter.setSizes([400, 960])
        root.addWidget(splitter)

        self._done.connect(self._on_done)
        self._populate_tree()
        self._select_default_tool()

    # ------------------------------------------------------------------
    def _init_left(self):
        left = QWidget()
        lay = QVBoxLayout(left)
        lay.setContentsMargins(0, 8, 10, 16)
        lay.setSpacing(8)

        tree_card = CardWidget(left)
        t = QVBoxLayout(tree_card)
        t.setContentsMargins(14, 10, 14, 10)
        t.setSpacing(6)
        t.addWidget(StrongBodyLabel('工具树 (api.list_tools)'))
        self.tree = QTreeWidget(tree_card)
        self.tree.setHeaderHidden(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setColumnCount(2)
        self.tree.setColumnWidth(0, 150)
        self.tree.itemSelectionChanged.connect(self._on_tool_selected)
        t.addWidget(self.tree, 1)
        tip = BodyLabel('按 scope 分组：observe=只读观察，navigate=点击/滑动/按键'
                        '（会实际操作模拟器），task=任务查询与停止')
        tip.setWordWrap(True)
        tip.setStyleSheet('color: #888;')
        t.addWidget(tip)
        lay.addWidget(tree_card, 1)

        self._left_scroll = make_left_panel(left, 380)

    def _init_right(self):
        self._right_frame = QWidget()
        right = QVBoxLayout(self._right_frame)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)

        # --- 调用面板 ---
        call_card = CardWidget(self._right_frame)
        c = QVBoxLayout(call_card)
        c.setContentsMargins(14, 10, 14, 10)
        c.setSpacing(6)
        crow = QHBoxLayout()
        crow.addWidget(StrongBodyLabel('调用'))
        self.tool_title = StrongBodyLabel('未选择工具', call_card)
        crow.addWidget(self.tool_title, 1)
        self.tool_meta = BodyLabel('', call_card)
        crow.addWidget(self.tool_meta)
        c.addLayout(crow)
        self.tool_desc = BodyLabel('', call_card)
        self.tool_desc.setWordWrap(True)
        c.addWidget(self.tool_desc)

        cfgrow = QHBoxLayout()
        cfgrow.addWidget(BodyLabel('配置'))
        self.config_combo = ComboBox(call_card)
        self.config_combo.addItems(get_config_list())
        self.config_combo.setCurrentText(str(cfgGUI.get(cfgGUI.currentCfg)))
        self.config_combo.setToolTip('传给 api.invoke 的 cfg 配置方案名；默认为 UI 当前配置')
        cfgrow.addWidget(self.config_combo, 1)
        self.advanced_box = CheckBox('高级模式 (JSON kwargs)', call_card)
        self.advanced_box.toggled.connect(self._on_advanced_toggled)
        cfgrow.addWidget(self.advanced_box)
        c.addLayout(cfgrow)

        self.form_stack = QStackedWidget(call_card)
        self.form = ApiParamForm(call_card)
        self.json_edit = QPlainTextEdit(call_card)
        self.json_edit.setFont(QFont('Consolas', 9))
        self.json_edit.setPlaceholderText('以 JSON 对象填写 kwargs，如:\n{"pos": [0.5, 0.5], "wait": 0}')
        self.form_stack.addWidget(self.form)
        self.form_stack.addWidget(self.json_edit)
        self.form_stack.setCurrentIndex(0)
        c.addWidget(self.form_stack)

        btnrow = QHBoxLayout()
        self.btn_run = PrimaryPushButton('执行', call_card)
        self.btn_run.clicked.connect(self._run)
        btnrow.addWidget(self.btn_run)
        btnrow.addStretch(1)
        self.result_hint = BodyLabel('动作类工具会实际操作模拟器；未连接设备时 observe/navigate '
                                     '返回 DEVICE_NOT_READY', call_card)
        btnrow.addWidget(self.result_hint, 1)
        c.addLayout(btnrow)

        # --- 结果面板 ---
        result_card = CardWidget(self._right_frame)
        r = QVBoxLayout(result_card)
        r.setContentsMargins(8, 8, 8, 8)
        r.setSpacing(6)
        head = QHBoxLayout()
        head.addWidget(StrongBodyLabel('结果'))
        head.addStretch(1)
        self.btn_clear = PushButton('清空', result_card)
        self.btn_clear.clicked.connect(lambda: self.result_browser.clear())
        head.addWidget(self.btn_clear)
        r.addLayout(head)
        inner = make_splitter(Qt.Orientation.Vertical)
        self.result_browser = TextBrowser(result_card)
        self.result_browser.setFont(QFont('Consolas', 9))
        inner.addWidget(self.result_browser)
        self.canvas = ImageCanvas(result_card)
        inner.addWidget(self.canvas)
        inner.setStretchFactor(0, 1)
        inner.setStretchFactor(1, 1)
        inner.setSizes([300, 320])
        r.addWidget(inner, 1)

        vsplitter = make_splitter(Qt.Orientation.Vertical)
        vsplitter.addWidget(call_card)
        vsplitter.addWidget(result_card)
        vsplitter.setStretchFactor(0, 0)
        vsplitter.setStretchFactor(1, 1)
        vsplitter.setSizes([420, 460])
        right.addWidget(vsplitter, 1)

    # ------------------------------------------------------------------
    def _populate_tree(self):
        """list_tools() 按 scope 分组填充工具树（名称 + desc 两列）"""
        grouped = {}
        for t in list_tools():
            grouped.setdefault(t['scope'], []).append(t)
        scopes = [s for s in SCOPE_ORDER if s in grouped] + \
            sorted(s for s in grouped if s not in SCOPE_ORDER)
        for scope in scopes:
            label = SCOPE_LABELS.get(scope, scope)
            top = QTreeWidgetItem([label, ''])
            top.setFirstColumnSpanned(True)
            self.tree.addTopLevelItem(top)
            for t in grouped[scope]:
                child = QTreeWidgetItem([t['name'], ('只读 ' if t['readonly'] else '动作 ') + t['desc']])
                child.setData(0, Qt.ItemDataRole.UserRole, t['name'])
                tip = (f"{t['name']}\nscope: {t['scope']}  readonly: {t['readonly']}  "
                       f"side_effect: {t['side_effect']}\n{t['desc']}")
                child.setToolTip(0, tip)
                child.setToolTip(1, tip)
                top.addChild(child)
        self.tree.expandAll()

    def _select_default_tool(self):
        """默认选中第一个 observe 工具（list_tools 按名称排序，screenshot 在前）"""
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if top.childCount():
                self.tree.setCurrentItem(top.child(0))
                return

    def _current_tool(self):
        item = self.tree.currentItem()
        if item is None:
            return None
        name = item.data(0, Qt.ItemDataRole.UserRole)
        return name if name in TOOL_REGISTRY else None

    def _on_tool_selected(self):
        name = self._current_tool()
        td = TOOL_REGISTRY.get(name) if name else None
        if td is None:
            self.tool_title.setText('未选择工具')
            self.tool_meta.setText('')
            self.tool_desc.setText('')
            self.form.set_tool(None)
            return
        self.tool_title.setText(name)
        self.tool_meta.setText(f"scope: {td.scope}  {'只读' if td.readonly else '有副作用'}")
        self.tool_desc.setText(td.desc)
        self.form.set_tool(name)
        self._sync_json_from_form()

    # ------------------------------------------------------------------
    def _on_advanced_toggled(self, on):
        """切换高级模式：进入时用当前表单参数预填 JSON 编辑器"""
        self.form_stack.setCurrentIndex(1 if on else 0)
        if on:
            self._sync_json_from_form()

    def _sync_json_from_form(self):
        try:
            kwargs = self.form.get_kwargs()
        except ValueError:
            kwargs = {}
        self.json_edit.setPlainText(json.dumps(_jsonify(kwargs), ensure_ascii=False, indent=2))

    def _collect_kwargs(self):
        """按模式收集 kwargs：高级模式解析 JSON（兼容 Python 字面量），否则读表单"""
        if not self.advanced_box.isChecked():
            return self.form.get_kwargs()
        txt = self.json_edit.toPlainText().strip()
        if not txt:
            return {}
        try:
            val = json.loads(txt)
        except ValueError:
            try:
                val = ast.literal_eval(txt)
            except (ValueError, SyntaxError):
                raise ValueError('JSON kwargs 解析失败，请检查语法（应为 JSON 对象，'
                                 '如 {"pos": [0.5, 0.5]}）')
        if not isinstance(val, dict):
            raise ValueError(f'kwargs 需为 JSON 对象(字典)，实际: {type(val).__name__}')
        return val

    # ---------------- 执行 ----------------
    def _run(self):
        if self._running:
            InfoBar.warning('正在运行', '上一次调用仍在后台执行(卡住时可点连接页"断开"中断)',
                            duration=2500, parent=self)
            return
        name = self._current_tool()
        if not name:
            InfoBar.warning('未选择工具', '请先在左侧工具树选择要调用的工具', duration=1500, parent=self)
            return
        try:
            kwargs = self._collect_kwargs()
        except ValueError as e:
            InfoBar.warning('参数无效', str(e), duration=4000, parent=self)
            return
        cfg = self.config_combo.currentText().strip() or None
        self._run_seq += 1
        seq = self._run_seq
        self._running = True
        self.btn_run.setEnabled(False)
        self.btn_run.setText('执行中...')
        threading.Thread(target=self._worker, args=(seq, name, cfg, kwargs), daemon=True,
                         name='TestGUIApiRun').start()
        # 超时看门狗：设备调用卡死时恢复按钮，后台线程继续执行(结果仍会输出)
        QTimer.singleShot(self.RUN_TIMEOUT_MS, lambda: self._run_watchdog(seq))

    def _run_watchdog(self, seq):
        if seq != self._run_seq or not self._running:
            return
        self._running = False
        self.btn_run.setEnabled(True)
        self.btn_run.setText('执行')
        InfoBar.warning('执行超时', '调用仍在后台执行(可能卡在设备调用上)。按钮已恢复，'
                        '完成后结果仍会输出到结果框', duration=6000, parent=self)

    def _worker(self, seq, name, cfg, kwargs):
        ok = False
        result = None
        err = None
        try:
            result = invoke(name, cfg=cfg, **kwargs)
            ok = True
        except Exception as e:      # invoke 只抛 ApiError，这里兜底保证按钮恢复
            err = e
        self._done.emit(seq, name, ok, result, err)

    def _on_done(self, seq, name, ok, result, err):
        self._running = False
        self.btn_run.setEnabled(True)
        self.btn_run.setText('执行')
        if ok:
            self._show_result(name, result)
        else:
            self._show_error(name, err)

    # ---------------- 结果展示 ----------------
    def _show_result(self, name, result):
        self.result_browser.setHtml('')
        if isinstance(result, (bytes, bytearray)):
            self._show_bytes_result(name, bytes(result))
            return
        header = f'{name}() ->  {type(result).__name__}'
        if isinstance(result, str):
            body = result
        else:
            body = json.dumps(_jsonify(result), ensure_ascii=False, indent=2)
        self.result_browser.setPlainText(f'{header}\n{body}')

    def _show_bytes_result(self, name, data):
        """PNG bytes：写临时文件给预览路径，解码成功则用画布回显缩略图"""
        path = os.path.join(tempfile.gettempdir(),
                            f'MCTestGUI_api_{name}_{int(time.time())}.png')
        try:
            with open(path, 'wb') as f:
                f.write(data)
        except OSError as e:
            self.result_browser.setPlainText(f'{name}() -> PNG bytes {len(data)} B\n'
                                             f'临时文件写入失败: {e!r}')
            return
        text = (f'{name}() -> PNG bytes {len(data)} B\n'
                f'预览已写入: {path}\n')
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if frame is not None:
            self.canvas.set_frame(frame, False)
            text += f'尺寸: {frame.shape[1]}x{frame.shape[0]} (画布可滚轮缩放)'
        else:
            text += '(内容不是可解码的 PNG，未更新画布)'
        self.result_browser.setPlainText(text)
        self.ctx.log(f'[api] {name} 结果已写入 {path}')

    def _show_error(self, name, err):
        """ApiError：红色错误码 + message + detail；设备类错误附友好提示"""
        self.result_browser.setHtml('')
        if not isinstance(err, ApiError):
            self.result_browser.setPlainText(f'{name} 执行异常: {err!r}')
            self.ctx.alert('error', f'API 调用失败: {name}', repr(err))
            return
        e = html.escape
        body = (f'<span style="color:#e74c3c"><b>[{e(err.code)}]</b> {e(err.message)}</span>')
        if err.detail is not None:
            detail = json.dumps(_jsonify(err.detail), ensure_ascii=False, default=repr)
            body += (f'<br><span style="color:#95a5a6">detail: '
                     f'{e(detail if len(detail) < 600 else detail[:600] + "...")}</span>')
        if err.code == DEVICE_NOT_READY:
            body += ('<br><span style="color:#f39c12">提示: 模拟器未连接：'
                     '先在设备连接页建立连接(被动连接不会拉起模拟器)</span>')
        self.result_browser.setHtml(body)
        self.ctx.log(f'[api] {name} 失败: {err}')
