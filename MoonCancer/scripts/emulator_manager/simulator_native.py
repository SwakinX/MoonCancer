from typing import Optional
import psutil

def process_native_api(input_type: str, process_input: str) -> Optional[str]:
    if input_type == "get_command_line_pid":
        # psutil 直读（真机验证 2026-11-29：原 PowerShell Get-WmiObject 通道在
        # 新 Windows 上返回空 → 实例号解析全挂；psutil 对同批进程读取正常）
        try:
            parts = psutil.Process(int(process_input)).cmdline()
        except (psutil.NoSuchProcess, psutil.AccessDenied,
                psutil.ZombieProcess, ValueError):
            return None
        return ' '.join(parts) if parts else None
    if input_type == "get_exe_path_pid":
        p = psutil.Process(int(process_input))
        return p.exe()
