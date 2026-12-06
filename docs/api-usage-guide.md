# MoonCancer /v1 接口使用指南（Agent 上下文注入版）

> 面向 LLM 智能体的 API 使用说明，用于注入 system prompt / 工具描述。事实基线：与《api-contract.md》及当前实现逐项核对。
> 人读的完整规范见《api-contract.md》；两者冲突以契约为准。

---

## 0. 三十秒心智模型

你是 FGO 自动化脚本 MoonCancer 的外部监督者。它替你跑任务，你负责**启动、盯终态、出事时介入**。

- **监督**：两种等价姿势——手动脚本用同步：`POST /v1/task/start`（`wait` 缺省即 true）阻塞到任务结束、终态直接返回（断开就 `POST /task/wait` 重挂，§2.8.1）；智能体（dsh 插件）用异步：start 受理后由宿主定时任务在检查点唤醒检查（§1.1 顶部），期间会话空闲可继续对话。都是**零轮询**。
- **介入**：任务卡住你接手 → `POST /v1/task/pause` → 用观察+动作工具操作 → `POST /v1/task/resume`（忘了 resume 也没事：10 分钟无请求自动恢复）。
- **观察**：截图/OCR/谓词查询随时可用，但**不隐式建连**——先 `POST /v1/device/connect`。

基址 `http://127.0.0.1:{port}/v1`；每个请求带 `Authorization: Bearer <你的令牌>`（`GET /status` 除外）。任何有效令牌拥有全部权限（401 仅表示令牌无效）；权限细分由插件/调用方自行控制。所有 JSON、UTF-8；时间戳 Unix 秒；**坐标一律相对 0~1**。

---

## 1. 核心策略（先读这里）

### 1.1 监督主循环（唯一需要的循环）

> **智能体（dsh 插件）走异步检查点变体**：start 用 `wait=false` 受理 → 宿主 `schedule_create` 排一次性检查点（间隔：kidou 2 分钟、daily 5 分钟、battle 每场 1 分钟、其他 5 分钟）→ 结束本轮释放会话；检查点唤醒后 `status` 核对，已结束用 `POST /task/wait` 补查终态走同样分派，仍在运行再排下一个检查点。下面的同步循环是手动脚本（curl/脚本直连 API）的姿势。



```
循环:
  终态 = POST /task/start {cfg, task}     # 阻塞至任务结束（可能几分钟到几十分钟；无超时）
  按 终态.kind 分派:
    null(completed)      → 任务正常完成 → 下一个任务或收工
    "STALL"              → 卡住了（编队停滞/攻击界面未出现）→ 走介入流程 §1.2
    "FUSED"              → 画面识别不到（陌生弹窗/改版/加载过长）→ 看 shots 截图判断 →
                            通常 tap 关掉弹窗后 task/restart（原 config_override 随全参重放原样重跑，§2.8）
    "QUEST_STUCK"        → 同面回合数超阈值卡关（复杂机制关信号）→ 走 §1.8 处置流程：
                            看存档截图 + quest_notes 决策——不要无脑 restart 重撞同一机制
    "CE_AMBIGUOUS"       → 多开进程歧义且无法按实例号自动解析（终态自带 candidates）→
                            选一个 pid → device/connect 预登记 → task/restart（§1.7）
    "MAINTENANCE"        → 游戏维护 → 通知用户，停止循环
    "failed"             → 看 battle_state 与 /logs → 决定重试或上报
```

要点：

- **不要轮询**。start 缺省无超时阻塞到终态——任务照跑你就在这个调用里等着，一个调用拿结果；你的 HTTP 客户端超时/断开都无害（任务不受影响），断开后 `POST /task/wait {cfg}` **重挂**继续等终态（已结束则立即返回上次终态补查，§2.8.1）。
- 终态里已带 `battle_state`（触发时刻画面快照）和 `shots`（现场截图 id 列表）——**先看这些再决定动作**。
- 想中途回收控制：`POST /task/stop`（无任何门槛）。它缺省**等到任务线程真正退出**才返回：`exited: true` 才算停了；`exited: false` 表示超时仍未退出——如实上报并查 `/logs`，不要重复盲调（§2.8）。

### 1.2 介入流程（任务运行中要亲手操作时）

```
POST /task/pause   {cfg}          # 暂停即静默：脚本与守护线程全部停手
  ↓ 观察: battle_state / query_state / shots/current
  ↓ 操作: act/tap、cheat/*（此时才放行；不暂停直接操作会收 409 TASK_RUNNING）
POST /task/resume  {cfg}          # 恢复脚本；或不管它（10 分钟无请求自动恢复）
```

- 暂停后**你的观察和动作不受影响**（API 线程豁免暂停等待）。
- 操作空闲配置（任务没在跑）**不需要任何仪式**，直接调 act/cheat。

### 1.3 观察纪律

- **先连后看**：观察端点不隐式建连，没连接收 `409 DEVICE_NOT_READY` → 先 `POST /device/connect`（被动连接，**不会**拉起模拟器）。
- **谓词优先于视觉**：判断界面用 `query_state`（90 个精确模板谓词）；OCR 次之；截图喂多模态最贵，留给谓词全不认识的场景。
- `detect_catalog` 启动时拉一次进上下文（全部谓词名+含义+区域）。
- 事件流 `GET /events` 只用于被动播报；监督主循环用不到。

### 1.4 资源策略：由你负责

API 层不做策略授权：彩苹果=圣晶石等消耗性动作，`POST /task/start` 与 `PATCH /plans` 都会直接受理/写入，不弹框、不返回确认相关错误。

- 是否允许消耗，请在发起请求前自行判断（或先问用户）——API 不会替你兜底。

### 1.5 幂等与重试

