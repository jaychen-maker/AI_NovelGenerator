# ainovel v0.6 —— 版本历史 / 可编辑写作台 / LLM 评审 / 真实流式

v0.6 补齐 v0.5 留下的四块核心能力，让「写—改—对比—恢复」成为完整闭环。

- 左侧导航 9 项全部可用：首页、向导、设定库、章表、写作台、前情回顾、体检中心、
  **版本历史（v0.6 新增）**、设置；
- **版本历史**：`versions/NNNN/0001.json` 起逐版记录草稿 / 终稿 / 修订 / 分支；
  页面按章浏览版本列表、看段级红绿差异，恢复时只新增 `branch` 版本，不删原稿、
  不动 `chapters/` 与 `drafts/` 里的现有文件；
- **写作台可编辑**：正文不再只读；「保存草稿」写 `drafts/NNNN.draft.md` 并记一条版本，
  「应用修订建议」按问题 `span` 只替换该片段并记一条 `revision` 版本；
  终稿仍由引擎 commit 写 `chapters/NNNN.md` 并走账本校验，界面不直接写终稿；
- **体检中心接 LLM 评审**：规则 + 文风 + 设置里的「校验」角色评审合并去重、
  按严重度排序；评审失败/降级只显示规则结果并在摘要写明原因，仍可忽略与定位；
- **真实流式生成**：主笔不是 mock 时走 OpenAI 兼容 SSE（LM Studio / vLLM /
  云端）或 Ollama JSONL，逐段追加显示；中途停止保留已写内容到
  `drafts/NNNN.partial.md`；mock 流式仍保留；
- **测试**：新增 v0.6 测试覆盖版本 diff 与恢复、段落编辑落盘、span 修订、
  评审合并与降级、流式停止保留、SSE / JSONL 解析；
- 启动仍是 `python -m desktop`；旧 CustomTkinter 界面、`config.json`、`app.log`、
  `vectorstore/` 与用户输出目录都没有改动。

---

## 0. 版本历史（v0.6 新增）

**数据位置**：项目目录内，跟着小说走，不写用户配置目录。

```
versions/0001/0001.json
versions/0001/0002.json ...
```

每条记录包含：`id / seq / chapter / kind / hash / chars / created_at / parent /
branch / note / source / meta / text`。

- `kind`：`draft` 草稿、`final` 终稿、`revision` 修订、`branch` 分支；
- 引擎在生成草稿、修订完成、commit 终稿时自动记录；
- 同分支、同 kind、同 hash 的连续记录自动去重，重复跑同一章不会刷版本；
- 页面上：
  - 左侧选章，中间是版本列表（最新在前）；
  - 「对比上一版」看段级红绿差异，`[+]` 新增、`[-]` 删除、`[~]` 改写；
  - 「对比当前正文」把选中版本与写作台当前文本比较；
  - 「恢复为新分支」新增一条 `branch` 版本（`branch=restore-<id>`，`parent=<id>`），
    旧版本与正文文件都不动；
  - 「在写作台打开」把版本内容载入编辑器，由你自己决定是否保存草稿。

---

## 1. 写作台编辑与 span 修订（v0.6 新增）

- 「打开章节」优先终稿，其次草稿，最后 `drafts/NNNN.partial.md`；
- 正文可直接编辑；「保存草稿」：
  - 写 `drafts/NNNN.draft.md`；
  - 记一条 `draft` 版本（来源 `desktop`）；
  - 重新跑规则/文风审校并刷新右侧问题列表；
- 「应用修订建议」：
  - 先选中右侧一条带 `span` 的问题；
  - 弹窗里预填 `suggestion`，确认后只替换 `[start, end)` 这一段；
  - 保存为 `revision` 版本；若正文在审校后被手动改过，会提示先保存草稿再应用，
    避免偏移错位；
- 终稿仍走引擎：回到章表重跑本章，或由 CLI `python -m ainovel.cli run` 提交；
  commit 负责写 `chapters/NNNN.md`、抽取增量、写账本、摘要与索引。

---

