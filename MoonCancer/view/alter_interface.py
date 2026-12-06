from scripts.task.service import task_service, TaskRequest
import resource  # noqa: F401  注册 :/qss、:/imagesUI 资源，样式文件依赖
from qfluentwidgets import (ScrollArea, FluentIcon as FIF, TableWidget, FlowLayout,
                            PushButton, PrimaryPushButton, HeaderCardWidget)
from PySide6.QtCore import Qt, QSize
from PySide6 import QtWidgets
from PySide6.QtWidgets import QAbstractItemView, QWidget, QVBoxLayout, QHBoxLayout
from common.style_sheet import StyleSheet
from common.config import cfgGUI
from common.signal import signal
from .components.info_bar import Info_Bar, run_in_background, ScreenInfoSkip
from scripts.battle.cheat import get_or_create_cheat_engine
from common.logger import get_logger
logger = get_logger("AlterInterface")


class alter_interface(ScrollArea):
    """ Alter 界面：qfluent 卡片风格，布局直接在代码中构建
    （InfoBar 不继承 Info_Bar，直接以自身为参数调用） """

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.ce = None
        signal.alter_end.connect(self._finish)
        self.__initWidget()
        self.freshTable()

    def __initWidget(self):
        self.setObjectName('alterInterface')
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        StyleSheet.CHEAT_INTERFACE.apply(self)

        self.view = QWidget(self)
        self.setWidget(self.view)
        self.setWidgetResizable(True)

        self.vBoxLayout = QVBoxLayout(self.view)
        self.vBoxLayout.setContentsMargins(20, 20, 20, 20)
        self.vBoxLayout.setSpacing(12)

        self.__initInfoCard()

    def __initInfoCard(self):
        """ 修改记录卡片：属性表 + 操作按钮 """
        self.tableCard = HeaderCardWidget(self.view)
        self.tableCard.setTitle(self.tr('修改记录'))
        self.tableCard.viewLayout.setContentsMargins(16, 6, 16, 12)
        self.tableCard.viewLayout.setSpacing(12)

        self.tableWidget_info = TableWidget(self.tableCard)
        self.tableWidget_info.setColumnCount(7)
        self.tableWidget_info.setHorizontalHeaderLabels([
            self.tr('名称'), self.tr('等级'), self.tr('当前攻击力'), self.tr('当前生命值'),
            self.tr('攻击力'), self.tr('生命值'), self.tr('NP上限')])
        self.tableWidget_info.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.tableWidget_info.setBorderVisible(True)
        self.tableWidget_info.setBorderRadius(8)
        self.tableWidget_info.setSelectRightClickedRow(True)
        self.tableWidget_info.horizontalHeader().setStretchLastSection(True)
        self.tableWidget_info.setMinimumHeight(240)
        self.tableWidget_info.itemChanged.connect(self.table_cahnged)

        self.pushButton_add = PushButton(self.tr('添加'), self.tableCard)
        self.pushButton_add.setMinimumWidth(100)
        self.pushButton_add.setIcon(FIF.ADD)
        self.pushButton_add.setIconSize(QSize(14, 14))
        self.pushButton_add.clicked.connect(self.add_info)
        self.pushButton_getS = PushButton(self.tr('获取从者信息'), self.tableCard)
        self.pushButton_getS.setMinimumWidth(100)
        self.pushButton_getS.setIcon(FIF.VIEW)
        self.pushButton_getS.setIconSize(QSize(14, 14))
        self.pushButton_getS.clicked.connect(self.get_servant_info)
        self.pushButton_getE = PushButton(self.tr('获取敌人信息'), self.tableCard)
        self.pushButton_getE.setMinimumWidth(100)
        self.pushButton_getE.setIcon(FIF.VIEW)
        self.pushButton_getE.setIconSize(QSize(14, 14))
        self.pushButton_getE.clicked.connect(self.get_enemy_info)
        self.pushButton_del = PushButton(self.tr('删除'), self.tableCard)
        self.pushButton_del.setMinimumWidth(100)
        self.pushButton_del.setIcon(FIF.DELETE)
        self.pushButton_del.setIconSize(QSize(14, 14))
        self.pushButton_del.clicked.connect(self.del_info)
        self.pushButton_cus = PrimaryPushButton(self.tr('修改'), self.tableCard)
        self.pushButton_cus.setFixedWidth(180)
        self.pushButton_cus.setIcon(FIF.EDIT)
        self.pushButton_cus.setIconSize(QSize(14, 14))
        self.pushButton_cus.clicked.connect(self.cus_modify)

        # 流式布局：按钮宽度自适应（不小于最小宽度），空间不足自动换行；修改按钮固定宽度靠右
        # 注意：作为子布局嵌套时不能传 widget parent，否则无法被按钮行收编
        flowLayout = FlowLayout(needAni=False, isTight=True)
        flowLayout.setContentsMargins(0, 0, 0, 0)
        flowLayout.setHorizontalSpacing(12)
        flowLayout.setVerticalSpacing(8)
        for btn in (self.pushButton_add, self.pushButton_getS,
                    self.pushButton_getE, self.pushButton_del):
            flowLayout.addWidget(btn)

        buttonLayout = QHBoxLayout()
        buttonLayout.setContentsMargins(0, 0, 0, 0)
        buttonLayout.setSpacing(12)
        buttonLayout.addLayout(flowLayout, 1)
        buttonLayout.addWidget(self.pushButton_cus)

        # HeaderCardWidget.viewLayout 是水平布局，内容需套一层垂直布局
        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(12)
        content.addWidget(self.tableWidget_info, 1)
        content.addLayout(buttonLayout)
        self.tableCard.viewLayout.addLayout(content)
        self.vBoxLayout.addWidget(self.tableCard)

    def get_table_data(self):
        data = []
        row_count = self.tableWidget_info.rowCount()
        column_count = self.tableWidget_info.columnCount()

        for row in range(row_count):
            row_data = []
            for col in range(column_count):
                item = self.tableWidget_info.item(row, col)
                if item is not None:
                    row_data.append(item.text())
                else:
                    row_data.append(None)
            data.append(row_data)

        return data

    def freshTable(self):
        try:
            data = cfgGUI.get(cfgGUI.scanInfo)
            if data.__len__() == 0:
                return
            else:
                # blockSignals：setItem 会逐格触发 itemChanged，导致刷新时反复写盘
                self.tableWidget_info.blockSignals(True)
                try:
                    self.tableWidget_info.setRowCount(len(data))
                    for i, row in enumerate(data):
                        for j, value in enumerate(row):
                            item = QtWidgets.QTableWidgetItem(value)
                            self.tableWidget_info.setItem(i, j, item)
                finally:
                    self.tableWidget_info.blockSignals(False)
            self.tableWidget_info.setColumnWidth(0, 110)
            self.tableWidget_info.setColumnWidth(1, 80)
            self.tableWidget_info.setColumnWidth(2, 120)
            self.tableWidget_info.setColumnWidth(3, 120)
            self.tableWidget_info.setColumnWidth(4, 120)
            self.tableWidget_info.setColumnWidth(5, 120)
            self.tableWidget_info.setColumnWidth(6, 120)
        except Exception as e:
            logger.exception(f"刷新表格失败: {e}")
            Info_Bar.createErrorInfoBar(self, self.tr("刷新表格"))

    def table_cahnged(self, item=None):
        if item is None:
            return
        if item.column() > 0:
            try:
                if item.text() != '':
                    value = int(item.text())
            except ValueError:
                Info_Bar.createWarningInfoBar(self, self.tr("请输入有效的数字"))
                item.setText('')
                return
        else:
            if item.text() == '':
                value =  cfgGUI.get(cfgGUI.scanInfo)
                try:
                    self.tableWidget_info.setItem(item.row(), item.column(),
                                                QtWidgets.QTableWidgetItem(str(value[item.row()][item.column()])))
                except IndexError:
                    logger.warning(f"Index out of range: row={item.row()}, col={item.column()} value={value}")

                Info_Bar.createWarningInfoBar(self, self.tr("名称不能为空"))
                return
        data = self.get_table_data()
        cfgGUI.set(cfgGUI.scanInfo, data)

    def _cus_modify(self):
        selected_rows = self.tableWidget_info.selectedRanges()
        if len(selected_rows) == 0:
            return None, self.tr("自定义修改")
        rows = []
        for ranges in selected_rows:
            for row in range(ranges.topRow(), ranges.bottomRow()+1):
                row_data = []
                row_data.append(self.tableWidget_info.item(row, 0).text())
                for col in range(1, self.tableWidget_info.columnCount()):
                    item = self.tableWidget_info.item(row, col)
                    if item is not None and item.text() != '':
                        row_data.append(int(item.text()))
                    else:
                        row_data.append(None)
                rows.append(row_data)
        res = self.ce.alter_value(rows)
        return res, self.tr("自定义修改")

    def cus_modify(self):
        self.ce = get_or_create_cheat_engine()
        task_service.submit(TaskRequest(
            func=self._cus_modify, parent=self.window(), end_signal=signal.alter_end))

    def add_info(self,name,lv="",catk="",chp="",atk="8000000",hp="10000000",npl="0"):
        row_position = self.tableWidget_info.rowCount()
        self.tableWidget_info.insertRow(row_position)
        if not name: name=self.tr("新建项")
        # blockSignals：避免逐格触发 itemChanged 反复写盘，填完后统一保存
        self.tableWidget_info.blockSignals(True)
        try:
            self.tableWidget_info.setItem(row_position, 0, QtWidgets.QTableWidgetItem(name))
            self.tableWidget_info.setItem(row_position, 1, QtWidgets.QTableWidgetItem(lv))
            self.tableWidget_info.setItem(row_position, 2, QtWidgets.QTableWidgetItem(catk))
            self.tableWidget_info.setItem(row_position, 3, QtWidgets.QTableWidgetItem(chp))
            self.tableWidget_info.setItem(row_position, 4, QtWidgets.QTableWidgetItem(atk))
            self.tableWidget_info.setItem(row_position, 5, QtWidgets.QTableWidgetItem(hp))
            self.tableWidget_info.setItem(row_position, 6, QtWidgets.QTableWidgetItem(npl))
        finally:
            self.tableWidget_info.blockSignals(False)
        cfgGUI.set(cfgGUI.scanInfo, self.get_table_data())

    def del_info(self):
        selected_rows = set()
        for ranges in self.tableWidget_info.selectedRanges():
            for row in range(ranges.topRow(), ranges.bottomRow()+1):
                selected_rows.add(row)
        # 从后向前删除，以避免索引变化的问题
        if not selected_rows:
            return
        for row in sorted(selected_rows, reverse=True):
            self.tableWidget_info.removeRow(row)
        self.tableWidget_info.clearSelection()
        self.tableWidget_info.clearFocus()
        data = self.get_table_data()
        cfgGUI.set(cfgGUI.scanInfo, data)
    def get_enemy_info(self):
        """从屏幕获取敌人信息（后台线程检测，主线程更新表格）"""
        run_in_background(self, lambda: self._detect_from_screen(True),
                          lambda res: self.__apply_screen_info(res, True),
                          self.tr('处理中'), self.tr('正在从屏幕获取信息，请稍候…'))

    def get_servant_info(self):
        """从屏幕获取从者信息（后台线程检测，主线程更新表格）"""
        run_in_background(self, lambda: self._detect_from_screen(False),
                          lambda res: self.__apply_screen_info(res, False),
                          self.tr('处理中'), self.tr('正在从屏幕获取信息，请稍候…'))

    def _detect_from_screen(self, switch):
        """后台线程执行的检测部分：设备初始化与屏幕识别（不触碰任何 Qt 控件）。

        跳过场景抛 ScreenInfoSkip，正常返回行数据列表。"""
        from scripts.detect.detector import XDetect
        from scripts.battle.runtime import init
        from scripts.device.controller import emulator_running
        if not emulator_running():
            # 模拟器未运行：提醒而非自动拉起
            raise ScreenInfoSkip(self.tr("模拟器未运行，请先启动模拟器"))
        if not init(auto_start=False):
            raise ScreenInfoSkip(self.tr("设备未运行"))
        if not XDetect().isTurnBegin():
            logger.warning("Not in battle screen")
            raise ScreenInfoSkip(self.tr("不在战斗界面"))
        rows = []
        if switch:
            for en in XDetect.cache.getCurrentEnemyInfo():
                rows.append((en[0], str(en[1]), "", str(en[2]), "0", "0", ""))
        else:
            for se in XDetect.cache.getCurrentServantInfo():
                rows.append((se[0], str(se[1]), "", str(se[2])))
        return rows

    def __apply_screen_info(self, res, switch):
        """主线程：把检测结果写入表格并提示"""
        status, payload = res
        if status == 'skip':
            Info_Bar.createWarningInfoBar(self, payload)
            return
        if status == 'err':
            Info_Bar.createErrorInfoBar(self, self.tr('获取失败: {0}').format(payload))
            return
        for row in payload:
            self.add_info(*row)
        self.add_finish(([row[0] for row in payload], []))

    def add_finish(self, res):
        if res is None: return Info_Bar.createWarningInfoBar(self, self.tr("不在战斗界面"))
        if res[0] == [] and res[1] == []: return Info_Bar.createWarningInfoBar(self, self.tr("获取失败"))
        t_added = self.tr('添加成功')  # tr() 独立赋值：pyside6-lupdate 不识别 f-string 内嵌的 tr()
        for r in res[0]:
            Info_Bar.createSuccessInfoBar(self, f"{r} {t_added}")
        for r in res[1]:
            Info_Bar.createSuccessInfoBar(self, r+" "+self.tr("修改成功"))

    def _finish(self, res):
        if not res: return
        if res[0] is None:
            return Info_Bar.createWarningInfoBar(self, self.tr("没有选中任何目标"))
        if res[0] == False: return Info_Bar.createWarningInfoBar(self, self.tr("修改失败"))
        t_added = self.tr('添加成功')
        for row in res[0][0]:
            Info_Bar.createSuccessInfoBar(self, f"{row} {t_added}")
        if res[0][1]:
            for row in res[0][1]:
                Info_Bar.createWarningInfoBar(self, row+" "+self.tr("修改失败"))
