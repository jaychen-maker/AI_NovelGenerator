# ainovel v0.5 —— 可交付的本地长篇写作桌面端（设定库 / 检索链路 / 一键启动）

v0.5 是这一夜的收尾版：补上设定库编辑，把设置里的嵌入/重排真正接到检索，并给 macOS 作者
一个双击即可启动的入口。

- 左侧导航 9 项；**可用 8 页**：首页、向导、设定库、章表、写作台、前情回顾、体检中心、设置；
  版本历史仍是占位页（导航保留）；
- **设定库（v0.5 新增）**：人物 / 关系 / 世界观规则 / 伏笔四类列表 + JSON 详情编辑；
  保存前先校验，ERROR 不写回 story_bible；人物显示状态、`last_seen_chapter` 与状态历史，
  关系显示变更历史；
- **检索链路（v0.5 新增）**：设置里的嵌入/重排角色会转成检索覆盖配置——
  hash / Ollama / LM Studio / vLLM / OpenAI 兼容嵌入按角色链走，重排支持 none / hybrid / LLM；
  嵌入或重排失败自动回退关键词与 hybrid，不阻断写作；
- **macOS 一键启动**：`启动.command` 检查 Python、建 `.venv`、装 PySide6 与可选依赖并启动；
  另有中文《使用说明.md》，写清首次启动、LM Studio / Ollama 和第一本书流程；
- 向导 / 设置 / 体检中心 / 前情回顾沿用 v0.4；写作台、章表沿用 v0.3；
- 启动仍是 `python -m desktop`；缺 PySide6 时输出安装提示并以退出码 2 退出。

> v0.2 的引擎说明与 v0.3/v0.4 的桌面基础保留在下方。
> 旧 CustomTkinter 界面、`config.json`、`app.log`、`vectorstore/` 与用户输出目录都没有改动。

---

## 0. 桌面端（v0.5）：macOS 安装与启动

**Step 1：装引擎依赖（可跳过）**

引擎核心只用标准库；只有真实检索/嵌入才需要 `requirements.txt`。

**Step 2：装 PySide6**

```bash
python3 -m pip install PySide6
```

- 建议 Python 3.10–3.13；PySide6 6.6+ 即可；
- 如果使用 venv：先 `source .venv/bin/activate` 再装；
- 不要装 `PyQt5/PyQt6`，本项目的界面代码只针对 PySide6。

**Step 3：启动**

```bash
cd AI_NovelGenerator
python3 -m desktop
```

**一键启动（推荐给作者）**：双击 `启动.command`；首次会自动建 `.venv`、装 PySide6 与可选依赖，
然后打开窗口。macOS 若提示无法验证开发者，右键 →「打开」。更完整的中文步骤见
[使用说明.md](使用说明.md)。

首次打开：点「打开项目」选择含 `project.json` 的目录，或点「新建 demo 项目」选一个父目录，
会创建 `ainovel-demo/`（12 章 mock 项目，不联网、不花钱）。

**深色 / 浅色**：左侧栏底部「切换深 / 浅色」；也可用环境变量 `AINOVEL_THEME=light python3 -m desktop` 指定启动主题。

**⌘K 命令面板**：macOS 按 `⌘K`，其它平台按 `Ctrl+K`，可跳转页面、打开项目、新建 demo、继续下一章、切换主题。

**无显示器环境（CI / 服务器冒烟）**

```bash
QT_QPA_PLATFORM=offscreen python3 -m desktop
```

进程会保持运行（说明窗口已成功创建）；用 `Ctrl+C` 结束。

**Linux 额外系统库**（macOS 不需要）：若启动报 `libEGL.so.1` / `xcb` 缺失，
安装 `libegl1 libgl1 libxkbcommon-x11-0 libxcb-cursor0 libxcb-icccm4 libxcb-keysyms1` 等。

**首页 / 章表 / 写作台（v0.3 已有）**

