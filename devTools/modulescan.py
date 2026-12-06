import sys
import atexit

def get_imported_modules():
    return set(sys.modules.keys())

initial_modules = get_imported_modules()

def record():
    """把本次运行新增导入的模块清单落盘 imported_modules.txt"""
    used_modules = get_imported_modules() - initial_modules
    with open("imported_modules.txt", "w", encoding="utf-8") as f:
        f.write("实际导入的模块:\n")
        for mod in sorted(used_modules):
            f.write(mod + "\n")

# 仅脚本直跑时注册落盘钩子；被导入时不得污染宿主进程的工作目录
if __name__ == '__main__':
    atexit.register(record)
