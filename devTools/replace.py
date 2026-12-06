import re,sys,io
from pathlib import Path
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
def replace_code_block(file_path, old_code, new_code):
    file = Path(file_path)
    if not file.exists():
        raise FileNotFoundError(f"文件不存在: {file_path}")
    
    content = file.read_text(encoding='utf-8')
    
    # 使用 re.DOTALL 让 . 匹配换行符
    pattern = re.escape(old_code)
    new_content = re.sub(pattern, new_code, content, flags=re.DOTALL)
    
    if new_content == content:
        print("⚠️ 未找到匹配的代码块，文件未修改")
        return False
    
    file.write_text(new_content, encoding='utf-8')
    print(f"✅ 成功修改文件: {file_path}\n将：'{old_code}' 替换为：'{new_code}'")
    return True

# 示例：替换 try-except 块
if __name__ == "__main__":
    target_file = ".venv/Lib/site-packages/qfluentwidgets/common/config.py"
    
    old_code = """try:
    print(ALERT)
except UnicodeEncodeError:
    print(ALERT.replace("📢", ""))"""
    new_code = ""
    replace_code_block(target_file, old_code, new_code)

    # replace_code_block(r".venv\Lib\site-packages\airtest\core\android\constant.py", 'THISPATH = decode_path(os.path.dirname(os.path.realpath(__file__)))', 'THISPATH = os.path.abspath("../assets")')
    # replace_code_block(r".venv\Lib\site-packages\airtest\core\android\touch_methods\touch_proxy.py", 'pass', 'self.base_touch.teardown()') 