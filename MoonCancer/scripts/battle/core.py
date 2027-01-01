
from PySide6.QtCore import QCoreApplication
from common.const import ORDEALQUEST, DAILYQUEST, TaskType, PlanType
import logging,time,os,json
from scripts.battle.fuse import fuse  # 熔断机制
from scripts.detect.detector import XDetect as Detect
from scripts.notify import set_content as notify_set_content, tray_notify
from common.logger import get_logger,logit,log_dir, log_meta
from scripts.task.schedule import schedule, ScriptStop
from scripts.task.cancellation import StopKind  # 停滞信号种类标注（设计 §4.2：STALL 触发即停）
from scripts.battle.cheat import DEFAULT_ATK,DEFAULT_HP,DEFAULT_HPUL,DEFAULT_NPL
from common.config import cfgGUI
from scripts.voice.tts import PlotReader
from scripts.battle.runtime import (  # 任务生命周期与上下文解析
    _resolve_ctx, get_current_task, get_plan_type, update_battle_result, serialize, open_fgo, enhance_from_screen)

logger=get_logger('Core')

# 编队停滞看门狗阈值（tick 数）：formation 循环每轮 touch(1000ms)+OCR ≈2.5~3s。
# 10 tick ≈30s——真机回归（2026-11-28）：幕间/首通 boss 开场演出（开场对话
# 逐格推进 + 敌方满充能先行动画/宝具）普遍超过 30s，连续三个任务入场即被杀
# （Stop_*.png 均为第 1 回合敌方开场、攻击按钮未出）。放宽到 40 tick ≈2 分钟：
# 长开场能活过去，真流程卡死依然 ~2 分钟内触发即停、终态照常上报。
STALL_WATCHDOG_TICKS = 40
# 连续进入从者选择界面上限：点“关闭”返回后仍反复被拉进从者选择（如关卡「编制需符合要求」），
# 达到阈值判定编队不符合关卡要求，按停滞停止并给出明确原因
SERVANT_SELECT_LIMIT = 3


from scripts.task.context import current_device  # 模块内 device 的运行时解析（多开各任务独立）


def attack_key_loop(check, perform, limit=20):
    """攻击键等待循环（turnProc 埋点）：check() 命中即返回，连续 limit 次未命中
    → ScriptStop(kind=STALL)（攻击界面未出现）。

    停滞信号（设计 §4.2）——触发即停，终态经 API 同步返回；原 while 无上限，
    攻击界面持续不出时熔断抓不住（检测持续命中"识别得到但流程不推进"模式 B）。
    抽为模块级纯函数：计数→抛逻辑以参数注入，离线可单测（core 导入链重）。
    先置停止令牌再抛：同 Battle.formation——异常被 manager 消费后 kind 经令牌
    恢复到 ctx.last_stop / task.finished（service._run_task 收尾读取）。"""
    for _ in range(limit):
        if check():
            return
        perform()
    schedule.stop('攻击界面未出现', kind=StopKind.STALL)
    raise ScriptStop('攻击界面未出现', kind=StopKind.STALL)


# ==================== QUEST_STUCK 卡关看门狗（设计 §9.1 / 契约 §4 事件表） ====================
# 触发条件本期仅实现"同一面超过 N 回合未推进"；设计另列"敌方血量不变/战斗失败"
# 两个条件不实现（OCR 血量噪声大、战斗失败≠卡关有歧义），留待校准。

QUEST_STUCK_PREFIX = 'QUEST_STUCK'   # 存档目录名前缀（契约 §3.4 卡关现场；/v1/shots/{id} 白名单段兼容）


def quest_stuck_hit(stage_turn, threshold, stage_ocr_ok=True):
    """卡关决策（纯函数，离线单测）：同一面 stage_turn 是否已超过阈值 threshold。

    - threshold <= 0 → 关闭（cfg 读取失败按 0 兜底，同关闭）；
    - stage_ocr_ok=False → 本回合面数 OCR 失败，不计入（保守：读不到面数的
      回合不作为卡关证据，OCR 抖动不误杀——设计 §9.1 保守计数）。
    - 其余按"超过 N 回合"字面语义：stage_turn > threshold 才触发（第 N 回合
      本身放行）。"""
    if threshold <= 0:
        return False
    if not stage_ocr_ok:
        return False
    return stage_turn > threshold


def quest_stuck_logs_root():
    """卡关存档基准目录（logs/）：与 api 层 server._logs_dir 同一约定（scripts 层
    不得 import api，本地按同一规则解析）——源码模式仓库根/logs（绝对路径锚定，
    不随进程 CWD 漂移）；锚点不在仓库布局（打包模式）时回退 cwd 相对 ../logs
    （与 common.logger 的 log_dir 同约定，主程序启动 chdir 后语义一致）。"""
    pkg_rel = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', 'logs'))
    if os.path.isdir(pkg_rel):
        return pkg_rel
    return os.path.abspath('../logs')


def _default_shot_saver(path_no_ext):
    """默认取帧存档：当前检测帧全屏写入 {path}.png（Detect.save 的落盘链路——
    帧经 XDetect._crop 全屏裁剪、cv2.imwrite PNG 压缩 9；但锚定本调用传入的
    绝对路径而非 common.logger 的 CWD 相对 log_dir，与存档根的绝对锚定一致）。
    设备已断/检测层异常一律返回 None（少一张图不阻断停止链路）。"""
    try:
        from scripts.detect.detector import XDetect as Detect
        import cv2
        frame = Detect()._crop((0, 0, 1, 1), refresh=True)
        path = f'{path_no_ext}.png'
        if cv2.imwrite(path, frame, [int(cv2.IMWRITE_PNG_COMPRESSION), 9]):
            return path
    except Exception:
        pass
    return None