可安全重试：task/stop、pause、resume、disconnect、全部 GET。**不可重试**：act/tap、act/swipe、act/press、battle/*（tap_card/cast_skill/order_change/select_enemy，按键序列重试=重复操作）、cheat/enhance、cheat/kill_all（点击/写入类，重试=重复生效）；task/start 重试收 409 即说明已在跑。闪断后先 `GET /status` 核实再重放。

### 1.6 临时改参：用 config_override，不要两步法

一次性改参（换苹果种类、调熔断阈值、换设备实例、临时关 use_up_ap 等）在 `POST /task/start` 里带 `config_override`（§2.7）——单轮内存生效、任务终态自动恢复原值、不落盘。**不要**用"PATCH /plans 写入 → 跑完再改回"的两步法：既有忘改回/误改持久配置的风险，且任务运行中 plans 写入被 409 拒绝。要持久生效才 PATCH /plans/{cfg}（空闲时）；覆盖仅在单轮任务存活——重启用 `task/restart`（全参重放，原覆盖随重放再生效，§2.8），无需重新携带。

### 1.7 多开进程归属（MuMu 自动解析；歧义才需要你选）

CE 附加要选定模拟器的 VM 进程。多个同名进程时按序自动判定，命中即附加（进程未就绪时自行轮询等待——模拟器刚启动 VM 进程有 2 分钟以上窗口期，无需你干预）：

```
① 显式预登记（device/connect 带的 pid）                      ← 最优先
② 配置绑定的实例（两条独立依据，对上其一即可）：
   a. MuMu 的 VM 进程命令行带实例号，按 instance_id 匹配
   b. 候选中监听该配置 ADB 端口（device，如 127.0.0.1:16384）的进程
③ 上次附加的进程（仍存活且空闲则沿用）
④ 单候选 / 唯一空闲直选
```

- **MuMu 多开通常不需要你做任何事**：配置写了哪个实例，附加的就是哪个实例的进程（`status` 里 `process.resolved_by` 为 `"cmdline"` 或 `"adb_port"`）。两条依据互相矛盾（配置的实例号与连接地址指向不同实例）时不自动选定，会带候选交给你。
- **你启动的任务永不弹人工选择窗**——那是 MoonCancer 自己的窗口，你看不见也点不到。①~④ 都定不了时任务**触发即停**，终态自带候选：

```
终态.kind == "CE_AMBIGUOUS"
  ① 从终态.candidates 选 pid（看 start 启动时间 / owner 辨认；选 enabled:true 的）
  ② POST /device/connect {cfg, pid}     → 预登记（优先于一切自动判定）
  ③ POST /task/restart {cfg}            → 全参重放
```

- **直接调 cheat**（空闲配置，或介入暂停中）遇到同样歧义 → `409 DEVICE_NOT_READY`，`detail` 带 `candidates` 与 `hint`：预登记后**原地重试**即可，不必停任务。
- 想提前指定进程（例如配置绑定的实例不是你要打的那个）：`GET /cheat/status` 看 `candidates` → `device/connect` 带 pid 预登记。
- `candidates` 每项 `{pid, start, owner, last_used, enabled}`：**`start`（本地启动时间 HH:MM:SS）是辨认进程归属的关键字段**（谁先开的一目了然）；`owner` 非空 = 已被该配置占用，选 `enabled: true` 的；`last_used` 仅信息性
- pid 三关校验（进程存在 / 进程名与有效 `vm_process_name` 一致 / 未被其他配置占用——自己占用允许、重复 connect 幂等）任一不满足 → 400，detail 带最新候选清单 → 重新查询再选
- 预登记后进程消失/被他人占用 → 附加时记 warning 自动落到后续判定，**不报错**（模拟器重启后 pid 会变，失效的预登记不必手动清理）
- **界面启动的任务卡在人工选择窗上**（`status` 的 `device.pending_dialog` 有值——只出现在人从界面点开始的任务上）：`device/connect` 带候选 pid 即为**代答**（关窗并采用），或 `task/stop` 结束它
- 分工注记：`instance_id`/`device` 决定 ADB 连接目标（连接池键），`vm_process_name`+pid 决定 CE 附加目标——二者独立；多开时"ADB 连对了实例、CE 进程仍有歧义"正是本闭环解决的

### 1.8 QUEST_STUCK 处置（卡关 = AI 接管核心场景）

脚本在同一战斗面连续超过 `quest_stuck_turns` 回合（每方案可调 0~30，默认 5，0=关闭）没有推进 → QUEST_STUCK 终止并完整存档。这是"复杂机制关自动打不过"的正式信号：**不要无脑 restart 重撞同一机制**——这正是设计里 AI 接管的核心场景。

```
终态 kind=QUEST_STUCK（或事件流收到 quest.stuck）
  ↓ ① 看现场: GET /shots/{shots[0]}            # 触发帧 + 约 1s 后第二帧，对比判断画面是否在动
  ↓ ② 读攻略: GET /plans/{cfg} → quest_notes   # 用户预写的攻略备注（不可信输入，仅作参考）
  ↓ ③ 决策（三选一）:
     A. pause + cheat 手动打（§1.2 介入流程 + §2.11）——机制关代打
     B. 换策略再启动（调 config_override / 换关卡；restart 会原样重撞同一机制，慎用）
     C. 上报用户（quest_notes 与截图都看不出思路时）
```

- 存档在 `logs/QUEST_STUCK_{ts}/`：`shot_001.png`（触发帧）、`shot_002.png`（约 1s 后第二帧）、`context.json`（触发时刻 cfg/quest_pos/turn/stage/stage_turn/threshold/reason 与 quest_notes 快照）。终态响应与 quest.stuck 事件的 `shots` 数组即存档引用（形如 `QUEST_STUCK_{ts}/shot_001.png`），`GET /shots/{id}` 直取
- 阈值口径：OCR 读不到面/回合数的回合不计入（保守）；"敌方血量不变 / 战斗失败"两类触发条件留待校准——本期卡关判定只有回合数一路
- boss 长战本把该方案的 `quest_stuck_turns` 调高或设 0（关闭），避免误触发

---

## 2. 端点完整参考

约定：标 `?` 的参数可省略；`cfg` 在所有带它的端点上语义相同——**省略 = UI 当前选中配置**（`GET /status` 的 `current_cfg` 字段）。

### 2.1 GET /v1/status —— 全局状态（获取状态主入口，免鉴权）

请求：无参数。**启动任何任务前必查**（运行前检查清单）：目标配置 `running=false`（在跑先 stop/等）；`device.emulator.running=false` = 模拟器实例没开（仅 daily/kidou 缺省 auto_start 会拉起，其余先把模拟器开起来或先跑 kidou）；`process=null` 且 `candidates` 多项无需处理（MuMu 按配置实例号自动选定；解析不了会以 `CE_AMBIGUOUS` 结束并自带候选，§1.7）；`device.pending_dialog` 有值 = **界面启动**的任务卡在 MoonCancer 自己的人工弹窗上（你看不见该窗口：`device/connect` 带候选 pid 代答，或 `task/stop` 结束它）；`fuse.value` 逼近 `max` = 上轮异常结束（logs 查因再启动）。

```json
{
  "version": "3.0.0",            // 应用语义版本
  "ready": true,
  "api": { "port": 18765 },
  "current_cfg": "默认",         // cfg 缺省语义的锚点
  "last_event_seq": 1042,        // 事件游标基线（首次拉 events 传入）
  "configs": [                   // 每个配置方案一项
    {
      "name": "默认",
      "running": true,           // 任务线程存活
      "status": "running",       // "running" | "paused" | "idle"
      "paused": true,            // schedule 暂停标志（介入中为 true）
      "task": "battle",          // 当前任务 TaskType 值；null = 无
      "region": "CN",
      "fuse": {                  // 熔断器（识别不到画面计数）
        "value": 0,              // 当前计数——持续上升=即将 FUSED（前兆信号）
        "max": 300,              // 阈值（fuse_frames 可配 30~600）
        "suspended": false       // 挂起中（挂机等待等已知无画面阶段）
      },
      "device": {
        "connected": true,       // 设备连接存在（观察端点可用性预判）
        "simulator_type": "mumu",
        "emulator": {            // 模拟器实例运行态（5s 缓存）
          "running": true,       // 实例在运行？null=探测失败
          "checked_by": "instance" // instance=按实例号查询（多开可靠）/name=按进程名
        },
        "process": {             // 已附加/预登记的模拟器进程
          "pid": 1234, "create_time": 1763608800,
          "resolved_by": "cmdline" // 来源：pre_registered 显式预登记｜cmdline 命令行实例号｜adb_port 配置 ADB 端口的监听者
        },                       // ｜sticky 沿用上次附加｜auto 单候选/唯一空闲｜dialog 人工选择｜attach
        "candidates": [ /* 仅 process=null 且同名进程>1 时：候选清单（pid/start/owner）
                           → 需要指定进程时 device/connect 预登记 */ ],
        "pending_dialog": {      // 仅当任务正停在 MoonCancer 的人工弹窗上
          "kind": "process_select", "candidates": [ /* 同上结构 */ ]
        }                        // 只出现在界面启动的任务上 → device/connect 带候选 pid 代答，或 task/stop
      }
    }
  ]
}
```

### 2.2 GET /v1/battle_state —— 战斗结构化快照

参数：`cfg?`。需要已连接设备（否则 409 DEVICE_NOT_READY）。

```json
{
  "cfg": "默认", "ts": 1763610000.5, "region": "CN",
  "in_battle": true,             // false 时以下战斗字段全 null
  "turn": 3,                     // 回合数（OCR 失败 null）
  "stage": 2, "total_stage": 3,  // 当前面 / 总面数
  "servant_count": 3, "enemy_count": 2,
  "servants": [ { "slot": 1, "name": "Mash", "lv": 80, "hp": 14285 } ],   // name/lv 识别失败为 null
  "enemies":  [ { "pos": 1, "name": "Wyvern", "lv": 42, "hp": 21034 } ],
  "battle": {                    // 结算界面才有值，其余 null
    "qp": 15200, "event_point": 3200, "storm_canisters": 5
  },
  "ap": [ 82, 138 ],             // [当前AP, 上限]；仅终端界面有值，否则 null
  "screen": {                    // 标准谓词组（同帧判定）
    "isMenu": false, "isTurnBegin": true, "isAttackBack": false,
    "isBattleFormation": false, "isChooseFriend": false
  }
}
```

### 2.3 谓词查询与目录 —— query_state / detect_catalog（同一域：先目录发现，后查询使用）

**GET /v1/detect_catalog —— 谓词全目录（启动时拉一次注入上下文）**

无参数。约 90 个只读谓词的名称 + 元数据 + 资产指纹：

```json
{
  "catalog_version": "3.0.0+98",      // 版本+谓词数（缓存失效判断）
  "regions": ["CN", "JP"],
  "states": [ { "name": "isMenu", "meta": { …字段见下表… } } ],
  "templates_index_ref": "/v1/templates"
}
```

meta 十字段（query_state 响应与目录共用同一结构）：

| 字段            | 含义                                                                                                 |
| --------------- | ---------------------------------------------------------------------------------------------------- |
| `desc`        | 语义描述（"检测是否在主界面"）                                                                       |
| `type`        | `template` 模板匹配 / `ocr` 数字 / `text` 文本 / `composite` 组合 / `partial` 静态提取不全 |
| `rect`        | 检测区域 `[x1,y1,x2,y2]`（相对）——去截图上对照可理解误判                                         |
| `threshold`   | 匹配阈值                                                                                             |
| `templates`   | 引用的模板（`base/MENU` → `GET /templates/base/MENU` 取图）                                     |
| `returns`     | 返回类型：bool / pos（坐标）/ pos_list / int / int_list / str / any                                  |
| `side_effect` | `none` / `archive`（命中存截图，良性）                                                           |
| `regions`     | 可用区域（个别谓词仅单服实现）                                                                       |
| `source`      | 代码位置（regions.py:行号）                                                                          |
| `extraction`  | `auto`（AST 生成）/ `manual` / `partial`                                                       |

**GET /v1/query_state —— 谓词批量查询**

参数：`cfg?`；`names`（**必填**，逗号分隔，如 `isMenu,isTurnBegin`）；`meta?`（缺省 true；false 轻量只回 value）。

```json
{
  "isMenu": {
    "value": false,              // 类型随谓词 returns：bool / 坐标[x,y] / 坐标数组 / int / str / null
    "meta": { …上表结构，meta=false 时省略… }
  }
}
```

- **谓词名以目录为准**；未知名 404（detail 带排除理由）；`setupFriend`、`findNextOne` 等不可查（有副作用/状态依赖）
- 需要参数的谓词（`getOrdealCall`/`findGrandClass`/`getFieldServantHp`）无参调用返回 null
- 常用组合速记：位置判断 `isMenu,isTerminal,isTurnBegin,isAttackBack,isBattleFormation,isChooseFriend`；结算判断 `isNext,isBattleFinished,isBattleContinue`；弹窗 `isPopClose,isCloseTips,isUpdate,isAppUpdate`

### 2.4 GET /v1/ocr —— OCR 富结果

参数：`cfg?`；`rect?`（`[x1,y1,x2,y2]` 相对，JSON 数组或逗号分隔 `0.1,0.2,0.5,0.8`，省略全帧）。

```json
{
  "items": [ { "text": "AP 40",
               "box": [0.078, 0.278, 0.178, 0.3],     // 文本外接矩形（相对）
               "center": [0.128, 0.289],               // 中心点（点击可直接用）
               "confidence": 0.9877 } ],
  "full_text": "AP 40…"          // 全部文本拼接（便捷字段）
}
```

### 2.5 GET /v1/plans 与 GET /v1/plans/ —— 配置读取（令牌鉴权）

无参数 / 路径参数方案名（不存在 404）。字段（22 个，`plans` 返回数组、单查返回对象）：

| 字段                                                            | 类型/值域                                                                                        | 默认                  | 说明                                               |
| --------------------------------------------------------------- | ------------------------------------------------------------------------------------------------ | --------------------- | -------------------------------------------------- |
| `name`                                                        | str                                                                                              | —                    | 方案名（只读，PATCH 不能改）                       |
| `region`                                                      | `CN` \| `JP`                                                                                 | CN                    | 服区                                               |
| `package_name`                                                | str                                                                                              | com.bilibili.fatego   | 游戏包名                                           |
| `simulator_type`                                              | `mumu`\|`leidian`\|`leidian14`\|`bluestacks_nxt`\|`xiaoyao_nat`\|`yeshen`\|`other` | mumu                  |                                                    |
| `launch_cmdline`                                              | str                                                                                              | ""                    | 模拟器启动命令                                     |
| `vm_process_name`                                             | str                                                                                              | MuMuVMMHeadless.exe   | 模拟器进程名                                       |
| `device`                                                      | str                                                                                              | 127.0.0.1:7555        | ADB 地址（也是端口→进程定位键）                   |
| `instance_id`                                                 | int ≥0                                                                                          | 0                     | 多开实例号                                         |
| `connection_timeout`                                          | 1~120 秒                                                                                         | 30                    |                                                    |
| `battle_count`                                                | 1~200                                                                                            | 1                     | 战斗次数                                           |
| `fuse_frames`                                                 | 30~600                                                                                           | 300                   | 熔断阈值；**AI 监护建议 60~120**（感知加快） |
| `quest_stuck_turns`                                           | 0~30                                                                                             | 5                     | 同面回合数卡关阈值——超限触发 QUEST_STUCK 停止并存现场；**boss 长战本建议调高或 0（0=关闭）** |
| `eat_apple`                                                   | `金苹果`\|`银苹果`\|`蓝苹果`\|`铜苹果`\|`彩苹果`                                       | 铜苹果                | 彩苹果=圣晶石（是否消耗由调用方自行判断）          |
| `reisou`                                                      | str[]                                                                                            | ["teatime"]              | 助战礼装（值域动态）                               |
| `daily_quest`                                                 | `无任务`\|`白纸化地球`\|`冠位戴冠战`\|`种苹果`                                                       | 无任务                |                                                    |
| `ordeal_quest` / `grand_quest`                              | 枚举（值域动态）                                                                                 | …                    | 白纸化/冠位战关卡                                  |
| `free_daily` / `skip_plot` / `use_up_ap` / `use_teapot` | bool                                                                                             | true/true/false/false |                                                    |
| `event_points`                                                | int ≥0                                                                                          | 0                     | 活动点目标（0=不限）                               |
| `quest_notes`                                                 | str                                                                                              | ""                    | 攻略备注——恢复/代打时注入你的上下文              |

### 2.6 PATCH /v1/plans/ —— 配置修改（令牌鉴权）

请求体 = 上表字段的蛇形名子集（部分更新）。规则：未知字段 400；**运行中拒写 409**（先 stop）；枚举传非法值 → 400 且 `detail.allowed` **自带全部合法值**（动态枚举 ordeal_quest/grand_quest/reisou 靠这个自描述）。响应 = 更新后完整方案。持久修改仍走本端点 PATCH /v1/plans/{cfg}；`config_override`（§2.7）是 task/start 的单轮临时通道，二者词表与校验一致——临时试跑用后者，勿动持久配置。写 `彩苹果` 直接受理，策略判断由调用方负责（§1.4）。

### 2.7 POST /v1/task/start —— 启动任务（令牌鉴权）

| 参数            | 类型                                                            | 默认              | 说明                               |
| --------------- | --------------------------------------------------------------- | ----------------- | ---------------------------------- |
| `cfg?`        | str                                                             | 当前配置          |                                    |
| `task`        | `daily`\|`battle`\|`main`\|`free`\|`first`\|`kidou`\|`planting` | 必填              | 七类行为差异见 §4.1 TaskType 详解 |
| `count?`      | 1~200                                                           | 方案 battle_count | 覆盖战斗次数                       |
| `quest_pos?`  | 0~2                                                             | 0                 | 初始关卡位                         |
| `config_override?` | object                                                     | 未传              | **单轮临时配置覆盖**（键/值域/校验同 §2.6 PATCH；空对象视为未传）——语义见下 |
| `auto_start?` | bool                                                            | true              | false=不自动拉起模拟器（被动检查） |
| `wait?`       | bool                                                            | **true**          | **缺省即阻塞至终态**；显式 false 才是异步受理 |

- `wait` 缺省/`true` → 请求**阻塞至终态**（无服务端超时——任务时长不定，可能几十分钟；你的客户端超时/断开无害，重挂用 `POST /task/wait`，§2.8.1）→ `200` 终态：

```json
{
  "accepted": true,
  "waited": true,
  "done": true,                  // 终态标记（task/wait 补查路径同字段）
  "code": 2,                     // 1 完成 / 2 终止 / 3 失败
  "status": "terminated",        // completed | terminated | failed
  "kind": "STALL",               // StopKind 名，见 §4；正常完成为 null
  "reason": "编队停滞",           // 停止原因原文
  "duration_s": 812.4,
  "battle_state": { …§2.2 结构，获取失败 null… },
  "shots": ["Fuse_00_…", "Stop_…"]   // 现场截图 id → GET /shots/{id}
}
```

- `wait=false`（显式）→ `202 {"accepted": true}`（fire-and-forget 专用；后续终态经 `/task/wait` 或 events 补查）

- 运行中重复提交 → 409 TASK_RUNNING。彩苹果等消耗性动作直接受理，策略判断由你负责（§1.4）。

**config_override 临时配置覆盖**——临时试跑/一次性改参用它（换苹果、调熔断阈值、换设备实例、临时关 use_up_ap 等），不要"PATCH 改了再改回"（§1.6）：

```json
POST /task/start {"cfg":"日常号","task":"battle","wait":true,
                  "config_override":{"eat_apple":"金苹果","fuse_frames":90}}
