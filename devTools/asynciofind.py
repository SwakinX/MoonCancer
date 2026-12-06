import asyncio
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from functools import wraps

def setup_asyncio_debug():
    """设置 asyncio 调试环境：线程启动钩子 / 事件循环策略 / 线程池 / 调用监控装饰器"""

    def thread_start_hook(args):
        thread = args.thread
        if thread.name.startswith('asyncio_'):
            print("\n=== 新线程创建 ===")
            print(f"线程名: {thread.name}")
            print(f"线程ID: {thread.ident}")
            print("\n调用栈:")
            traceback.print_stack()
            print("================\n")

    threading._start_hook = thread_start_hook

    class DebugEventLoopPolicy(asyncio.DefaultEventLoopPolicy):
        def new_event_loop(self):
            print("\n=== 创建新事件循环 ===")
            print(f"当前线程: {threading.current_thread().name}")
            print("\n调用栈:")
            traceback.print_stack()
            print("================\n")
            return super().new_event_loop()

    asyncio.set_event_loop_policy(DebugEventLoopPolicy())

    class DebugThreadPoolExecutor:
        def __init__(self, max_workers=None):
            self._executor = ThreadPoolExecutor(max_workers=max_workers)

        def submit(self, fn, *args, **kwargs):
            current_thread = threading.current_thread()
            print("\n=== 线程池提交任务 ===")
            print(f"提交线程: {current_thread.name}")
            print("\n调用栈:")
            traceback.print_stack()
            print("================\n")
            return self._executor.submit(fn, *args, **kwargs)

    def monitor_async_calls(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            current_thread = threading.current_thread()
            print(f"调用 {func.__name__} - 当前线程: {current_thread.name}")
            return func(*args, **kwargs)
        return wrapper

    return monitor_async_calls

# 使用示例
def main():
    monitor_async_calls = setup_asyncio_debug()

    @monitor_async_calls
    async def async_function():
        await asyncio.sleep(1)

    asyncio.run(async_function())

if __name__ == "__main__":
    main()
