# ainovel v0.1 —— 离线可跑的长篇生成核心闭环

这一版把「总体架构 → 章节目录 → 章节草稿 → 定稿与状态写回」从 GUI 里解耦出来，
做成纯标准库的 `ainovel/` 包：不装任何第三方依赖也能在 macOS 上解压即跑，
用本地模型（Ollama / LM Studio / vLLM）就能写完 3 章，并留下可续跑的断点与可查的成本日志。

> 旧的 CustomTkinter 界面、`config.json`、`app.log`、`vectorstore/` 与用户输出目录都没有改动。
> `ainovel/` 不 import `customtkinter`，也不 import `ui.*`。

---

## 1. macOS 解压后的三步

**第 1 步：确认 Python（macOS 自带即可，无需 pip 安装）**

```bash
python3 -V     # 需要 3.10 及以上；只用到标准库，不需要 pip install -r requirements.txt
```

**第 2 步：进入解压后的目录**

```bash
cd AI_NovelGenerator
```

**第 3 步：跑离线 demo（mock 模型，不联网、不花钱）**

```bash
python3 -m ainovel.cli run --project tmp/demo --chapters 1-3 --provider mock
```

第一次运行会自动初始化 `tmp/demo`（S1 种子 → S2 梗概 → S3 人物 → S4 世界观 → S5 分卷 → S6 章表
+ 设定库），随后连跑 3 章，终稿在：

```
tmp/demo/chapters/0001.md
tmp/demo/chapters/0002.md
tmp/demo/chapters/0003.md
```

想先手工初始化（指定种子文件）：

```bash
python3 -m ainovel.cli init --project tmp/demo --seed fixtures/demo_seed.md --provider mock
```

> `mock` 只用于验证链路（提示词拼装、预算、审校、写回、断点、成本），正文是模板文本；
> 想要真正的小说正文，请按第 2 节接本地模型或第 3 节接云端模型。

---

## 2. 用本地模型（推荐，离线自足）

### 2.1 Ollama

```bash
brew install ollama
brew services start ollama          # 或前台运行：ollama serve
ollama pull qwen3:14b               # 8B–14B 适合 16GB 内存；32B 需要更大内存
```

项目初始化时生成的 `tmp/demo/config/roles.json` 里，每个角色链的最后一条就是
`local-ollama`（`http://127.0.0.1:11434`，`qwen3:14b`）。把云端 binding 删掉或置后即可，
也可以直接用只保留本地 binding 的方式运行：

```bash
python3 -m ainovel.cli run --project tmp/demo --chapters 1-3 --provider local
```

### 2.2 LM Studio

1. 在 LM Studio 里下载一个中文写作模型（Qwen / GLM / Mistral 均可）；
2. 打开 **Developer → Start Server**（默认 `http://127.0.0.1:1234`）；
3. 在 `config/roles.json` 里加一条 binding：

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

两者都提供 OpenAI 兼容接口，用同一个 `openai_compatible` provider：

```bash
python -m vllm.entrypoints.openai.api_server --model Qwen/Qwen3-14B --port 8000
```

```json
{"name": "local-vllm", "provider": "openai_compatible", "model": "Qwen/Qwen3-14B",
 "base_url": "http://127.0.0.1:8000/v1", "local": true, "temperature": 0.8, "max_output": 4096}
```

> 弱模型建议保持 `"segment_mode": true`，后续版本会按节拍分段写，避免 `max_tokens` 截断。
> v0.1 已支持长章需求检测与降级标记，但分段写作本身留到下一版。

---

## 3. 用云端模型（可选）

默认角色链的第一条是 DeepSeek（便宜、中文稳），密钥只从环境变量读取，**不写进项目文件**：

```bash
export DEEPSEEK_API_KEY="sk-..."
python3 -m ainovel.cli run --project tmp/demo --chapters 1-3
```

换成 OpenAI / Gemini / 任意中转，只改 `config/roles.json` 里对应 binding 的
`base_url` / `model` / `api_key_env` 即可（`provider` 保持 `openai_compatible`）。

### 3.1 云端被内容策略拦截时会发生什么

- **只影响当前章、当前角色**：自动切到该角色链上的本地 binding，并把本章标记为「已切本地」；
- 后续步骤继续用本地，避免「前半章云端、后半章本地」的文风断裂；
- 下一章重新从云端开始尝试；
- 如果链上没有本地模型，会**明确报错并暂停**（`PolicyBlockedError`），不静默降质、不绕过审查。

错误分类：`policy_blocked / rate_limit / timeout / auth / empty / invalid_json / network / quota`，
每一类都写进 `runs/events.jsonl`。

---

## 4. 命令一览

```bash
python3 -m ainovel.cli init    --project DIR [--seed FILE] [--count 3] [--words 1200] [--provider mock]
python3 -m ainovel.cli run     --project DIR --chapters 1-3 [--provider mock|local|cloud|binding名]
python3 -m ainovel.cli run     --project DIR --chapters 4-5 --no-resume      # 强制重跑
python3 -m ainovel.cli run     --project DIR --chapters 1 --stop-after draft # 只写到草稿，模拟中断
python3 -m ainovel.cli context --project DIR --chapter 3 --manifest          # 本章参考了什么
python3 -m ainovel.cli audit   --project DIR --chapter 3                     # 对现有草稿跑规则+文风检查
python3 -m ainovel.cli cost    --project DIR                                 # 实付/耗时汇总
python3 -m ainovel.cli cost    --project DIR --estimate --chapters 4-10      # 批量前估算
python3 -m ainovel.cli plan    --project DIR --stage chapter_table           # 单阶段重跑
python3 -m ainovel.cli status  --project DIR
python3 -m ainovel.cli index   --project DIR --rebuild
```

