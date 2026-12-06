# MoonCancer 项目设计文档

## 1. 项目概述

### 1.1 项目简介
**MoonCancer** 是一个基于 Python 和 PySide6 开发的 FGO (Fate/Grand Order) 游戏自动化工具，支持多种安卓模拟器，提供图像识别、自动化战斗、内存修改等功能。

### 1.2 版本信息
- **版本**: 3.0.0（唯一来源 `common/const.py` 的 `__semver__`，version.ini 由构建生成）
- **作者**: Swakin
- **项目地址**: https://github.com/SwakinX/MoonCancer

### 1.3 主要功能
- 自动化战斗系统（支持多种任务类型）
- 图像识别与 OCR 文字识别
- 内存修改（攻击力、血量、NP 等）
- 多模拟器支持（MuMu、雷电、蓝叠等）
- 多开支持（多配置任务并行，上下文隔离）
- 任务调度与计划执行
- 多语言支持（中/英/日/繁中）
- 开机自启与托盘运行

---

## 2. 系统架构

### 2.1 整体架构图

```
┌─────────────────────────────────────────────────────────────┐
│                 应用层 (app.py + main.py)               │
│      托盘/启动编排(TrayApp) · 入口/命令行/单实例/退出序列      │
└──────────────────────────┬──────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────┐
│                      用户界面层 (View)                        │
│  ┌──────────┬──────────┬──────────┬──────────┬──────────┐  │
│  │ 主界面   │ 设置界面 │ 作弊界面 │ 从者界面 │ 日常界面 │  │
│  │(Home)    │(Setting) │ (Cheat)  │ (Alter)  │(Eisyou)  │  │
│  └──────────┴──────────┴──────────┴──────────┴──────────┘  │
│        UI 组件只渲染订阅：taskbar/进度条/日志坞/Toast         │
└──────────────────────────┬──────────────────────────────────┘
                           │ task_service.submit(TaskRequest) / 订阅 submitted·finished
┌──────────────────────────▼──────────────────────────────────┐
│              任务服务层 (scripts/task/service.py)             │
│   唯一编排入口：幂等检查 → 上下文 → 确认注入 → 任务线程        │
│   （token 生命周期 drain→new_token→init→execute→cancel）      │
└──────────────────────────┬──────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────┐
│                   业务逻辑层 (Scripts 子包)                    │
│  ┌──────────┬──────────┬──────────┬──────────┬──────────┐  │
│  │ 设备控制 │ 核心战斗 │ 图像检测 │ 任务编排 │ 剧情朗读 │  │
│  │  device/ │ battle/  │ detect/  │  task/   │  voice/  │  │
│  └──────────┴──────────┴──────────┴──────────┴──────────┘  │
│      ┌────────────────────────┬──────────────┐              │
│      │ 模拟器管理 emulator_manager/ │ 更新 update.py │      │
│      └────────────────────────┴──────────────┘              │
└──────────────────────────┬──────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────┐
│              基础设施层 (Common) —— 仅被上层单向依赖           │
│  ┌────────┬────────┬────────┬────────┬────────┐             │
│  │ 配置   │ 信号   │ 常量   │ 日志   │ 子进程 │             │
│  │ config │ signal │ const  │ logger │  proc  │             │
│  └────────┴────────┴────────┴────────┴────────┘             │
│  ┌────────┬────────┬────────┬───────────────┐               │
│  │ 路径   │ 图像   │ 样式   │ 资源(resource)│               │
│  │ paths  │ image  │ style… │  rcc 生成物   │               │
│  └────────┴────────┴────────┴───────────────┘               │
└─────────────────────────────────────────────────────────────┘
```

依赖方向单向：View/app → Scripts → Common；scripts 层所需的 UI 弹窗/预览
一律由 app 层经回调注入（`task_service.register_ui` /
`update.register_update_ui` / `cheat.register_process_select_dialog` /
`detector.show(preview=...)`）；common 层经 `common/hooks.py` 反向获取
scripts 侧的上下文能力（依赖反转，common 不 import scripts）。

### 2.2 模块划分

| 层级 | 模块 | 职责 |
|------|------|------|
| **入口层** | `main.py` | 程序入口，命令行参数解析，全局异常处理 |
| **应用层** | `app.py` | TrayApp 托盘、启动/退出编排、UI 回调注入 |
| **界面层** | `view/` | PySide6 界面实现与自定义控件（`components/`） |
| **业务层** | `scripts/` | 核心业务逻辑：`device/` 设备控制（base/controller/后端/retry）、`battle/` 战斗流程（core）与任务生命周期（runtime）、内存修改、`detect/` 图像识别、`task/` 任务编排（多开上下文）、`voice/` 剧情朗读、`emulator_manager/` 模拟器管理、`notify.py` 上下文感知通知、`update.py` 更新检查 |
| **基础层** | `common/` | 配置(config)、信号(signal)、常量(const)、日志(logger)、子进程(proc)、路径(paths)、单实例(single_instance)、图像(image)、样式(style_sheet)、选项翻译(option_texts) |
| **资源层** | `resource/` | `resource.qrc` 源与 rcc 生成物 `resource.py`、i18n 翻译、qss 样式、界面图片 |
| **开发工具** | `devTools/` | 功能测试 GUI、翻译/资源维护脚本（不随程序发布） |

---

## 3. 核心模块详解

### 3.1 入口模块 (main.py)

**职责**: 程序启动入口

**主要功能**:
- 工作目录设置
- 全局异常处理
- 命令行参数解析 (`--task`, `--config`, `--minimized`, `--auto-run`)
- 启动配置解析与切换
- Qt 应用初始化

**启动配置优先级**:
1. 命令行 `--config` 参数
2. 开机自启配置 (`autoStartCfg`)
3. 保持当前配置

### 3.2 统一任务服务 (task/service.py + task/cancellation.py)

**职责**: 全部任务触发的唯一编排入口（触发链：UI → TaskService → TaskManager.execute → core.X）

**核心类**: `TaskService`（QObject 单例 `task_service`）
- `submit(TaskRequest) -> bool`：幂等检查（同配置运行中拒绝）→ get_or_create_context → 业务确认（`ui_confirm` 注入；API 提交 `skip_confirm=True` 跳过）→ 发 `submitted` → spawn 任务线程
- `stop(config, reason, kind)`：按配置名定位上下文停止
- `is_running(config)`：运行状态查询（eisyou 开关等 UI 用）
- `register_ui(confirm, warn)`：确认框/警告条回调注入（scripts 层不反向依赖 view）

**TaskRequest 字段**: `task`（TaskType）/ `func`（自定义函数任务，如朗读、设备测试）/ `display_name` / `config_name` / `parent` / `end_signal` / `auto_start` / `show_bar` / `silent`

**任务线程生命周期** (`_run_task`)：
```
_drain_aux_threads（清辅助线程）→ ctx.token = schedule.new_token()
→ init（设备检查+误触保护 isInGame）→ guardian/skip_monitor → TaskManager.execute
→ finally: token.cancel('任务结束') → finished 信号（msg/code 双轨）
```
每轮任务新建 StopToken：旧轮取消态不再泄漏到新一轮，僵尸辅助线程（守护/截图等持旧 token 引用）随旧 token 取消自然退出。

**停止归一** (`task/cancellation.py`)：全部停止通道归一为 `StopToken`（`schedule.stop(msg, kind)` 委托 `token.cancel`），`StopKind` 分类决定收尾行为：

| StopKind | 触发场景 | 收尾截图 |
|----------|----------|----------|
| USER_STOP | 任务条"停止" | 否 |
| FORCE_STOP | 强制结束所有任务 | 否 |
| DEVICE_RESET | 设备重置 | 否 |
| PRECHECK_FAIL | 战前检查失败 | 否 |
| FUSED | 熔断（连续失败） | 是 |
| MAINTENANCE | 游戏维护 | 是 |
| DATA_UPDATE | 数据更新弹窗 | 是 |
| GENERIC | 未分类异常 | 是 |