- **首页**：项目路径、已提交章数、总字数、tokens、成本与最近章节；「继续下一章」自动挑第一个未提交章。
- **章表**：一行一章，支持 120 章以上滚动；选中行后「重跑选中」最多 3 章，超过会直接拒绝并提示；
  单章失败不影响同批其它章，「重试失败章」只重跑失败列表。
- **写作台**：选章 →「打开章节」显示终稿（没有终稿则显示草稿 / 占位残留）；
  右侧列出规则、文风与检测问题，点条目跳到对应段落；
  「生成（mock 流式占位）」按节拍吐段落，「停止并保留」会把已写内容存到
  `drafts/NNNN.partial.md`，不覆盖草稿与终稿。

**向导（v0.4 新增）**

1. 打开项目后进入「向导」，左侧按六阶段排列，括号里显示 `已确认 / 已生成 · llm / 待生成`；
2. 右侧是该阶段 JSON 产物，可直接改，点「保存修改」写回 `outline/*.json`；
   人物 / 世界观会同步到 story_bible，避免只改展示不改账本；
3. 「运行本阶段」复用已有产物，「重跑本阶段」强制重算；产物与运行来源写入 `outline/stage_state.json`；
4. 「确认并下一步」把阶段记到 `outline/wizard_state.json` 并跳下一步；
5. 全部确认后回「章表」即可开始写正文。mock 项目全程离线，不产生费用。

**设置（v0.4 新增）**

- 左侧选角色，右侧填 `provider / base_url / model / api_key / api_key_env / temperature / max_output`；
- 本地：Ollama `http://127.0.0.1:11434`、LM Studio `http://127.0.0.1:1234/v1`、
  vLLM `http://127.0.0.1:8000/v1`；云端选 OpenAI 兼容并填 base_url 与 key；
- 「测试连接」：本地实现（mock/hash/none/hybrid/repo）直接通过；其它会请求
  `{base_url}/models`（Ollama 原生地址请求 `/api/tags`），4 秒超时，失败会显示 HTTP 码与地址；
- 「内容审查被拦截时自动切本地并锁定本章」对应引擎的 policy lock；
- 「保存设置」写入用户配置：
  - macOS：`~/Library/Application Support/AINovel/settings.json`
  - Windows：`%APPDATA%/AINovel/settings.json`
  - Linux：`$XDG_CONFIG_HOME/ainovel/settings.json` 或 `~/.config/ainovel/settings.json`
  - 测试 / 便携：`AINOVEL_CONFIG_DIR=/path/to/dir python3 -m desktop`
- API key 以明文保存在当前用户目录，文件权限设为 600；共享电脑请用 `api_key_env` 从环境变量读取。

**体检中心（v0.4 新增）**

- 打开项目后会自动跑一遍；也可点「重新体检」；
- 表格列为严重度 / 位置 / 来源（规则或文风）/ 代码 / 问题；点「位置」列或双击行跳到写作台对应段落；
- 选中一条点「忽略选中」后写入用户配置的 `ignored_issues`，下次体检不再显示；
- 体检只跑规则，不调用模型，不产生 token 成本。

**前情回顾（v0.4 新增）**

- 顶部下拉切换 L0 章 / L1 五章 / L2 十章 / L3 卷，左侧是摘要块，右侧是摘要、未回收线索与事件；
- 被重写章节覆盖的块会显示 `stale` 与原因，等下次 commit 或重算后刷新；
- 层级数量来自 `summaries/` 下真实文件，没有的层级显示为空。

**设定库（v0.5 新增）**

- 顶部切换人物 / 关系 / 世界观规则 / 伏笔；左侧显示摘要，右侧是完整 JSON；
- 人物条目显示状态、最后出场章、状态变更条数；关系条目显示 `from → to`、类型与变更历史；
- 「保存并校验」：先在内存里跑 `validate_bible`，有 ERROR 直接拒绝，不写 story_bible；
  保存成功后再整库复检，ERROR/WARN 显示在底部；
- 人物 / 关系 / 规则 / 伏笔都直接写 `story_bible/*.json`，引擎与体检读到的是同一份账本。

