# MoonCancer 开放接口契约（/v1）

> 事实基线：当前源码实现，关键事实标注 `源:` 锚点
> 配套：《ai-integration-design.md》§7 的展开与权威化；两者冲突以本文档为准
> 约定：`{port}` 为实际监听端口；本文档中的 JSON 示例字段即契约字段，未列出者不承诺

---

## 1. 总则

### 1.1 基址与生命周期

- 基址：`http://127.0.0.1:{port}/v1`，仅绑定回环地址，不对外网暴露
- 生命周期绑定**应用进程**而非窗口：最小化到托盘期间接口照常可用
- 接口开关 `apiEnable` 默认关闭；首次开启时生成 `config/api.json`（多令牌）：

```json
{
  "port": 18765,
  "tokens": [
    { "name": "default", "token": "<48位随机hex>" },
    { "name": "pet",     "token": "<48位随机hex>" }
  ]
}
```

- **每客户端一个令牌，任何有效令牌拥有全部接口权限**——权限细分（只读/可写等）由插件/调用方自行控制；手工增删直接编辑本文件（mtime 缓存，改完立即生效、无需重启）；兼容读取单令牌格式（视为 `default`），下次写入时自动迁移；`scopes` 字段忽略不报错

- 端口默认 `18765`，可用 `--port` CLI 参数覆盖
- 版本前缀 `/v1`：不兼容变更升 `/v2`，`/v1` 至少保留一个大版本周期

### 1.2 鉴权

- 除 `GET /v1/status` 外，所有请求携带 `Authorization: Bearer <token>`；无效返回 `401`
- 任何有效令牌拥有全部接口权限（§2）；权限细分由插件/调用方自行控制
- 设置页"重新生成"仅轮换**主令牌**（首条目），其余客户端令牌保留；轮换后旧主令牌立即失效

### 1.3 数据约定

| 项 | 约定 |
|---|---|
| 时间戳 | Unix 秒（浮点，允许小数） |
| 坐标 | 相对坐标 `[x, y]`，取值 0~1，与脚本内部一致（源: detector.py 归一 1280×720） |
| 区域矩形 | `[x1, y1, x2, y2]` 相对坐标 |
| `cfg` 参数 | 配置方案名；**省略时取当前 UI 选中配置**（源: config.py `GUIConfig.currentCfg`） |
| 编码 | JSON UTF-8；截图/模板端点为 `image/png` |

### 1.4 错误模型

统一错误体：

```json
{ "error": { "code": "TASK_RUNNING", "message": "任务运行中…", "detail": { "cfg": "默认" } } }
```

| HTTP | code | 场景 |
|---|---|---|
| 400 | `VALIDATION` | 参数缺失/格式错误 |
| 401 | `UNAUTHORIZED` | token 缺失/无效 |
| 404 | `NOT_FOUND` | 方案/谓词/模板/截图不存在 |
| 409 | `TASK_RUNNING` | task/start 幂等拒绝（源: TaskService.submit 同配置运行中拒绝）；**状态门**拒绝（act/*、cheat/*、battle/* 任务运行中未暂停） |
| 409 | `DEVICE_NOT_READY` | 该配置无可用设备连接（截图/动作/战斗状态类端点） |
| 410 | `EVENTS_TRUNCATED` | 事件游标超出环形缓冲（detail.oldest_seq 给出最旧可用序号） |
| 501 | `NOT_IMPLEMENTED` | 契约已定义、尚未实现的端点 |
| 500 | `INTERNAL` | 内部异常（message 含摘要，详细进日志） |

### 1.5 幂等性

- `POST /v1/task/start`：幂等拒绝（运行中 → `409 TASK_RUNNING`），与 UI 重复点击行为一致
- `POST /v1/task/pause` / `POST /v1/task/resume`：重复调用幂等返回（`already=true`）
- 动作类端点（act/*、battle/*）**不幂等**，重试需自行去重

---

## 2. 令牌权限

本接口不划分 scope：任何有效令牌拥有全部端点权限（§1.2）。

- 若需要"只读客户端 / 只让某个插件改配置"等差异，由调用方或插件层自行控制——API 层不拦截
- 内置恢复 agent 不走 HTTP：进程内调用注册表
- `GET /v1/status` 不要求鉴权（就绪探测用）
- 唯一的授权边界是令牌本身：无令牌或令牌无效 → `401 UNAUTHORIZED`

---

## 3. 端点

### 3.1 GET /v1/status

就绪探测与全局状态。无鉴权（不含敏感数据；启动接力轮询用）。

```json
{
  "version": "3.0.0",            // 源: common/const.py __semver__
  "ready": true,
  "api": { "port": 18765 },
  "current_cfg": "默认",
  "last_event_seq": 1042,
  "configs": [
    {
      "name": "默认",
      "running": false,           // 源: TaskContext.is_running（任务线程存活）
      "task": "battle",           // 当前/最近任务，TaskType 值；无则 null
      "status": "idle",           // TaskStatus 枚举（附录 B）
      "paused": false,            // 源: Schedule._pauseFlag
      "region": "CN",
      "fuse": { "value": 0, "max": 300, "suspended": false },  // 源: fuse.py 默认 fv=300
      "device": {
        "connected": true, "simulator_type": "mumu",
        "emulator": { "running": true, "checked_by": "instance" },
        "process": { "pid": 1234, "create_time": 1763608800, "resolved_by": "pre_registered" }
      }
    }
  ]
}
```

`device` 的进程视角字段：

- `emulator`：`{running, checked_by}`——该配置绑定的**模拟器实例**是否在运行。MuMu/雷电按实例号查询（`checked_by: "instance"`，多开实例共享进程名、按名匹配会误判），其余按 `vm_process_name` 进程名匹配（`"name"`）；探测为 MuMuManager/LDManager 子进程调用，结果 5 秒 TTL 缓存；`running: null` = 探测失败（如实报未知）。
- `process`：该配置**已附加/预登记**的模拟器进程 `{pid, create_time, resolved_by}`（多开分辨）。`resolved_by` 为 `ce_pid` 的来源：`pre_registered`（device/connect pid 预登记）/ `cmdline` / `adb_port`（按配置绑定的实例解析的两条依据，§3.26）/ `sticky`（沿用上次附加的进程）/ `auto`（单候选或唯一空闲直选）/ `dialog`（人工弹窗选择）/ `attach`（附加完成缺省）；进程已退出或名字与 `vm_process_name` 不符 → `null`（陈旧附加如实报空，读端不清状态）。
- `candidates`：仅当 `process` 为 `null` 且同名进程**多于一个**时携带 `[{pid, start, owner, last_used, enabled}]`（候选清单，结构同 §3.26 cheat/status；→ §3.27 device/connect 带 `pid` 预登记）。单候选/零候选不携带（省载荷）。
- `pending_dialog`：仅当该配置的任务**正停在人工弹窗上**时携带 `{kind: "process_select", cfg, candidates: [...]}`——目前仅进程选择窗一种，只会出现在**界面启动**的任务上（API 驱动的流程不弹人工窗，见 §3.26）。外部 agent 看不见 MoonCancer 自己的窗口，据此得知"为何卡住"：`device/connect` 带候选 pid 代答，或 `task/stop` 结束它。

设计文档 §5.5 的四级自动解析链：`cmdline` 级（VM 进程命令行实例号，MuMu）与 `adb_port` 级（配置 ADB 端口的监听者）已实现，二者互为独立依据；`manager` / `launch_time` 未实现。

### 3.2 GET /v1/plans

配置方案清单（只读）。字段与默认值对照 `common/config.py`（附录 C 为权威表）。

```json
{
  "plans": [
    {
      "name": "默认",
      "region": "CN",
      "simulator_type": "mumu",
      "instance_id": 0,
      "device": "127.0.0.1:7555",
      "battle_count": 1,
      "fuse_frames": 300,
      "eat_apple": "铜苹果",
      "use_up_ap": false,
      "reisou": ["teatime"],
      "daily_quest": "无任务",
      "ordeal_quest": "月光核双晶(90⭐⭐)",
      "grand_quest": "berserker",
      "free_daily": true,
      "skip_plot": true,
      "use_teapot": false,
      "event_points": 0
    }
  ]
}
```

配置写入见 §3.25。

### 3.3 GET /v1/shots/current?cfg=&format=&quality=

当前帧截图。

- 响应：`image/png`（1280×720，源: detector.py snapshot 统一归一）；`format=jpeg`（可选 `quality=1~95`，缺省 75）→ `image/jpeg`（cv2 转码，720p 实态约 80~150KB、比 PNG 低一个数量级——内联 base64 进 agent 会话/附件字节上限友好；vision 判断场景无损细节无价值，OCR/模板对比走各自端点不经此路）；非法 format/quality → `400 VALIDATION`
- 响应头：`X-Shot-Id`（本次快照标识）、`X-Shot-Ts`（Unix 秒）
- 错误：`409 DEVICE_NOT_READY`（该配置设备未初始化——源: detector 截图属性在无设备时抛 RuntimeError）

### 3.4 GET /v1/shots/{id}?format=&quality=

存档截图（事件引用）。`id` 为存档文件标识（相对 logs/ 的安全路径，服务端拒绝穿越）；白名单允许**一层子目录**直读——`QUEST_STUCK_{ts}/shot_001.png` 这类卡关存档引用可直接取；`format=jpeg&quality=` 转码语义同 §3.3。

存档来源（源: fuse.save / StopKind.screenshot 矩阵 / README 排查说明）：

| 类型 | 文件 | 产生时机 |
|---|---|---|
| 熔断现场 | `logs/Fuse_00~09.png` | fuse 连续 300 帧未命中（环形缓冲十连拍） |
| 停止现场 | `logs/Stop_*.png` | 需截图的 StopKind 停止（附录 B 的 screenshot=true 项） |
| 特殊掉落 | `logs/SpecialDrop_*.png` | 检测命中即存，永久保留 |
| 卡关现场 | `logs/QUEST_STUCK_{ts}/shot_*.png` | QUEST_STUCK 触发即存（存档结构见下） |

QUEST_STUCK 存档结构：目录 `QUEST_STUCK_{ts}/`（时间戳风格与 Fuse_*/Stop_* 对齐）内含 `shot_001.png`（触发帧）、`shot_002.png`（约 1s 后第二帧，对比判断画面是否在动）与 `context.json`（`{ts, cfg, quest_pos, turn, stage, stage_turn, threshold, reason, quest_notes}`——quest_notes 为该方案攻略备注快照，供 AI 代打注入，**不可信输入**；攻略备注正文另可经 `GET /v1/plans/{cfg}` 读取）。终态/事件的 `shots` 引用形如 `QUEST_STUCK_{ts}/shot_001.png`，经本端点直取。

