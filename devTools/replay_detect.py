# coding: utf-8
"""识别谓词行为对拍工具（声明迁移的安全网）。

--capture：用当前代码实现对 帧集×谓词 求值，结果落 JSON（金标期望值）；
--replay：同帧同谓词重跑，与金标逐条 diff——任一不一致即行为漂移，退出码 1。

帧源缺省 = MuMu 共享截图目录 + 仓库 logs 存档（异常现场帧，免费且不可复得）。
帧统一按 snapshot 规则归一化 1280×720（ratio = 原宽/1280）。无设备离线运行：
XDetectBase.__new__ 绕过构造截图，模板/OCR 原语直接作用在注入帧上。

用法:
    uv run python devTools/replay_detect.py --capture logs/detect_gold_M1.json
    uv run python devTools/replay_detect.py --replay logs/detect_gold_M1.json
    可选 --frames DIR（可多次）--names a,b,c
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'MoonCancer'))

DEFAULT_FRAME_DIRS = [r'D:\MuMu共享文件夹\Screenshots', str(ROOT / 'logs')]
DEFAULT_NAMES = 'isChapterClearance,isNeedFormationServant,isSkip'


def _collect_frames(dirs):
    """收集帧：显示名（目录名/文件名，保唯一）→ 路径"""
    frames = {}
    for d in dirs:
        p = Path(d)
        if not p.is_dir():
            print(f'[warn] 帧目录不存在，跳过: {d}')
            continue
        for f in sorted(p.glob('*.png')):
            frames[f'{p.name}/{f.name}'] = f
    return frames


def _load_frame(path):
    """读帧并按 snapshot 规则归一化；返回 (im, ratio) 或 None

    中文路径 cv2.imread 在 Windows 上失败，走 fromfile+imdecode"""
    im = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
    if im is None:
        return None
    ratio = im.shape[1] / 1280
    if im.shape[:2] != (720, 1280):
        im = cv2.resize(im, (1280, 720), interpolation=cv2.INTER_AREA)
    return im, ratio


def _new_detect():
    """无设备检测实例：__new__ 绕过构造截图（im/ratio 逐帧注入），CN 模板组

    snapshot 覆盖为 no-op：原语 _crop(refresh=True) 默认重截屏，这里必须
    停在注入帧上（刷新语义保留：节点间同帧复用与实机一致）。"""
    os.chdir(ROOT / 'MoonCancer')   # common.image 的 ASSETS_DIR 相对运行目录（应用约定）
    from scripts.detect.ocr import ocr
    ocr.init()                      # 显式预热：ocrText→pandingOcr 无 init 守卫（实机由守卫路径先暖机）
    from scripts.detect.detector import XDetectBase, XDetectCN
    inst = XDetectBase.__new__(XDetectCN)
    inst.time = time.time()
    inst.snapshot = lambda: None
    return inst


def _jsonable(v):
    """tuple → list（坐标/坐标列表），其余 JSON 原生类型原样"""
    if isinstance(v, (tuple, list)):
        return [_jsonable(x) for x in v]
    return v


def evaluate(inst, names, im, ratio):
    """单帧 × 全谓词求值；异常按 None 记录并返回错误明细"""
    inst.im, inst.ratio = im, ratio
    out, errs = {}, []
    for name in names:
        try:
            out[name] = _jsonable(getattr(inst, name)())
        except Exception as e:
            out[name] = None
            errs.append(f'{name}: {e!r}')
    return out, errs


def run_capture(inst, frames, names):
    results, all_errs, skipped = {}, [], 0
    t0 = time.time()
    for key, path in frames.items():
        norm = _load_frame(path)
        if norm is None:
            skipped += 1
            continue
        per, errs = evaluate(inst, names, *norm)
        results[key] = per
        all_errs += [f'{key} / {e}' for e in errs]
    hits = {n: sum(1 for r in results.values() if r.get(n) not in (None, False, [], ''))
            for n in names}
    print(f'[capture] 帧数={len(results)} 跳过={skipped} 耗时={time.time() - t0:.1f}s')
    print(f'[capture] 逐谓词命中数（金标正样本观察）: {hits}')
    for e in all_errs[:20]:
        print(f'[capture][err] {e}')
    if len(all_errs) > 20:
        print(f'[capture][err] ...共 {len(all_errs)} 条异常')
    return results


def run_replay(inst, frames, names, gold):
    gold_results = gold.get('results', {})
    actual, skipped = {}, 0
    for key, path in frames.items():
        norm = _load_frame(path)
        if norm is None:
            skipped += 1
            continue
        actual[key], _ = evaluate(inst, names, *norm)

    diffs = []
    for key in sorted(set(gold_results) | set(actual)):
        g, a = gold_results.get(key), actual.get(key)
        if g is None or a is None:
            diffs.append(f'{key}: 帧集漂移（gold={"有" if g else "无"} actual={"有" if a else "无"}）')
            continue
        for name in names:
            if g.get(name) != a.get(name):
                diffs.append(f'{key} / {name}: gold={g.get(name)!r} actual={a.get(name)!r}')
    print(f'[replay] 帧数={len(actual)} 跳过={skipped} 对比条目={len(actual) * len(names)}')
    if diffs:
        print(f'[replay] 不一致 {len(diffs)} 条（行为漂移，禁止合入）:')
        for d in diffs[:50]:
            print(f'  - {d}')
        if len(diffs) > 50:
            print(f'  ...共 {len(diffs)} 条')
        return 1
    print('[replay] 全部一致：行为零漂移')
    return 0


def main():
    ap = argparse.ArgumentParser(description='识别谓词行为对拍（capture=记金标 / replay=对拍 diff）')
    ap.add_argument('--capture', help='金标输出 JSON 路径')
    ap.add_argument('--replay', help='金标输入 JSON 路径（与 --capture 互斥）')
    ap.add_argument('--frames', action='append', help='帧目录（可多次；缺省 MuMu 共享目录 + logs）')
    ap.add_argument('--names', default=DEFAULT_NAMES, help=f'逗号分隔谓词名（缺省 {DEFAULT_NAMES}）')
    args = ap.parse_args()
    if bool(args.capture) == bool(args.replay):
        ap.error('--capture 与 --replay 必须二选一')

    names = [s.strip() for s in args.names.split(',') if s.strip()]
    # 相对路径按调用时 cwd（仓库根约定）解析，之后 chdir 到 MoonCancer 运行目录
    out_path = Path(args.capture).resolve() if args.capture else None
    gold_path = Path(args.replay).resolve() if args.replay else None
    dirs = [str(Path(d).resolve()) for d in (args.frames or DEFAULT_FRAME_DIRS)]
    frames = _collect_frames(dirs)
    if not frames:
        print('[error] 无可用帧')
        return 1
    print(f'[info] 帧目录: {dirs}；帧数={len(frames)}；谓词={names}')

    inst = _new_detect()
    missing = [n for n in names if not callable(getattr(inst, n, None))]
    if missing:
        print(f'[error] 谓词在检测类上不存在: {missing}')
        return 1

    if args.capture:
        results = run_capture(inst, frames, names)
        doc = {'meta': {'names': names, 'frames': len(results), 'time': time.strftime('%Y-%m-%d %H:%M:%S')},
               'results': results}
        out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding='utf-8')
        print(f'[capture] 金标已写: {out_path}')
        return 0

    gold = json.loads(gold_path.read_text(encoding='utf-8'))
    gold_names = gold.get('meta', {}).get('names', [])
    if gold_names != names:
        print(f'[warn] 谓词集与金标不一致: gold={gold_names} current={names}（按当前谓词集对比）')
    return run_replay(inst, frames, names, gold)


if __name__ == '__main__':
    raise SystemExit(main())