def quest_stuck_archive(*, cfg_name, reason, threshold, turn=None, stage=None,
                        stage_turn=None, quest_pos=None, quest_notes=None,
                        ctx=None, logs_root=None, shot_saver=None,
                        second_shot_delay=1.0, now=None):
    """卡关现场存档：logs/QUEST_STUCK_{ts}/（shot_001.png/shot_002.png/context.json）。

    - 目录名前缀 QUEST_STUCK_、时间戳与 Fuse_*/Stop_* 截图命名风格对齐
      （%Y-%m-%d_%H.%M.%S 本地时间）；
    - shot_001 = 触发时帧；shot_002 = 稳定一拍后的第二帧（second_shot_delay
      秒，schedule.sleep 可响应停止；取失败仅少一张图）；
    - context.json：{ts, cfg, quest_pos, turn, stage, stage_turn, threshold,
      reason, quest_notes}（蛇形字段；quest_notes 供后续 AI 代打注入 prompt，
      设计 §9.2 攻略知识源，不可信输入）；
    - shots 引用为相对 logs/ 的安全路径（QUEST_STUCK_{ts}/shot_00N.png），
      GET /v1/shots/{id} 白名单允许一层子目录，直读；
    - 摘要 {'reason','turn','stage','shots'} 经 setattr 写回 ctx.last_stuck
      （api 层 quest.stuck 事件读取；桩 ctx 无该属性也不炸——setattr 建新属性）；
    - 存档失败不阻断调用方（看门狗本职是触发即停，存档尽力而为）：异常吞掉
      仅记日志，返回 None。

    返回写回 ctx.last_stuck 的摘要 dict（失败为 None）。"""
    ts = time.strftime('%Y-%m-%d_%H.%M.%S', time.localtime(now if now is not None else time.time()))
    root = logs_root if logs_root is not None else quest_stuck_logs_root()
    archive_dir = os.path.join(root, f'{QUEST_STUCK_PREFIX}_{ts}')
    summary = {'reason': reason, 'turn': turn, 'stage': stage, 'shots': []}
    try:
        os.makedirs(archive_dir, exist_ok=True)
        saver = shot_saver if shot_saver is not None else _default_shot_saver
        for name, delay in (('shot_001', 0.0), ('shot_002', second_shot_delay)):
            if delay > 0:
                schedule.sleep(delay)   # 等一拍再取第二帧（可响应停止令牌）
            saved = saver(os.path.join(archive_dir, name))
            if saved:
                # 统一相对 logs/ 的引用形状（契约 shots: [ref]；正斜杠跨平台稳定）
                summary['shots'].append(os.path.relpath(saved, root).replace(os.sep, '/'))
        context = {'ts': ts, 'cfg': cfg_name, 'quest_pos': quest_pos, 'turn': turn,
                   'stage': stage, 'stage_turn': stage_turn, 'threshold': threshold,
                   'reason': reason, 'quest_notes': quest_notes}
        with open(os.path.join(archive_dir, 'context.json'), 'w', encoding='utf-8') as f:
            json.dump(context, f, ensure_ascii=False, indent=2)
        if ctx is not None:
            try:
                ctx.last_stuck = summary    # setattr：无该属性的桩 ctx 也不炸
            except Exception as e:
                logger.debug(f'last_stuck 写回失败（忽略）: {e!r}')
        logger.warning(f"卡关现场已存档: {archive_dir} shots={summary['shots']}")
        return summary
    except ScriptStop:
        raise       # 停止信号不得被存档吞掉（第二帧 sleep 期间用户停止等竞态：停止优先）
    except Exception as e:
        logger.warning(f'卡关现场存档失败（不阻断停止链路）: {e!r}')
        return None






@logit(logger,logging.INFO)
def select_order_card():
    res = Detect().comparePositions(((0.1,0.65),(0.3,0.65),(0.5,0.65),(0.7,0.65),(0.904,0.65)), range=0.05, threshold=.07)
    logger.info(f"comparePositions {res}")

    # 单次遍历：同时记录各组索引和按首次出现顺序的组 id
    groups = {}
    order = []
    for i, g in enumerate(res):
        groups.setdefault(g, []).append(i)
        if g not in order:
            order.append(g)
            if len(order) == 3:
                # 直接返回按首次出现顺序的三张卡的首索引
                return [groups[gid][0] for gid in order]

    # 只有两类分组：按首次出现的组顺序做轮询取索引（交替取，直到够三张）
    if len(groups) == 2:
        sel = []
        iterators = {g: iter(groups[g]) for g in order}
        i = 0
        while len(sel) < 3:
            g = order[i % 2]
            try:
                sel.append(next(iterators[g]))
            except StopIteration:
                # 当前组用完就尝试另一个组
                other = order[(i + 1) % 2]
                try:
                    sel.append(next(iterators[other]))
                except StopIteration:
                    break
            i += 1
        return sel[:3]

    # 只有一类分组：直接取该组前3张
    if len(groups) == 1:
        g = next(iter(groups))
        return groups[g][:3]

    return None
class NavigationError(RuntimeError):
    """导航失败（入口/职阶未找到）；API 层转为 INTERNAL。"""


def _check_deadline(deadline, label):
    if deadline is not None and time.monotonic() > deadline:
        raise TimeoutError(f'{label}超时')


def _wait_until(predicate, timeout, label, interval=0.1):
    """轮询直到 predicate 为真；timeout=None 保持原有无限等待行为。"""
    deadline = None if timeout is None else time.monotonic() + timeout
    while not predicate():
        _check_deadline(deadline, label)
        schedule.sleep(interval)


def back_to_home(timeout=None):
    if Detect(.5).isTerminal():
        current_device().touch((0.98,0.145),500)
        return
    current_device().touch((0.93,0.9),800)
    current_device().perform('X',(1000,))
    _wait_until(lambda: Detect(.5).isMenu(), timeout, '等待主界面')

def planting_apples():
    "种苹果，合成体力"
    while not Detect(1, .3).isApEmpty(): current_device().perform('M',(500,))
    count = Detect().getplantCount()
    if count == 0 or count is None:
        logger.info('没有苹果可种')
        current_device().perform(' ',(500,))
        return
    keys = 'L' + 'W' * count + 'L'
    current_device().perform(keys,(500,))
    _wait_until(lambda: Detect(.5).isPopClose(), 5, '等待种苹果弹窗关闭')
    current_device().perform('JZ',(500,))
    logger.info(f'种苹果完成，种{count}个')
    return True

@serialize
def daily_gacha():
    "抽友情池"
    while Detect(0,1).isMenu():
        current_device().touch((0.93,0.9),800)
    current_device().perform('Z',(1000,))
    while not Detect(.5).isMenu():pass
    while True:
        if Detect(0,1.5).isFpSummon():
            while Detect.cache.isFpDaily():
                current_device().touch((0.5,0.7), 800)
                current_device().perform('K',(3000,))
                while not Detect(.5,.5).isGachaFinish():current_device().press(' ')
                current_device().perform('\x67',(1200,))
            logger.info('友情池抽取完成')
        if Detect(0,1.5).isMainGacha():
            if Detect.cache.isfreeDaily():
                current_device().touch((0.4,0.7), 800)
                current_device().perform('K',(3000,))
                while not Detect(.5).isGachaFinish():current_device().press(' ')
            else:logger.info('剧情池抽取完成')
            break
        if x:= Detect().isCloseTips():
            current_device().touch(x)
        if (p:=Detect().isPopClose()):
            current_device().touch(p)
        current_device().press('\xBC')
    current_device().perform('\x67',(1200,))
    back_to_home()

def _stop_stalled(reason):
    schedule.stop(reason, kind=StopKind.STALL)
    raise ScriptStop(reason, kind=StopKind.STALL)


def _wait_support(timeout, *, confirm=False):
    """等目标界面就绪。合职阶已选中、刷新后好友相同都不要求像素变化。"""
    deadline = time.monotonic() + timeout
    while True:
        frame = Detect()
        if frame.isBattleFormation() or frame.isTurnBegin():
            return 'left'
        if frame.isEatComfirmation():
            if confirm:
                return 'confirm'
        elif not confirm:
            if frame.isFriend():
                logger.debug('助战列表已就绪')
                return 'ready'
            if frame.isNoFriend():
                return 'empty'
        if time.monotonic() >= deadline:
            return None
        schedule.sleep(0.4)


