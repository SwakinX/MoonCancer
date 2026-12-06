# 翻译工作流说明

## 单一翻译管理脚本

所有翻译功能现在已整合到 `update_i18n.py` 一个文件中。

### 命令说明

```bash
# 初始化创建 .ts 文件
python devTools/update_i18n.py --init

# 更新翻译源文件
python devTools/update_i18n.py --update

# 导出待翻译文本到 JSON
python devTools/update_i18n.py --export

# 导出所有翻译（包括已完成的）
python devTools/update_i18n.py --export-all

# 从 JSON 文件读取翻译并应用到 .ts，可增量更新
python devTools/update_i18n.py --apply

# 编译翻译文件
python devTools/update_i18n.py --release

# 执行完整工作流（更新 + 编译）
python devTools/update_i18n.py --all

# 查看帮助
python devTools/update_i18n.py --help
```

### 标准翻译工作流

```bash
# 1. 更新翻译源文件
python devTools/update_i18n.py --update

# 2. 导出所有翻译到 JSON 以便编辑
python devTools/update_i18n.py --export-all

# 3. 编辑 MoonCancer/i18n/translations.json，添加/修改翻译

# 4. 应用翻译到 .ts 文件
python devTools/update_i18n.py --apply

# 5. 编译为 .qm 文件
python devTools/update_i18n.py --release
```

### 仅添加新翻译的工作流

```bash
# 1. 更新翻译源文件
python devTools/update_i18n.py --update

# 2. 只导出未完成的翻译
python devTools/update_i18n.py --export

# 3. 在 translations.json 中为未完成的条目添加翻译

# 4. 应用翻译
python devTools/update_i18n.py --apply

# 5. 编译
python devTools/update_i18n.py --release
```

## 参数详解

| 参数         | 别名 | 说明                                             |
| ------------ | ---- | ------------------------------------------------ |
| --init       | -i   | 初始化创建 .ts 文件                              |
| --update     | -u   | 从 Python/UI 代码提取可翻译字符串，更新 .ts 文件 |
| --release    | -r   | 将 .ts 编译为二进制 .qm 文件                     |
| --all        | -a   | 同时执行 --update 和 --release（默认行为）       |
| --export     | -e   | 导出未完成的翻译条目到 JSON（直接覆盖）          |
| --export-all |      | 导出所有翻译条目到 JSON（直接覆盖）              |
| --apply      |      | 从 translations.json 读取翻译并更新 .ts 文件     |
| --help       | -h   | 显示帮助信息                                     |

## translations.json 文件格式

新的 JSON 格式是一条文本对应多个语言版本，更加直观：

```json
[
  {
    "source": "源文本",
    "comment": "注释文本（用于匹配）",
    "zh_CN": "简体中文翻译",
    "zh_TW": "繁体中文翻译",
    "en_US": "英文翻译",
    "ja_JP": "日文翻译"
  },
  {
    "comment": "警告",
    "zh_CN": "警告",
    "en_US": "Warning"
  }
]
```

### 格式说明

- **source**: 原始文本（可选，用于匹配）
- **comment**: 注释文本（可选，用于匹配）
- **zh_CN**, **zh_TW**, **en_US**, **ja_JP**: 各语言的翻译内容

匹配规则：先匹配 comment，没有则匹配 source。

## 注意事项与已知限制

### f-string 内嵌 tr() 不被 lupdate 识别

`pyside6-lupdate` 的 Python 解析器**不识别 f-string 内嵌的 tr()/translate() 调用**：

```python
# ✗ 漏扫：lupdate 扫不到，运行时 untranslated
parts = [f"{self.tr('任务')}: {task}"]

# ✓ 正确：独立变量赋值后再进 f-string
t_task = self.tr('任务')
parts = [f'{t_task}: {task}']
```

### 对账审计

```bash
# 审计源码 tr()/translate() 调用与 .ts 条目是否一致（查 lupdate 漏扫项）
python devTools/update_i18n.py --audit

# --update 完整流程末尾也会自动跑一次审计
```

审计报告漏项（source 与出现位置），修复后重跑 `--update` 即可。

### 翻译 context

- Qt context 按**类名**生成（如 `BasicSettingCard` 里的 tr() 归 `BasicSettingCard` context）
- 模块级 `QCoreApplication.translate('fgoCore', ...)` 归 `fgoCore` context
- 新增 context（如 `fgoDevice`，设备层上报文案）无需手动注册——lupdate 扫描时自动创建