停止传递矩阵：用户停止（taskbar → `task_service.stop(kind=USER_STOP)`）、熔断（fuse → `kind=FUSED`）、强制结束（`kind=FORCE_STOP`）、设备重置（`kind=DEVICE_RESET`）全部经 token；仅 eisyou 朗读停止为独立域事件（`eisyouStop`，不混入 token——朗读停止不影响任务本体）。

`ScriptStop(reason, kind)` 异常在 `schedule.sleep` 等检查点抛出，任务捕获后按 `kind.screenshot` 决定是否保存现场截图。

### 3.3 任务管理模块 (task/manager.py)

**职责**: 集中式任务管理与计划执行

**核心类**: `TaskManager`
- 多开：每个任务上下文持有独立实例（全局 `task_manager` 为代理，按线程转发；主线程仅可操作计划）
- 任务状态管理 (`TaskStatus`: IDLE, RUNNING, PAUSED, COMPLETED, FAILED, STOPPED)
- 任务类型支持 (`TaskType`): DAILY, BATTLE, MAIN, FREE, FIRST, KIDOU, PLANTING
- 计划类型 (`PlanType`): NONE, SHUTDOWN, SLEEP, HALT
- 计划（关机/休眠/挂机）全局共享：多开时延迟到最后一个任务结束后执行（判定排除"收尾中"上下文 `ctx._finalizing`，最后进入收尾的执行者必然落地）

**计划执行安全**（`_countdown_wait`，`SHUTDOWN_COUNTDOWN_SECONDS = 30`）：
- 关机/休眠前 30 秒可取消倒计时：Toast 关闭按钮清零计划 / 任务令牌取消，轮询发现即中止（执行本体唯一在 manager 侧，Toast 纯展示）
- 执行后清零计划（防残留计划二次关机）
- 倒计时落地不依赖 MainWindow 存活（脚本线程内 sleep 轮询，UI 死了照常关机）

**关键功能**:
```python
init_battle_tracking() -> 初始化战斗追踪
update_battle_result() -> 更新战斗结果
get_accumulated_result() -> 获取累计结果
set_plan() -> 设置完成后执行计划
```

### 3.4 核心战斗模块 (battle/core.py)

**职责**: 战斗主程序控制

**核心类**: `Battle`
- 战斗流程控制
- 战前检查 (`PrewarInspection`)
- 编队处理 (`formation`)
- 战斗过程 (`battleProc`)
- 连续战斗判断 (`continuousBattle`)

**关键函数（模块级）**:
| 函数 | 功能 |
|------|------|
| `init()` | 初始化当前上下文的设备和配置 |
| `restart_fgo()` | 重启游戏 |
| `open_fgo()` | 打开游戏 |
| `daily_gacha()` | 抽友情池 |
| `select_order_card()` | 智能选卡策略 |
| `guardian()` | 网络守护线程（位于 `battle/runtime.py`，下同：`init`/`open_fgo`/`start_task` 等任务生命周期函数均在 runtime） |

**多开适配**：模块级 `device`/`stopEvent` 按当前线程上下文动态解析（PEP 562 模块 `__getattr__`）；`@serialize` 为上下文级串行化——同一配置内互斥、跨配置并行，等待锁期间照常响应本配置的暂停/停止。

**战斗流程**:
```
准备阶段 -> 战前检查 -> 选择好友 -> 编队界面 -> 战斗循环 -> 结算判断 -> 连续战斗?
```

### 3.5 设备控制模块 (device/controller.py)

**职责**: 设备连接管理与基础操作

**核心类**: `Device`
- 设备类型管理 (`mumu`, `leidian`, `other`)
- 连接池管理 (`connections`)
- 多设备模式支持

**支持设备类型**:
| 类型 | 控制类 | 说明 |
|------|--------|------|
| mumu | `NemuControl` | 网易 MuMu 模拟器 |
| leidian | `LDControl` | 雷电模拟器 |
| other | `Android` | 通用安卓设备 |

**关键方法**:
- `getDevice(cfg, auto_start)` - 获取或创建设备实例（界面功能路径可禁止自动拉起模拟器）
- `init()` - 初始化设备连接
- `touch(pos, wait)` - 点击操作
- `swipe(p1, p2, duration, steps)` - 滑动操作
- `press(key, wait)` - 按键操作
- `launch()` - 启动游戏
- `isInGame()` - 检查游戏运行状态

### 3.6 图像检测模块 (detect/detector.py)

**职责**: 游戏界面元素检测

**核心类**: `XDetectBase`
- 屏幕截图获取
- 图像模板匹配
- 界面状态识别
- OCR 数值读取

**检测类别**:
- 主界面检测 (`isMenu`)
- 战斗状态检测 (`isTurnBegin`, `isBattleFormation`)
- 对话框检测 (`isDailogue`, `isOption`)
- 网络错误检测 (`isNetworkError`)
- 维护检测 (`isMaintian`)

**图像资源**:
- `IMG` - 通用图像
- `IMG_CN` - 国服特有
- `IMG_JP` - 日服特有
- `REISOU` - 礼装图像
- `GRANDDUEL` - 冠位战图像

### 3.7 内存修改模块 (battle/cheat.py)

**职责**: 游戏内存数据修改

**核心类**: `CheatEngine`
- 基于 `pymem` 的内存操作
- 多区域偏移支持 (CN/JP)

**可修改属性**:
| 属性 | 偏移 | 默认值 |
|------|------|--------|
| ATK (攻击力) | 0x140/0x148 | 8,000,000 |
| HP (血量) | 0x14C/0x154 | 10,000,000 |
| HPUL (血量上限) | 0x150/0x158 | 10,000,000 |
| NPL (NP 值) | 0x16C/0x17C | 0 |

**安全机制**:
- 进程有效性检查 (`is_pymem_valid`)
- 地址清理 (`clean_all_address`)
- 友方单位验证 (`is_ourside`)

### 3.7 任务调度模块 (task/schedule.py)

**职责**: 脚本流程控制

**核心类**: `Schedule`
- 暂停/停止控制
- 延迟执行
- 速度调节
- 多开：每个上下文持有独立实例，全局 `schedule` 为代理对象，任务线程的调用转发到所属上下文，主线程/UI 使用全局实例

**控制方法**:
```python
stop(msg)        # 设置停止标志
checkStop()      # 检查并抛出 ScriptStop
pause()          # 切换暂停状态
setPause(bool)   # 设置暂停状态
sleep(x, part)   # 可中断的休眠
```

### 3.8 OCR 模块 (detect/ocr.py)

**职责**: 文字识别

**核心类**: `Ocr`
- 基于 `rapidocr` 引擎
- 支持 ONNX Runtime
- 多线程安全
- 动态绑定当前上下文设备：多开下各任务使用各自设备的截图与识别结果

**目标位置** (`TargetPos`):
```
1 2 3
4 0 6
7 8 9
```

### 3.9 安卓控制模块 (device/android.py)

**职责**: 通用安卓设备控制

**核心类**: `Android`
- 继承 `DeviceBase`
- 基于 `airtest` 框架
- ADB 连接管理

**功能**:
- 设备枚举 (`enumDevices`)
- 截图 (`screenshot`)
- 点击/滑动 (`touch`, `swipe`)
- 应用管理 (`launch`, `isInGame`)

### 3.10 模拟器管理模块 (emulator_manager/)

**职责**: 模拟器生命周期管理

