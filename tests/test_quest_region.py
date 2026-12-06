# coding:utf-8
"""关卡入口标题区域回归：真截图 OCR（活动弹窗实测校准，fgoDetect.getQuestTitle 同区域）"""
import os
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

from common.const import QUEST_TITLE_RECT  # noqa: E402

FIXTURE = pathlib.Path(__file__).parent / 'Screenshot_quest.png'
MODELS_DIR = pathlib.Path(__file__).resolve().parents[1] / 'models'
RECT = QUEST_TITLE_RECT


@unittest.skipUnless(FIXTURE.exists(), '缺少 tests/Screenshot_quest.png')
@unittest.skipUnless(MODELS_DIR.is_dir() and any(MODELS_DIR.glob('*.onnx')),
                     '缺少 models/ 下的 onnx 模型（资源未下载）')
class TestQuestTitleRegion(unittest.TestCase):
    def test_title_band(self):
        try:
            import cv2
            from scripts.detect.ocr import ocr
        except Exception as e:                     # 依赖缺失 → 跳过不挂
            self.skipTest(f'OCR 环境不可用: {e}')
        cwd = os.getcwd()
        os.chdir(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer')
        try:
            ocr.init('onnxruntime')                # 模型/配置路径相对包目录
            img = cv2.imread(str(FIXTURE.resolve()))
        except Exception as e:
            self.skipTest(f'OCR 模型不可用: {e}')
        finally:
            os.chdir(cwd)
        H, W = img.shape[:2]
        x1, y1, x2, y2 = (int(v * (W if i % 2 == 0 else H)) for i, v in enumerate(RECT))
        text = ocr.ocrText(img[y1:y2, x1:x2], padding=20)
        from scripts.voice.script_parser import normalize
        self.assertIn('M星之旅', normalize(text))   # 噪声（推荐/等级）不得混入


if __name__ == '__main__':
    unittest.main()