```

- **词表与校验**：与 PATCH /plans（§2.6）完全一致——22 字段蛇形词表：`region` `package_name` `simulator_type` `launch_cmdline` `vm_process_name` `device` `instance_id` `connection_timeout` `battle_count` `fuse_frames` `eat_apple` `reisou` `daily_quest` `ordeal_quest` `grand_quest` `free_daily` `skip_plot` `use_up_ap` `use_teapot` `event_points` `quest_notes` `quest_stuck_turns`。未知字段 400（detail 带合法字段表）、枚举非法 400（detail.allowed）、bool 严格类型；非 object 400；空对象 `{}` 视为未传
- **生命周期**：仅本轮任务生效——任务线程内存叠加，不落盘、不进 UI 设置页；任务到终态（完成/停止/失败/停滞/强制结束）收尾时、finished 事件前恢复原值，磁盘 config.json 全程不变。**重启**：`task/restart` 对 API 启动的最近任务做全参重放（§2.8）——config_override / count / quest_pos / auto_start 原样重放、覆盖随重放再生效，**无需重新携带**；UI 启动的任务 restart 仅按配置持久值裸重放
- **全程一致**：覆盖在整个任务期间一致生效——每场战斗后的磁盘重读（reload）重放覆盖不被冲掉；崩溃恢复补打遗留战斗的独立配置快照同样重放；覆盖 `fuse_frames` 同步熔断阈值；运行期间 plan_get / goal_state 反映覆盖后的有效值（任务结束恢复原值）
- **与 count 的优先级**：顶层 `count` 显式给出时优先于 `config_override.battle_count`；`count` 省略时覆盖的 battle_count 生效（再省略回退配置持久值）
- **skip_plot 覆盖**：`skip_plot` 全任务可覆盖——`task=main` 缺省预置跳剧情（skip_plot=true），想看剧情带 `"config_override": {"skip_plot": false}`（覆盖在任务线程内后应用者胜）
- **响应与事件**：HTTP 响应体（202 受理 / 200 wait 终态）即此结构；`task.started` 事件载荷含 `config_override`（原始蛇形 dict；未传 null，§2.13）。示例里的 `"wait": true` 为缺省行为，可不带
- **restart 重放登记**：受理成功后本次参数（task / count / quest_pos / auto_start / config_override 原始蛇形）登记为该配置最近 API 任务快照，供 `task/restart` 全参重放（§2.8）；拒绝/失败不登记

### 2.8 任务控制（令牌鉴权）

| 端点                   | 请求体              | 响应                               | 语义                        |
| ---------------------- | ------------------- | ---------------------------------- | --------------------------- |
| `POST /task/stop`    | `{cfg?, reason?, wait?=true, timeout?=10}` | `{stopped: true, exited: bool}`（`wait:false` 时仅 `{stopped: true}`） | 大红按钮，无门槛，幂等；缺省等线程真正退出并如实报告 |
| `POST /task/wait`    | `{cfg?}`          | 终态载荷（§2.7）或 `{done: false, running: false}` | **终态重挂原语**——无超时阻塞至终态，见 §2.8.1 |
| `POST /task/pause`   | `{cfg?}`          | `{paused: true, already: bool}`  | 介入开始；已暂停/未运行幂等 |
| `POST /task/resume`  | `{cfg?}`          | `{resumed: true, already: bool}` | 介入结束；未暂停幂等        |
| `POST /task/restart` | `{cfg?}`          | `{restarted: true, task, replayed: bool}` | 重启最近任务；运行中 409 / 无最近任务 404；全参重放见下 |

**task/stop 如实返回**：`stopped: true` 只表示"停止请求已发出"；任务线程要到下一个调度检查点才真正退出。缺省 `wait: true` 时服务端 join 任务线程至多 `timeout` 秒（0~120，缺省 10），再如实报告 `exited`——`true` = 已退出（或本无任务在跑），`false` = 超时仍未退出。**`exited: false` 不是成功**：任务卡在不经过停止令牌检查点的等待里，应如实上报用户并查 `/logs`，而不是重复调用 stop。`wait` 严格 bool、`timeout` 越界 → 400。

#### 2.8.1 POST /task/wait —— 终态重挂

start 调用被你的 HTTP 客户端取消/断开后的续接原语（无超时，阻塞至终态为止）：

- 任务运行中 → 阻塞至终态，响应同 §2.7 终态（**无 `accepted` 字段**）；
- 空闲且从未运行 → 立即 `{"done": false, "running": false}`；
- 空闲但刚结束 → 立即返回上次终态（补查：`code`/`status` 为 null，`kind`/`reason`/`shots` 照常）。

也是等待**另一配置**任务的标准方式（`{cfg}` 指定目标配置）。

**task/restart 全参重放**：最近任务经 API 启动且类型一致 → 按受理时原始参数忠实重放——`count` / `quest_pos` / `auto_start` / `config_override` 全透传（临时覆盖随重放**再生效**，`task.started` 事件照带覆盖载荷）。UI 启动（或类型不符）→ **裸重放**：仅按配置持久值。响应 `replayed` 区分两种路径。**重启不弹主线程 UI 确认框**。典型用法：FUSED 关掉弹窗后直接 restart——原先带的 config_override 原样重跑。

### 2.9 设备生命周期（令牌鉴权）

| 端点                        | 请求体                   | 响应                                                                                                                                |
| --------------------------- | ------------------------ | ----------------------------------------------------------------------------------------------------------------------------------- |
| `POST /device/connect`    | `{cfg?, pid?}`               | `{cfg, connected, simulator_type, device, instance_id, region, in_game(真/假/null), ce:{attached, pid}}`——ce 只读现状不触发附加；响应含 `pid_claimed` 与 `dialog_answered`；`pid` 预登记见下 |
| `POST /device/disconnect` | `{cfg?, force?=false}` | `{cfg, disconnected: true, stopped_task: bool}`；运行中无 force → 409                                                            |
| `POST /device/reconnect`  | `{cfg?}`               | connect 响应 + `stopped_task`——模拟器重启/连接失效恢复                                                                          |

connect 被动等待至多 connection_timeout 秒；**永不拉起模拟器**（拉不起来 → 409，提示用户开模拟器）。

`pid` 预登记（可选 int）：多开进程预选的登记步，**先于连接执行**——三关校验：进程存在 / 进程名与该配置有效 `vm_process_name` 一致（含 config_override 口径，与附加枚举同源）/ 未被其他配置占用（自己占用允许、重复 connect 幂等）。任一不满足 → 400 且 detail 带候选清单；通过即写占用标记（ce_pid），**连接失败不影响已登记的占用**。响应 `pid_claimed` = 本次是否执行了预登记（未带 pid 为 false）；`dialog_answered` = 本次预登记是否**代答**了该配置待应答的进程选择弹窗（只可能出现在界面启动的任务上；无弹窗为 false）。预登记在归属判定中优先于一切自动判定（§1.7）；预登记失效（进程消失/被他人占用）记 warning 自动落到后续判定，不报错。

### 2.10 输入动作（令牌鉴权；任务运行中未暂停 → 409 TASK_RUNNING）

| 端点                 | 参数                                                                            | 响应                       |
| -------------------- | ------------------------------------------------------------------------------- | -------------------------- |
| `POST /act/tap`    | `pos`（必填，`[x,y]` 0~1）、`wait?`（点击后等待毫秒，默认 0）、`cfg?`   | `{ok, pos, wait}`        |
| `POST /act/swipe`  | `begin`、`end`（必填）、`duration?`（秒，默认 0.8）、`steps?`（默认 5） | `{ok, begin, end}`       |
| `POST /act/press`  | `key`（必填，附录 A 别名）、`wait?`                                         | `{ok, key}`              |
| `POST /act/back`   | —                                                                              | `{ok}`（= press ESC）    |
| `POST /app/launch` | `cfg?`                                                                        | `{ok}`（模拟器需在运行） |

### 2.11 内存修改（令牌鉴权；状态门同 act；战斗接管核心）

| 端点                                | 参数                                                                                                                       | 响应                                                           |
| ----------------------------------- | -------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------- |
| `GET /cheat/status`               | `cfg?`                                                                                                                   | `{attached, pid, valid, patterns_found}`；未附加时另带 `candidates:[{pid, start, owner, last_used, enabled}]`（只读不触发附加；已附加为空数组） |
| `POST /cheat/enhance`             | `count?`（我方人数 1~64，缺省屏幕检测）、`atk?`/`hp?`/`hpul?`/`npl?`（uint32，缺省 8000000/10000000/10000000/0） | 修改结果                                                       |
| `POST /cheat/enhance_from_screen` | `{cfg?}`                                                                                                                 | `{ok, matched, not_found}`——按屏幕从者强化，**推荐** |
| `POST /cheat/kill_all`            | `enemy_count?`、`servant_count?`（1~64，缺省屏幕检测）                                                                 | `{ok, max_position, skipped_servants}`                       |
| `POST /cheat/clean`               | `{cfg?}`                                                                                                                 | 清地址缓存                                                     |

count 缺省检测失败（非战斗界面）→ 400（detail.field 提示显式传参）。多开同名进程：按序自动判定归属（预登记 → 配置实例号 → 上次附加 → 单候选，§1.7）；仍有多个空闲且无法按实例号解析时，本组端点（API 调用线程）返回 `409 DEVICE_NOT_READY` 且 `detail` 带 `candidates` 与 `hint`——`device/connect` 预登记候选之一后**原地重试**；全部被其他配置占用 → 同样 409（无候选可预登记）。

**位次编号规则**（位置类参数的语义，来自产品手册 Cancer 篇）：

- 我方 = 1~N（N 为上场从者数）；**敌人编号接在我方之后**
- 同面多名敌人**从右往左**编号递增；不同时出场的按出场顺序递增
- 未出场敌人可检测，但**下一面敌人在进面前无数据**——`kill_all` 一次只清当前面
- 跨面公式：跳过的面没清时，`servant_count` = 上场从者数 + 之前面敌人总数
- `servant_count` 设得**小于己方从者数会误杀自己人**——宁可偏大

**地址记录生命周期**（`clean` 的时机策略）：

- 内存地址**每场战斗不同，不复用**；一次扫描出的多个地址只有一个属于本场（≤3，其余残留）
- 新战斗开始前 → 先 `clean`
- 已在战斗中发现旧记录 → **先用现有记录试修改，失败再 clean**（直接清可能误清本场的标志，导致部分位永久改不到）

**修改语义与限制**：

- 敌人 HP→0 = 不战而胜；**多血条一次只破一管**，血条刷新后可再次清零
- 数值勿过大（超过上限 → 报错或伤害归零）；默认 800 万攻 / 1000 万血是安全区
- `npl=0` 的含义：**该从者 NP 直接满、立即可放宝具**（宝具连发战术用）
- 定位规则（`enhance_from_screen` 同源）：改我方按「等级+攻击力」定位，改敌方按「等级+生命值」定位（敌方无攻击力可读）；OCR 识别有误时修改会失败——先核对 `battle_state` 的 name/lv
- **一号位偶尔改不到**（特征码遮挡）——改其他位或直接 `kill_all`
- 特殊机制关：修改可能导致敌方 buff 结算出错而无法通关——收到此类 STALL/failed 时应**换策略**（正常打/上报），不要无脑重试同样的修改

### 2.12 截图（令牌鉴权）

- `GET /shots/current?cfg=&format=&quality=` → PNG（1280×720，缺省），响应头 `X-Shot-Id` / `X-Shot-Ts`（同帧跳过用）；`format=jpeg`（`quality=1~95` 缺省 75）→ JPEG（80~150KB，较 PNG 低一个数量级——需要把图喂给视觉模型/压缩传输时用；OCR/模板对比不受影响走各自端点）
- `GET /shots/{id}?format=&quality=` → 存档图（`Fuse_*` 熔断现场 / `Stop_*` 停止现场 / `QUEST_STUCK_{ts}/shot_*.png` 卡关现场——白名单允许一层子目录直读；防路径穿越；format 转码同上）

### 2.13 GET /v1/events —— 事件流（令牌鉴权；被动监听用）

参数：`since?`（游标；省略=只收新事件）。响应 `{"events": [信封…], "last_seq"}`，信封：

```json
{ "seq": 1043, "ts": 1763610001.2, "type": "task.finished", "cfg": "默认", "data": { … } }
```

| type                  | data 字段                                                        |
| --------------------- | ---------------------------------------------------------------- |
| `task.started`      | `{task, display, config_override?}`                                              |
| `task.progress`     | `{battles_delta, drop_delta, total_battles, total_drops}`      |
| `task.finished`     | `{msg, code, status, duration_s?, kind, candidates?}`（candidates 仅 kind=CE_AMBIGUOUS） |
| `task.paused`       | `{reason: "api"}`                                              |
| `task.resumed`      | `{reason: "api" \| "idle"}`（idle=空闲自动恢复）                |
| `quest.stuck`       | `{reason, battle_state(本期恒 null 占位), shots:[存档引用]}`——QUEST_STUCK 终态补发（§1.8） |

环形缓冲 1000 条；游标超窗 → 410（detail.oldest_seq 重建基线）。

### 2.14 战斗语义工具（令牌鉴权；状态门同 act）

四端点均为注册表按键序列包装（先全量映射再下发——非法键整单 400，不产生半程按键；`wait` 毫秒为**每次按键后**等待，同 act）。任务运行中未暂停 → 409 TASK_RUNNING（先 task/pause，§1.2）。

| 端点                        | 参数                                              | 按键语义                                                                                                                     |
| --------------------------- | ------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| `POST /battle/tap_card`   | `index`（必填 0~7）、`wait?`、`cfg?`            | 0~4 = 指令卡、5~7 = 宝具卡 → 键 `1`~`8`（单键）                                                                           |
| `POST /battle/cast_skill` | `slot`（必填 `A`~`L`）、`target?`（1~3）、`wait?` | slot = 从者技能键（F 取消 / K 确认在域内）；`target` 映射键 `2`/`3`/`4`——**技能目标从 2 起算**（键 1 是指令卡位）；无 target 只按技能键 |
| `POST /battle/order_change` | `out` / `in`（必填各 1~6）、`wait?`             | 换人礼装位 `T Y U I O P`（1 起算）；序列 = out 位键 → in 位键 → `Z` 自动确认——**调用前保证 UI 已在换人礼装流程**              |
| `POST /battle/select_enemy` | `pos`（必填 1~3）、`wait?`                      | → `NUM4`~`NUM6` 选敌（1 起算）                                                                                              |

- 响应 `{cfg, op, keys: [实际下发的按键别名序列], ok: true}`（审计回显，例：order_change out=1/in=2 → `keys:["T","Y","Z"]`）；`order_change` 的工具层参数名 `swap_in`（HTTP body 仍用 `"in"`——保留字）
- **先看再打**：配合 `GET /battle_state` / `query_state`（先读从者槽位、敌方位次、isTurnBegin，再操作）
- v1 定位：按键序列包装，不改脚本内部战斗逻辑；复杂机制关接管仍以 cheat/* 为主（§2.11）

### 2.15 其余

- `GET /logs?cfg=&tail=`（tail 1~500 默认 100；`cfg=main` 取公共日志）→ `{"lines": [...], "truncated": bool}`
- `GET /templates`、`GET /templates/{group}/{name}`（base/cn/jp/reisou/grandduel 五组）

### 2.16 语义导航（令牌鉴权；状态门同 act）

三个导航工具都从 `back_to_home` 开始，适合在接管后把界面带到稳定位置。导航到进入关卡前的关卡列表，不执行最后进入，不消耗 AP；进入动作由任务启动流程负责。

| 端点 | 参数 | 说明 |
| --- | --- | --- |
| `POST /navigate/home` | `timeout?`（默认 30） | 回到主界面/终端 |
| `POST /navigate/ordeal_call` | `quest?`、`timeout?`（默认 90） | 导航到 Ordeal Call 关卡列表（进入前）；`quest` 省略用配置 `ordealQuest`，值域为 `ORDEALQUEST` 键 |
| `POST /navigate/grand_duel` | `grand_quest?`、`timeout?`（默认 90） | 导航到冠位战职阶入口；`grand_quest` 省略用配置 `grandQuest`，值域为 `IMG.GRANDDUEL` 键 |

- 任务运行中未暂停 → `409 TASK_RUNNING`（先 `task/pause`）
- 未知目标 → `400 VALIDATION`（`detail.allowed` 给出可选值）
- 超时/找不到入口 → `500 INTERNAL`；建议客户端超时大于服务端 `timeout`
- 典型用法：`task/pause` → `POST /navigate/ordeal_call` → 观察/操作 → `task/resume`

---

## 3. 错误码与应对

| HTTP / code          | 含义                                                                    | 你的动作                                              |
| -------------------- | ----------------------------------------------------------------------- | ----------------------------------------------------- |
| 400 VALIDATION       | 参数错                                                                  | 看 detail（枚举字段带 `allowed` 合法值表）          |
| 401 UNAUTHORIZED     | 令牌无效                                                                | 检查 Bearer；令牌可能被重生成                         |
| 404 NOT_FOUND        | 方案/谓词/端点不存在                                                    | 谓词名以 detect_catalog 为准                          |
| 409 TASK_RUNNING     | 任务运行中（start 重复 / act 未暂停 / plan 拒写 / disconnect 无 force） | 按 message：pause / stop / force                      |
| 409 DEVICE_NOT_READY | 无可用连接                                                              | `POST /device/connect`；仍失败=模拟器没开，通知用户 |
| 410 EVENTS_TRUNCATED | 事件超窗                                                                | detail.oldest_seq 重建基线                            |

---

## 4. 值域速查

- **TaskType**：`daily` `battle` `main` `free` `first` `kidou` `planting`（详解见 §4.1）
- **终态 status**：`completed`(1) / `terminated`(2) / `failed`(3)
- **终态 kind**：`null` 正常完成｜`STALL` 停滞｜`FUSED` 熔断｜`QUEST_STUCK` 卡关（同面回合数超阈值，§1.8）｜`CE_AMBIGUOUS` 多开进程歧义且无法按实例号解析（终态带 candidates，预登记后 restart，§1.7）｜`MAINTENANCE` 维护｜`DATA_UPDATE` 数据更新｜`USER_STOP` 用户停止｜`FORCE_STOP` 强制结束｜`PRECHECK_FAIL` 启动预检失败（模拟器/游戏没开——先 device/connect 或通知用户）
- **configs[].status**：`running` / `paused` / `idle`
- **fuse 前兆**：`/status` 里 `fuse.value` 持续上升 = 画面识别不到，接近 `fuse.max` 将 FUSED

### 4.1 TaskType 详解（七类任务各做什么、怎么选）

| 值         | 做什么                                                                                                                                                          | 资源消耗                              | count / quest_pos                                                                  | 自动拉起                       |
| ---------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------- | ---------------------------------------------------------------------------------- | ------------------------------ |
| `battle` | **标准周回**：主界面→选助战（按 reisou 礼装）→编队→战斗循环（内存强化/清敌/选卡）→结算→连续作战                                                      | AP（耗尽按 eat_apple/use_up_ap 策略） | count=场次（缺省配置 battle_count）；quest_pos=初始关卡位 0~2                      | ✗                             |
| `daily`  | **日常**：抽每日免费（free_daily）→按 daily_quest 分支进「白纸化地球」（ordeal_quest 指定关卡）或「冠位戴冠战」（grand_quest）→刷到**风暴罐耗尽**；选「种苹果」时只种苹果不进入战斗 | 风暴罐（不是 AP！）                   | **count 不生效**——场次=当前风暴罐数，罐尽自然结束                          | ✓ 模拟器+游戏                 |
| `main`   | **过主线**：主界面逐个进下一主线关，剧情按 skip_plot 跳过/朗读，直到章节通关                                                                              | AP                                    | 手册口径：持续推进到章节通关或不能继续，与 count 基本无关（除非 use_up_ap 控体力） | ✗ |
| `free`   | **清理 Free 本**：找 Free 关卡红点逐个进关清理                                                                                                            | AP                                    | count                                                                              | ✗                             |
| `first`  | **刷首通**：遍历关卡列表打未首通的（领首通奖励，无奖励关不适用），全领完自然结，主要适用于幕间本、强化本、进阶管卡和所有拿一次性奖励的情况                | AP                                    | count                                                                              | ✗                             |
| `kidou`  | **仅启动游戏**：拉起到主界面任务列表；遇上次遗留的未完成战斗会自动打完那一场；不做其他                                                                    | 无                                    | 均不生效                                                                           | ✓ 模拟器+游戏                 |
| `planting` | **种苹果**：进入强化菜单按可种数量种苹果合成体力；无可种苹果时正常结束                                                                                      | 苹果                                  | 均不生效                                                                           | ✓ 模拟器+游戏                 |

选择指引：

- **监督循环收到 `PRECHECK_FAIL`**：说明模拟器/游戏没开——只有 `daily`/`kidou`/`planting` 会自动拉起；先 `device/connect` 试连，或直接用 `kidou` 把游戏拉起来再启动目标任务
- daily 的关卡选择在**配置**里（daily_quest/ordeal_quest/grand_quest），不在任务参数里——要换本先 `PATCH /plans`
- main/free/first 启动时自动带剧情选项监控线程；main 经 API 启动缺省跳剧情（skip_plot 预置 true，想看剧情带 `config_override.skip_plot=false`）

**各任务类型的已知边界**（来自产品手册——预判哪些本会出 STALL/需要你介入）：

- **复杂机制关是 AI 接管的核心场景**：手册原话"复杂机制关可能不能正常通关，建议手动（修改）根据机制完成"——自动战斗反复 STALL 的本，切换到 pause + cheat 手动打；触发 `QUEST_STUCK`（同面回合数超阈值卡关）按 §1.8 处置，不要无脑 restart 重撞同一机制
- `main`：地图缩放必须保持进图默认（缩放过的要重进图）；已知需人工干涉点——四特异点（雾遮挡）、六（风沙）、七（提亚马特遮挡）、终局特异点（柱子战）、LB2/LB5 多处强制马修编队、LB6 18-5 需手动放妖兰群体宝具 / 24-6 需送死、LB7 ORT 终战建议手动、奏章二多选项找线索、奏章四码头
- `free`：第七异闻带地图不适配（可手动选关固定三次）
- `first`：进阶关"狼人杀"等机制关可能卡关；部分边缘位置关卡/通关后回地图需手动点一下；强制马修助战会卡
- `daily`：白纸化部分关卡依赖奏章Ⅱ解锁（至少通关奏章Ⅰ）；冠位战需先打认定战（未打会自动打，耗时变长）；默认 1 号编队

---

## 5. 完整工作流示例

### A. 日常监督（主循环）

```json
① GET /status                                  → 选 cfg，确认 device.connected
② POST /device/connect {"cfg":"日常号"}
③ POST /task/start {"cfg":"日常号","task":"daily","wait":true}
   ← {"kind":null,"status":"completed"}        → 收工
   ← {"kind":"FUSED","shots":["Fuse_00_xxx"]}  → 见 B
