# AI_NovelGenerator 技术架构方案 v1

> 范围：生成引擎、事实层、上下文装配、多模型编排、检索与检测。
> 读者：流水线工程师、设定架构师、GUI/交互负责人、文风检测负责人。
> 结论基于仓库现状（AGPL-3.0）与已完成调研（ainovel-cli / Pagekin / InkOS）。

---

## 0. 一页结论

| 问题 | 结论 |
|---|---|
| 引擎路线 | **可行，但只把 ainovel-cli 当「架构参考 + 基准」，不把它当运行时内核**。它是 Go 程序、全自主多 Agent、自己持有 Store；直接嵌入会让 GUI 退化成看板，且我们的核心差异（结构化账本、按章拼装、去 AI 味闭环、逐章可编辑）无处落地。 |
| 生成流水线 | 采用「确定性阶段机 + 阶段内有限自主」。反向扩写拆成 S1–S6 六个阶段，每阶段产物落盘、可编辑、可单步重跑；单章走 `context → plan → draft → check → revise → commit`，提交时原子写回账本、四级摘要与索引。 |
| 多模型编排 | 按 **角色**（主笔/校验/抽取/文风/嵌入/重排）配置「模型链」，链内按云 → 云的备用 → 本地顺序降级；把错误分成 `PolicyBlocked / RateLimit / Timeout / Auth / Empty / InvalidJSON / Network` 七类，只有 `PolicyBlocked` 会锁定本章走本地，避免云地来回抖动。 |
| 检索与检测 | Chroma 三集合 + 元数据过滤 + BM25 混检 + 重排；用于设定召回、查重、一致性辅助、AI 味辅助四件事。嵌入模型变更用「索引签名」显式失效并重建，绝不允许静默混用向量；任一层失败都有明确的降级路径，最差退到「账本 + 关键词」仍可写。 |
| 第一阶段 | 做「无 GUI 的 3 章闭环 + 断点续写 + 本地兜底 + 成本日志」，用 CLI 与 pytest 验收；验收标准见 §9.2。 |

---

## 1. 现状盘点

### 1.1 现有流水线

```
主题/类型 → 核心种子 → 角色动力学 → 世界观 → 三幕架构 → 分块章节目录 → 逐章草稿 → 定稿(摘要+角色状态+向量库) → 一致性审校
```

