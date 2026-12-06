# coding: utf-8
"""页面5：维护工具 —— 以 UI 方式执行 devTools 下的发布辅助脚本：
- generate_manifest.py  生成 assets 清单(manifest.json)
- generate_resource.py  生成并编译 Qt 资源(resource.qrc -> resource/resource.py)
- update_i18n.py        翻译文件管理(update/release/export/apply/init)
- update_version        同步版本号到 common/const.py 与 pyproject.toml

前三个为后台子进程执行(与命令行运行等价)，输出实时回显，结束弹结果提醒。"""
import os
import re
import subprocess
import sys
import threading
from datetime import datetime

from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QVBoxLayout, QGridLayout,
                               QPlainTextEdit)
from qfluentwidgets import (BodyLabel, StrongBodyLabel, PushButton, PrimaryPushButton,
                            CardWidget, InfoBar, CheckBox, LineEdit)

from devTools.test_gui.context import TestContext

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEVTOOLS = os.path.join(REPO_ROOT, 'devTools')
PYTHON = sys.executable


class ToolsPage(QWidget):
    _output = Signal(str)
    _done = Signal(str, bool)   # 工具名, 是否成功

    TOOLS = {
        'manifest': ('生成资源清单 manifest.json', 'generate_manifest.py'),
        'resource': ('生成并编译 Qt 资源 resource.py', 'generate_resource.py'),
        'i18n': ('翻译管理 update_i18n.py', 'update_i18n.py'),
    }

    def __init__(self, ctx: TestContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName('toolsPage')
        self._running = set()   # 运行中的工具 key

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(12)

        # ============ 左列：工具卡片 ============
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 8, 10, 16)
        ll.setSpacing(12)
        left.setMaximumWidth(560)

        # --- 资源清单 ---
        manifest_card = CardWidget(left)
        m = QGridLayout(manifest_card)
        m.setContentsMargins(14, 10, 14, 10)
        m.setHorizontalSpacing(8)
        m.setVerticalSpacing(6)
        m.addWidget(StrongBodyLabel('资源清单 (generate_manifest.py)'), 0, 0, 1, 3)
        m.addWidget(BodyLabel('扫描 assets/ 全部文件，生成 size+md5 清单 manifest.json'), 1, 0, 1, 3)
        m.addWidget(BodyLabel('版本号'), 2, 0)
        self.manifest_version = LineEdit(manifest_card)
        self.manifest_version.setText('1.0.0')
        self.manifest_version.setMaximumWidth(120)
        m.addWidget(self.manifest_version, 2, 1)
        self.btn_manifest = PrimaryPushButton('生成清单', manifest_card)
        self.btn_manifest.clicked.connect(self._run_manifest)
        m.addWidget(self.btn_manifest, 2, 2)
        ll.addWidget(manifest_card)

        # --- i18n ---
        i18n_card = CardWidget(left)
        t = QGridLayout(i18n_card)
        t.setContentsMargins(14, 10, 14, 10)
        t.setHorizontalSpacing(8)
        t.setVerticalSpacing(6)
        t.addWidget(StrongBodyLabel('翻译管理 (update_i18n.py)'), 0, 0, 1, 2)
        self.i18n_update = CheckBox('更新 .ts (从源码提取)', i18n_card)
        self.i18n_release = CheckBox('编译 .qm (发布翻译)', i18n_card)
        self.i18n_export = CheckBox('导出待翻译 JSON', i18n_card)
        self.i18n_export_all = CheckBox('导出全部翻译 JSON', i18n_card)
        self.i18n_apply = CheckBox('从 JSON 应用翻译', i18n_card)
        self.i18n_init = CheckBox('初始化 .ts 文件', i18n_card)
        for i, w in enumerate((self.i18n_update, self.i18n_release, self.i18n_export,
                               self.i18n_export_all, self.i18n_apply, self.i18n_init)):
            t.addWidget(w, 1 + i // 2, i % 2)
        self.btn_i18n = PrimaryPushButton('执行翻译任务', i18n_card)
        self.btn_i18n.clicked.connect(self._run_i18n)
        t.addWidget(self.btn_i18n, 4, 0, 1, 2)
        ll.addWidget(i18n_card)

        # --- Qt 资源 ---
        resource_card = CardWidget(left)
        r = QVBoxLayout(resource_card)
        r.setContentsMargins(14, 10, 14, 10)
        r.setSpacing(6)
        r.addWidget(StrongBodyLabel('Qt 资源 (generate_resource.py)'))
        r.addWidget(BodyLabel('扫描 MoonCancer/resource/ 生成 resource.qrc 并编译为 resource/resource.py\n'
                              '(图标/翻译资源变更后需要重新生成)'))
        self.btn_resource = PrimaryPushButton('生成并编译资源', resource_card)
        self.btn_resource.clicked.connect(self._run_resource)
        r.addWidget(self.btn_resource)
        ll.addWidget(resource_card)
        
        # --- 版本号 ---
        version_card = CardWidget(left)
        v = QGridLayout(version_card)
        v.setContentsMargins(14, 10, 14, 10)
        v.setHorizontalSpacing(8)
        v.setVerticalSpacing(6)
        v.addWidget(StrongBodyLabel('版本号同步'), 0, 0, 1, 3)
        v.addWidget(BodyLabel('同步写入 common/const.py 的 __semver__/BUILD_DATE\n'
                              '与 pyproject.toml；version.ini 由构建流程生成，不入库'), 1, 0, 1, 3)
        v.addWidget(BodyLabel('新版本号'), 2, 0)
        self.version_edit = LineEdit(version_card)
        self.version_edit.setPlaceholderText('如 3.0.0')
        self.version_edit.setMaximumWidth(120)
        v.addWidget(self.version_edit, 2, 1)
        self.btn_version = PrimaryPushButton('更新版本号', version_card)
        self.btn_version.clicked.connect(self._update_version)
        v.addWidget(self.btn_version, 2, 2)
        ll.addWidget(version_card)
        ll.addStretch(1)

        # ============ 右列：输出 ============
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(6)
        head = QHBoxLayout()
        head.addWidget(StrongBodyLabel('输出'))
        head.addStretch(1)
        self.btn_clear = PushButton('清空', right)
        self.btn_clear.clicked.connect(lambda: self.output.clear())
        head.addWidget(self.btn_clear)
        rl.addLayout(head)
        self.output = QPlainTextEdit(right)
        self.output.setReadOnly(True)
        self.output.setFont(__import__('PySide6.QtGui', fromlist=['QFont']).QFont('Consolas', 9))
        rl.addWidget(self.output, 1)
        hint = BodyLabel('子进程执行，输出实时回显；使用当前 venv 解释器，无需手动切目录')
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        rl.addWidget(hint)

        from devTools.test_gui.components import make_splitter
        splitter = make_splitter()
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([560, 760])
        lay.addWidget(splitter)

        self._output.connect(self._append_output)
        self._done.connect(self._on_tool_done)
        # 版本号输入框自动读取当前值
        QTimer.singleShot(100, self._load_versions)

    def _load_versions(self):
        """manifest 版本读 assets/manifest.json；脚本版本读 const.__semver__（唯一权威源）"""
        try:
            import json
            manifest_path = os.path.join(REPO_ROOT, 'assets', 'manifest.json')
            if os.path.exists(manifest_path):
                with open(manifest_path, 'r', encoding='utf-8') as f:
                    v = json.load(f).get('version')
                if v:
                    self.manifest_version.setText(str(v))
        except Exception as e:
            self._output.emit(f'读取 manifest 版本失败: {e!r}')
        try:
            from common.const import __semver__
            self.version_edit.setText(__semver__)
        except Exception as e:
            self._output.emit(f'读取脚本版本失败: {e!r}')

    # ---------------- 执行 ----------------
    def _append_output(self, text):
        self.output.appendPlainText(str(text))

    def _run_cmd(self, key, title, args):
        """后台子进程执行脚本，输出流式回显。
        args: {'_script': 脚本名, '--flag': None(开关) 或 '值'(选项)}"""
        if key in self._running:
            InfoBar.warning('正在运行', f'{title} 正在执行中', duration=1500, parent=self)
            return
        script = os.path.join(DEVTOOLS, args.pop('_script'))
        cmd = [PYTHON, '-X', 'utf8', script]
        for flag, value in args.items():
            cmd.append(flag)
            if value is not None:
                cmd.append(str(value))
        self._running.add(key)
        self._set_btn(key, False)
        self._output.emit(f'—— {title} ——\n$ {" ".join(cmd)}')
        threading.Thread(target=self._worker, args=(key, title, cmd), daemon=True,
                         name=f'TestGUITool_{key}').start()

    def _worker(self, key, title, cmd):
        """子进程执行：阻塞读 stdout 流式回显，结束(或异常)必经 _done 信号恢复按钮"""
        ok = False
        proc = None
        try:
            creationflags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
            proc = subprocess.Popen(cmd, cwd=REPO_ROOT,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding='utf-8', errors='replace',
                                    creationflags=creationflags)
            for line in iter(proc.stdout.readline, ''):
                if not line:
                    break
                self._output.emit(line.rstrip('\n'))
            code = proc.wait()
            ok = code == 0
            self._output.emit(f'—— {title} {"完成" if ok else f"失败(exit={code})"} ——')
        except Exception as e:
            self._output.emit(f'—— {title} 异常: {e!r} ——')
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass
        finally:
            # 唯一的恢复路径：信号回到 GUI 线程
            self._done.emit(key, ok)

    def _set_btn(self, key, enabled):
        btn = {'manifest': self.btn_manifest, 'resource': self.btn_resource,
               'i18n': self.btn_i18n}.get(key)
        if btn:
            btn.setEnabled(enabled)
            btn.setText(self.TOOLS[key][0].split(' ')[0] if not enabled else {
                'manifest': '生成清单', 'resource': '生成并编译资源', 'i18n': '执行翻译任务'}[key])

    def _on_tool_done(self, key, ok):
        """GUI 线程：恢复按钮 + 结果提醒(迟到/重复的 done 也不会再禁用按钮)"""
        self._running.discard(key)
        self._set_btn(key, True)
        title = self.TOOLS[key][0]
        if ok:
            InfoBar.success('完成', title, duration=3000, parent=self)
        else:
            InfoBar.error('失败', f'{title} 执行失败，详见输出', duration=5000, parent=self)

    # ---------------- 各工具 ----------------
    def _run_manifest(self):
        self._run_cmd('manifest', self.TOOLS['manifest'][0],
                      {'_script': 'generate_manifest.py',
                       '--version': self.manifest_version.text().strip() or '1.0.0'})


    def _run_resource(self):
        self._run_cmd('resource', self.TOOLS['resource'][0],
                      {'_script': 'generate_resource.py'})

    def _run_i18n(self):
        args = {'_script': 'update_i18n.py'}
        any_selected = False
        if self.i18n_init.isChecked():
            args['--init'] = None
            any_selected = True
        if self.i18n_update.isChecked():
            args['--update'] = None
            any_selected = True
        if self.i18n_release.isChecked():
            args['--release'] = None
            any_selected = True
        if self.i18n_export.isChecked():
            args['--export'] = None
            any_selected = True
        if self.i18n_export_all.isChecked():
            args['--export-all'] = None
            any_selected = True
        if self.i18n_apply.isChecked():
            args['--apply'] = None
            any_selected = True
        if not any_selected:
            InfoBar.warning('未选择任务', '请至少勾选一项翻译任务', duration=1500, parent=self)
            return
        self._run_cmd('i18n', self.TOOLS['i18n'][0], args)

    # ---------------- 版本号同步 ----------------
    def _update_version(self):
        """同步更新版本号到 MoonCancer/common/const.py（__semver__/BUILD_DATE）与 pyproject.toml；
        version.ini 由构建流程生成到 build 目录，不入库"""
        new_version = self.version_edit.text().strip()
        if not re.fullmatch(r'\d+\.\d+\.\d+', new_version):
            InfoBar.warning('版本号无效', '格式应为 X.Y.Z，如 3.0.0', duration=2500, parent=self)
            return
        today = datetime.now()
        date_str = today.strftime('%y%m%d')
        ok_all = True

        fgo_const = os.path.join(REPO_ROOT, 'MoonCancer', 'common', 'const.py')

        def _patch(path, pattern, repl, desc):
            nonlocal ok_all
            if not os.path.exists(path):
                self._output.emit(f'✗ 文件不存在: {path}')
                ok_all = False
                return
            with open(path, 'r', encoding='utf-8') as f:
                content = f.read()
            new_content, n = re.subn(pattern, repl, content, flags=re.MULTILINE)
            if n == 0:
                self._output.emit(f'✗ 未匹配到 {desc} (pattern 未命中): {path}')
                ok_all = False
                return
            with open(path, 'w', encoding='utf-8') as f:
                f.write(new_content)
            self._output.emit(f'✓ 已更新 {path}  ({desc})')

        pyproject = os.path.join(REPO_ROOT, 'pyproject.toml')
        self._output.emit(f'—— 更新版本号 {new_version} ({today.strftime("%Y-%m-%d")}) ——')
        # 写入口唯一化：__semver__/BUILD_DATE 是权威源，VERSION/pyproject 派生；
        # version.ini 由构建流程生成，不入库
        _patch(fgo_const, r'^__semver__ = "[^"]*"$',
               f'__semver__ = "{new_version}"', '__semver__')
        _patch(fgo_const, r'^BUILD_DATE = "[^"]*"$',
               f'BUILD_DATE = "{date_str}"', 'BUILD_DATE')
        _patch(pyproject, r'^version = "[^"]*"$',
               f'version = "{new_version}"', 'pyproject.version')
        if ok_all:
            self._output.emit(f'—— 版本号已同步为 {new_version} (日期 {date_str}) ——')
            InfoBar.success('版本号已更新', f'{new_version} ({date_str})', duration=3000, parent=self)
        else:
            InfoBar.error('更新失败', '部分文件未更新，详见输出', duration=5000, parent=self)