**子模块**:
| 文件 | 功能 |
|------|------|
| `manager.py` | 统一模拟器管理器：ADB 地址计算、实例扫描、应用管理（`SimulatorManager`/`MuMuManager`/`LDManager`） |
| `simulator_native.py` | 模拟器原生进程操作（启动/停止/等待，子进程输出 utf-8/gbk 容错解码） |
| `bluestacks_module.py` | 蓝叠模拟器支持 |

子进程执行工具已合并入基础层 `common/proc.py`（utf-8/gbk 容错解码统一实现）。

### 3.11 任务上下文模块 (task/context.py)

**职责**: 多开支持的核心，为每个配置维护独立的运行状态

**核心类**: `TaskContext`
- 每个配置对应一个上下文，持有独立的配置快照（`cfg`）、调度器（`schedule`）、
  熔断器（`fuse`）、停止事件（`stop_event`）、设备实例（`device`）、任务管理器与内存修改句柄
- 工作线程通过 `run_in_ctx`/`bind_thread` 绑定上下文；未绑定线程（主线程/UI）
  回退到各自的全局实例，保持单任务时代的行为

**关键函数**:
| 函数 | 功能 |
|------|------|
| `get_or_create_context(name)` | 按配置名获取或创建上下文 |
| `bound_ctx()` / `current_ctx()` | 当前线程绑定的上下文 |
| `current_device()` | 当前上下文的设备实例 |
| `occupied_devices()` / `occupied_pids()` | 已被占用的模拟器 ADB 地址/进程，阻止多配置驱动同一模拟器 |
| `force_stop_all()` | 强制结束所有任务并重置运行时状态（标题栏「强制结束」按钮） |
| `shutdown_all()` | 应用退出时停止并清理所有上下文 |
| `reset_runtime_state()` | 重置设备连接池、MuMu IPC 池、检测缓存等类级运行时状态 |

**代理模式**：`schedule`、`fuse`、`task_manager` 均为代理对象——任务线程内的调用
转发到所属上下文的实例，其余线程使用全局实例，业务代码无需感知多开。

### 3.12 开发调试工具 (devTools/)

| 工具 | 功能 |
|------|------|
| `testGUI.py` + `test_gui/` | 功能测试 GUI（`startTest.bat` 启动）：设备连接、识别测试、自定义方法、代码片段、API 工具、维护工具六个页面，支持模块热重载、实时画面预览与 OCR 识别测试 |
| `update_i18n.py` | 维护多语言翻译：扫描新增条目，把下拉框动态选项注入 .ts 的 `OptionTexts` 上下文 |
| 其他脚本 | 资源/清单生成、模块扫描、多模板匹配、翻译说明（`README_TRANSLATION.md`）等辅助工具 |

---

## 4. 界面层设计

### 4.1 主窗口 (main_window.py)

**核心类**: `MainWindow`
- 继承 `MSFluentWindow` (PyFluentWidgets)
- 自定义标题栏 (`TitleBar`，最大化按钮隐藏，窗口不最大化)

**标题栏按钮**:
- 帮助按钮
- 强制结束所有任务并重置 (`stopAllButton`)
- 计划菜单 (取消/关机/休眠/挂机)

**关闭行为**: 受 `closeToTray` 配置控制，默认拦截关闭并最小化到托盘（首次给提示），退出走托盘菜单；可配置为直接退出。

### 4.2 界面组件

| 界面 | 文件 | 功能 |
|------|------|------|
| 主界面 | `home_interface.py` | 任务启动、状态显示 |
| 设置界面 | `setting_interface.py` | 设备配置、脚本设置 |
| 作弊界面 | `cheat_interface.py` | 内存修改界面 |
| 从者界面 | `alter_interface.py` | 从者信息修改 |
| 日常界面 | `eisyou_interface.py` | 日常任务配置 |

### 4.3 自定义控件（`view/components/`）

| 控件 | 文件 | 功能 |
|------|------|------|
| `ConfigTabBar` / `RightTabBar` | `config_tab_bar.py` | 标题栏配置方案标签栏（多配置切换/新建/重命名/删除，任意页面可用） |
| `DualComboBoxSettingCard` | `combobox_settingcard.py` | 双下拉框设置卡片 |
| `PushSettingCardInt` | `push_settingcard.py` | 整数输入设置卡片（千位分隔显示） |
| `SwitchSettingCard` | `push_settingcard.py` | 开关设置卡片 |
| `AutoStartSettingCard` | `autostart_settingcard.py` | 开机自启卡片（每方案开关与延迟设置） |
| `MultiSelectionComboBox` | `multiselection_combobox.py` | 多选下拉框 |
| `DraggableScrollArea` | `draggable_scroll_area.py` | 可拖动滚动区域（各界面基底） |
| `Info_Bar` / `ProgressBar` / `TaskbarManager` | `info_bar.py` + `task_progress_bar.py` + `taskbar_manager.py` | 信息条提示、按配置任务条（每个运行中的配置一条，自带暂停/结束按钮）与多开任务栏管理器 |
| `ProcessSelectDialog` | `process_select_dialog.py` | 多模拟器进程选择对话框：pymem 附加时存在多个同名进程时弹出，被占用的进程禁选 |
| `LogPanel` | `log_panel.py` | 底部日志坞（VSCode 风格）：收起态即状态栏（错误指示灯+最新一条日志），展开为多 tab 日志窗口（拖拽调高/最大化）；主日志固定页 + 配置页懒创建后台静默累积，未读圆点、日志跟随全自动（上翻暂停/回底恢复） |
| `ErrorChip` / `separator_pen()` | `status_widgets.py` | 任务失败指示灯与 1px 分隔线（明暗主题自适应画笔，日志坞与导航分隔共用） |
| `ImagePreviewWindow` | `image_preview_window.py` | 截图预览工具窗口：替代 cv2.imshow（headless 构建无 highgui）；滚轮缩放/左键平移/右键拾取坐标/S 保存/F 刷新/Esc 关闭，经回调注入与脚本层解耦 |

---

## 5. 配置系统

### 5.1 配置结构

**GUI 配置** (`cfgGUI`):
```python
- currentCfg: 当前配置名称
- autoStart: 开机自启
- autoStartTask: 自启时执行的任务 (none/kidou/daily)
- autoStartCfg: 自启时使用的配置
- autoStartDelay: 自启延迟
- micaEnabled: 云母效果
- closeToTray: 关闭按钮最小化到托盘
- inferenceEngine: OCR 推理引擎 (onnxruntime/openvino)
- dpiScale: DPI 缩放
```

**脚本配置** (`cfg`):
```python
- region: 服务器区域 (CN/JP)
- simulatorType: 模拟器类型
- device: ADB 设备地址
- battleCount: 战斗次数
- eatApple: 吃苹果类型
- reisou: 助战礼装选择
- dailyQuest: 日常任务类型
```

### 5.2 配置文件位置与解析
- 配置根目录 `config_dir`：绝对路径，由 `common/config.py` 向上三级推导（与 main.py 的 chdir 约定对齐，源码/打包布局下一致）——托盘自启/启动器等 cwd 漂移场景不会丢配置
- GUI 配置: `config/gui.json`（qconfig.load）
- 脚本配置: `config/<配置名>/config.json`（多配置方案）
- 设备占用信息：内存态维护（`scripts/task/context.py` 的 `occupied_pids`/`recently_used_pids`，多开防串/弹窗标记使用），不落盘
- CE 地址缓存：`scripts/battle/ce_cache.py` 运行期缓存（按 str(pid) 分桶、锁保护、不持久化，不写入 gui.json）。
- OCR 配置: `../assets/config/config.yaml`

### 5.3 配置访问三轨（多开约束）
| 轨道 | 形式 | 使用场景 |
|------|------|----------|
| `cfgGUI` | 全局 GUI 配置单例 | 界面偏好、自启、主题（无任务语义） |
| `cfg` | 任务配置代理（按当前线程上下文解析到 `ctx.cfg` 快照） | 战斗/检测/设备代码内读取任务配置 |
| `ctx.cfg` | 上下文持有的配置快照（`build_config(name)` 构造） | 任务启动时注入、reload_config 热刷新（mtime 去重） |

