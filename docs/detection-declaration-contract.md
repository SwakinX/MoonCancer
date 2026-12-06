# 识别声明契约（detect.json）

> 读者：维护 `assets/config/detect.json` 与 `assets/config/detect.<REGION>.json` 的人与 AI。
> 解释器（`MoonCancer/scripts/detect/defs.py`）与目录生成器（`devTools/gen_detect_meta.py`）
> 按本契约实现；schema、字段、语义、校验、维护流程以本文件为准。

## 1. 概念

**识别声明（predicate）**：一个具名的识别树，运行时对当前帧求值，返回布尔 / 坐标 /
数值。简单识别（单模板、单 OCR）与组合识别（And/Or 树）都在声明文件中表达；含程序
逻辑（参数计算、循环、文本解析、副作用）的谓词不属于声明体系，由 Python 实现。

谓词名即方法名：加载后挂为检测类的公开方法，脚本、`query_state`、`detect_catalog`
直接按名调用，声明实现与 Python 实现对外无差别。

## 2. 文件布局

| 文件 | 必需 | 作用 |
|---|---|---|
| `assets/config/detect.json` | 是（缺失启动失败） | 基准声明，对所有区域实现生效 |
| `assets/config/detect.<REGION>.json` | 否（缺失=无覆盖，正常态） | 区域覆盖，仅对该区域实现生效；注册区域：`CN`、`JP`（新增区域直接加文件） |

- 编码 UTF-8，顶层结构 `{"version": 1, "predicates": { <谓词名>: <条目>, ... }}`。
- 目录与元数据消费的永远是**合并视图**（§7）；不要依据"某字段只在覆盖文件里"推断
  其他区域行为。

## 3. 谓词条目

```jsonc
"<谓词名>": {
  "desc": "一句话说明检测什么",
  "tags": ["可选分组标签"],
  "returns": "bool",
  "recognition": { }
}
```

| 字段 | 必填 | 规则 |
|---|---|---|
| 谓词名（`predicates` 的键） | ✓ | 合法 Python 标识符（即方法名）；行为条目与既有方法重名 → 加载失败 |
| `recognition` | ✓ | 识别树，见 §4；唯一可省略形态见 `impl` |
| `returns` | ✓ | 返回词表：`bool` / `pos` / `pos_list` / `int` / `int_list` / `str` / `any`；须与 recognition 形态一致（§8） |
| `desc` | ✓ | 一句话，进入检测目录，供 AI 与人理解谓词用途 |
| `tags` | | 字符串数组，目录分组用 |
| `impl` | | 仅 `"python"`：**注记条目**——不定义行为（不得携带 recognition），只提供该 Python 保留谓词的目录元数据；名称须指向已存在的 Python 方法 |

无 `regions` 字段：区域维度由文件布局表达——基准条目全域生效，区域覆盖只影响单区域
（§7）。

无 `side_effect` 字段：声明谓词恒为只读（识别不落盘、不触输入）。命中存档
（archive）是 Python 保留谓词的行为，目录归类由代码白名单
（`api/whitelist.ARCHIVE_SIDE_EFFECT`）维护，不经过声明文件。

## 4. recognition 节点

节点由 `algorithm` 区分。共通可选字段：`roi`（§5）、`refresh`（§6）。

### 4.1 TemplateMatch —— 模板匹配

```jsonc
{ "algorithm": "TemplateMatch",
  "template": ["SKIP", "CANTSKIP"],
  "roi": [0.877, 0.013, 0.992, 0.1],
  "threshold": 0.02 }
```

| 字段 | 缺省 | 说明 |
|---|---|---|
| `template` | 必填 | 模板**注册名**数组（≥1），不是文件路径。运行时经当前区域模板组解析，区域组缺名自动回退基础组；加载时对照 `assets/images`（根/`cn`/`jp`）静态校验存在性 |
| `roi` | 全屏 | §5 |
| `threshold` | `0.05` | 匹配距离阈值，**越低越严**（归一化平方差距离；0.05 即允许 ≤5% 距离）。多模板逐个比对，共用同一阈值 |

结果形态由条目 `returns` 唯一决定（无独立 mode 字段），与模板数组合：

| returns | 单模板 | 多模板 |
|---|---|---|
| `bool` | 是否命中 | 任一命中（取最佳匹配的真值） |
| `pos` | 命中坐标 | 最佳命中的坐标（未命中为 False，调用方按真值判断） |
| `pos_list` | 全部命中点列表 | 不允许（校验拒绝） |