class Battle(metaclass=log_meta(logger)):
    """战斗主程序控制类
    """
    summary: dict | None = None

    def __init__(self, cfg=None):
        """初始化主程序实例

        参数:
            cfg: 本任务依赖的配置实例，由调用方注入（多开各任务传入各自的
                配置快照）；缺省时回退全局代理按当前线程上下文解析
        """
        self._cfg = cfg
        self.ce = current_device().ce

    @property
    def cfg(self):
        """任务配置：优先使用注入的实例，否则按当前线程上下文解析"""
        if self._cfg is not None:
            return self._cfg
        from common.config import cfg as cfg_proxy
        return cfg_proxy

    def __call__(self, questPos=None, count = None):
        """主程序执行入口
        参数:
            questPos: 初始任务坐标
            count: 刷本总数
        返回:
            True: 次数或体力耗尽（正常完成）
            None: 仓库满、道具不足等（不能继续）
            False: 战斗失败等错误
        """
        self.questPos = questPos
        self.prepare(count)
        logger.info(f"本轮战斗总数：{self.battleCount}")
        notify_set_content(QCoreApplication.translate('fgoCore', '本轮战斗总数：{}').format(self.battleCount), None)
        self.servantCount = -1
        while True:
            self.reisou = self.cfg.get(self.cfg.reisou)
            while True:
                self.checkCrash()
                # 状态1: 检测主界面
                if Detect(.3).isMenu():
                    # 开始新战斗
                    notify_set_content(QCoreApplication.translate('fgoCore', '主界面'), None)
                    if Detect.cache.isDetails():current_device().press('\xDE')
                    if (res:= self.PrewarInspection()) is None: return
                    elif res is False: return False
                    if get_current_task() == TaskType.DAILY.value and Detect.cache.isInsufficientStormCanisters():
                        return logger.info('Insufficient Storm Canisters or The warehouse is full.')
                    notify_set_content(QCoreApplication.translate('fgoCore', '选择助战'), None)
                    self.chooseFriend()
                    self.formation()
                    break
                elif Detect.cache.isChooseFriend():
                    notify_set_content(QCoreApplication.translate('fgoCore', '选择助战'), None)
                    self.chooseFriend()
                    self.formation()
                    break
                elif Detect.cache.isBattleFormation():
                    notify_set_content(QCoreApplication.translate('fgoCore', '编队界面'), None)
                    self.formation()
                    break
                # 状态4: 回合开始
                elif Detect.cache.isTurnBegin():
                    notify_set_content(QCoreApplication.translate('fgoCore', '战斗中'), None)
                    break
                if Detect(0.5,0.3).isApEmpty() and not self.eatApple():
                    return 
                schedule.sleep(0.5)
                # 默认操作: 保持活跃
                # device.press('\xBB')
            if not self.battleProc(): return None
            logger.info(f'剩余战斗数：{self.battleCount}')
            notify_set_content(QCoreApplication.translate('fgoCore', '剩余战斗数：{}').format(self.battleCount), None)
            self.ce.clean_all_address()
            cont_res = self.continuousBattle()
            if cont_res is None:
                return None
            elif not cont_res:
                return True
            _resolve_ctx().reload_config()

    @property
    def result(self):
        """获取任务执行结果 - 仅包含战斗次数和掉落物品信息
        """
        return {
            'battles': self.battleAmount - self.battleCount,
            'drop': self.drop,
        }

    def report_progress(self):
        """上报自上次上报以来的单场增量（战斗数/掉落）给 task_manager。

        update_battle_result 为增量累加语义，必须传增量而非累计快照；
        无变化（如 Main 收尾二次调用）时不重复上报。"""
        battles = (self.battleAmount - self.battleCount) - self._reported_battles
        drop = self.drop - self._reported_drops
        if not battles and not drop:
            return
        update_battle_result({'battles': battles, 'drop': drop})
        if self.summary is not None:
            self.summary['battles_completed'] += battles
        self._reported_battles += battles
        self._reported_drops += drop

    def prepare(self,count = None):
        """初始化统计数据
        """
        self.ce.clean_all_address()
        self.start = time.time()
        self.drop = 0
        # 已上报给 task_manager 的进度基线：update_battle_result 是增量累加语义，
        # 而 self.result 是本 run 的累计值快照——直接传会虚高（3 场显示 1→3→6）
        self._reported_battles = 0
        self._reported_drops = 0
        self.battleAmount = self.battleCount = count if count is not None else self.cfg.battleCount.value# 总战斗次数
        self.appleKind = self.cfg.APPLEKIND
        self.useUpAP = self.cfg.useUpAP.value
        self.useTeapot = self.cfg.useTeapot.value
    
    def PrewarInspection(self):
        """战前检查
        返回:
            None: 无法继续（仓库满、AP/苹果耗尽——调用方按任务终止处理，不算失败）
            True: 检查通过
        """
        logger.debug('PrewarInspection')
        notify_set_content(QCoreApplication.translate('fgoCore', '战前检查'), None)
        schedule.sleep(0.4)
        quest_ap = Detect.cache.isQuestAP()
        if self.summary is not None:
            # 识别区域仅对应首行，不能把它当作用户选择的其他行的消耗。
            self.summary['ap_required'] = quest_ap if self.questPos in (None, 0) else None
        if isinstance(quest_ap, int):
            self.onQuestEntered()   # 进关钩子：AP 识别成功即弹窗在屏（Main 读标题直连）
            if isinstance(self.questPos,tuple):
                current_device().touch(self.questPos)
            elif isinstance(self.questPos,int) and 0<=self.questPos<=2:
                current_device().press('84L'[self.questPos])
            else:
                current_device().press('8')
            self.questPos = 0
        else:
            return True
        i=0
        while i<3:
            if Detect.cache.isTheWarehouseFull():
                return logger.info('The warehouse is full.')  # 仓库满，不能继续
            if Detect(0.5,0.3).isApEmpty():
                notify_set_content(QCoreApplication.translate('fgoCore', '吃苹果恢复体力'), None)
                if not self.eatApple():
                    if get_plan_type() == PlanType.HALT:
                        return False  # 挂机：体力/苹果耗尽，本轮结束，交由任务管理器等待恢复
                    return None   # AP/苹果耗尽：计划性耗尽或资源不足，按任务终止（警告）处理，不算失败
            if Detect(0,0.8).isBattleTips():current_device().press('K')
            i+=1
        return True

    def onQuestEntered(self):
        """进关钩子：关卡弹窗在屏（AP 识别成功）时触发；战斗类任务无剧情朗读，空实现"""

    def checkTeapot(self):
        # 多项时无论轮播到哪个道具都能打开设置。单项会直接切换，先记住原状态。
        switch = (0.69, 0.95)
        for delay in (0, 0.2, 0.2):
            frame = Detect(delay)
            if not frame.isBattleFormation():
                return
            before = frame.isUseTeapot(teapot_only=False, refresh=False)
            if before is not None:
                break
        else:
            return
        current_device().touch(switch, 1200)
        for attempt in range(3):
            frame = Detect(0.3 if attempt else 0)
            if p := frame.isPopClose():
                for coord in frame.setTeapot(self.useTeapot):
                    current_device().touch(coord, 400)
                current_device().touch(p, 200)
                return
            if not frame.isBattleFormation():
                continue
            # 只对茶壶应用配置。风暴罐等单项若被切换，恢复点击前的状态。
            enabled = frame.isUseTeapot(refresh=False)
            target = self.useTeapot
            if enabled is None:
                enabled = frame.isUseTeapot(teapot_only=False, refresh=False)
                target = before
            if enabled is None or (enabled == before and attempt < 2):
                continue
            if enabled == target:
                return
            break
        else:
            _stop_stalled('点击道具开关后未能确认设置状态')

        current_device().touch(switch, 1000)
        for delay in (0, 0.3, 0.3):
            frame = Detect(delay)
            if frame.isBattleFormation() and frame.isUseTeapot(teapot_only=False, refresh=False) == target:
                return
        _stop_stalled('未能确认道具开关已恢复或设置成功')

    def _leave_servant_select(self, delay):
        # 旧资源清单可能尚无此谓词，热重载后下一轮自动恢复。
        detect = getattr(Detect.cache, 'isServantSelect', None)
        if detect is None:
            if not getattr(self, '_warned_servant_select', False):
                logger.warning('检测资源缺少 isServantSelect，跳过从者选择检测')
                self._warned_servant_select = True
            return False
        if not detect():
            return False
        self._servant_select_hits += 1
        logger.info(f'进入从者选择界面，返回编队（第 {self._servant_select_hits} 次）')
        current_device().press('\x1B')
        schedule.sleep(delay)
        if self._servant_select_hits >= SERVANT_SELECT_LIMIT:
            _stop_stalled('编队不符合关卡要求')
        return True

    def formation(self):
        fuse.stall_reset(STALL_WATCHDOG_TICKS)
        self._servant_select_hits = 0
        while not Detect().isTurnBegin():
            if self._leave_servant_select(2):
                continue
            if Detect.cache.isBattleFormation():
                if get_current_task() == TaskType.DAILY.value and DAILYQUEST.index(self.cfg.dailyQuest.value) == 1:
                    if Detect.cache.getTeamIndex() != 1:
                        current_device().press('\x70')
                        while not Detect(.2).isBattleFormation(): pass
                self.checkTeapot()
                self.servantCount = Detect.cache.getServantCount()
                logger.info(f'ServantCount: {self.servantCount}')
                current_device().perform('  ', (2000, 3000))
                notify_set_content(QCoreApplication.translate('fgoCore', '等待战斗开始'), None)
                # 停滞信号（设计 §4.2）——触发即停，终态经 API 同步返回
                # （原达阈值仅弹托盘提醒，无人值守不可感知）。先置停止令牌再抛：
                # 本异常被 manager._task_wrapper 消费为 TaskResult(None)，令牌的
                # cancel 首次生效语义保证 STALL 经 ctx.last_stop / task.finished
                # 恢复到 API 终态（service._run_task 收尾读取）
                if fuse.stall_tick():
                    schedule.stop('编队停滞', kind=StopKind.STALL)
                    raise ScriptStop('编队停滞', kind=StopKind.STALL)
            else:
                current_device().perform(' ',(1000,))
            schedule.sleep(2)

    @logit(logger,logging.INFO)
    def continuousBattle(self):
        """判断是否继续战斗
        返回:
            True: 继续战斗
            False: 次数或体力耗尽（正常完成）
            None: 仓库满、道具不足等（不能继续）
        """
        self.useUpAP = self.cfg.useUpAP.value
        while 1:
            self.checkCrash()
            current_device().perform(' ',(500,))
            if Detect().isAddFriend(): current_device().perform('X', (300,)) #不申请好友
            #TODO :强化本开放提示可能误判
            elif Detect.cache.isInsufficientStormCanisters():
                current_device().press('H')
                return logger.info('Insufficient Storm Canisters')  # 道具不足，不能继续
            elif Detect.cache.isBattleContinue():
                if self.eventPoints:
                    current_device().press('F')
                    return logger.info("Event points have been reached")
                if self.battleCount <= 0 and not self.useUpAP:  # 达到战斗次数限制
                    current_device().press('F')
                    logger.info('Operation Unit Completed')
                    return False  # 次数耗尽，正常完成
                for coord in Detect().setTeapot(self.useTeapot):
                    current_device().touch(coord, 200)
                schedule.sleep(0.3)
                current_device().press('K')  # 确认继续
                if Detect(1, .3).isApEmpty() and not self.eatApple():
                    return False  # AP耗尽，正常完成
                if Detect(1,).isTheWarehouseFull():
                    return logger.info('The warehouse is full.')  # 仓库满，不能继续
                logger.info(f'Continuous Battle. Remaining Battle Count: {self.battleCount}')
                return True
             # 状态2: 检测掉落
            elif Detect.cache.isSpecialDropSuspended():
                self.drop +=1
                current_device().press('\x1B')
            elif Detect.cache.isMenu():
                if self.eventPoints:
                    return logger.info("Event points have been reached")  # 活动点数达到，正常完成
                if self.battleCount <= 0 and not self.useUpAP:  # 达到战斗次数限制
                    logger.info('Operation Unit Completed')
                    return False  # 次数耗尽，正常完成
                logger.info(f'Continuous Battle. Remaining Battle Count: {self.battleCount}')
                return True
    
    @logit(logger,logging.INFO)
    def eatApple(self):
        """使用苹果恢复AP
        苹果类型对应操作:
            0(金): 点击N键
            1(白银): 点击8键
            2(蓝): 点击W键
            3(铜): 点击4键
            4(圣晶石): 点击8键不按v键
        """
        self.useUpAP = self.cfg.useUpAP.value
        idle = get_plan_type() == PlanType.HALT
        if (self.battleCount <= 0 or idle) and self.useUpAP:
            current_device().press('Z')
            if self.summary is not None and not idle:
                self.summary['ap_exhausted'] = True
            logger.info('AP Use Up')
            return False
        if not Detect(0.3).isApEmpty():
            return True
        if self.appleKind != 4:
            current_device().perform('V', (600,))  # 非圣晶石先点V键，避免点到圣晶石
        # N8W48字符串对应不同苹果类型的按键:
        s = time.time()
        while not Detect(.6,0).isEatComfirmation():
            current_device().perform('N8W48'[self.appleKind], (600,)) 
            if time.time() - s >= 4:
                current_device().press('Z')  # 点击取消
                return logger.info('Apple Use Up')
        current_device().press('K')
        if self.summary is not None:
            self.summary['refill_confirmations'] += 1
        schedule.sleep(1)
        return True
    
    @logit(logger,logging.INFO)
    def chooseFriend(self):
        """优先在当前列表找礼装，未命中再切到合职阶并滑动、刷新。"""
        logger.info(f"选择{self.reisou}礼装")
        refreshed = False

        def refresh():
            nonlocal refreshed
            for attempt in range(1, 4):
                if refreshed:
                    schedule.sleep(8)
                self.checkCrash()
                frame = Detect()
                if frame.isBattleFormation() or frame.isTurnBegin():
                    return 'left'
                if not frame.isChooseFriend() or frame.isEatComfirmation():
                    logger.warning(f'未确认助战界面，跳过刷新（{attempt}/3）')
                    schedule.sleep(1)
                    continue
                logger.info(f'刷新助战（{attempt}/3）')
                current_device().perform('\xBA', (1000,))
                state = _wait_support(5, confirm=True)
                if state == 'left':
                    return state
                if state != 'confirm':
                    logger.warning('等待助战刷新确认弹窗超时')
                    continue
                current_device().perform('K', (1000,))
                refreshed = True
                state = _wait_support(10)
                if state in ('ready', 'left'):
                    return state
                logger.warning('刷新后仍无可用助战' if state == 'empty' else '刷新后等待助战列表超时')
            _stop_stalled('连续三次刷新助战失败')

        def switch():
            for attempt in range(1, 4):
                self.checkCrash()
                frame = Detect()
                if frame.isBattleFormation() or frame.isTurnBegin():
                    return 'left'
                if frame.isChooseFriend() and not frame.isEatComfirmation():
                    logger.info(f'切换至合职阶（{attempt}/3）')
                    current_device().touch((0.55, 0.18), 1000)
                state = _wait_support(3)
                if state == 'empty':
                    return refresh()
                if state:
                    return state
                logger.warning('切换职阶后等待助战列表超时')
            _stop_stalled('连续三次切换助战职阶失败')

        state = _wait_support(6)
        switched = state in (None, 'empty')
        if switched:
            state = switch()
        if state == 'left':
            return True

        is_grand = Detect.cache.isGrandAssist()
        daily_grand = get_current_task() == TaskType.DAILY.value and DAILYQUEST.index(self.cfg.dailyQuest.value) == 2
        multi = len(self.reisou) > 1 and (daily_grand or bool(is_grand))
        if multi:
            if not is_grand and refresh() == 'left':
                return True
            logger.info('选择冠位助战')

        swipes = 0
        while True:
            frame = Detect(0.4)
            if frame.isBattleFormation() or frame.isTurnBegin():
                return True
            if pos := frame.findFriend(self.reisou, multi):
                logger.info(f'找到目标助战，点击 {pos}')
                current_device().touch(pos)
                return True
            if not switched:
                logger.info('当前助战列表未匹配目标礼装')
                if switch() == 'left':
                    return True
                switched = True
                continue
            at_end = not frame.isQuestList() or frame.isFriendListEnd() or (multi and not frame.isGrandAssist())
            if at_end and frame.isFriendex():
                logger.info('只有系统助战')
                schedule.sleep(0.5)
                current_device().touch((0.1, 0.3), 500)
                return True
            if at_end or (swipes >= 30 and not frame.isAssistReisou()):
                if refresh() == 'left':
                    return True
                swipes = 0
                continue
            schedule.sleep(0.2)
            current_device().swipe((0.3, 0.84), (0.3, 0.33 if multi else 0.27))
            swipes += 1
            logger.debug(f'滑动次数：{swipes}')

    def checkCrash(self, timeout=300):
        """等待重启线程结束；超时放行，避免重启线程卡死时永久阻塞主循环"""
        deadline = time.time() + timeout
        ctx = _resolve_ctx()
        while ctx.restart_thread is not None:
            schedule.sleep(2)
            if time.time() > deadline:
                logger.error(f'restart_fgo thread not finished within {timeout}s, resume battle process')
                return
    def _finish_battle(self, *, bond_full=False):
        """结算即计一场，是否继续出击另行判断。"""
        self.battleCount -= 1
        self.report_progress()
        if bond_full:
            logger.warning("有从者羁绊已满，停止")
            return None
        return True

    def battleProc(self):
        """执行战斗流程主循环
        返回:
            True: 战斗成功完成
            None: 羁绊已满等（不能继续）
        """
         # 当前回合数，每检测到回合开始时会递增
        self.rainbowBox = False  # 是否出现彩虹箱(特殊掉落)
        self.enemyKilled = self.servantCount
        self.enemyCount = self.servantCount
        self.isRage = False
        self.stage=0
        self.stageTurn=0
        self.eventPoints = False
        self.turn = self.retry(Detect.cache.getTurn)
        while True:
            self.checkCrash()
            # 状态1: 检测回合开始
            if Detect(0, .3).isTurnBegin():
                # 状态先于动作上报：turnProc 完整打完本回合才返回，报在其后
                # 则整个第一回合仍显示旧状态。turn += 1 必须留在 turnProc 之后
                # （turnProc 依赖 self.turn 的首回合判断），显示数 = 即将执行
                # 的回合号（种子值即为当前回合）
                notify_set_content(QCoreApplication.translate('fgoCore', '战斗中 第{}回合').format(self.turn), None)
                self.turnProc()
                self.turn += 1
                current_device().perform('\xBC\xBC',(500,2000))
                Detect().waitMotinStable()
            # 状态3: 检测彩虹箱(首次出现)
            elif not self.rainbowBox and Detect.cache.isSpecialDropRainbowBox():
                logger.info('检测到彩虹箱特殊掉落')
                self.rainbowBox = True  # 标记彩虹箱出现，用于后续特殊掉落处理
            # 状态4: 检测战斗完成
            elif Detect.cache.isBattleFinished() or Detect.cache.isNext() or Detect.cache.isCompleteDirectly():
                notify_set_content(QCoreApplication.translate('fgoCore', '结算界面'), None)
                logger.info('战斗完成')
                # 收集所有掉落材料
                # self.material = Detect(.4).getMaterial()
                schedule.sleep(1)
                if isinstance(res:= Detect().getKizunaLevel(), int) and 15>=res>=10:
                    return self._finish_battle(bond_full=True)
                while not Detect().isNext():
                    current_device().perform('\xBE',(500,))
                    if Detect.cache.isMenu():return self._finish_battle()
                    if Detect.cache.isSpecialDropSuspended():
                        self.drop +=1
                        return self._finish_battle(bond_full=True)
                    # 前面羁绊没满，后面的满了
                    if isinstance(res:= Detect().getKizunaLevel(), int) and 15>=res>=10:
                        return self._finish_battle(bond_full=True)
                if ep := Detect.cache.getEventPoint():
                    logger.info(f'当前活动点：{ep}')
                    pont = int(self.cfg.eventPoints.value)
                    if ep >= pont and pont > 0: self.eventPoints = True
                if self.rainbowBox:
                    logger.warning('处理彩虹箱特殊掉落')
                    # schedule.checkSpecialDrop()  # 执行特殊掉落检查流程
                    Detect.cache.save(os.path.join(log_dir, "SpecialDrop"))
                    self.drop +=1
                current_device().perform('\xBF'*3,(800,)*3)
                return self._finish_battle()
            if Detect.cache.isBattleDefeated():return logger.warning("战斗失败")
            if Detect.cache.isMenu():return self._finish_battle()
            schedule.sleep(1)
            if get_current_task() == TaskType.MAIN.value: skip_plot(self.cfg)
    def retry(self,func):
        res = False
        for _ in range(2):
            res = func()
            if res: 
                if Detect(.5).isAttackBack(): current_device().perform(' ',(100,))
                return res
            current_device().perform(' ',(800,))#按攻击
        if Detect(.5).isAttackBack(): current_device().perform(' ',(100,))
        logger.warning('获取回合数失败')
        return 1
    def quest_stuck_watch(self, stage_ocr_ok):
        """QUEST_STUCK 卡关看门狗（设计 §9.1 / 契约 §4 事件表）：turnProc 每回合
        面数刷新后调用。

        同一面超过 N 回合未推进（N=cfg.questStuckTurns，默认 5，0=关闭）→
        现场存档 + 托盘通知 + ScriptStop(kind=QUEST_STUCK) 触发即停——先置停止
        令牌再抛（同 Battle.formation 的 STALL 先例：异常被 manager._task_wrapper
        消费为 TaskResult(None)，kind 经令牌恢复到 ctx.last_stop / task.finished）。
        设计按本类保留托盘通知（STALL 当时移除通知是编队场景特例）。
        OCR 读不到面数的回合不计入（保守）；cfg 读取失败按 0=关闭（配置层缺陷
        不得炸战斗主流程）。设计另列"敌方血量不变/战斗失败"两触发条件本期不实现
        （OCR 血量噪声大、战斗失败≠卡关有歧义），留待校准。"""
        try:
            threshold = int(self.cfg.questStuckTurns.value)
        except Exception:
            return
        if not quest_stuck_hit(self.stageTurn, threshold, stage_ocr_ok):
            return
        reason = f'同一面(stage {self.stage})超过 {threshold} 回合未推进'
        ctx = _resolve_ctx()
        try:
            quest_notes = self.cfg.questNotes.value
        except Exception:
            quest_notes = None         # 桩 cfg 缺 questNotes：存档字段降级 None
        quest_stuck_archive(
            cfg_name=getattr(ctx, 'name', None), reason=reason, threshold=threshold,
            turn=self.turn, stage=self.stage, stage_turn=self.stageTurn,
            quest_pos=getattr(self, 'questPos', None),
            quest_notes=quest_notes, ctx=ctx)
        try:
            tray_notify(QCoreApplication.translate('fgoCore', '关卡卡关'),
                        reason, 'warning', 8000)
        except Exception as e:      # 托盘不可用（无 UI/测试）不阻断停止链路
            logger.debug(f'QUEST_STUCK 托盘通知失败（忽略）: {e!r}')
        schedule.stop(reason, kind=StopKind.QUEST_STUCK)
        raise ScriptStop(reason, kind=StopKind.QUEST_STUCK)

    def turnProc(self):
        def enhance():
            if self.isRage == False:
                self.isRage = True
                cou = self.servantCount if self.servantCount != -1 else 6
                if (res := self.ce.modify_value(1,cou,atk=DEFAULT_ATK,hp=DEFAULT_HP,hpul=DEFAULT_HPUL,npl=DEFAULT_NPL,isourside =True)) or (res := enhance_from_screen()):
                    return res
                else:
                    # 战斗主循环内：raise 立即中断本任务（不设跨线程标志）
                    raise ScriptStop('Modify Value Failed')
        def kill(isNewstage = True):
            if isNewstage: self.enemies = self.retry(Detect().getEnemyCount)
            if self.enemies and self.enemies > 0:
                logger.info(f"本面有 {self.enemies} 名敌人")
                self.enemyKilled, ourside = self.ce.kill_allEnemy(self.enemyCount, self.enemies)
                if ourside:
                    self.enemyCount = self.servantCount = max(ourside)
                    self.enemyKilled, ourside = self.ce.kill_allEnemy(self.enemyCount, self.enemies)
                logger.info(f"已杀敌人{self.enemyKilled}")
                if not self.enemyKilled or (self.isRage == False and (self.stageTurn >1 or Detect.cache.isMultiStreaks() or Detect.cache.isGuts())):
                    logger.info("开启强化模式")
                    enhance()
                    return
        # 面数 OCR 并记录原始结果：retry 对连续两次失败回退 1（与合法 stage=1
        # 不可区分），QUEST_STUCK 看门狗据 raw 判定本回合是否计入（保守）
        stage_detect = Detect(.2)
        raw_stage = None

        def read_stage():
            nonlocal raw_stage
            raw_stage = stage_detect.getStage()
            return raw_stage

        t=self.retry(read_stage)
        self.stage,self.stageTurn=[t, 1+self.stageTurn*(self.stage==t)]
        logger.info(f'Turn {self.turn} Stage {self.stage} StageTurn {self.stageTurn}')
        # QUEST_STUCK 卡关看门狗（设计 §9.1）：面数刷新后判定——同一面超过 N 回合
        # 未推进即存档+通知+触发即停。stageTurn 全程仅两处状态变化：battleProc
        # 进本小节时的初始化（=0，换小节复位）与本处的递增/换面复位——埋点即递增点
        self.quest_stuck_watch(stage_ocr_ok=raw_stage is not None)
        count = len(Detect.cache.getAllServanthp())
        if 0<=self.servantCount< count: self.servantCount = -1
        if self.servantCount == -1:
            if self.turn == 1:
                if 0< count < 3: #第一回合场上不足3骑：直接清空血条
                    self.enemyCount = self.servantCount = count
                    kill()
                else:
                    enhance()
            elif self.isRage == False:
                enhance()
        elif self.servantCount>0:
            if self.stageTurn == 1: 
                self.enemyCount = self.enemyKilled
                kill()
            else:
                kill(False)
        def perform_card(indices = (0,5,6,7,1,2), delays = (300,300,300,300,300,1500)):
            seq = ''.join('12345678'[i] for i in indices)
            current_device().perform(seq, delays)
            if not Detect().isAttackBack():
                if Detect.cache.isTurnBegin(): return 
                return True
            return current_device().perform(' ',(800,))
        
        while True:
            attack_key_loop(lambda: Detect().isAttackBack(),
                            lambda: current_device().perform(' ',(1800,)))#按攻击
            if count == 1:
                if perform_card(): return
                continue
            card = select_order_card()
            if card is None:
                card = (0,1,2)
                if self.isRage:
                    if perform_card(): return
                    continue
            if perform_card(card,(300,300,1500)): return

