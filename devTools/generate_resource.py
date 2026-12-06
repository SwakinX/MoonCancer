import os
import shutil
import sys
import subprocess
from pathlib import Path

def generate_resource_qrc(resource_dir, output_qrc_path):
    """
    生成resource.qrc文件（排除 .qrc/.ts/.py/.pyc/__pycache__/translations.json，
    其余资源全量收录。.py/.pyc 是生成物与字节码：一旦收录，resource.py 会把
    自身及旧 pyc 嵌入下一次生成物，体积滚雪球式膨胀）
    """
    qrc_content = '''<!DOCTYPE RCC><RCC version="1.0">
    <qresource>
'''

    for root, dirs, files in os.walk(resource_dir):
        dirs[:] = sorted(d for d in dirs if d != '__pycache__')
        for file in sorted(files):
            # 排除 .qrc/.ts/.py/.pyc 文件
            if file.endswith(('.qrc', '.ts', '.py', '.pyc')) or file.endswith('translations.json'):
                continue
            rel_path = Path(root).relative_to(resource_dir) / file
            # 使用正斜杠作为路径分隔符（qrc 内路径一律 '/'）
            rel_path = rel_path.as_posix()
            qrc_content += f'        <file>{rel_path}</file>\n'

    qrc_content += '''    </qresource>
</RCC>
'''

    with open(output_qrc_path, 'w', encoding='utf-8') as f:
        f.write(qrc_content)
    
    print(f"生成 {output_qrc_path} 文件成功")

def compile_resource(qrc_file_path, output_py_path):
    try:
        rcc_exe = None
        try:
            import PySide6
            rcc_exe = Path(PySide6.__file__).parent / ("rcc.exe" if sys.platform == "win32" else "rcc")
        except ImportError:
            pass
        if rcc_exe is None or not rcc_exe.exists():
            fallback = shutil.which("pyside6-rcc")
            if fallback:
                rcc_exe = Path(fallback)
        if rcc_exe is None or not rcc_exe.exists():
            print("错误: 未找到 rcc 工具")
            return False
        cmd = [str(rcc_exe), "-g", "python", qrc_file_path, '-o', output_py_path]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode == 0:
            print(f"编译资源文件成功: {output_py_path}")
        else:
            print(f"编译失败: {result.stderr}")
            return False
        return True
    except Exception as e:
        print(f"编译过程中发生错误: {e}")
        return False

def main():
    script_dir = Path(__file__).parent.parent

    resource_dir = script_dir / 'MoonCancer' / 'resource'
    output_qrc_path = resource_dir / 'resource.qrc'
    output_py_path = resource_dir / 'resource.py'

    if not resource_dir.exists():
        print(f"错误: 资源目录 {resource_dir} 不存在")
        return 1

    output_py_path.parent.mkdir(parents=True, exist_ok=True)

    generate_resource_qrc(resource_dir, output_qrc_path)

    if compile_resource(str(output_qrc_path), str(output_py_path)):
        print("资源文件处理完成!")
        return 0

    print("资源文件处理失败!")
    return 1

if __name__ == "__main__":
    sys.exit(main())