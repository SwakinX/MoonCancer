# coding: utf-8
"""模拟器管理。

- SimulatorManager: 通用基类（全类型模拟器扫描、adb 地址计算、FGO 包名探测）
- MuMuManager:     MuMu 特有管理（实例扫描、运行状态、后台保活、应用管理）
- LDManager:       雷电特有管理（实例扫描、adb 地址计算）
"""
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple, Union

import psutil

from .bluestacks_module import get_bluestacks_nxt_adb_port, get_bluestacks_nxt_adb_port_id, return_bluestacks_type
from .simulator_native import process_native_api
from common.proc import safe_check_output, safe_popen, safe_run
from common.logger import get_logger

logger = get_logger('SimulatorManager')


class LDManagerError(Exception):
    """模拟器管理命令执行失败"""


SIMULATOR_LISTS: Dict[str, List[str]] = {
    'bluestacks_nxt': ['hd-player.exe'],
    'yeshen': ['nox.exe'],
    'mumu': ['mumuplayer.exe', 'mumunxdevice.exe'],
    'leidian': ['dnplayer.exe'],
    'xiaoyao_nat': ['memu.exe'],
}


def _mumu_manager_path(simulator_type: str = 'mumu') -> Optional[str]:
    """从注册表解析 MuMuManager.exe 路径"""
    if os.name != 'nt':
        return None
    import winreg
    # MuMuPlayerGlobal-* 为 mumu5.0 国际版的注册表键名
    candidates = ["MuMuPlayer-12.0", "MuMuPlayer"] if simulator_type == "mumu" \
        else ["MuMuPlayerGlobal-12.0", "MuMuPlayerGlobal"]
    try:
        for name in candidates:
            try:
                key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                     rf"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{name}")
            except FileNotFoundError:
                continue
            install_path = os.path.dirname(winreg.QueryValueEx(key, "DisplayIcon")[0]).strip('"')
            winreg.CloseKey(key)
            return os.path.join(install_path, "MuMuManager.exe")
    except Exception:
        return None
    return None


def _ld_manager_path(version: str = "9") -> str:
    """从注册表解析 ldconsole.exe 路径"""
    import winreg
    key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\leidian\LDPlayer{version}")
    install_dir, _ = winreg.QueryValueEx(key, "InstallDir")
    winreg.CloseKey(key)
    return os.path.join(install_dir, 'ldconsole.exe')


