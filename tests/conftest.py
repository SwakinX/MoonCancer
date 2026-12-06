# coding:utf-8
"""tests 公共夹具：测试进程的全局副作用隔离（唯一的收集期补丁）。

qfluentwidgets 全局 qconfig 的 file 是 CWD 相对默认路径（config/config.json），
setTheme/setThemeColor 等主题调用会经 qconfig.save() 落笔——测试进程里延迟
投递的主题信号（设置卡片信号跨线程/队列）会在任意测试的工作目录窗口排泄
默认值转储杂物（config/ 与 MoonCancer/config 双杂物随 CWD 漂移，
且为竞态性偶发）。测试进程一律禁用全局 qconfig 落盘；cfgGUI 的 gui.json
持久化不受影响（GUIConfig 实例自身的 save 与全局单例无关）。

日志根目录同理：common.logger 的 log_dir 缺省是相对工作目录的 ../logs，而
pytest 从仓库根启动 → 落到仓库外的 ../logs。
经 MC_LOG_DIR 把它指到临时目录——必须在任何被测模块导入之前
设置（conftest 先于测试模块加载；log_dir 在 common.logger 导入时解析）。
"""
import os
import tempfile

os.environ.setdefault('MC_LOG_DIR', tempfile.mkdtemp(prefix='mc_pytest_logs_'))

from qfluentwidgets.common.config import qconfig  # noqa: E402

qconfig.save = lambda *args, **kwargs: None

# resource.py 是生成物（不入库）：首次 clone 直接 pytest 时先生成，避免 import resource 失败
from pathlib import Path  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402

_ROOT = Path(__file__).resolve().parent.parent
_RESOURCE_PY = _ROOT / 'MoonCancer' / 'resource' / 'resource.py'
if not _RESOURCE_PY.exists():
    _env = os.environ.copy()
    _env['PATH'] = str(Path(sys.executable).parent) + os.pathsep + _env.get('PATH', '')
    subprocess.run(
        [sys.executable, str(_ROOT / 'devTools' / 'update_i18n.py'), '--release'],
        cwd=_ROOT, env=_env, check=True,
    )
    subprocess.run(
        [sys.executable, str(_ROOT / 'devTools' / 'generate_resource.py')],
        cwd=_ROOT, env=_env, check=True,
    )
