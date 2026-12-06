#!/usr/bin/env python3
"""
翻译管理脚本 - 整合所有翻译功能
1. 从 Python 代码和 UI 文件提取可翻译字符串
2. 更新 .ts 文件
3. 导出/导入翻译到 JSON 文件
4. 编译为 .qm 文件
"""
import subprocess
import sys
import json
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

LANGUAGES = ['zh_CN', 'zh_TW', 'en_US', 'ja_JP']
TS_FILES = {
    'zh_CN': 'i18n.zh_CN.ts',
    'zh_TW': 'i18n.zh_TW.ts',
    'en_US': 'i18n.en.ts',
    'ja_JP': 'i18n.ja_JP.ts'
}


def get_project_root():
    return Path(__file__).parent.parent


I18N_DIR = get_project_root() / "MoonCancer" / "resource" / "i18n"


def get_source_files():
    """收集 .py/.ui 源文件（跳过生成的 resource.py，避免编译产物回流 .ts）"""
    project_dir = get_project_root()
    view_dir = project_dir / "MoonCancer"
    
    source_files = []
    for py_file in view_dir.rglob("*.py"):
        if py_file.name.endswith("resource.py"):
            continue
        source_files.append(py_file)
    for ui_file in view_dir.rglob("*.ui"):
        source_files.append(ui_file)
    
    return source_files


def create_file_list(source_files, file_list_path):
    """创建源文件列表供 lupdate 使用"""
    with open(file_list_path, "w", encoding="utf-8") as f:
        for src_file in source_files:
            f.write(str(src_file) + "\n")


def update_translations():
    """更新翻译文件：导出 -> 删除 -> 重建 -> 应用 -> 导出未翻译"""
    i18n_dir = I18N_DIR
    
    i18n_dir.mkdir(exist_ok=True)
    
    print("=== 步骤1: 导出全部翻译内容 ===")
    export_all()
    
    print("\n=== 步骤2: 删除原有的 ts 文件 ===")
    ts_files = list(i18n_dir.glob("*.ts"))
    for ts_file in ts_files:
        ts_file.unlink()
        print(f"已删除: {ts_file.name}")
    
    print("\n=== 步骤3: 重新创建 ts 文件 ===")
    init_ts_files()
    print("\n=== 步骤3.5: 注入动态选项（下拉框选项/文件名） ===")
    inject_dynamic_options()

    
    print("\n=== 步骤4: 将翻译内容应用回去 ===")
    apply_translations()
    
    print("\n=== 步骤5: 导出未翻译部分 ===")
    export_untranslated()
    
    print("\n翻译文件更新完成！")


def release_translations():
    """编译 .ts 文件为 .qm 文件"""
    i18n_dir = I18N_DIR
    
    ts_files = list(i18n_dir.glob("*.ts"))
    
    if not ts_files:
        print("未找到 .ts 文件")
        return
    
    print("\n编译翻译文件...")
    for ts_file in ts_files:
        qm_file = i18n_dir / ts_file.name.replace(".ts", ".qm")
        lrelease = shutil.which("pyside6-lrelease")
        if not lrelease:
            candidate = Path(sys.executable).parent / "pyside6-lrelease.exe"
            lrelease = str(candidate) if candidate.exists() else "pyside6-lrelease"
        cmd = [
            lrelease,
            str(ts_file),
            "-qm", str(qm_file)
        ]
        print(f"编译 {ts_file.name} -> {qm_file.name}...")
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            print(f"错误: {result.stderr}")
        else:
            print(f"成功编译 {qm_file.name}")
    
    print("\n所有翻译文件编译完成！")


def extract_messages_from_ts(ts_path):
    """从单个 .ts 文件提取所有消息"""
    messages = {}
    tree = ET.parse(ts_path)
    root = tree.getroot()
    
    for context in root.findall('context'):
        for message in context.findall('message'):
            source = message.find('source')
            comment = message.find('comment')
            translation = message.find('translation')
            
            key = None
            if comment is not None and comment.text:
                key = comment.text
            elif source is not None and source.text:
                key = source.text
            
            if key:
                msg_data = {}
                if source is not None and source.text:
                    msg_data['source'] = source.text
                if comment is not None and comment.text:
                    msg_data['comment'] = comment.text
                if translation is not None and translation.text:
                    msg_data['translation'] = translation.text
                msg_data['is_unfinished'] = translation is not None and translation.get('type') == 'unfinished'
                messages[key] = msg_data
    
    return messages


