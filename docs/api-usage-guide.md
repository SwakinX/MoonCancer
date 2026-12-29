# MoonCancer MCP 接入指南

在设置中开启 **MCP 服务**。默认只允许本机访问，地址为 `http://127.0.0.1:18765/mcp`。在「服务地址与端口」卡片中可修改端口或点击「复制地址」。运行中修改端口需重启 MCP 服务，生效前复制的是当前监听地址。局域网模式下如有多张网卡，请选择客户端能访问的网卡。令牌需单独复制。支持 mcpServers 格式的客户端可使用以下配置。

```json
{
  "mcpServers": {
    "MoonCancer": {
      "url": "http://127.0.0.1:18765/mcp"
    }
  }
}
```

从另一台电脑访问时，打开 **允许局域网访问**，复制局域网访问令牌。将地址换成运行 MoonCancer 的电脑的实际私有 IPv4 和端口。此模式下本机客户端也要提供令牌。

```json
{
  "mcpServers": {
    "MoonCancer": {
      "url": "http://192.168.1.20:18765/mcp",
      "headers": {"Authorization": "Bearer <替换为访问令牌>"}
    }
  }
}
```

**权限提示** 所有获得访问权的客户端都能修改模拟器启动命令并启动程序。本地模式下任意本机进程均可调用。局域网令牌经 HTTP 明文传输，仅在可信网络开启。

## 让 AI 协助配置

1. 调用 `status` 确定配置名称，再用 `plan_get` 读取当前参数。核对模拟器安装目录、实例编号和对应的设备地址。
2. 试运行时用 `task_run` 的 `config_override`。下例启动命令和地址仅作格式演示，实际参数以本机为准。

```json
{
  "cfg": "默认",
  "task": "kidou",
  "config_override": {
    "simulator_type": "mumu",
    "launch_cmdline": "\"C:\\MuMu\\MuMuManager.exe\" control -v 0 launch",
    "device": "127.0.0.1:7555",
    "instance_id": 0,
    "connection_timeout": 45
  }
}
```

3. 确认参数正确后，调用 `plan_update`，将上述 config_override 对象作为 updates 传入。运行中的配置禁止持久写入。保存后用 `plan_get` 复查，使用 `device_connect` 被动连接已启动的模拟器。还可设置 `vm_process_name`、`package_name` 和 `region`。
4. 只想临时改变场次时，直接调用 `task_run`。

```json
{"cfg":"默认","task":"battle","config_override":{"battle_count":50}}
```

## 后台执行与接管

`task_run`、`task_restart` 和 `task_wait` 必须从首次调用起就在宿主后台执行。DSH 使用 [mooncancer 技能](https://github.com/SwakinX/mooncancer-skill) 的 `scripts/Invoke-MoonCancerTask.ps1`，将 `run_in_background=true` 传给 `pwsh`。脚本默认连接本机 18765 端口。自定义地址通过 `MOONCANCER_MCP_URL` 指定，局域网模式还需在脚本环境中安全提供 `MOONCANCER_MCP_TOKEN`。其他工具仍通过宿主直连。

客户端需允许足够长的超时。任务线程退出时工具直接返回结果，无需定时唤醒或轮询。支持 battle 周回、daily 日常、main 主线、free 自由本、first 首通、kidou 启动和 planting 种苹果。daily 由配置和资源决定次数。任务会使用配置中的资源消耗策略，启动前请核对。

- 断线或切换网络模式后先用 `status` 核对任务，调用 `task_wait` 并传入 cfg 和 run_id。不要重复启动。
- 收到 FUSED、STALL 或 QUEST_STUCK 时，先检查 `shot_get`、`events` 和 `log_tail`，解决原因后再决定是否 `task_restart`。
- 收到 CE_AMBIGUOUS 时，核对 candidates 并用 `device_connect` 的 pid 选择正确实例。
- 停止单个配置使用 `task_stop`。仅在需要全局停止并重置时调用 `task_force_stop_all`，核对 still_running 和 reset_failed。

详见 [MCP 接口契约](api-contract.md)。

## 领域知识（影响你的决策，来自产品手册）

**助战/礼装规则**（`reisou` 配置的行为）：

- 最多四种候选礼装，检测到任一即选
- 候选含「event_ce」时 = 不挑助战（选列表第一个）
- 检测到冠位助战时，选满足候选列表其中两项的助战

**多开占用**：同一模拟器实例同时只能被一个配置占用（init 会拒绝）；多开 = 多个模拟器实例 + 多个配置。第二个配置撞同一实例 → 终止（非 PRECHECK_FAIL，看 reason）。CE 附加进程占用同源判定（pid 预登记与自动选择同在附加串行段内，不会双占）；进程归属判定与歧义处置见上文（API 驱动的流程不弹人工窗）。

**游戏内建议设置**（影响脚本效率与识别率）：助战**筛选**开启（大幅加快礼装查找）；**加快敌人消失速度**；**战斗二倍速**。

**模拟器要点**：

- MuMu **必须关闭后台保活**（否则截图异常）；**不要用安卓 15 版**（内存修改可能失效——cheat 全失败时先查这个）
- 分辨率 16:9、≥1280×720
- 连接慢且报 `socket connection broken` → 卸载模拟器内的 yosemite 应用后重试

**排障速查**：

- cheat 全部失败 → 模拟器版本（安卓15?）/模拟器多开附加进程不对/ 游戏更新导致 offset 变化（等应用更新）
- FUSED 反复出现 + 截图看起来正常 → UI 改版（对比 `templates` 与截图）或分辨率不符
- 任务以 `CE_AMBIGUOUS` 结束 → 多开进程歧义：从终态 candidates 选 pid → `device_connect` 预登记 → `task_restart`
- `status` 里 `device.pending_dialog` 有值 → 界面启动的任务卡在人工弹窗上：`device_connect` 带候选 pid 代答，或 `task_stop` 结束它
- `task_stop` 返回 `exited: false` → 任务线程超时未退出：如实上报并查日志，不要重复盲调

**挂机计划（HALT）**：任务结束后等待 AP 恢复自动继续循环；**不支持 daily/kidou**；API 侧暂无对应端点（用户在 UI 设置）。

---