### 4.2 OCR —— 文本识别

```jsonc
{ "algorithm": "OCR",
  "expected": ["通关", "达成", "達成", "クリア"],
  "roi": [0.6, 0.74, 0.8, 0.9],
  "single": true,
  "match": "contains" }
```

| 字段 | 缺省 | 说明 |
|---|---|---|
| `expected` | 按 returns | 词表（字符串数组）。`returns: bool` 时必填；`int/int_list/str` 形态禁止出现 |
| `roi` | 全屏 | §5 |
| `single` | `false` | `false` 取 roi 整段合并文本；`true` 取单行文本（单行控件用，避免跨行误拼） |
| `match` | `"contains"` | 文本判定方式，见下 |

判定语义：

- **contains（缺省）**：识别文本**包含**词表中任一词即命中（子串包含，不分词）。
  词表同时放简繁/日文变体是惯用法（如 `["达成", "達成", "クリア"]`）。
- `returns: "int"` / `"int_list"`：数值读取形态——读取 roi 内数字，返回 int / int 列表；
  此时 `expected` 禁止，`single`/`match` 无效。
- `returns: "str"`：原样返回识别文本；此时 `expected` 禁止。
- `match: "exact"`：预留能力（§9），当前使用即校验拒绝。

### 4.3 And / Or —— 组合

```jsonc
{ "algorithm": "Or",
  "any_of": [
    { "algorithm": "OCR", "expected": ["选择", "SELECT"], "single": true, "roi": [0.055, 0.38, 0.465, 0.45] },
    "isFree"
  ] }
```

- `And` 用 `all_of`，`Or` 用 `any_of`；数组至少 1 项。
- 子节点两种形态：**内联识别节点**，或**谓词名字符串引用**——可引用其他声明谓词，
  也可引用 Python 保留谓词（跨源组合）。
- 求值按书写顺序、**短路**进行（Or 命中即停、And 未中即停）。
- 子节点不携带 `returns`（组合结果恒 bool）。
- 谓词名引用在挂载期解析：声明表内名字，或检测类上的 Python 保留谓词（**跨源组合**）；
  引用不存在 → 启动失败。允许前向引用。
- 条目 `returns: "any"`：按节点形态缺省（TemplateMatch → 命中真值、OCR contains →
  命中真值）；一般不必用，优先写具体形态。

## 5. roi 规范

- 形态：**归一化角对 `[x1, y1, x2, y2]`**，取值 0~1，原点左上。
- 约束：`x1 ≤ x2`、`y1 ≤ y2`；任一值 `> 1` 校验直接拒绝并提示归一化。
- **不是** `[x, y, w, h]` 像素写法（MAA pipeline 习惯）——这是本体系最高频的笔误来源。
- 缺省（字段省略）= 全屏 `[0, 0, 1, 1]`。
- 取值方法：`detect.show()` 预览点击拾取相对坐标，或参照既有条目同界面的 roi。

## 6. 帧语义（refresh）

- 每个原子节点求值可截新帧（`refresh` 缺省 `true`）或复用当前帧（`false`）。
- And/Or 链中多个子节点比较**同一画面**时：首节点保持缺省取新帧，后续节点写
  `"refresh": false`，一帧多次比对，省截屏开销与帧间错位。

## 7. 区域覆盖合并

区域差异一律用覆盖文件表达，合并规则（按谓词名逐条）：

1. 名字在基准中存在 → **字段级合并**：dict 字段递归合并，标量/数组整体替换；
2. 名字仅在覆盖文件中 → 该区域新增谓词（只在该区域实现上挂载）；
3. 基准中有而覆盖未提及 → 全区域使用基准。

挂载规则：基准挂公共检测实现（所有区域可用）；`detect.JP.json` 挂 JP 实现，同名方法
在 JP 下自动优先。CN/JP 配置同时运行互不影响。

示例——JP 只改词表、roi 继承基准：

```jsonc
// detect.json（基准）
"isQuestOPen": {
  "desc": "检测是否开放", "returns": "bool",
  "recognition": { "algorithm": "OCR", "expected": ["后开放"], "roi": [0.6, 0.12, 1, 0.37] }
}

// detect.JP.json（覆盖：只写差异；合并后 JP 的 expected 为 ["後開放"]，roi/algorithm 继承基准）
{ "version": 1,
  "predicates": {
    "isQuestOPen": { "recognition": { "algorithm": "OCR", "expected": ["後開放"] } }
  } }
```