**嵌入 / 重排接入检索（v0.5 新增）**

- 设置里「嵌入」角色的 provider/model/key 会转成检索配置：
  - `hash`：离线确定性哈希；
  - `Ollama`：`interface_format=ollama`；
  - `LM Studio`：`ml studio`；
  - `vLLM / OpenAI / 自定义`：OpenAI 兼容；
- 「重排」角色：`none` 不重排，`hybrid` 向量+关键词，其它 LLM 服务走 `llm` 重排
  （请求失败自动回退 hybrid，不阻断写作）；
- 嵌入或重排不可用时检索自动回退关键词，`drafts/NNNN.context.json` 的
  `retrieval.degraded` 会记录原因；
- 换嵌入模型后索引签名不一致，会按下一次 `ensure_index` 显式重建。

**一键启动与中文说明（v0.5 新增）**

- `启动.command`：检查 Python ≥ 3.10 → 建 `.venv` → 装 PySide6 → 安装可选 `requirements.txt`
  → `python -m desktop`；可选依赖失败不影响离线启动；
- `使用说明.md`：首次启动、Gatekeeper 处理、LM Studio / Ollama 配置、第一本书流程、数据位置与常见问题。

---

## 0.1 v0.2 引擎要点（本版保留）

1. **检索升级**：Chroma / 本地向量库 + 嵌入，三个集合（chapters / settings / knowledge），
   同章先删后插保证幂等；换嵌入模型用 `index/meta.json` 签名显式失效并重建；
   关键词检索保留为降级；重排接口可插拔。
2. **分层摘要补全**：L0 章 → L1 每 5 章 → L2 每 10 章 → L3 每卷，字段、触发与失效规则见 §6。
3. **增量抽取升级**：commit 时的 delta 改为 LLM 抽取 + JSON schema 校验 + 重试，
   失败回退确定性抽取，绝不写坏账本。
4. **去 AI 味闭环**：规则检查 + LLM 评审 + 检测评分三层，只改问题 span，最多两轮，
   每轮记录修改前后指标。
5. **反向扩写接 architect**：种子 → 梗概 → 人物 → 世界观 → 分卷详纲 → 章表，
   产物 JSON 可手改，可单阶段 `--force` 重跑；mock 测试仍完全离线。

> `ainovel/` 不 import `customtkinter`，也不 import `ui.*`（有测试守护）。

---

## 1. macOS 解压后的三步

**第 1 步：确认 Python**

```bash
python3 -V     # 需要 3.10 及以上
```

核心闭环只用标准库，**不装任何第三方包也能跑 mock demo**；桌面端需要额外安装 PySide6（见 §0）。
只有两种情况需要额外安装：

- 想用真实向量库 Chroma：`pip3 install chromadb`（不装会自动用本地向量库）；
- 想用仓库自带的 `embedding_adapters.py`（OpenAI/Azure/Ollama/LM Studio/Gemini/SiliconFlow）：
  `pip3 install -r requirements.txt`（该文件依赖 `langchain-openai` 与 `requests`）。

**第 2 步：进入解压目录**

```bash
cd AI_NovelGenerator
```

**第 3 步：跑离线 demo（mock 模型，不联网、不花钱）**

```bash
python3 -m ainovel.cli run --project tmp/demo --chapters 1-3 --provider mock
```

第一次运行会自动初始化 `tmp/demo`（S1–S6 + 设定库 + 空向量索引），随后连跑 3 章：

```
tmp/demo/chapters/0001.md
tmp/demo/chapters/0002.md
tmp/demo/chapters/0003.md
```

想先手工初始化：

```bash
python3 -m ainovel.cli init --project tmp/demo --seed fixtures/demo_seed.md --provider mock
```

> `mock` 只用于验证链路（提示词、预算、检索、审校、修订、写回、断点、成本），
> 正文是模板文本；要真正写小说，请接本地模型（§2）或云端模型（§3）。

---

## 2. 用本地模型（推荐，离线自足）

