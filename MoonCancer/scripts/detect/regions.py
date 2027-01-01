# coding: utf-8
"""界面区域知识（各界面状态判定/数值读取/特征定位）。

以 mixin 形式供 XDetectBase 继承：方法依赖的截图/模板匹配/OCR 原语
（self._crop/_loc/_select/_ocr*/_find* 等）由基类提供，经继承解析。
日志沿用 Detect 通道（getLogger("Detect") 返回注册表中同一 logger）。
"""
from common.const import QUEST_TITLE_RECT
import re
import time
from common.logger import get_logger
from scripts.detect.ocr import TargetPos

logger = get_logger('Detect')  # 与 detector.py 同名通道：logging 注册表返回同一 logger
from scripts.detect.defs import DefsError, apply_defs  # noqa: E402  识别声明挂载（defs.py 不回 import 本模块，无环）


class ScreenKnowledgeMixin:
    """各界面区域知识：is* 状态判定、get* 数值读取、find*/setup* 特征定位"""

    def findNextOne(self):
        if res := self.findTargetOnMap(self.tmpl.NEXTONE,threshold=0.2, max_radius=20,multi_scale=True,scale_range=(0.4,1)):
            y = res[1] + 0.1 * self.im.shape[0] * self.ratio
            y = min(y, self.im.shape[0] - 1)
            return (res[0], y)
        return False
    def findRedDot(self):
        if res := self.findTargetOnMap(self.tmpl.REDDOT, max_radius=15):
            y = res[1] + 0.1 * self.im.shape[0] * self.ratio
            y = min(y, self.im.shape[0] - 1)
            return (res[0], y)
        return False
    def waitMotinStable(self, timeout=10):
        """等待画面静止

        等待检测区域静止，用于判断动画是否结束。
        使用协程 _asyncImageStable 检测画面变化。

        参数:
            timeout: 超时时间（秒），默认10秒

        返回:
            bool: 成功等到静止返回 True，超时返回 False
        """

        rect1 = (0.3, 0.3, 0.7, 0.7)  # 中央区域

        stable1 = self._asyncImageStable(rect1, threshold=0.05, stable_frames=2)

        # 预启动协程（推进到首个 yield）
        next(stable1)

        start_time = time.time()
        while time.time() - start_time < timeout:
            # 检测区域是否静止
            result1 = stable1.send(self)

            if result1:
                return True

            time.sleep(0.1)

        return False

    

    
    
    
    def getKizunaLevel(self) -> int | None:
        "获取羁绊等级：每个识别段独立取数字（不跨段拼接，避免两行的 '1'+'0' 拼成 10），返回其中 10~15 的等级，无则 None"
        lv = next((v for v in self._ocrAllInt((0.84, 0.33, 0.92, 0.62)) if 10 <= v <= 15), None)
        if lv is not None:
            self.save("KizunaFull", refresh=False)  # 检测到羁绊满，保存当前画面
        return lv


    



    def isSpecialDropSuspended(self):
        """检测礼装掉落是否暂停（命中时保存现场截图 SpecialDrop_*）"""
        hit = self._compare(self.tmpl.CLOSE, (0.004, 0.019, 0.022, 0.095))
        if hit:
            self.save("SpecialDrop", refresh=False)   # 复用当前帧存档
        return hit

    
    


    def getFieldServantHp(self, pos:int):
        """获取场上从者当前HP"""
        return self._ocrInt((
            0.155 + 0.248 * pos,
            0.855,
            0.23 + 0.248 * pos,
            0.895
        ))
    
    def getServantCount(self):
        text = self._ocrSingleText((0.03, 0.72, 0.95, 0.765))
        if not text:
            return -1   # OCR 失败（空串/低置信）：未知，避免误判为 0 骑
        return min(text.count('级'), 6)
    def getTurn(self):
        """获取当前回合阶段"""
        return int(res) if (res:= self._ocrInt((0.69, 0.115, 0.72, 0.154))) else None
    def getTotalStage(self):
        """获取关卡总阶段"""
        return self._ocrInt((0.712, 0.007, 0.732, 0.06), padding=10)
    def getStormCanisters(self):
        """获取当前风暴罐数"""
        return self._ocrInt((0.272, 0.92, 0.285, 0.955)) if self._compare(self.tmpl.STORMCANISTER, (0.25, 0.91, 0.272, 0.96)) else None
    def isGrandAssist(self):
        return self._findAllMatches(self.tmpl.GRANDASSIST,(0.165, 0.23, 0.2, 1), threshold=.03, pos=TargetPos.LEFTDOWN,refresh= False)
    def findFriend(self, etype, multi = False):
        """查找好友支援位置 """
        def find():
            if pos:= self._select(list(self.reisou[e] for e in etype), (0.1, 0.23, 0.3, 1), threshold= .015, refresh = True):
                return pos
        if "event_ce" in etype: 
            if self.isFriend(): return (0.1, 0.4)
            else: return
        if len(etype) == 1 or multi is False: return find()
        pos_list = self.isGrandAssist()
        if not pos_list: return
        self.isgrandbattle = True
        for pos in pos_list:
            left_bound = 0.23 * self.im.shape[1] * self.ratio
            right_bound = 0.3 * self.im.shape[1] * self.ratio
            bottom_bound = pos[1] + 0.2 * self.im.shape[0] * self.ratio
            if bottom_bound > self.im.shape[0] * self.ratio:
                continue
            check_rect = (left_bound, pos[1], right_bound, bottom_bound)
            if pos := self._select(list(self.reisou[e] for e in etype), check_rect, matches = 2, threshold= .03,refresh = False):
                return pos
        return
    def isAssistReisou(self):
        """检测是否有支援礼装"""
        lis = list(self.reisou.keys())
        lis.remove('event_ce')
        return self._select(list(self.reisou[e] for e in lis), (0.1, 0.23, 0.3, 1), threshold= .015, refresh = True)
    def findGrandClass(self, ctype):
        """查找冠位战"""
        return self._compare(self.grandduel[ctype], (0.02,0.43,0.11,0.57),0.02)
    
    def isDailogue(self, refresh=True):
        "是否存在对话框"
        return self._find(self.tmpl.DIALOGUE, (0.935,0.875,0.975,1),0.06, refresh=refresh)
    
    def optionBars(self, refresh=True, threshold=.05):
        """选项高亮条的纵向中心（1280×720 像素坐标，升序）

        与 isOption 同一模板/ROI/阈值，但返回全部条而非单个最佳点；
        行框筛选据此判断哪些 OCR 行属于选项（§16.7）"""
        rect = (0.1, 0.1, 0.25, 0.6)
        cropped = self._crop(rect, refresh)
        if self._is_solid_color(cropped):
            return []
        bars, _ = self._locs(self.tmpl.OPTION, rect, threshold, refresh=False, fix=True)
        _, y1, _, _ = self._rect(rect)
        h = self.tmpl.OPTION[0].shape[0]
        centers = []
        for _, py in bars:
            cy = y1 + int(py) + h // 2
            if all(abs(cy - c) > h for c in centers):
                centers.append(cy)
        return sorted(centers)

    def isOption(self, refresh=True):
        "是否存在对话选项"
        return self._find(self.tmpl.OPTION, (0.1,0.1,0.25,0.6), refresh=refresh)
    
    def isNextOne(self):
        """检测是否为下一个任务,返回坐标"""
        if res := self._find(self.tmpl.NEXTONE,(0.14,0,1,0.8), multi_scale=True,threshold=0.14,scale_range=(0.4,1)):
            logger.debug(f"NextOne found at {res}")
            y = res[1] + 0.1 * self.im.shape[0] * self.ratio
            y = min(y, self.im.shape[0] - 1)
            return (res[0], int(y))
        return False
    def getTeamIndex(self):
        """获取当前队伍索引"""
        result = self._loc(self.tmpl.TEAMINDEX, (0.353, 0.048, 0.647, 0.087))
        if result[0]< 0.05:
            return result[2][0] // int(0.0196 * self.im.shape[1])+1
        return 0
    def getOrdealCall(self, n):
        """根据编号获取对应的OrdealCall"""
        return self._find(getattr(self.tmpl, f'ORDEALCALL{n}'),(0.8,0.12,0.9,0.6)) if 0<n<3 else logger.warning('ORDEALCALL3 not exists')
    def getLvAndName(self,s):
        prechar = ''    
        for i, char in enumerate(s):
            if '0'<=char<='9':
                number_part = ''
                while i < len(s) and '0'<=s[i]<='9':
                    number_part += s[i]
                    i += 1
                number_part = int(number_part)
                if number_part>150 or int(number_part/100)>1:number_part = number_part%100
                return number_part, s[i:] if s[i:] else prechar
            prechar += s[i]
        return None, None
    def getCurrentEnemyInfo(self):
        """获取敌人信息,返回[(name,lv,hp),]"""
        info = []
        if self._ocrAllInt((0.053, 0.175, 0.46, 0.23)):
            for i in range(3):
                hp = self._ocrInt((0.135 + 0.156*i, 0.04, 0.225 + 0.156*i, 0.07))
                if not hp:continue
                text = self._ocrText((0.1325 + 0.156*i, 0, 0.245 + 0.156*i, 0.043), refresh=False)
                match = self.getLvAndName(text.strip())
                if match:
                    info.append((match[1],match[0],hp))
            for i in range(3):
                hp = self._ocrInt((0.055 + 0.156*i, 0.175, 0.148 + 0.156*i, 0.21))
                if not hp:continue
                text = self._ocrText((0.055 + 0.156*i, 0.135, 0.165 + 0.156*i, 0.175), refresh=False)
                match = self.getLvAndName(text.strip())
                if match:
                    info.append((match[1],match[0],hp))
        else:
            for i in range(3):
                hp = self._ocrInt((0.06 + 0.195*i, 0.055, 0.175 + 0.195*i, 0.095))
                if not hp:continue
                text = self._ocrText((0.049 + 0.195*i, 0, 0.2 + 0.195*i, 0.055), refresh=False)
                match = self.getLvAndName(text.strip())
                if match:
                    info.append((match[1],match[0],hp))
        return info
    def getCurrentServantInfo(self):
        """获取从者信息,返回[(name,lv,hp),]"""
        info = []
        for i in range(3):
            hp = self._ocrInt((0.115+0.248*i, 0.865, 0.23+0.248*i, 0.895))
            if not hp:continue
            text = self._ocrText((0.085+0.248*i,0.96,0.235+0.248*i,1))
            match = self.getLvAndName(text.strip())
            if match:
                info.append((match[1],match[0],hp))
        return info
    
    

    def isQuestAP(self):
        """检测是否在任务AP，并返回AP值"""
        res = self._ocrCoordinate((0.61, 0.25, 0.66, 0.42))
        for text, _ in res:
            if 'AP' in text:
                # 提取AP后面的数值，支持 AP40、AP 40、AP/40、AP:40 等格式
                match = re.search(r'AP\s*[:\/]?\s*(\d+)', text.replace('O', '0').replace('o', '0'))
                if match:
                    return int(match.group(1))
        return None
    def _parseAPText(self, ap_text):
        """解析 OCR 读到的 '当前/上限' AP 文本；未读到数字返回 None"""
        logger.debug(f"AP text: {ap_text}")
        parts = ap_text.split('/')
        cur_m = re.search(r'\d+', parts[0])
        max_m = re.search(r'\d+', parts[1]) if len(parts) > 1 else None
        if not cur_m or not max_m:
            return None    # OCR 未读到数字，交由调用方走默认等待分支
        return int(cur_m.group()), int(max_m.group())
    def getCurrentAP(self):
        """获取当前AP值"""
        if not self.isMenu(): return None
        return self._parseAPText(self._ocrSingleText((0.183, 0.915, 0.25, 0.955)))
    def isUseTeapot(self, *, teapot_only=True, refresh=True):
        """默认只识别茶壶。探测设置弹窗时可读取任意道具的原开关状态，以便还原。"""
        if not hasattr(self.tmpl, 'TEAPOT'):
            return None
        rect = (0.66, 0.895, 0.72, 0.98)
        if self._compare(self.tmpl.ON, rect, refresh=refresh):
            enabled = True
        elif self._compare(self.tmpl.OFF, rect, refresh=False):
            enabled = False
        else:
            return None
        if not teapot_only or self._compare(
                self.tmpl.TEAPOT, (0.58, 0.89, 0.66, 0.985), threshold=0.04, refresh=False):
            return enabled
        return None

    def setTeapot(self, status=False):
        """设置弹窗和连续出击中，仅返回需要切换的茶壶坐标。"""
        if not hasattr(self.tmpl, 'TEAPOT'):
            return []
        rect = (0.3, 0.5, 0.72, 0.72)
        if status:
            switches = self._findAllMatches(self.tmpl.OFF, rect)
        else:
            switches = self._findAllMatches(self.tmpl.ON, rect)
        # 按钮和图标同帧配对。1280×720 下图标中心在各自开关左侧约 106px、上方约 11px。
        icons = self._findAllMatches(self.tmpl.TEAPOT, (0.18, 0.44, 0.67, 0.72),
                                     threshold=0.04, refresh=False) if switches else []
        return [pos for pos in switches if any(
            abs((pos[0] - x) / self.ratio - 106) <= 12 and abs((pos[1] - y) / self.ratio - 11) <= 10
            for x, y in icons)]

    def isNotFree(self):
        return self._findTexts(("自由","Quest"),(0.5,0.12,0.6,0.42)) and not self.isFree()


try:
    apply_defs(ScreenKnowledgeMixin)    # 识别声明挂载：detect.json 为简单/组合识别单源（契约 docs/detection-declaration-contract.md）
except DefsError as e:
    logger.warning(f'识别声明未加载（等待资源同步）: {e}')
