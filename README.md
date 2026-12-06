<div align="center">

<h1 align="center"><img src="MoonCancer/resource/imagesUI/BB.png" width="48" alt="MoonCancer" /> MoonCancer</h1>

**BB亲小助手**

基于 Python + PySide6的 FGO 模拟器自动化助手，通过图像识别驱动自动战斗、任务调度与多开管理。

[![Build](https://github.com/SwakinX/MoonCancer/actions/workflows/build.yaml/badge.svg)](https://github.com/SwakinX/MoonCancer/actions/workflows/build.yaml) [![Release](https://img.shields.io/github/v/release/SwakinX/MoonCancer?sort=semver)](https://github.com/SwakinX/MoonCancer/releases/latest) [![License](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE) [![Python](https://img.shields.io/badge/python-%3E%3D3.10-blue.svg)](https://www.python.org/)

[功能特性](#功能特性) · [快速开始](#快速开始) · [使用教程](#使用教程) · [构建](#构建) · [项目结构](#项目结构) · [文档](#文档) · [赞助](#赞助) · [参与贡献](#参与贡献)

</div>

> [!WARNING]
> 本项目仅供学习与技术研究使用，不得用于商业用途。使用本工具产生的包括但不限于账号封禁在内的一切后果由使用者自行承担。本项目与 TYPE-MOON、Aniplex 及游戏官方无任何关联。

## 功能特性

- **自动战斗**：编队 → 选助战 → 指令卡/技能/宝具循环 → 结算 → 连续作战，支持周回、主线、自由本、首通、日常任务（白纸化地球、冠位戴冠战、种苹果）
- **多模拟器支持**：MuMu 12（Nemu IPC 高速截图）、雷电模拟器（LDOpenGL），以及蓝叠、逍遥、夜神和通用 ADB 设备
- **多开支持**：多个配置方案可同时运行，设备、调度与日志按配置隔离；同一模拟器/进程不会被重复驱动
- **战斗辅组**：基于 pymem 特征码扫描，支持修改攻击/生命/NP、快速强化、清空敌方血条
- **任务调度**：任务完成后可计划关机/休眠，多开时延迟到最后一个任务结束，支持按 AP 自动等待的挂机循环
- **守护机制**：断线重连、游戏崩溃自动重启、维护检测、连续失败熔断（自动保存现场截图）
- **剧情语音**：剧本对齐与 TTS 朗读，支持随机角色分配
- **本地接口**：提供 `/v1` 本地 API，便于插件与外部 Agent 调用
- **其他**：多配置方案、底部日志坞、每日免费抽卡、开机自启、系统托盘、中/繁/英/日多语言、自动检查更新

## 支持环境

| 项目     | 要求                                                                  |
| -------- | --------------------------------------------------------------------- |
| 操作系统 | Windows 10/11 (x64)                                                   |
| Python   | >= 3.10                                                               |
| 包管理   | [uv](https://docs.astral.sh/uv/)                                       |
| 模拟器   | MuMu 12、雷电（主要适配）；蓝叠、逍遥、夜神、通用 ADB 可通过 ADB 连接 |
| 游戏区服 | 国服 / 日服（安卓模拟器）                                             |

## 快速开始

### 下载安装包

前往 [Releases](https://github.com/SwakinX/MoonCancer/releases/latest) 下载 Windows x64 最新版本：

- `MoonCancer_x64_v*_Setup.exe`：安装版，按向导安装后运行。
- `MoonCancer_x64_*.7z`：免安装版，解压后运行 `MoonCancer.exe`。

### 从源码运行

```bash
uv sync
uv run MoonCancer/main.py
```

也可以直接右键管理员运行 `start.bat`。首次运行时若缺少 Qt 资源文件，会自动编译翻译并生成 `MoonCancer/resource/resource.py`。

### 命令行参数

| 参数            | 说明                                |
| --------------- | ----------------------------------- |
| `--task`      | 启动后立即执行指定任务              |
| `--config`    | 指定配置方案                        |
| `--minimized` | 最小化到托盘                        |
| `--auto-run`  | 开机自启场景标识                    |
| `--port`      | 覆盖本地 API 端口（默认 `18765`） |

## 构建

使用 Nuitka 编译为独立可执行文件：

```powershell
.\build.ps1
```

构建流程会先编译 `.ts` 翻译、生成 `MoonCancer/resource/resource.py`，再调用 Nuitka。版本号以 [`MoonCancer/common/const.py`](MoonCancer/common/const.py) 的 `__semver__` 为唯一来源；CI 读取版本号后自动创建 tag 并发布 GitHub Release。

## 项目结构

```text
MoonCancer/
├── MoonCancer/
│   ├── main.py              # 程序入口
│   ├── app.py               # 应用装配与托盘
│   ├── api/                 # 本地 /v1 接口
│   ├── common/              # 配置、日志、信号、常量
│   ├── scripts/             # 战斗、设备、识别、任务、语音
│   ├── view/                # PySide6 + qfluentwidgets 界面
│   └── resource/            # QSS、图片、i18n 翻译
├── assets/                  # 模板图片、OCR 配置、静态资源
├── devTools/                # 开发工具与资源生成脚本
├── docs/                    # 开发文档
├── installer/               # Inno Setup 安装包脚本
├── tests/                   # 测试
├── build.ps1                # 构建脚本
├── start.bat                # 源码运行入口
└── pyproject.toml
```

`config/`、`logs/`、`build/`、`cache/`、`models/` 和 `.venv/` 属于本地运行产物，不入库。

## 使用教程

博客提供从安装到各功能模块的完整说明：

- [总体说明与模拟器设置](https://swakinx.github.io/posts/mooncancer0/)
- [日常任务与自动战斗](https://swakinx.github.io/posts/mooncancer1/)
- [Cancer 局内数值修改](https://swakinx.github.io/posts/mooncancer2/)
- [Alter 从屏幕识别修改](https://swakinx.github.io/posts/mooncancer3/)
- [Eisyou 剧情朗读](https://swakinx.github.io/posts/mooncancer4/)

## 生态与集成

- [dsh-mooncancer](https://github.com/SwakinX/dsh-mooncancer)：DeepSeek Harness 的 MoonCancer 插件，把本地 `/v1` 接口映射为 Agent 工具并注入监督策略，让 AI 监督任务、按终态介入（观察 / 操作 / 战斗辅组）。

## 文档

- [接口契约](docs/api-contract.md)
- [接口使用指南](docs/api-usage-guide.md)
- [设计文档](docs/design.md)
- [AI 接入设计](docs/ai-integration-design.md)
- [识别声明契约](docs/detection-declaration-contract.md)

## 开发

```bash
# 静态检查（与 CI 一致）
uv run ruff check MoonCancer devTools

# 测试
uv run pytest tests
```

修改 `MoonCancer/resource/` 下的 QSS、图片或 `.ts` 翻译后，重新生成资源：

```bash
uv run python devTools/update_i18n.py --release
uv run python devTools/generate_resource.py
```

## 参与贡献

欢迎提交 Issue 和 Pull Request。开始之前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)（中英双语）。

## 赞助

如果 MoonCancer 对你有帮助，可以[领大会员每月B币](https://account.bilibili.com/account/big/myPackage) B 站充电支持：[前往充电](https://space.bilibili.com/11779164)

## 许可证

本项目以 [GNU Affero General Public License v3.0](LICENSE)（AGPL-3.0）发布。第三方组件的许可证与版权声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## 致谢

- [Airtest](https://github.com/AirtestProject/Airtest)
- [FGO-py](https://github.com/hgjazhgj/FGO-py)
- [Blue Archive Auto Script](https://github.com/pur1fying/blue_archive_auto_script)
- [RapidOCR](https://github.com/RapidAI/RapidOCR)
- [PySide6-Fluent-Widgets](https://github.com/zhiyiYo/PySide6-Fluent-Widgets)

## 免责声明

本项目仅供学习与技术研究使用，不得用于商业用途。使用本工具产生的包括但不限于账号封禁在内的一切后果由使用者自行承担。项目中的模板图片、截图等素材版权归 TYPE-MOON / Aniplex 及游戏官方所有。