class Main(Battle):
    """主线任务类
    """
    def __call__(self, count = None):
        """执行主线任务
        返回:
            True: 次数或体力耗尽（正常完成）
            None: 主线已完成、仓库满等（不能继续）
            False: 战斗失败等错误
        """
        self.prepare(count)
        notify_set_content(QCoreApplication.translate('fgoCore', '已过关卡数：{}').format(self.battleAmount - self.battleCount), None)
        self.questPos = 0
        while True:
            self.reisou = self.cfg.get(self.cfg.reisou)
            self.servantCount = -1
            count = 0
            while True:
                self.checkCrash()
                enter = self.enterQuest()
                if enter is None: return None  # 主线已完成或其他原因
                elif enter:
                    if (res:= self.PrewarInspection()) is None: return 
                    elif res is False: return False
                if Detect.cache.isChooseFriend():
                    notify_set_content(QCoreApplication.translate('fgoCore', '选择助战'), None)
                    self.chooseFriend()
                    self.formation()
                    break
                if Detect.cache.isBattleFormation():
                    notify_set_content(QCoreApplication.translate('fgoCore', '编队界面'), None)
                    self.formation()
                    break
                # 状态4: 回合开始
                if Detect.cache.isTurnBegin():
                    break
                if Detect.cache.isSpecialDropSuspended():
                    self.drop +=1
                    current_device().press('\x1B')
                self.autoFormation()
                current_device().perform(' ',(1000,))
                count += 1
                logger.debug(f'count: {count}')

            if self.battleProc() is None:
                return None  # 羁绊已满等，不能继续
            notify_set_content(QCoreApplication.translate('fgoCore', '已过关卡数：{}').format(self.battleAmount - self.battleCount), None)
            self.ce.clean_all_address()
            if self.continuousBattle(): continue
            self.report_progress()  # 收尾补报连续战斗确认界面的掉落增量（无变化时自动跳过）
            return True  # 正常完成

    def onQuestEntered(self):
        """进关钩子（§16.5.5 P4）：AP 识别成功即弹窗在屏，读标题做免检索锁定。

        仅朗读模式需要（跳过剧情时对齐器无用）；每关重置去重/提示状态"""
        if not self.cfg.skip_plot.value:
            PlotReader.get_instance().reset_read_state()
            PlotReader.get_instance().try_quest_hint()

    def enterQuest(self):
        """进入关卡
        返回:
            True: 成功进入
            False: 未进入，继续尝试
            None: 主线已完成或AP耗尽
        """
        notify_set_content(QCoreApplication.translate('fgoCore', '选择关卡'), None)
        if Detect().isMenu():
            Detect().waitMotinStable()
            if x:= Detect.cache.isPopClose():
                if Detect.cache.isChapterClearance():
                    return logger.info('Chapter Clearance')  # 主线已完成
                current_device().touch(x)
            if res := Detect().isNextOne():
                if Detect.cache.isQuestOPen():
                    return logger.info('Quest not Open')
                if not isinstance(Detect.cache.isQuestAP(),int):
                    current_device().touch(res)
                # schedule.sleep(1)
                return True
            else:
                if Detect.cache.isQuestClose():
                    current_device().touch((0.98,0.145),200)
                    if res := Detect().isNextOne():
                        # device.touch(res)
                        return True
                        # if (res:= self.PrewarInspection()) is None: return 
                        # elif res is False: return False
                    else:
                        current_device().press('\x1B')
            if p:= Detect.cache.isTiamat():
                current_device().touch(p)
                return True
            if Detect.cache.isHideTaskico():
                a = Detect.cache.findNextOne()
                if a:
                    current_device().touch(a)
                    return True
                return False
        if Detect(0.2,0.3).isApEmpty() and not self.eatApple():
            return logger.info('AP Empty')  # AP耗尽
        if Detect.cache.isInformationUpdate():
            current_device().press("F")
        skip_plot(self.cfg)
        return False
    def formation(self):
        fuse.stall_reset(STALL_WATCHDOG_TICKS)    # 编队停滞看门狗（原 Main 无任何看门狗，对齐 Battle.formation）
        self._servant_select_hits = 0
        while not Detect(0, .3).isTurnBegin():
            skip_plot(self.cfg)
            if self._leave_servant_select(1):
                continue
            self.autoFormation()
            if Detect.cache.isBattleFormation():
                self.checkTeapot()
                self.servantCount = Detect.cache.getServantCount()
                logger.info(f'ServantCount: {self.servantCount}')
                current_device().perform('  ', (2000, 3000))
                notify_set_content(QCoreApplication.translate('fgoCore', '等待战斗开始'), None)
            # 停滞信号（设计 §4.2）——触发即停，终态经 API 同步返回
            # （先置停止令牌再抛，kind 经令牌恢复——同 Battle.formation 注记）
            if fuse.stall_tick():
                schedule.stop('编队停滞', kind=StopKind.STALL)
                raise ScriptStop('编队停滞', kind=StopKind.STALL)
            current_device().touch((0.99,0.99),1000)
    def autoFormation(self):
        if Detect.cache.isNeedFormationServant():
            current_device().perform('ML ',(400,300,200))
            logger.info("自动编队")
            schedule.sleep(0.2)
        
    def continuousBattle(self):
        """判断是否继续战斗
        返回:
            True: 继续战斗
            False: 次数或体力耗尽（正常完成）
        """
        while 1:
            self.checkCrash()
            skip_plot(self.cfg)
            current_device().perform(' ',(500,))
            if Detect().isAddFriend(): current_device().perform('X', (300,)) #不申请好友
            elif Detect.cache.isBattleContinue():
                current_device().press('F')
                logger.info('Mistakenly enter a free quest')
                return True
            elif Detect.cache.isSpecialDropSuspended():
                self.drop +=1
                current_device().press('\x1B')
            elif Detect.cache.isMenu():
                logger.info('Back to the main interface')
                if self.battleCount <= 0 and not self.useUpAP:  # 达到战斗次数限制
                    logger.info('Operation Unit Completed')
                    return False  # 次数耗尽，正常完成
                logger.info(f'Continuous. Current Battle Count: {self.battleAmount - self.battleCount}')
                return True
