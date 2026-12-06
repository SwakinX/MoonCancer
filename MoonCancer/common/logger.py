# coding:utf-8
import logging,platform,os,time,sys,re,threading
from logging.handlers import TimedRotatingFileHandler
from copy import copy
from functools import wraps
from common.signal import signal
from inspect import isfunction
import warnings
with warnings.catch_warnings():
    warnings.filterwarnings("once")

# 配置名前缀的配色板（中等亮度，深/浅主题下均可读）
_CTX_COLOR_PALETTE = [
    (230, 126, 34),  # 橙
    (39, 174, 96),   # 绿
    (22, 160, 133),  # 青绿
    (41, 128, 185),  # 蓝
    (142, 68, 173),  # 紫
    (192, 57, 43),   # 红
    (199, 21, 133),  # 玫红
    (0, 121, 165),   # 深青
]
# 配置名 -> 颜色索引（进程内按首次出现顺序分配）
_ctx_color_map = {}
_ctx_color_lock = threading.Lock()

# 上下文解析经 common.hooks 钩子注入（scripts.task.context 载入时注册），
# 本模块无需反向依赖 scripts 层即可给日志打上下文标签
from common.hooks import get_current_ctx


def context_ansi_color(name: str) -> str:
    """为配置名生成稳定的 ANSI 前景颜色码。

    按配置名首次出现的顺序依次分配调色板颜色：同配置恒同色，
    前若干个并发配置（≤调色板大小）颜色互不相同，超出的循环复用。"""
    with _ctx_color_lock:
        idx = _ctx_color_map.setdefault(name, len(_ctx_color_map))
    r, g, b = _CTX_COLOR_PALETTE[idx % len(_CTX_COLOR_PALETTE)]
    return f'\x1b[38;2;{r};{g};{b}m'


class ContextTagFilter(logging.Filter):
    """给每条日志打上当前线程所属任务上下文的标签（多开日志隔离的基础）"""

    def filter(self, record):
        ctx = get_current_ctx()
        record.ctx_name = ctx.name if ctx is not None else ''
        return True

class ContextMatchFilter(logging.Filter):
    """只放行指定上下文的日志（挂在按配置独立的文件 handler 上）"""

    def __init__(self, config_name):
        super().__init__()
        self.config_name = config_name

    def filter(self, record):
        return getattr(record, 'ctx_name', '') == self.config_name

class CommonLogFilter(logging.Filter):
    """只放行不属于任何任务上下文的公共日志（挂在全局文件 handler 上）。

    任务上下文的日志由 logs/<配置名>/log.log 独立记录，不流入外层公共日志。
    自行解析上下文而非读取标签，不依赖 handler 之间的处理顺序。"""

    def filter(self, record):
        return get_current_ctx() is None

class QtSignalLogHandler(logging.Handler):
    """Qt信号日志处理器，将日志发送到信号；任务上下文的日志带 [配置名] 前缀"""

    def __init__(self, signal):
        super().__init__()
        self.signal = signal

    def emit(self, record):
        msg = self.format(record)
        name = getattr(record, 'ctx_name', '')
        if name:
            # 先按配置分流（日志面板配置页，不带前缀），再加前缀进主日志
            self.signal.logSignalFor.emit(name, msg)
            # 配置名前缀按配置着色（日志面板 AnsiColorTextEdit 解析 ANSI 渲染）
            msg = f'{context_ansi_color(name)}[{name}]\x1b[0m {msg}'
        self.signal.logSignal.emit(msg)

# Windows系统下启用终端虚拟处理以支持ANSI颜色
if platform.system()=='Windows':(lambda k:k.SetConsoleMode(k.GetStdHandle(-11),7))(__import__('ctypes').windll.kernel32) # -11:STD_OUTPUT_HANDLE, 7:ENABLE_VIRTUAL_TERMINAL_PROCESSING
monoFormatter=logging.Formatter('[%(asctime)s][%(levelname)s]<%(name)s> %(message)s')
monoFormatter.default_time_format = '%H:%M:%S'
if os.getenv('NO_COLOR'):
    def color(*_,**__):return''
    coloredFormatter=monoFormatter