规则：任务线程内一律经 `cfg`/`ctx.cfg`（多开各任务独立快照）；模块级函数需要配置时用 `cfg=None` 参数注入模式（`_resolve_ctx().cfg`），不得直连 `cfgGUI` 读任务语义字段。

---

## 6. 信号系统

### 6.1 全局信号 (common/signal.py)

**NotificationEmitter** 提供的信号（任务开始/结束不走红信号——由 `task_service.submitted`/`finished` 承载，taskbar/托盘 tooltip 直接订阅服务信号）:

| 信号 | 参数 | 用途 |
|------|------|------|
| `tray_notify` | (标题, 消息, 类型, 持续时间) | 托盘通知 |
| `tray_notify_for` | (配置名, 标题, 消息, 类型, 持续时间) | 带配置名前缀的托盘通知（多开） |
| `task_error_for` | (配置名, 简述) | 任务异常失败（非主动终止），日志坞错误指示灯 |
| `set_content_for` | (配置名, 内容, callback) | 按配置更新任务条内容（多开） |
| `set_status_for` | (配置名, 状态) | 按配置更新状态（多开） |
| `show_countdown` | (标题, 秒数, 操作类型) | 计划倒计时 Toast（纯展示+取消挂钩；执行本体在 TaskManager 倒计时轮询） |
| `quit_requested` | () | 主窗口关闭退出 → app 共用退出序列 graceful_quit |
| `logText` | (文本, 颜色) | 主页日志输出（彩色） |
| `logSignal` | (消息) | 全局日志 → 日志坞"主日志"页 |
| `logSignalFor` | (配置名, 消息) | 按配置分流日志 → 日志坞配置页 |
| `cheat_end` | (结果) | 作弊结束 |
| `alter_end` | (结果) | 从者修改结束 |
| `fresh_settings` | () | 配置刷新/切换后同步界面 |
| `minimize_to_tray` | () | 关闭拦截/标题栏按钮 → 最小化到托盘（首次给提示） |
| `micaEnableChanged` | (bool) | 云母效果开关 |
| `roleUpdated` | (对象) | TTS 配音表回写后的完整 (角色 → 音色) |
| `ttsPage` | (进度) | eisyou 本节进度（当前页/总页数） |
| `ui_request` | (callback) | 工作线程请求主线程执行回调（如进程选择弹窗、退出投递） |

**上下文感知通知** (`scripts/notify.py`)：脚本侧统一通过 `set_content`/`set_status`/`tray_notify`
发射信号，自动按当前线程所属任务上下文附带配置名并路由到对应的 taskbar/状态卡。

**下拉框选项翻译** (`common/option_texts.py`)：配置存储原始值、显示时经 `tr_option`
查译文（`OptionTexts` 上下文），查不到译文自动返回原文，切换语言不影响已保存配置。

---

## 7. 常量定义

### 7.1 按键映射 (common/const.py)

**KEYMAP**: 键盘按键到屏幕坐标的映射

| 按键 | 坐标 | 功能 |
|------|------|------|
| `1-5` | 指令卡位置 | 选卡 |
| `6-8` | 宝具位置 | 释放宝具 |
| `QWER` | 御主技能 | 释放技能 |
| `ASDFGHJKL` | 从者技能 | 释放技能 |
| ` ` (Space) | (0.962, 0.954) | 下一步/菜单 |
| `K` | (0.626, 0.796) | 确认 |
| `Z` | (0.5, 0.874) | 确认换人/关闭 |

### 7.2 任务类型

```python
TASK_TYPES = {
    "daily":  "日常任务",
    "battle": "开始战斗",
    "main":   "过主线",
    "free":   "清理Free",
    "first":  "首通关卡",
    "kidou":  "启动游戏",
    "planting": "种苹果",
}
```

### 7.3 苹果类型

```python
APPLE = {
    "金苹果": 0,
    "银苹果": 1,
    "蓝苹果": 2,
    "铜苹果": 3,
    "彩苹果": 4
}
```

---

## 8. 日志系统

### 8.1 日志配置

**日志级别**:
- DEBUG: 调试信息
- INFO: 一般信息
- WARNING: 警告
- ERROR: 错误

**日志文件**:
- 全局日志: `logs/log.log`（按天轮转，保留 7 份）
- 多开隔离: 每个配置另有独立日志 `logs/<配置名>/log.log`（按天轮转），主页日志带彩色 `[配置名]` 前缀（ANSI 渲染）
- 调试截图: `logs/Stop_*`、`logs/Fuse_*`、`logs/Screenshot*`（超过 14 天自动清理）
- 掉落记录: `logs/SpecialDrop_*.png`（永久保留）

### 8.2 装饰器

| 装饰器 | 功能 |
|--------|------|
| `@logit(logger, level)` | 自动记录函数调用 |
| `@serialize(lock)` | 线程安全序列化 |
| `@retryOnError` | 错误重试 |

### 8.3 底部日志坞 (LogPanel)

收起态即状态栏（34px 底条）：错误指示灯 + 最新一条日志（ANSI 彩色渲染）+ 开合按钮；
展开后向上生长为完整日志窗口（拖拽条 + tab 头 + 日志页），可拖拽调高、最大化占满页面区。

- 固定"主日志"页显示全部日志（带 `[配置名]` 前缀）；配置页由用户手动打开或点击错误灯跳转，
  未打开也后台静默累积（懒创建）；tab 关闭仅移除显示、缓冲页保留，可再次打开
- 未读标记：tab 已打开但未在查看（或面板收起）时显示 ● 圆点；任务重启自动清除该配置的错误灯
- 日志跟随全自动：用户上翻离开底部 → 暂停跟随，滚回底部 → 自动恢复（追加中的程序滚动忽略）
- 高度全部由 `maximumHeight` 驱动，动画每帧同步页面栈上限，实现面板与页面区无空档互相挤压

---

## 9. 多语言支持

### 9.1 支持语言

| 语言 | 代码 | 文件 |
|------|------|------|
| 简体中文 | zh_CN | `i18n/i18n.zh_CN.ts` |
| 繁体中文 | zh_TW | `i18n/i18n.zh_TW.ts` |
| 英语 | en | `i18n/i18n.en.ts` |
| 日语 | ja_JP | `i18n/i18n.ja_JP.ts` |

### 9.2 翻译加载

```python
translator = QTranslator()
translator.load(f"i18n/i18n.{locale}.qm")
app.installTranslator(translator)
```

---

## 10. 安全与异常处理

### 10.1 全局异常处理

```python
def handle_exception(exc_type, exc_value, exc_traceback):
    if issubclass(exc_type, KeyboardInterrupt):
        sys.exit(0)
    logger.error("未处理的异常: ", exc_info=(exc_type, exc_value, exc_traceback))

sys.excepthook = handle_exception
```

### 10.2 脚本停止异常与停止归一 (task/cancellation.py)

停止状态唯一来源是 `StopToken`（每轮任务新建，`schedule.stop(msg, kind)` 委托 `token.cancel`）；检查点（`schedule.sleep` 等）在取消时抛出：

```python
class ScriptStop(Exception):
    def __init__(self, reason='Unknown Reason', kind=StopKind.GENERIC):
        ...
```

StopKind → 收尾截图矩阵与停止传递矩阵见 §3.2。任务捕获 `ScriptStop` 后按 `kind.screenshot` 决定是否保存现场（`PRECHECK_FAIL` 不带截图）。

### 10.3 熔断机制 (battle/fuse.py)

