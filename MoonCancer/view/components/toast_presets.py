# -*- coding: utf-8 -*-
"""Toast 预设样式映射：图标类型 → (浅色预设, 深色预设)。

原挂在 app.py（view 层经 `from app import preset_mapping` 反向依赖 app），
下沉为本组件模块，app 与各界面统一从这里取用。"""
from pyqttoast import ToastPreset

# {图标类型: (浅色 ToastPreset, 深色 ToastPreset)}，按 isDarkTheme() 索引取用
preset_mapping = {
    "success": (ToastPreset.SUCCESS, ToastPreset.SUCCESS_DARK),
    "warning": (ToastPreset.WARNING, ToastPreset.WARNING_DARK),
    "error": (ToastPreset.ERROR, ToastPreset.ERROR_DARK),
    "info": (ToastPreset.INFORMATION, ToastPreset.INFORMATION_DARK),
}