### 2.1 Ollama

```bash
brew install ollama
brew services start ollama          # 或前台运行：ollama serve
ollama pull qwen3:14b               # 8B–14B 适合 16GB 内存
```

初始化生成的 `tmp/demo/config/roles.json` 里，每个角色链最后一条是
`local-ollama`（`http://127.0.0.1:11434`，`qwen3:14b`）。只跑本地：

```bash
python3 -m ainovel.cli run --project tmp/demo --chapters 1-3 --provider local
```

### 2.2 LM Studio

1. 下载一个中文写作模型（Qwen / GLM / Mistral 均可）；
2. **Developer → Start Server**（默认 `http://127.0.0.1:1234`）；
3. 在 `config/roles.json` 加一条 binding：

```json
{
  "name": "local-lmstudio",
  "provider": "openai_compatible",
  "model": "qwen2.5-14b-instruct",
  "base_url": "http://127.0.0.1:1234/v1",
  "temperature": 0.8,
  "max_output": 4096,
  "local": true
}
```

### 2.3 vLLM / llama.cpp server

```bash
python -m vllm.entrypoints.openai.api_server --model Qwen/Qwen3-14B --port 8000
```

```json
{"name": "local-vllm", "provider": "openai_compatible", "model": "Qwen/Qwen3-14B",
 "base_url": "http://127.0.0.1:8000/v1", "local": true, "temperature": 0.8, "max_output": 4096}
```

---

## 3. 用云端模型（可选）

默认角色链第一条是 DeepSeek，密钥只从环境变量读取，不写进项目文件：

```bash
export DEEPSEEK_API_KEY="sk-..."
python3 -m ainovel.cli run --project tmp/demo --chapters 1-3
```

换 OpenAI / Gemini / 任意中转，只改 `config/roles.json` 对应 binding 的
`base_url` / `model` / `api_key_env`（`provider` 保持 `openai_compatible`）。

### 3.1 云端被内容策略拦截时

- 只影响当前章、当前角色：自动切到该角色链上的本地 binding，并锁定本章；
- 后续步骤继续本地，避免「前半章云端、后半章本地」的文风断裂；
- 下一章重新从云端开始；链上没有本地模型时明确报错暂停（`PolicyBlockedError`）。

错误分类：`policy_blocked / rate_limit / timeout / auth / empty / invalid_json / network / quota`，
全部写入 `runs/events.jsonl`。

---

## 4. 检索、嵌入与重建（v0.2 新增）

### 4.1 配置

项目 `project.json` 的 `settings.retrieval`（没有就用默认值）：

```json
{
  "backend": "auto",
  "embedding": {"provider": "hash", "model": "ainovel-hash-384", "dim": 384, "normalize": true},
  "chunking": {"size": 450, "overlap": 60},
  "rerank": {"mode": "hybrid", "vector_weight": 0.75},
  "query_k": 6,
  "max_per_chapter": 2
}
```

- `backend`：`auto`（有 chromadb 用 Chroma，否则本地 JSONL 向量库）/ `chroma` / `local` / `keyword`；
- `embedding.provider`：
  - `hash`：零依赖确定性哈希嵌入，**只适合 demo 与测试**，不是语义模型；
  - `repo`：复用仓库 `embedding_adapters.py`，额外字段
    `interface_format`（openai / azure openai / ollama / ml studio / gemini / siliconflow）、
    `base_url`、`model`、`api_key_env`、可选 `dim`；
- `rerank.mode`：`none` / `hybrid`；接自己的重排模型时实现 `ainovel.retrieval.rerank.Reranker`
  并 `register_reranker("名字", factory)`，再把 mode 改成该名字。

### 4.2 三个集合

| 集合 | 来源 | 元数据 |
|---|---|---|
| `chapters` | `chapters/NNNN.md` 终稿切块 | `chapter / type=chapter / cast / scene / title / source` |
| `settings` | `story_bible/` 人物、规则、地点、伏笔、关系 | `type=character/rule/place/thread/relation / cast / scene / source` |
| `knowledge` | 项目下 `knowledge/` 的 `.md` / `.txt` | `type=knowledge / source=相对路径` |

