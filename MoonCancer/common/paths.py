# coding: utf-8
"""路径/编码小工具。"""
import regex as re

def extract_folder_path(command):
    match = re.search(r'"([^"]+)"', command)
    if not match:
        return None

    exe_path = match.group(1)
    return exe_path



def bytes_to_str(b: bytes) -> str:
    for encoding in ['utf-8', 'gbk']:
        try:
            return b.decode(encoding)
        except UnicodeDecodeError:
            pass
    return str(b)
