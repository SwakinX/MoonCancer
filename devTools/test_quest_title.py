# coding:utf-8
"""关卡入口标题识别匹配 自测脚本（P4 标题直连锁定）。

用法（工作树根目录执行即可，脚本自行切到包目录定位模型/缓存）：
    python devTools/test_quest_title.py [截图路径]
不带路径时默认 ../logs/Screenshot.png（游戏内关卡入口弹窗截图）。

流程：截图 → 标题区域 OCR → nice_quests 任务名模糊匹配 → 候选剧本清单
     → 逐个下载解析（入缓存），打印页数/角色/首页预览。
"""
import os
import sys

PKG = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'MoonCancer'))
sys.path.insert(0, PKG)
os.chdir(PKG)   # 模型（../models）与缓存（../config）路径与应用 chdir 约定一致

import cv2                                # noqa: E402
from common.config import cfg as cfg_proxy  # noqa: E402
from scripts.voice.atlas import AtlasClient, AtlasUnavailable  # noqa: E402
from common.const import QUEST_TITLE_RECT  # noqa: E402
from scripts.detect.ocr import ocr            # noqa: E402
from scripts.voice.script_parser import normalize  # noqa: E402


def main() -> int:
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join('..', 'logs', 'Screenshot.png')
    img = cv2.imread(path)
    if img is None:
        print(f'截图读取失败: {path}')
        return 1
    H, W = img.shape[:2]
    x1, y1, x2, y2 = (int(v * (W if i % 2 == 0 else H)) for i, v in enumerate(QUEST_TITLE_RECT))
    ocr.init('onnxruntime')
    title = ocr.ocrText(img[y1:y2, x1:x2], padding=20)
    print(f'截图: {path}')
    print(f'标题 OCR: {title!r}（区域 {QUEST_TITLE_RECT}）')
    if not title or len(normalize(title)) < 4:
        print('标题过短/为空，无法匹配（确认截图是关卡入口弹窗）')
        return 1

    client = AtlasClient(cfg_proxy.region.value)
    try:
        quests = client.get_quests()
        print(f'任务索引: {len(quests)} 条（缓存于 config/{cfg_proxy.region.value}/quests.json）')
    except AtlasUnavailable as e:
        print(f'任务索引下载失败（检查网络）: {e}')
        return 1

    sids = client.match_quests(title)
    if not sids:
        print('未匹配到任务（标题与任务名差异过大？把本输出发回排查）')
        return 1
    print(f'候选剧本 {len(sids)} 个:')
    for sid in sids:
        try:
            ps = client.get_parsed_script(sid)
        except AtlasUnavailable as e:
            print(f'  {sid}: 下载失败 {e}')
            continue
        preview = ps.pages[0].text[:24] if ps.pages else '(空)'
        print(f'  {sid}: {len(ps.pages)} 页，角色 {ps.characters}')
        print(f'    首页: [{ps.pages[0].speaker}] {preview}')
    print('OK — 以上剧本已入缓存，eisyou 开听即走直连锁定')
    return 0


if __name__ == '__main__':
    sys.exit(main())