@serialize
def skip_plot(cfg=None):
    """跳过/朗读剧情。

    参数:
        cfg: 任务配置，由调用方注入；缺省时按当前线程上下文解析"""
    if cfg is None:
        cfg = _resolve_ctx().cfg
    while Detect(0,1).isSkip():
        if cfg.skip_plot.value:
            # if x:=Detect.cache.isOption():device.touch(x)
            schedule.sleep(1)
            if Detect.cache.isSkip():
                current_device().perform('\x08K',(500,2000))
                logger.info('跳过剧情')
        else:
            notify_set_content(QCoreApplication.translate('fgoCore', '剧情中'), None)
            PlotReader.get_instance(rate=cfgGUI.rate.value, volume=cfgGUI.volume.value, role=cfgGUI.role.value.copy()).readDialogue()
       
class FreeQuest(Main):
    """自由本清理"""
    def enterQuest(self):
        """进入自由本
        返回:
            True: 成功进入
            False: 未进入，继续尝试
        """
        notify_set_content(QCoreApplication.translate('fgoCore', '选择关卡'), None)
        if Detect().isMenu():
            if res := Detect.cache.isRedDot():
                current_device().touch(res)
                schedule.sleep(0.5)
                Detect().waitMotinStable()
            if Detect(0.3,0.3).isQuestClose():
                while 1:
                    if Detect.cache.isNotFree():
                        return True
                    if Detect(0.3,).isQuestListEnd():break
                    current_device().swipe((0.75,0.6),(0.75,0.314),1,20)
                if Detect.cache.isFree():
                    current_device().press('\x1B') # 返回
                    schedule.sleep(0.5)
                    Detect().waitMotinStable()
            if Detect.cache.isHideTaskico():
                a = Detect.cache.findRedDot()
                if a:
                    current_device().touch(a)
                    return True
                else:
                    return logger.warning("Free Quest not Find")  # 未找到自由本
        return False