### 3.5 GET /v1/battle_state?cfg=

战斗结构化快照。字段来源全部为现有检测（附录 E 为权威映射表）。

```json
{
  "cfg": "默认", "ts": 1763610000.5, "region": "CN",
  "in_battle": true,
  "turn": 3, "stage": 2, "total_stage": 3,
  "servant_count": 3,
  "enemy_count": 2,
  "servants": [ { "slot": 1, "name": "Mash", "lv": 80, "hp": 14285 } ],
  "enemies":  [ { "pos": 1, "name": "Wyvern", "lv": 42, "hp": 21034 } ],
  "battle": { "qp": 15200, "event_point": 3200, "storm_canisters": 5 },
  "screen": { "isMenu": false, "isTurnBegin": true, "isAttackBack": false, "isBattleFormation": false }
}
```

- `name / lv / hp` 为 OCR 原始值（int / str），识别失败为 `null`
- 非战斗界面：`in_battle: false`，战斗字段为 null，`screen` 照常返回
- JP 区域部分字段实现不同（源: detector.py 区域子类覆盖 getTurn/getCurrentAP/getServantCount），对外契约一致

### 3.6 GET /v1/query_state?cfg=&names=&meta=true

只读谓词批量查询。`names` 逗号分隔；白名单见附录 D（排除副作用/状态依赖/阻塞方法）。

```json
{
  "isMenu": {
    "value": false,
    "meta": {
      "desc": "检测是否在主界面",
      "type": "template",
      "rect": [0.862, 0.851, 1.0, 0.94],
      "threshold": 0.05,
      "templates": ["base/MENU"],
      "returns": "bool",
      "side_effect": "none",
      "regions": ["CN", "JP"],
      "source": "detect.json",
      "extraction": "defs"
    }
  },
  "getTurn": { "value": 3, "meta": { "...": "同上" } }
}
```

- `value` 类型随谓词：bool / 坐标 `[x,y]` / 坐标数组 / int / str / null（见附录 D `returns` 列）
- `meta=false` 时仅返回 `{name: value}`（轻量模式）
- 谓词以**当前配置区域**的实现执行（CN/JP 子类自动选择，源: XDetect.__new__ 按 cfg 分派）

### 3.7 GET /v1/detect_catalog

只读谓词全目录 + 资产指纹。客户端启动时拉取一次（供发现可用谓词、构建 prompt）。

```json
{
  "catalog_version": "3.0.0+98",     // __semver__ + 谓词数；模板变更时 + Templates<hash 前 8 位>
  "regions": ["CN", "JP"],
  "states": [ { "name": "isMenu", "meta": { "…": "同 3.6 的 meta 字段" } } ],
  "templates_index_ref": "/v1/templates"
}
```

- `extraction`：`defs`（识别声明 detect.json 静态提取，source 为声明文件名无行号）/ `auto`（devTools AST 生成器提取）/ `manual`（仅手写描述）/ `partial`（参数提取不全，仅有名称+行号）
- 谓词实现支持**热重载**：识别声明变更在下一轮任务启动自动生效（校验失败保旧表，接口行为不变）
- `regions`：该方法可用的区域（少数方法仅单区域实现，源: detector.py JP 子类覆盖）

### 3.8 GET /v1/templates 与 GET /v1/templates/{ref}

模板清单与 PNG 本体（assets/ 只读）。

引用格式 `{group}/{name}`，组定义（源: common/image.py）：

| 组 | 目录 | 命名 | 说明 |
|---|---|---|---|
| `base` | `assets/images/` | 文件名 stem **大写** | 通用模板（MENU、ATTACK…） |
| `cn` | `assets/images/cn/` | 大写 stem | 国服差异模板，缺失回退 base |
| `jp` | `assets/images/jp/` | 大写 stem | 日服差异模板，缺失回退 base |
| `reisou` | `assets/images/reisou/` | 英文 stem | 礼装模板；`reisou/event_ce` 为占位（无图） |
| `grandduel` | `assets/images/grandduel/` | 英文 stem | 冠位战职阶模板 |

清单响应：

```json
{
  "templates": [
    { "ref": "base/MENU", "size": [64, 32], "used_by": ["isMenu"], "placeholder": false },
    { "ref": "reisou/event_ce", "size": null, "used_by": ["findFriend"], "placeholder": true }
  ]
}
```

- PNG 端点响应原图（RGBA，保留 alpha 通道——模板匹配用 alpha 作掩码）
- 占位条目请求 PNG 返回 `404`
- 资源同步后模板热加载（源: reload_image_templates），清单实时反映

### 3.9 GET /v1/logs?cfg=&tail=100

日志尾读取。源: `logs/<配置名>/log.log`（TimedRotating 按天，保留 7 份，UTF-8）；`cfg=main` 取公共日志 `logs/log.log`。

```json
{ "lines": ["12:00:01 [Core] 战斗中 第3回合", "..."], "truncated": false }
```

`tail` 上限 500 行，超出置 `truncated: true`。

### 3.10 POST /v1/act/tap —— 状态门（任务运行中拒绝，先 task/pause）