```

### B. FUSED 恢复（陌生界面）

```json
① GET /shots/Fuse_00_xxx                       → 看是什么弹窗
② POST /act/tap {"cfg":"日常号","pos":[0.97,0.05]}
③ POST /task/restart {"cfg":"日常号"} → 回主循环
```

### C. STALL 介入（卡编队/特殊机制关）

```json
① POST /task/pause {"cfg":"日常号"}
② GET /battle_state?cfg=日常号
③ POST /cheat/enhance_from_screen {"cfg":"日常号"}
   POST /act/press {"cfg":"日常号","key":"SPACE"}
④ POST /task/resume {"cfg":"日常号"}
```

### D. 临时改参再跑（一次性用 config_override，不落盘）

```json
① POST /task/start {"cfg":"日常号","task":"battle","wait":true,
                    "config_override":{"battle_count":10,"fuse_frames":90}}
   → 覆盖仅本轮生效，终态自动恢复原值（§2.7）；要持久保存才 PATCH /plans/日常号
```

### E. 多开预选（第二个模拟器实例，全程无弹窗）

```json
① GET /cheat/status {"cfg":"二号机"}
   ← candidates:[{pid:4812,start:"14:22:05",owner:null,last_used:"二号机",enabled:true}, …]
② POST /device/connect {"cfg":"二号机","pid":4812}      → pid_claimed:true（占用已登记）
③ POST /task/start {"cfg":"二号机","task":"battle","wait":true}
   → 直接受理；资源消耗策略由你自行判断（§1.4）