else:
    def color(c=None,f='38'):return'\033[0m'if c is None else f'\033[{f};2;{c>>16&0xFF};{c>>8&0xFF};{c&0xFF}m'
    coloredFormatter=type('ColoredFormatter',(logging.Formatter,),{'__init__':lambda self,*args,**kwargs:logging.Formatter.__init__(self,*args,**kwargs),'format':lambda self,record:((lambda record:(setattr(record,'levelname','\033[{}m[{}]'.format({'DEBUG':'37','INFO':'34','WARNING':'33','CRITICAL':'35','ERROR':'31'}.get(record.levelname,'0'),record.levelname)),logging.Formatter.format(self,record))[-1])(copy(record)))})('\033[32m[%(asctime)s]%(levelname)s\033[36m<%(name)s>\033[0m %(message)s')
    coloredFormatter.default_time_format = '%H:%M:%S'
# 配置根日志记录器(文件日志)
# 日志根目录：缺省相对工作目录——入口脚本 main.py 启动即切到自身目录，故落在
# 程序目录的 ../logs。MC_LOG_DIR 可覆盖（建议绝对路径）：pytest 从仓库根启动，
# 相对路径会落到仓库外的 ../logs；
# tests/conftest.py 在任何被测模块导入前把它指到临时目录
log_dir = os.getenv('MC_LOG_DIR') or "../logs"
if not os.path.exists(log_dir):
    os.makedirs(log_dir)
log_file = f'{log_dir}/log.log'
# 文件日志始终完整记录（DEBUG 级，含每条调用的调用方位置）；MC_DEBUG_LOG=1 表示界面终端默认同步显示调试日志
# 外层公共日志只记录无任务上下文的公共日志，任务日志进 logs/<配置名>/log.log（见 add_context_handler）
DEBUG_LOG = bool(os.getenv('MC_DEBUG_LOG'))
_tag_filter = ContextTagFilter()
# 独立测试进程（testGUI，MC_TEST_GUI=1）不挂主日志文件：它与主程序各持一份
# log.log 句柄，跨天轮转 rename 必然 WinError 32（Windows 不允许移动打开中的
# 文件）；测试日志由 test_gui/context.py 写独立 testGUI.log，输出链不受影响
if os.getenv('MC_TEST_GUI'):
    file_handler = None
else:
    file_handler = TimedRotatingFileHandler(log_file, when='midnight', backupCount=7, encoding='utf-8')
    file_handler.setFormatter(monoFormatter)
    file_handler.setLevel(logging.DEBUG)
    file_handler.addFilter(_tag_filter)
    file_handler.addFilter(CommonLogFilter())
    logging.root.addHandler(file_handler)

# 原生崩溃（SIGABRT/SIGSEGV 等，如 Qt 跨线程 qFatal→abort、shiboken 段错误）时，
# 自动把所有线程的 Python 调用栈写入 crash.log——此类崩溃无 Python 异常可捕获，
# 是定位 Qt/shiboken 层硬崩溃的唯一手段
try:
    import faulthandler
    _crash_log = open(os.path.join(log_dir, 'crash.log'), 'a', encoding='utf-8')
    faulthandler.enable(file=_crash_log)
except Exception:
    _crash_log = None

# 按配置独立的日志 handler 表（多开日志隔离，由 TaskContext 挂载/移除）
_context_handlers = {}


def safe_config_name(config_name: str) -> str:
    """配置名 → 文件系统安全名：替换 Windows 非法字符并去除首尾空白/点。

    per-config 日志子目录的唯一落盘规则；界面侧打开日志目录等也必须用同一规则换算。
    """
    return re.sub(r'[<>:"|?*\\/]', '_', config_name).strip(' .') or 'default'


def add_context_handler(config_name: str) -> TimedRotatingFileHandler:
    """为指定配置挂载独立日志文件 logs/<配置名>/log.log，返回 handler 供移除

    独立测试进程（MC_TEST_GUI=1）跳过落盘并返回 None——testGUI 会触及各配置
    的 TaskContext，若也打开 logs/<配置名>/log.log 会与主程序跨进程轮转竞争"""
    if os.getenv('MC_TEST_GUI'):
        return None
    if config_name in _context_handlers:
        return _context_handlers[config_name]
    path = os.path.join(log_dir, safe_config_name(config_name), 'log.log')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    handler = TimedRotatingFileHandler(path, when='midnight', backupCount=7, encoding='utf-8')
    handler.setFormatter(monoFormatter)
    handler.setLevel(logging.DEBUG)
    handler.addFilter(ContextMatchFilter(config_name))
    logging.root.addHandler(handler)
    _context_handlers[config_name] = handler
    return handler


