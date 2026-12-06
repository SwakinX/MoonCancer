# coding: utf-8
"""aircv 轻量版：fastcap 移植所需的两个图像工具（源自 airtest aircv，Apache-2.0）。

不整体引入 aircv（模板匹配等由 MoonCancer detector 自实现）。
"""
import cv2
import numpy as np


def rotate(img, angle=90, clockwise=True):
    """使图片可顺时针或逆时针旋转 90/180/270 度。默认 clockwise=True：顺时针。"""

    def count_clock_rotate(img):
        # 逆时针旋转 90°
        rotate_img = cv2.transpose(img)
        rotate_img = cv2.flip(rotate_img, 0)
        return rotate_img

    # 将角度旋转转化为逆时针旋转 90° 的次数
    counter_rotate_time = (4 - angle / 90) % 4 if clockwise else (angle / 90) % 4
    for i in range(int(counter_rotate_time)):
        img = count_clock_rotate(img)

    return img


def string_2_img(pngstr):
    if not pngstr:
        # 帧为空时返回 None（与 airtest 行为一致）：minicap/javacap 读帧超时会 yield None
        return None
    nparr = np.frombuffer(pngstr, np.uint8)
    try:
        img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
    except cv2.error:
        # 帧为空时返回 None（与 airtest 行为一致）
        img = None
    return img


class utils:  # noqa: N801 —— 兼容移植代码里 aircv.utils.string_2_img 的调用形态
    string_2_img = staticmethod(string_2_img)