防止脚本卡死，超时自动暂停。多开下每个上下文持有独立熔断器（`ctx.fuse`），全局 `fuse` 为代理按线程转发；熔断触发 `schedule.stop('Fused', kind=StopKind.FUSED)` 并保存 `logs/Fuse_*.png` 十连拍。主动停止/设备重置/强制结束流程不保存现场截图。

API：`stall_reset(秒)`/`stall_tick()`（战斗关键步喂狗，超时提醒）、`suspend_counting()`/`resume_counting()`（挂机等待等长闲时挂起连续失败计数，防误熔断）。

---

## 11. 依赖库

### 11.1 核心依赖

| 库名 | 版本 | 用途 |
|------|------|------|
| PySide6 | <=6.10.0 | GUI 框架 |
| qfluentwidgets | 1.11.2 | fluent 风格组件 |
| airtest | fork 固定 commit | 安卓设备控制（传递引入 cv2/numpy/psutil） |
| rapidocr | >=3.9.2 | OCR 文字识别 |
| pymem | >=1.14.0 | Windows 内存操作 |
| onnxruntime / openvino | - | OCR 推理引擎（二选一，可在设置中切换） |
| edge-tts | >=7.2.7 | 剧情语音朗读 |

### 11.2 开发依赖

- pyqttoast-enhanced: Toast 通知
- nuitka: 打包编译（build 组）
- jupyter / py-spy / qrcode: 开发调试工具

---

## 12. 文件结构

```
MoonCancer/
├── main.py              # 程序入口
├── app.py                     # 应用层：TrayApp 托盘/启动/退出编排，UI 回调注入
├── test.py                    # 测试文件
├── testFunction.ipynb         # Jupyter 测试
├── common/                    # 基础设施层（禁止依赖 scripts/view）
│   ├── config.py             # 配置管理
│   ├── signal.py             # 全局信号
│   ├── hooks.py              # 运行时钩子（context 注入点，common 层能力反转）
│   ├── const.py              # 常量/枚举定义（按键映射、任务类型等）
│   ├── logger.py             # 日志系统（文件/终端/Qt 信号三分发，上下文标签）
│   ├── proc.py               # 子进程安全执行工具（utf-8→gbk 容错解码）
│   ├── paths.py              # 路径/编码小工具
│   ├── single_instance.py    # 打包版单实例互斥与唤起
│   ├── option_texts.py       # 下拉框选项显示翻译
│   ├── image.py              # 图像资源
│   └── style_sheet.py        # 样式定义
├── resource/                  # 界面资源与生成物
│   ├── resource.py           # pyside6-rcc 生成物（resource.qrc 编译，勿手改）
│   ├── resource.qrc          # 资源清单源文件
│   ├── i18n/                 # i18n.zh_CN.ts / zh_TW.ts / en.ts / ja_JP.ts
│   ├── qss/                  # dark/ light/ 界面样式
│   └── imagesUI/             # 界面图片
├── scripts/                   # 业务逻辑层
│   ├── notify.py             # 上下文感知通知辅助（含跨线程 ui_call）
│   ├── update.py             # 更新检查（UI 弹窗/进度条由 app 层注入）
│   ├── device/               # 设备控制
│   │   ├── base.py           # 设备基类与模拟器启动
│   │   ├── controller.py     # 统一设备控制器（后端选择/复用）
│   │   ├── android.py        # 通用 ADB 控制（airtest）
│   │   ├── nemu.py           # MuMu 控制（Nemu IPC 高速截图）
│   │   └── ld_opengl.py      # 雷电控制（LDOpenGL）
│   ├── battle/               # 战斗与内存
│   │   ├── core.py           # 核心战斗流程（Battle/Main/FreeQuest/FirstPass、导航与日常）
│   │   ├── runtime.py        # 任务生命周期：设备初始化/守护/启动重启/任务入口 + 上下文解析
│   │   ├── cheat.py          # 内存修改（pymem 特征码扫描）
│   │   ├── ce_cache.py       # CE 地址运行期缓存（按 pid 分桶，不进 gui.json）
│   │   ├── fuse.py           # 连续失败熔断（suspend/resume 计数 + stall 喂狗）
│   │   └── retry.py          # 设备后端通用重试装饰器工厂（nemu/ld_opengl 共用）
│   ├── detect/               # 图像识别
│   │   ├── detector.py       # 检测基类与界面检测入口
│   │   ├── regions.py        # ScreenKnowledgeMixin：各界面区域知识方法
│   │   ├── _support.py       # coroutine/validate/retry_on_error 共享装饰器
│   │   └── ocr.py            # OCR 引擎（rapidocr，双检锁单例）
│   ├── task/                 # 任务编排
│   │   ├── service.py        # 统一任务服务 TaskService（唯一编排入口）
│   │   ├── cancellation.py   # StopToken/StopKind/ScriptStop（停止归一）
│   │   ├── context.py        # 任务上下文（多开核心）
│   │   ├── manager.py        # 任务管理与计划执行（倒计时可取消）
│   │   └── schedule.py       # 任务调度（停止委托 token）
│   ├── voice/                # 剧情朗读
│   │   ├── tts.py            # 语音播报编排
│   │   ├── engine.py         # 整节预合成队列与播放
│   │   ├── roles.py          # 语音角色表
│   │   ├── atlas.py          # Atlas Academy 文本源（API+缓存）
│   │   ├── script_parser.py  # 剧本 txt → 页序列/字符流/角色表
│   │   └── aligner.py        # OCR 页与剧本页对齐状态机
│   └── emulator_manager/     # 模拟器管理（扫描/ADB 地址/应用管理）
│       ├── manager.py
│       ├── simulator_native.py
│       └── bluestacks_module.py
└── view/                      # 界面层
    ├── main_window.py        # 主窗口
    ├── home_interface.py     # 主界面
    ├── setting_interface.py  # 设置界面
    ├── cheat_interface.py    # 作弊界面
    ├── alter_interface.py    # 从者界面
    ├── eisyou_interface.py   # 日常界面
    └── components/           # 自定义控件（任务条 taskbar_manager、任务进度条
                              #  task_progress_bar、Toast 预设 toast_presets、设置卡片、
                              #  日志坞、状态栏、截图预览、info_bar 提示等）

config/                        # 运行时配置（gui.json + 各配置方案目录，程序生成）
assets/                        # 模板图/OCR 配置/静态二进制（清单经 Updater 同步）

devTools/                      # 开发工具（不随程序发布）
├── testGUI.py + test_gui/     # 功能测试 GUI（startTest.bat 启动）
├── update_i18n.py             # 翻译条目扫描与选项注入
├── generate_resource.py       # resource.qrc 生成与 rcc 编译
└── ...                        # 清单生成等辅助脚本
```

---

## 13. 运行流程

### 13.1 启动流程

```
1. 设置工作目录
2. 注册全局异常处理
3. 解析命令行参数
4. 解析并设置启动配置
5. 初始化 QApplication（setQuitOnLastWindowClosed(False)：退出只走 graceful_quit）
6. 加载翻译文件
7. 初始化图像资源
8. 创建主窗口（更新弹窗/进度条/任务确认框的父级就绪，消除"窗口未建"分支）
9. 注入 UI 回调（task_service.register_ui / register_update_ui / 进程选择弹窗）
10. 资源同步检查（manifest 缺失时自动补齐，更新完成后刷新检测模板）
11. OCR 引擎初始化（失败不阻塞启动，首次使用时自动重试）
12. 显示窗口/最小化到托盘
13. 执行自动任务（窗口就绪后事件循环首拍启动）
```

### 13.2 战斗流程

```
1. init() - 初始化设备和配置
2. prepare() - 准备战斗参数
3. 主循环:
   a. 检测主界面 -> 开始新战斗
   b. 战前检查 (PrewarInspection)
   c. 选择好友 (chooseFriend)
   d. 编队界面 (formation)
   e. 战斗过程 (battleProc)
   f. 结算判断 (continuousBattle)
   g. 更新战斗结果
4. 任务完成，执行计划 (关机/休眠/挂机)
```

