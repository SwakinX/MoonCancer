# coding:utf-8
import os
import json
import hashlib
import argparse
from pathlib import Path
script_dir = Path(__file__).parent.parent
def compute_file_md5(file_path):
    md5_hash = hashlib.md5()
    with open(file_path, 'rb') as f:
        for chunk in iter(lambda: f.read(8192), b''):
            md5_hash.update(chunk)
    return md5_hash.hexdigest()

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
            file_size = full_path.stat().st_size
            file_md5 = compute_file_md5(full_path)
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