- **幂等**：同一章重新索引时先按 `chapter` 删除旧块再插入，重复提交不会产生重复块；
- **章节过滤**：检索 `chapters` 时只召回 `chapter < 当前章`，不剧透未来；
- **降级**：向量后端不可用、嵌入失败、索引签名过期或零命中时，自动回退中文 2-gram
  关键词检索，并在 `degraded` 与 `drafts/NNNN.context.json` 里写清原因。

### 4.3 换嵌入模型必须重建

`index/meta.json` 保存签名：`后端 + 嵌入 provider/model/dim/normalize + 切块参数`。

- 签名不一致时，检索先回退关键词（不拿旧向量硬算）；
- 下一次写章前 `ensure_index` 会发现签名变化并**显式全量重建**，原因写进
  `vector.rebuild_reason = signature_changed`；
- 也可以手动重建/查看：

```bash
python3 -m ainovel.cli index --project tmp/demo --status
python3 -m ainovel.cli index --project tmp/demo --rebuild
```

---

## 5. 命令一览

```bash
python3 -m ainovel.cli init    --project DIR [--seed FILE] [--count 3] [--words 1200] [--provider mock]
python3 -m ainovel.cli run     --project DIR --chapters 1-3 [--provider mock|local|cloud|binding名]
python3 -m ainovel.cli run     --project DIR --chapters 4-5 --no-resume      # 强制重跑
python3 -m ainovel.cli run     --project DIR --chapters 1 --stop-after draft # 只写到草稿
python3 -m ainovel.cli context --project DIR --chapter 3 --manifest          # 本章用了什么（含检索）
python3 -m ainovel.cli audit   --project DIR --chapter 3                     # 规则 + 文风 + 检测
python3 -m ainovel.cli cost    --project DIR                                 # 实付/耗时汇总
python3 -m ainovel.cli cost    --project DIR --estimate --chapters 4-10      # 批量前估算
python3 -m ainovel.cli plan    --project DIR --stage chapter_table --force   # 单阶段重跑（走 architect）
python3 -m ainovel.cli plan    --project DIR --stage seed --force --offline  # 不调模型，只用模板
python3 -m ainovel.cli index   --project DIR --status                        # 后端/签名/集合条数
python3 -m ainovel.cli index   --project DIR --rebuild                       # 重建关键词+向量
python3 -m ainovel.cli status  --project DIR
```

`--chapters` 支持 `1-3`、`1,3,5`、空（默认全部待写章）。

---

## 6. 分层摘要与失效规则（v0.2 补全）

| 层级 | 文件 | 触发 | 主要字段 |
|---|---|---|---|
| L0 | `summaries/chapters/NNNN.json` | 每章 commit | summary / events / state_delta / open_threads / source / revision |
| L1 | `summaries/blocks5/0001-0005.json` | 第 5/10/15… 章 | range / chapters / summary / events / open_threads / state_delta |
| L2 | `summaries/blocks10/0001-0010.json` | 第 10/20/30… 章 | 同上 + `blocks_l1`（引用的 L1 块） |
| L3 | `summaries/volumes/V1.json` | 卷末章（`outline/volumes.json` 的 `chapter_range` 末章） | volume{id,title,goal} / range / summary / events / open_threads / state_delta / `blocks_l2` |

- 合并是**确定性结构压缩**（不调模型），保证离线可复现、不丢线索；
- 所有层级都带 `revision`、`stale`、`created_at`、`updated_at`；
- **失效规则**：某章被重写后，覆盖它的 L1/L2/L3 先标记 `stale=true` 并写入
  `stale_reason=chapter_N_rewritten`；块内章节齐全才立即重算（`revision+1`、`stale=false`），
  不齐全则保留旧内容等补齐。实现见 `ainovel/store/summaries.py` 的 `refresh_hierarchy`。

