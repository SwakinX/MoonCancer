from rapidocr.main import RapidOCR
from cv2 import copyMakeBorder, BORDER_CONSTANT
from common.const import OCR_CONFIG_PATH, DEFAULT_MODEL_PATH
from common.logger import get_logger,logit,hijack
import threading
import yaml
import os
logger = get_logger('Ocr')

class TargetPos(object):
    """
    点击目标图片的不同位置，默认为中心点0
    1 2 3
    4 0 6
    7 8 9
    """
    LEFTUP, UP, RIGHTUP = 1, 2, 3
    LEFT, MID, RIGHT = 4, 5, 6
    LEFTDOWN, DOWN, RIGHTDOWN = 7, 8, 9

    @classmethod
    def getXY(cls, cvret, pos):
        """计算矩形区域中指定位置的坐标
        
        参数:
            cvret: 矩形区域的四个角坐标
            pos: 目标位置，使用类常量
            
        返回:
            list: [x, y] 坐标
        """
        rect = cvret.astype(int).tolist()
        w = rect[1][0] - rect[0][0]
        h = rect[3][1] - rect[0][1]
        if pos == cls.MID:
            return [rect[0][0] + w / 2, rect[0][1] + h / 2]
        elif pos == cls.LEFTUP:
            return rect[0]
        elif pos == cls.LEFTDOWN:
            return rect[3]
        elif pos == cls.RIGHTDOWN:
            return rect[2]
        elif pos == cls.RIGHTUP:
            return rect[1]
        elif pos == cls.LEFT:
            return [rect[0][0], rect[0][1] + h / 2]
        elif pos == cls.UP:
            return [rect[0][0] + w / 2, rect[0][1]]
        elif pos == cls.RIGHT:
            return [rect[2][0], rect[2][1] - h / 2]
        elif pos == cls.DOWN:
            return [rect[2][0] - w / 2, rect[2][1]]
        else:
            print("invalid target_pos:%s, use mid point instead" % pos)
            return [rect[0][0] + w / 2, rect[0][1] + h / 2]

class Ocr:
    """OCR识别类，单例实现，提供多种OCR相关方法。"""
    _instance = None
    _engine = None
    _lock = threading.Lock()
    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __call__(self, img):
        """识别并返回所有信息。"""
        if not self._engine:self.init()
        if not self._engine:
            raise RuntimeError(f'OCR 未初始化：OCR_CONFIG_PATH 不存在（资源未下载？）: {OCR_CONFIG_PATH}')
        with self._lock:
            res = self._engine(img)
        if res.txts:
            logger.info(f'ocr: {list(zip(res.txts, res.scores))}')
        return res

    def reset_engine(self):
        """丢弃已加载的推理引擎（切换 onnxruntime/openvino 后下次调用按新引擎重初始化）"""
        with self._lock:
            self._engine = None

    def init(self, engine_type='onnxruntime'):
        with self._lock:
            if self._engine is not None:
                return True   # 双检锁：并发首用时防重复初始化
            from rapidocr.utils.log import logger
            logger.propagate =True
            hijack('RapidOCR')

        # 只读配置，不改写 YAML：避免破坏用户文件的注释与排版
        with open(OCR_CONFIG_PATH, 'r', encoding='utf-8') as f:
            config = yaml.safe_load(f)

        global_config = config.get('Global', {})
        if 'model_root_dir' not in global_config:
            logger.warning(f"model_root_dir not found in config, using default: {DEFAULT_MODEL_PATH}")
        model_root_dir = global_config.get('model_root_dir') or DEFAULT_MODEL_PATH
        model_root_path = os.path.abspath(model_root_dir)
        if not os.path.exists(model_root_path):
            os.makedirs(model_root_path, exist_ok=True)
            logger.warning(f"Created model directory: {model_root_path}")

        # 引擎类型与模型目录通过 params 覆盖，其余配置仍从 YAML 完整加载，且不写回文件
        from rapidocr.utils.typings import EngineType
        self._engine = RapidOCR(config_path=OCR_CONFIG_PATH, params={
            'Global.model_root_dir': model_root_dir,
            # 关闭宽图上下补边（YAML 默认 8）：HP/等级横条超宽高比时被补成
            # ~210px 高，det 在补边图上会把并列数字连成一框（getAllServanthp
            # 读成一串数字的根因，2026-11 实测 MuMu 战斗截图定位）
            'Global.width_height_ratio': -1,
            'Det.engine_type': EngineType(engine_type),
            'Cls.engine_type': EngineType(engine_type),
            'Rec.engine_type': EngineType(engine_type),
        })
        logger.warning(f"OCR engine type set to {engine_type}")
        return True

    def ocrSingle(self, img, padding=0):
        with self._lock:
            self._engine.use_det=False
            res = self._engine(self.panding(img, padding))
            self._engine.use_det=True
        if res.txts:
            logger.debug(f'ocrSingle: {list(zip(res.txts, res.scores))}')
        return res
    
    def panding(self, img, padding=0):
        """对图像进行四边扩展，返回扩展后的图像。"""
        return copyMakeBorder(img, padding, padding, padding, padding, BORDER_CONSTANT, value=0) if padding>0 else img

    def ocrSingleText(self, img, padding=0) -> str:
        res = self.ocrSingle(img, padding)
        # res.vis("result.jpg")
        if not res.txts or res.scores[0] < 0.6: return ''
        return "".join( i.strip() for i in res.txts)

    def pandingOcr(self, img, padding=0):
        """对图像进行四边扩展后执行 OCR，返回原始结果；无文本返回 None"""
        with self._lock:
            res = self._engine(self.panding(img, padding))
        # res.vis("result.jpg")
        if not res.txts:
            return 
        logger.debug(f'ocr: {list(zip(res.txts, res.scores))}')
        return res
    
    @logit(logger, transform=lambda x: x)
    def ocrInt(self, img, padding=0) -> int:
        """识别图片中的数字并返回整数，非数字部分会被忽略。"""
        res = self.ocrSingleText(img, padding)
        return int(''.join(i for i in res if '0' <= i <= '9')) if res and any('0' <= i <= '9' for i in res) else None
    
    @logit(logger, transform=lambda x: x)
    def ocrAllInt(self, img, padding=0) -> int:
        """识别图片中的所有数字，返回整数列表（非数字部分会被忽略）。"""
        res = self.ocrArea(img, padding)
        if not res: return []
        return [int(''.join(i for i in text if '0' <= i <= '9')) for text in res if text.strip() and any('0' <= i <= '9' for i in text)]

    @logit(logger, transform=lambda x: x)
    def ocrText(self, img, padding=0) -> str:
        """识别图片中的文本并返回字符串。"""
        res = self.pandingOcr(img, padding)
        if not res: return ''
        return "".join( i.strip() for i in res.txts)

    @logit(logger, transform=lambda x: '|'.join(x))
    def ocrArea(self, img, padding=0) -> list[str]:
        """识别图片中的所有区域文本，返回文本列表"""
        res = self.pandingOcr(img, padding)
        if not res: return []
        return [i.strip() for i in res.txts]
    
    @logit(logger, transform=lambda x: x) 
    def ocrCoordinate(self, img, target_pos=TargetPos.MID, padding=0) -> list[tuple[str, list[int]]]:
        """识别图片中的所有区域坐标，返回文字和坐标列表。"""
        res = self.pandingOcr(img, padding)
        if not res: return []
        return [(i[0].strip(), (lambda c: [int(c[0]-padding), int(c[1]-padding)])(TargetPos.getXY(i[1], target_pos))) for i in zip(res.txts, res.boxes)]

ocr = Ocr()
