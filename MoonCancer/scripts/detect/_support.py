# coding: utf-8
"""detect 子包共享装饰器（coroutine/validate/retry_on_error）。

原置于 detector.py；区域知识方法（regions.py）与检测基类（detector.py）
分属两模块后下沉到此处共用。"""
from functools import wraps
from common.logger import get_logger

logger = get_logger('Detect')  # 与 detector/regions 同名通道：注册表返回同一 logger

def coroutine(func):
    """协程装饰器，用于自动启动生成器
    
    参数:
        func: 被装饰的生成器函数
    返回:
        primer: 包装后的函数，会自动调用next()启动生成器
    示例:
        @coroutine
        def my_coroutine():
            while True:
                value = yield
                print(value)
    """
    @wraps(func)
    def primer(*args,**kwargs):
        gen=func(*args,**kwargs)
        next(gen)
        return gen
    return primer

def validate(validator=lambda x:x):
    """验证装饰器，用于验证函数返回值
    
    参数:
        validator: 验证函数，接收函数返回值并返回bool
    返回:
        wrapper: 包装后的函数，会验证返回值
    示例:
        @validate(lambda x: x > 0)
        def positive_number():
            return 1
    """
    def wrapper(func):
        @wraps(func)
        def wrap(*args,**kwargs):
            assert validator(ans:=func(*args,**kwargs))
            return ans
        return wrap
    return wrapper


def retry_on_error(err=(TypeError, ValueError, IndexError, AssertionError), max_retries=3):
    """错误重试装饰器（原 XDetectBase 类方法，无类依赖移至此处）。

    当方法抛出指定错误时自动重试，超过 max_retries 次后抛出原异常；
    重试时经 type(self)() 重建全新检测实例（丢弃旧截图状态）。"""
    def wrapper(func):
        @wraps(func)
        def wrap(self, *args, _retries=0, **kwargs):
            try:
                return func(self, *args, **kwargs)
            except err:
                if _retries >= max_retries:
                    raise
                logger.debug(err)
            logger.warning(f'Retry {getattr(func,"__qualname__",func)}({",".join(repr(i)for i in args)}{","if kwargs else""}{",".join("%s=%r"%i for i in kwargs.items())})')
            return wrap(type(self)(), *args, _retries=_retries+1, **kwargs)
        return wrap
    return wrapper