`--chapters` 支持 `1-3`、`1,3,5`、空（默认全部待写章）。

---

## 5. 产物与断点

```
<project>/
  project.json                # 进度、统计（token/耗时/成本）
  seed.md                     # 用户输入（只写一次）
  config/roles.json           # 角色 → 模型链（密钥用环境变量名）
  config/style_profile.json   # 文风档案（禁用词、句法阈值）
  outline/                    # S1–S6 产物：seed/premise/volumes/arcs/chapters
  story_bible/                # 设定库：world/characters/relations/threads/chapter_plan
  story_bible/deltas/         # 按章增量账本（只追加，不覆盖）
  drafts/0001.plan.json       # 本章节拍
  drafts/0001.draft.md        # 草稿（可反复改）
  drafts/0001.audit.json      # 规则+文风+审校问题清单（带段落定位）
  drafts/0001.state.json      # 断点：每步输入哈希与产物
  chapters/0001.md            # 终稿（只有 commit 成功才出现）
  summaries/chapters/0001.json# L0 章摘要
  summaries/blocks5/          # L1 五章块摘要（第 5/10/15… 章触发）
  index/                      # 关键词索引（向量库占位）
  runs/events.jsonl           # 每次模型调用的 token/耗时/成本/降级
  conflicts/                  # 写回冲突（保留旧账本，等人确认）
```

**断点语义**：每步产物带输入哈希（上下文指纹 + 模型签名 + 提示词版本）。
同一输入直接复用；在 `draft` 之后中断，重启不会重新起草，`commit` 只会执行一次。
`chapters/` 与 `drafts/` 分离，任何一步失败都不会留下半截终稿。

**重复提交**：同一章再次 commit 时，增量账本内容相同视为幂等（不重写）；
内容不同则写入 `conflicts/chapter_NNN.json`，旧账本原样保留。

---

## 6. 这一版实现了什么

| 模块 | 内容 |
|---|---|
| `ainovel/llm` | 角色→模型链（writer/reviewer/extractor/style_detector/summarizer/architect）、七类错误分类、OpenAI 兼容 + Ollama 原生 + mock、成本与耗时记账 |
| `ainovel/context` | P0–P4 分区装配、预算裁剪（P0/P1 永不裁）、manifest（分区/来源/丢弃项/降级） |
| `ainovel/engine` | 单章闭环 context→plan→draft→rule_check→audit→revise→commit、三步断点、提交 saga、L0/L1 摘要、索引 |
| `ainovel/quality` | 五条一致性规则（死者/道具/地点/时间/伏笔）+ 七条文风规则（禁用词/句长/短句/比喻/同主语/段首/章末升华），全部定位到段落 |
| `ainovel/engine/stages.py` | 反向扩写六阶段接口 + 确定性最小实现（种子→梗概→人物→世界观→分卷→章表） |
| `ainovel/api.py` / `cli.py` | 门面函数与 CLI，全部可脱离 GUI 调用 |

文风阈值与禁用词在 `config/style_profile.json`，可以直接改，不用动代码。

---

## 7. 测试

```bash
pip3 install pytest      # 只有跑测试才需要
python3 -m pytest tests -q
```

45 个用例，全部离线（只用 mock，不调用任何付费 API），覆盖：

- 预算不裁 P0/P1；
- `draft` 后中断可续跑、不重复起草、commit 只执行一次；
- `PolicyBlocked` 自动切本地并锁定本章、下一章恢复云端、无本地模型时明确暂停；
- 重复 commit 不覆盖账本、冲突增量写 `conflicts/`；
- 五条一致性规则全部命中，且回忆/旅行/时间前进不误报；
- 七条文风规则都能定位到段落；
- 每章 token/耗时/成本可查，批量前可估算；
- 3 章端到端、`ainovel/` 无 GUI import、CLI smoke。

---

## 8. 已知限制（v0.1）

1. **没有 GUI**：本版只交引擎与 CLI；旧界面仍按 `engine_mode=legacy` 使用，不受影响。
2. **检索是关键词占位**：`index/` 用中文 2-gram 倒排，不是 Chroma 向量；接口已固定，
   接入向量库时按 `index/meta.json` 的签名重建（换嵌入模型必须重建）。
3. **摘要只到 L1**：L2（10 章）/L3（卷）只保留接口与目录，未做生成。
4. **反向扩写是确定性模板**：`architect` 角色的模型链已接好，但 v0.1 的默认实现不调用模型；
   demo 人物/世界观是内置示例，用于验证链路。
5. **修订只做「按段替换」**：不会改情节走向；2 轮仍不过会停在 `needs_review` 等人工确认。
6. **分段写作未实现**：`segment_mode` 只做检测与降级标记，长章仍是一次性输出。
7. **mock 正文是模板文本**：用于链路验收，不代表真实文风质量。
8. **macOS 未实机验证**：`ainovel/` 只用标准库（`urllib`/`json`），无平台相关代码；
   首次运行如提示缺少 Python，请用 `python3 --version` 确认版本 ≥ 3.10。

---

## 9. 不可动边界

- 不修改 `config.json`、`app.log`、`vectorstore/`；
- 不修改用户输出目录下的 `Novel_architecture.txt`、`Novel_directory.txt`、`chapters/`、
  `global_summary.txt`、`character_state.txt`（`ainovel` 项目目录与它们完全分离）；
- `novel_generator/story_bible.py` 是设定库与增量账本的唯一写入者，`ainovel` 只通过它读写账本。
