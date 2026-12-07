# coding:utf-8
import os
import json
import hashlib
import argparse
from pathlib import Path
script_dir = Path(__file__).parent.parent
TEXT_SUFFIXES = {'.json', '.yaml', '.yml', '.txt', '.ini', '.md', '.py', '.qss', '.cfg', '.conf'}

def read_for_manifest(file_path):
    """按 Git 仓库实际存储的字节计算。

    raw.githubusercontent.com 返回仓库里的 LF 内容，而 Windows 工作区可能因
    .gitattributes 的 eol=crlf 是 CRLF，直接对工作区文件算 MD5 会永远对不上。
    """
    data = file_path.read_bytes()
    if file_path.suffix.lower() in TEXT_SUFFIXES:
        data = data.replace(b'\r\n', b'\n')
    return data

def generate_manifest(assets_dir=str(script_dir / 'assets'), output_file=str(script_dir / 'assets' / 'manifest.json'), version="1.0.0"):
    files = []
    exclude_dirs = {'.git',}
    
    for root, dirs, filenames in os.walk(assets_dir):
        dirs[:] = [d for d in dirs if d not in exclude_dirs]
        for filename in filenames:
            if filename == 'manifest.json' or filename == 'assets.zip':
                continue
            full_path = Path(root) / filename
            rel_path = str(full_path.relative_to(assets_dir)).replace('\\', '/')
            data = read_for_manifest(full_path)
            file_size = len(data)
            file_md5 = hashlib.md5(data).hexdigest()
            files.append({
                "path": rel_path,
                "size": file_size,
                "md5": file_md5
            })
    
    manifest = {
        "version": version,
        "files": files
    }
    
    output_dir = Path(output_file).parent
    if output_dir:
        output_dir.mkdir(parents=True, exist_ok=True)
    
    with open(output_file, 'w', encoding='utf-8') as f:
        json.dump(manifest, f, ensure_ascii=False, indent=4)
    
    print(f"Manifest generated: {output_file}")
    print(f"Total files: {len(files)}")

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Generate assets manifest')
    parser.add_argument('--version', default='1.0.0', help='Manifest version (default: 1.0.0)')
    parser.add_argument('--assets-dir', default=str(script_dir / 'assets'), help='Assets directory (default: ../assets)')
    parser.add_argument('--output', default=str(script_dir / 'assets' / 'manifest.json'), help='Output manifest path (default: ../assets/manifest.json)')
    args = parser.parse_args()
    generate_manifest(assets_dir=args.assets_dir, output_file=args.output, version=args.version)