## 2. 体检中心：LLM 评审合并（v0.6 新增）

- 规则与文风检查永远跑，不依赖模型；
- 设置里「校验」角色的 provider/model 会被逐章调用一次 LLM 评审；
- 合并规则：
  - 同章、同段、同义消息（去标点空格后前 40 字相同）只保留规则结果；
  - 其余评审问题以 `kind=reviewer` 加入，按 `blocker → major → minor`、
    章号、段号排序；
- 评审不可用/降级时：
  - 摘要显示「评审：… 不可用/降级，仅规则结果（原因）」；
  - 规则结果照常展示，忽略与定位不受影响；
- mock 校验角色会返回空评审，不产生费用；真实评审会产生 token 成本。

---

## 3. 真实流式生成（v0.6 新增）

- 设置里的主笔是 `mock` → 仍用占位流式（不联网、不花钱）；
- 其它 provider → 真实流式：
  - OpenAI 兼容：`POST {base_url}/chat/completions`，`stream=true`，逐行解析
    `data: {...}` SSE 与 `[DONE]`；
  - Ollama：`POST {base_url}/api/chat`，逐行解析 JSONL 的 `message.content`；
  - 每收到一段就追加到编辑器；
- 「停止并保留」：设置停止标记后，provider 在下一次读取前退出，返回已写文本；
  写作台把内容写入 `drafts/NNNN.partial.md`，不覆盖草稿与终稿；
- token / 耗时 / 成本会写入 `runs/events.jsonl` 的 `stream_finished` 事件，
  并在写作台状态栏显示保留字数；本地模型成本为 0。

---

## 4. 测试（v0.6 新增）

```bash
python -m pytest tests -q
```

v0.6 新增用例：

- 引擎记录草稿/终稿版本，版本目录在项目内；
- `diff_paragraphs` 能识别 insert / replace；
- `restore_as_branch` 新增分支且不改动终稿；
- `apply_span_revision` 只替换指定 span，越界/无变化返回 False；
- 评审问题与规则问题合并去重、按严重度排序；
- `review_llm` 正常解析 JSON，模型失败时返回 degraded 原因；
- OpenAI SSE / Ollama JSONL 流式解析与中途停止；
- 版本历史页列表、段级 diff、恢复新分支；
- 写作台段落编辑保存草稿、span 修订保存 revision 版本；
- 体检中心合并评审、评审不可用时降级并标注原因；
- 真实流式 worker 停止后保留已写内容到 `drafts/NNNN.partial.md`。

全部测试离线运行，只使用 mock provider 与假 HTTP 响应，不访问真实 API。

---

## 5. 已知限制

- 版本历史按章存整份正文快照，长篇全量版本会占用磁盘；目前没有自动清理策略，
  需要时可手动删除 `versions/NNNN/` 里的旧文件（不影响正文与账本）；
- 恢复分支只新增版本记录，不会自动把分支内容写成草稿或终稿，需要用户确认保存；
- 写作台保存草稿会直接覆盖 `drafts/NNNN.draft.md`，历史内容靠版本记录找回；
- span 修订只在审校后未改动正文时允许应用，避免偏移错位；段落增删仍靠手动编辑；
- 体检中心的 LLM 评审逐章调用，长篇会产生相应 token 成本；mock 角色不产生费用；
- 真实流式对兼容层要求 `stream=true` 的 SSE；少数只返回整段 JSON 的服务会表现为
  「一次追加全部内容」而不是逐段；
- Ollama 的 token 统计取 `prompt_eval_count / eval_count`，部分模型可能返回 0，
  此时按字符估算；
- 版本页差异是段落级，不做字级 diff；同一段内小改动会整段标红/标绿。

---

## 6. 启动与旧版说明

```bash
cd AI_NovelGenerator
python3 -m desktop
```

macOS 作者可直接双击 `启动.command`，步骤见 [使用说明.md](使用说明.md)。
旧 CustomTkinter 界面（`main.py` / `ui/`）仍在仓库中，但 v0.1 起的生成与桌面能力都在
`ainovel/` + `desktop/`；两者互不影响。
