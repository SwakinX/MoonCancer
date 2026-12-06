# coding: utf-8
from enum import Enum
import numpy as np
import cv2, os
from qfluentwidgets import FluentIconBase,Theme

ASSETS_DIR = '../assets/images'

class IMGUI(FluentIconBase, Enum):

    BB = "BB.png"
    BB_ICO = "BB.ico"
    FGO = "FGO.png"
    MOONCELL = "MoonCell.png"
    MOONFARSIDE = "MoonFarSide.png"
    LOGO = "Logo.png"
    LOGO_ICO = "Logo.ico"
    EMBLEM = "Emblem.png"
    LOSTBELT = "LostBelt.jpg"
    START = "start.png"
    SUMMER = "summer.png"
    BBSSR1 = "BB(SSR)_1.png"
    BBSSR6= "BB(SSR)_6.png"
    BB1 = "BB_1.png"
    BBSSR4 = "BB(SSR)_4.png"
    BBDUBAI1 = "BBDubai_1.png"
    SAKURA = "Sakura.png"
    EISYOU = "Eisyou.png"
    SERAPH = "SERAPH.png"
    FUFU = "fufu.gif"
    BKG = "background.jpg"
    GOLD = "gold.png"
    SILVER = "silver.png"
    BLUE = "blue.png"
    COPPER = "copper.png"
    COLORFUL = "colorful.png"

    def path(self, theme=Theme.AUTO):
        return f":/imagesUI/{self.value}"

def named_icon_path(subdir, name):
    """命名模板文件路径（礼装/戴冠战等下拉框图标用）；占位项（如'event_ce'）
    或首次安装资源未同步时文件不存在，返回 None"""
    path = os.path.join(ASSETS_DIR, subdir, f'{name}.png')
    return path if os.path.exists(path) else None

def cv_imread(file_path):
    cv_img = cv2.imdecode(np.fromfile(file_path,dtype=np.uint8),-1)
    return cv_img

def _list_png(subdir=''):
    """列出模板目录下的 png；目录不存在（首次安装尚未下载资源）时返回空列表"""
    path = os.path.join(ASSETS_DIR, subdir) if subdir else ASSETS_DIR
    try:
        return [i for i in os.listdir(path) if i.endswith('.png')]
    except OSError:
        return []

def _load_rgba(file_path):
    """读取带 alpha 的模板图 → (BGR, ALPHA)；缺失/损坏/无 alpha 通道时返回 None"""
    try:
        img = cv_imread(file_path)
        if img is None or img.ndim < 3 or img.shape[2] < 4:
            return None
        return (img[..., :3], img[..., 3])
    except Exception:
        return None

class _TemplateGroup:
    """检测模板组：属性名为大写文件名 stem，值为 (BGR, ALPHA)。

    首次安装资源尚未下载时目录不存在，构造为空组（导入期不抛错）；
    资源同步完成后由 reload_image_templates() 原地填充，已有引用自动生效。
    fallback 用于子区域组（cn/jp）缺失模板时回退基础模板（与原继承结构一致）。"""

    def __init__(self, subdir='', fallback=None):
        self._subdir = subdir
        self._fallback = fallback
        self._names = []
        self.reload()

    def reload(self):
        for name in self._names:
            try:
                delattr(self, name)
            except AttributeError:
                pass
        self._names = []
        for i in _list_png(self._subdir):
            path = os.path.join(ASSETS_DIR, self._subdir, i) if self._subdir else os.path.join(ASSETS_DIR, i)
            data = _load_rgba(path)
            if data is None:
                continue
            name = i[:-4].upper()
            setattr(self, name, data)
            self._names.append(name)

    def __getattr__(self, name):
        # 仅在自身未加载该模板时触发：回退到基础模板组（与原 (BASE,) 继承一致）
        if name.startswith('_'):
            raise AttributeError(name)
        fallback = object.__getattribute__(self, '_fallback')
        if fallback is not None:
            return getattr(fallback, name)
        raise AttributeError(name)

def _load_named(subdir):
    """文件名模板字典（礼装/冠位战）：文件名 stem → (BGR, ALPHA)"""
    d = {}
    for i in _list_png(subdir):
        data = _load_rgba(os.path.join(ASSETS_DIR, subdir, i))
        if data is not None:
            d[i[:-4]] = data
    return d

class IMG(Enum):
    # 检测模板：导入时资源可能尚未下载 → 空组/空表；同步后 reload_image_templates() 填充
    # 注意：类体内 BASE 是原始 _TemplateGroup 对象（Enum 成员包装在类创建之后），
    # fallback 引用同一对象，与 IMG.BASE.value 是同一个实例
    BASE = _TemplateGroup('')
    IMG_CN = _TemplateGroup('cn', fallback=BASE)
    IMG_JP = _TemplateGroup('jp', fallback=BASE)
    REISOU = _load_named('reisou')
    REISOU['event_ce'] = None  # 无礼装时的占位选项
    GRANDDUEL = _load_named('grandduel')
    if not GRANDDUEL:
        GRANDDUEL['berserker'] = None  # 空资源时保底选项，避免配置校验器无可用项

def reload_image_templates():
    """资源同步完成后重新加载检测模板（原地更新，XDetect/配置校验器等已有引用自动生效）"""
    IMG.BASE.value.reload()
    IMG.IMG_CN.value.reload()
    IMG.IMG_JP.value.reload()
    new_reisou = _load_named('reisou')
    new_reisou['event_ce'] = None
    reisou = IMG.REISOU.value
    reisou.clear()
    reisou.update(new_reisou)
    new_gd = _load_named('grandduel')
    gd = IMG.GRANDDUEL.value
    gd.clear()
    gd.update(new_gd)
    if not gd:
        gd['berserker'] = None
