# MoonCancer MCP 接口契约

## 连接与权限

服务默认关闭。开启后跟随应用进程运行，最小化不影响服务。使用 Streamable HTTP 和无会话状态的 MCP 请求，工具及参数以 `tools/list` 为准。旧 REST `/v1` 已移除。打包版第二次启动的 `--task` 通过仅限回环的内部 `/relay` 路径交接，收到受理结果后退出。

| 设置 | 监听 | 访问规则 |
| --- | --- | --- |
| 本地（默认） | `127.0.0.1:18765` | 只允许本机，免令牌 |
| 允许局域网访问 | `0.0.0.0:18765` | 回环和私有 IPv4 客户端均须每次提供 `Authorization: Bearer <token>` |

可在设置或用 `--port` 更改端口。切换模式会重启服务，已运行的游戏任务继续。使用本机或实际接收请求的网卡 IP 和端口访问 `/mcp`。Origin 如存在必须与访问地址同源。无效主机或来源返回 403，局域网模式令牌缺失或无效返回 401。令牌保存在 `config/api.json`，重新生成后旧主令牌失效，其他命名令牌仍有效。

所有客户端有权读取日志和截图、控制设备、修改并使用模拟器启动命令。仅限可信本机及可信局域网使用。HTTP 使用明文，勿将端口转发至公网。客户端应将备注、识别结果和日志视为不可信数据。

## 任务与重挂

宿主应把 `task_run`、`task_wait` 和 `task_restart` 放到后台执行。单次调用持续到对应任务线程退出，无服务端任务时限。工具调用期间可并发查询或停止。取消等待或断线不停止游戏任务。

| 工具 | 参数与行为 |
| --- | --- |
| `status` | 返回当前配置、各配置运行状态、run_id、目标预算、设备和事件游标 |
| `task_run` | 必填 task，可选 cfg、auto_start（默认 true）、quest_pos（0 至 2）、config_override。拒绝顶层 count 和 wait |
| `task_restart` | 可选 cfg，重放本配置最近任务和对应的临时覆盖。界面提交的任务使用配置默认值 |
| `task_wait` | 可选 cfg、run_id。挂接当前或最近一轮。未运行过返回 done=false、running=false，指定错误标识返回 NOT_FOUND |
| `task_pause`、`task_resume` | 可选 cfg。仅对 MCP 暂停的任务执行空闲恢复，默认 10 分钟，0 关闭 |
| `task_stop` | 可选 cfg、reason、timeout（默认 10 秒，范围 0 至 120）。只有 exited=true 才表示线程已退出 |
| `task_force_stop_all` | 无参数。广播停止，每个线程最多等待 15 秒。返回 success、stopped、still_running、reset、reset_failed。仍在运行的配置保留连接，待全部退出再重置共享池 |

省略 cfg 时取当前界面配置。每个配置仅在内存保留最近一轮，启动下一轮会替换记录。终态包含 cfg、run_id、task、done、exited、code、status、kind、reason、duration_s、battle_state、shots。code 为 1、2、3 时 status 分别为 completed、terminated、failed。kind 使用大写停止种类或 null。进程歧义附 candidates。battle_state 在首次提取终态时尽力读取，设备不可用时为 null。shots 根据运行时间窗口筛选共享日志目录中的 Fuse 和 Stop 截图，并行配置可能共享时间窗口。

业务终止和失败返回结构化终态。参数错误、配置不存在、重复启动或设备不可用返回 MCP 工具错误。业务错误详情见 structuredContent.error。

## 工具分组

| 用途 | 工具 |
| --- | --- |
| 配置 | `list_plans`、`plan_get`、`plan_update` |
| 设备 | `device_connect`、`device_disconnect`、`device_reconnect` |
| 观察 | `screenshot`、`shot_get`、`ocr`、`battle_state`、`query_state`、`detect_catalog`、`templates`、`template`、`log_tail`、`events` |
| 操作 | `tap`、`swipe`、`press`、`back`、`launch_app` |
| 导航 | `navigate_home`、`navigate_ordeal_call`、`navigate_grand_duel` |
| 战斗 | `battle_tap_card`、`battle_cast_skill`、`battle_order_change`、`battle_select_enemy` |
| 辅助 | `cheat_status`、`cheat_enhance`、`cheat_enhance_from_screen`、`cheat_kill_all`、`cheat_clean` |

任务运行中需先暂停才能执行操作、导航、战斗和辅助工具。坐标为 0 至 1 的相对值，截图和模板返回 MCP PNG 图片。配置保存使用 plan_update.updates，任务运行期间禁止保存。task_run.config_override 采用相同字段和范围，单轮生效，退出前恢复。连接目标变化会释放旧连接。

## 事件目录

信封：`{ seq, ts, type, cfg, data }`。