上下文装配会自动使用：P2 近景用 L0 + 上一章结尾原文，P3 中景优先 L2 再 L1，
P3 远景带 L3 卷摘要。

---

## 7. 去 AI 味闭环（三层，最多两轮）

1. **规则层**：7 条文风规则（禁用词、平均句长、短句占比、比喻密度、连续同主语、段首重复、
   章末升华）+ 5 条一致性规则（死者出场、已毁道具、地点瞬移、时间倒退、伏笔逾期）；
2. **LLM 评审层**：`reviewer` 查逻辑与设定冲突，`style_detector` 查 AI 腔与出戏句；
3. **检测评分层**：`ainovel/quality/detector.py` 把上述指标与典型 AI 套句
   （「不是……而是」「空气中弥漫着」「眼底闪过」等）压成 0–100 的 AI 味分数，
   阈值 `settings.style_max_ai_score`（默认 35，越低越严）。

闭环只把**命中问题的段落**交给主笔改写，按段号原地替换，不新增/删除段落；
每轮修订后重跑规则、文风与检测，最多两轮。指标写入 `drafts/NNNN.style.json`：

```json
{
  "chapter": 1,
  "threshold": 35,
  "rounds": 1,
  "converged": true,
  "metrics_before": {"score": 48, "avg_sentence_len": 18.2, "short_ratio": 0.32},
  "metrics_after": {"score": 16, "avg_sentence_len": 17.4, "short_ratio": 0.35},
  "history": [{"round": 1, "targets": 3, "replaced_paragraphs": 3,
               "before": {"score": 48}, "after": {"score": 16}}]
}
```

两轮后仍有**可定位的 blocking 问题**才停在 `needs_review`；检测层的 minor 问题
只记录、不阻断提交。

---

## 8. 增量抽取与账本安全

`ainovel/engine/extract.py`：

1. 主笔定稿后，`extractor` 角色输出 JSON 增量；
2. 本模块做比 `story_bible.validate_delta` 更严的 schema 校验：
   `chapter` 必须匹配、`state_changes.char` 必须存在、`field` 必须在白名单、
   每条变化必须有 `evidence`、伏笔 id 必须存在、`l0.summary` 不能为空；
3. 校验失败把原因反馈给模型**重试一次**；
4. 再失败回退「由章表确定性生成」的最小增量（只写 `last_seen_chapter` 与章表明确的伏笔推进），
   标记 `source=fallback`，并记录 `fallback_reason`；
5. 回退增量仍不合法时整章不写账本（`patch_incomplete=true`），绝不写坏 `story_bible/deltas/`。

重复提交仍是「内容相同即幂等、不同则写 `conflicts/` 并保留旧账本」。

---

## 9. 反向扩写六阶段（接 architect）

```bash
# 全量初始化（mock 时走 mock architect，内容稳定可复现）
python3 -m ainovel.cli init --project tmp/demo --seed fixtures/demo_seed.md --provider mock

# 单阶段重跑：只改这一阶段的 JSON，不连带其他阶段
python3 -m ainovel.cli plan --project tmp/demo --stage cast --force
python3 -m ainovel.cli plan --project tmp/demo --stage chapter_table --force --count 12

# 无模型/无密钥时强制确定性模板
python3 -m ainovel.cli plan --project tmp/demo --stage world --force --offline
```

阶段与产物：

| 阶段 | 产物 | 说明 |
|---|---|---|
| `seed` | `outline/seed.json` | 100–200 字故事种子 |
| `premise` | `outline/premise.json` | 400–500 字梗概 + 终局方向 |
| `cast` | `story_bible/characters.json` + `outline/cast.json` | 人物与关系基础 |
| `world` | `story_bible/world.json` + `outline/world.json` | 硬规则与地点 |
| `volume_outline` | `outline/volumes.json`、`outline/arcs.json` | 分卷与首弧 |
| `chapter_table` | `outline/chapters.json` | 章表（goal/conflict/turn/hook） |

