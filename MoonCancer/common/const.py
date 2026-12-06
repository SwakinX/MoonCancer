YEAR = 2026
AUTHOR = "Swakin"
# 版本唯一权威源：__semver__（语义版本；pyproject 由 testGUI 版本工具同步为第二副本，
# version.ini 由构建流程派生）
# BUILD_DATE（构建日期）由 testGUI 版本工具发版时写入；VERSION 为显示派生（勿手改）
__semver__ = "3.0.0"
BUILD_DATE = "261205"
VERSION = f"{__semver__} {BUILD_DATE}"
AUTHOR_URL = "https://swakinx.github.io"
HELP_URL = "https://swakinx.github.io/posts/mooncancer0/"
SPONSOR_URL = f"{HELP_URL}#sponsor"
BILIBILI_URL = "https://space.bilibili.com/11779164"
REPO_URL = "https://github.com/SwakinX/MoonCancer"
FEEDBACK_URL = "https://github.com/SwakinX/MoonCancer/issues"
RELEASE_URL = "https://github.com/SwakinX/MoonCancer/releases/latest"

OCR_CONFIG_PATH =r"../assets/config/config.yaml"
DEFAULT_MODEL_PATH = '../models'
# F1-F10        选取编队
# 12345         选卡,234指向技能的目标,铜银苹果
# 678           宝具卡,选取剧情选项,8选取第一个关卡
# QWER          御主技能,W剧情选项/金苹果
# TYUIOP        换人礼装
# <BackSpace>   跳过/商店
# =             无响应区域
# ASDFGHJKL     从者技能,F取消,K确认/铜苹果
# ;             刷新助战列表
# '             自动编队
# \\            下一个无限池
# Z             确认换人/关闭
# X             对战结束时不发送好友申请
# C             战败撤退
# V             下拉苹果列表
# B             御主任务
# N             每周任务
# M             再次进行十连召唤
# ,.            左右
# /             地图显示切换
# <Space>       选卡/下一步/菜单
# NUM4-9        选取敌人,NUM7返回/关闭

# 键盘按键与屏幕坐标的映射
KEYMAP = {
    '\x70': (0.363, 0.069),   # VK_F1 p
    '\x71': (0.383, 0.069),   # VK_F2 q
    '\x72': (0.403, 0.069),   # VK_F3 r
    '\x73': (0.423, 0.069),   # VK_F4 s
    '\x74': (0.442, 0.069),   # VK_F5 t
    '\x75': (0.461, 0.069),   # VK_F6 u
    '\x76': (0.481, 0.069),   # VK_F7 v
    '\x77': (0.500, 0.069),   # VK_F8 w
    '\x78': (0.520, 0.069),   # VK_F9 x
    '\x79': (0.539, 0.069),   # VK_F10 y
    '1': (0.145, 0.611),
    '2': (0.312, 0.611),
    '3': (0.507, 0.611),
    '4': (0.684, 0.611),
    '5': (0.860, 0.611),
    '6': (0.337, 0.282),
    '7': (0.509, 0.282),
    '8': (0.660, 0.282),
    '\xBB': (0.684, 0.064),   # = VK_OEM_PLUS »
    '\x08': (0.979, 0.064),   # VK_BACK 
    'Q': (0.938, 0.440),
    'W': (0.709, 0.440),
    'E': (0.777, 0.440),
    'R': (0.847, 0.440),
    'T': (0.109, 0.500),
    'Y': (0.266, 0.500),
    'U': (0.422, 0.500),
    'I': (0.578, 0.500),
    'O': (0.734, 0.500),
    'P': (0.891, 0.500),
    '\xDC': (0.948, 0.340),   # \ VK_OEM_5 Ü
    'A': (0.057, 0.796),
    'S': (0.127, 0.796),
    'D': (0.201, 0.796),
    'F': (0.303, 0.796),
    'G': (0.377, 0.796),
    'H': (0.448, 0.796),
    'J': (0.550, 0.796),
    'K': (0.626, 0.796),
    'L': (0.696, 0.83),
    '\xBA': (0.724, 0.182),   # ; VK_OEM_1 º
    '\xDE': (0.297, 0.9),   # ' VK_OEM_7 Þ
    'Z': (0.500, 0.874),
    'X': (0.135, 0.863),
    'C': (0.258, 0.444),
    'V': (0.792, 0.694),
    'B': (0.412, 0.922),
    'N': (0.606, 0.155),
    'M': (0.23, 0.94),
    '\xBC': (0.035, 0.500),   # , VK_OEM_COMMA ¼
    '\xBE': (0.965, 0.500),   # . VK_OEM_PERIOD ¾
    '\xBF': (0.819, 0.915),   # / VK_OEM_2  ¿
    '\x1B': (0.031, 0.056),    # VK_ESCAPE
    ' ': (0.962, 0.97),       # Space
    '\x25': (0.895, 0.707),    # VK_LEFT %
    '\x26': (0.926, 0.654),    # VK_UP &
    '\x27': (0.956, 0.707),    # VK_RIGHT '
    '\x28': (0.926, 0.757),    # VK_DOWN (
    '\x64': (0.035, 0.197),    # VK_NUMPAD4 d
    '\x65': (0.230, 0.197),    # VK_NUMPAD5 e
    '\x66': (0.426, 0.197),    # VK_NUMPAD6 f
    '\x67': (0.111, 0.056),    # VK_NUMPAD7 g
    '\x68': (0.267, 0.056),    # VK_NUMPAD8 h
    '\x69': (0.423, 0.056),    # VK_NUMPAD9 i
}
from enum import Enum, auto

