# coding: utf-8
"""API 统一错误模型（契约《api-contract.md》§1.4）。

ApiError(code, message, http_status=None, detail=None)：
- http_status 省略时按错误码查 HTTP_STATUS 映射（阶段 2 的 HTTP 层直接取
  .code / .http_status / .to_dict() 组装 `{"error": {...}}` 响应体）；
- 模块级常量（VALIDATION/NOT_FOUND/…）为错误码字符串，供
  `raise ApiError(NOT_FOUND, '...')` 风格调用；
- 子类（ValidationError 等）为带固定 code/status 的便捷形态，二者等价。

注意：NOT_IMPLEMENTED 与内建 NotImplementedError 同名，故只提供
码常量与 HTTP_STATUS 映射，不设子类。
"""

# ---- 错误码常量（契约 §1.4 表） ----
VALIDATION = 'VALIDATION'
UNAUTHORIZED = 'UNAUTHORIZED'
NOT_FOUND = 'NOT_FOUND'
TASK_RUNNING = 'TASK_RUNNING'
DEVICE_NOT_READY = 'DEVICE_NOT_READY'
EVENTS_TRUNCATED = 'EVENTS_TRUNCATED'
NOT_IMPLEMENTED = 'NOT_IMPLEMENTED'
INTERNAL = 'INTERNAL'

# 错误码 → HTTP 状态（阶段 2 HTTP 层直接映射）
HTTP_STATUS = {
    VALIDATION: 400,
    UNAUTHORIZED: 401,
    NOT_FOUND: 404,
    TASK_RUNNING: 409,
    DEVICE_NOT_READY: 409,
    EVENTS_TRUNCATED: 410,
    NOT_IMPLEMENTED: 501,
    INTERNAL: 500,
}


class ApiError(Exception):
    """开放层统一异常：code/message/http_status/detail 四元组。

    detail 附加上下文（如 detail={'holder': 'pet'}），序列化进错误体。"""

    def __init__(self, code: str, message: str, http_status=None, detail=None):
        super().__init__(message)
        self.code = code
        self.message = message
        # http_status 显式传入优先；否则按码查表，未知码兜底 400
        self.http_status = int(http_status) if http_status is not None else HTTP_STATUS.get(code, 400)
        self.detail = detail

    def to_dict(self) -> dict:
        """契约 §1.4 统一错误体 {"error": {code, message[, detail]}}"""
        err = {'code': self.code, 'message': self.message}
        if self.detail is not None:
            err['detail'] = self.detail
        return {'error': err}

    def __str__(self):
        return f'[{self.code}] {self.message}'


class ValidationError(ApiError):
    """400 参数缺失/格式错误"""
    def __init__(self, message: str, detail=None):
        super().__init__(VALIDATION, message, 400, detail)


class UnauthorizedError(ApiError):
    """401 token 缺失/无效"""
    def __init__(self, message: str, detail=None):
        super().__init__(UNAUTHORIZED, message, 401, detail)


class NotFoundError(ApiError):
    """404 方案/谓词/模板/截图不存在"""
    def __init__(self, message: str, detail=None):
        super().__init__(NOT_FOUND, message, 404, detail)


class TaskRunningError(ApiError):
    """409 task/start 幂等拒绝 / 状态门拒绝（任务运行中未暂停）"""
    def __init__(self, message: str, detail=None):
        super().__init__(TASK_RUNNING, message, 409, detail)


class DeviceNotReadyError(ApiError):
    """409 该配置无可用设备连接"""
    def __init__(self, message: str, detail=None):
        super().__init__(DEVICE_NOT_READY, message, 409, detail)


class EventsTruncatedError(ApiError):
    """410 事件游标超出环形缓冲（detail.oldest_seq 给出最旧可用序号）"""
    def __init__(self, message: str, detail=None):
        super().__init__(EVENTS_TRUNCATED, message, 410, detail)


class InternalError(ApiError):
    """500 内部异常（message 含摘要，详细进日志）"""
    def __init__(self, message: str, detail=None):
        super().__init__(INTERNAL, message, 500, detail)