- 每阶段先调 `architect` 角色（严格 JSON + 字段校验），失败自动回退确定性模板；
- 产物都是普通 JSON，可以直接手改，下一次读取立即生效；
- 每次运行的来源与降级原因写入 `outline/stage_state.json`（`source=llm/deterministic/existing`）；
- mock provider 会回显阶段模块传入的确定性 fallback，因此 demo 内容稳定，且链路仍经过
  「角色 → 模型链 → JSON 校验」全流程。

---

## 10. 产物与断点

```
<project>/
  project.json                # 进度、统计、settings.retrieval
  seed.md
  config/roles.json           # 角色 → 模型链（密钥用环境变量名）
  config/style_profile.json   # 文风档案（禁用词、句法阈值）
  outline/                    # S1–S6 产物 + stage_state.json
  story_bible/                # 设定库 + deltas/ 增量账本
  drafts/0001.plan.json       # 本章节拍
  drafts/0001.draft.md        # 草稿（可反复改）
  drafts/0001.audit.json      # 规则+文风+检测+审校问题（带段落定位）
  drafts/0001.style.json      # 去 AI 味每轮指标（before/after）
  drafts/0001.context.json    # 上下文 manifest（分区/来源/检索/降级）
  drafts/0001.state.json      # 断点：每步输入哈希与产物
  drafts/0001.partial.md      # 写作台「停止并保留」的流式占位残留（可删）
  chapters/0001.md            # 终稿（只有 commit 成功才出现）
  summaries/chapters/         # L0
  summaries/blocks5/          # L1
  summaries/blocks10/         # L2
  summaries/volumes/          # L3
  knowledge/                  # 可选：设定资料，自动进入 knowledge 集合
  index/meta.json             # 后端、签名、三集合条数
  index/vectors/              # 本地向量库（或 index/chroma/）
  index/chunks.jsonl          # 关键词倒排（降级用）
  runs/events.jsonl           # 调用 token/耗时/成本/降级
  conflicts/                  # 写回冲突（保留旧账本）
```

**断点语义**：每步产物带输入哈希（上下文指纹 + 模型签名 + 提示词版本）。
同一输入直接复用；`draft` 后中断不会重新起草，`commit` 只执行一次。
`chapters/` 与 `drafts/` 分离，任何一步失败都不会留下半截终稿。

---

## 11. 测试

```bash
pip3 install pytest      # 只有跑测试才需要
python3 -m pytest tests -q
```

v0.5 共 **93 个用例**，全部离线（只用 mock，不调用任何付费 API）：

- 索引：同章重复写入幂等、内容变短旧块清理、章节过滤、settings/knowledge 召回、
  关键词降级；
- 换嵌入模型：签名失效 → 检索回退关键词 → `ensure_index` 显式重建 → 新签名可用；
  Chroma 在安装时额外跑一条后端用例（未安装自动跳过）；
- 摘要：10 章触发 L2、卷末触发 L3、字段完整、重写章后 stale 标记与 L1/L2 重算；
- 抽取：正常走 LLM、schema 非法时重试一次再回退、回退账本仍合法、白名单与伏笔校验；
- 文风：两轮内收敛、只改问题段落、`style.json` 记录前后指标、禁用词被实际清掉；
- 扩写：六阶段都经 architect（mock）落盘、单阶段 force 重跑不连带、非法 JSON 回退、
  `--offline` 确定性模板、章表 JSON 可手改；
- 桌面端（`QT_QPA_PLATFORM=offscreen`）：9 项导航与页面栈启动、首页 / 章表 / 写作台渲染、
  打开章节正文、问题段落标记、批量重跑上限 3（第 4 章被拒绝）、停止后保留
  `drafts/NNNN.partial.md`、120 章表格、深浅色切换、命令面板过滤、缺 PySide6 安装提示、
  `python -m desktop` 实际启动；
