# coding:utf-8
import resource  # noqa: F401  注册 :/qss、:/imagesUI 资源，样式文件依赖
from qfluentwidgets import (ScrollArea, FluentIcon as FIF, TableWidget, BodyLabel,
                            LineEdit, SpinBox, PushButton, PrimaryPushButton,
                            SwitchButton, HeaderCardWidget)
from PySide6.QtCore import Qt, QSize
from PySide6 import QtWidgets
from PySide6.QtWidgets import QWidget, QHBoxLayout, QVBoxLayout, QGridLayout
from common.style_sheet import StyleSheet
from common.config import cfgGUI
from common.signal import signal
from .components.info_bar import Info_Bar
from scripts.task.service import task_service, TaskRequest
from scripts.battle.cheat import get_or_create_cheat_engine
from scripts.battle import ce_cache
from scripts.task.context import get_or_create_context
from scripts.device.controller import emulator_running
from common.logger import get_logger
logger = get_logger("CheatInterface")


class cheat_interface(ScrollArea):
    """ Cancer 界面：qfluent 卡片风格，布局直接在代码中构建
    （InfoBar 提示不继承 Info_Bar，直接以自身为参数调用其方法，避免 QObject 多重继承） """

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.ce = None
        signal.cheat_end.connect(self._finish)
        self.__initWidget()
        self.freshTable()

    def __initWidget(self):
        self.setObjectName('cheatInterface')
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        StyleSheet.CHEAT_INTERFACE.apply(self)

        self.view = QWidget(self)
        self.setWidget(self.view)
        self.setWidgetResizable(True)

        self.hBoxLayout = QHBoxLayout(self.view)
        self.hBoxLayout.setContentsMargins(20, 20, 20, 20)
        self.hBoxLayout.setSpacing(12)

        self.__initTableCard()
        self.__initModifyCards()
        # 右侧卡片组保持自然尺寸，剩余宽度全部留给地址表格
        self.hBoxLayout.addWidget(self.tableCard, 1)
        self.hBoxLayout.addWidget(self.rightPanel, 0)

    def __initTableCard(self):
        """ 地址记录卡片：地址表格 """
        self.tableCard = HeaderCardWidget(self.view)
        self.tableCard.setTitle(self.tr('地址记录'))
        self.tableCard.viewLayout.setContentsMargins(10, 5, 10, 8)
        self.tableCard.viewLayout.setSpacing(12)

        self.tableWidget_adress = TableWidget(self.tableCard)
        self.tableWidget_adress.setColumnCount(4)
        self.tableWidget_adress.setHorizontalHeaderLabels(
            [self.tr('位置'), self.tr('地址1'), self.tr('地址2'), self.tr('地址3')])
        self.tableWidget_adress.setBorderVisible(True)
        self.tableWidget_adress.setBorderRadius(8)
        self.tableWidget_adress.setSelectRightClickedRow(True)
        self.tableWidget_adress.horizontalHeader().setStretchLastSection(True)
        self.tableWidget_adress.setMinimumHeight(240)
        self.tableCard.viewLayout.addWidget(self.tableWidget_adress)

    def __initModifyCards(self):
        """ 右侧卡片组：自定义修改 + 快速修改 + 记录操作按钮（右下角） """
        self.rightPanel = QWidget(self.view)
        rightLayout = QVBoxLayout(self.rightPanel)
        rightLayout.setContentsMargins(0, 0, 0, 0)
        rightLayout.setSpacing(12)
        rightLayout.addWidget(self.__createCusCard())
        rightLayout.addWidget(self.__createFastCard())
        rightLayout.addStretch(1)

        self.pushButton_clear = PushButton(self.tr('清除记录'), self.rightPanel)
        self.pushButton_clear.setIcon(FIF.BROOM)
        self.pushButton_clear.setIconSize(QSize(14, 14))
        self.pushButton_clear.clicked.connect(self.clear_record)
        self.pushButton_fresh = PushButton(self.tr('刷新记录'), self.rightPanel)
        self.pushButton_fresh.setIcon(FIF.SYNC)
        self.pushButton_fresh.setIconSize(QSize(14, 14))
        self.pushButton_fresh.clicked.connect(self.frash_clicked)

        buttonLayout = QHBoxLayout()
        buttonLayout.setContentsMargins(0, 0, 0, 0)
        buttonLayout.setSpacing(12)
        buttonLayout.addStretch(1)
        buttonLayout.addWidget(self.pushButton_clear)
        buttonLayout.addWidget(self.pushButton_fresh)
        rightLayout.addLayout(buttonLayout)

    def __createCusCard(self):
        """ 自定义修改卡片：各属性开关与数值、编号范围和修改按钮 """
        card = HeaderCardWidget(self.rightPanel)
        card.setTitle(self.tr('自定义修改'))
        card.viewLayout.setContentsMargins(16, 6, 16, 12)
        card.viewLayout.setSpacing(10)

        self.checkBox_atk = SwitchButton(card)
        self.checkBox_atk.setChecked(True)
        self.checkBox_npl = SwitchButton(card)
        self.checkBox_npl.setChecked(True)
        self.checkBox_hp = SwitchButton(card)
        self.checkBox_hp.setChecked(True)
        self.checkBox_hpul = SwitchButton(card)
        self.checkBox_hpul.setChecked(True)

        self.atk_label = BodyLabel(self.tr('攻击力'), card)
        self.npl_label = BodyLabel(self.tr('NP上限'), card)
        self.hp_label = BodyLabel(self.tr('生命值'), card)
        self.hpul_label = BodyLabel(self.tr('生命值上限'), card)

        self.lineEdit_atk = LineEdit(card)
        self.lineEdit_atk.setText('8000000')
        self.lineEdit_npl = LineEdit(card)
        self.lineEdit_npl.setText('0')
        self.lineEdit_hp = LineEdit(card)
        self.lineEdit_hp.setText('1000000')
        self.lineEdit_hpul = LineEdit(card)
        self.lineEdit_hpul.setText('1000000')
        for edit in (self.lineEdit_atk, self.lineEdit_npl, self.lineEdit_hp, self.lineEdit_hpul):
            edit.setFixedWidth(140)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        # 弹性宽度交给标签列，输入框保持定宽右对齐
        grid.setColumnStretch(1, 1)
        for row, (box, label, edit) in enumerate([
            (self.checkBox_atk, self.atk_label, self.lineEdit_atk),
            (self.checkBox_npl, self.npl_label, self.lineEdit_npl),
            (self.checkBox_hp, self.hp_label, self.lineEdit_hp),
            (self.checkBox_hpul, self.hpul_label, self.lineEdit_hpul),
        ]):
            grid.addWidget(box, row, 0)
            grid.addWidget(label, row, 1)
            grid.addWidget(edit, row, 2)

        self.spinBox_down = SpinBox(card)
        self.spinBox_down.setRange(1, 999)
        self.spinBox_down.setValue(1)
        self.spinBox_down.setFixedWidth(132)
        self.spinBox_up = SpinBox(card)
        self.spinBox_up.setRange(1, 999)
        self.spinBox_up.setValue(3)
        self.spinBox_up.setFixedWidth(132)
        self.pushButton_cus = PrimaryPushButton(self.tr('修改'), card)
        self.pushButton_cus.setIcon(FIF.LABEL)
        self.pushButton_cus.setIconSize(QSize(14, 14))
        self.pushButton_cus.clicked.connect(self.cus_modify)

        # 与下方右对齐的修改按钮呼应，整行靠右
        rangeLayout = QHBoxLayout()
        rangeLayout.setContentsMargins(0, 0, 0, 0)
        rangeLayout.setSpacing(8)
        rangeLayout.addStretch(1)
        rangeLayout.addWidget(self.spinBox_down)
        rangeLayout.addWidget(BodyLabel('~', card))
        rangeLayout.addWidget(self.spinBox_up)
        rangeLayout.addWidget(self.pushButton_cus)

        grid.addLayout(rangeLayout, 4, 0, 1, 3)

        card.viewLayout.addLayout(grid)
        return card

    def __createFastCard(self):
        """ 快速修改卡片：上场从者数量、目标从者编号与对应操作按钮 """
        card = HeaderCardWidget(self.rightPanel)
        card.setTitle(self.tr('快速修改'))
        card.viewLayout.setContentsMargins(16, 6, 16, 12)
        card.viewLayout.setSpacing(10)

        self.sc_label = BodyLabel(self.tr('上场从者数量'), card)
        self.sc_label_2 = BodyLabel(self.tr('目标从者编号'), card)
        self.spinBox_sc = SpinBox(card)
        self.spinBox_sc.setRange(1, 999)
        self.spinBox_sc.setValue(6)
        self.spinBox_sc.setFixedWidth(132)
        self.spinBox_target = SpinBox(card)
        self.spinBox_target.setRange(1, 999)
        self.spinBox_target.setValue(2)
        self.spinBox_target.setFixedWidth(132)

        self.pushButton_kill = PrimaryPushButton(self.tr('消灭'), card)
        self.pushButton_kill.setIcon(FIF.ERASE_TOOL)
        self.pushButton_kill.setIconSize(QSize(14, 14))
        self.pushButton_kill.clicked.connect(self.clear_enemy_hp)
        self.pushButton_fast = PrimaryPushButton(self.tr('增强'), card)
        self.pushButton_fast.setIcon(FIF.CALORIES)
        self.pushButton_fast.setIconSize(QSize(14, 14))
        self.pushButton_fast.clicked.connect(self.fast_modify)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(0, 1)
        grid.addWidget(self.sc_label, 0, 0)
        grid.addWidget(self.spinBox_sc, 0, 1)
        grid.addWidget(self.pushButton_kill, 0, 2)
        grid.addWidget(self.sc_label_2, 1, 0)
        grid.addWidget(self.spinBox_target, 1, 1)
        grid.addWidget(self.pushButton_fast, 1, 2)

        card.viewLayout.addLayout(grid)
        return card

    def freshTable(self):
        '''刷新表格：只显示当前配置附加进程（pid 分桶）的地址记录'''
        from scripts.task.context import get_or_create_context
        ctx = get_or_create_context(cfgGUI.currentCfg.value)
        pid = getattr(ctx, 'ce_pid', None)
        data = ce_cache.get_all()
        # 只取当前配置附加进程的桶；未附加过则无记录
        bucket = data.get(str(pid), {}) if pid is not None else {}
        data = bucket if isinstance(bucket, dict) else {}
        try:
            sorted_keys = sorted(data.keys(), key=int)
        except (TypeError, ValueError):
            sorted_keys = data.keys()

        try:
            self.tableWidget_adress.setRowCount(len(data))

            for i, key in enumerate(sorted_keys):
                value = data[key]
                item = QtWidgets.QTableWidgetItem(key)
                self.tableWidget_adress.setItem(i, 0, item)
                for j, v in enumerate(value):
                    hex_str = format(v, 'X')
                    item = QtWidgets.QTableWidgetItem(hex_str)
                    self.tableWidget_adress.setItem(i, j + 1, item)
            self.tableWidget_adress.resizeColumnsToContents()
        except Exception as e:
            logger.error(e)
            Info_Bar.createErrorInfoBar(self, self.tr("刷新表格"))

    def verify_input(self, input_str, ischecked):
        '''校验并解析输入为整数；为空/未勾选/非法时返回 None'''
        try:
            if input_str == '':
                return None
            else:
                return int(input_str) if ischecked else None
        except (TypeError, ValueError):
            Info_Bar.createWarningInfoBar(self, self.tr("输入格式错误"))
            return None

    def _cus_modify(self):
        if self.ce is None or self.ce.pm is None:
            return False, self.tr("没有找到模拟器程序")
        front = self.spinBox_down.value()
        rear = self.spinBox_up.value()
        atk = self.verify_input(self.lineEdit_atk.text(), self.checkBox_atk.isChecked())
        hp = self.verify_input(self.lineEdit_hp.text(), self.checkBox_hp.isChecked())
        hpul = self.verify_input(self.lineEdit_hpul.text(), self.checkBox_hpul.isChecked())
        npl = self.verify_input(self.lineEdit_npl.text(), self.checkBox_npl.isChecked())
        return self.ce.modify_value(start=front, end=rear, atk=atk, hp=hp, hpul=hpul, npl=npl),self.tr("自定义修改")

    def _fast_modify(self):
        if self.ce is None or self.ce.pm is None:
            return False, self.tr("没有找到模拟器程序")
        no = self.spinBox_target.value()
        return self.ce.fast_enhance(no),self.tr("快速修改")

    def _clear_record(self):
        if self.ce is None or self.ce.pm is None:
            ce_cache.clear()
        else:
            self.ce.clean_all_address()
        self.freshTable()
        Info_Bar.createSuccessInfoBar(self, self.tr("清除记录"))
        return True,self.tr("清除记录")

    def _clear_enemy_hp(self):
        if self.ce is None or self.ce.pm is None:
            return False, self.tr("没有找到模拟器程序")
        no = self.spinBox_sc.value()
        from scripts.detect.detector import XDetect
        from scripts.battle.runtime import init
        if not init(auto_start=False): return False, self.tr("设备未运行")
        enemies = XDetect().getEnemyCount()
        if enemies and enemies > 0:
            logger.info(self.tr("本面有 {0} 名敌人").format(enemies))
            enemies,_ = self.ce.kill_allEnemy(no, enemies)
            if not enemies: return False, self.tr("未搜索到敌人")
            self.spinBox_sc.setValue(enemies)
            return enemies,self.tr("清空血条")
        else:
            return False, self.tr("未识别到敌人数量")

    def frash_clicked(self):
        self.freshTable()
        Info_Bar.createSuccessInfoBar(self, self.tr("刷新"))

    def _ensure_emulator_ready(self) -> bool:
        """功能需要初始化设备时，先检测模拟器是否运行；未运行提醒且不自动启动。

        已有有效 CheatEngine（已初始化）时直接放行。"""
        ctx = get_or_create_context(cfgGUI.currentCfg.value)
        ce = getattr(ctx, 'cheat_engine', None)
        if ce is not None and ce.is_pymem_valid():
            return True
        if emulator_running():
            return True
        Info_Bar.createWarningInfoBar(self, self.tr('模拟器未运行，请先启动模拟器后再使用该功能'))
        return False

    def cus_modify(self):
        if not self._ensure_emulator_ready(): return
        self.ce = get_or_create_cheat_engine()
        task_service.submit(TaskRequest(
            func=self._cus_modify, parent=self.window(), end_signal=signal.cheat_end))

    def fast_modify(self):
        if not self._ensure_emulator_ready(): return
        self.ce = get_or_create_cheat_engine()
        task_service.submit(TaskRequest(
            func=self._fast_modify, parent=self.window(), end_signal=signal.cheat_end))

    def clear_enemy_hp(self):
        if not self._ensure_emulator_ready(): return
        self.ce = get_or_create_cheat_engine()
        task_service.submit(TaskRequest(
            func=self._clear_enemy_hp, parent=self.window(), end_signal=signal.cheat_end))

    def clear_record(self):
        self.ce = get_or_create_cheat_engine()
        self.spinBox_sc.setValue(6)
        self._clear_record()

    def _finish(self, res):
        if res is None: return
        self.freshTable()
        if res[0] : Info_Bar.createSuccessInfoBar(self, res[1])
        else: Info_Bar.createWarningInfoBar(self, res[1]+self.tr("，执行失败"))
