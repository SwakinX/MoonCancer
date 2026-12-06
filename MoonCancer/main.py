# coding:utf-8
import os
import sys
import argparse
# 将当前工作目录设置为程序所在的目录，确保无论从哪里执行，其工作目录都正确设置为程序本身的位置，避免路径错误。
os.chdir(os.path.dirname(sys.executable) if getattr(sys, 'frozen', False)else os.path.dirname(os.path.abspath(__file__)))

from common.logger import logger
def handle_exception(exc_type, exc_value, exc_traceback):
    if issubclass(exc_type, KeyboardInterrupt):
        sys.exit(0)
    logger.error("未处理的异常: ", exc_info=(exc_type, exc_value, exc_traceback))

sys.excepthook = handle_exception
import ctypes
ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('MoonCancer')

from PySide6.QtCore import Qt, QTranslator
from PySide6.QtWidgets import QApplication
from qfluentwidgets import FluentTranslator

from common.const import TASK_TYPES

def parse_args():
    parser = argparse.ArgumentParser(description='MoonCancer - FGO自动化工具')
    parser.add_argument('--task', type=str, choices=tuple(TASK_TYPES.keys()),
                        help='启动时自动执行的任务: ' + ', '.join(f'{k}({v})' for k, v in TASK_TYPES.items()))
    parser.add_argument('--config', type=str,
                        help='指定要使用的配置名称')
    parser.add_argument('--minimized', action='store_true',
                        help='启动时最小化到托盘，不显示主窗口')
    parser.add_argument('--auto-run', action='store_true',
                        help='标识这是开机自启启动（内部使用）')
    parser.add_argument('--port', type=int, default=None,
                        help='API 端口覆盖（默认取 cfgGUI.apiPort=18765，契约 §1.1/§7）')
    return parser.parse_args()

def resolve_and_set_startup_config(args) -> bool:
    """解析并设置启动配置。

    优先级：
    1. 命令行指定的 --config
    2. 开机自启时设置的 autoStartCfg（非空时）
    3. 保持当前配置不变

    只需要修改 cfgGUI.currentCfg 的值，实际加载会在后面自动进行。
    返回是否修改了配置。
    """
    from common.config import get_config_list
    from common.config import cfgGUI
    
    target_config = None
    
    # 1. 命令行指定配置
    if args.config:
        target_config = args.config
    # 2. 开机自启且设置了自启配置
    elif args.auto_run and cfgGUI.autoStart.value:
        auto_cfg = cfgGUI.autoStartCfg.value
        if auto_cfg:
            target_config = auto_cfg
    
    # 不需要切换配置
    if target_config is None or target_config == cfgGUI.currentCfg.value:
        return False
    
    config_names = get_config_list()
    if target_config not in config_names:
        logger.warning(f'配置 "{target_config}" 不存在，可用配置: {config_names}')
        return False
    
    cfgGUI.set(cfgGUI.currentCfg, target_config)
    logger.info(f'已设置启动配置: {target_config}')
    return True

def relay_task_to_running_instance(args) -> bool:
    """启动接力（契约 §7）：检测到已有实例时，把 CLI 任务参数经 /v1/task/start
    转交给现有实例后本实例退出（启动命令幂等——插件无需关心程序跑没跑）。

    仅当 config/api.json 可读（API 启用过才会生成）且带 --task 时尝试；
    接口未开 / 请求失败返回 False，走原有"唤出主窗口"路径（不会静默丢启动）。
    409 TASK_RUNNING 视为接力完成（现有实例已在跑同配置任务，幂等拒绝）。"""
    task = getattr(args, 'task', None)
    if not task:
        return False
    try:
        from api.auth import read_api_config
        cfg = read_api_config()
        if not cfg or not cfg.get('port'):
            return False
        from urllib import request as _rq
        import json as _json
        body = {'task': task}
        if getattr(args, 'config', None):
            body['cfg'] = args.config
        req = _rq.Request(
            f'http://127.0.0.1:{cfg["port"]}/v1/task/start',
            data=_json.dumps(body, ensure_ascii=False).encode('utf-8'),
            headers={'Authorization': f'Bearer {cfg.get("token")}',
                     'Content-Type': 'application/json'},
            method='POST')
        try:
            with _rq.urlopen(req, timeout=5) as resp:
                ok = 200 <= resp.status < 300
        except _rq.HTTPError as e:
            ok = e.code == 409      # 运行中=幂等拒绝，接力本身完成
        if ok:
            logger.info(f'已将启动任务参数接力给现有实例: {body}')
        return ok
    except Exception as e:
        logger.info(f'启动接力不可用（回退唤窗路径）: {e!r}')
        return False