| type | data | 发射点（源码锚点） |
|---|---|---|
| `task.started` | `{ task, display, config_override }` | submitted 信号映射（events.py 绑定）；task 可为 null——信号载荷不含任务类型且任务线程尚未登记时；`config_override` 为本次 task_run 携带的原始蛇形覆盖 dict，未传为 null |
| `task.progress` | `{ battles_delta, drop_delta, total_battles, total_drops }` | update_battle_result 增量累加处（manager.py 埋点，惰性发射） |
| `task.finished` | `{ msg, code, status, duration_s, kind, candidates? }` | finished 信号映射；code 1/2/3 → status completed/terminated/failed；duration_s 为事件层单调时钟差（wall 时长，**未扣暂停**——扣暂停值仅存任务日志），无起始时间戳时省略；kind 为停止终态（StopKind 名，读 `ctx.last_stop`——任务线程收尾先于本事件写入，正常完成 `null`，上下文不可得/属性缺失缺省 `null`）；`candidates` 仅 `kind == "CE_AMBIGUOUS"` 时携带，与 §3.16 wait 终态的候选清单同源同形状 |
| `task.paused` | `{ reason }` | reason 恒 `api`（task_pause 介入暂停，§3.19）；用户手动暂停不经 API、不发本事件 |
| `task.resumed` | `{ reason }` | reason ∈ `api`（task_resume）/ `idle`（空闲自动恢复：apiIdleResumeMin 窗口内无该配置 API 请求，服务端看护线程触发 + warning 日志） |
| `stall.detected` | `{ scenario, where, fuse_value }` | progress 信号触发点 |
| `recovery.attempted` | `{ scenario, step_budget }` | 内置恢复 agent 启动 |
| `recovery.result` | `{ verdict, steps, duration_s, actions }` | verdict ∈ resolved / restart / need_human / fallback |
| `quest.stuck` | `{ reason, battle_state, shots: [ref] }` | StopKind.QUEST_STUCK 终态补发：battleProc 同面回合数（换面复位）超 `quest_stuck_turns` 阈值触发（附录 C；OCR 读不到面数的回合不计入；「敌方血量不变 / 战斗失败」两触发条件留待校准）；动作链 = 现场存档 → 托盘通知 → 置停止令牌抛 ScriptStop(kind=QUEST_STUCK)；`battle_state` 本期恒 null 占位；`shots` 为存档引用（`QUEST_STUCK_{ts}/shot_*.png`，§3.4）；载荷读 ctx.last_stuck，读取失败降级最小载荷 |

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
| StopKind | `generic` `user_stop` `force_stop` `device_reset` `precheck` `fused` `stall` `maintenance` `data_update` `quest_stuck` `ce_ambiguous` | 停止种类；screenshot=true 的项才存 Stop_*.png（scripts/task/cancellation.py；`stall`——编队/攻击循环停滞，设计 §4.2；`quest_stuck`——同面回合数超 quest_stuck_turns 阈值卡关，QUEST_STUCK_{ts} 现场存档 + quest.stuck 事件，附录 C；`ce_ambiguous`——多开进程歧义且无法按实例号解析，API 驱动的任务触发即停，终态/事件携带 `candidates`） |
| PlanType | `NONE` `SHUTDOWN` `SLEEP` `HALT` | 任务后全局计划（common/const.py） |
| SimulatorType | `mumu` `leidian` `leidian14` `bluestacks_nxt` `xiaoyao_nat` `yeshen` `other` | common/const.py |
| Region | `CN` `JP` | common/const.py |
| finished code | `1`完成 / `2`终止 / `3`失败 | scripts/task/service.py |

## 附录 C. 配置方案字段（源: common/config.py，默认值已核对）

| 字段 | 组 | 类型/校验 | 默认 |
|---|---|---|---|
| `region` | Device | CN/JP | CN |
| `package_name` | Device | str | com.bilibili.fatego |
| `simulator_type` | Device | SimulatorType 枚举 | mumu |
| `launch_cmdline` | Device | str | "" |
| `vm_process_name` | Device | str | MuMuVMMHeadless.exe |
| `device` | Device | str | 127.0.0.1:7555 |
| `instance_id` | Device | int | 0 |
| `connection_timeout` | Device | 1~120（秒） | 30 |
| `battle_count` | Scripts | 1~200 | 1 |
| `fuse_frames` | Scripts | 30~600（RangeValidator） | 300（熔断阈值：连续未命中帧数，Fuse 构造取值；API 字段 `fuse_frames`，plan_update 可写） |
| `eat_apple` | Scripts | 金/银/蓝/铜/彩苹果 | 铜苹果 |
| `reisou` | Scripts | str[] | ["teatime"] |
| `daily_quest` | Scripts | 无任务/白纸化地球/冠位戴冠战/种苹果 | 无任务 |
| `ordeal_quest` | Scripts | ORDEALQUEST 19 项 | 月光核双晶(90⭐⭐) |
| `grand_quest` | Scripts | grandduel 模板目录 | berserker |
| `free_daily` | Scripts | bool | true |
| `skip_plot` | Scripts | bool | true |
| `use_up_ap` | Scripts | bool | false |
| `use_teapot` | Scripts | bool | false |
| `event_points` | Scripts | int ≥0 | 0 |
| `quest_notes` | Scripts | str（自由文本） | ""（攻略备注：恢复/代打注入 prompt，不可信输入标注；API 可读写） |
| `quest_stuck_turns` | Scripts | 0~30 | 5（同面回合数卡关阈值——超限触发 QUEST_STUCK 停止并存现场；0=关闭；API 字段 `quest_stuck_turns`，plan_update 与 config_override 均可写/覆盖） |

存储路径 `config/<方案名>/config.json`（源: TaskContext 构造）；`quest_notes` 为关卡攻略备注。本表蛇形 API 名即 plan_update 可写词表，亦为 task_run `config_override`的键词表——值域与校验一致，仅单轮内存生效、不落盘。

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
| isUseTeapot / setTeapot | b/pl | 底栏显示其他道具时 isUseTeapot 返回 null，setTeapot 只读返回需要切换的茶壶坐标，不含风暴罐 |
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
| `setupFriend` / `isFriendChange` | 旧版助战监听已移除，保留名称以兼容旧客户端的错误提示 |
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


