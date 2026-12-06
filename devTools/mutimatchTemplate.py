import cv2
import numpy as np

def non_max_suppression(boxes, scores, threshold=0.3):
    """
    非极大值抑制，去除重叠的匹配框
    :param boxes: 匹配框数组，每行 [x1, y1, x2, y2]
    :param scores: 对应的匹配分数
    :param threshold: 重叠（IoU）阈值
    :return: 筛选后的匹配框和分数
    """
    if len(boxes) == 0:
        return [], []

    areas = (boxes[:, 2] - boxes[:, 0] + 1) * (boxes[:, 3] - boxes[:, 1] + 1)

    order = scores.argsort()[::-1]

    keep = []
    while order.size > 0:
        i = order[0]
        keep.append(i)

        xx1 = np.maximum(boxes[i, 0], boxes[order[1:], 0])
        yy1 = np.maximum(boxes[i, 1], boxes[order[1:], 1])
        xx2 = np.minimum(boxes[i, 2], boxes[order[1:], 2])
        yy2 = np.minimum(boxes[i, 3], boxes[order[1:], 3])

        w = np.maximum(0.0, xx2 - xx1 + 1)
        h = np.maximum(0.0, yy2 - yy1 + 1)
        inter = w * h

        ovr = inter / (areas[i] + areas[order[1:]] - inter)

        inds = np.where(ovr <= threshold)[0]
        order = order[inds + 1]

    return [boxes[i] for i in keep], [scores[i] for i in keep]



def find_all_matches(image, template, threshold=0.1, nms_threshold=0.3):
    """
    找出图像中所有匹配模板的位置
    :param image: 输入图像
    :param template: 模板图像
    :param threshold: 匹配阈值 (0-1)
    :param nms_threshold: 非极大值抑制阈值
    :return: 匹配位置列表和对应的分数
    """
    boxes = None
    scores = None
    for tmp in template:
        result = cv2.matchTemplate(image, tmp[0], cv2.TM_SQDIFF_NORMED,mask=tmp[1])
        h, w,_ = tmp[0].shape
        loc = np.where(result < threshold)
        matches = []
        score = []
        for pt in zip(*loc[::-1]):
            matches.append(pt)
            score.append(result[pt[1], pt[0]])  # 注意坐标顺序是(y,x)
        if boxes is None:
            boxes = np.array([[x, y, x+w, y+h] for (x,y) in matches])
        else:
            b = np.array([[x, y, x+w, y+h] for (x,y) in matches])
            boxes = np.vstack((boxes, b))
        if scores is None:
            scores = np.array(score)
        else:
            s = np.array(score)
            scores = np.hstack((scores, s))
        pass
    if len(matches) > 0:
        matches, scores = non_max_suppression(boxes, scores, nms_threshold)
    
    return matches, scores

from common.image import IMG
# 使用示例
img = cv2.imread('Screenshot.png')
template = (IMG.ORDEALQUEST0,IMG.ORDEALQUEST1,IMG.ORDEALQUEST2,IMG.ORDEALQUEST3)

matches, scores = find_all_matches(img, template, threshold=0.06)

img_color = img.copy()

for (x1, y1, x2, y2), score in zip(matches, scores):
    cv2.rectangle(img_color, (x1, y1), (x2, y2), (0, 255, 0), 2)
    cv2.putText(img_color, f"{score:.2f}", (x2, y2-5), 
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1)

cv2.imwrite('Matches.png', img_color)