if __name__ == '__main__':

    args = parse_args()
    logger.info("""
=========================================================================
                    """)

    # 单实例检查（仅打包版启用；源码运行允许多开，互不影响）。
    # 打包检测方式与 common/auto_start.set_auto_start 保持一致（Nuitka 编译标记 / sys.frozen / .exe 后缀）。
    # 互斥量与事件按 exe 路径哈希区分：单实例只对同一路径的副本生效，
    # 其他路径的副本（app-<版本> 多版本共存等）互不影响。
    # 实现见 common/single_instance.py：命名互斥量 + 自动复位命名事件，纯内核对象。
    single_instance_armed = False
    try:
        __nuitka_binary_dir
        _is_compiled = True
    except NameError:
        _is_compiled = False
    # Windows 路径不区分大小写，normcase 后再比对后缀
    if _is_compiled or getattr(sys, 'frozen', False) or os.path.normcase(sys.argv[0]).endswith('.exe'):
        from common.single_instance import notify_existing_instance, claim_single_instance
        if notify_existing_instance():
            logger.info('MoonCancer 已在运行，已通知其显示窗口，本实例退出')
            # 启动接力（契约 §7）：API 已启用（config/api.json 存在）且带 --task 时，
            # 把任务参数 POST /v1/task/start 给现有实例；失败回退唤窗路径，均退出码 0
            relay_task_to_running_instance(args)
            sys.exit(0)
        single_instance_armed = claim_single_instance()
        if not single_instance_armed:
            logger.warning('单实例互斥量占用失败，本次启动不支持单实例唤起')

    # 解析并设置启动配置（在界面加载前）
    resolve_and_set_startup_config(args)
    from common.config import cfgGUI
    if args.port:
        # --port 覆盖 API 端口：默认 18765；api.json 随 start_server 同步
        from common.config import gui_set
        gui_set(cfgGUI.apiPort, int(args.port), save=False)
        logger.info(f'API 端口覆盖（--port）: {args.port}')
    from common.auto_start import set_auto_start
    import resource  # noqa: F401  注册 :/i18n、:/qss、:/imagesUI 资源——必须先于 MCTranslator.load(:/i18n) 与样式加载
    auto_start_task = cfgGUI.autoStartTask.value if cfgGUI.autoStart.value else None
    set_auto_start(cfgGUI.autoStart.value, auto_start_task)
    # 确定启动任务：只有开机自启启动时才执行配置中的任务
    auto_task = args.task
    if not auto_task and args.auto_run and cfgGUI.autoStart.value:
        auto_task = cfgGUI.autoStartTask.value
        if auto_task == 'none':
            auto_task = None

    # enable dpi scale
    if cfgGUI.get(cfgGUI.dpiScale) == "Auto":
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
        # QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    else:
        os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"
        os.environ["QT_SCALE_FACTOR"] = str(cfgGUI.get(cfgGUI.dpiScale))
    # internationalization
    locale = cfgGUI.get(cfgGUI.language).value
    from common.auto_start import _get_windows_ui_locale
    from common.config import Language
    if locale is Language.AUTO:
        # AUTO 模式，动态获取当前系统语言
        locale = _get_windows_ui_locale()
    translator = FluentTranslator(locale)
    MCTranslator = QTranslator()
    MCTranslator.load(locale, "i18n", ".", ":/i18n")
    
    app = QApplication(sys.argv)
    # app.setAttribute(Qt.AA_DontCreateNativeWidgetSiblings)
    app.setApplicationName('MoonCancer')
    app.setOrganizationDomain('Swakin')
    app.installTranslator(MCTranslator)
    # 退出只走 graceful_quit（后台停完全部任务上下文后显式 quit）：主窗口 X 关闭
    # 不能因"最后一个窗口销毁"触发事件循环即刻退出，把清理线程硬杀在半路
    app.setQuitOnLastWindowClosed(False)

    # 首次安装/资源缺失：先同步 assets，再导入 app（import 期会读 detect.json）
    from common.assets_sync import assets_ready, sync_assets
    if not assets_ready():
        logger.info('资源未就绪，开始同步 assets...')
        try:
            if sync_assets() < 0:
                logger.warning('assets 同步失败，继续启动并等待重试')
        except Exception as e:
            logger.warning(f'assets 同步异常，继续启动并等待重试: {e}')

    from app import TrayApp

    tray_app = TrayApp(app, task=auto_task, minimized=args.minimized)
    # 打包版：启动显示请求监听线程。通知事件在启动早期已创建（自动复位），
    # 监听就绪前收到的通知也会保留信号，不会丢失
    if single_instance_armed:
        from common.single_instance import start_show_listener
        start_show_listener(tray_app.show_requested.emit)
    tray_app.run()
