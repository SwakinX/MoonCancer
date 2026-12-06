# coding: utf-8
"""页面4：代码片段测试 —— 编辑并运行自定义脚本逻辑，注入脚本上下文
附：按类分组的方法列表(搜索/折叠/双击插入)与编辑器类名属性提示(点号补全)"""
import inspect
import json
import os
import re
import sys
import threading
import time
import traceback

from PySide6.QtCore import Qt, Signal, QTimer, QStringListModel
from PySide6.QtGui import (QFont, QSyntaxHighlighter, QTextCharFormat, QColor,
                           QShortcut, QKeySequence)
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QVBoxLayout, QPlainTextEdit,
                               QInputDialog, QTreeWidget, QTreeWidgetItem, QLabel,
                               QCompleter)
from qfluentwidgets import (BodyLabel, StrongBodyLabel, PushButton, PrimaryPushButton,
                            TextBrowser, CardWidget, InfoBar, LineEdit)

from devTools.test_gui.components import FilterComboBox, make_splitter
from devTools.test_gui.context import TestContext

SNIPPETS_DIR = os.path.dirname(os.path.abspath(__file__))
HISTORY_PATH = os.path.join(SNIPPETS_DIR, 'snippet_history.json')

BUILTIN_SNIPPETS = [
    ('示例-截图并保存', "d = Detect()\nprint('画面尺寸:', d.im.shape)\nprint('已保存:', d.save('TestGUI'))"),
    ('示例-找模板并点击', "d = Detect()\npos = d._find(IMG.IMG_CN.value.MENU)\nprint('MENU 位置:', pos)\nif pos and device:\n    device.touch(pos)\n    print('已点击')"),
    ('示例-OCR 读数值', "d = Detect()\nprint('QP:', d.getQP())\nprint('AP:', d.getCurrentAP())\nprint('回合:', d.getTurn())"),
    ('示例-枚举界面判定', "d = Detect()\nfor n in sorted(dir(d)):\n    if n.startswith('is'):\n        try:\n            print(n, '=', getattr(d, n)())\n        except Exception as e:\n            print(n, '错误', e)"),
    ('示例-等待画面出现', "import time\nd = Detect()\nfor i in range(20):\n    pos = d._find(IMG.IMG_CN.value.NEXT)\n    if pos:\n        print('找到 NEXT:', pos)\n        break\n    print(f'等待中... {i}')\n    time.sleep(0.5)"),
]

KEYWORDS = ['False', 'None', 'True', 'and', 'as', 'assert', 'async', 'await', 'break',
            'class', 'continue', 'def', 'del', 'elif', 'else', 'except', 'finally',
            'for', 'from', 'global', 'if', 'import', 'in', 'is', 'lambda', 'nonlocal',
            'not', 'or', 'pass', 'raise', 'return', 'try', 'while', 'with', 'yield',
            'match', 'case']

# 第三方库常用成员(仅列常用；脚本自身的对象列全部)
THIRD_PARTY = [
    ('np (numpy 常用)', 'np', [
        'array', 'zeros', 'ones', 'full', 'arange', 'linspace', 'reshape', 'concatenate',
        'mean', 'sum', 'max', 'min', 'where', 'abs', 'uint8', 'int32', 'float32']),
    ('cv2 (OpenCV 常用)', 'cv2', [
        'imread', 'imwrite', 'imshow', 'waitKey', 'destroyAllWindows', 'rectangle',
        'circle', 'putText', 'cvtColor', 'resize', 'matchTemplate', 'minMaxLoc',
        'threshold', 'GaussianBlur', 'Canny', 'flip', 'COLOR_BGR2RGB', 'COLOR_BGR2GRAY',
        'COLOR_BGR2HSV', 'TM_SQDIFF_NORMED']),
    ('time (常用)', 'time', ['time', 'sleep', 'strftime', 'perf_counter', 'localtime']),
]