### 13.3 多开运行与退出流程

**多开运行**：每个配置启动任务时创建独立 `TaskContext`（配置快照 + 调度器 + 熔断器 +
任务管理器 + 设备），任务线程绑定上下文运行；同一配置串行，跨配置并行。
已被占用的模拟器 ADB 地址/模拟器进程不允许其他配置再次驱动。

**退出流程**：退出序列唯一（`app.graceful_quit`），托盘退出与主窗口 X 关闭共用——

```
托盘"退出"或主窗口关闭（closeToTray 开启时默认最小化到托盘，退出走托盘菜单）
-> 隐藏界面（托盘路径） / signal.quit_requested（X 关闭路径）
-> graceful_quit：后台线程 shutdown_all 停止并清理所有任务上下文
   （含设备连接与 pymem 句柄，finally 保证退出派发）
-> 回到主线程退出事件循环
```

### 13.4 任务触发链（4 层）

```
UI 触发方（home/cheat/alter/eisyou/setting/main_window）
  └─ task_service.submit(TaskRequest(task=…, config_name=…, …))   ← 唯一入口
      └─ TaskService._run_task（任务线程：drain→new_token→init→guardian→…→cancel）
          └─ TaskManager.execute（簿记+HALT 循环+计划收尾）
              └─ core.X / Battle（战斗流程）
```

约束：view 层不 spawn 任务线程、不直接构造 TaskManager；任务条/进度条/托盘 tooltip
只订阅 task_service.submitted/finished 与 *_for 信号渲染。确认框/警告条经
task_service.register_ui 注入（scripts 层不反向依赖 view）。

---

## 14. 开发规范

### 14.1 代码风格
- 遵循 PEP 8
- 使用类型注解
- 函数文档字符串

### 14.2 命名规范
- 类名: PascalCase
- 函数/变量: snake_case
- 常量: UPPER_CASE
- 私有成员: _prefix

### 14.3 注释规范
- 模块级文档字符串
- 类/方法文档字符串
- 关键逻辑行注释

---

## 15. 注意事项

1. **安全性**: 内存修改功能仅用于单机游戏，请勿用于在线竞技
2. **合规性**: 使用自动化工具可能违反游戏服务条款
3. **稳定性**: 图像识别受分辨率、游戏更新影响
4. **兼容性**: 不同模拟器需要不同的控制方式
5. **权限**: 内存修改需要管理员权限

---

## 16. 剧情朗读模块设计（Atlas Academy 文本对齐方案）

> 状态：已实施；数据源端点均已实测验证。

### 16.1 背景与目标

现有朗读链路（eisyou 界面与过主线 `skip_plot` 共用 `tts.PlotReader`）完全依赖 OCR：

1. 名牌区 OCR 错误 → 角色名错误，`get_or_assign_voice` 模糊匹配失败后**随机分配音色**，同一角色被拆成多个随机音色的"新角色"；
2. 正文 OCR 错字 → 朗读错字；
3. edge-tts 逐句实时合成（网络往返数百 ms～秒级），每句播放前均有等待。

目标：**OCR 降级为定位器，文本与说话人名改由 Atlas Academy 权威数据提供**。

- 用 OCR 文本自动判定当前剧本；一次无法唯一确定时多攒几页再判定；
- 锁定后取得整本剧本的「说话人 + 正文 + 语音标记 + 选项」序列；
- 出场角色预填配音表（使用真实角色名）；
- 锁定确认后后台预合成**整节**语音并持久化（对应表 + 音频），重看/跨会话直接复用；
- 用户手动连点快进后自动扩窗重对齐，跳过多句直接续上；
- 官方语音完全不做处理：相关场景基本遇不到，当作不存在，全部文本照常 TTS；
- 网络/数据不可用时整体回退现有纯 OCR 行为，功能不劣于现状。

### 16.2 数据源（Atlas Academy API）

Base：`https://api.atlasacademy.io`（v6 API），静态资源 `https://static.atlasacademy.io/{region}/...`。区域映射：`cfg.region`（任务上下文配置，主线程回退 UI 配置；`CN`/`JP`）即 Atlas region 字符串，直接透传（与 detector 区域选择同链路）。

| 用途 | 端点 | 说明 |
|---|---|---|
| 剧本全文检索 | `GET /nice/{region}/script/search?query={文本}&limit=` | 服务端全文索引，返回 `[{scriptId, score, snippets}]`，用于 OCR 文本反查剧本 |
| 剧本元数据 | `GET /nice/{region}/script/{scriptId}` | 返回剧本 txt 静态 URL、`scriptSizeBytes` |
| 剧本原文 | `https://static.atlasacademy.io/{region}/Script/.../{scriptId}.txt` | URL 一律取自 API 返回值，勿自行拼接 |
| 任务索引 | `GET /export/{region}/nice_war.json`（war→spots→quests，JP ~24MB，日缓存只存展平结果） | 关卡标题直连锁定（§16.5.5，线上无 quests 导出） |

不使用：从者语音端点不存在（`svt_voice` 404）。

CN 区覆盖：主线至奏章Ⅳ，简中文本完整；活动内容约滞后一年，新活动可能检索不到（→走降级）。

剧本 txt 为纯文本游戏脚本，说话人名已解析：

```
[charaSet A 8001000 1 玛修]      # 出场角色：代号→charaGraph→显示名
＠玛修                           # 说话人行
敌方全灭。[r]辛苦了。[k]          # 正文；[r]=换行，[k]=等点击（分页点）
[tVoice ValVoice_100100 0_V010]  # 语音标记（本方案不处理，与其他标记同样忽略）
？1：……圣杯的可能性较高？         # 选项分支，？！结束
```

### 16.3 模块划分与数据流

```
OCR(名牌+正文) → PlotReader.detectDialogue（改造：翻页/监控逻辑不变）
                    │
                    ▼
        aligner（状态机：UNLOCKED ⇄ LOCKED）
           │ 检索（仅 UNLOCKED，限速）        │ 行对齐（LOCKED，纯本地）
           ▼                                ▼
        atlas ──缓存──► ../cache/{region}/    script_parser
        （search、txt 下载，            ▲            （txt → 页序列/字符流/角色表）
         节流 + 熔断）                  └────────────┘
                    │
                    ▼
        engine（roles 定音色 → 整节预合成 → edge-tts → 持久化缓存 → 字节就绪）
                    │
                    ▼
        signal.logText（权威文本入对话记录）/ ttsPage（本节进度）/ 运行状态走 logger（仅底部日志）
```

- `voice/atlas.py`：API 封装 + 本地缓存 + 失败熔断
- `voice/script_parser.py`：剧本 txt → 页序列 / 字符流 / 出场角色表
- `voice/aligner.py`：未锁定/已锁定状态机，OCR 页 → 剧本页定位
- `voice/engine.py`：整节预合成队列 + 播放 + 持久化缓存
- `voice/roles.py`：语音角色分配表（内置表存于 assets/config/voice_roles.json，运行时按配置合并自定义）

### 16.4 剧本解析器

对齐单位是「字符流」而非「页」（理由见 16.5），页只是字符流上的区间标注：

```python
@dataclass
class Page:
    index: int          # 页序号
    speaker: str        # 权威说话人名；无名标记映射为「旁白」
    text: str           # 本页正文（[r]→换行，标记剥离）
    is_option: bool     # ？n：选项页

# 解析结果
pages: List[Page]              # Page 另含 block/bi/next（所属选项块 / 块内序号 / 分支正文起始页）
characters: List[str]          # charaSet 去重，供配音预分配
blocks: List[OptionBlock]      # 选项块（v7）：id / opts（各选项页序号）/ after（汇合页）/ bodies（各分支正文 [起,止)）
next_script_id: str            # 同 quest 顺序下一本（跨本续建/切换）
stream: str                    # 全部页正文归一化后顺序拼接
spans: List[Tuple[int, int]]   # 每页在 stream 中的 [start, end)
```