def export_untranslated():
    """导出未翻译的文本到 JSON 文件（一条文本对应多语言）"""
    i18n_dir = I18N_DIR

    lang_messages = {}
    for lang in LANGUAGES:
        ts_path = i18n_dir / TS_FILES[lang]
        if ts_path.exists():
            lang_messages[lang] = extract_messages_from_ts(ts_path)

    all_keys = set()
    for msgs in lang_messages.values():
        all_keys.update(msgs.keys())

    result = []
    for key in sorted(all_keys):
        # 找一个有 source/comment 的作为基准
        base_msg = None
        for lang in LANGUAGES:
            if lang in lang_messages and key in lang_messages[lang]:
                base_msg = lang_messages[lang][key]
                break

        if base_msg:
            entry = {}
            if 'source' in base_msg:
                entry['source'] = base_msg['source']
            if 'comment' in base_msg:
                entry['comment'] = base_msg['comment']

            has_unfinished = False
            for lang in LANGUAGES:
                if lang in lang_messages and key in lang_messages[lang]:
                    msg = lang_messages[lang][key]
                    if msg.get('is_unfinished', False) or 'translation' not in msg:
                        has_unfinished = True
                        break
            
            if has_unfinished:
                # 只导出未完成的，并且包含所有语言字段
                for lang in LANGUAGES:
                    if lang in lang_messages and key in lang_messages[lang]:
                        msg = lang_messages[lang][key]
                        if 'translation' in msg and not msg.get('is_unfinished', False):
                            entry[lang] = msg['translation']
                result.append(entry)
    
    output_file = i18n_dir / "translations.json"
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    
    print(f"\n已导出 {len(result)} 条待翻译文本到 {output_file}")