TASK_TYPES = {
    "daily":  "日常任务",
    "battle": "开始战斗",
    "main":   "过主线",
    "free":   "清理Free",
    "first":  "首通关卡",
    "kidou":  "启动游戏",
    "planting": "种苹果",
}

class TaskType(Enum):
    DAILY = "daily"
    BATTLE = "battle"
    MAIN = "main"
    FREE = "free"
    FIRST = "first"
    KIDOU = "kidou"
    PLANTING = "planting"

    @classmethod
    def get_task_name(cls, task_value: str) -> str:
        """获取任务类型的显示名称（可被翻译的文本）"""
        return TASK_TYPES.get(task_value, task_value)


class PlanType(Enum):
    """Plan types to execute after task completion"""
    NONE = auto()
    SHUTDOWN = auto()
    SLEEP = auto()
    HALT = auto()


class TaskStatus(Enum):
    IDLE = "idle"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    STOPPED = "stopped"

DAILYQUEST = ('无任务', '白纸化地球', '冠位戴冠战', '种苹果')
APPLE = {"金苹果":0,"银苹果":1,"蓝苹果":2,"铜苹果":3,"彩苹果":4}
SIMULATORS = {
    "mumu": ("mumu", 0, "MuMuVMMHeadless.exe"),
    "leidian": ("leidian", 1, "Ld9BoxHeadless.exe"),
    "leidian14": ("leidian14", 2, "Ld9BoxHeadless.exe"),
    "bluestacks_nxt": ("bluestacks_nxt", 3, "HD-Player.exe"),
    'xiaoyao_nat': ('xiaoyao_nat', 4, "MEmuHeadless.exe"),
    'yeshen': ('yeshen', 5, "NoxVMHandle.exe"),
    "other":("other",6,"")
}
ORDEALQUEST = {
    #名称：(点击位置，参考位置，坐标，是否滑动)
    "冰火药":          (0, 1, (0.512, 0.26),0),
    "术棋子":          (0, 1, (0.467, 0.31),0),
    "贝壳羽毛":        (0, 2, (0.718, 0.478),0),
    "书页证":          (1, 2, (0.718, 0.478),0),
    "量子":            (0, 1, (0.39, 0.412),1),
    "骑术杀狂辉石":        (0, 2, (0.573, 0.864),0), 
    "钢戒指":          (0, 1, (0.445, 0.23),0), 
    "骑棋子":          (0, 1, (0.555, 0.61),1), 
    "炉心古铃":        (0, 2, (0.376, 0.5),0),
    "剑弓枪辉石":          (0, 1, (0.48, 0.465),1),
    "种子":            (0, 1, (0.47, 0.89),0),
    "灯箭头锁(90⭐)":(0, 1, (0.684, 0.5),0),
    "果实(90⭐)":    (1, 1, (0.314,0.285),0),
    "煌星银冠":        (0, 1, (0.314,0.285),0),
    "狂棋子":          (0, 1, (0.546, 0.385),1), 
    "弓棋子":          (0, 1, (0.34,0.56),0), 
    "龙鳞蛇玉(90⭐⭐)": (0, 2, (0.515,0.919),0),
    "立方体齿轮":       (0, 1, (0.6,0.515),0),
    "月光核双晶(90⭐⭐)":(1, 1, (0.6,0.515),0)
}
ALLVOICE = {
    "成男声音，沉稳": "zh-CN-YunjianNeural",
    "少男声音，活泼": "zh-CN-YunxiNeural",
    "幼男声音，童稚": "zh-CN-YunxiaNeural",
    "成男声音，温和": "zh-CN-YunyangNeural",
    "成女声音，自然": "zh-CN-XiaoxiaoNeural",
    "少女声音，甜美": "zh-CN-XiaoyiNeural",
    "陕西女声，亲切": "zh-CN-XiaoniNeural",
    "辽宁女声，爽朗": "zh-CN-XiaobeiNeural",
    "台湾男声，温和": "zh-TW-YunJheNeural",
    "台湾女声，温柔": "zh-TW-HsiaoChenNeural",
    "台湾女声，轻快": "zh-TW-HsiaoYuNeural",
    "东北女声，豪爽": "zh-CN-liaoning-XiaobeiNeural",
    "陕西女声，朴实": "zh-CN-shaanxi-XiaoniNeural"
}
REGION = ('CN', 'JP')
DEFAULT_VOICE_KEY = "成男声音，沉稳"   # 配音表预填充/空角色默认音色（zh-CN-YunjianNeural）

# 关卡入口弹窗标题 OCR 区域（相对坐标，活动弹窗真截图实测校准；
# 已裁掉右侧 推荐/等级 噪声）——fgoDetect.getQuestTitle / devTools/区域回归共用
QUEST_TITLE_RECT = (0.60, 0.165, 0.79, 0.228)
# 包名与地区的映射
# PACKAGE_TO_REGION = {
#     'com.bilibili.fatego': 'CN',      # 国服
#     'com.aniplex.fategrandorder': 'JP',   # 日服
#     'com.aniplex.fategrandorder.en': 'NA',# 美服
#     'com.xiaomeng.fategrandorder': 'TW',  # 台服
#     'com.aniplex.fategrandorder.kr': 'KR',# 韩服
# }