class PyHighlighter(QSyntaxHighlighter):
    """极简 Python 语法高亮"""

    def __init__(self, doc):
        super().__init__(doc)
        self.kw_fmt = QTextCharFormat()
        self.kw_fmt.setForeground(QColor(86, 156, 214))
        self.kw_fmt.setFontWeight(QFont.Weight.Bold)
        self.str_fmt = QTextCharFormat()
        self.str_fmt.setForeground(QColor(206, 145, 120))
        self.comment_fmt = QTextCharFormat()
        self.comment_fmt.setForeground(QColor(106, 153, 85))
        self.num_fmt = QTextCharFormat()
        self.num_fmt.setForeground(QColor(181, 206, 168))

    def highlightBlock(self, text):
        # 字符串(简化：不处理跨行)
        for pattern, fmt in (
                (r"'[^'\n]*'|\"[^\"\n]*\"", self.str_fmt),
                (r"#[^\n]*", self.comment_fmt),
                (r"\b\d+\.?\d*\b", self.num_fmt),
        ):
            for m in re.finditer(pattern, text):
                self.setFormat(m.start(), m.end() - m.start(), fmt)
        for kw in KEYWORDS:
            for m in re.finditer(rf'\b{kw}\b', text):
                self.setFormat(m.start(), len(kw), self.kw_fmt)