class FirstPass(Main):
    """获取首通奖励"""
    def enterQuest(self):
        """进入首通关卡
        返回:
            True: 成功进入
            False: 未进入，继续尝试
            None: 已全部通过或AP耗尽
        """
        skip_plot(self.cfg)
        if not Detect().isMenu(): return False
        while Detect.cache.isFirstPassed():
            if Detect.cache.isQuestListEnd():
                if Detect.cache.isBackInterlude():
                    current_device().press('d', 500)
                    while not Detect().isMenu(): schedule.sleep(0.2)
                    current_device().touch((0.98,0.145),200)
                    return False
                elif Detect.cache.isFree():
                    return logger.info('Free quest find, task finished or back quest list failure')
                else:
                    return logger.info('All first pass rewards collected') # 已全部通过
            current_device().swipe((0.75,0.6),(0.75,0.316),1,20)
            schedule.sleep(0)
        if p := Detect.cache.isGoto():
            current_device().touch(p,.5)
            while not Detect().isMenu(): schedule.sleep(0.1)
        if Detect(.3).isHideTaskico(): current_device().touch((0.5,.45))
        if not Detect.cache.isFirstPassed() and isinstance(Detect.cache.isQuestAP(),int):
            return True
        return False
        

def navigate_ordeal_call(quest, timeout=None):
    """从主界面导航到指定 Ordeal Call 的关卡列表。"""
    if quest not in ORDEALQUEST:
        raise ValueError(f'未知 Ordeal Call 目标: {quest}')
    loc, landmark, pos, move = ORDEALQUEST[quest]
    back_to_home(timeout)
    deadline = None if timeout is None else time.monotonic() + timeout
    while not ((p := Detect().isOrdealCall()) and (current_device().touch(p), True)[-1]):
        _check_deadline(deadline, '查找 Ordeal Call 入口')
        current_device().swipe((0.75,0.6),(0.75,0.314),1,20)
        schedule.sleep(0.5)
        if Detect.cache.isQuestListEnd():
            raise NavigationError('未找到OrdealCall')
    _wait_until(lambda: Detect(1).isMenu(), timeout, '等待 Ordeal Call 界面')
    schedule.sleep(1)
    while True:
        _check_deadline(deadline, '选择 Ordeal Call')
        while (p := Detect.cache.getOrdealCall(landmark)):
            _check_deadline(deadline, '选择 Ordeal Call')
            current_device().touch(p)
        _wait_until(lambda: Detect(0,1).isQuestBack(), timeout, '等待任务列表')
        current_device().perform('\x67',(1000,))
        _wait_until(lambda: Detect(.1,.3).getOrdealCall(landmark), timeout, '等待 Ordeal Call 标记')
        if move:current_device().swipe((0.3,0.5),(0.6,0.5),2,40)
        schedule.sleep(0.5)
        for _ in range(3):
            _check_deadline(deadline, '进入 Ordeal Call')
            current_device().touch(pos,1000)
            if Detect.cache.isQuestBack():
                current_device().touch((0.98,0.145),200)
                logger.info(f'OrdealQuest {loc}')
                schedule.sleep(1)
                return loc
        logger.info("未进入到任务，重试")