| 标记 | 处理 |
|---|---|
| `＠xxx` | 说话人行 |
| `[r]` | → `\n` |
| `[k]` | 分页点，之前文本为完整一页 |
| `？n：` / `？！` | 选项页 / 选项块结束 |
| `[charaSet ...]` | 出场角色表 |
| `[bgm]` `[se]` `[scene]` `[charaFace]` `[tVoice]` 等 | 忽略（含语音标记，本方案不处理） |
| 未知 `[x]` | 剥离 + debug 日志（保留 raw 便于排查） |

- 无名/玩家名说话人映射为「旁白」，玩家名占位待实测补充；
- 单剧本几 KB～几十 KB，解析 <10ms，锁定时同步执行即可。

### 16.5 对齐器（状态机）

```
UNLOCKED ──攒≥2页 OCR 且检索+验证通过──► LOCKED(scriptId, cursor)
    ▲                                          │
    │     失配 → 扩窗重对齐（cursor 前向 → 剩余 → 全剧本，命中即跳转 cursor）
    └────────────── 全剧本仍无命中 ─────────────┘
```

**按字符流对齐的原因**：游戏文本框在 `[k]` 翻页时清空还是滚动累积未经实测确认，OCR 读到的是「文本框可见部分」，可能只是半页。全部台词拼成归一化字符流后做局部匹配，匹配窗口落在哪页就定位到哪页——对两种显示行为都稳健，且天然兼容 OCR 读半页/串页。

**LOCKED 行对齐（零网络）**：

1. 归一化：去全部空白；失配时启用第二档（去标点）；
2. 从 **cursor+1 页**起在 stream 的 `LOOKAHEAD=1500` 字符窗口内滑动，取 `difflib.SequenceMatcher.ratio()` 最大窗口——同文本连续页（角色轮替复述）也能正确推进；同屏重 OCR 由朗读层 `peekSamePage`（页级判断）拦截，不会进入对齐；
3. `ratio ≥ 0.6` 接受，cursor 推进至窗口终点对应页；OCR 名牌作第二评分信号（权重低，名牌本身也常错）；
4. 失配升级：先按第二档归一化重试；仍失配则**扩窗重对齐**——搜索范围从 cursor 前向 1500 字逐步扩大到本剧本剩余、直至全剧本（覆盖用户手动连点快进多页的场景），命中即跳转 cursor，并触发整节预合成续建（16.6）；
5. 全剧本扩窗仍无命中（战斗/插播离开剧情框等）→ 连续 3 页失配后回 UNLOCKED（容忍个别 OCR 乱码页），期间走 OCR 降级朗读（无感）；
6. 选项页不入对齐器（多行拼接与单页字符流错配，会把整板读成单条错误权威页）：选项面板由朗读层 `detectOption` 处理——整带仅 OCR 一次，OCR 行框按**高亮条纵向中心**几何筛选（`optionBars` 与 `isOption` 同模板，每帧只匹配一次；条外杂字直接丢弃）；无条/无 OCR 行/几何 0 行/纯标点空行均直接确认点击、不朗读。锁定时优先**剧本权威选项页**（`current_block()`：cursor 后最近选项块；OCR 行与权威页文本比对，命中即读权威文本并登记分支跳转），对不上或未锁定降级为 OCR 原文现场朗读，不再「不读不点」卡住；点击固定两次短按（首次可能落在动画期被吃掉），点击后 `begin_branch` 按「第几条」乐观跳转该分支首句并登记全部分支起点，下一屏 `_resolve_pending` 验证；末块无正文则主动切入下一本。

**UNLOCKED 锁定**：

1. 每页 OCR 进滚动缓冲（≤3 页），朗读不受影响（OCR 原文直接 TTS）；
2. 缓冲中有 ≥6 字文本时限速发起 `script/search`（正文最长句、名牌两路查询，本地按 score + 本地相似度重排；每 2 页最多 1 次，全局 1 req/s）——**检索与候选下载在后台 worker 执行，feed 仅做本地操作即时返回，朗读循环永不等待网络**，锁定在后台落地、下一页起自动切权威文本；
3. 候选 scriptId 下载解析后，用缓冲全部页做验证：**≥2 页 ratio 达标且页序单调递增**才锁定（防短句/惯用句歧义）；
4. 仍歧义则不锁定，等下一页再试；
5. **战斗/插播后秒重锁**：锁定剧本的元数据含同 quest 相邻剧本（`phaseScripts`），锁定时顺带把邻居剧本预解析入对应表；剧情框重现时先在邻居集合内本地验证，命中即重新锁定，无需重新全库检索；
6. 关卡标题直连（已实现，命中信息全量输出：识别标题、命中《任务名》、scriptId 逐条进日志）：**仅过主线**进入关卡阶段（PrewarInspection AP 锚点）OCR 关卡入口弹窗标题；eisyou 手动听书不触发（`getQuestTitle`，区域常量 `QUEST_TITLE_RECT`，活动弹窗真截图实测校准）→ **自 `nice_war.json` 展平任务索引**（线上无 quests 导出文件，审查实测 404；war→spots→quests，日缓存只存展平结果）→ 任务名模糊匹配 → 候选剧本后台预解析入 hint；feed 验证 **hint 优先于邻居/检索**，命中即锁定，免全库检索；索引/下载失败静默走检索兜底。过主线场景已落地：`PrewarInspection` 在 **AP 识别成功**（弹窗在屏锚点）触发进关钩子 `onQuestEntered()`——Battle 空实现，**Main 覆写**（读标题 + 每关重置去重/提示状态；跳过剧情模式自动跳过；FreeQuest/FirstPass 经继承同样生效）。

### 16.6 语音引擎（整节预合成与持久化缓存）

- **整节预合成**：锁定确认（含扩窗跳转后的重确认）后，常驻 worker 线程（§16.10 预合成 worker，逐项 asyncio.run 合成）自确认页下一页起顺序合成剩余页；遇选项块先把该块**全部选项文本**入队再停（分支正文未定不入队；分支确认后由跳转触发的重确认续建所选分支，未走分支跳过）；当前本无选项块阻断地入队完毕时，**主动跨本续建**下一本第 0 页起的路径（只前进一本，不递归）；朗读循环照常推进，两者互不阻塞；
- **播放**：优先取内存/磁盘缓存命中项（零等待）；未命中（高速跳页后的首句等）同步合成并回填；
- **持久化对应表**：每个剧本一份清单 `../cache/{region}/scripts/{scriptId}.json`（region、**性别分支**、`scriptSizeBytes`、pages[说话人/正文]、相邻剧本 id）；所有配置档共用同一份缓存；清单版本 v7（含选项块结构 blocks/Page.block·bi·next），全文正文的**全角字母/数字已转半角**（标点/假名不动），性别或版本与当前不符即判不新鲜并重解析（仅重解析一次，之后走缓存）；页 → 音频由确定性 key 推导，加载清单 + 扫描音频目录即恢复完整对应关系；
- **音频缓存**：key = `sha1(voice|rate|归一化text)`，存 `../cache/tts/{region}/{key}.mp3`；语速在合成期生效（入队即定，改语速自然 miss 重合成），音量不进 key（播放期统一增益，改音量不失效）；音色进 key，改音色即 miss 重合成；剧本 txt immutable 永久缓存，`scriptSizeBytes` 变化即失效；
- **打断**：沿用 `eisyouStop` / `sd.stop` 语义；置位时 worker 停止合成、丢弃队列；
- **UNLOCKED 期间**：OCR 原文直接 TTS（=现状，逐句合成）。