def get_simulator_port(simulator_type: str, multi_instance: Union[str, int, None]):
    """按模拟器类型计算 adb 地址"""
    if simulator_type == "bluestacks_nxt":
        if multi_instance is None or multi_instance == "":
            multi_instance = "BlueStacks App Player"
        bluestacks_adb_port_return = get_bluestacks_nxt_adb_port(multi_instance, "")
        if bluestacks_adb_port_return:
            return f"127.0.0.1:{bluestacks_adb_port_return}"
        else:
            raise FileNotFoundError('simulators not founded')

    elif simulator_type == "bluestacks_nxt_cn":
        if multi_instance is None or multi_instance == "":
            multi_instance = "BlueStacks"
        bluestacks_adb_port_return = get_bluestacks_nxt_adb_port(multi_instance, "cn")
        if bluestacks_adb_port_return:
            return f"127.0.0.1:{bluestacks_adb_port_return}"
        else:
            raise FileNotFoundError('simulators not founded')

    elif simulator_type in ("mumu", "mumu_global"):
        def get_mumu_adb_info(multi_instance):
            exe_path = _mumu_manager_path(simulator_type)
            if exe_path:
                cmd = f'{exe_path} adb -v {multi_instance}'
                proc = safe_run(cmd)
                adb_info = json.loads(proc.stdout)
                try:
                    return f"{adb_info['adb_host']}:{adb_info['adb_port']}"
                except (KeyError, TypeError):
                    return f"127.0.0.1:{int(multi_instance) * 32 + 16384}"
        if multi_instance is None:
            multi_instance = 0
        if int(multi_instance) <= 1536:
            return get_mumu_adb_info(multi_instance)
        else:
            raise ValueError('INVALID_INPUT')

    elif simulator_type == "yeshen":
        if multi_instance is not None and multi_instance != 1:
            ys_port = 62023 + int(multi_instance)
        else:
            ys_port = 62001
        if 0 <= ys_port <= 65535:
            return f"127.0.0.1:{ys_port}"
        else:
            raise ValueError('INVALID_INPUT')

    elif simulator_type == "xiaoyao_nat":
        if multi_instance is not None:
            if 0 <= int(multi_instance) <= 4404:
                return f"127.0.0.1:{int(multi_instance) * 10 + 21503}"
            else:
                raise ValueError('INVALID_INPUT')
        return "127.0.0.1:21503"

    elif simulator_type in ("leidian", "leidian14"):
        # 雷电 9/14 通道一致（真机验证 2026-11-29：同为 dnplayer.exe index=N，
        # 端口公式 5555+2N；两安装不可同跑同号实例——雷电 14 依赖端口空闲时注册）
        if multi_instance is None or multi_instance == 0:
            return "127.0.0.1:5555"
        return f"127.0.0.1:{int(multi_instance) * 2 + 5555}"

    elif simulator_type == "wsa":
        if multi_instance is not None and multi_instance != "":
            return f"{multi_instance}:58526"
        return "127.0.0.1:58526"
    raise ValueError('not supported operation or missing parameter')


def _get_running_processes() -> List[Dict[str, Union[int, str]]]:
    process_list: List[Dict[str, Union[int, str]]] = []
    for process in psutil.process_iter(['pid', 'name']):
        process_list.append(process.info)
    return process_list


def _check_simulator(process_name: str, simulator_lists: Dict[str, List[str]]) -> Optional[str]:
    for simulator, names in simulator_lists.items():
        if process_name.lower() in names:
            return simulator
    return None


def _auto_scan_simulators(pid_detect: bool = False) -> Tuple[List[int], List[str]]:
    pid_list: List[int] = []
    simulator_list: List[str] = []
    running_processes = _get_running_processes()

    for process in running_processes:
        process_name = process['name'].lower()
        simulator = _check_simulator(process_name, SIMULATOR_LISTS)
        if simulator:
            pid_list.append(process['pid'])
            simulator_list.append(simulator)

    if pid_detect:
        for pid in pid_list:
            simulator_index = pid_list.index(pid)
            simulator = simulator_list[simulator_index]
            if simulator == 'bluestacks_nxt':
                bluestacks_type = return_bluestacks_type(pid)
                if bluestacks_type:
                    simulator_list[simulator_index] = bluestacks_type
    if pid_detect:
        return pid_list, simulator_list
    else:
        return simulator_list