| 环节 | 位置 | 现状 |
|---|---|---|
| 总体架构 | [architecture.py](file:///workspace/AI_NovelGenerator-7behps00/novel_generator/architecture.py) | 四步串行，`partial_architecture.json` 做阶段级断点 |
| 章节目录 | [blueprint.py](file:///workspace/AI_NovelGenerator-7behps00/novel_generator/blueprint.py) | 按 `max_tokens` 估算分块，段落文本追加写入 |
| 章节目录解析 | [chapter_directory_parser.py](file:///workspace/AI_NovelGenerator-7behps00/chapter_directory_parser.py) | 正则解析固定中文格式，字段缺失时静默返回空串 |
| 章节草稿 | [chapter.py](file:///workspace/AI_NovelGenerator-7behps00/novel_generator/chapter.py) | 拼装「全局摘要 + 角色状态 + 前 3 章摘要 + 上一章结尾 + 知识库片段」 |
| 定稿写回 | [finalization.py](file:///workspace/AI_NovelGenerator-7behps00/novel_generator/finalization.py) | 全量覆盖 `global_summary.txt`、`character_state.txt`，并写入向量库 |
| 检索 | [vectorstore_utils.py](file:///workspace/AI_NovelGenerator-7behps00/novel_generator/vectorstore_utils.py) | 固定集合 `novel_collection`，按 500 字切分，`similarity_search(k=2)` |
| 一致性 | [consistency_checker.py](file:///workspace/AI_NovelGenerator-7behps00/consistency_checker.py) | 单次 LLM 调用，把设定/状态/摘要/正文整段塞入 |
| 模型适配 | [llm_adapters.py](file:///workspace/AI_NovelGenerator-7behps00/llm_adapters.py) | 11 种接口名，其中 8 种是同一套 OpenAI 兼容实现的复制 |
| 嵌入适配 | [embedding_adapters.py](file:///workspace/AI_NovelGenerator-7behps00/embedding_adapters.py) | 6 种，与 LLM 的角色配置未打通 |

### 1.2 可以保留的资产

1. **GUI 外壳**（`ui/`，约 4500 行）与配置体系（`config_manager.py` 的多模型档案 + `choose_configs` 五个角色）已经能支撑「一个角色一个模型」，这是多模型编排的雏形。
2. **核心函数可脱离 GUI 调用**：`novel_generator` 下的函数只接收普通参数，`generation_handlers.py` 只是透传；这是做 CLI/自动化的前提。
3. **多厂商适配经验**：`check_base_url`、Ollama `/api/embeddings`、Azure 两种端点、Gemini 原生调用等边界处理可直接复用。
4. **中文提示词素材**：`prompt_definitions.py` 的 14 个模板（尤其角色状态树、章节字段）可作为新提示词库的初稿。

### 1.3 阻断性问题（必须重建而非修补）

| 现象 | 代码位置 | 后果 |
|---|---|---|
| 没有结构化账本，人物状态是一棵自由文本树 | `prompt_definitions.py` 的 `update_character_state_prompt` | 无法程序化校验「死者复生」「道具丢失后又出现」；长篇必然漂移 |
| 摘要只有一级，靠每次重写 2000 字以内的 `global_summary` | [prompt_definitions.py#L361-L376](file:///workspace/AI_NovelGenerator-7behps00/prompt_definitions.py#L361-L376) | 50 章后早期信息被挤出；无章/5 章/10 章/卷的分层 |
| 上下文是「固定拼盘」，不按本章需要裁剪 | [chapter.py#L490-L518](file:///workspace/AI_NovelGenerator-7behps00/novel_generator/chapter.py#L490-L518) | 无关设定占预算，关键伏笔反而被截断；无法回答「这章为什么这么写」 |
| 定稿全量覆盖，无 diff、无版本、无冲突检测 | [finalization.py#L79-L82](file:///workspace/AI_NovelGenerator-7behps00/novel_generator/finalization.py#L79-L82) | 一次抽取错误会永久污染角色状态，且无法回滚 |
| 草稿与终稿同一文件，中途失败只能整章重跑 | [chapter.py#L588-L590](file:///workspace/AI_NovelGenerator-7behps00/novel_generator/chapter.py#L588-L590) | 无 step 级断点，长章返工成本高 |
| 检索前先用 LLM 生成关键词，再逐组 `k=2` 检索，再让 LLM 过滤 | [chapter.py#L396-L487](file:///workspace/AI_NovelGenerator-7behps00/novel_generator/chapter.py#L396-L487) | 每章多 1–2 次 LLM 往返；无重排、无去重、无元数据过滤 |
| 向量库无嵌入签名，换模型不失效 | [vectorstore_utils.py#L87](file:///workspace/AI_NovelGenerator-7behps00/novel_generator/vectorstore_utils.py#L87) | 同维度换模型会静默产生错误召回；不同维度直接报错 |
| 适配器异常统一返回空串，上层无法区分「被拦截 / 超时 / 空回复」 | [llm_adapters.py#L118-L139](file:///workspace/AI_NovelGenerator-7behps00/llm_adapters.py#L118-L139) 等 | 「云端被内容审查拦截时自动切本地」无法实现 |
| 全量安装 `torch` + `sentence-transformers` | [requirements.txt](file:///workspace/AI_NovelGenerator-7behps00/requirements.txt) | 桌面分发体积大；本地模型应优先走外部推理服务 |

### 1.4 不可动边界

- 不修改、不提交 `config.json`、`app.log`、`vectorstore/` 与用户输出目录（`Novel_architecture.txt`、`Novel_directory.txt`、`chapters/`、`global_summary.txt`、`character_state.txt`）。
- 新引擎包不得 `import customtkinter` / `ui.*`；GUI 只能通过门面接口调用。
- 旧链路保留可回滚开关，不在同一次改动里删除旧模块。

---

## 2. 引擎路线（问题 1）

### 2.1 三个候选

| 路线 | 做法 | 优点 | 致命问题 |
|---|---|---|---|
| A. 直接嵌入 ainovel-cli | GUI 调 `ainovel-cli --headless`，读它的输出目录 | 立刻拥有 500 章级引擎；成本最低 | Go 二进制分发；引擎独占 Store 与配置（`~/.ainovel/config.json`、`{cwd}/output/novel/`）；GUI 无法安全注入「改第 37 章人物状态」；上游版本漂移即破坏集成；我们的账本与它的状态双写必然打架 |
| B. 架构级移植（推荐） | 用 Python 重写 Engine/Store/Context，借鉴其分层与机制 | 数据结构、GUI、提示词、去 AI 味全可控；可逐阶段验证 | 工作量大；需要自己踩 500 章级的坑 |
| C. 在 `novel_generator/` 上小修 | 加 JSON、加摘要 | 改动小 | §1.3 的问题都源于「无事实层 + 无装配层」，补丁解决不了；越写越难维护 |

### 2.2 结论与理由

**选 B，并用 A 做基准对照组。** 具体地：

- 生产路径：新包 `ainovel/`（纯 Python，无 GUI 依赖），GUI 只调门面。
- 基准路径：阶段 0 用 ainovel-cli 在固定种子上跑 20 章，记录**质量、成本、耗时、断点行为**，作为我们引擎的对照基线；也作为「自研引擎落后时」的临时兜底方案（用户手动导出/导入，不做运行时耦合）。
- 不选 A 的决定性原因不是技术，而是**产品控制权**：目标用户要能改大纲、改人物状态、只重写一段、看到「这章用了哪些设定」。全自主 Agent 的中间态在它自己的 Store 里，GUI 无法可靠编辑；一旦用户在外部改了文件，引擎的 checkpoint 与事实不一致，恢复语义就崩了。

### 2.3 与 ainovel-cli 的分层映射

| ainovel-cli 机制 | 我们的对应物 | 采纳方式 |
|---|---|---|
| 确定性 Engine + Route 决策表 | `engine/pipeline.py` 的阶段状态机（`Phase/Flow/Step`） | 移植设计：下一步由事实推导，不花 LLM 调用 |
| 文件系统 Store + step checkpoint | `store/repository.py` + `store/journal.py` | 移植设计，schema 换成我们的账本 |
| Architect / Writer / Editor 三个自主 Agent | S1–S5 阶段 + 单章内 Writer/Editor 两步 | **改造**：阶段间确定性、阶段内自主；不做长驻 Agent |
| Arbiter（语义裁定，单次调用） | 暂不引入；需要时作为 `decide()` 单函数 | 默认关闭，减少不确定性 |
| 卷弧滚动规划（指南针 + 前 2 卷 + 首弧细化） | `outline/compass` + 卷/弧按需展开 | 直接移植设计 |
| 章 / 弧 / 卷三级摘要 + 四级压缩 | 章 / 5 章 / 10 章 / 卷四级摘要 + context 预算裁剪 | 移植并扩展一级 |
| 相关章节四维推荐（伏笔/出场/状态/关系） | `context/recall.py` | 移植设计 |
| CJK token 估算（字数 × 1.5） | `llm/budget.py` | 直接采用，补英文与代码块估算 |
| Provider/roles 配置 | `config/roles.json` + 现有 `llm_configs` | 移植设计，复用现有配置档案 |
| TUI / Headless | 现有 CustomTkinter + 新增 CLI | 复用现有外壳 |

### 2.4 移植 / 重写 / 复用清单

| 能力 | 处理 | 说明 |
|---|---|---|
| 数据模型（账本、大纲、摘要、上下文包） | **重写** | 与设定架构师共同定字段；ainovel-cli 的 Store 结构不适用 |
| 阶段状态机与断点 | **重写** | 需要支持「单阶段重跑」「单章重跑」「改大纲后仅失效后续章表」 |
| 上下文装配与预算 | **重写** | 产品差异点，必须暴露 manifest 给作者看 |
| 分层摘要与滚动规划 | **移植设计** | 触发点与压缩顺序沿用，提示词重写 |
| 多 Provider 抽象 | **重写并合并** | 8 个 OpenAI 兼容类合并为 1 个 + 预设；Gemini/Azure 保留特例 |
| 检索 / 重排 / 查重 | **重写** | 现有 Chroma 封装只保留「持久化目录约定」 |
| 中文提示词 | **复用素材 + 重写** | 保留字段语义（章节定位、伏笔、转折），输出改 JSON |
| GUI 外壳 | **复用** | 只改「读数据源」和新增面板 |
| 导出（txt/md/epub） | **新增** | 现有只有 txt 视图 |
| ainovel-cli 二进制 | **不引入生产路径** | 仅阶段 0 基准；Apache-2.0 允许分发，但集成成本 > 收益 |

### 2.5 许可证矩阵（先看清再动手）

| 项目 | 许可证 | 对本项目的约束 |
|---|---|---|
| 本仓库 | **AGPL-3.0**（`LICENSE` 已确认） | 一旦分发（含免费桌面安装包），整个组合作品须以 AGPL-3.0 提供对应源码；§13 网络条款对纯本地桌面不触发，但分发义务仍在。**这条在产品立项时就要确认：若未来要做闭源商业版，现有 `ui/` 与 `novel_generator/` 代码不能继续用，只能重写。** |
| ainovel-cli | **Apache-2.0**（Go） | 与 AGPL-3.0 单向兼容：可并入 AGPL 组合作品。若复制/翻译其源码，须保留 `LICENSE`、`NOTICE`、标注修改、不得暗示官方背书；仅借鉴架构与算法思想（不受版权保护）则无额外义务。第三方页面出现「MIT」说法与 pkg.go.dev 的 Apache-2.0 不一致，**分发前以仓库 `LICENSE` 与文件头为准并留证**。 |
| Pagekin | **GPL-3.0**（TypeScript/Electron） | 只借鉴「人物时间线 / 伏笔追踪 / 章节蓝图」的状态管理设计，不复制代码（跨语言复制无收益，且会把 GPL 义务带进来）。 |
| InkOS | **AGPL-3.0**（TypeScript） | 与本项目同许可证，理论上可复制，但仍是跨语言；只借鉴「draft → audit → revise + 人工确认点」的编排设计。 |
| Chroma | Apache-2.0 | 可分发；打包时保留声明。 |
| 本地模型权重 | 各自许可（如 bge-m3 MIT、Qwen 系列 Apache-2.0 等） | **不随安装包捆绑权重**，由用户在本机拉取；应用内只做下载引导并展示模型许可。 |

三条硬规则：

1. **不翻译 Go/TS 源码成 Python**，只按行为描述独立实现；确需逐段移植时，单独建 `THIRD_PARTY_NOTICES.md` 并在文件头标注来源与修改。
2. **商标与命名**：应用名、图标、文案不得使用 ainovel-cli / Pagekin / InkOS 的名称与标识暗示来源。
3. **依赖变更即审查**：新增依赖必须过一遍许可证清单，禁止引入 GPL 系「库」进 AGPL 组合作品之外的分发物（当前组合本身是 AGPL，风险主要在未来的闭源分支）。

### 2.6 替代路线（若 B 被否决）

- 若团队人手不足：A 的**弱耦合版**——GUI 只做「启动 ainovel-cli headless + 展示其输出目录 + 导入回本项目账本」，明确告知用户这是「外部引擎模式」，不承诺逐章干预。风险与 §2.1 A 相同，但可接受为过渡。
- 若必须闭源：先重写 GUI（Electron/Tauri 或换一套 UI 代码），再按 B 建引擎；越晚决定，AGPL 代码沉淀越多。

---

## 3. 总体架构

### 3.1 分层

```
┌───────────────────────────────────────────────┐
│ ui/  CustomTkinter 外壳（只调门面，不碰引擎内部） │
└───────────────────┬───────────────────────────┘
                    │ ainovel.api（函数 + 事件流）
┌───────────────────▼───────────────────────────┐
│ engine/  阶段机：S1…S6、单章闭环、checkpoint     │
├──────────────┬────────────────┬───────────────┤
│ context/     │ quality/       │ retrieval/    │
│ 上下文装配    │ 一致性/去AI味   │ 索引/重排/查重 │
├──────────────┴────────────────┴───────────────┤
│ llm/  Provider 抽象 · 角色路由 · 预算 · 记账    │
├───────────────────────────────────────────────┤
│ store/  事实层：账本/大纲/摘要/草稿/终稿/日志    │
└───────────────────────────────────────────────┘
```

依赖方向单向向下：`ui → api → engine → (context|quality|retrieval) → llm → store`。同层之间只通过 `store` 的仓库接口与领域模型交互，不互相 import 实现类。

### 3.2 包结构

```
ainovel/
  domain/        # 纯数据模型（dataclass/pydantic），无 IO
  store/         # 目录布局、原子写、仓库、journal、schema 迁移
  llm/           # provider、router、error 分类、budget、cost
  engine/        # pipeline、stages/*、checkpoint、retry
  context/       # assembler、compress、recall、budget 策略
  retrieval/     # index、chunking、hybrid、rerank、dedup
  quality/       # consistency（规则+LLM）、detector、reviser
  export/        # txt/md/epub、旧格式视图
  api.py         # 门面
  cli.py         # argparse 入口（python -m ainovel.cli）
```

规则：

- `domain/` 不 import 任何第三方 IO 库；`store/` 之外不直接 `open()` 用户文件。
- 所有 LLM 调用集中经过 `llm/router.py`，禁止在 stage 里直接 `create_llm_adapter`。
- 所有写账本的动作必须经过 `repository.apply_patch()`，禁止 stage 直接改 JSON。

旧文件去向（保证可回滚）：

| 旧文件 | 去向 | 时间点 |
|---|---|---|
| `novel_generator/architecture.py`、`blueprint.py`、`chapter.py`、`finalization.py` | 由 `engine/stages/*` 取代 | 阶段 3 后删除 |
| `chapter_directory_parser.py` | 由 `domain/outline`（JSON 事实 + 中文渲染）取代 | 阶段 2 |
| `consistency_checker.py` | 由 `quality/consistency.py`（规则层 + LLM 层）取代 | 阶段 1 |
| `llm_adapters.py`、`embedding_adapters.py` | 收拢为 `ainovel/llm` 的兼容壳，保留旧函数签名供 `ui` 过渡 | 阶段 2 起，阶段 5 删除 |
| `vectorstore_utils.py`、`knowledge.py` | 由 `retrieval/index.py`、`retrieval/ingest.py` 取代 | 阶段 4 |
| `prompt_definitions.py` | 迁入 `prompts/registry`（版本号 + 输出 Schema + 少样本） | 阶段 2 |
| `ui/generation_handlers.py` | 薄化为事件订阅 + 门面调用 | 阶段 2 |

### 3.3 运行模式

| 模式 | 入口 | 用途 |
|---|---|---|
| 桌面 | `ui/` → `ainovel.api.run(...)`，事件回调驱动进度条 | 普通作者 |
| CLI | `python -m ainovel.cli run --project X --chapters 3` | 自动化、CI、批量 |
| 批量 | 同一 CLI，`--resume` 默认开 | 一夜 30 章 |
| 基准 | 外部 `ainovel-cli --headless`，只读其结果 | 阶段 0 对照 |

---

## 4. 事实层与数据契约

### 4.1 项目目录

```
<project>/
  project.json                 # schema 版本、engine_mode、phase/flow、当前章
  seed.md                      # 用户原始输入与指导（只追加，不改写）
  config/roles.json            # 角色 → 模型链（密钥仍放全局 config.json）
  outline/
    seed.json                  # S1 种子：logline + 四要素 + 风险等级
    premise.json               # 梗概 + 主题 + 终局方向（指南针）
    volumes.json               # 卷：目标、起止章、状态
    arcs.json                  # 弧：所属卷、起止章、goal、状态
    chapters.json              # 章表（唯一章节事实来源）
  ledger/
    characters.json
    world.json
    plot.json                  # 伏笔 / 冲突 / 对读者的承诺
    timeline.json
    conflicts/000037.json      # 写回冲突记录（不覆盖，只记录）
  summaries/
    chapters/0001.json         # L0 章摘要
    blocks5/0001-0005.json     # L1
    blocks10/0001-0010.json    # L2
    volumes/v01.json           # L3
  drafts/
    0001.plan.json             # 本章构思
    0001.draft.md              # 草稿
    0001.audit.json            # 审校与检测报告
  chapters/0001.md             # 终稿（唯一可发布）
  runs/<run_id>/events.jsonl   # 事件、token、耗时、降级
  runs/<run_id>/artifacts/     # 原始响应、上下文包 manifest
  index/                       # Chroma 持久化
  index/meta.json              # 嵌入签名与切分参数
  exports/                     # 旧格式只读视图（见 4.7）
```

设计要点：

- `chapters/` 与 `drafts/` 分离；只有 `commit` 成功才写 `chapters/`。
- `outline/chapters.json` 是章节清单的唯一来源，旧的 `Novel_directory.txt` 降级为导出视图。
- 所有写入走 `atomic_write(tmp → fsync → rename)`，崩溃不会留下半截 JSON。

### 4.2 账本模型

**角色**（`ledger/characters.json`，按 id 索引）

```json
{
  "char_zhangsan": {
    "name": "张三", "aliases": ["三哥"], "role": "protagonist",
    "first_chapter": 1, "last_seen_chapter": 37,
    "status": {"alive": true, "location_id": "loc_qingyun",
               "body": "右臂刀伤未愈", "mental": "对苏明远忌惮",
               "goal": "查清父亲死因"},
    "abilities": [{"name": "精神感知", "limits": "半径30米", "since_chapter": 12}],
    "items": [{"name": "寒铁长剑", "state": "断裂", "since_chapter": 3}],
    "relationships": [{"target": "char_su", "type": "rival",
                       "trust": -0.6, "note": "十年前同僚", "updated_chapter": 30}],
    "voice": {"register": "冷硬短句", "forbidden": ["现代网络用语"]},
    "updated_chapter": 37, "version": 12
  }
}
```

**世界**（`ledger/world.json`）：`rules[]`（`{id, statement, scope, exceptions, hard}`）、`locations[]`、`factions[]`、`items[]`、`terminology[]`、`power_system`。
`hard: true` 的规则进入「不可违背」清单，审校时逐条检查；软规则只做提示。

**情节**（`ledger/plot.json`）：

```json
{
  "foreshadows": [{"id": "fs_001", "planted_chapter": 5,
                   "statement": "匿名威胁信带檀香味",
                   "payoff_window": [20, 28], "must_touch_by": 28,
                   "status": "planted", "payoff_chapter": null}],
  "conflicts": [{"id": "cf_001", "parties": ["char_zhangsan", "char_su"],
                 "stakes": "父亲遗物归属", "status": "open"}],
  "reader_promises": [{"id": "rp_001", "promise": "第一卷末拿到遗物",
                       "due_chapter": 40, "status": "open"}]
}
```

**时间线**（`ledger/timeline.json`）：`current_story_time` + `events[]`（`chapter / story_time / location_id / participants / summary`）。用于检测「同一时刻出现在两地」「倒叙未标记」等。

### 4.3 大纲模型

- `premise.json`：`logline`、`themes[]`、`tone`、`target_chapters`、`words_per_chapter`、`compass`（终局方向 + 3–5 条长线 + 规模估计）。
- `volumes.json`：`{id, title, goal, chapter_range, status: skeleton|detailed|written}`；初始只生成前 2 卷（第 1 卷 detailed，第 2 卷 skeleton）。
- `arcs.json`：`{id, volume_id, goal, est_chapters, chapter_range, status}`；初始只细化第 1 弧。
- `chapters.json` 单条：

```json
{"chapter": 37, "volume": 2, "arc": 5, "title": "檀香",
 "goal": "确认威胁信来自内部", "conflict": "张三必须试探苏明远",
 "turn": "试探反被识破", "emotion_curve": ["压抑", "紧张", "决裂"],
 "pov": "char_zhangsan",
 "characters_involved": ["char_zhangsan", "char_su"],
 "key_items": ["item_letter"], "location_id": "loc_qingyun",
 "story_time": "第三日 黄昏", "word_target": 3000,
 "foreshadow_ops": [{"id": "fs_001", "op": "reinforce"}],
 "hook": "信纸上的檀香味与苏明远袖口一致",
 "status": "planned|drafted|committed"}
```

字段语义沿用现有中文目录（章节定位/核心作用/伏笔/转折），但改为 **JSON 事实 + 中文渲染**：解析不再依赖正则。

### 4.4 四级摘要

| 级别 | 范围 | 字段 | 触发 |
|---|---|---|---|
| L0 章 | 1 章 | `events[]`（谁做了什么、结果）、`state_delta`、`open_threads[]`、`style_notes`、`summary`（200–300 字） | 每章 commit |
| L1 块 | 5 章 | 合并 5 个 L0 的 `events`，保留未回收线索，`summary`（400–600 字） | 第 5/10/15… 章 |
| L2 块 | 10 章 | 合并 2 个 L1，突出弧内转折与人物变化，`summary`（600–900 字） | 第 10/20/30… 章 |
| L3 卷 | 50–100 章 | 卷目标达成度、人物弧线、遗留伏笔、`summary`（800–1200 字） | 卷末 |

摘要不是「再写一篇短文」，而是**结构化压缩**：`events` / `open_threads` / `state_delta` 是账本的派生缓存，`summary` 才是给人看的散文。上下文装配优先用结构字段，散文只在远景使用。

### 4.5 状态写回契约（与设定架构师对齐）

每次 commit 由抽取角色产出 `StatePatch`，**只描述增量，不重写整份账本**：

```json
{
  "chapter": 37,
  "base_version": 12,
  "source": "extractor",
  "ops": [
    {"op": "replace", "path": "/characters/char_zhangsan/status/body",
     "value": "左肩箭伤", "evidence": "第37章：箭矢擦过左肩"},
    {"op": "add", "path": "/characters/char_li", "value": {"name": "李四", "...": "..."}},
    {"op": "replace", "path": "/plot/foreshadows/fs_001/status", "value": "paid",
     "evidence": "第37章：檀香味指向苏明远"}
  ]
}
```

规则：

1. **乐观锁**：`base_version` 与当前 `version` 不一致则不写入，落 `ledger/conflicts/{chapter}.json`，GUI 弹「设定冲突待处理」。
2. **证据强制**：每个 op 必须带 `evidence`（原文引句或事件 id），无证据的 op 拒收。
3. **宁缺勿错**：抽取结果校验失败时保留旧账本并标记 `patch_incomplete`，绝不用「空值覆盖」。
4. **来源可审计**：`source ∈ {extractor, user, migration, repair}`；用户手改同样走 patch，版本号递增。
5. **可回放**：`runs/<run_id>/events.jsonl` 记录 patch 的哈希与 diff，支持「回到第 36 章状态」。

### 4.6 checkpoint 与幂等提交

| 粒度 | 记录内容 | 恢复行为 |
|---|---|---|
| Stage | 已完成阶段、产物哈希 | 从下一个未完成阶段继续 |
| Chapter | `planned/drafted/audited/committed` | 从该章下一步继续，不重跑前序章 |
| Step | `context/plan/draft/check/revise/commit` 的输入哈希 | 同输入直接复用产物；输入变了才重算 |

`commit` 是「小型 saga」：写草稿 → 跑校验 → 生成 patch → 应用账本 → 写摘要 → 更新索引 → 标记 committed。任一步失败则停在 committed 之前，`chapters/` 不出现半成品；索引失败只降级不回滚正文（正文是主事实）。

### 4.7 与旧格式的兼容视图

迁移期由 `export/legacy_view.py` 从新事实层**重新生成** `Novel_architecture.txt`、`Novel_directory.txt`、`global_summary.txt`、`character_state.txt`，标记为「自动生成，请勿手改」。这样现有 Tab 无需一次性重写，回滚也只需要把 `engine_mode` 切回 `legacy`。

### 4.8 字段唯一写入者

| 文件 | 唯一写入者 | 其他角色 |
|---|---|---|
| `ledger/*.json` | `repository.apply_patch()` | 抽取只产出 patch；主笔只读；GUI 提交 user patch |
| `outline/chapters.json` | 章表阶段 / 用户编辑 | 主笔只读本章与下一章 |
| `summaries/*` | 摘要阶段 / `quality` 不写 | 上下文装配只读 |
| `chapters/*.md` | `commit` | 修订阶段写 `drafts/`，不碰终稿 |
| `index/*` | `retrieval/index.py` | 其他模块只调接口 |
| `runs/*/events.jsonl` | `journal`（追加） | 任何模块只追加 |

---

## 5. 生成流水线（问题 2）

### 5.1 阶段总表

| 阶段 | 模块 | 输入 | 输出（落盘） | 模型角色 | 失败策略 |
|---|---|---|---|---|---|
| S0 输入 | `engine/stages/seed.py` | 一句话/设定文件/导入大纲 | `seed.md` | 无 | 校验字段，缺则引导 |
| S1 种子 | `seed.py` | 用户输入 | `outline/seed.json`（logline 100–200 字） | architect | 重试 1 次 → 模板降级 |
| S2 梗概 | `premise.py` | S1 + 类型/篇幅/禁忌 | `premise.json`（400–500 字 + 主题 + 指南针初稿） | architect | 同上 |
| S3 人物 | `cast.py` | 梗概 + 用户指导 | `ledger/characters.json` 初版 + `voice` | architect | JSON 修复 1 次 → 分人物重生成 |
| S4 世界观 | `world.py` | 梗概 + 人物 | `ledger/world.json` | architect | 同上；硬规则必须 ≥5 条 |
| S5 分卷详纲 | `volume_outline.py` | 以上全部 | `volumes.json` + `arcs.json`（前 2 卷，首弧细化） | architect | 校验卷/弧覆盖章数 |
| S6 章表 | `chapter_table.py` | 卷/弧 + 人物 + 伏笔规划 | `chapters.json`（首弧 12–20 章） | architect | 字段校验；缺字段回炉单章 |
| S7 逐章 | 见 5.4 | 章表 + 账本 + 摘要 | `chapters/NNNN.md` + patch + 摘要 + 索引 | writer / reviewer / extractor | 见 5.4 |
| S8 卷末 | `volume_close.py` | 卷内摘要 | `summaries/volumes/vNN.json` + 下一卷展开 | extractor + architect | 摘要缺失则禁止展开 |

阶段间是**确定性推进**：只有 S7 内部允许模型自主决定「怎么写」，不允许它决定「下一步做什么」。

### 5.2 数据流

```
seed.md
  └─S1→ seed.json(logline + 四要素)
        └─S2→ premise(梗概/主题/compass)
              ├─S3→ characters ─┐
              └─S4→ world ──────┤
                                ├─S5→ volumes/arcs
                                │      └─S6→ chapters(首弧)
                                │            └─S7→ 每章:
                                │                 context ← 账本+摘要+索引
                                │                    ↓
                                │                 plan → draft → check → revise
                                │                    ↓
                                │                 commit → chapters/NNNN.md
                                │                          ├→ StatePatch → ledger
                                │                          ├→ L0 摘要 → 5/10 章摘要
                                │                          └→ index.add(chunks)
                                └─────────────── 卷末 S8 → L3 + 下一卷
```

### 5.3 反向扩写各阶段的约束

| 阶段 | 字数/规模 | 硬约束 | 产出校验 |
|---|---|---|---|
| S1 种子 | 100–200 字 | 必须含主角、欲望、阻力、独特设定 | 四要素缺一即重试 |
| S2 梗概 | 400–500 字 | 三幕转折、终局方向、3–5 条长线 | 长线必须能在卷表中落地 |
| S3 人物 | 核心 5–8 人 | 每人有欲望/恐惧/缺陷/语言特征；关系网连通 | 关系目标必须存在；主角必须有对手 |
| S4 世界 | 硬规则 ≥5 | 规则可判定（能写出违反样例）；禁止「很强大」这类空话 | 逐条生成「违反样例」自检 |
| S5 分卷 | 2 卷 + 首弧 | 卷目标可度量；首弧 10–15 章 | 章数覆盖检查 |
| S6 章表 | 首弧 12–20 章 | 每章有 goal/conflict/turn/hook；伏笔操作成对 | 每 3 章至少一次转折；伏笔 must_touch_by 不越卷 |

设计取舍：**不做「一次性生成全本大纲」**。初始只到首弧，后续在弧/卷边界按「指南针 + 已写摘要 + 人物快照」展开，避免 300 章大纲空洞。

### 5.4 单章闭环

```
build_context(ch) → plan → draft → rule_check → audit → (revise → audit)* → commit
```

| 步骤 | 做什么 | 确定性部分 | 模型部分 | 失败处理 |
|---|---|---|---|---|
| context | 装配 ContextPack（§5.7） | 预算裁剪、元数据过滤、去重 | 无 | 检索失败走降级（§7.6） |
| plan | 本章节拍：3–5 个 beat、情绪曲线、钩子 | 校验 beat 覆盖 goal/turn | writer | 解析失败重试 1 次 |
| draft | 写正文 | 字数、禁用词、视角、格式 | writer | 空/截断 → 分段模式或换 binding |
| rule_check | 账本规则：死者出场、道具归属、地点瞬移、时间倒流、伏笔逾期 | 全部 | 无 | 命中即回炉，不调 LLM |
| audit | 一致性与文风问题清单（带原文 span） | 统计指标 | reviewer + style | 超时 → 仅规则结果 |
| revise | 只改问题 span，保留情节 | 定位 span、字数变化上限 | writer | 2 轮不过 → 交用户 |
| commit | 终稿 + patch + 摘要 + 索引 | 全部 | extractor（patch/摘要） | 见 4.6 |

**长章策略**：弱模型（本地 8B–14B）单次输出常被 `max_tokens` 截断，采用 `mode=segment`：按 beat 分段写，每段 600–900 字，段间注入「上一段末尾 200 字 + 本章 beat 表 + 风格锚点」。强模型默认 `mode=whole`，避免分段导致的语气断层。

**修订边界**：修订只允许改 `audit` 指出的 span 及其前后各 1 段；不允许借修订改剧情走向（那属于改章表，需用户确认）。

### 5.5 摘要与滚动规划触发点

| 触发 | 动作 | 失败影响 |
|---|---|---|
| 每章 commit | 写 L0 | 缺失则下一章上下文少一块，允许继续 |
| 章号 %5==0 | 合并 L0 → L1 | 缺失则 L2 不生成，标记 gap |
| 章号 %10==0 | 合并 L1 → L2 | 缺失则卷末摘要降级为「L1 拼接」 |
| 弧末 | 弧评审（可选）+ 展开下一弧章表 | 不展开则写完当前弧暂停，等用户 |
| 卷末 | L3 + 更新指南针 + 展开下一卷 | 缺 L3 则**禁止**展开下一卷（防止越写越空） |

滚动规划的三条护栏：

1. 下一卷展开前必须读到 L3 与本卷人物快照，否则拒绝。
2. 新卷章表不得与 `plot.json` 中 `open` 的伏笔/承诺冲突；冲突则先要求补回收计划。
3. 指南针每次只在卷边界更新，章内不得改终局方向。

### 5.6 断点续写语义

- 启动时读 `project.json` 的 `phase/flow` + `chapters.json` 的 `status`，推导「下一个该做的动作」，不依赖会话记忆。
- 每步产物带输入哈希：模型/提示词/账本版本任一变化，该步重算；否则复用。
- 用户改了大纲：标记该章 `planned` 及其后续 `planned` 章表为 `stale`，已 commit 的正文不动，只提示「第 N 章起与大纲不一致」。
- 用户改了人物状态：只让「引用该人物且未 commit」的章重算上下文；已 commit 的章进入「待复核」列表，不自动重写。

### 5.7 上下文包（ContextPack）

结构：

```json
{
  "chapter": 37,
  "budget": {"window": 128000, "reserved_output": 8000,
             "safety": 6400, "target": 96000},
  "sections": [
    {"name": "style",     "priority": "P0", "tokens": 900,  "pinned": true,  "text": "..."},
    {"name": "task",      "priority": "P0", "tokens": 1200, "pinned": true,  "text": "..."},
    {"name": "hard_facts","priority": "P1", "tokens": 9000, "pinned": true,  "text": "..."},
    {"name": "near",      "priority": "P2", "tokens": 18000,"pinned": false, "text": "..."},
    {"name": "mid",       "priority": "P3", "tokens": 12000,"pinned": false, "text": "..."},
    {"name": "far",       "priority": "P3", "tokens": 4000, "pinned": false, "text": "..."},
    {"name": "retrieved", "priority": "P4", "tokens": 8000, "pinned": false, "text": "..."}
  ],
  "dropped": [{"name": "retrieved#3", "reason": "budget"}],
  "sources": [{"type": "chapter", "ref": "0012", "score": 0.82}]
}
```

| 分区 | 内容 | 目标占比 | 是否可裁 |
|---|---|---|---|
| P0 style | 文风档案、去 AI 味规则、禁忌、视角/时态 | 8% | 否 |
| P0 task | 本章 plan、用户指导、钩子要求、字数 | 10% | 否 |
| P1 hard_facts | 出场角色当前状态卡、地点/硬规则、活跃伏笔（近 10 章到期）、当前时间线 | 22% | 否（超预算则改「相关角色」筛选） |
| P2 near | 前 2–3 章 L0 摘要 + 上一章末尾 800–1200 字原文 | 28% | 先缩原文，再减摘要 |
| P3 mid | 按距离选 L1 或 L2 | 16% | 是 |
| P3 far | L3 卷摘要 + 指南针 | 6% | 是 |
| P4 retrieved | 设定召回 + 相关历史章节片段（带来源） | 10% | 先裁 |

预算公式：

```
input_budget = context_window − reserved_output − safety_margin
target       = input_budget × 0.85        # 留出重试与工具结果空间
```

裁剪顺序：`retrieved` → `far` → `mid` → `near`（先截原文后截摘要，最后保 1 条最近章摘要）→ 若仍超，缩 `hard_facts`（只保留必出场角色）→ 仍超则报警并降级为「分段写」。

Token 估算：中文 `字数 × 1.5`，英文 `字符数 / 4`，JSON/代码 `字符数 / 3`，最后统一乘 1.05 安全系数。所有真实 usage 以 provider 返回为准，估算只用于预算。

**产品价值**：`manifest` 直接渲染成 GUI 的「本章参考了什么」面板（分区、来源、被丢弃项），作者能判断「AI 为什么写错」，也方便我们定位是检索问题还是提示词问题。

---

## 6. 多模型编排（问题 3）

### 6.1 角色与模型

| 角色 | 职责 | 能力要求 | 示例档位（不锁定版本） | 温度 | 输出约束 |
|---|---|---|---|---|---|
| `architect` | 种子、梗概、人物、世界、卷/弧/章表 | 长上下文、结构化强 | 云端强模型 / 本地 32B+ | 0.6 | JSON Schema |
| `writer` | 本章 plan + 正文 + 修订 | 中文文风、长输出 | 云端主笔 / 本地 14B–32B | 0.8–0.9 | 纯文本（不含标题） |
| `reviewer` | 一致性、逻辑、节奏评审 | 推理强、能引用原文 | 云端强模型 | 0.2 | JSON 问题清单 |
| `extractor` | StatePatch、L0 摘要、章节结构 | 抽取准、JSON 稳 | 本地 8B–14B 亦可 | 0.1 | JSON Schema |
| `style_detector` | AI 味与出戏句检测 | 风格敏感 | 可与 reviewer 共用 | 0.1 | JSON 问题清单 |
| `embedder` | 章节/设定/知识切块嵌入 | 中文语义 | bge-m3 / 云端嵌入 | — | 向量 |
| `reranker` | 召回重排 | 交叉编码 | bge-reranker-v2-m3 | — | 分数 |
| `summarizer` | 5/10 章与卷摘要 | 压缩不丢线索 | 可复用 extractor | 0.3 | JSON + 散文 |
| `arbiter` | 极少数语义裁定（默认关闭） | 单次判断 | 任意 | 0.1 | 枚举值 |

关键原则：**抽取与摘要用便宜/本地模型，主笔与评审用强模型**。现有 `choose_configs` 的 5 个角色可归并为：`architecture_llm` + `chapter_outline_llm` → `architect`；`prompt_draft_llm` → `writer`；`final_chapter_llm` → `extractor`（定稿抽取）；`consistency_review_llm` → `reviewer`；另新增 `style_detector / embedder / reranker`。

### 6.2 配置结构

```json
{
  "roles": {
    "writer": {
      "bindings": [
        {"provider": "deepseek", "model": "deepseek-chat",
         "temperature": 0.85, "max_output": 6000},
        {"provider": "local-ollama", "model": "qwen3:14b",
         "temperature": 0.8, "max_output": 4096, "segment_mode": true}
      ],
      "fallback_on": ["policy", "rate_limit", "timeout", "network", "empty"],
      "max_attempts_per_binding": 1,
      "lock_local_after_policy": true
    }
  },
  "tiers": {
    "极速": {"writer": "local-ollama", "reviewer": "local-ollama"},
    "均衡": {"writer": "deepseek", "reviewer": "local-ollama"},
    "质量": {"writer": "deepseek", "reviewer": "gpt", "extractor": "local-ollama"}
  }
}
```

- 密钥仍存全局 `config.json` 的 `llm_configs`，`roles.json` 只存引用，避免项目目录泄露密钥。
- `provider` 是 `llm_configs` 的档案名或内置预设（`openai_compatible` / `ollama` / `gemini` / `azure_openai` / `azure_ai`）。
- 一个角色可以有多条 binding；顺序即优先级。

### 6.3 错误分类与降级

现有适配器把所有异常吞成 `""`，这是自动切换无法实现根因。新 `llm/errors.py` 定义：

| 类别 | 触发信号 | 处理 |
|---|---|---|
| `PolicyBlocked` | OpenAI `code=content_policy_violation`；`finish_reason=content_filter`；Azure `ResponsibleAIPolicyViolation`；Gemini `SAFETY`；DeepSeek 400 + 敏感提示 | **不重试同一云**；切该角色下一条 binding；本章标记 `steer_local=true`；记录被拦阶段的 prompt 哈希（内容只落本地） |
| `RateLimit` | 429 / `rate_limit_exceeded` | 指数退避 1 次 → 下一条 binding |
| `Timeout` | 读/连超时 | 同模型短超时重试 1 次 → 下一条 |
| `Auth` | 401/403 | 不重试，GUI 提示检查密钥 |
| `Quota` | 402 / `insufficient_quota` | 下一条 binding |
| `Empty` | 空串、`finish_reason=length` 且正文为空 | 降低 `max_output` 或切分段模式 → 下一条 |
| `InvalidJSON` | 解析失败 / Schema 校验失败 | 带错误信息修复 1 次 → 简化 Schema → 标记人工 |
| `Network` | DNS/连接重置/SSL | 下一条 binding |

`PolicyBlocked` 的处理要点：

1. **只影响当前角色与当前章**，不全局熔断，避免一次误判让整本书走弱模型。
2. **不绕过审查**：切换到的是用户自己机器上的模型，责任与合规由用户承担，文档与 UI 都要写清楚。
3. **同章锁定**：一旦本章切到本地，后续步骤继续用本地，避免「前半章云、后半章本地」的文风断裂。
4. **可恢复**：下一章重新按链选择；若用户把本地设为禁用，则暂停并提示，而不是静默失败。

题材预判（可选）：S1 完成后按关键词表给 `risk_level`；`high` 时默认把 `writer` 的首选 binding 设为本地，减少写到一半被拦的返工。

### 6.4 本地部署适配

| 后端 | 接入方式 | 备注 |
|---|---|---|
| Ollama | 原生 `/api/chat`、`/api/embeddings`；也支持 `/v1` | 复用现有 `OllamaEmbeddingAdapter` 的 URL 规整逻辑 |
| LM Studio | OpenAI 兼容 `/v1` | 视为 `openai_compatible` 预设 |
| vLLM | OpenAI 兼容 `/v1` | 支持 `guided_json` 时优先用 |
| llama.cpp server | OpenAI 兼容 `/v1` | 上下文窗口小，走分段模式 |
| 任意中转 | OpenAI 兼容 + 自定义 header | 现有 `check_base_url` 保留 |

统一为两个适配器族：`OpenAICompatibleProvider`（覆盖现有 8 个重复类）与 `OllamaProvider`；Gemini、Azure OpenAI、Azure AI 各保留一个特例。保存配置时做**能力探测**并写入 `capabilities.json`：

```json
{"json_schema": true, "tools": false, "max_context": 32768,
 "stream_usage": false, "probed_at": "2026-12-14T10:00:00+08:00"}
```

探测项：一次最小 chat（10 token）、一次 JSON Schema 小样本、`/models` 或文档声明的上下文窗口。探测失败不阻止保存，只降级能力标记。

### 6.5 弱模型策略

| 问题 | 策略 |
|---|---|
| 输出被截断 | `segment_mode` 按 beat 分段；每段独立 `max_tokens` |
| JSON 不稳 | Schema 极简 + 修复重试 + 正则兜底（只抽人名/地点/物品名）+ 标记 `patch_incomplete` |
| 长上下文记不住 | 缩小 `near` 预算，提高 `hard_facts` 占比；分块摘要而非全文 |
| 文风平 | 本地专用风格提示词 + 少样本 2–3 段（从本书已写章节取） |
| 拒绝写作 | 记录 `PolicyBlocked`，提示用户换模型或改设定；不自动改写用户剧情来「过审」 |

### 6.6 成本与耗时

每次调用追加一行到 `runs/<run_id>/events.jsonl`：

```json
{"ts":"...","stage":"draft","role":"writer","provider":"deepseek",
 "model":"deepseek-chat","chapter":37,"prompt_tokens":18200,
 "completion_tokens":3900,"latency_ms":48210,"cost_est":0.021,
 "fallback_from":null,"status":"ok","prompt_hash":"ab12..."}
```

- 云端按 `config` 中的单价估算；本地 `cost_est=0` 但记录 token 与耗时（用于评估本地可行性）。
- 批量前 `estimate()` 给出「N 章 × 平均 token × 单价」的区间，GUI 展示后再开跑。
- 每章结束汇总「本章成本 / 本章耗时 / 累计」，写入 `project.json` 的 `stats`。

---

## 7. 检索与检测（问题 4）

### 7.1 索引设计

每个项目一个 Chroma 持久目录，三个集合：

| 集合 | 内容 | 关键元数据 |
|---|---|---|
| `chapters` | 章节正文按场景/段落切块 | `chapter`、`scene`、`character_ids[]`、`location_id`、`time_point`、`text_hash` |
| `settings` | 人物卡、世界规则、地点、道具、术语 | `type`、`entity_id`、`chapter_updated` |
| `knowledge` | 用户导入的写作技法/参考资料 | `source_file`、`tags[]` |

`index/meta.json` 记录**索引签名**：

```json
{"schema": 1,
 "embedding": {"provider": "local-ollama", "model": "bge-m3",
               "dim": 1024, "normalize": true},
 "chunking": {"size": 450, "overlap": 60, "by": "scene"},
 "built_at": "...", "chapters_indexed": 37}
```

打开索引时比对：模型/维度/归一化/切分版本任一不同 → `IndexStale`。**绝不静默混用**（现有实现同维度换模型会产生错误召回，这是最隐蔽的 bug）。

### 7.2 检索链

```
查询构造 → 元数据预过滤 → 向量 top-30 + BM25 top-20 → RRF 融合
        → 重排 top-40 → 阈值 + 去重 → 预算裁剪 → 写入 ContextPack
```

- **查询构造**：不再让 LLM 生成关键词。直接由章表字段拼 3–5 条查询：出场人物（姓名+别名）、地点+时间、关键道具、活跃伏笔 id、本章 goal/conflict。省一次 LLM 调用，且可控。
- **预过滤**：`character_ids` 包含本章人物、`location_id` 匹配、`chapter < current-2`（查重时用）。
- **BM25**：`jieba` 分词 + 内存倒排，解决人名/专有名词的精确匹配（向量对生僻名不敏感）。
- **融合**：RRF（`1/(60+rank)`），不依赖不同模型的分数可比性。
- **重排**：`bge-reranker-v2-m3`（ONNX 或外部服务）；超时/不可用则退回融合分数 + MMR 去冗余。
- **去重**：`text_hash` 精确去重 + 余弦 > 0.92 近似去重；同一章最多 2 块。

### 7.3 四类用途

| 用途 | 查询来源 | 索引范围 | 输出 | 阈值/动作 |
|---|---|---|---|---|
| 设定召回 | 本章人物/地点/道具/伏笔 | `settings` + `chapters`（历史相关章） | 8–12 条带来源片段 | 进 `P4 retrieved`，低分直接丢 |
| 查重 | 草稿按段嵌入 | `chapters`（`chapter < current-2`） | 相似段落对 + 分数 | >0.85 高风险改写；>0.92 判重写；n-gram 10 重叠 >12% 兜底 |
| 一致性辅助 | 涉及人物/道具/伏笔的事实 | `settings` + `plot` 账本 | 事实清单 → reviewer 比对 | 规则先跑，LLM 只判语义冲突 |
| AI 味检测 | 本章段落 | 不依赖索引（见 7.4） | 问题 span + 类型 + 证据 | 进修订闭环 |

一致性检查分两层，**规则优先**：

```
规则层（0 成本）：
  死者出场 / 道具不在身上 / 地点与时间线矛盾 / 时间倒流 /
  伏笔 must_touch_by 逾期 / 读者承诺逾期 / 硬规则违背
LLM 层（仅语义）：
  人物动机突变 / 关系态度无铺垫反转 / 设定新解释与旧解释冲突
```

规则层命中直接回炉，不消耗 token；LLM 层输入只放「相关事实 + 本章」，而不是全书设定。

### 7.4 AI 味检测与修订闭环

三层，按成本从低到高：

| 层 | 指标 | 成本 | 输出 |
|---|---|---|---|
| L1 规则/统计 | 句长方差、连接词密度（「然而/此外/总而言之」）、四字格与排比模板、形容词+「的」密度、破折号/省略号频率、对话标签单一度、段落长度均匀度、AI 高频套话表、重复句式 n-gram | 0 | 指标 + 超阈值位置 |
| L2 风格指纹 | 与本书前文/作者样本的句法特征分布距离；与「AI 样本库」的嵌入距离 | 低（本地嵌入） | 偏离度 + 最相似样本 |
| L3 LLM 评审 | 按 rubric（描写质感/叙事手法/对话区分度/用词/情感）逐项打分，必须引用原文 | 中 | 问题清单（span + 原因 + 建议） |

闭环：`检测 → 定位 span → 只改 span → 复检`，最多 2 轮；仍不过则保留最佳版本并标注「待人工」，不无限重写。

边界要写进 UI 与文档：**目标是让机器难以一眼判定，不承诺骗过所有检测器**；不针对特定检测器做对抗优化。

### 7.5 换模型后的重建

1. 用户改 `embedder` 配置 → 写 `index/meta.json` 的 `pending_signature`。
2. 下次打开项目：`IndexStale` → GUI 提示「嵌入模型已变更，需要重建（旧索引仍可只读用于导出，不参与检索）」。
3. 重建在后台线程按章分批：`settings` → `knowledge` → `chapters`；每 50 块写一次进度事件。
4. 重建期间检索降级为 BM25 + 账本；**不阻塞写作**。
5. 重建完成写回 `meta.json`，旧集合删除（先 rename 到 `index/_old/`，成功后再删，失败可回滚）。
6. 维度不同的模型无法复用旧向量；维度相同的也必须重建（语义空间不同），签名机制保证这一点。

### 7.6 降级矩阵

| 故障 | 检测方式 | 降级行为 | 用户可见 |
|---|---|---|---|
| 嵌入服务不可用 | 探测/超时 | 只用 BM25 + 账本 | 横幅「检索降级：关键词模式」 |
| 向量维度/模型不匹配 | `meta.json` 签名 | 触发重建，期间 BM25 | 进度条 + 提示 |
| Chroma 损坏/被占用 | 打开异常 | 只读账本模式，禁用检索 | 提示「建议重建索引」，写作继续 |
| 重排模型不可用 | 超时/OOM | 融合分数 + MMR | 无感（日志记录） |
| 重排过慢 | 单查询 > 3s | 跳过重排 | 无感 |
| 检索结果全低分 | 阈值过滤后为空 | 不塞 `retrieved`，预算给 `near` | manifest 里可见「无相关片段」 |
| 规则检查误报 | 用户点「忽略」 | 记入 `waivers.json`，本章不再报 | 可撤销 |
| LLM 全部不可用 | 连续失败 | 熔断，暂停在 checkpoint | 「已暂停，恢复后继续」 |
| 云端被拦且本地未配置 | `PolicyBlocked` 无本地 binding | 暂停并提示配置本地模型 | 明确原因，不静默降质 |
| 抽取 JSON 失败 | Schema 校验 | 保留旧账本，标记不完整 | 「本章状态未更新，可手动补」 |

原则：**正文优先**。检索、重排、检测、索引任何一环坏掉都不能阻止作者把章节写出来；账本宁可不更新也不能写错。

---

## 8. 接口清单

### 8.1 Python 门面（`ainovel/api.py`）

```python
create_project(dir: str, seed: str, options: NovelOptions) -> ProjectInfo
run(project_dir: str, *, stages: list[str] | None = None,
    chapters: range | None = None, resume: bool = True,
    on_event: Callable[[Event], None] | None = None) -> RunReport
run_stage(project_dir: str, stage: str, *, inputs: dict | None = None) -> StageResult
build_context(project_dir: str, chapter: int, *, budget: int | None = None) -> ContextPack
generate_chapter(project_dir: str, chapter: int, *,
                 guidance: str | None = None,
                 mode: Literal["whole", "segment"] = "whole") -> ChapterResult
audit_chapter(project_dir: str, chapter: int) -> AuditReport
commit_chapter(project_dir: str, chapter: int, *,
               patch: StatePatch | None = None) -> CommitResult
apply_user_patch(project_dir: str, patch: StatePatch) -> PatchResult
rebuild_index(project_dir: str, *, embedding: ModelBinding | None = None,
              progress: Callable[[float, str], None] | None = None) -> IndexReport
estimate(project_dir: str, *, chapters: range) -> CostEstimate
export(project_dir: str, fmt: Literal["txt", "md", "epub"]) -> str
```

约定：

- 所有函数只接收路径与纯数据，不接收 GUI 对象；`on_event` 是唯一回调。
- 返回对象都是 dataclass，可 `to_dict()` 序列化，便于 CLI 输出 JSON。
- 失败抛 `AinovelError` 子类（`PolicyBlockedError`、`LedgerConflictError`、`IndexStaleError`、`BudgetExceededError`），不返回空串。

### 8.2 CLI

```
python -m ainovel.cli init    --project DIR --seed FILE
python -m ainovel.cli plan    --project DIR --stage volume_outline
python -m ainovel.cli context --project DIR --chapter 37 --manifest
python -m ainovel.cli run     --project DIR --chapters 1-10 [--resume] [--provider NAME]
python -m ainovel.cli audit   --project DIR --chapter 37
python -m ainovel.cli index   --project DIR --rebuild
python -m ainovel.cli cost    --project DIR --estimate --chapters 11-40
```

CLI 是「可脱离 GUI」的验收载体；任何只能在 GUI 里跑通的功能都算未完成。

### 8.3 事件

`stage_started / step_started / token / chapter_drafted / issue_found / fallback / cost / stage_failed / run_finished`，统一 JSON：

```json
{"type":"fallback","stage":"draft","role":"writer",
 "from":"deepseek","to":"local-ollama","reason":"policy","chapter":37}
```

GUI 只消费事件，不轮询内部状态；CLI 把事件打到 stderr，正文打到 stdout。

### 8.4 GUI 对接

| 面板 | 数据源 | 变更 |
|---|---|---|
| 设定/人物 | `ledger/*` + `outline/premise.json` | 从 txt 改为结构化表单；保存走 user patch |
| 目录 | `outline/chapters.json` | 支持单章编辑、批量重排、标记 stale |
| 章节 | `chapters/*.md` + `drafts/*` | 新增「草稿/终稿」切换、「检测报告」 |
| 摘要 | `summaries/*` | 四级树形浏览 |
| 配置 | `config/roles.json` + `llm_configs` | 新增角色链、能力探测、本地预设 |
| 新增「本章上下文」 | `ContextPack.manifest` | 展示分区、来源、被丢弃项 |
| 新增「成本」 | `runs/*/events.jsonl` | 按章/角色/模型汇总 |

---

## 9. 分阶段实施与验证

### 9.1 阶段划分

| 阶段 | 目标 | 交付 | 依赖 |
|---|---|---|---|
| 0 基准 | 用 ainovel-cli 跑 20 章，定质量/成本基线；核实许可证 | `bench/` 报告 + 许可证结论 | 无 |
| 1 事实层与单章闭环 | 无 GUI 的 3 章可跑、可断点、可降级 | `ainovel/` 骨架、账本、路由、CLI、pytest | 设定架构师字段确认 |
| 2 反向扩写 + GUI 接入 | 种子 → 章表全链可编辑 | S1–S6、`exports/` 兼容视图、Tab 改造 | 阶段 1 |
| 3 分层摘要 + 滚动规划 + 去 AI 味 | 30 章不崩、检测闭环可跑 | L1–L3、卷末展开、detector/reviser | 阶段 2、文风负责人 rubric |
| 4 检索/重排/查重/一致性 | 召回与检测可控、降级可验证 | `retrieval/`、规则引擎、重建流程 | 阶段 3 |
| 5 打包与分发 | 纯净机器可装可用 | PyInstaller、本地模型引导、成本面板、导出 | 阶段 4 |

### 9.2 阶段 1 做什么、怎么验证

**做什么**

1. `domain/` + `store/`：项目目录、原子写、仓库接口、journal、schema 版本。
2. `llm/`：`ProviderPort`、`OpenAICompatibleProvider`、`OllamaProvider`、错误分类、角色路由、token/成本记账、mock provider。
3. `context/assembler.py`：P0–P4 分区、预算裁剪、manifest；**先不接向量**，`retrieved` 返回空并记录「降级」。
4. `engine/`：S7 单章闭环（plan/draft/rule_check/audit/commit）+ 三级 checkpoint；S1–S6 用手写 fixture 的章表代替。
5. `quality/consistency.py`：只做规则层（死者/道具/地点/时间/伏笔逾期）。
6. `summaries`：只做 L0 + L1；L2/L3 留接口。
7. `cli.py` + `api.py` + pytest fixtures（录制的模型响应，离线可跑）。

**怎么验证**

```bash
python -m ainovel.cli init --project tmp/demo --seed fixtures/seed.yaml
python -m ainovel.cli run --project tmp/demo --chapters 1-3 --provider mock
python -m ainovel.cli context --project tmp/demo --chapter 3 --manifest > /tmp/m.json
python -m pytest tests/engine tests/context tests/llm -q
```

验收标准（全部满足才算过）：

| 项 | 标准 | 验证方式 |
|---|---|---|
| GUI 解耦 | `ainovel/` 内无 `customtkinter`/`ui` import | `grep -r "customtkinter\|from ui" ainovel/` 为空 |
| 上下文预算 | 3 章均 ≤ `target`，P0/P1 未被裁 | 检查 `manifest` 的 `sections`/`dropped` |
| 断点续写 | 在 draft 后 kill，重启不重复起草、commit 只执行一次 | `test_resume.py` 模拟中断 |
| 本地兜底 | mock 返回 `content_filter` → 自动切本地 binding，事件含 `fallback` | `test_policy_fallback.py` |
| 账本安全 | 两条冲突 patch → 不覆盖，生成 `conflicts/` | `test_patch_conflict.py` |
| 规则检查 | 注入「死者说话」「道具丢失后使用」各 5 例，全部命中 | `test_ledger_rules.py` |
| 成本可查 | 每章有 token/耗时/成本，批量前可估算 | 检查 `events.jsonl` 与 `cost --estimate` |
| 正文质量底线 | 3 章字数在目标 ±15%；无空章、无 Markdown 标题 | 字数脚本 + 人工通读 |

**回滚**：`project.json` 的 `engine_mode` 保持 `legacy` 为默认；阶段 1 只在测试目录与 CLI 启用 `v2`。GUI 不动，风险为零。

### 9.3 后续阶段的最小验证

| 阶段 | 最小验证 |
|---|---|
| 0 | 20 章基准跑通；抽检 5 章列问题；确认 ainovel-cli `LICENSE`/`NOTICE` |
| 2 | 种子 → 首弧章表；改第 3 章章表后仅第 3 章起标记 stale；旧 Tab 仍能显示导出视图 |
| 3 | 30 章跑完；第 5/10/卷末摘要齐全；检测问题数逐章下降且不无限重写 |
| 4 | 注入 10 类矛盾全部召回；换嵌入模型触发重建；断网后 BM25 仍可写 |
| 5 | 干净 Windows 机器安装；识别本机 Ollama；3 章 smoke test；包体与内存达标 |

---

## 10. 风险与待对齐

| 风险 | 影响 | 应对 |
|---|---|---|
| AGPL 决定过晚 | 未来闭源商业版无法复用现有 GUI | 产品负责人尽早确认；若可能闭源，阶段 2 前决定是否重写 UI |
| ainovel-cli 版本漂移 | 基准不可复现 | 固定 tag + 记录 commit；只做离线对照 |
| 本地模型中文长文质量不足 | 「自动切本地」变成降质 | 分段模式 + 本地专用提示词 + 明确提示用户当前档位 |
| 抽取错误污染账本 | 一致性崩坏 | patch + 乐观锁 + 证据 + 冲突不覆盖；阶段 1 就做 |
| 上下文预算估算偏差 | 超窗报错 | 以真实 usage 校准；`safety` 留 5%；超窗自动降级分段 |
| Chroma 打包/并发问题 | 分发失败、索引损坏 | 单写者（引擎进程）；重建用临时目录 + 原子替换 |
| 过度检测导致反复重写 | 成本失控、文本僵硬 | 最多 2 轮；只改 span；规则层优先 |
| 提示词与代码耦合 | 调优困难 | 提示词注册表（版本号 + 输出 Schema + 少样本），与代码分离 |

需要与其他角色对齐的接口：

1. **设定架构师**：账本字段名、`StatePatch` 的 op 语义与版本规则、`hard` 规则判定方式（§4.2–4.5）。
2. **文风/检测负责人**：问题清单 Schema（`type/severity/span/evidence/suggestion`）、rubric 维度与阈值（§7.4）。
3. **GUI 负责人**：事件类型、manifest 展示字段、`engine_mode` 开关（§8.3–8.4）。
4. **团队助理**：AGPL 与分发方式、是否允许引入外部二进制、依赖许可证清单。

---

## 附录 A：默认参数

| 项 | 默认值 | 说明 |
|---|---|---|
| 章字数目标 | 3000 | 可按类型调整 |
| L1/L2/L3 触发 | 5 / 10 / 卷末 | 与团队方向一致 |
| 上下文 `target` | `input_budget × 0.85` | 预留重试空间 |
| 中文 token 估算 | 字数 × 1.5 | 校准后可调 |
| 切块 | 450 字 / 60 重叠 / 按场景 | 设定块可 300 |
| 检索 | 向量 30 + BM25 20 → RRF → 重排 40 | 最终进包 8–12 条 |
| 查重阈值 | 0.85 警告 / 0.92 重写 | 配合 n-gram |
| 修订轮次 | 2 | 之后交人工 |
| 单查询重排超时 | 3s | 超时跳过 |
| 索引重建粒度 | 50 块/事件 | 可配 |

## 附录 B：参考与许可核实

- ainovel-cli（Go，Apache-2.0，确定性 Engine + 多 Agent + 卷弧滚动规划 + 分级摘要）：<https://github.com/voocel/ainovel-cli>、<https://pkg.go.dev/github.com/voocel/ainovel-cli>
- Pagekin（GPL-3.0，Electron/TS，人物时间线与伏笔追踪）：<https://github.com/EthanYoQ/Pagekin>
- InkOS（AGPL-3.0，TS，Agent 编排与人工确认点）：<https://github.com/narcooo/inkos>
- 本项目许可证：仓库根目录 `LICENSE`（AGPL-3.0）。
- 第三方页面与仓库 `LICENSE` 不一致时，**以仓库文件为准**，并在分发前留存核实记录。