def export_all():
    """导出所有翻译（包括已完成的）到 JSON 文件（一条文本对应多语言）"""
    i18n_dir = I18N_DIR
    
    lang_messages = {}
    for lang in LANGUAGES:
        ts_path = i18n_dir / TS_FILES[lang]
        if ts_path.exists():
            lang_messages[lang] = extract_messages_from_ts(ts_path)
    
    all_keys = set()
    for msgs in lang_messages.values():
        all_keys.update(msgs.keys())
    
    result = []
    for key in sorted(all_keys):
        # 找一个有 source/comment 的作为基准
        base_msg = None
        for lang in LANGUAGES:
            if lang in lang_messages and key in lang_messages[lang]:
                base_msg = lang_messages[lang][key]
                break
        
        if base_msg:
            entry = {}
            if 'source' in base_msg:
                entry['source'] = base_msg['source']
            if 'comment' in base_msg:
                entry['comment'] = base_msg['comment']
            
            for lang in LANGUAGES:
                if lang in lang_messages and key in lang_messages[lang]:
                    msg = lang_messages[lang][key]
                    if 'translation' in msg:
                        entry[lang] = msg['translation']
            
            result.append(entry)
    
    output_file = i18n_dir / "translations.json"
    with open(output_file, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    
    print(f'\n已生成完整翻译文件: {output_file}，共 {len(result)} 条')


def collect_dynamic_options():
    """收集运行时才知道的下拉框选项名（无需 Qt 环境）。

    来源：common.const 静态选项 + assets 文件名派生选项（礼装/决斗关卡图名 stem）。"""
    sys.path.insert(0, str(get_project_root() / "MoonCancer"))
    from common.const import APPLE, DAILYQUEST, ORDEALQUEST, ALLVOICE

    names = set()
    names.update(APPLE.keys())
    names.update(DAILYQUEST)
    names.update(ORDEALQUEST.keys())
    names.update(ALLVOICE.keys())

    # assets 文件名派生选项（与 common/image.py 的 _load_named 保持一致）
    assets_images = get_project_root() / "assets" / "images"
    for sub, placeholder in (("reisou", "event_ce"), ("grandduel", "berserker")):
        d = assets_images / sub
        if d.exists():
            names.update(f.stem for f in d.iterdir() if f.suffix.lower() == ".png")
        names.add(placeholder)
    return sorted(n for n in names if n)


def inject_dynamic_options():
    """把动态选项名注入各 .ts 的 OptionTexts 上下文（上下文不存在则创建）。

    pylupdate 只能提取代码里的字面量，文件名等运行时选项需在此注入；
    译文仍走 translations.json --apply（按 source 匹配）。"""
    names = collect_dynamic_options()
    print(f"  动态选项 {len(names)} 个")
    for lang in LANGUAGES:
        ts_path = I18N_DIR / TS_FILES[lang]
        if not ts_path.exists():
            continue
        tree = ET.parse(ts_path)
        root = tree.getroot()

        context = None
        for ctx in root.findall('context'):
            name = ctx.find('name')
            if name is not None and name.text == 'OptionTexts':
                context = ctx
                break
        if context is None:
            context = ET.SubElement(root, 'context')
            ET.SubElement(context, 'name').text = 'OptionTexts'

        existing = {m.find('source').text for m in context.findall('message')
                    if m.find('source') is not None}
        added = 0
        for n in names:
            if n in existing:
                continue
            msg = ET.SubElement(context, 'message')
            ET.SubElement(msg, 'source').text = n
            ET.SubElement(msg, 'translation').text = ''  # 未翻译，运行时回退原文
            added += 1
        if added:
            # 美化输出（ET.write 默认无换行缩进），并补回 .ts 规范头（ET 不保留 DOCTYPE）
            write_ts(ts_path, tree)
            print(f"  {ts_path.name}: 注入 {added} 条")


def write_ts(ts_path, tree):
    """ET 写回 .ts：美化缩进并补回 pylupdate/Qt Linguist 依赖的 DOCTYPE 头。
    ElementTree 重写时不保留 DOCTYPE，也默认不输出换行缩进。"""
    ET.indent(tree, space='  ')
    tree.write(ts_path, encoding='utf-8', xml_declaration=True)
    data = ts_path.read_text(encoding='utf-8')
    if '<!DOCTYPE' not in data:
        data = data.replace('?>', '?>' + chr(10) + '<!DOCTYPE TS>', 1)
        ts_path.write_text(data, encoding='utf-8')


def apply_translations():
    """从 JSON 文件读取翻译并应用到 .ts 文件"""
    i18n_dir = I18N_DIR
    translation_file = i18n_dir / "translations.json"
    
    if not translation_file.exists():
        print(f"错误: 未找到翻译文件 {translation_file}")
        print("请先运行: python devTools/update_i18n.py --export 或 --export-all")
        return
    
    with open(translation_file, "r", encoding="utf-8") as f:
        translations_data = json.load(f)
    
    total = 0
    for lang in LANGUAGES:
        ts_path = i18n_dir / TS_FILES[lang]
        if not ts_path.exists():
            continue
        
        print(f'\nProcessing {ts_path.name}...')
        
        tree = ET.parse(ts_path)
        root = tree.getroot()
        
        trans_dict = {}
        for entry in translations_data:
            key = None
            if 'comment' in entry:
                key = entry['comment']
            elif 'source' in entry:
                key = entry['source']
            
            if key and lang in entry:
                trans_dict[key] = entry[lang]
        
        count = 0
        for context in root.findall('context'):
            for message in context.findall('message'):
                translation = message.find('translation')
                source = message.find('source')
                comment = message.find('comment')
                
                if translation is not None:
                    text = None
                    if comment is not None and comment.text:
                        text = comment.text
                    elif source is not None and source.text:
                        text = source.text
                    
                    if text and text in trans_dict:
                        translation.text = trans_dict[text]
                        if 'type' in translation.attrib:
                            del translation.attrib['type']
                        count += 1
        
        write_ts(ts_path, tree)
        print(f'Applied {count} translations for {ts_path.name}')
        total += count
    
    print(f"\n总共应用了 {total} 条翻译！")
    release_translations()

def init_ts_files():
    """初始化创建 .ts 文件"""
    i18n_dir = I18N_DIR
    
    i18n_dir.mkdir(exist_ok=True)
    
    print("=== 开始初始化 .ts 文件 ===")
    
    source_files = get_source_files()
    file_list = i18n_dir / "files.txt"
    create_file_list(source_files, file_list)
    
    print(f"找到 {len(source_files)} 个源文件")
    
    for lang in LANGUAGES:
        ts_file = i18n_dir / TS_FILES[lang]
        cmd = [
            "pyside6-lupdate",
            "@" + str(file_list),
            "-ts", str(ts_file)
        ]
        print(f"\n创建: {ts_file.name}")
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            print(f"错误: {result.stderr}")
        else:
            print(f"成功: {ts_file.name}")
    
    file_list.unlink()
    
    print("\n=== 初始化完成！ ===")


def audit_tr_calls():
    """AST 对账：源码 tr()/translate() 调用 vs .ts 条目，报告 lupdate 漏扫项。

    pyside6-lupdate 不识别 f-string 内嵌的 tr()（如 f"{self.tr('任务')}: {x}"），
    这类调用会漏出 .ts（表现为界面上 untranslated 的中文标签）。本审计把漏项
    报告出来；修复方式是改为独立变量赋值后再进 f-string，重跑 --update。
    返回漏项 dict（source -> 出现位置列表）。"""
    import ast as _ast
    i18n_dir = I18N_DIR

    known = set()
    for lang in LANGUAGES:
        ts_path = i18n_dir / TS_FILES[lang]
        if not ts_path.exists():
            continue
        tree = ET.parse(ts_path)
        for src in tree.getroot().iter('source'):
            if src.text:
                known.add(src.text)

    missing = {}
    for py_file in get_source_files():
        try:
            tree = _ast.parse(py_file.read_text(encoding='utf-8'))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in _ast.walk(tree):
            if not isinstance(node, _ast.Call):
                continue
            func = node.func
            name = getattr(func, 'attr', None) or getattr(func, 'id', None)
            if name not in ('tr', 'translate') or not node.args:
                continue
            # translate(context, source, ...)：source 是第二参；tr(source)：第一参
            idx = 1 if name == 'translate' else 0
            if idx >= len(node.args):
                continue
            arg = node.args[idx]
            if not isinstance(arg, _ast.Constant) or not isinstance(arg.value, str):
                continue
            if arg.value and arg.value not in known:
                missing.setdefault(arg.value, []).append(f'{py_file.name}:{node.lineno}')

    if missing:
        print(f'[audit] 发现 {len(missing)} 条源码 tr()/translate() 调用未进 .ts（lupdate 漏扫）：')
        for text, sites in sorted(missing.items()):
            print(f'  - {text!r} @ {", ".join(sites)}')
        print('[audit] 修复：将 tr() 改为独立变量赋值后再进 f-string，然后重跑 --update')
    else:
        print('[audit] 源码 tr()/translate() 调用与 .ts 条目对账一致')
    return missing


def main():
    import argparse
    
    parser = argparse.ArgumentParser(description="管理 i18n 翻译文件")
    parser.add_argument(
        "--update", "-u",
        action="store_true",
        help="从源代码更新 .ts 文件"
    )
    parser.add_argument(
        "--release", "-r",
        action="store_true",
        help="编译 .ts 文件为 .qm 文件"
    )
    parser.add_argument(
        "--all", "-a",
        action="store_true",
        help="执行更新和编译（默认）"
    )
    parser.add_argument(
        "--export", "-e",
        action="store_true",
        help="导出待翻译文本到 JSON 文件"
    )
    parser.add_argument(
        "--export-all",
        action="store_true",
        help="导出所有翻译（包括已完成）到 JSON 文件"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="从 JSON 文件读取翻译并应用到 .ts 文件"
    )
    parser.add_argument(
        "--init", "-i",
        action="store_true",
        help="初始化创建 .ts 文件"
    )
    parser.add_argument(
        "--audit",
        action="store_true",
        help="审计源码 tr()/translate() 调用与 .ts 条目的对账（查 lupdate 漏扫）"
    )
    
    args = parser.parse_args()
    
    if not (args.update or args.release or args.all or args.export or args.export_all
            or args.apply or args.init or args.audit):
        args.all = True
    
    if args.init:
        init_ts_files()
    else:
        if args.all or args.update:
            update_translations()
        
        if args.all or args.release:
            release_translations()
        
        if args.export:
            export_untranslated()
        
        if args.export_all:
            export_all()
        
        if args.apply:
            apply_translations()

    if args.audit or args.all:
        audit_tr_calls()


if __name__ == "__main__":
    main()