def _auto_search_adb_address() -> Dict[str, List]:
    regex_patterns: Dict[str, List[str]] = {
        'bluestacks_nxt': [
            r'.*HD-Player\.exe.*?--instance\s+(\w+).*',
            r'.*HD-Player\.exe.*'
        ],
        'mumu': [
            r'.*MuMuPlayer\.exe.*?-v\s+(\w+).*',
            r'.*MuMuPlayer\.exe.*',
            r'.*MuMuNxDevice\.exe.*?-v\s+(\w+).*',
            r'.*MuMuNxDevice\.exe.*'
        ],
        'leidian': [
            r'.*dnplayer\.exe.*?index=(\w+).*',
            r'.*dnplayer\.exe.*'
        ],
        'xiaoyao_nat': [
            r'.*MEmu\.exe.*?MEmu_(\w+).*',
            r'.*MEmu\.exe.*'
        ],
        'yeshen': [
            r'.*Nox\.exe.*?-clone:Nox_(\w+).*',
            r'.*Nox\.exe.*'
        ]
    }

    pid_list, simulator_list = _auto_scan_simulators(pid_detect=True)

    cmdline_dict: Dict[str, List] = {simulator: [] for simulator in simulator_list}

    for pid, simulator in zip(pid_list, simulator_list):
        cmdline = process_native_api("get_command_line_pid", str(pid))
        if simulator == 'leidian' and '|' in cmdline: cmdline = cmdline.split('|')[0]
        cmdline_dict[simulator].append(cmdline)

    for simulator, matched_cmdlines in cmdline_dict.items():
        i = 0
        for cmdline in matched_cmdlines:
            multi_instance: Optional[str] = None
            for validation_pattern in regex_patterns[simulator.lower()]:
                match = re.match(validation_pattern, cmdline)
                if match:
                    multi_instance = match.group(1) if len(match.groups()) > 0 else '0'
                    break
            if simulator == 'bluestacks_nxt':
                adb_address = f"127.0.0.1:{get_bluestacks_nxt_adb_port_id(multi_instance)}"
            elif simulator == 'bluestacks_nxt_cn':
                adb_address = f"127.0.0.1:{get_bluestacks_nxt_adb_port_id(multi_instance, 'cn')}"
            else:
                adb_address = get_simulator_port(simulator, multi_instance)
            cmdline_dict[simulator][i] = (adb_address, cmdline, multi_instance)
            i += 1
    return cmdline_dict


class SimulatorManager:
    """模拟器管理基类：全类型实例扫描、adb 地址计算、FGO 包名探测"""

    def __init__(self):
        self.manager_path = ''  # MuMu/LD 管理器路径，由各扫描方法解析后缓存
        self.cmdline_dict = {}  # find_adb_addresses 的扫描结果 {simulator: [(adb, cmdline, instance), ...]}

    def find_adb_addresses(self) -> List[str]:
        """扫描所有运行中的模拟器，返回 adb 地址列表"""
        self.cmdline_dict = _auto_search_adb_address()
        if not self.cmdline_dict:
            return []
        return [addr for cmdlines in self.cmdline_dict.values() for addr, _, _ in cmdlines]

    def get_simulator_port(self, simulator_type: str, multi_instance: Union[str, int, None]):
        return get_simulator_port(simulator_type, multi_instance)

    def find_packages(self, simulator_type: str, instance_id, device: str) -> List[str]:
        """探测模拟器内已安装的 FGO 包名"""
        fate_packages = []
        try:
            match simulator_type:
                case 'mumu':
                    self.manager_path = _mumu_manager_path('mumu') or _mumu_manager_path('mumu_global')
                    proc = safe_check_output([self.manager_path, "control", "-v", str(instance_id), "app", "info", "-i"], encoding='utf8')
                    matches = re.findall(r'"(com\.[^"]*(?:fate|fgo)[^"]*)"', proc)
                case 'leidian':
                    self.manager_path = _ld_manager_path(version="9")
                    proc = safe_check_output([self.manager_path, "adb", "--index", str(instance_id), "--command", "shell pm list packages"])
                    matches = re.findall(r'package:(.*(?:fate|fgo).*)', proc)
                case 'leidian14':
                    self.manager_path = _ld_manager_path(version="14")
                    proc = safe_check_output([self.manager_path, "adb", "--index", str(instance_id), "--command", "shell pm list packages"])
                    matches = re.findall(r'package:(.*(?:fate|fgo).*)', proc)
                case _:
                    from scripts.device.fastcap.adb import ADB
                    pass  # fastcap ADB 构造即完成 connect（含 adb server 拉起）
                    output = ADB(device).shell("pm list packages")
                    matches = re.findall(r'package:(.*(?:fate|fgo)[^\r]*)', output)
            fate_packages.extend(matches)
        except Exception as e:
            logger.debug(e)
        return fate_packages


