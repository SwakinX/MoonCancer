# coding:utf-8
from PySide6.QtCore import Qt, QRectF, QRect, QSize, QEvent, QTimer, QPoint, QPropertyAnimation, QEasingCurve
from PySide6.QtGui import QPixmap, QPainter, QColor, QBrush, QPainterPath, QLinearGradient, QIcon
from PySide6.QtWidgets import QWidget, QVBoxLayout,QApplication, QHBoxLayout, QLabel, QLayout
from qfluentwidgets import (isDarkTheme,FluentIcon as FIF,ExpandGroupSettingCard,
                            MessageBox,expand_setting_card, ComboBox)
from common.hooks import get_context_by_name
from scripts.task.service import task_service
from common.image import IMGUI, IMG, named_icon_path
from .components.link_card import LinkCardView
from .components.sample_card import CarouselCardView
from common.style_sheet import StyleSheet
from common.signal import signal
from common.config import cfg, cfgGUI
from common.option_texts import tr_option
from .components.draggable_scroll_area import DraggableScrollArea
from .components.combobox_settingcard import DualComboBoxSettingCard, set_combo_item, set_combo_by_data
from .components.push_settingcard import PushSettingCardInt,CfgRangeSettingCard,CfgSwitchSettingCard
from .components.multiselection_combobox import MultiSelectionComboBox
from common.const import APPLE, ORDEALQUEST,AUTHOR_URL,DAILYQUEST
GroupSeparator = expand_setting_card.GroupSeparator

# 苹果胶囊图：序对应 const.APPLE 值（金0 银1 蓝2 铜3 彩4）
APPLE_CHIPS = (IMGUI.GOLD, IMGUI.SILVER, IMGUI.BLUE, IMGUI.COPPER, IMGUI.COLORFUL)


class ChipFlowLayout(QLayout):
    """紧凑排布：胶囊按各自自然宽度从左到右单行排列，超出容器宽度时由
    chipBar 裁切，不换行。

    不用 qfluentwidgets FlowLayout——它是等宽卡片网格语义（widgetMinimumWidth
    分列后每项拉成等宽），不适配宽度各异的文本胶囊。"""

    H_SPACING = 6

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items = []
        self.setContentsMargins(0, 0, 0, 0)  # QLayout 默认 11px 边距会虚增行高

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientations(0)

    def hasHeightForWidth(self):
        return True

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        s = QSize()
        for it in self._items:
            s = s.expandedTo(it.minimumSize())
        m = self.contentsMargins()
        return s + QSize(m.left() + m.right(), m.top() + m.bottom())

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._doLayout(rect, True)

    def heightForWidth(self, w):
        return self._doLayout(QRect(0, 0, w, 0), False)

    def _doLayout(self, rect, move):
        m = self.contentsMargins()
        x, y = rect.x() + m.left(), rect.y() + m.top()
        row_h = 0
        for it in self._items:
            w, h = it.sizeHint().width(), it.sizeHint().height()
            if move:
                it.setGeometry(QRect(QPoint(x, y), QSize(w, h)))
            x, row_h = x + w + self.H_SPACING, max(row_h, h)
        return y + row_h - rect.y() + m.bottom()


class DailyQuestSettingCard(DualComboBoxSettingCard):
    def __init__(self, configname, icon, title, content=None, texts = None, parent=None):
        super().__init__(configname, icon, title, content, texts, parent)
        self.configname = configname
        self.texts = texts
        self.comboBox1.currentIndexChanged.connect(self._ComboBox1IndexChanged)
        value = self.configname1.value
        self._ComboBox1IndexChanged(DAILYQUEST.index(value))
    def setCombobox2(self, configname, items, icons=None):
        self.configname2 = configname
        value = self.configname2.value
        set_combo_item(self.comboBox2, items, icons)
        self.setCurrentValue(None,value)
    def _ComboBox1IndexChanged(self, index: int):
        match index:
            case 0: pass
            case 1: self.setCombobox2(self.configname[1], self.texts[1])
            case 2:  # 戴冠战：选项图取 assets/images/grandduel 同名模板
                self.setCombobox2(self.configname[2], self.texts[2], icons=[
                    QIcon(p) if (p := named_icon_path('grandduel', k)) else None
                    for k in self.texts[2]])
            case 3: pass  # 种苹果：无二级选项
    def setValue(self, value1 = None, value2 = None, value3 = None):
        index = DAILYQUEST.index(value1)
        match index:
            case 0: self.setCurrentValue(value1,None)
            case 1: self.setCurrentValue(value1,value2)
            case 2: self.setCurrentValue(value1,value3)
            case 3: self.setCurrentValue(value1,None)