class SnippetPage(QWidget):
    _output = Signal(str)
    _run_state = Signal(bool)

    def __init__(self, ctx: TestContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName('snippetPage')
        self._running = False
        self._history = self._load_history()
        self._last_ns = None            # 最近一次运行/补全用的命名空间
        self._ns_lock = threading.Lock()

        root = make_splitter(Qt.Orientation.Horizontal)
        root.setStretchFactor(0, 0)
        root.setStretchFactor(1, 1)
        root.setSizes([320, 1000])
        page_layout = QHBoxLayout(self)
        page_layout.setContentsMargins(12, 12, 12, 12)
        page_layout.addWidget(root)

        # ============ 工具栏 + 编辑器 + 输出（splitter 右列）============
        left = QWidget()
        lay = QVBoxLayout(left)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        # --- 工具栏 ---
        bar = CardWidget(self)
        b = QHBoxLayout(bar)
        b.setContentsMargins(14, 10, 14, 10)
        b.setSpacing(8)
        b.addWidget(BodyLabel('片段'))
        self.snippet_combo = FilterComboBox(bar)
        self._reload_snippets()
        self.snippet_combo.currentTextChanged.connect(self._on_snippet_selected)
        b.addWidget(self.snippet_combo, 1)
        self.btn_save = PushButton('保存为片段', bar)
        self.btn_save.clicked.connect(self._save_snippet)
        b.addWidget(self.btn_save)
        self.btn_del = PushButton('删除', bar)
        self.btn_del.setToolTip('删除当前选中的自定义片段(内置示例不可删)')
        self.btn_del.clicked.connect(self._delete_snippet)
        b.addWidget(self.btn_del)
        self.btn_run = PrimaryPushButton('运行 (Ctrl+R)', bar)
        self.btn_run.clicked.connect(self._run)
        b.addWidget(self.btn_run)
        self.btn_stop = PushButton('停止', bar)
        self.btn_stop.setToolTip('调用 schedule.stop() 中断脚本逻辑')
        self.btn_stop.clicked.connect(self._stop)
        b.addWidget(self.btn_stop)
        lay.addWidget(bar)

        # --- 编辑器 ---
        editor_card = CardWidget(self)
        e = QVBoxLayout(editor_card)
        e.setContentsMargins(8, 8, 8, 8)
        self.editor = QPlainTextEdit(editor_card)
        font = QFont('Consolas', 11)
        self.editor.setFont(font)
        self.editor.setTabStopDistance(40)
        self.editor.setPlainText(
            "# 在此处编写测试代码，可用: device / Detect / XDetectBase / ocr / IMG / cfg\n"
            "# schedule / KEYMAP / np / cv2 / time / print(输出到下方面板)\n"
            "d = Detect()\nprint('画面尺寸:', d.im.shape)\n")
        self._highlighter = PyHighlighter(self.editor.document())
        e.addWidget(self.editor)
        # 类名属性提示行
        self.hint_label = QLabel('提示: 输入 d. / ocr. / np. 弹出属性补全；右侧方法列表双击插入')
        self.hint_label.setFont(QFont('Microsoft YaHei', 8))
        self.hint_label.setStyleSheet('color: #888;')
        e.addWidget(self.hint_label)

        # --- 输出 ---
        out_card = CardWidget(self)
        o = QVBoxLayout(out_card)
        o.setContentsMargins(8, 8, 8, 8)
        head = QHBoxLayout()
        head.addWidget(StrongBodyLabel('输出'))
        head.addStretch(1)
        self.btn_clear = PushButton('清空', out_card)
        self.btn_clear.clicked.connect(lambda: self.output.clear())
        head.addWidget(self.btn_clear)
        o.addLayout(head)
        self.output = TextBrowser(out_card)
        self.output.setFont(font)
        self.output.setMinimumHeight(100)
        o.addWidget(self.output)

        # 编辑器/输出 纵向分割(可拖动)
        vsplitter = make_splitter(Qt.Orientation.Vertical)
        vsplitter.addWidget(editor_card)
        vsplitter.addWidget(out_card)
        vsplitter.setStretchFactor(0, 1)
        vsplitter.setStretchFactor(1, 1)
        vsplitter.setSizes([480, 260])
        lay.addWidget(vsplitter, 1)

        # ============ 左列：方法列表 ============
        panel = QWidget()
        panel.setMinimumWidth(240)
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(6)
        pl.addWidget(StrongBodyLabel('方法列表'))
        self.search_edit = LineEdit(panel)
        self.search_edit.setPlaceholderText('搜索方法/对象...')
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._filter_tree)
        pl.addWidget(self.search_edit)
        self.tree = QTreeWidget(panel)
        self.tree.setHeaderHidden(True)
        self.tree.setUniformRowHeights(True)
        self.tree.itemDoubleClicked.connect(self._insert_member)
        pl.addWidget(self.tree, 1)
        tip = QLabel('双击插入到光标处\n脚本对象列全部成员\n第三方库只列常用')
        tip.setFont(QFont('Microsoft YaHei', 8))
        tip.setStyleSheet('color: #888;')
        pl.addWidget(tip)
        root.addWidget(panel)

        # ============ 右列：编辑器 + 输出 ============
        root.addWidget(left)

        # 编辑器属性补全
        self._completer_model = QStringListModel(self)
        self._completer = QCompleter(self._completer_model, self)
        self._completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self._completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self._completer.setWidget(self.editor)
        self._completer.activated.connect(self._insert_completion)
        self.editor.textChanged.connect(self._on_text_changed)
        self.editor.cursorPositionChanged.connect(self._update_hint)

        self._output.connect(self._append_output)
        self._run_state.connect(self._on_run_state)
        sc = QShortcut(QKeySequence('Ctrl+R'), self)
        sc.activated.connect(self._run)
        self._on_snippet_selected(self.snippet_combo.currentText())
        QTimer.singleShot(200, self._populate_tree)

    # ================= 方法列表 =================
    def _member_map(self, obj, include_underscore=False):
        """对象的公开成员: {名称: 插入文本}，可调用加括号"""
        out = {}
        for n in dir(obj):
            if n.startswith('_') and not include_underscore:
                continue
            try:
                attr = getattr(obj, n)
                callable_ = callable(attr)
            except Exception:
                continue
            out[n] = n + '()' if callable_ else n
        return out

    def _populate_tree(self):
        try:
            groups = self._build_member_groups()
        except Exception as e:
            self.ctx.log(f'方法列表构建失败: {e!r}')
            return
        self.tree.clear()
        for group_name, members in groups:
            top = QTreeWidgetItem([group_name])
            top.setFont(0, QFont('Microsoft YaHei', 9, QFont.Weight.Bold))
            for name, insert_text, tip in members:
                child = QTreeWidgetItem([name])
                child.setToolTip(0, tip)
                child.setData(0, Qt.ItemDataRole.UserRole, insert_text)
                top.addChild(child)
            self.tree.addTopLevelItem(top)
        self.tree.expandAll()
        self._filter_tree(self.search_edit.text())

    def _build_member_groups(self):
        """(组名, [(显示名, 插入文本, 提示)])；脚本对象列全部，第三方只列常用"""
        groups = []

        def sig_tip(func):
            try:
                sig = str(inspect.signature(func))
                doc = (inspect.getdoc(func) or '').split('\n')[0]
                return f'{sig}  {doc}'[:120]
            except (TypeError, ValueError):
                return ''

        # --- Detect() 识别实例(含模板下划线方法) ---
        import scripts.detect.detector as fd
        base = fd.XDetectBase
        mem = self._member_map(base, include_underscore=True)
        members = []
        for n, t in sorted(mem.items()):
            attr = getattr(base, n, None)
            members.append((n, t, sig_tip(attr) if callable(attr) else ''))
        groups.append(('Detect() 识别实例', members))

        # --- device 设备 ---
        from scripts.device.controller import Device
        mem = self._member_map(Device)
        members = [(n, f'device.{t}', sig_tip(getattr(Device, n, None)))
                   for n, t in sorted(mem.items())]
        groups.append(('device 设备', members))

        # --- ocr OCR(脚本对象列全部) ---
        from scripts.detect.ocr import Ocr
        mem = self._member_map(Ocr)
        members = [(n, f'ocr.{t}', sig_tip(getattr(Ocr, n, None)))
                   for n, t in sorted(mem.items())]
        groups.append(('ocr OCR', members))

        # --- schedule 调度 ---
        from scripts.task.schedule import Schedule
        mem = self._member_map(Schedule)
        members = [(n, f'schedule.{t}', '') for n, t in sorted(mem.items())]
        groups.append(('schedule 调度', members))

        # --- cfg / cfgGUI 配置 ---
        from common.config import cfg, cfgGUI
        for label, obj, prefix in (('cfg 配置', cfg, 'cfg'), ('cfgGUI 界面配置', cfgGUI, 'cfgGUI')):
            mem = self._member_map(obj)
            members = [(n, f'{prefix}.{t}', '') for n, t in sorted(mem.items())]
            groups.append((label, members))

        # --- 第三方库(只列常用) ---
        for label, prefix, names in THIRD_PARTY:
            members = [(n, f'{prefix}.{n}(', '') for n in names]
            groups.append((label, members))

        # --- 常用对象 ---
        simple = [('KEYMAP', 'KEYMAP'), ('IMG', 'IMG'), ('fuse', 'fuse'),
                  ('cfgGUI', 'cfgGUI'), ('ScriptStop', 'ScriptStop')]
        groups.append(('常用对象', [(n, t, '') for n, t in simple]))
        return groups

    def _filter_tree(self, text):
        text = (text or '').lower()
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            group_match = text in top.text(0).lower()
            child_visible = 0
            for j in range(top.childCount()):
                child = top.child(j)
                match = group_match or text in child.text(0).lower()
                child.setHidden(not match)
                child_visible += match
            top.setHidden(child_visible == 0 and not group_match)
            if text:
                top.setExpanded(True)
            else:
                top.setExpanded(False)

    def _insert_member(self, item, column=0):
        text = item.data(0, Qt.ItemDataRole.UserRole)
        if text:
            self.editor.textCursor().insertText(text)
            self.editor.setFocus()

    # ================= 编辑器辅助(类名属性提示/补全) =================
    def _get_ns(self):
        with self._ns_lock:
            if self._last_ns is None:
                self._last_ns = self._build_namespace()
            return self._last_ns

    def _resolve_expr(self, expr):
        """把 d / ocr / d.im 等纯属性链解析为对象(不执行调用)"""
        ns = self._get_ns()
        parts = expr.split('.')
        root = ns.get(parts[0])
        if root is None:
            return None
        obj = root
        for part in parts[1:]:
            try:
                obj = getattr(obj, part)
            except Exception:
                return None
        return obj

    def _completions_for(self, expr):
        base, _, partial = expr.rpartition('.')
        names = set()
        if not base:
            ns = self._get_ns()
            names.update(k for k, v in ns.items() if not k.startswith('_'))
        else:
            obj = self._resolve_expr(base)
            if obj is not None:
                for m in dir(obj):
                    if m.startswith('_'):
                        continue
                    try:
                        callable_ = callable(getattr(obj, m))
                    except Exception:
                        callable_ = False
                    names.add(m + '(' if callable_ else m)
        low = partial.lower()
        return sorted(n for n in names if low in n.lower())

    def _update_hint(self):
        """光标处标识符的类名属性提示"""
        cursor = self.editor.textCursor()
        text = self.editor.toPlainText()[:cursor.position()]
        m = re.search(r'([A-Za-z_][\w]*(?:\.[A-Za-z_]\w*)*)$', text)
        expr = m.group(1) if m else ''
        if not expr:
            return
        obj = self._resolve_expr(expr)
        if obj is not None:
            doc = (inspect.getdoc(obj) or '').split('\n')[0]
            self.hint_label.setText(f'{expr} → {type(obj).__name__}  {doc}'[:160])
        else:
            self.hint_label.setText(f'{expr} → ?')

    def _on_text_changed(self):
        """输入时：刷新类型提示 + 点号属性补全"""
        self._update_hint()
        cursor = self.editor.textCursor()
        text = self.editor.toPlainText()[:cursor.position()]
        m = re.search(r'([A-Za-z_][\w]*(?:\.[A-Za-z_]\w*)*)$', text)
        expr = m.group(1) if m else ''
        partial = expr.rpartition('.')[2] if expr else ''
        if not expr or '.' not in expr:
            self._completer.popup().hide()
            return
        names = self._completions_for(expr)
        if not names:
            self._completer.popup().hide()
            return
        self._completer_model.setStringList(names)
        self._completer.setCompletionPrefix(partial)
        cr = self.editor.cursorRect()
        cr.setWidth(self._completer.popup().sizeHintForColumn(0) + 30)
        self._completer.complete(cr)

    def _insert_completion(self, completion):
        cursor = self.editor.textCursor()
        pos = cursor.position()
        text = self.editor.toPlainText()[:pos]
        m = re.search(r'([A-Za-z_]\w*)$', text)
        if m:
            cursor.setPosition(pos - len(m.group(1)))
            cursor.setPosition(pos, cursor.MoveMode.KeepAnchor)
            cursor.removeSelectedText()
        cursor.insertText(completion)
        self._completer.popup().hide()
        self.editor.setFocus()

    # ---------------- 片段管理 ----------------
    def _reload_snippets(self):
        names = [n for n, _ in BUILTIN_SNIPPETS] + [h['name'] for h in self._history]
        payloads = {}
        for n, code in BUILTIN_SNIPPETS:
            payloads[n] = ('builtin', code)
        for h in self._history:
            payloads[h['name']] = ('custom', h['code'])
        current = self.snippet_combo.currentText()
        self.snippet_combo.set_items(names, payloads)
        if current and current in payloads:
            self.snippet_combo.setText(current)

    def _on_snippet_selected(self, text):
        payload = self.snippet_combo.current_payload()
        if payload:
            _, code = payload
            self.editor.setPlainText(code)

    def _save_snippet(self):
        code = self.editor.toPlainText()
        if not code.strip():
            InfoBar.warning('内容为空', '请先编写代码', duration=1500, parent=self)
            return
        name, ok = QInputDialog.getText(self, '保存片段', '片段名称:')
        if not ok or not name.strip():
            return
        name = name.strip()
        self._history = [h for h in self._history if h['name'] != name]
        self._history.insert(0, {'name': name, 'code': code})
        self._history = self._history[:30]
        self._save_history()
        self._reload_snippets()
        self.snippet_combo.setText(name)
        InfoBar.success('已保存', name, duration=1500, parent=self)

    def _delete_snippet(self):
        name = self.snippet_combo.currentText()
        payload = self.snippet_combo.current_payload()
        if not payload or payload[0] != 'custom':
            InfoBar.warning('无法删除', '只能删除自定义片段', duration=1500, parent=self)
            return
        self._history = [h for h in self._history if h['name'] != name]
        self._save_history()
        self._reload_snippets()

    def _load_history(self):
        try:
            with open(HISTORY_PATH, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return []

    def _save_history(self):
        try:
            with open(HISTORY_PATH, 'w', encoding='utf-8') as f:
                json.dump(self._history, f, ensure_ascii=False, indent=1)
        except Exception as e:
            self.ctx.log(f'保存片段历史失败: {e!r}')

    # ---------------- 运行 ----------------
    def _build_namespace(self):
        import numpy as np
        import cv2
        import common.config as cfg_mod
        import common.image as img_mod
        import scripts.detect.detector as fd
        import scripts.detect.ocr as ocr_mod
        import common.const as const_mod
        import scripts.task.schedule as sch_mod
        import scripts.battle.fuse as fuse_mod

        # Detect()/XDetect() 走 make_detect：自动注入截图源/自动截帧/按地区选择实现，
        # 未连接时给出可读错误(而不是 KeyError('') / NoneType)
        def _create(cls_name):
            def _make(*args, **kwargs):
                return self.ctx.make_detect(cls_name, *args, **kwargs)
            return _make

        out = {'print': lambda *a, sep=' ', **kw: self._output.emit(sep.join(str(i) for i in a))}
        out.update(dict(
            device=self.ctx.device,
            ctx=self.ctx,
            Detect=_create('XDetect'),
            XDetect=_create('XDetect'),
            XDetectBase=fd.XDetectBase,
            XDetectCN=getattr(fd, 'XDetectCN', None),
            XDetectJP=getattr(fd, 'XDetectJP', None),
            ocr=ocr_mod.ocr,
            IMG=img_mod.IMG,
            cfg=cfg_mod.cfg,
            cfgGUI=cfg_mod.cfgGUI,
            KEYMAP=getattr(const_mod, 'KEYMAP', {}),
            REGION=getattr(const_mod, 'REGION', ()),
            SIMULATORS=getattr(const_mod, 'SIMULATORS', {}),
            schedule=sch_mod.schedule,
            ScriptStop=sch_mod.ScriptStop,
            fuse=fuse_mod.fuse,
            np=np, cv2=cv2, time=time, sys=sys, os=os,
        ))
        return out

    def _run(self):
        if self._running:
            InfoBar.warning('正在运行', '请等待当前片段结束或点击停止', duration=1500, parent=self)
            return
        code = self.editor.toPlainText()
        try:
            compile(code, '<snippet>', 'exec')
        except SyntaxError as e:
            self._output.emit(f'语法错误: {e}')
            return
        self._running = True
        self._run_state.emit(True)
        self._output.emit(f'—— 运行 {time.strftime("%H:%M:%S")} ——')
        # 片段常用 OCR(getQP/getTurn/_ocrText...)：先确保引擎初始化，
        # 失败不阻断(片段可能不需要 OCR)，真正用到时再报具体错误
        try:
            self.ctx.ensure_ocr()
        except Exception as e:
            self._output.emit(f'OCR 引擎不可用: {e!r} (片段未用到 OCR 可忽略)')
        ns = self._build_namespace()
        self._last_ns = ns
        threading.Thread(target=self._worker, args=(code, ns), daemon=True,
                         name='TestGUISnippet').start()

    def _worker(self, code, ns):
        t0 = time.perf_counter()
        try:
            exec(code, ns)
            dt = (time.perf_counter() - t0) * 1000
            self._output.emit(f'—— 完成 ({dt:.0f} ms) ——')
        except Exception as e:
            dt = (time.perf_counter() - t0) * 1000
            if type(e).__name__ == 'ScriptStop':
                self._output.emit(f'—— 已停止: {e} ({dt:.0f} ms) ——')
            else:
                self._output.emit(f'—— 异常 ({dt:.0f} ms) ——')
                self._output.emit(traceback.format_exc(limit=8))
                self.ctx.alert('error', '片段运行异常', repr(e))
        finally:
            try:
                # 未绑定线程的停止态在全局 ui_schedule 上（reset 不清停止态）：
                # "停止"残留的 cancelled 会让下一次运行立即抛 ScriptStop，续发恢复
                from scripts.task.schedule import ui_schedule
                if ui_schedule.is_cancelled():
                    ui_schedule.new_token()
            except Exception:
                pass
            self._run_state.emit(False)

    def _stop(self):
        try:
            from scripts.task.schedule import schedule
            schedule.stop('用户停止(代码片段页)')
            self._output.emit('已请求停止(等待脚本逻辑进入下一个 schedule 检查点)')
        except Exception as e:
            self._output.emit(f'停止失败: {e!r}')

    def _on_run_state(self, running):
        self._running = running
        self.btn_run.setEnabled(not running)
        self.btn_run.setText('运行中...' if running else '运行 (Ctrl+R)')

    def _append_output(self, text):
        self.output.append(str(text))