class MuMuManager(SimulatorManager):
    """MuMu 模拟器管理：实例扫描、运行状态、后台保活与应用管理"""

    def __init__(self):
        super().__init__()
        self._mumu_devices: Dict[str, dict] = {}

    def get_manager_path(self):
        """解析 MuMuManager.exe 路径（优先国服 12.0，失败回退国际版），缓存到 manager_path"""
        self.manager_path = _mumu_manager_path('mumu')
        if not self.manager_path:
            self.manager_path = _mumu_manager_path('mumu_global')
        return self.manager_path

    def find_instances(self):
        """扫描 MuMu 实例，返回实例名元组"""
        self.get_manager_path()
        proc = safe_check_output([self.manager_path, "info", "-v", "all"], encoding="utf-8")
        self.cmdline_dict = json.loads(proc)
        self._mumu_devices = {}
        players = {}
        if self.cmdline_dict:
            try:
                for key, val in self.cmdline_dict.items():
                    players[key] = val["name"]
                    self._mumu_devices[val["name"]] = {
                        "instance_id": key,
                        "android_version": val.get("android_version", "12.0")
                    }
            except Exception:
                players[0] = self.cmdline_dict["name"]
                self._mumu_devices[self.cmdline_dict["name"]] = {
                    "instance_id": "0",
                    "android_version": self.cmdline_dict.get("android_version", "12.0")
                }
            return tuple(players.values())
        else:
            return []

    def get_device_info(self, device_name: str) -> dict:
        return self._mumu_devices.get(device_name, {})

    def get_vm_process_name(self, android_version: str) -> str:
        try:
            version = float(android_version)
            if version >= 15:
                return "MuMuNxDevice.exe"
            else:
                return "MuMuVMMHeadless.exe"
        except (TypeError, ValueError):
            return "MuMuVMMHeadless.exe"

    def get_adb_port(self, instance_id: int):
        return self.get_simulator_port('mumu', instance_id)

    def is_running(self, instance_id: int):
        try:
            self.get_manager_path()
            proc = safe_check_output([self.manager_path, "info", "-v", str(instance_id)], encoding="utf-8")
            info = json.loads(proc)
            if info["is_process_started"]:
                return info["is_android_started"]
            return False
        except Exception as e:
            logger.debug(f"检查MuMu运行状态失败: {str(e)}")
            return None

    def is_keep_alive_enabled(self, instance_id: int) -> bool:
        self.get_manager_path()
        proc = safe_check_output([self.manager_path, "setting", "-v", str(instance_id), '-aw'], encoding="utf-8")
        info = json.loads(proc)
        return str(info.get("app_keptlive")).lower() == "true"

    def set_keep_alive(self, instance_id: int, keep_alive: bool):
        self.get_manager_path()
        proc = safe_run([self.manager_path, "setting", "-v", str(instance_id), "-k", "app_keptlive", "-val", str(keep_alive)])
        if proc.returncode != 0:
            return logger.warning(f"设置MuMu后台保活状态失败: {proc.stdout}")
        return True

    def get_app_state(self, instance_id: int, packages: str):
        """
        返回：
            'not_installed'
            'stopped'
            'running'
            None 模拟器未运行
            """
        self.get_manager_path()
        proc = safe_run([self.manager_path, "control", "-v", str(instance_id), "app", "info", "-pkg", packages], encoding="utf-8")
        if proc.returncode != 0:
            return logger.warning(f"检查App失败: {proc.stdout}")
        info = json.loads(proc.stdout)
        return info.get("state")

    def launch_app(self, instance_id: int, packages: str):
        if not packages or not re.fullmatch(r'[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*', packages):
            return False
        self.get_manager_path()
        res = self.get_app_state(instance_id, packages)
        if res and 'not_installed' in res:
            return False
        proc = safe_run([self.manager_path, "control", "-v", str(instance_id), "app", "launch", "-pkg", packages])
        if proc.returncode != 0:
            return logger.warning(f"运行App失败: {proc.stdout}")
        # MuMu 的 app launch 对个别包（如国服 FGO，launcher activity 为
        # .EmptyClass）返回 errcode 0 却没真正拉起：短暂轮询后仍非 running
        # 时改用 adb 兜底，否则上层只会看到"启动成功但游戏未运行"
        return self._wait_app_running(instance_id, packages) or self._launch_app_by_adb(instance_id, packages)

    def _wait_app_running(self, instance_id, packages):
        for _ in range(4):
            time.sleep(0.5)
            if self.get_app_state(instance_id, packages) == 'running':
                return True
        return False

    def _launch_app_by_adb(self, instance_id: int, packages: str) -> bool:
        """adb monkey 兜底启动。

        不用 MuMuManager 的 adb 子命令：它会把 -c 当作自身参数吞掉（实测
        `adb -v 0 shell monkey -p <pkg> -c ...` 报 unknown command）；改用
        fastcap ADB 直连实例端口。ADB 构造即 connect"""
        try:
            from scripts.device.fastcap.adb import ADB
            address = self.get_adb_port(instance_id)
            if not address:
                return False
            ADB(address).shell(
                f'monkey -p {packages} -c android.intent.category.LAUNCHER 1')
            return self._wait_app_running(instance_id, packages)
        except Exception as e:
            logger.warning(f"adb 启动App失败: {e}")
            return False


