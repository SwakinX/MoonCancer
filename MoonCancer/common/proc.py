# coding: utf-8
"""子进程安全执行工具（合并自原 scripts/subprocessUtils.py 与
emulator_manager/subprocess_utils.py 双轨，行为以打磨版为准）。

自动文本模式：调用方未显式指定编码/文本模式时以 bytes 启动，
按 utf-8 -> gbk 容错解码为 str，避免中文系统下 ldconsole/tasklist 等
GBK 输出在 UTF-8 解释器下触发 UnicodeDecodeError。"""
import subprocess,sys

CREATE_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0

def decode_console_output(data):
    """公开别名：逐行/整体解码控制台输出(utf-8 -> gbk 容错)"""
    return _decode_console_output(data)

def _decode_console_output(data):
    """控制台工具(tasklist/ldconsole 等)在中文系统常输出 GBK，而解释器可能运行在
    UTF-8 模式；按 utf-8 -> gbk 顺序解码，最后容错替换，避免读取线程崩溃"""
    if isinstance(data, str) or data is None:
        return data
    for enc in ('utf-8', 'gbk'):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode('utf-8', errors='replace')

def _is_auto_text(kwargs) -> bool:
    """调用方未显式指定编码/文本模式时，由本模块接管编解码"""
    return ('text' not in kwargs and 'universal_newlines' not in kwargs
            and 'encoding' not in kwargs)

def prepare_subprocess_kwargs(**kwargs) -> dict:
    if 'stdin' not in kwargs and 'input' not in kwargs:
        kwargs['stdin'] = subprocess.DEVNULL

    if 'capture_output' in kwargs:
        # 如果使用了 capture_output，确保没有单独设置 stdout/stderr
        kwargs.pop('stdout', None)
        kwargs.pop('stderr', None)
    else:
        # 没有使用 capture_output 时，才设置默认的 stdout/stderr
        if 'stdout' not in kwargs:
            kwargs['stdout'] = subprocess.PIPE
        if 'stderr' not in kwargs:
            kwargs['stderr'] = subprocess.PIPE

    # 添加 CREATE_NO_WINDOW 标志，避免创建控制台窗口
    if sys.platform == 'win32':
        if 'creationflags' not in kwargs:
            kwargs['creationflags'] = CREATE_NO_WINDOW
        elif (kwargs['creationflags'] & CREATE_NO_WINDOW) == 0:
            kwargs['creationflags'] |= CREATE_NO_WINDOW

    return kwargs

class _ConsolePopen(subprocess.Popen):
    """自动文本模式下以 bytes 启动，communicate 时按 utf-8 -> gbk 容错解码为 str"""

    def communicate(self, input=None, timeout=None):
        out, err = super().communicate(input, timeout)
        return (_decode_console_output(out) if isinstance(out, bytes) else out,
                _decode_console_output(err) if isinstance(err, bytes) else err)

def safe_run(command, **kwargs):
    """
    安全地运行 subprocess.run，避免句柄无效错误。

    kwargs 未显式指定编码/文本模式时走自动文本模式：以 bytes 启动并按
    utf-8 -> gbk 容错解码为 str（详见模块 docstring）。
    """
    auto_text = _is_auto_text(kwargs)
    kwargs = prepare_subprocess_kwargs(**kwargs)
    if not auto_text:
        return subprocess.run(command, **kwargs)
    # 未显式指定编码时先取 bytes，再按控制台常见编码解码
    kwargs['text'] = False
    kwargs['universal_newlines'] = False
    result = subprocess.run(command, **kwargs)
    return subprocess.CompletedProcess(result.args, result.returncode,
                                       _decode_console_output(result.stdout),
                                       _decode_console_output(result.stderr))

def safe_popen(command, **kwargs):
    """
    安全地运行 subprocess.Popen，避免句柄无效错误。

    kwargs 未显式指定编码/文本模式时走自动文本模式：以 bytes 启动，
    communicate 时按 utf-8 -> gbk 容错解码为 str。
    """
    auto_text = _is_auto_text(kwargs)
    kwargs = prepare_subprocess_kwargs(**kwargs)
    if not auto_text:
        return subprocess.Popen(command, **kwargs)
    kwargs['text'] = False
    kwargs['universal_newlines'] = False
    return _ConsolePopen(command, **kwargs)

def safe_check_output(command, **kwargs):
    """
    安全地运行 subprocess.check_output，避免句柄无效错误。

    kwargs 未显式指定编码/文本模式时按 utf-8 -> gbk 容错解码后返回 str，
    显式指定时保持 subprocess 原行为（bytes/str 随参数而定）。
    """
    if 'stdin' not in kwargs and 'input' not in kwargs:
        kwargs['stdin'] = subprocess.DEVNULL

    if 'capture_output' in kwargs:
        kwargs.pop('stderr', None)
    else:
        if 'stderr' not in kwargs:
            kwargs['stderr'] = subprocess.PIPE

    # 添加 CREATE_NO_WINDOW 标志，避免创建控制台窗口
    if sys.platform == 'win32':
        if 'creationflags' not in kwargs:
            kwargs['creationflags'] = CREATE_NO_WINDOW
        elif (kwargs['creationflags'] & CREATE_NO_WINDOW) == 0:
            kwargs['creationflags'] |= CREATE_NO_WINDOW

    # 调用方显式指定编码/文本模式时保持原行为
    if not _is_auto_text(kwargs):
        return subprocess.check_output(command, **kwargs)

    # 未显式指定编码时先取 bytes，再按控制台常见编码解码，
    # 避免 ldconsole/tasklist 等中文输出触发 UnicodeDecodeError
    kwargs['text'] = False
    kwargs['universal_newlines'] = False
    out = subprocess.check_output(command, **kwargs)
    return _decode_console_output(out)
