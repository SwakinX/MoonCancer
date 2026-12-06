from PySide6.QtCore import Signal, QObject

class NotificationEmitter(QObject):
    tray_notify = Signal(str, str, str, int)  # 参数: (标题, 消息, 类型，持续时间)
    quit_requested = Signal()                    # 主窗口关闭退出 → app 共用退出序列 graceful_quit
    cheat_end = Signal(object)
    alter_end = Signal(object)
    fresh_settings = Signal()
    micaEnableChanged = Signal(bool)
    logText = Signal(str, str)                   # 对话记录（角色名, 台词）
    roleUpdated = Signal(object)                 # 配音表回写后的完整 (角色 → 音色)
    ttsPage = Signal(str)                        # eisyou 本节进度（当前页/总页数 页）
    logSignal = Signal(str)
    logSignalFor = Signal(str, str)              # (配置名, 消息) 按配置分流的日志，供日志面板配置页
    minimize_to_tray = Signal()                  # 标题栏"最小化到托盘"按钮请求
    show_countdown = Signal(str, int, str)  # (标题, 倒计时秒数, 操作类型: 'shutdown'/'sleep')
    # ===== 多开：带配置标识的信号 =====
    set_content_for = Signal(str, str, object)   # (配置名, 内容, callback)
    set_status_for = Signal(str, str)            # (配置名, 状态)
    task_error_for = Signal(str, str)            # (配置名, 简述) 任务异常失败（非主动终止）
    tray_notify_for = Signal(str, str, str, str, int)  # (配置名, 标题, 消息, 类型, 持续时间)
    ui_request = Signal(object)                  # 工作线程请求主线程执行回调

signal = NotificationEmitter()
