# coding:utf-8
"""console_handler 流解析回归：nemu.CaptureStd 式重定向（close 旧对象 + fdopen
重建 stdout/stderr）不再把导入期捕获的流打死后每条日志刷一屏 logging error
（API 启动任务连设备后控制台终端日志不得损坏）。"""
import io
import logging
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'MoonCancer'))

from common.logger import _ConsoleStreamHandler  # noqa: E402


class TestConsoleStreamHandler(unittest.TestCase):
    """_ConsoleStreamHandler：emit 期解析当前 sys.stderr；流关闭静默丢弃"""

    def _make(self):
        handler = _ConsoleStreamHandler()
        handler.setFormatter(logging.Formatter('%(message)s'))
        handler.setLevel(logging.DEBUG)
        return handler

    def _record(self, msg):
        return logging.LogRecord('MC', logging.INFO, __file__, 1, msg, (), None)

    def test_emits_to_current_stderr(self):
        # emit 期解析 sys.stderr：重定向后的新对象（CaptureStd fdopen 产物）也能收到
        handler = self._make()
        buf = io.StringIO()
        old = sys.stderr
        sys.stderr = buf
        try:
            handler.handle(self._record('redirected hello'))
        finally:
            sys.stderr = old
        self.assertIn('redirected hello', buf.getvalue())

    def test_closed_stream_swallowed(self):
        # 当前流已关闭（重定向窗口/解释器收尾竞态）：静默丢弃，不抛 ValueError、
        # 不打 "--- Logging error ---"（每写入时取当前流，close 后静默丢弃）
        handler = self._make()
        dead = io.StringIO()
        dead.close()
        old = sys.stderr
        sys.stderr = dead
        try:
            handler.handle(self._record('into the void'))   # 不抛即通过
        finally:
            sys.stderr = old

    def test_old_stale_stream_not_pinned(self):
        # 换回正常流后恢复输出：handler 不钉死任何导入期捕获的旧实例
        handler = self._make()
        buf = io.StringIO()
        old = sys.stderr
        sys.stderr = buf
        try:
            handler.handle(self._record('live again'))
        finally:
            sys.stderr = old
        self.assertIn('live again', buf.getvalue())


if __name__ == '__main__':
    unittest.main()