def navigate_grand_duel(grand_quest, timeout=None):
    """从主界面导航到冠位战职阶入口。"""
    back_to_home(timeout)
    _wait_until(lambda: Detect(.5).isMenu(), timeout, '等待主界面')
    deadline = None if timeout is None else time.monotonic() + timeout
    while not ((pos := Detect(.5).isGrandDuel()) and (current_device().touch(pos, 500), True)[-1]):
        _check_deadline(deadline, '查找冠位战入口')
        current_device().swipe((0.75,0.6),(0.75,0.314),1,20)
        if Detect.cache.isQuestListEnd():
            raise NavigationError('未找到Grand Duel')
    _wait_until(lambda: Detect(0,.5).isMenu(), timeout, '等待冠位战职阶选择')
    logger.info(f"开始冠位戴冠战：{grand_quest}")
    direction = 'down'
    max_attempts = 20
    attempts = 0
    while not Detect(.3).findGrandClass(grand_quest):
        _check_deadline(deadline, '查找冠位战职阶')
        attempts += 1
        if attempts >= max_attempts:
            raise NavigationError('未找到Grand Duel')
        if direction == 'down':
            if Detect().isGrandNext():
                current_device().touch((0.175,0.7))
            else:
                direction = 'up'
                current_device().touch((0.175,0.3))
        else:
            current_device().touch((0.175,0.3))
        schedule.sleep(1.2)
    while Detect.cache.findGrandClass(grand_quest):
        _check_deadline(deadline, '选择冠位战职阶')
        current_device().touch((0.8,0.8),800)
    current_device().touch((0.982,0.818))
    return None
