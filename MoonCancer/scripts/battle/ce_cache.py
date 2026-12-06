# -*- coding: utf-8 -*-
"""CE 地址缓存：运行期按 pid 分桶的进程→CE 地址映射。

运行期缓存不持久化（进程退出即丢，下次附加重新扫描）。
线程安全：_lock 保护 _cache 字典的并发读写。"""
import threading

_cache: dict = {}          # {str(pid): {offset_key: [ce_address]}}
_lock = threading.Lock()


def get(pid: str) -> dict:
    """取指定 pid 的地址缓存（无记录返回空字典；返回拷贝——调用方改写不影响桶内数据）"""
    with _lock:
        bucket = _cache.get(pid, {})
        return {k: list(v) for k, v in bucket.items()}  # 值也是拷贝：嵌套 list 不与桶共享


def update(pid: str, data: dict) -> None:
    """合并写入指定 pid 的地址缓存"""
    with _lock:
        _cache[pid] = {**_cache.get(pid, {}), **data}


def remove(pid: str) -> None:
    """移除指定 pid 的缓存条目"""
    with _lock:
        _cache.pop(pid, None)


def get_all() -> dict:
    """返回全部缓存的浅拷贝（供遍历检查，避免遍历时并发修改）"""
    with _lock:
        return dict(_cache)


def remove_stale(stale: list) -> None:
    """批量移除失效 pid 桶（配合 purge_stale_address_buckets 使用）"""
    with _lock:
        for pid in stale:
            _cache.pop(pid, None)


def clear() -> None:
    """清空全部缓存"""
    with _lock:
        _cache.clear()