注意：**数组整体替换**——要改 `any_of` 的第 2 项必须重写整个数组，不能只写一项。

## 8. 加载校验

启动时对合并后整表校验，任一失败即启动失败；错误消息定位到
`<文件>: predicates.<谓词名>.<字段路径>`。

| 检查 | 规则 |
|---|---|
| version | 必须 `1`；更高版本拒绝（由新版程序处理） |
| 谓词名 | 合法 Python 标识符；与既有方法重名 → 拒绝 |
| roi | §5 约束 |
| 模板名 | 存在于 `assets/images`（根 / `cn` / `jp`） |
| returns 一致性 | `int`/`int_list` → 单原子 OCR 数值形态；`pos_list` → TemplateMatch 单模板；`pos` → TemplateMatch |
| impl | 枚举 `python`；注记条目不得携带 recognition，名称须指向已存在的 Python 方法 |
| match | 枚举：`contains/exact` |
| 引用解析 | And/Or 中字符串引用必须可解析（整表范围，含覆盖新增） |
| 预留命名 | §9 清单内的名字 → 明确"未实现"错误 |

## 9. 预留（当前使用即报错）

- `ColorMatch`（颜色识别）、`FeatureMatch`、`Not`
- `match: "exact"`
- `reisou/`、`grandduel/` 模板组前缀

需要时先扩解释器与校验器，再在声明中使用；不要抢注字段名。

## 10. 基准示例（现状全文语义参考）

```jsonc
{
  "version": 1,
  "predicates": {
    "isNeedFormationServant": {
      "desc": "检测是否需要编队",
      "tags": ["编队"],
      "returns": "bool",
      "recognition": {
        "algorithm": "Or",
        "any_of": [
          { "algorithm": "OCR", "expected": ["选择", "SELECT"], "single": true,
            "roi": [0.055, 0.38, 0.465, 0.45] },
          { "algorithm": "OCR", "expected": ["自动编成", "自動編成"],
            "roi": [0.6, 0.74, 0.8, 0.9] }
        ]
      }
    },
    "isSkip": {
      "desc": "检测是否存在跳过按钮（SKIP/CANTSKIP 双模板择一匹配）",
      "tags": ["剧情"],
      "returns": "pos",
      "recognition": {
        "algorithm": "TemplateMatch",
        "template": ["SKIP", "CANTSKIP"],
        "roi": [0.877, 0.013, 0.992, 0.1],
        "threshold": 0.02
      }
    },
    "isChapterClearance": {
      "desc": "检测是否通关",
      "returns": "bool",
      "recognition": { "algorithm": "OCR", "expected": ["通关", "达成", "達成", "クリア"] }
    }
  }
}
```

## 11. 维护流程

1. 修改 `detect.json` / 覆盖文件；
2. `uv run python devTools/gen_detect_meta.py` 重刷检测目录（改完必跑；`--check` 验一致性）；
3. 生效：**免重启**——每轮任务启动自动检测声明变更并重挂（校验失败保旧表不中断任务，
   改坏文件不会拖垮运行中的任务；文件再变更时自动重试）；
4. 行为敏感的谓词：实机过一遍对应界面确认命中/未命中符合 `desc` 语义。

### AI 维护须知（高频错误）

- **roi 写成像素 `[x,y,w,h]`** → 校验拒绝；永远归一化角对 `[x1,y1,x2,y2]`。
- **threshold 当置信度写**（0.9+，越高越好）→ 方向反了；本体系是距离阈值，越低越严。
- **期待全等匹配** → 当前只有 contains 子串包含；`exact` 未实现。
- **用文件路径当模板名** → 用注册名（如 `SKIP`），路径解析由模板层负责。
- **把点击/等待/流程编排写进 recognition** → 不支持；流程逻辑留给 Python。
- **数组想"改第 2 项"** → 数组整体替换，重写整段（§7）。
- **新建谓词不写 `desc`/`returns`** → 必填，目录质量依赖它们。
- **改 Python 保留谓词的描述/分组** → 改 detect.json 里对应的 `impl: "python"`
  注记条目（目录元数据随声明单源，无独立描述文件）。