- v0.4 桌面：向导改种子 → 确认 → 六阶段逐个 force 重跑并落到章表、设置保存后新开窗口仍生效、
  体检命中文风问题并能定位到章节/段落、忽略后从列表消失且写入用户配置、
  前情 L0/L1/L2/L3 数量与层级切换；
- 策略开关：关闭 `lock_local_after_policy` 后仍切本地完成本章，但不写 `policy_local` 锁；
- v0.5：设定库人物编辑落盘、缺 name 时 ERROR 拒绝写入、关系变更历史展示；
  嵌入（hash）→ 检索 `local/chroma` 且 rerank=hybrid；嵌入被强制不可用时回退
  `keyword` 并记录 degraded；LLM 重排服务不可达时回退 hybrid；`启动.command` 语法与
  可执行位、`使用说明.md` 关键步骤；
- 原有：预算不裁 P0/P1、断点续跑、PolicyBlocked 切本地、重复 commit 不覆盖账本、
  五条一致性规则、成本可查、3 章端到端、`ainovel/` 无 GUI import、CLI smoke。

---

## 12. 已知限制（v0.5）

1. **版本历史仍是占位页**：导航保留；章节差异、回滚留到后续版本。
2. **写作台正文只读**：不在界面里编辑或保存终稿，避免绕过引擎 commit 与账本校验。
3. **流式生成是 mock 占位**：按章表字段拼段落、按节拍吐出，不发真实模型请求；
   停止只写 `drafts/NNNN.partial.md`。
4. **批量重跑串行且上限 3 章**：这是界面侧的长任务保护；暂时没有暂停队列与并行。
5. **设定库以 JSON 编辑为主**：没有关系图可视化，也不能在页面里新增条目；复杂结构
   仍需手改 JSON，保存前由 `validate_bible` 兜底。
6. **LLM 重排是单次打分**：服务不可达或返回格式异常时静默回退 hybrid；重排 token 成本
   未计入 `runs/events.jsonl`。
7. **向导重跑会覆盖大纲**：「重跑本阶段」按引擎语义重写该阶段产物；章表重跑会重建
   `outline/chapters.json`，已有正文不会删除，但新增/删除章节需自行确认。
8. **体检只跑规则**：一致性 + 文风规则，不调用 LLM 评审，也不自动改写；定位后需到写作台人工处理。
9. **PySide6 是额外依赖**：未安装时桌面端给出安装提示并退出（引擎与 CLI 不受影响）。
10. **hash 嵌入不是语义模型**：默认 demo 用哈希嵌入保证离线与确定性；真实写作请在设置里
    选 Ollama / LM Studio / 云端嵌入，或把 `embedding.provider` 改成 `repo`。
11. **Chroma 只是可选后端**：已在本仓库测试环境用 `chromadb 1.5.9` 验证；
    未安装时自动用本地 JSONL 向量库，检索接口不变。
12. **L2/L3 是确定性合并**：先把结构压缩做扎实，`summarizer` 的模型润色留到下一版。
13. **修订只做「按段替换」**：不会改情节走向；两轮后仍有 blocking 问题会停在
    `needs_review` 等人工确认。
14. **分段写作未实现**：`segment_mode` 仍只做检测与降级标记。
15. **mock 正文是模板文本**：用于链路验收，不代表真实文风质量。
16. **macOS 启动脚本未实机双击**：`bash -n` 与可执行位已验证，但 Gatekeeper 行为、
    Python 安装器差异仍以真实 Mac 为准；遇到问题请附终端完整输出。
17. **一键脚本会联网安装依赖**：首次运行需要网络；公司网络/镜像问题可按《使用说明.md》
    换清华源或改用手动启动。

---

## 13. 不可动边界

- 不修改 `config.json`、`app.log`、`vectorstore/`；
- 不修改用户输出目录下的 `Novel_architecture.txt`、`Novel_directory.txt`、`chapters/`、
  `global_summary.txt`、`character_state.txt`（`ainovel` 项目目录与它们完全分离）；
- `novel_generator/story_bible.py` 是设定库与增量账本的唯一写入者，`ainovel` 只通过它读写账本。