@dataclass
class LDPlayerInfo:
    """ldconsole list2 输出的单行实例信息"""
    # Emulator instance index, starting from 0
    index: int
    # Instance name
    name: str
    # Handle of top window
    topWnd: int
    # Handle of bind window
    bndWnd: int
    # If instance is running, 1 for True, 0 for False
    sysboot: int
    # PID of the instance process, or -1 if instance is not running
    playerpid: int
    # PID of the vbox process, or -1 if instance is not running
    vboxpid: int
    # Resolution
    width: int
    height: int
    dpi: int

    def __post_init__(self):
        self.index = int(self.index)
        self.name = str(self.name)
        self.topWnd = int(self.topWnd)
        self.bndWnd = int(self.bndWnd)
        self.sysboot = int(self.sysboot)
        self.playerpid = int(self.playerpid)
        self.vboxpid = int(self.vboxpid)
        self.width = int(self.width)
        self.height = int(self.height)
        self.dpi = int(self.dpi)


class LDManager(SimulatorManager):
    """雷电模拟器管理：实例扫描、adb 地址计算与 ldconsole/ld 设备管理

    无参构造用于设置页的注册表扫描；设备管理由 LDControl 实例化一次后注入 LDOpenGLImpl，全链路共享同一实例。
    """

    _orientation_description = {
        0: 'Normal',
        1: 'HOME key on the right',
        2: 'HOME key on the top',
        3: 'HOME key on the left',
    }

    def __init__(self, ld_folder: str = None, instance_id: int = None):
        super().__init__()
        self.cmdline_list: List[List[str]] = []
        self.orientation = 0
        self.ld_folder = ld_folder
        self.instance_id = instance_id
        if ld_folder:
            self.ld_console = os.path.abspath(os.path.join(ld_folder, './ldconsole.exe'))
            self.ld = os.path.abspath(os.path.join(ld_folder, './ld.exe'))
        else:
            self.ld_console = None
            self.ld = None

    def find_instances(self, version: str = "9"):
        """扫描雷电实例（version 对应 LDPlayer 注册表版本号 9/14），返回实例名元组"""
        self.manager_path = _ld_manager_path(version)
        proc = safe_check_output([self.manager_path, "list2"])
        self.cmdline_list = [i.split(",") for i in proc.split("\n") if i]
        players = {}
        if self.cmdline_list:
            for val in self.cmdline_list:
                players[val[0]] = val[1]
            return tuple(players.values())
        else:
            return []

    def get_adb_port(self, instance_id: int):
        return self.get_simulator_port('leidian', instance_id)

    def subprocess_run(self, exe, cmd, timeout=10):
        """执行 ldconsole/ld 命令（ld 前缀命令自动附加 -s 实例号），返回 stdout"""
        if exe == self.ld:
            cmd = [exe, '-s', str(self.instance_id)] + cmd
        else: cmd = [exe] + cmd
        logger.debug(f'Execute: {cmd}')

        try:
            process = safe_popen(cmd, shell=False)
        except FileNotFoundError as e:
            logger.warning(f'warning when calling {cmd}, {str(e)}')
            raise LDManagerError('ld_folder does not have ldconsole.exe')
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate()
            logger.warning(f'TimeoutExpired when calling {cmd}, stdout={stdout}, stderr={stderr}')
        return stdout

    def list2(self):
        """
        > ldconsole.exe list2
        0,雷电模拟器,28053900,42935798,1,59776,36816,1280,720,240
        1,雷电模拟器-1,0,0,0,-1,-1,1280,720,240

        Returns:
            list[LDPlayerInfo]:
        """
        out = []
        data = self.subprocess_run(self.ld_console, ['list2'])
        for row in data.strip().split('\n'):
            row = row.strip()
            if not row:
                continue
            info = row.split(',')
            if len(info) != 10:
                logger.warning(f'ldplayer info does not have 10 parts: "{row}"')
                continue
            try:
                info = LDPlayerInfo(*info)
            except Exception as e:
                logger.warning(f'Failed to build ldplayer info from "{row}", {e}')
            out.append(info)
        return out

    def get_orientation(self):
        """
        Rotation of the phone

        Returns:
            int:
                0: 'Normal'
                1: 'HOME key on the right'
                2: 'HOME key on the top'
                3: 'HOME key on the left'
        """
        _DISPLAY_RE = re.compile(
            r'.*mDefaultViewport=DisplayViewport{.*valid=true, .*orientation=(?P<orientation>\d+), .*deviceWidth=(?P<width>\d+), deviceHeight=(?P<height>\d+).*'
        )
        output = self.subprocess_run(self.ld,['dumpsys', 'display | grep "mDefaultViewport"'])

        res = _DISPLAY_RE.search(output, 0)

        if res:
            o = int(res.group('orientation'))
            self.width = int(res.group('width'))
            self.height = int(res.group('height'))
            if o in self._orientation_description:
                pass
            else:
                o = 0
                logger.warning(f'Invalid device orientation: {o}, assume it is normal')
        else:
            o = 0
            logger.warning('Unable to get device orientation, assume it is normal')
        self.orientation = o
        logger.info(f'Device Orientation {o} ({self._orientation_description.get(o, "Unknown")})')
        return o

    def is_running(self, instance_id: int) -> bool:
        """实例是否已启动（list2 的 sysboot 字段，重试 3 次）"""
        for _ in range(3):
            infos = self.list2()
            if infos:
                return infos[instance_id].sysboot == 1
        return False

    def get_top_activity(self) -> Optional[str]:
        """获取前台 Activity 的包名（ld dumpsys activity top）"""
        res = self.subprocess_run(self.ld, ['dumpsys activity top'])
        activities = re.findall(r'ACTIVITY ([A-Za-z0-9_.]+)/', res)
        return activities[-1] if activities else None

    def is_app_foreground(self, package: str) -> bool:
        """指定包名是否处于前台"""
        top_activity = self.get_top_activity()
        return top_activity is not None and package in top_activity

    def is_package_installed(self, package: str) -> bool:
        """指定包名是否已安装（ld pm list packages）"""
        return package in self.subprocess_run(self.ld, ['pm list packages'])

    def launch_app(self, package: str):
        """通过 ldconsole runapp 启动指定包名"""
        self.subprocess_run(self.ld_console, ['runapp', '--index', str(self.instance_id), '--packagename', package])
        return True