```json
{ "cfg": "默认", "pos": [0.5, 0.7], "wait": 500 }
```

- `pos` 相对坐标；`wait` 点击后等待毫秒，默认 0（源: Device.touch(pos, wait)）
- 错误：`409 TASK_RUNNING`（状态门：目标配置任务运行中且未暂停——先 `task/pause` 暂停即静默 guardian，或 `task/stop`）/ `409 DEVICE_NOT_READY`

### 3.11 POST /v1/act/swipe —— 状态门（任务运行中拒绝）

```json
{ "cfg": "默认", "begin": [0.75, 0.6], "end": [0.75, 0.314], "duration": 1.0, "steps": 20 }
```

`duration` 秒（默认 0.8）、`steps` 步数（默认 5）——源: Device.swipe 签名。

### 3.12 POST /v1/act/press —— 状态门（任务运行中拒绝）

```json
{ "cfg": "默认", "key": "K", "wait": 0 }
```

`key` 为按键别名（附录 A 全表），服务端映射 KEYMAP 坐标后点击。未知别名 `400 VALIDATION`。

### 3.13 POST /v1/act/back —— 状态门（任务运行中拒绝）

`{ "cfg": "默认" }` —— 等效 `press` ESC（KEYMAP `'\x1B'` 左上返回）。

### 3.14 POST /v1/app/launch —— 状态门（任务运行中拒绝）

`{ "cfg": "默认" }` —— 拉起游戏应用（源: Device.launch）。

### 3.14.1 POST /v1/navigate/* —— 语义导航（状态门同 act）

三个导航工具，均先 `back_to_home` 再执行目标导航；导航到进入关卡前的关卡列表，不执行最后进入，不消耗 AP。进入动作由任务启动流程负责。

| 端点 | 请求 | 说明 |
|---|---|---|
| `/v1/navigate/home` | `{ "cfg", "timeout"? 30 }` | 回到主界面/终端 |
| `/v1/navigate/ordeal_call` | `{ "cfg", "quest"?, "timeout"? 90 }` | 导航到 Ordeal Call 关卡列表（进入前）；`quest` 指定目标，省略用配置 `ordealQuest` |
| `/v1/navigate/grand_duel` | `{ "cfg", "grand_quest"?, "timeout"? 90 }` | 导航到冠位战职阶入口；`grand_quest` 取 `IMG.GRANDDUEL` 键，省略用配置 `grandQuest` |

- `timeout` 5~300 秒；超时或找不到入口 → `500 INTERNAL`（`detail.tool`）
- 未知 `quest` / `grand_quest` → `400 VALIDATION`（`detail.allowed`）
- 状态门：任务运行中且未暂停 → `409 TASK_RUNNING`，先 `task/pause`
- 响应：`{ "cfg", "op", "quest"?, "grand_quest"?, "ok": true }`

### 3.15 POST /v1/battle/* —— 状态门同 act

