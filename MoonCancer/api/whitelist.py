# coding: utf-8
"""只读谓词白名单（契约《api-contract.md》附录 D 全表照抄，不自创）。

来源：scripts/detect/regions.py（ScreenKnowledgeMixin）+ scripts/detect/
detector.py 公开方法。query_state / detect_catalog 只放行本表。

- QUERYABLE：无副作用的只读谓词（附录 D「纳入」主表）；
- ARCHIVE_SIDE_EFFECT：命中即写现场截图（良性，附录 D「纳入」的
  archive 标注项：getKizunaLevel/isSpecialDropSuspended）；
- EXCLUDED：附录 D「排除」表（名称→理由），供目录/文档解释为何不可查。

可查全集 = QUERYABLE | ARCHIVE_SIDE_EFFECT。
"""

# ---- 纳入（无副作用）----
QUERYABLE = {
    # 主界面 / 终端
    'isMenu', 'isTerminal',
    # 关卡列表族
    'isQuestList', 'isQuestListEnd', 'isQuestClose', 'isQuestBack', 'isQuestOPen',
    # 回合开始 / 指令卡界面
    'isTurnBegin', 'isAttackBack',
    # 编队
    'isBattleFormation', 'isNeedFormationServant',
    # 助战族
    'isChooseFriend', 'isFriend', 'isFriendex', 'isNoFriend', 'isFriendListEnd',
    'isAssistReisou', 'isGrandAssist',
    # 结算 / 战斗状态
    'isNext', 'isBattleFinished', 'isCompleteDirectly', 'isBattleContinue',
    'isBattleTips', 'isBattleDefeated',
    # AP 族（getCurrentAP 需终端界面）
    'isApEmpty', 'isEatComfirmation', 'isQuestAP', 'getCurrentAP',
    # 仓库 / 风暴罐
    'isTheWarehouseFull', 'isInsufficientStormCanisters', 'getStormCanisters',
    # 彩虹箱
    'isSpecialDropRainbowBox',
    # 弹窗族
    'isPopClose', 'isCloseTips', 'isNotice', 'isForward', 'isUpdate',
    'isAppUpdate', 'isDataUpdate', 'isGameAnnounce', 'isInformationUpdate',
    # 剧情（optionBars 返回像素 y 中心数组）
    'isSkip', 'isOption', 'isDailogue', 'optionBars',
    # 维护 / 断线
    'isMaintian', 'isNetworkError',
    # 导航族
    'isDetails', 'isHideTaskico', 'isTiamat', 'isGoto', 'isBackInterlude',
    'isChapterClearance', 'isFirstPassed', 'isNotFree', 'isFree', 'isRedDot',
    # 白纸化地球 / 冠位战
    'isOrdealCall', 'getOrdealCall', 'isGrandDuel', 'isGrandNext', 'findGrandClass',
    # 下一个任务定位（findNextOne/findRedDot 见排除表：实现含屏幕滑动）
    'isNextOne',
    # 召唤族
    'isFpSummon', 'isMainGacha', 'isGachaFinish', 'isfreeDaily', 'isFpDaily',
    # 好友申请
    'isAddFriend',
    # 多血条 / 毅力
    'isMultiStreaks', 'isGuts',
    # 茶壶（setTeapot 名不副实：只读返回开关坐标）
    'isUseTeapot', 'setTeapot',
    # 队伍序号
    'getTeamIndex',
    # 回合 / 面（JP 实现不同）
    'getTurn', 'getStage', 'getTotalStage',
    # 我方数值
    'getAllServanthp', 'getFieldServantHp', 'getAllServantLevel', 'getServantCount',
    # 复合信息 [(name, lv, hp), ...]
    'getCurrentServantInfo', 'getCurrentEnemyInfo',
    # 敌方数量
    'getEnemyCount',
    # 结算数值
    'getQP', 'getEventPoint',
    # 关卡标题 OCR
    'getQuestTitle',
    # 迦勒底之门
    'isChaldeaDoor',
}

# ---- 纳入（side_effect: archive——命中即写现场截图，良性）----
ARCHIVE_SIDE_EFFECT = {'getKizunaLevel', 'isSpecialDropSuspended'}

# ---- 排除（附录 D「排除」表，名称 → 理由）----
EXCLUDED = {
    'setupFriend': '写线程本地 watcher 状态',
    'isFriendChange': '依赖 setupFriend 先调用',
    'findFriend': '置 isgrandbattle 实例标志；带业务参数',
    'waitMotinStable': '阻塞最长 10s',
    'save': '写文件',
    'show': 'UI 预览',
    'drawPositionGroups': 'UI 预览/调试绘制',
    'snapshotTest': '测试用',
    'comparePositions': '参数化原语，无参调用无意义（battle 工具内部使用）',
    'findTargetOnMap': '参数化原语，无参调用无意义（battle 工具内部使用）',
    'getLvAndName': '纯字符串工具函数',
    'findNextOne': '实现经 findTargetOnMap 螺旋搜索，未命中会连续滑动屏幕（输入副作用，观察层禁触）',
    'findRedDot': '实现经 findTargetOnMap 螺旋搜索，未命中会连续滑动屏幕（输入副作用，观察层禁触）',
}


def queryable_all() -> frozenset:
    """可查全集（白名单 + archive 标注项）"""
    return frozenset(QUERYABLE | ARCHIVE_SIDE_EFFECT)