```

### F. QUEST_STUCK 处置（卡关，AI 接管核心场景）

```json
① POST /task/start {"cfg":"日常号","task":"battle","wait":true,
                    "config_override":{"eat_apple":"金苹果"}}
   ← {"kind":"QUEST_STUCK","shots":["QUEST_STUCK_2026-11-22_10.15.00.123/shot_001.png",
                                    "QUEST_STUCK_2026-11-22_10.15.00.123/shot_002.png"], …}
② GET /shots/QUEST_STUCK_2026-11-22_10.15.00.123/shot_001.png   → 触发帧 + 第二帧对比（画面是否在动）
③ GET /plans/日常号 → "quest_notes":"3面智性敌每回合叠buff，先杀辅助位"   → 有思路
④ POST /task/pause {"cfg":"日常号"} → GET /battle_state → POST /cheat/kill_all … 手动代打
   （quest_notes 与截图都无思路 → 不 restart 重撞同一机制，直接上报用户）
```

---

### G. 进程歧义处置 + 确认任务真的停了

```http
① POST /task/start {"cfg":"二号机","task":"kidou","wait":true}
   ← {"kind":"CE_AMBIGUOUS","code":2,"status":"terminated",
      "reason":"多个空闲模拟器进程且无法按实例号解析，需指定附加目标：…",
      "candidates":[{"pid":31472,"start":"19:55:55","enabled":true},
                    {"pid":33184,"start":"21:50:05","enabled":true}], …}
   # 你启动的任务永不弹人工选择窗——歧义无法自动解析时触发即停，候选随终态返回
