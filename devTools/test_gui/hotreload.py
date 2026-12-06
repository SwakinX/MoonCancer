# coding: utf-8
"""模块热重载：不重启 UI 重新加载脚本代码，连接时重新初始化

按依赖顺序重载；common/config.py、view 层与本工具自身代码不参与重载，
以保证界面卡片与 cfg 的绑定持续有效。
"""
import importlib
import sys
import traceback

# 重载顺序：被依赖者在前
RELOAD_ORDER = [
    'common.image',                 # 模板库(assets 变更)
    'common.const',             # KEYMAP / 常量
    'common.proc',
    'scripts.emulator_manager.simulator_native',
    'scripts.emulator_manager.manager',
    'scripts.emulator_manager',
    'scripts.task.schedule',
    'scripts.battle.fuse',
    'scripts.detect.ocr',
    'scripts.detect._support',
    'scripts.detect.regions',
    'scripts.detect.detector',
    'scripts.device.base',
    'scripts.device.android',
    'scripts.device.ld_opengl',
    'scripts.device.nemu',
    'scripts.battle.cheat',
    'scripts.device.controller',
    'scripts.battle.runtime',
    'scripts.battle.core',
]


def reload_modules(log=print):
    """按顺序重载已加载的模块，返回 [(模块名, 结果)]"""
    results = []
    for name in RELOAD_ORDER:
        mod = sys.modules.get(name)
        if mod is None:
            results.append((name, '未加载，跳过'))
            continue
        try:
            importlib.reload(mod)
            results.append((name, 'OK'))
        except Exception:
            results.append((name, 'FAIL\n' + traceback.format_exc(limit=4)))
    return results


def clear_device_pools(log=print):
    """清空各类设备连接池(热重载前断开旧连接，重载后兜底)。
    新架构：优先用 fgoContext.reset_runtime_state(清 DeviceBase/NemuClient 池、
    XDetect._last、_ui_schedule/_ui_fuse)，失败再逐池手工清理"""
    try:
        from scripts.task.context import reset_runtime_state
        reset_runtime_state()
        return
    except Exception as e:
        log(f'reset_runtime_state 不可用({e!r})，退回手工清理')
    try:
        from scripts.device.base import DeviceBase
        for v in list(DeviceBase.connections.values()):
            try:
                v.reset()   # 新架构 reset 为实例方法(_cleanup)
            except Exception:
                pass
        DeviceBase.connections.clear()
    except Exception as e:
        log(f'清空 DeviceBase 连接池失败: {e!r}')
    try:
        from scripts.device.nemu import NemuClient
        NemuClient.connections.clear()
    except Exception as e:
        log(f'清空 NemuClient 连接池失败: {e!r}')
    try:
        from scripts.device.ld_opengl import LDOpenGLImpl
        LDOpenGLImpl.connections.clear()
    except Exception as e:
        log(f'清空 LDOpenGLImpl 连接池失败: {e!r}')
    try:
        from scripts.device.controller import Device
        Device.reset_all()
    except Exception as e:
        log(f'Device.reset_all 失败: {e!r}')