### 16.7 PlotReader 改造与配音表

```python
def readDialogue(self):
    if 选项在屏: detectOption(); touch 选项
    if 对话框在屏:
        detectDialogue()      # 见下
        touch 翻页
        waitTextChange()      # 等切句+打字机稳定（对话框菱形标志消失→重现；超时锁定态置 force）

def detectDialogue(self):
    name, text = ocr()
    if not forced and aligner.peekSamePage(text):   # 锁定同屏（页级判断）→ 跳过
        return
    key = ('O', 角色, 归一化文本)                     # 未锁定键：角色+文本（不同角色同台词都读）
    if key == lastKey and not forced:                # 同句同角色 → 跳过（不重复喂对齐器）
        return
    res = aligner.feed(name, text)                   # 状态机推进（持锁仅本地：检索后台化；末页跨本取剧本在锁外）
    if res.locked:
        key = ('P', res.scriptId, res.page.index)    # 锁定键=页（同文本连页/不同角色同台词都读）
        ...
        if res.lockedNow or res.jumped: engine.ensureSection(...)   # 后台续建整节缓存
        audio = engine.getAudio(...)                 # 缓存/预合成命中即播
        aligner.markPageRead(...)                    # 已读基准（peek 用）
    else:
        现状路径（OCR 文本逐句合成，不入缓存）   # 避免误识文本污染持久缓存
    play(audio); lastKey = key
```

- **配音表**：`_prefill_roles` 与播放端共用同一 resolver，解析结果**只补缺回写 `gui.json`**（key 已存在则一律保留原值，含空值/非法值），朗读路径确定单个角色音色即即时补写（不攒批；删行后下次解析立刻补回）。音色键**双层校验**：内置表装载期过滤不在合法音色集的条目（启动日志告警），运行期非法键（gui.json 手填等）回落默认音色且**不落盘**。优先级：UI 配音表（原始 key 精确）→ 内置表 `assets/config/voice_roles.json`（canonical/别名/标签，只读随 assets 分发）→ 进程内 `_voice_assign` → 表外 `sha1(canonical) % 音色数` 确定性兜底。角色名先经 NFKC/去空白/剥 `X：`/去 `_cutin`、演出用、尾数字等归一化，不剥括号；合称（如 `戈尔德鲁夫＆工作人员`）取第一个角色音色；UNLOCKED 时仍先经**本地角色名库**纠错（charaSet 累积持久化 `characters.json`）。写回后下次启动 UI 精确命中优先级最高，内置表更新不会覆盖用户已有值。
- **重复朗读防护（严格点一句读一句）**：触摸翻页后 `_waitTextChange` 等待正文**切句且打字机稳定**（以右下角**对话框菱形标志**为准：触摸后本页标志消失、新一页文字打完后再现，标志重现后仅做一次正文 OCR；超时 8s，锁定态超时置 `force` 自愈——`force_step` 盲进一页不做匹配，若触摸实际未生效，下一屏由 peek 同屏判断纠回、不重复朗读）；识别后三级去重：锁定同屏（`peekSamePage` 页级判断）→ 未锁定同句同角色（键含说话人，**不同角色同台词都要读**）→ 锁定同页（页号键）；命中去重跳过朗读与对齐喂入、0.3s 后由循环翻页。

### 16.8 缓存与网络策略

| 项 | 策略 |
|---|---|
| `basic_war.json` | 启动后台刷新，每日一次 |
| 对应表清单 | `../cache/{region}/scripts/{scriptId}.json`，锁定时优先读盘（免下载免解析） |
| 剧本 txt | 按需下载、永久缓存（immutable），解析后并入清单 |
| TTS mp3 | `../cache/tts/{region}/{key}.mp3`，按需合成、永久缓存，整节预合成批量填充；TTS 缓存不读取 `config/atlas_cache/.../tts` 路径 |
| 持久化 | 磁盘为唯一事实源，跨会话/跨配置（多开）复用；内存仅作热缓存 |
| 请求节流 | 全局 1 req/s；search 连续失败 3 次 → 熔断进纯 OCR 模式，10min 后重试 |
| 缓存目录 | 剧本/清单 `../cache/{region}/`（`config_dir` 同级 `cache` 下，所有配置档共用、不带配置名层级，`MC_ATLAS_CACHE` 可覆盖）；TTS 音频 `../cache/tts/{region}/`（`MC_TTS_CACHE` 可覆盖 `cache/tts` 基目录，区域目录直接挂其下，与 `MC_ATLAS_CACHE` 同构；`/cache/` 已入 `.gitignore`）；eisyou 界面「清理缓存」按钮（磁盘 mp3 + 内存热缓存，进行中的合成至多回填一个文件） |

### 16.9 配置项（`common/config.py` → GUIConfig TTS 组）

| 键 | 默认 | 说明 |
|---|---|---|
| `AtlasEnabled` | True | 总开关，False 完全走现状 |

### 16.10 线程与多开

- 对齐器/语音引擎随 `PlotReader` 单例持有（与现状一致）；`eisyouStop` 全局事件的多开影响保持现状（`voice/tts.py` 已有注释，另行拆分，不在本设计内）；
- 网络（edge-tts、剧本下载）只发生在检索 worker、预合成 worker 与朗读线程；`requests` 仅检索 worker 与清单取用（清单优先磁盘缓存；`feed` 末页跨本预取在**锁外**进行，对齐器持锁仅本地操作），不进 UI 线程。

### 16.11 风险与对策

| 风险 | 对策 |
|---|---|
| 短句/惯用句检索歧义 | 锁定需 ≥2 页单调证据；不冒险锁定，仅延迟 |
| 文本框滚动/半页 OCR | 字符流滑窗对齐，不依赖页边界 |
| OCR 错字 | ratio≥0.6 容错 + 两档归一化；锁定后局部窗口小，容错更稳 |
| 未知脚本标记/玩家名占位 | 剥离+日志；解析器保留 raw，实测后补充规则 |
| CN 活动数据滞后/检索无结果 | 自动降级纯 OCR（现状路径），不打断朗读 |
| 手动连点/长距快进 | 扩窗重对齐（前向→剩余→全剧本）+ 整节缓存命中，直接续上 |
| 整节预合成请求量大（百句级） | worker 串行小间隔后台执行，不阻塞朗读；缓存持久化后仅首次产生 |
| edge-tts 失败 | 沿用现有 3 次重试；预合成队列减速 |
| 脚本内容随版本更新 | `scriptSizeBytes` 校验清单与缓存有效性；清单版本（v7）或性别分支与当前不符即重解析 |

### 16.12 实施计划

| 阶段 | 内容 | 验收 |
|---|---|---|
| P1 数据层 | `atlas` + `script_parser` + 缓存 | 单测：0100010320（JP/CN）解析、检索、缓存命中 |
| P2 对齐接入 | `aligner` + `PlotReader` 改造（文本替换 + 真实名匹配） | 真机听主线：名字全对、锁定 ≤3 页 |
| P3 预合成与持久化 | `engine` + 对应表清单 + 整节预合成 | 锁定后整节后台合成；跳过多页直接续上；重启程序后缓存直接命中 |
| P4 增强 | 全部落地：标题直连锁定（过主线 PrewarInspection AP 锚点）、配音表预分配（内置 `voice_roles.json` + 确定性兜底 + 只补缺回写 gui，回写后即时刷新界面）、状态区实时显示本节进度（`ttsPage`，`当前页/总页数 页`，未锁定 `--/-- 页`）、运行状态走 logger（仅底部日志）、本地角色名库、清理缓存按钮、自定义御主名（`TTS.MasterName`）、剧本性别分支（`TTS.Gender`，v7 清单 + 全角字母数字转半角） | 开听即免检索锁定，状态区实时可见当前页（见 §16.5.5/§16.7） |