def daily(cfg=None):
    """执行每日任务
    参数:
        cfg: 任务配置，由调用方注入；缺省时按当前线程上下文解析
    返回:
        int: 关卡位置（正常情况）
        str: 错误消息（不能继续）
        None: 无日常任务
    """
    if cfg is None:
        cfg = _resolve_ctx().cfg
    if not current_device().isInGame() or not Detect().isMenu():
        notify_set_content(QCoreApplication.translate('fgoCore', '启动游戏'), None)
        if not open_fgo(): return None, None
    schedule.sleep(1)
    if cfg.freeDaily.value:
        notify_set_content(QCoreApplication.translate('fgoCore', '抽每日免费'), None)
        daily_gacha()
    else: logger.info("跳过抽每日免费")
    current_device().touch((0.98,0.145), 300)
    stormCanisters = Detect().getStormCanisters()
    if stormCanisters is None or stormCanisters == 0:
        return 0, None
    match DAILYQUEST.index(cfg.dailyQuest.value):
        case 0:
            return None, None
        case 1:
            notify_set_content(QCoreApplication.translate('fgoCore', '进入白纸化本'), None)
            try:
                logger.info(f"开始白纸化任务：{cfg.ordealQuest.value}")
                loc = navigate_ordeal_call(cfg.ordealQuest.value)
            except (NavigationError, TimeoutError) as e:
                logger.warning(str(e))
                return str(e), None  # 不能继续
            return stormCanisters, loc
        case 2:
            notify_set_content(QCoreApplication.translate('fgoCore', '进入冠位战本'), None)
            try:
                navigate_grand_duel(cfg.grandQuest.value)
            except (NavigationError, TimeoutError) as e:
                logger.warning(str(e))
                return str(e), None  # 不能继续
            return stormCanisters, 0
        case 3:
            notify_set_content(QCoreApplication.translate('fgoCore', '种苹果'), None)
            planting_apples()
            return None, '种苹果'