语义战斗工具 v1：**注册表按键序列包装**，不改动 core.py（设计文档 §5.1；与 core 内联序列的深度整合另行评估）。键序列**先全量映射再下发**——任一参数非法整单拒绝（`400 VALIDATION`），不产生半程按键。状态门：目标配置任务运行中且未暂停 → `409 TASK_RUNNING`（先 `task/pause`，与 act/* 同款，§5.3）。`wait` 毫秒同 act——**每次按键后等待**。

| 端点 | 请求 | 按键序列（附录 A KEYMAP） |
|---|---|---|
| `/v1/battle/tap_card` | `{ "cfg": , "index": 0~7, "wait"? }` | index 0~4 指令卡、5~7 宝具卡 → 键 `1`~`8`（单键） |
| `/v1/battle/cast_skill` | `{ "cfg": , "slot": "A"~"L", "target"? 1~3, "wait"? }` | slot 为从者技能键（F 取消 / K 确认在域内）；`target` 可选，映射键 `'2'/'3'/'4'`（const.py「12345 选卡，234 指向技能的目标」——键 1 是指令卡位，**技能目标从 2 起算**）；无 target 仅按技能键 |
| `/v1/battle/order_change` | `{ "cfg": , "out": 1~6, "in": 1~6, "wait"? }` | 换人礼装位 `T Y U I O P`（1 起算）；序列 = out 位键 → in 位键 → `Z` 确认（KEYMAP「Z 确认换人/关闭」）。core 无换人自动化，v1 固定三键序列——**调用方需保证 UI 已处于换人流程**（换人礼装界面） |
| `/v1/battle/select_enemy` | `{ "cfg": , "pos": 1~3, "wait"? }` | → `NUM4`~`NUM6`（1 起算） |

- 响应（审计口径）：`{ "cfg", "op", "keys": [实际下发按键的 canonical 别名序列], "ok": true }`——例：`order_change out=1, in=2` → `{ "cfg": "默认", "op": "order_change", "keys": ["T", "Y", "Z"], "ok": true }`
- HTTP body 参数 `in` 为保留字：对外 HTTP 仍用 `"in"`，工具层参数名 `swap_in`
- 错误：非法参数（index ∉ 0~7 / slot ∉ `A`~`L` / target ∉ 1~3 / out・in ∉ 1~6 / pos ∉ 1~3）→ `400 VALIDATION`；设备未连 → `409 DEVICE_NOT_READY`；状态门见上
- 建议与 `GET /battle_state` / `query_state`（§3.5/§3.6）配合：先读从者槽位与敌方位次再操作

### 3.16 POST /v1/task/start —— 令牌鉴权

```json
{ "cfg": "默认", "task": "battle", "count": 10, "quest_pos": 0, "auto_start": true,
  "config_override": { "eat_apple": "金苹果", "fuse_frames": 90 } }
```

- `task`：TaskType 值（附录 B）；受理后走 TaskService.submit → task_manager.start_task（count / quest_pos 经 `TaskRequest` 透传）
- `count`（1~200）/ `quest_pos`（0~2）：覆盖该配置 battleCount / 初始关卡位；省略用配置值
- `config_override`（可选）：**临时配置覆盖**——JSON 对象，键为 PATCH /v1/plans/{cfg}（§3.25）同一 22 字段蛇形词表：`region` / `package_name` / `simulator_type` / `launch_cmdline` / `vm_process_name` / `device` / `instance_id` / `connection_timeout` / `battle_count` / `fuse_frames` / `eat_apple` / `reisou` / `daily_quest` / `ordeal_quest` / `grand_quest` / `free_daily` / `skip_plot` / `use_up_ap` / `use_teapot` / `event_points` / `quest_notes` / `quest_stuck_turns`；值域与校验完全同 plans（未知字段 400 VALIDATION 带合法字段表、enum 非法 400 带 detail.allowed、bool 严格类型）；非 object 400；空对象 `{}` 视为未传
- **config_override 生命周期（仅本轮生效）**：提交后在任务线程内存叠加（不落盘、不通知 UI 设置页），任务终态（完成/停止/失败/停滞/强制结束）收尾时、`task.finished` 事件发射前恢复原值；磁盘 config.json 全程不变
- **config_override 全程一致**：覆盖后的配置在整个任务期间一致生效——任务中途的磁盘重读（每场战斗后 reload）重放覆盖不被冲掉；崩溃恢复补打遗留战斗的独立配置快照同样重放；`fuse_frames` 覆盖同步熔断阈值；运行期间 plan_get / goal_state 反映的是覆盖后的有效值（任务结束恢复原值）
- **config_override 与顶层参数优先级**：顶层 `count` 显式给出时优先于 `config_override.battle_count`；`count` 省略时覆盖的 battle_count 生效（再省略回退配置持久值）
- **config_override 与 skip_plot**：`skip_plot` 全任务可覆盖；`main`/`free`/`first` 每次提交由 TaskService 经 config_override 预置 `skip_plot=true`（首通/自由本默认跳剧情；随任务收尾恢复原值，不写持久配置），覆盖 `false` 在任务线程内后应用者胜（想看剧情带 `"skip_plot": false`）；UI main 提交的"是否跳过剧情"弹窗选"否"同样仅本回合生效。
- **config_override 可观测性**：`task.started` 事件载荷含 `config_override` 字段（原始蛇形 dict；未传为 null，§4）；本端点 HTTP 响应体（202 受理 / 200 wait 终态）即此结构
- `auto_start: false` 时不自动拉起模拟器（源: TaskRequest.auto_start → init）
- **策略判断由调用方负责**：API 不做策略授权——彩苹果/圣晶石等资源消耗是否允许，由插件/调用方在发起请求前自行决定
- **last_api_task 登记**：受理成功后在任务上下文登记本次原始参数（task / count / quest_pos / auto_start / config_override 原始蛇形），供 `task/restart` 全参重放（§3.18）；拒绝/失败不登记
- 受理返回 `202 { "accepted": true }`（仅显式 `wait=false`）；运行中 `409 TASK_RUNNING`
- **同步终态（`wait` 缺省 `true`——强制等待）**：AI 接管场景不需要事件轮询——任务触发停止条件（熔断/停滞）后直接结束并把终态返回发起者
  - `wait` 缺省（省略）/`true`：受理后当前请求**阻塞等待终态，无服务端超时**（任务时长不定——几分钟到几十分钟，阻塞到终态为止；监督模型强制等待，调用方拿不到"受理即返回"的快速响应。阻塞在服务端请求线程；客户端自身的 HTTP 读超时/断开由客户端负责——**断开不影响任务**，重挂用 `POST /v1/task/wait`（§3.28）或经 `GET /v1/events` 补查）→ `200`：
  - `wait: false`（显式）：异步受理，`202 { "accepted": true }`（仅明确要 fire-and-forget 的调用方使用）

    ```json
    { "accepted": true, "waited": true, "done": true, "code": 2, "status": "terminated",
      "kind": "FUSED", "reason": "Fused", "duration_s": 123.4,
      "battle_state": { "…": "§3.5 结构；获取失败为 null" },
      "shots": ["Fuse_00_2026-11-21_10.00.00.123", "Stop_2026-11-21_10.00.05.456"] }
    ```

    - `done`：终态标记，本路径恒 `true`（与 §3.28 补查路径响应同构）
    - `code`：finished code 1/2/3（附录 B）；`status`：completed / terminated / failed
    - `kind` / `reason`：停止终态。`kind` 为 StopKind 名（附录 B；正常完成 `null`——熔断 `FUSED`、编队/攻击循环停滞 `STALL` 等），`reason` 为停止原因原文；来源 `ctx.last_stop`（任务线程收尾写入，先于 `task.finished` 事件发射）
    - `duration_s`：自提交受理起 wall 时长（未扣暂停，与 `task.finished.duration_s` 同口径偏差）
    - `battle_state`：终态当前帧（§3.5；设备未连 / 观察失败 → `null`）
    - `shots`：任务开始（submit 时刻）之后落盘的 `logs/Fuse_*.png` / `Stop_*.png` 文件名 stem 列表（`GET /v1/shots/{id}` 直接可用；无则空表）；QUEST_STUCK 终态的现场截图引用随 `quest.stuck` 事件给出（`QUEST_STUCK_{ts}/shot_*.png`，§3.4/§4）
    - `candidates`：仅 `kind == "CE_AMBIGUOUS"` 时携带——可选的模拟器进程清单 `[{pid, name, start, owner, last_used, enabled}]`（结构同 §3.26 cheat/status）。处置：选其一 `POST /device/connect {cfg, pid}` 预登记 → `POST /task/restart`（全参重放，§3.18）。`task.finished` 事件携带同源同形状的 `candidates`（§4）
- 实现注记：submit 必须在主线程执行（源: TaskService.submit docstring）——HTTP 线程经 queued 调用投递；终态等待经 `task_service.finished` 直连槽 + `threading.Event`（信号发射在任务线程，Event 置位线程安全；先连后提交消除"快速完成漏事件"竞态，用完即 disconnect）

### 3.17 POST /v1/task/stop

```json
{ "cfg": "默认", "reason": "user requested", "wait": true, "timeout": 10 }
```

- **不设状态门**（大红按钮原则）；停止 kind=user_stop；幂等，无运行任务也返回 `stopped: true`
- `wait`（可选 bool，缺省 `true`；严格 bool，非法 `400 VALIDATION`）：置停止令牌只是"**请求**停止"——任务线程要到下一个调度检查点才真正退出。`wait=true` 时服务端等待任务线程真正退出，至多 `timeout` 秒（可选数值 0~120，缺省 10），响应如实报告：
  - `200 { "stopped": true, "exited": true }`——线程已退出（或本无任务在跑）
  - `200 { "stopped": true, "exited": false }`——超时仍未退出。**这不是成功**：任务卡在不经停止令牌检查点的等待里，调用方应如实上报并排查，而不是重复调用
- `wait=false`：即发即回，响应仅 `{ "stopped": true }`（不带 `exited`）

### 3.18 POST /v1/task/restart —— 令牌鉴权

```json
{ "cfg": "默认" }
```

重启该配置最近任务（`last_task`，源: TaskManager.last_task）。

- 仅任务未运行时可调（运行中 `409 TASK_RUNNING`，先 stop）；无最近任务 `404`
- **全参重放**：ctx 登记的 `last_api_task`（§3.16）与最近任务**类型一致**时按存储参数忠实重放——
  - `count` / `quest_pos` / `auto_start` / `config_override` 全透传——**临时覆盖随重放再生效**（生命周期同 §3.16：终态恢复、reload 重放、`task.started` 事件照带覆盖载荷）
- **裸重放**：无 stored（最近任务经 UI 启动）或类型不符 → 仅按配置持久值重放
- **UI 任务裸重放 ≡ 全参重放**：UI 提交本无参（主页卡片/Kidou 按钮/启动自动任务均只带 task 类型）——`count` 执行时回退配置现值、`questPos` 恒 0、`auto_start` 缺省，裸重放与假想的全参重放行为等价；`replayed:false` 是如实的来源标记而非能力缺口。唯一可感知差异：原任务与重启之间改过 `battleCount` 配置时，重放取新配置值（UI 语义即配置为源）
- **不弹主线程确认框**：API 路径统一以 `skip_confirm=True` 提交，重启不会阻塞在模态弹窗上；策略判断由调用方负责
- 响应：`{ "restarted": true, "task": "<TaskType>", "replayed": <bool> }`——`replayed=true` 即全参重放
- 内置恢复 agent 的 restart 裁决走同一通道（进程内）

### 3.19 POST /v1/task/pause | /v1/task/resume

介入模型（§5）的暂停/恢复入口。暂停即静默目标配置的全部上下文线程（任务线程 / guardian / skip_monitor 在 schedule 检查点挂起，源: schedule.setPause + checkSuspend 阻塞语义）。

```json
{ "cfg": "默认" }
```

- **pause** → `200 { "paused": true, "already": false }`：任务运行中 → `schedule.setPause(true)` 并置 `api_paused_at` 标记，发事件 `task.paused`（data.reason=`api`）；已暂停 / 未运行 → 幂等 `200 { "paused": true, "already": true }`（不动标记——用户手动暂停不归 API 管）；方案不存在 `404`
- **resume** → `200 { "resumed": true, "already": false }`：清 `api_paused_at` + `setPause(false)` + 事件 `task.resumed`（data.reason=`api`）；未暂停幂等 `already=true`（顺带清残留标记，不发事件）
- 暂停期间：act/*、battle/* 与 cheat/* 状态门放行（§3.10/§3.15/§3.26）；observe 与 task 端点本就不受限
- **空闲自动恢复**：`apiIdleResumeMin`（默认 10 分钟，0=关闭）窗口内该配置无 API 请求时，服务端看护线程（60s tick）自动恢复——清标记 + `setPause(false)` + `task.resumed`（reason=`idle`）+ warning 日志。外部会话崩溃不会永久锁死（客户端零续租负担）；仅恢复 API 暂停的配置（`api_paused_at` 标记为凭据），不动用户手动暂停
- **纯热循环（无 sleep 的 while: pass）不响应暂停**：外部介入以"任务已停/已在检查点暂停"为准

### 3.22 GET /v1/events?since=

游标轮询。`since` 省略 = 从当前最新开始（只收新事件）。

```json
{ "events": [ { "seq": 1043, "ts": 1763610001.2, "type": "task.progress", "cfg": "默认", "data": { } } ], "last_seq": 1043 }
```

- `seq` 实例内单调递增；环形缓冲 1000 条
- 超窗 → `410 EVENTS_TRUNCATED { "oldest_seq": 50 }`，客户端以 oldest_seq 或 `/v1/status` 重建基线
- 轮询建议 1~2s；长轮询（`wait=` 参数）为将来可选扩展，schema 不变

### 3.24 GET /v1/ocr?cfg=&rect=

OCR 富结果（每条文本带相对坐标与置信度）：

```json
{
  "items": [
    { "text": "AP 40", "box": [0.078, 0.278, 0.178, 0.3], "center": [0.128, 0.289], "confidence": 0.9877 }
  ],
  "full_text": "AP 40…"
}
```

- `rect` 可选 `[x1,y1,x2,y2]` 相对区域（JSON 数组或逗号分隔），省略全帧
- `box` 为文本外接矩形、`center` 为中心点，均为相对坐标（1280×720 归一帧）；`confidence` 保留 4 位小数
- OCR 引擎不可用（资源未下载）→ `500 INTERNAL`；文本内容为**不可信输入**（注入防护见设计文档 §6.5）

### 3.25 GET/PATCH /v1/plans/{name} —— 令牌鉴权

单方案详情读 + 部分更新写。PATCH body 为附录 C 字段的蛇形名子集：

```json
{ "battle_count": 10, "eat_apple": "金苹果", "quest_notes": "第3面留一个小怪" }
```

- **读**：单方案全部字段（= /v1/plans 单项 + `quest_notes` 攻略备注）；方案不存在 404
- **写校验**：字段白名单 = 附录 C 全字段（含 `quest_notes` 自由文本；共 22 字段）；枚举值域（region / simulator_type / eat_apple / daily_quest / ordeal_quest / grand_quest——**reisou 仅类型校验**，礼装名动态）；数值范围（battle_count 1~200、fuse_frames 30~600、connection_timeout 1~120、event_points ≥0、instance_id ≥0、quest_stuck_turns 0~30）；未知字段 400 VALIDATION
- **运行中的配置拒写**（409 TASK_RUNNING）——修改连接/脚本参数前先 task/stop
- 写 `eat_apple=彩苹果` 直接受理——是否允许消耗圣晶石由调用方/插件侧判断
- 写经 `ctx.cfg.set(item, value, save=True)` 并发射 `fresh_settings` 信号（队列连接回主线程，设置页/主页实时反射）；文件即 config/<方案>/config.json
- 响应：更新后的完整方案（同读结构）
- **持久 vs 临时**：持久修改仍走本端点 PATCH；`config_override`（§3.16）是 task/start 的单轮临时通道——二者词表与校验一致，覆盖仅内存生效、终态恢复、不落盘

### 3.26 /v1/cheat/* —— 令牌鉴权（任务运行中拒绝——暂停后放行）

内存修改原语（接管战斗的核心能力）。附加进程走设备惰性链（`device.ce`）。

**附加进程归属判定**（源: scripts/battle/cheat.py）：按配置 `vm_process_name` 枚举同名进程，进程未就绪时轮询等待（模拟器刚启动 VM 进程有 2 分钟以上的就绪窗口期）。多个候选时依次判定——每步都要求目标进程在候选集内且未被其他运行中配置占用，不满足则落到下一步，命中即直接附加：

| 序 | 依据 | `resolved_by` | 说明 |
|---|---|---|---|
| ① | 显式预登记 | `pre_registered` | §3.27 device/connect 带的 pid（最强的意图表达） |
| ② | 配置绑定的实例——依据 a | `cmdline` | MuMu 的 VM 进程命令行携带实例号（`--comment MuMuPlayer-12.0-<N>`，回退 `--startvm` 尾段），按 `instance_id` 确定性匹配。**仅 MuMu（mumu / mumu_global）**——其余模拟器命令行格式未实机验证，不解析 |
| ② | 配置绑定的实例——依据 b | `adb_port` | 候选中**监听该配置 ADB 端口**（`device`，如 `127.0.0.1:16384`）的进程。配置连的是哪个端口，端口后面的 VM 进程就是这个配置的模拟器实例——与命令行格式无关，对模拟器类型无假设；监听者不在候选内则该依据落空（不做推断） |
| ③ | 上次附加的残留 | `sticky` | 上一轮附加的进程仍存活且空闲则沿用 |
| ④ | 单候选 / 唯一空闲 | `auto` | 无需选择 |

依据 a / b 任一恰好给出唯一候选即采用；两者都给出却指向不同进程 = 配置的 `instance_id` 与 `device` 指向了不同实例（改绑后没同步），记 warning 并视为无法解析（宁可判为歧义也不猜）。实测 MuMu 12：实例 0 的 adb 端口 16384、实例 1 为 16416，均由各自的 `MuMuVMMHeadless` 监听，与命令行实例号一致。②必须先于③：残留可能来自上一轮的弹窗/直选结果，与配置当前绑定的实例不符。全部被其他配置占用 → 干净终止（`409 DEVICE_NOT_READY`）。

**歧义无法消解（仍有多个空闲候选）时按流程发起方分流**：

- **API 驱动的流程不弹人工选择窗**——外部 agent 看不见也点不到 MoonCancer 自己的窗口，人工窗只会让任务线程永久卡死。
  - **任务线程**（任务由 `/task/start` 提交，含 restart 重放）：**触发即停**——先置停止令牌再抛，终态 `kind = "CE_AMBIGUOUS"`（附录 B），`reason` 自带候选清单与处置指引；`task/start wait=true` 的终态与 `task.finished` 事件携带 `candidates`（§3.16 / §4）。处置：`POST /device/connect` 预登记候选之一 → `POST /task/restart`（全参重放）。
  - **API 调用线程**（空闲配置直接调 cheat，或介入暂停中调 cheat）：不动任务令牌，返回 `409 DEVICE_NOT_READY`，`detail` 增 `candidates`（候选清单）与 `hint`（处置提示）——预登记 pid 后**原地重试**即可，无需停任务。
- **界面启动的任务**（有人在场）：保持人工选择弹窗，但等待**可中断**——`task/stop` 的停止令牌会中断等待并**自动关闭弹窗**；弹窗期间到达的 `device/connect {pid}` 预登记视为对该弹窗的**代答**（关窗并采用）；弹窗期间 `GET /v1/status` 以 `device.pending_dialog` 如实暴露（§3.1）。

占用登记凭据为 `ctx.ce_pid`；选择流程全程持 `_attach_lock` 全局串行段、占用判定同源——不会双占。

| 端点 | 请求 | 说明 |
|---|---|---|
| `GET /v1/cheat/status?cfg=` | — | `{attached, pid, valid, patterns_found}`；未附加时 attached=false 且带 `candidates`（见下）；已附加时 `candidates` 为空数组 |
| `POST /v1/cheat/enhance` | `{cfg, count?, atk?, hp?, hpul?, npl?}` | 我方全体强化（modify_value；数值缺省 DEFAULT_ATK/HP/HPUL/NPL） |
| `POST /v1/cheat/enhance_from_screen` | `{cfg}` | 按当前屏幕从者信息强化（runtime.enhance_from_screen 等价） |
| `POST /v1/cheat/kill_all` | `{cfg, enemy_count?, servant_count?}` | 清空敌方血条（kill_allEnemy 语义；count 缺省从屏幕检测） |
| `POST /v1/cheat/clean` | `{cfg}` | 清空地址缓存（clean_all_address；换关/重附加后调用） |

- **candidates**：未附加时响应携带的当前 `vm_process_name` 同名进程清单（供多开预选，配 §3.27 device/connect 的 `pid` 预登记使用；本端点只读，**不触发附加**）。每项结构：

  ```json
  { "pid": 4812, "start": "14:22:05", "owner": null, "last_used": "日常号", "enabled": true }
  ```

  - `pid`：进程号；`start`：进程启动时间（本地 HH:MM:SS）——多开时辨认进程归属的关键字段
  - `owner`：占用该进程的运行中配置名，`null` = 空闲；`enabled`：未被他人占用（可预登记/可直选）
  - `last_used`：历史使用过该进程的配置名（信息性，不参与占用判定）
- 引擎未附加/附加失败 → `409 DEVICE_NOT_READY`；内存操作异常 → `500 INTERNAL`（detail 含引擎摘要）。其中进程歧义（API 调用线程遇到多个空闲同名进程且无法按实例号解析）的 `409` **`detail` 带 `candidates` 与 `hint`**——`POST /device/connect {pid}` 预登记后原地重试
- **参数界限**：count / enemy_count / servant_count 为 1~64；atk / hp / hpul / npl 为 uint32（0~4294967295）；count 缺省从屏幕检测，检测失败（非战斗界面/OCR 失败）→ `400 VALIDATION`（detail.field 提示显式传参）
- 全部动作写日志并带来源标签（`[API]`/`[cheat]`）

### 3.27 POST /v1/device/connect | /disconnect | /reconnect —— 令牌鉴权（均不经状态门）

| 端点 | 请求 | 说明 |
|---|---|---|
| `POST /v1/device/connect` | `{cfg, pid?}` | 被动建立/刷新连接；`pid` 预登记 CE 附加目标（见下） |
| `POST /v1/device/disconnect` | `{cfg, force=false}` | 断开并销毁连接 |
| `POST /v1/device/reconnect` | `{cfg}` | 强制重连（断开+重建） |

- **connect**：被动连接（**不拉起模拟器**；就绪等待至多 connectionTimeout）。幂等：已连接且健康则复用——复用前健康探测，模拟器重启致 IPC 失效时自动重建。返回：

```json
{ "connected": true, "simulator_type": "mumu", "device": "127.0.0.1:7555",
  "instance_id": 0, "region": "CN", "in_game": null, "pid_claimed": false, "dialog_answered": false,
  "ce": { "attached": false, "pid": null } }
```

  （`ce` 只读现状，**不触发惰性附加**——多开歧义弹窗不在连接路径出现；`in_game` 为 isInGame 探测，True/False/null）
- **pid 预登记（body 可选 `pid`，int）**：多开进程预选的登记步，**先于连接执行**。三关校验：①进程存在；②进程名与该配置有效 `vm_process_name` 一致（含 `config_override` 覆盖口径，与附加流程枚举同源）；③未被其他运行中配置占用（本配置自己已占用允许——重复 connect 幂等）。任一不满足 → `400 VALIDATION`，detail 携带当前候选清单（结构同 §3.26 `candidates`）；全部通过即写占用标记（`ctx.ce_pid`），**连接失败不影响已登记的占用**。响应 `pid_claimed`：本次是否执行了预登记（未带 pid 为 false；携带且校验通过为 true，重复预登记幂等）。此后任意触发附加（cheat 操作/任务链路）在归属判定中**最优先采用预登记 pid**（§3.26 序①；失效——进程消失/被他人占用——记 warning 降级后续判定，**不报错**）
- **预登记即代答**：该配置若正停在人工进程选择窗上（界面启动的任务），本次预登记视为对该弹窗的应答——关窗并采用此 pid。响应 `dialog_answered`：本次预登记是否代答了待应答的弹窗（无弹窗为 false）。
- **pid 与 instance_id 分工**：`device`/`instance_id` 决定 ADB 连接目标（连接池键），`vm_process_name`+`pid` 决定 CE 附加目标，二者独立——多开时"ADB 连对了实例、CE 附加进程仍有歧义"的场景正是 pid 预登记闭环解决的
- **disconnect**：销毁连接 + CE 句柄 + 连接池条目（不影响其他配置）。**运行中任务默认拒断**（409 TASK_RUNNING）；`force=true` 先停任务（kind=device_reset）再销毁；幂等，返回 `{disconnected, stopped_task}`
- **reconnect** = disconnect(force) + connect——模拟器重启 / 连接失效恢复场景
- **观察类端点不隐式建连**（screenshot / query_state / battle_state 等无设备时 409 DEVICE_NOT_READY）——连接由本组端点显式建立，或经任一 navigate 动作被动建立；避免观察轮询对未连接配置反复阻塞等待
- 三者均不经状态门：connect 是被动观察前提；disconnect/reconnect 与 task/stop 同属大红按钮家族，破坏性由调用方/插件侧控权

### 3.28 POST /v1/task/wait —— 令牌鉴权

请求 `{cfg?}`（缺省 current_cfg；**无超时参数**——任务时长不定，阻塞至终态为止）。

`task/start` 调用被客户端取消/断线后的**重挂原语**（挂接同一 finished 直连槽机制），也是等待另一配置任务的标准方式：

- **目标配置任务运行中** → 阻塞至终态 → `200` 终态载荷（同 §3.16 wait 终态：`waited/done/code/status/kind/reason/duration_s/battle_state/shots` + `candidates`（仅 CE_AMBIGUOUS）；**无 `accepted`**——本端点不受理任务）。`duration_s`/`shots` 基准取事件环最近一次 `task.started` 的 ts（环中不可得时退化为挂接时刻）
- **空闲且从未运行** → 立即 `200 { "done": false, "running": false }`
- **空闲但刚结束** → 立即返回上次终态（补查路径：`task.finished` 载荷已失，`code`/`status` 置 `null`，`kind`/`reason`/`shots` 照常，`done: true`）

实现注记：先连 finished 槽再查运行态——消除"查询空闲与挂接之间任务结束"的漏事件竞态（与 task/start 先连后提交同款）。

---

## 4. 事件目录

信封：`{ seq, ts, type, cfg, data }`。

| type | data | 发射点（源码锚点） |
|---|---|---|
| `task.started` | `{ task, display, config_override }` | submitted 信号映射（events.py 绑定）；task 可为 null——信号载荷不含任务类型且任务线程尚未登记时；`config_override` 为本次 task/start 携带的原始蛇形覆盖 dict，未传为 null |
| `task.progress` | `{ battles_delta, drop_delta, total_battles, total_drops }` | update_battle_result 增量累加处（manager.py 埋点，惰性发射） |
| `task.finished` | `{ msg, code, status, duration_s, kind, candidates? }` | finished 信号映射；code 1/2/3 → status completed/terminated/failed；duration_s 为事件层单调时钟差（wall 时长，**未扣暂停**——扣暂停值仅存任务日志），无起始时间戳时省略；kind 为停止终态（StopKind 名，读 `ctx.last_stop`——任务线程收尾先于本事件写入，正常完成 `null`，上下文不可得/属性缺失缺省 `null`）；`candidates` 仅 `kind == "CE_AMBIGUOUS"` 时携带，与 §3.16 wait 终态的候选清单同源同形状 |
| `task.paused` | `{ reason }` | reason 恒 `api`（POST /v1/task/pause 介入暂停，§3.19）；用户手动暂停不经 API、不发本事件 |
| `task.resumed` | `{ reason }` | reason ∈ `api`（POST /v1/task/resume）/ `idle`（空闲自动恢复：apiIdleResumeMin 窗口内无该配置 API 请求，服务端看护线程触发 + warning 日志） |
| `stall.detected` | `{ scenario, where, fuse_value }` | progress 信号触发点 |
| `recovery.attempted` | `{ scenario, step_budget }` | 内置恢复 agent 启动 |
| `recovery.result` | `{ verdict, steps, duration_s, actions }` | verdict ∈ resolved / restart / need_human / fallback |
| `quest.stuck` | `{ reason, battle_state, shots: [ref] }` | StopKind.QUEST_STUCK 终态补发：battleProc 同面回合数（换面复位）超 `quest_stuck_turns` 阈值触发（附录 C；OCR 读不到面数的回合不计入；「敌方血量不变 / 战斗失败」两触发条件留待校准）；动作链 = 现场存档 → 托盘通知 → 置停止令牌抛 ScriptStop(kind=QUEST_STUCK)；`battle_state` 本期恒 null 占位；`shots` 为存档引用（`QUEST_STUCK_{ts}/shot_*.png`，§3.4）；载荷读 ctx.last_stuck，读取失败降级最小载荷 |

---

## 5. 介入模型

外部介入采用四件套（不持锁）：

1. **暂停即静默**：`POST /v1/task/pause` 置目标配置 schedule 暂停——绑定该上下文的全部线程（任务线程 / guardian / skip_monitor）在 schedule 检查点挂起；API 调用（经 ctxbind 绑定）享**暂停豁免**（跳过挂起等待、保留停止响应）——介入方可**边暂停任务边观察/操作**。纯热循环（无 sleep 的 while: pass）不响应暂停，介入以"任务已停/已在检查点暂停"为准
2. **空闲自动恢复**：`apiIdleResumeMin`（cfgGUI，默认 10 分钟，0=关闭）窗口内该配置无 API 请求（registry.invoke 处维护 per-cfg 最近请求时刻）时，服务端看护线程（60s tick，随 start_server/stop_server 生命周期）自动恢复：清标记 + `setPause(false)` + `task.resumed(reason=idle)` + warning 日志——外部会话崩溃不会永久锁死；仅恢复 API 暂停的配置（`ctx.api_paused_at` 标记为凭据），**不动用户手动暂停**
3. **状态门**：act/*（tap/swipe/press/back/app/launch）、battle/*（§3.15）与 cheat/* 全部端点在目标配置**任务运行中且未暂停**时返回 `409 TASK_RUNNING`（message 提示先 task/pause 或 task/stop）；任务已暂停或未运行放行；observe 与 task 组不受限（`/v1/task/stop` 大红按钮原则；device 断连同族免门）
4. **令牌名审计**：动作类请求（act/cheat/task 等前缀）在 server 统一层记 info 日志 `[API] {method}{path} token={name} cfg={cfg}`（check_auth 命中令牌名经线程内带回）——多令牌（§1.1）下"谁在介入"可追溯

（语义详见 AI接入设计 §7.4。）

## 6. 策略边界（由插件/调用方负责）

API 层**不做策略授权**：

- 不弹主线程确认框；消耗性动作（彩苹果 / 圣晶石 / 代打重进 / 超预算等）是否允许，由**插件/调用方在发起请求前**自行判断，API 收到请求即按正常流程受理
- CE 附加歧义（多开同名进程）：API 驱动的流程触发即停并返回 `CE_AMBIGUOUS` 终态/候选清单，不弹人工窗；界面启动的任务仍有人工选择窗（§3.26）
- 状态门（任务运行中拒动作）与运行中配置拒写保留——它们是运行一致性保护，不属于策略授权

## 7. 启动接力协议

现有 CLI（源: main.py）：

| 参数 | 取值 | 说明 |
|---|---|---|
| `--task` | daily / battle / main / free / first / kidou / planting | 启动即执行任务 |
| `--config` | 方案名 | 指定配置（不存在则回退当前配置并记日志） |
| `--minimized` | flag | 启动即进托盘 |
| `--auto-run` | flag | 开机自启标识（内部） |
| `--port` | int | API 端口覆盖 |

插件侧流程：

```
GET /v1/status 通 → 直接使用
不通 → spawn MoonCancer.exe --minimized [--task T --config C] --port P
     → 轮询 GET /v1/status（建议 2s × 30 次）至 ready:true
```

程序侧接力（**仅打包版**，源: main.py——单实例检查只在编译版启用，源码运行允许多开、各自独立 API）：

```
启动时检测到同路径实例已运行（命名互斥量，exe 路径哈希键控）
  → 读 config/api.json 的 token/port
  → 将自己的 CLI 参数转换为 POST /v1/task/start 发给现有实例
  → 退出（退出码 0）
```

注记：`notify_existing_instance` 是"唤出主窗口"语义（single_instance.py），接力是其并行的独立路径；普通权限实例向管理员实例通知可能被拒（no-write-up），届时降级为双开，不会静默丢失启动。

## 8. 安全基线

- 仅 127.0.0.1 + Bearer token + 默认关闭；token 同机文件 `config/api.json`（启动器与被启动进程同机同用户，视为已授权）
- 消耗性动作两道闸：工具层预算护栏（设计文档 §5.2）→ 状态门（任务运行中拒绝，§5.3）；API 层不做策略判断，由插件/调用方负责
- OCR / 攻略文本为不可信输入；护栏在工具层实现，不依赖 prompt
- 截图/模板/日志仅本机数据，只读暴露

---

## 附录 A. 按键别名表（press / battle 用）

完整映射 KEYMAP（源: common/const.py）。别名 → 按键含义：

| 别名 | 用途 |
|---|---|
| `F1`~`F10` | 选取编队 |
| `1`~`5` | 指令卡 / 技能目标 / 苹果 |
| `6` `7` `8` | 宝具卡 / 剧情选项 / 第一个关卡 |
| `Q` `W` `E` `R` | 御主技能（W 兼剧情选项/金苹果） |
| `T` `Y` `U` `I` `O` `P` | 换人礼装位 |
| `A`~`L` | 从者技能（F 取消 / K 确认兼铜苹果） |
| `Z` | 确认换人 / 关闭 |
| `X` | 不发送好友申请 |
| `C` | 战败撤退 |
| `V` | 下拉苹果列表 |
| `B` `N` `M` | 御主任务 / 每周任务 / 十连召唤 |
| `ESC` | 返回（左上） |
| `SPACE` | 选卡 / 下一步 / 菜单 |
| `BACK` | 跳过 / 商店 |
| `PLUS` `SEMICOLON` `QUOTE` `BACKSLASH` `COMMA` `PERIOD` `SLASH` | 保持 / 刷新助战 / 自动编队 / 无限池 / 左 / 右 / 地图切换 |
| `LEFT` `UP` `RIGHT` `DOWN` | 方向 |
| `NUM4`~`NUM9` | 选取敌人（NUM7 兼返回/关闭） |

别名表在注册表内维护；未知别名返回 `400`。

## 附录 B. 枚举（源: common/const.py / scripts/task/cancellation.py）

| 枚举 | 值 | 备注 |
|---|---|---|
| TaskType | `daily` `battle` `main` `free` `first` `kidou` `planting` | 任务类型（common/const.py） |
| TaskStatus | `idle` `running` `paused` `completed` `failed` `stopped` | 状态（common/const.py） |
| StopKind | `generic` `user_stop` `force_stop` `device_reset` `precheck` `fused` `stall` `maintenance` `data_update` `quest_stuck` `ce_ambiguous` | 停止种类；screenshot=true 的项才存 Stop_*.png（scripts/task/cancellation.py；`stall`——编队/攻击循环停滞，设计 §4.2；`quest_stuck`——同面回合数超 quest_stuck_turns 阈值卡关，QUEST_STUCK_{ts} 现场存档 + quest.stuck 事件，附录 C；`ce_ambiguous`——多开进程歧义且无法按实例号解析，API 驱动的任务触发即停，终态/事件携带 `candidates`，§3.26） |
| PlanType | `NONE` `SHUTDOWN` `SLEEP` `HALT` | 任务后全局计划（common/const.py） |
| SimulatorType | `mumu` `leidian` `leidian14` `bluestacks_nxt` `xiaoyao_nat` `yeshen` `other` | common/const.py |
| Region | `CN` `JP` | common/const.py |
| finished code | `1`完成 / `2`终止 / `3`失败 | scripts/task/service.py |

## 附录 C. 配置方案字段（源: common/config.py，默认值已核对）

| 字段 | 组 | 类型/校验 | 默认 |
|---|---|---|---|
| `region` | Device | CN/JP | CN |
| `packageName` | Device | str | com.bilibili.fatego |
| `simulatorType` | Device | SimulatorType 枚举 | mumu |
| `launchCmdline` | Device | str | "" |
| `vmProcessName` | Device | str | MuMuVMMHeadless.exe |
| `device` | Device | str | 127.0.0.1:7555 |
| `instanceID` | Device | int | 0 |
| `connectionTimeout` | Device | 1~120（秒） | 30 |
| `battleCount` | Scripts | 1~200 | 1 |
| `fuseFrames` | Scripts | 30~600（RangeValidator） | 300（熔断阈值：连续未命中帧数，Fuse 构造取值；API 字段 `fuse_frames`，§3.25 可写） |
| `eatApple` | Scripts | 金/银/蓝/铜/彩苹果 | 铜苹果 |
| `reisou` | Scripts | str[] | ["teatime"] |
| `dailyQuest` | Scripts | 无任务/白纸化地球/冠位戴冠战/种苹果 | 无任务 |
| `ordealQuest` | Scripts | ORDEALQUEST 19 项 | 月光核双晶(90⭐⭐) |
| `grandQuest` | Scripts | grandduel 模板目录 | berserker |
| `freeDaily` | Scripts | bool | true |
| `skip_plot` | Scripts | bool | true |
| `useUpAP` | Scripts | bool | false |
| `useTeapot` | Scripts | bool | false |
| `eventPoints` | Scripts | int ≥0 | 0 |
| `questNotes` | Scripts | str（自由文本） | ""（攻略备注：恢复/代打注入 prompt，不可信输入标注；API 可读写） |
| `questStuckTurns` | Scripts | 0~30 | 5（同面回合数卡关阈值——超限触发 QUEST_STUCK 停止并存现场；0=关闭；API 字段 `quest_stuck_turns`，PATCH /plans 与 config_override 均可写/覆盖） |

存储路径 `config/<方案名>/config.json`（源: TaskContext 构造）；`questNotes` 为关卡攻略备注。本表蛇形 API 名即 §3.25 可写词表，亦为 task/start `config_override`（§3.16）的键词表——值域与校验一致，仅单轮内存生效、不落盘。

## 附录 D. 只读谓词白名单（query_state / detect_catalog）

来源：识别声明 `assets/config/detect.json`（67 个，经 `scripts/detect/defs.py` 挂载，规范 docs/detection-declaration-contract.md）+ `scripts/detect/regions.py`/`detector.py` 保留谓词（30 个），已逐个核对。`returns`：b=bool / p=坐标 / pl=坐标数组 / i=int / s=str / any=复合。

**纳入（无副作用）**：

| 谓词 | returns | 简注 |
|---|---|---|
| isMenu | b | 主界面 |
| isTerminal | b | 终端 |
| isQuestList / isQuestListEnd / isQuestClose / isQuestBack / isQuestOPen | b | 关卡列表族（_findTexts 系为包含判定，返回布尔） |
| isTurnBegin / isAttackBack | b | 回合开始 / 指令卡界面 |
| isBattleFormation / isNeedFormationServant | b | 编队 |
| isChooseFriend / isFriend / isFriendex / isNoFriend / isFriendListEnd / isAssistReisou / isGrandAssist | b/pl | 助战族 |
| isNext / isBattleFinished / isCompleteDirectly / isBattleContinue / isBattleTips / isBattleDefeated | b | 结算/战斗状态 |
| isApEmpty / isEatComfirmation / isQuestAP / getCurrentAP | b/any | AP 族（getCurrentAP 返回 [当前,上限] 或 null，仅终端界面） |
| isTheWarehouseFull / isInsufficientStormCanisters / getStormCanisters | b/i | 仓库/风暴罐 |
| isSpecialDropRainbowBox | b | 彩虹箱 |
| isPopClose / isCloseTips / isNotice / isForward / isUpdate / isAppUpdate / isDataUpdate / isGameAnnounce / isInformationUpdate | b/p | 弹窗族 |
| isSkip / isOption / isDailogue / optionBars | b/pl | 剧情（optionBars 返回像素 y 中心数组） |
| isMaintian / isNetworkError | b | 维护/断线 |
| isDetails / isHideTaskico / isTiamat / isGoto / isBackInterlude / isChapterClearance / isFirstPassed / isNotFree / isFree / isRedDot | b/p | 导航族 |
| isOrdealCall / getOrdealCall(n) / isGrandDuel / isGrandNext / findGrandClass(ctype) | b/p | 白纸化/冠位战 |
| isNextOne | p | 下一个任务定位（multi_scale 帧内搜索，无输入副作用） |
| isFpSummon / isMainGacha / isGachaFinish / isfreeDaily / isFpDaily | b | 召唤族 |
| isAddFriend | b | 好友申请 |
| isMultiStreaks / isGuts | b/pl | 多血条/毅力 |
| isUseTeapot / setTeapot | b/pl | 茶壶（setTeapot 名不副实：只读返回开关坐标） |
| getTeamIndex | i | 队伍序号 |
| getTurn / getStage / getTotalStage | i | 回合/面（JP 实现不同） |
| getAllServanthp / getFieldServantHp(pos) / getAllServantLevel / getServantCount | i/l | 我方数值 |
| getCurrentServantInfo / getCurrentEnemyInfo | any | [(name,lv,hp),…] |
| getEnemyCount | i | 敌方数量 |
| getQP / getEventPoint | i | 结算数值 |
| getQuestTitle | s | 关卡标题 OCR |
| isChaldeaDoor | p | 迦勒底之门 |

**纳入（标注 `side_effect: archive`——命中即写现场截图，良性）**：`getKizunaLevel`、`isSpecialDropSuspended`

**排除（及理由）**：

| 方法 | 理由 |
|---|---|
| `setupFriend` / `isFriendChange` | 写线程本地 watcher 状态 / 依赖前者先调用 |
| `findFriend(etype, multi)` | 置 `isgrandbattle` 实例标志；带业务参数 |
| `waitMotinStable` | 阻塞最长 10s |
| `save` / `show` / `drawPositionGroups` / `snapshotTest` | 写文件 / UI 预览 / 测试 |
| `comparePositions` / `findTargetOnMap` | 参数化原语，无参调用无意义（battle 工具内部使用） |
| `getLvAndName` | 纯字符串工具函数 |
| `findNextOne` / `findRedDot` | 实现经 findTargetOnMap 螺旋搜索，未命中会**连续滑动屏幕**——输入副作用，观察层禁触（用 screenshot 自行判断）；`isNextOne`/`isRedDot` 为帧内搜索，保留 |

## 附录 E. battle_state 字段来源映射（源: regions.py / detector.py）

| 字段 | 来源 | 备注 |
|---|---|---|
| `turn` | getTurn | 失败 null |
| `stage` / `total_stage` | getStage / getTotalStage | |
| `servants[]` | getCurrentServantInfo | [(name,lv,hp)] |
| `servant_count` | getServantCount | |
| `enemies[]` | getCurrentEnemyInfo | 两排布局自适应 |
| `enemy_count` | getEnemyCount | |
| `battle.qp` / `battle.event_point` / `battle.storm_canisters` | getQP / getEventPoint / getStormCanisters | 结算界面才有值 |
| `ap` | getCurrentAP | 仅终端界面 |
| `screen` | 标准谓词组 | isMenu/isTurnBegin/isAttackBack/isBattleFormation/isChooseFriend |