class BattleSetsSettingCard(DualComboBoxSettingCard):
    def _initWidget(self, texts):
        self.comboBox1 = ComboBox(self)
        self.comboBox1.setPlaceholderText(self.tr("选择苹果"))
        # 限制宽度范围，避免低分辨率下长文本把卡片撑出视口
        self.comboBox1.setMinimumWidth(90)
        self.comboBox1.setMaximumWidth(150)
        self.hBoxLayout.addWidget(self.comboBox1, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(8)
        self.comboBox2 = MultiSelectionComboBox(self, maxSelections=4)
        self.comboBox2.setPlaceholderText(self.tr("选择礼装"))
        self.comboBox2.setMaxVisibleItems(9)
        # 下限与苹果框一致（90）：宽度本就随选中项文本自适应，下限过高会让
        # 只选一个时也占到两个的宽度
        self.comboBox2.setMinimumWidth(90)
        self.comboBox2.setMaximumWidth(240)
        self.hBoxLayout.addWidget(self.comboBox2, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(16)

        if texts:
            if isinstance(texts, (tuple, list)):
                texts1, texts2 = texts[:2]
            else:
                raise ValueError("texts must be a tuple or list containing two elements")
            if texts1:
                # 苹果选项按 APPLE_CHIPS 顺序带图（金银蓝铜彩），下拉列表项显示对应图片
                set_combo_item(self.comboBox1, texts1, icons=[QIcon(m.path()) for m in APPLE_CHIPS])
            if texts2:
                # 礼装选项图取 assets/images/reisou 同名模板（'event_ce'占位项无图）
                set_combo_item(self.comboBox2, texts2, icons=[
                    QIcon(p) if (p := named_icon_path('reisou', k)) else None
                    for k in texts2])

        if self.configname1:
            set_combo_by_data(self.comboBox1, cfg.get(self.configname1))
        if self.configname2:
            self.comboBox2.setCurrentData(cfg.get(self.configname2) or [])

        self.comboBox1.currentIndexChanged.connect(self._onComboBox1IndexChanged)
        self.comboBox2.currentIndexChanged.connect(self._onComboBox2IndexChanged)

    def _onComboBox2IndexChanged(self, index: int):
        if self.configname2:
            # 存储值（userData）而非显示文本，翻译不影响配置
            cfg.set(self.configname2, self.comboBox2.selectedData())
    def setCurrentValue(self, value1 = None, value2 = None):
        """ 设置下拉框当前选中的值（按存储值匹配） """
        if value1 is not None:
            set_combo_by_data(self.comboBox1, value1)
        if value2 is not None:
            self.comboBox2.setCurrentData(value2)
class BasicSettingCard(ExpandGroupSettingCard):
    """qfluentwidgets 原生折叠卡：头部（图标/标题/状态副文本/展开箭头）由库自带；
    配置切换 TabBar 已迁至主窗口标题栏（view/components/config_tab_bar.py），
    头部 content 继续显示当前配置的任务状态（HomeInterface 统一 setContent）"""

    def __init__(self, parent=None):
        super().__init__(FIF.SETTING, self.tr('脚本设置'), self.tr('无任务'), parent)
        # 状态路由由 HomeInterface 统一按当前配置过滤（多开）
        self.battlecount = CfgRangeSettingCard(
            cfg.battleCount,
            FIF.SPEED_HIGH,
            self.tr("战斗次数"),
            self.tr("设置战斗次数"),
            parent=parent
        ) 
        self.battlesets = BattleSetsSettingCard(
            (cfg.eatApple, cfg.reisou),
            FIF.EXPRESSIVE_INPUT_ENTRY,
            self.tr('苹果和助战'),
            self.tr('选择什么苹果来补充体力，助战选择什么礼装'),
            texts=([*APPLE],[*IMG.REISOU.value]),
            parent=parent
        )
        self.freeDaily = CfgSwitchSettingCard(
            FIF.PEOPLE,
            self.tr('抽每日免费'),
            self.tr('开启时日常任务会抽每日友情池和剧情免费'),
            cfg.freeDaily,
            parent
        )
        self.useUpAP = CfgSwitchSettingCard(
            FIF.HEART,
            self.tr('清理剩余体力'),
            self.tr('连续战斗和过剧情直到体力耗尽'),
            cfg.useUpAP,
            parent
        )
        self.useTeapot = CfgSwitchSettingCard(
            FIF.CAFE,
            self.tr('使用茶壶'),
            self.tr('在编队和连续出击时设置茶壶，不改变风暴罐等其他道具的开关'),
            cfg.useTeapot,
            parent
        )
        self.eventPoints = PushSettingCardInt(
            self.tr('修改'),
            FIF.IOT,
            self.tr("活动点限制"),
            cfg.eventPoints,
            parent=parent
        )
        self.dailyQuest = DailyQuestSettingCard(
            (cfg.dailyQuest, cfg.ordealQuest, cfg.grandQuest),
            FIF.SEARCH,
            self.tr('日常任务'),
            self.tr('选择日常任务类型和关卡，无任务则不执行'),
            texts=([*DAILYQUEST],[*ORDEALQUEST],[*IMG.GRANDDUEL.value]),
            parent=parent
        )
        self.viewLayout.setContentsMargins(0, 0, 0, 0)
        self.viewLayout.setSpacing(0)
        self.addGroupWidget(self.battlecount)
        self.addGroupWidget(self.useUpAP)
        self.addGroupWidget(self.useTeapot)
        self.addGroupWidget(self.battlesets)
        self.addGroupWidget(self.eventPoints)
        self.addGroupWidget(self.freeDaily)
        self.addGroupWidget(self.dailyQuest)
        self.battlesets.comboBox1.currentIndexChanged.connect(self.__switchApple)
        signal.fresh_settings.connect(self.__freshSetting)
        # 头部 content 行（自启卡同款 | 分割）显示当前配置的任务运行摘要：
        # 任务 | 步骤 | 时长 | 战斗 | 掉落——任一任务运行才开 1s 定时（时长连续
        # 变化），空闲静止；步骤变化（set_content_for）与任务启停即同步
        signal.set_content_for.connect(self._onContentFor)
        task_service.submitted.connect(self._syncSummaryTimer)
        task_service.finished.connect(self._syncSummaryTimer)
        self._summaryTimer = QTimer(self)
        self._summaryTimer.setInterval(1000)
        self._summaryTimer.timeout.connect(self._refreshSummary)
        # 配置项摘要胶囊组：战斗数 + 三个开关（一子卡一枚），单行排布，
        # 超宽直接裁切不换行；开关以符号(✓开/✗关) + 配置名称表示，关闭为
        # 灰胶囊。各项 valueChanged 直接驱动刷新（界面改值与切配置 load
        # 后都即时生效）
        self.chipBar = QWidget(self.card)
        self.chipFlow = ChipFlowLayout(self.chipBar)
        self.configChips = [QLabel(self.chipBar) for _ in range(6)]
        for chip in self.configChips:
            chip.setObjectName('configChip')
            chip.setFixedHeight(22)
            self.chipFlow.addWidget(chip)
        self.card.vBoxLayout.removeWidget(self.card.titleLabel)
        titleRow = QHBoxLayout()
        titleRow.setContentsMargins(0, 0, 0, 0)
        titleRow.setSpacing(8)
        titleRow.addWidget(self.card.titleLabel, 0, Qt.AlignLeft | Qt.AlignVCenter)
        titleRow.addWidget(self.chipBar, 1)
        self.card.vBoxLayout.insertLayout(0, titleRow)
        # 已选礼装图放在摘要行右侧而非标题行：英文等长文案下标题行放不下
        # 5 个胶囊 + 4 张图，会把图标挤到第二行；摘要行通常有富余宽度
        self.reisouChip = QLabel(self.card)
        self.reisouChip.setFixedHeight(22)
        contentRow = QHBoxLayout()
        contentRow.setContentsMargins(0, 0, 0, 0)
        contentRow.setSpacing(8)
        self.card.vBoxLayout.removeWidget(self.card.contentLabel)
        self.card.contentLabel.setMinimumWidth(1)   # 摘要过长时让位给右侧图标
        contentRow.addWidget(self.card.contentLabel, 1, Qt.AlignLeft | Qt.AlignVCenter)
        contentRow.addWidget(self.reisouChip, 0, Qt.AlignRight | Qt.AlignVCenter)
        self.card.vBoxLayout.addLayout(contentRow)
        # SettingCard 尾部 stretch 会把标题行右侧全部空间吃掉（chipBar 只剩
        # sizeHint 100px）——把拉伸权交给 vBox，尾 spacer 归零
        self.card.hBoxLayout.setStretch(2, 1)
        self.card.hBoxLayout.setStretch(4, 0)
        self.card.installEventFilter(self)
        for item in (cfg.battleCount, cfg.useUpAP, cfg.useTeapot, cfg.eatApple,
                     cfg.freeDaily, cfg.dailyQuest, cfg.reisou):
            item.valueChanged.connect(self._refreshConfigChips)
        self._refreshConfigChips()

    def eventFilter(self, obj, e):
        """headerCard 尺寸变化时按流式胶囊实际行数同步头部高度"""
        if obj is self.card and e.type() == QEvent.Resize:
            QTimer.singleShot(0, self._adjustHeaderHeight)  # 等布局分配完宽度
        return super().eventFilter(obj, e)

    def _adjustHeaderHeight(self):
        """胶囊恒为单行（超宽裁切），同步 chipBar 与 headerCard 定高
        （下限 70 为原生单行高度；46 为 title 行外上下留白与 content 行）"""
        w = self.chipBar.width()
        if w > 0:
            h = self.chipFlow.heightForWidth(w)
            self.chipBar.setFixedHeight(h)
            self.card.setFixedHeight(max(70, h + 46))

    def _fillChip(self, chip, sym, text, on=True):
        """emoji/图片符号 + 配置名称。宽度 = 名称度量 + 固定符号区 28px（emoji
        实际渲染比 metrics 的 8px 宽，来自回退字体，另留右侧呼吸空隙）；
        sym 传 ':/...' 资源路径时改用富文本 <img>：高取字体 ascent 配
        vertical-align:middle——实测与 emoji 字形盒逐像素重合（基线对齐会
        撑行框/图上浮，均无法与 emoji 胶囊对齐）；宽按原图等比，胶囊宽改按
        图片实宽计算"""
        rich = sym.startswith(':')
        extra = 28
        if rich:
            h = chip.fontMetrics().ascent()
            pm = QPixmap(sym)
            extra = round(pm.width() * h / pm.height()) + 4    # 图宽 + 与名称间隔
            sym = f'<img src="{sym}" height="{h}" width="{extra - 4}" style="vertical-align:middle"/>'
        chip.setTextFormat(Qt.RichText if rich else Qt.PlainText)
        chip.setText(f'{sym} {text}')
        chip.setEnabled(on)
        chip.setFixedWidth(chip.fontMetrics().horizontalAdvance(text) + 20 + extra)

    def _refreshConfigChips(self, *_):
        """各子卡一枚胶囊，顺序与卡片堆叠一致：⚔️ 战斗数 / 清体力 / 茶壶 /
        苹果类型（<img> 随类型换图，tr_option 走 OptionTexts 译文）/ 免费池 /
        日常任务类型（无任务时不显示）；开关 = ✅开/❌关 + 配置名称，关闭
        胶囊呈灰色（disabled 态）；礼装图另排在摘要行右侧（_refreshReisouChip）"""
        t_free = self.tr('免费池')
        t_teapot, t_clearAP = self.tr('茶壶'), self.tr('清体力')
        t_times = self.tr('次')
        chips = iter(self.configChips)
        fill = self._fillChip
        fill(next(chips), '⚔️', f'{cfg.battleCount.value}{t_times}')
        mark = lambda on: '✅' if on else '❌'
        fill(next(chips), mark(cfg.useUpAP.value), t_clearAP, cfg.useUpAP.value)
        fill(next(chips), mark(cfg.useTeapot.value), t_teapot, cfg.useTeapot.value)
        fill(next(chips), APPLE_CHIPS[APPLE.get(cfg.eatApple.value, 3)].path(), tr_option(cfg.eatApple.value))
        fill(next(chips), mark(cfg.freeDaily.value), t_free, cfg.freeDaily.value)
        daily = next(chips)
        if cfg.dailyQuest.value == DAILYQUEST[0]:
            # 无任务不占位：英文文案下 6 枚胶囊会超出标题行宽度被挤到第二行
            daily.clear()
            daily.setFixedWidth(0)
            daily.hide()
        else:
            fill(daily, '📅', tr_option(cfg.dailyQuest.value))
            daily.show()
        self._refreshReisouChip()
        self._adjustHeaderHeight()

    def _refreshReisouChip(self):
        """已选礼装图横排（尺寸与下拉选项图标一致），无图时隐藏占位"""
        pms = []
        for name in cfg.reisou.value:
            p = named_icon_path('reisou', name)
            pm = QPixmap(p) if p else QPixmap()
            if not pm.isNull():
                pms.append(pm.scaledToHeight(22, Qt.SmoothTransformation))
        if not pms:
            self.reisouChip.clear()
            self.reisouChip.setFixedWidth(0)
            return
        gap = 4
        w = sum(pm.width() for pm in pms) + gap * (len(pms) - 1)
        canvas = QPixmap(w, 22)
        canvas.fill(Qt.transparent)
        painter = QPainter(canvas)
        x = 0
        for pm in pms:
            painter.drawPixmap(x, (22 - pm.height()) // 2, pm)
            x += pm.width() + gap
        painter.end()
        self.reisouChip.setPixmap(canvas)
        self.reisouChip.setFixedWidth(w)

    def _syncSummaryTimer(self, *_):
        """多开：按是否存在运行中任务启停定时器（单开结束不能停掉另一开的心跳）"""
        from .components.taskbar_manager import taskbar
        if taskbar.bar_names():
            self._summaryTimer.start()
        else:
            self._summaryTimer.stop()
        self._refreshSummary()

    def _onContentFor(self, config_name: str, content: str, _callback=None):
        """步骤文本变化立即刷新摘要（不等 1s 定时）"""
        if config_name == cfgGUI.currentCfg.value:
            self._refreshSummary()

    def _refreshSummary(self):
        """当前配置的任务运行摘要，写入头部 content 行（无任务时回退'无任务'）"""
        from .components.taskbar_manager import taskbar
        name = cfgGUI.currentCfg.value
        task, step = taskbar.task_and_step(name)
        if not task:
            self.card.setContent(self.tr('无任务'))
            return
        # tr() 独立赋值：pyside6-lupdate 不识别 f-string 内嵌的 tr() 调用
        t_time, t_battles, t_drops = self.tr('时长'), self.tr('战斗'), self.tr('掉落')
        parts = [f'{task}']
        if step:
            parts.append(f'{step}')
        ctx = get_context_by_name(name)
        if ctx is not None:
            try:
                r = ctx.task_manager.get_accumulated_result()
                parts.append(f'{t_time}: {r["time"]}')
                parts.append(f'{t_battles}: {r["battles"]}')
                parts.append(f'{t_drops}: {r["drop"]}')
            except Exception:
                pass
        self.card.setContent(' | '.join(parts))
    

    def addGroupWidget(self, widget: QWidget):
        widget.setFixedHeight(55)
        # 长翻译文本（如英文）下内容标签不可收缩，会把右侧控件顶出卡片导致裁切；
        # 允许内容标签收缩截断，并保留完整文本的悬停提示
        contentLabel = getattr(widget, 'contentLabel', None)
        if contentLabel is not None:
            contentLabel.setMinimumWidth(1)
            contentLabel.setToolTip(contentLabel.text())
        super().addGroupWidget(widget)
    def __switchApple(self):
        if self.battlesets.comboBox1.currentIndex() == 4:
            from .components.info_bar import resolve_ui_parent
            msg = MessageBox(self.tr('警告'),self.tr('确认使用肾结石补充体力？？？'), resolve_ui_parent())
            if msg.exec():
                return
            self.battlesets.comboBox1.setCurrentIndex(3)
    def __freshSetting(self):
        self.battlecount.setValue(cfg.battleCount.value)
        self.useUpAP.setValue(cfg.useUpAP.value)
        self.useTeapot.setValue(cfg.useTeapot.value)
        self.battlesets.setCurrentValue(cfg.eatApple.value, cfg.reisou.value)
        self.eventPoints.setValue(cfg.eventPoints.value)
        self.freeDaily.setValue(cfg.freeDaily.value)
        self.dailyQuest.setValue(cfg.dailyQuest.value, cfg.ordealQuest.value, cfg.grandQuest.value)

    def setExpand(self, isExpand: bool):
        """展开/收起时冻结上方会赢的卡片高度：页面进入滚动后 stretch 布局的
        空间重分配会让卡片区域整体上跳（除 banner 外），冻结后页面以滚动
        方式增长；收起时解除冻结恢复弹性占位。
        展开时同步把卡片顶部滚到视口上部——展开后无需再手动下滑即可见卡片。"""
        home = self.parent()
        lc = getattr(getattr(home, 'banner', None), 'linkCardView', None) if home is not None else None
        if lc is not None:
            if isExpand:
                lc.setFixedHeight(lc.height())
            else:
                lc.setMinimumHeight(0)
                lc.setMaximumHeight(0xFFFFFF)
        if isExpand:
            self._scrollToCardTop()
        super().setExpand(isExpand)

    def _scrollToCardTop(self):
        """把卡片顶部平滑滚到视口上部（留 8px 边距）。

        卡片顶部位置不随展开动画变化（高度向下增长），展开开始时即可确定
        目标滚动量，与 200ms 展开动画同步；卡片顶部已高于目标位置时不回滚。
        滚动区沿 parent 链向上查找——本卡片被 add 进 settingLayout 后 Qt
        已把它 reparent 到 scrollWidget（QFrame）而非滚动区。"""
        from PySide6.QtWidgets import QAbstractScrollArea
        p = self.parent()
        while p is not None and not isinstance(p, QAbstractScrollArea):
            p = p.parent()
        if p is None:
            return
        home = p
        content = home.widget()
        sb = home.verticalScrollBar()
        if content is None or sb is None:
            return
        card_top = self.mapTo(content, QPoint(0, 0)).y()
        target = max(0, card_top - 8)
        if sb.value() >= target:  # 卡片顶部已可见到足够高度，不回滚
            return
        ani = QPropertyAnimation(sb, b'value', self)
        ani.setDuration(200)  # 与展开动画同速
        ani.setEasingCurve(QEasingCurve.OutQuad)
        ani.setStartValue(sb.value())
        ani.setEndValue(target)
        ani.start()
        self._scrollAni = ani  # 防局部变量被 GC 中断动画

class BannerWidget(QWidget):

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setFixedHeight(300)

        self.vBoxLayout = QVBoxLayout(self)
        StyleSheet.BANNER_WIDGET.apply(self)
        self.logo = QPixmap(IMGUI.FGO.path())
        self.banner = QPixmap(IMGUI.BKG.path())
        self.linkCardView = LinkCardView(self)

        self.vBoxLayout.setSpacing(0)
        self.vBoxLayout.setContentsMargins(0, 20, 0, 0)
        self.vBoxLayout.addWidget(self.linkCardView, 1, Qt.AlignBottom)
        self.vBoxLayout.setAlignment(Qt.AlignLeft | Qt.AlignTop)

        self.linkCardView.addCard(
            IMGUI.SUMMER,
            self.tr('会赢的!'),
            self.tr('战胜人理，夺回人类未来前的胜利宣言！'),
            AUTHOR_URL
        )
        self._install_wheel_filter(self)
        self._install_wheel_filter(self.linkCardView)

    def _install_wheel_filter(self, widget):
        """递归安装 eventFilter 到 widget 及其所有子 QWidget"""
        widget.installEventFilter(self)
        for child in widget.findChildren(QWidget):
            child.installEventFilter(self)

    def eventFilter(self, obj, event):
        # 捕获滚轮事件并转发给最近的 QAbstractScrollArea 的 viewport，避免阻塞外层滚动
        if event.type() == QEvent.Wheel:
            from PySide6.QtWidgets import QAbstractScrollArea
            parent = self.parent()
            while parent is not None and not isinstance(parent, QAbstractScrollArea):
                parent = parent.parent()
            if parent is not None:
                QApplication.sendEvent(parent.viewport(), event)
                return True
        return super().eventFilter(obj, event)
    
    def paintEvent(self, e):
        super().paintEvent(e)
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.SmoothPixmapTransform | QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)

        path = QPainterPath()
        path.setFillRule(Qt.WindingFill)
        w, h = self.width(), self.height()
        path.addRoundedRect(QRectF(0, 0, w, h), 10, 10)
        path.addRect(QRectF(0, h-50, 50, 50))
        path.addRect(QRectF(w-50, 0, 50, 50))
        path.addRect(QRectF(w-50, h-50, 50, 50))
        path = path.simplified()

        gradient = QLinearGradient(0, 0, 0, h)

        if not isDarkTheme():
            gradient.setColorAt(0, QColor(207, 216, 228, 255))
            gradient.setColorAt(1, QColor(207, 216, 228, 0))
        else:
            gradient.setColorAt(0, QColor(0, 0, 0, 255))
            gradient.setColorAt(1, QColor(0, 0, 0, 0))
            
        painter.fillPath(path, QBrush(gradient))

        pixmap = self.banner.scaled(
            self.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        painter.setClipPath(path)
        painter.drawPixmap(0, 0, pixmap)


class HomeInterface(DraggableScrollArea):

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.banner = BannerWidget(self)
        self.view = QWidget(self)
        self.vBoxLayout = QVBoxLayout(self.view)
        self.settingLayout = QVBoxLayout()

        self.__initWidget()
        self.loadSamples()
        self.vBoxLayout.addLayout(self.settingLayout,0)
        signal.set_status_for.connect(self._onSetStatusFor)
        signal.fresh_settings.connect(self._onFreshSettings)

    def _onSetStatusFor(self, config_name: str, status: str):
        """多开：状态卡只显示当前选中配置的状态（文本并入运行摘要行统一刷新）"""
        if config_name == cfgGUI.currentCfg.value:
            self.settingGroup._refreshSummary()

    def _onFreshSettings(self, *args):
        """tab 切换/配置刷新后同步状态卡显示（文本并入运行摘要行统一刷新）"""
        self.settingGroup._refreshSummary()

    def __initWidget(self):
        self.view.setObjectName('view')
        self.setObjectName('homeInterface')
        StyleSheet.HOME_INTERFACE.apply(self)

        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setWidget(self.view)
        self.setWidgetResizable(True)

        self.vBoxLayout.setContentsMargins(0, 0, 0, 36)
        self.vBoxLayout.setSpacing(36)
        self.vBoxLayout.addWidget(self.banner)
        self.vBoxLayout.setAlignment(Qt.AlignTop)

        self.settingLayout.setContentsMargins(36, 0, 36, 0)
        self.settingLayout.setSpacing(20)

        self.settingGroup = BasicSettingCard(self)
        # 展开动画每帧同步视图高度：布局滞后一帧会挤压轮播行（页面抖动）
        self.settingGroup.expandAni.valueChanged.connect(lambda _: self.view.adjustSize())

        self.settingLayout.addWidget(self.settingGroup)

    def loadSamples(self):
        basicInputView = CarouselCardView(self.view)
        basicInputView.addSampleCard(
            icon=IMGUI.BBSSR1,
            title=self.tr("日常任务"),
            content=self.tr("根据设定完成每日任务"),
            routeKey="daily",
            index=0
        )
        basicInputView.addSampleCard(
            icon=IMGUI.BBSSR6,
            title=self.tr("开始战斗"),
            content=self.tr("根据设定重复刷本"),
            routeKey="battle",
            index=1
        )
        basicInputView.addSampleCard(
            icon=IMGUI.BB1,
            title=self.tr("过主线"),
            content=self.tr("自动过主线或者类主线"),
            routeKey="main",
            index=2
        )
        basicInputView.addSampleCard(
            icon=IMGUI.BBDUBAI1,
            title=self.tr("清理Free"),
            content=self.tr("自动清理free本"),
            routeKey="free",
            index=3
        )
        basicInputView.addSampleCard(
            icon=IMGUI.BBSSR4,
            title=self.tr("首通关卡"),
            content=self.tr("获取当前列表首通奖励"),
            routeKey="first",
            index=4
        )
        self.vBoxLayout.addWidget(basicInputView)