def remove_context_handler(handler: TimedRotatingFileHandler):
    """移除并关闭按配置独立的日志 handler"""
    logging.root.removeHandler(handler)
    handler.close()
    for name, h in list(_context_handlers.items()):
        if h is handler:
            _context_handlers.pop(name, None)

def _clean_old_screenshots(days=14):
    """清理 logs 目录中超过保留期的调试截图（停止现场/熔断连拍/手动截图）。

    仅按调试前缀白名单删除，掉落记录（SpecialDrop_*）永久保留。"""
    import glob
    cutoff = time.time() - days * 86400
    for prefix in ('Stop_', 'Fuse_', 'Screenshot'):
        for f in glob.glob(f'{log_dir}/{prefix}*.png'):
            try:
                if os.path.getmtime(f) < cutoff:
                    os.remove(f)
            except OSError:
                pass
_clean_old_screenshots()

class _ConsoleStreamHandler(logging.StreamHandler):
    """终端输出：每次 emit 解析当前 sys.stderr，流已关闭时静默丢弃。

    nemu.CaptureStd 抑制 C 库输出时对 stdout/stderr 做 fd 级重定向——close
    旧对象再 fdopen 重建（scripts/device/nemu.py）。导入期捕获的流实例在
    第一次重定向后即成死流，此后每条终端日志写入失败并刷一屏 logging error
    （真机回归 2026-11-28：API 启动任务连设备后控制台全坏）。运行期解析
    当前流即可跟随重定向；流已关闭（重定向窗口/解释器收尾竞态）静默丢弃，
    文件与 GUI 日志链路不受影响。"""

    def emit(self, record):
        self.stream = sys.stderr
        try:
            super().emit(record)
        except (ValueError, OSError):
            pass

# 配置主日志记录器(控制台日志)
logger=logging.getLogger('MC')
logger.setLevel(logging.DEBUG)  # logger 层放行全部级别，过滤交给各 handler（文件完整记录，终端按需显示）
console_handler=_ConsoleStreamHandler()
console_handler.setFormatter(coloredFormatter)
console_handler.setLevel(logging.INFO)
console_handler.addFilter(_tag_filter)
logger.addHandler(console_handler)
qt_signal_handler = QtSignalLogHandler(signal)
qt_signal_handler.setFormatter(coloredFormatter if not os.getenv('NO_COLOR') else monoFormatter)
qt_signal_handler.setLevel(logging.INFO)
qt_signal_handler.addFilter(_tag_filter)
logger.addHandler(qt_signal_handler)
def hijack(name):
    """拦截第三方库的日志器：接管其首个 handler，统一 INFO 级别与彩色格式"""
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)  
    if logger.handlers:
        handler = logger.handlers[0]
        handler.setLevel(logging.INFO)
        handler.setFormatter(coloredFormatter)
try:
    import scripts.device.fastcap.adb  # noqa: F401  可用性探测：导入失败走 except 分支
    hijack('fastcap')
except ImportError:
    logger.warning("fastcap (adb core) not available, skipping hijack.")

def get_logger(name):return logging.getLogger('MC.'+name)
def logit(logger,level=logging.DEBUG,transform=lambda x:repr(x)[:256]):
    def decorator(func):
        @wraps(func)
        def wrapper(*args,**kwargs):
            x=func(*args,**kwargs)
            if x is not None and logger.isEnabledFor(level):
                caller=sys._getframe(1)
                logger.log(level,f'{func.__name__}: {transform(x)} <- {caller.f_code.co_name}:{caller.f_lineno}')
            return x
        return wrapper
    return decorator

def log_meta(logger):return lambda name,bases,attrs:type(name,bases,{i:logit(logger)(j)if i[0]!='_'and isfunction(j)else j.__class__(logit(logger)(j.__func__))if i[0]!='_'and isinstance(j,(classmethod,staticmethod))else j for i,j in attrs.items()})

def set_debug_log(enabled:bool):
    """运行时切换界面终端/控制台是否同步显示调试日志（文件日志始终完整记录）"""
    lvl = logging.DEBUG if enabled else logging.INFO
    console_handler.setLevel(lvl)
    qt_signal_handler.setLevel(lvl)