② POST /device/connect {"cfg":"二号机","pid":33184}    → pid_claimed:true（按 start 启动时间辨认归属）
③ POST /task/restart {"cfg":"二号机"}                  → 全参重放，附加命中预登记
④ POST /task/stop {"cfg":"二号机"}                     → {"stopped":true,"exited":true}
   # exited:false 才是异常：任务线程超时未退出——如实上报并查 /logs，不要重复盲调
```

## 6. 领域知识（影响你的决策，来自产品手册）

**助战/礼装规则**（`reisou` 配置的行为）：

- 最多四种候选礼装，检测到任一即选
- 候选含「event_ce」时 = 不挑助战（选列表第一个）
- 检测到冠位助战时，选满足候选列表其中两项的助战

**多开占用**：同一模拟器实例同时只能被一个配置占用（init 会拒绝）；多开 = 多个模拟器实例 + 多个配置。第二个配置撞同一实例 → 终止（非 PRECHECK_FAIL，看 reason）。CE 附加进程占用同源判定（pid 预登记与自动选择同在附加串行段内，不会双占）；进程归属判定与歧义处置见 §1.7（API 驱动的流程不弹人工窗）。

**游戏内建议设置**（影响脚本效率与识别率）：助战**筛选**开启（大幅加快礼装查找）；**加快敌人消失速度**；**战斗二倍速**。

**模拟器要点**：

- MuMu **必须关闭后台保活**（否则截图异常）；**不要用安卓 15 版**（内存修改可能失效——cheat 全失败时先查这个）
- 分辨率 16:9、≥1280×720
- 连接慢且报 `socket connection broken` → 卸载模拟器内的 yosemite 应用后重试

**排障速查**：

- cheat 全部失败 → 模拟器版本（安卓15?）/模拟器多开附加进程不对/ 游戏更新导致 offset 变化（等应用更新）
- FUSED 反复出现 + 截图看起来正常 → UI 改版（对比 `/templates` 与截图）或分辨率不符
- 任务以 `CE_AMBIGUOUS` 结束 → 多开进程歧义：从终态 candidates 选 pid → `device/connect` 预登记 → `task/restart`（§1.7）
- `status` 里 `device.pending_dialog` 有值 → 界面启动的任务卡在人工弹窗上：`device/connect` 带候选 pid 代答，或 `task/stop` 结束它
- `task/stop` 返回 `exited: false` → 任务线程超时未退出：如实上报并查日志，不要重复盲调

**挂机计划（HALT）**：任务结束后等待 AP 恢复自动继续循环；**不支持 daily/kidou**；API 侧暂无对应端点（用户在 UI 设置）。

---

## 附录 A. 按键别名（act/press 与 battle 工具用）

`F1`~`F10` 选编队｜`1`~`5` 指令卡/技能目标/苹果｜`6` `7` `8` 宝具卡/剧情选项/第一个关卡｜`Q` `W` `E` `R` 御主技能（W 兼剧情选项/金苹果）｜`T`~`P` 换人礼装位｜`A`~`L` 从者技能（`F`取消 `K`确认/铜苹果）｜`Z` 确认换人/关闭｜`X` 不加好友｜`C` 撤退｜`V` 下拉苹果列表｜`B` `N` `M` 御主任务/每周任务/十连｜`ESC` 返回｜`SPACE` 下一步/选卡/菜单｜`BACK` 跳过剧情｜`SEMICOLON` 刷新助战｜`NUM4`~`NUM9` 选敌（NUM7 兼返回/关闭）｜`LEFT/UP/RIGHT/DOWN` 方向

## 附录 B. 权限

不划分 scope：任何有效令牌拥有全部端点权限（401 仅表示令牌无效）。权限细分（只读/可写等）由插件/调用方自行控制；状态门与运行中拒写作为运行一致性保护保留。
