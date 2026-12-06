# coding: utf-8
"""运行时钩子：common 层向 scripts 层的能力反转点（依赖倒置）。

common 层（config 的线程代理、logger 的上下文标签、删除/重命名配置时的
上下文清理）需要解析任务上下文，但 common 不得反向依赖 scripts 层——
由 scripts.task.context 模块载入时经 set_context_provider/set_context_lookup
注册实现，未注册（scripts 尚未加载）或解析失败时安全降级为 None。"""

_context_provider = None  # () -> TaskContext|None  当前线程绑定的上下文
_context_lookup = None    # (name) -> TaskContext|None  按配置名查找已注册上下文


def set_context_provider(provider):
    """注册当前线程任务上下文解析函数（scripts.task.context 载入时调用）"""
    global _context_provider
    _context_provider = provider


def set_context_lookup(lookup):
    """注册按配置名查找上下文的函数（scripts.task.context 载入时调用）"""
    global _context_lookup
    _context_lookup = lookup


def get_current_ctx():
    """当前线程所属任务上下文；未注册或解析失败返回 None"""
    if _context_provider is None:
        return None
    try:
        return _context_provider()
    except Exception:
        return None


def get_context_by_name(name):
    """按配置名查找已注册上下文；未注册或不存在返回 None"""
    if _context_lookup is None:
        return None
    try:
        return _context_lookup(name)
    except Exception:
        return None
