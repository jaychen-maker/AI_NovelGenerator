# ainovel v0.7.9 —— 7B 定稿崩溃、空 participants、body_state、自检部分成功

v0.6 补齐 v0.5 留下的四块核心能力，让「写—改—对比—恢复」成为完整闭环；
v0.6.1 修数据安全、流式终态、依赖体积与文档；
v0.6.2 修嵌入依赖回归与账本损坏未阻断提交；
v0.6.3 修检索重建失败中断与可选依赖体积口径；
v0.7.0 修实机反馈的「配置看不懂、结果看不清」问题，并把自检做成一条命令；
v0.7.1 修云端真实小模型（Qwen2.5-3B / Ollama CPU）自检暴露的硬伤；
v0.7.2 用同一个 3B 重跑，逐条堵死仍然跑出 1/3 committed 的路径；
v0.7.3 按「3B 诚实失败」的路径改设计适配，不再要求弱模型一次给全表；
v0.7.4 拦假人名、尾随分隔符判截断；
v0.7.5 脚手架过滤、身份硬事实、文风分可用性、补拍与去重封顶、账本语义；
v0.7.6 规则类问题进自动修订，复读口径统一；
v0.7.7 压正文重复、短章不再定稿。
v0.7.8 去重封顶按字数算、封顶明细留痕、拍内重写不再过敏感。
v0.7.9 修修订缓存签名崩溃、空 events、body_state 语义与自检部分成功。

## v0.7.9 修复

- **P0-1 定稿崩溃**：修订缓存签名把 code / paragraph / severity / message 全部归一化
  （None→-1，数字→int，其余→str）后再排序；审计里段号既有 2 又有 None 时不再抛
  `TypeError`，定稿与断点恢复都能正常走完。
- **P0-2 participants 为空**：LLM 返回 events=[] 时，用本章 cast / L0 摘要 / 正文人名
  生成一条 fallback 事件，participants 至少含 cast，落盘 delta 不再为空；记
  `events_fallback` / `participants_fallback`，正文出现的配角名照常并入。
- **P1-3 body_state 语义**：只接受白名单（健康/受伤/疲惫/昏迷/中毒/失血/骨折/发烧/
  饥饿/醉酒/虚弱/死亡/失踪等）或「部位+症状」形态；不匹配时 body_state 置「未知」，
  原文进 `physical_notes`，情绪拆到 `emotional_state`，记 `body_state_invalid`。
- **P1-4 自检部分成功**：每章定稿后立即把正文复制到输出目录 `chapters/`；后续章节失败
  时保留已提交章节并写部分报告与 metrics，报告标「部分完成」，退出码非 0。

## v0.7.8 修复

- **P0-1 封顶按字数不是段落数**：`dedupe_with_report` 的 20% 上限改为
  「被删段落字数 / 全章字数」；删一段却占全章 31% 时同样判 `capped`，触发合并改写或
  保留相似度最高项，并标 `dedupe_capped`。`dedupe.json` 增加 `limit_basis: "words"`、
  `removed_words`、`total_words`、`removed_ratio`。
- **P0-2 封顶追加删除留明细**：封顶路径下所有被删/被合并段落都写入
  `drafts/NNNN.dedupe.json`（段号、字数、相似度、原因、动作 merge/remove），不再只记
  degraded 计数，删除条数与正文一致。
- **P0-3 拍内重写不过敏感**：只有整拍重复率 >0.35 或存在相似度 ≥0.9 的近似段才重写；
  0.22 这类轻度相似只记 `beat_similarity`，不额外花一次调用。

## v0.7.7 修复

- **P0-1 生成期防复读**：每写一拍前，把本章已写内容里重复次数最高的句子/6-gram
  （最多 8 条）作为「禁用句」注入下一拍 prompt，明确不许复用其句式与比喻。每拍写完与
  本章已写内容比对，重复率 >0.35 或出现近似段就带禁用句重写一次；仍重复则删掉重复句并
  记 `beat_duplicate_removed`。去重封顶不再「保留重复」：先对重复段做一次合并改写
  （保留独有细节），改写失败或仍重复就删；删完仍标 `dedupe_capped` + `needs_review`。
- **P0-2 短章补足或阻断**：目标 1200 字，不足 85% 继续写拍，最多 6 拍；6 拍后仍不足
  85% 不再 commit 到 `chapters/`：状态 `needs_review`、`review_codes` 含 `too_short`，
  正文留在 `drafts/` 并写明实际字数与原因。`settings.min_words_ratio` 默认 0.85。
- **P0-3 比喻与禁用词进修订**：`style.metaphor_density` 从 minor 升为 major，只标比喻
  最密的段落；禁用词（莫名的、不由得、仿佛、似乎等）与复读清单都带段号进入定向修订。
- **P0-4 style_detect 超时**：默认 timeout 300s、送检采样 800 字（首尾各 400）、
  max_tokens 400；仍失败则 `ai_score=None` / `available` 之外的 `unavailable`，不伪造分数。
- **P0-5 participants 配角入账**：抽取后按 `characters.json` 的 name/aliases 扫描事件
  摘要与本章正文，出现的人名并入 participants，记 `participants_name_match`。

## v0.7.6 修复

- **P0-1 规则问题进自动修订**：带段号且非阻断的规则问题（至少
  `rule.unknown_address_term`）现在通过 `_revisable` 进入 `revision_blocks` 与现有
  定向修订循环（最多两轮），仍受段落去重、引号成对、span 偏移校验保护。阻断类规则
  （死者出场、道具不可用、地点瞬移、时间倒退）明确排除，保持暂停等人工处理。
- **缓存失效**：新增 `RULE_SET_VERSION`（`rules-v0.7.6`）。audit/revise 的缓存键除
  段哈希外还要求规则集版本一致，修订缓存另比对问题签名——旧版本留下的
  `steps.revise.rounds=0` 不会再把新规则挡在门外。
- **P1-2 复读口径统一**：报告与指标只保留一套带段号的 `repeats`（精确重复句 +
  8-gram 片段），删除 6-gram `repeated_phrases` 字段与对应表头，避免同一格两套数字。

## v0.7.5 修复

- **P0-1 提示词尾巴泄漏**：`draft_prompt` / `segment_prompt` 不再以祈使句或冒号收尾；
  正文后处理增加行级脚手架过滤，「现在开始写」「以下是正文」「【正文】」「（本章完）」
  等整行直接删除并记 `prose_scaffold_removed`，只做整行精确匹配，不动正常叙述。
- **P0-2 身份与称谓硬约束**：章节上下文新增「身份硬事实」块（`名字 = 身份/职业（地点）`，
  并明写「不得改变身份，不得使用未给出的称谓」）；审校新增
  `rule.unknown_address_term`：正文出现「X师傅/X先生/X女士/X老板」而 X 不在人物表姓氏里
  判 major、带段号、进入定向修订；「陈师傅」「周先生」这类正常称谓不误报。
- **P0-3 文风检测不许出假分数**：`style_detect_timeout`（默认 180s）与
  `style_detect_max_tokens`（默认 600）可配，送检文本最多 1200 字（首尾各 600），
  规则检测仍跑全文。全部超时/失败时 `ai_score=None`、`ai_score_status="unavailable"`，
  报告与指标显示「不可用（超时）」，均值不计入。新增复读清单（精确重复句 + 8-gram
  重复片段，带段号），并转成可定位的 minor 问题供定向修订。
- **P0-4 字数下限与去重上限**：终稿低于目标 85% 先补写缺失节拍（最多 3 拍，重复内容
  不追加）；仍不足则照常 commit，但 `needs_review=True`、`review_codes` 含 `too_short`
  并记录实际字数。去重把删除/合并明细写到 `drafts/NNNN.dedupe.json`（段号、字数、
  相似度、原因、动作）；删除字数超过全章 20% 时先合并改写，仍重复才删并标
  `dedupe_capped` + `needs_review`。
- **P0-5 账本语义**：events `participants` 为空时回退到本章 cast 或摘要/正文中出现的人名，
  记 `participants_fallback`，cast 非空时不再写 `[]`；`body_state` 只保留伤/疲劳/饥饿/
  中毒/衣着等身体状态，情绪词移到 `emotional_state` 或丢弃，记 `body_state_invalid`。

## v0.7.4 修复

- **C1 假人名拦截（major）**：`description` 抽名后加形态校验与黑名单。拒绝
  「信息／未知／不详／无名／某人／路人／名字／姓名／保密／不愿透露」等词，拒绝含
  「的、了、是、没有、任何」的串，长度限 2–4 个汉字；不通过就丢弃并记
  `name_missing`，不写入 `characters.json`，因此也不会进入上下文与检索。
  模型直接给的 `name` 若是这些词（如 `未知`、`保密`）同样按 `name_invalid` 丢弃。
  丢弃个别条目不再强制整阶段重试：只要还剩 ≥2 个真名就直接采用。
- **C2 尾随分隔符判截断（minor）**：卷/弧目标以「，、；：」结尾也视为截断，按分句
  回退修复，修不动就用兜底目标句，统一记 `goal_truncated:minor`。

## v0.7.3 修复

- **P0-1 章表分批生成**：不再一次请求 N 章。按卷、按 `settings.table_chunk_size`
  （默认 3，可配）分批请求「第 X–Y 章」，并带上已生成最后一章的目标与钩子保持连贯；
  每批校验章号连续、数量正确后才合并。单批两次仍不足就缩到 1 章逐章请求，仍失败
  明确报错「第 X 章生成失败」，绝不用占位补齐。3 章的书即使模型每次只给 1 章，
  也能用 3 次单章调用凑齐；120 章的书按卷分批，不会一次性索要全表。
- **P0-2 人物阶段容错**：`name / 姓名 / 角色名 / 人物名` 都认；缺 name 时从
  description 提取（`姓名：X` 或「周牧，账务经理」这类开头）；仍无名字的条目丢弃并
  记录。结果不完整（缺名、人数不足）自动用同一模型简化提示重试一次，仍失败才终止；
  world / volume 阶段同样加一次重试。
- **P0-3 原始输出落盘**：每次 architect 调用把 prompt、原始返回、attempt、耗时写到
  `outline/raw/<stage>_attempt<N>.json`，并回写本次是否被阶段采纳；失败报告与排查
  建议都指向该目录，不再指向空的 `drafts/audit`。
- **P0-4 分卷与步骤**：卷标题缺失用 logline 前 12 字或「第 N 卷」兜底并标 minor；
  目标句被截断（以「的」「事」等虚词收尾）按分句回退修复，修不动就用兜底目标句，
  不再原样留半句。自检 steps 同一阶段只保留一条最终状态，不再先 True 后 False 重复。
- **P0-5 弱模型提示**：模型名解析 <7B 时，运行前提示「章表将按 1–3 章分批，耗时会更长」，
  仅提示不阻断。

## v0.7.2 修复

- **P0-1 章表失败必须终止**：自检阶段异常立即结束，rc≠0，不进入写章，报告写明失败
  阶段；真实 provider 下人物表为空、或只有「主角／对手」占位、或本章出场人物全是占位，
  `ChapterRunner` 直接报错，不再带着 init 占位章表写作；
- **P0-2 清掉残留 demo 文案**：分卷/分弧确定性回退改为从中性 logline 推导，删除
  「第一卷 檀香 / 账房 / 苏明远」；`mock` 默认地点从「青石巷」改为「旧城」；全库
  demo 词只出现在 `DEMO_*` 常量与显式 demo 分支；
- **P0-3 审校不再一票否决**：只有硬规则（`rule.dead_character`、`rule.item_unavailable`、
  `rule.location_teleport`、`rule.time_regression`）能阻断 commit；reviewer major 只进
  `needs_review` 与 `review_codes`；定位不到段落的 reviewer 条目降为 minor，不参与 gate；
- **P0-4 正文净化**：`C-xxx` 能映射就换成人名，映射不到删该句并记录；丢弃引号不完整、
  以逗号/顿号/开引号结尾的截断残句；prompt 同时出现真名与「主角／对手」时只保留真名，
  正文里的占位名也替换为真名；
- **P0-5 近似重复**：段级 3-gram Jaccard ≥0.8 或最长公共子串 ≥40 字即判重，保留先出现
  者；与近 3 章终稿比对；修订输出命中则拒绝并保留原文；
- **P0-6 空段与超时**：分段首段空输出先缩短 prompt、降温重试一次，仍空则回退单次整章
  生成；`style_detect` 限制 `max_tokens` 并设 60s 超时，超时降级为规则检测；
- **P0-7 账本落账**：participants 的「未知」解析为 cast 或丢弃；提交后把 delta 的
  advance/payoff 写进 `threads.json` 的 status 与 history，把 state_changes 应用到
  `characters.json` 并留 `state_history`；投影层对已应用增量做幂等保护。

## v0.7.1 修复（P0 优先，按优先级）

- **P0-1 文风不再阻断成稿**：`style/detect` 类问题最高 `major`，永不阻塞 commit；
  两轮修订后仍有问题会带 `needs_review` 提交，并在章节结果与自检报告里列出
  `review_codes`；自检单章失败不再终止整轮（`continue_on_failure`）。规则同步校准：
  中文分句按「。！？!?…」与换行切分，短句占比、比喻密度降为提示级，情绪直说与
  比喻按千字频率计分；
- **P0-2 删除 blueprint 的 demo 兜底**：章表数量不足或 JSON 非法时重试一次，仍失败
  明确报错「章表只生成 N 章，需要 M 章」，绝不用内置样例填充；内置示例人物/地点
  只在显式 `--demo` 创建的临时项目里出现（`python -m ainovel.cli init --demo`）；
  检索索引与检索结果都会过滤 demo 实体（沈砚 / 青石巷等），不再往正文注入；
- **P0-3 分段写作真正实现**：主笔绑定开启 `segment_mode`（或项目设置开启）时，
  每章先取 3–5 个节拍，逐拍写 600–900 字，不足目标继续补拍，超过上限停止并标记；
  每拍单独计数 tokens / 耗时 / 重试次数，写入 `drafts/NNNN.segments.json` 与章节结果
  （`segments` / `segment_words`）；
- **P0-4 修订层去重与引号保护**：修订结果按段去重（与原文、与本次已插入段比较），
  引号不成对整段作废保留原文，`span` 偏移对不上就放弃本次修订并记录，同一段最多改一次；
  终稿前再跑一次段落级去重；
- **P0-5 抽取失败必须有兜底**：schema 失败先本地修复一次（补结构性必填字段、丢弃非法
  条目），仍失败则由章表确定性生成 delta（participants 取 cast，伏笔按
  plant / advance / payoff 落账），标 `source=fallback`、`patch_incomplete=true`，
  不再静默写空 delta；
- **P1 篇幅与耗时**：单章默认目标 1200 字，章节结果记录 tokens / 调用次数 / 耗时；
  模型名解析出参数量 <7B 时自检报告提示「长篇质量可能不足」但不阻断；
  `python -m ainovel.selftest` 现在同时生成 zip，`metrics.json` 与 CLI JSON 都带
  `zip_path`；报告增加「阻塞 / 降级 / 重试」分节，便于对比两轮自检。

## v0.7.0 新增（设置页 / 状态反馈 / 自检）

- **设置页重做**：Provider 带说明（Mock 仅演示 / Ollama / LM Studio / vLLM / 云端 /
  自定义）；选中 Mock 时页面顶部常驻「当前为演示模式，不会调用真实模型」，
  测试连接按钮变成禁用的「Mock 模式无需连接」，不再假成功；
- **字段校验**：本地校验 base_url 与 model（必须以 http(s):// 开头），云端还要求
  api_key 或 api_key_env；不合法时输入框标红、按钮禁用并写明缺什么；
- **获取模型列表**：OpenAI 兼容读 `{base}/models`，Ollama 读 `{base}/api/tags`，
  成功后填进模型下拉框，失败显示原因；
- **真实测试连接**：发一次 `max_tokens=8`、「只回复 ok」的最小对话；结果用常驻横幅
  显示（成功绿：模型 / 耗时 / 返回内容；失败红：错误类型 / HTTP 码 / 排查建议），
  带时间戳保留在本页，不再一闪而过；
- **测试嵌入**：发一条文本，显示维度、耗时或失败原因；
- **保存确认**：保存后明确提示「已保存」，并显示当前实际生效的 provider / model；
- **全局状态横幅**：生成开始 / 成功 / 失败 / 降级都有常驻状态，失败信息不被后续消息
  覆盖，可展开看历史；章表每行状态用颜色标签（待生成 / 生成中 / 成功 / 失败 / 需复核），
  失败行悬停显示原因，批量结束汇总成功几章、失败几章与原因；写作台生成 / 修订 / 保存
  都有明确提示，按钮状态与操作一致；
- **一键自检**：`python -m ainovel.selftest --project … --base-url … --model …`
  用真实 provider 跑「种子 → 设定 → 章表 → 3 章定稿」，输出正文、账本、指标 JSON
  与中文 HTML 报告；设置页「运行自检（3 章）」用当前保存的配置在
  `~/Documents/AINovelSelftest/<时间戳>/` 跑完并打包 zip；失败会定位到
  连接 / 模型输出格式 / 流水线三类；
- **测试**：新增 v0.7.0 回归（Mock 不假成功、字段校验、模型列表解析、测试连接成功/失败、
  自检报告生成），全部用本地 mock HTTP 服务，不访问外网。

v0.7.1 回归用例（全部离线）：

- 3B 风格短输出 + 重复段落 + 坏引号夹具跑完 3 章：全部 committed、无重复段、引号成对；
- 章表只给 1 章时明确报错，且产物中不出现「沈砚」「青石巷」；
- 非法抽取 JSON 触发 fallback，delta 有 participants 与伏笔记录；
- 文风问题不阻塞提交、两轮后带 needs_review 并在结果列明；
- 分段写作按节拍产出 3 段以上并记录每段字数；检索过滤 demo 实体；
- 自检生成 zip 且 `metrics.json` 含 `zip_path`，<7B 模型给出提示。

## v0.6 功能（v0.7 仍在用）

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

## v0.6.3 修复（终验）

- **检索重建失败只降级**：`rebuild()` 捕获嵌入异常（写死 `dim` 与真实向量不一致、
  服务在构建后掉线等），写入 `reason` 并返回 `ok:False`，检索回退关键词；
  章节继续写作，`degraded` 带 `retrieval_index_degraded：…`，不再中断整章；
- **可选依赖体积口径**：chromadb 下载约 200 MB，安装后额外约 500 MB，
  实测虚拟环境约 1.2 GB（核心仍约 706 MB）。

---

## v0.6.2 修复（复验清单）

- **嵌入不再依赖 langchain_openai**：`embedding_adapters.py` 改用 `requests` 直连
  OpenAI 兼容 `/embeddings`、Azure OpenAI 与 Ollama 原生 `/api/embeddings`
  （新版服务自动回退 `/api/embed`）；`requests` 进入核心依赖，Ollama / LM Studio /
  云端嵌入在核心安装下即可用，失败会报原因而不是静默返回空向量；
- **账本损坏阻断提交**：`run` 开始与 `commit` 前都校验设定库；`characters.json`
  等损坏时返回 `status=degraded`、`committed=False`、`patch_incomplete=True`，
  不写终稿、不写空 delta；`api.run` 遇 degraded 停止批量；恢复备份后可继续；
- **旧界面明确为历史代码**：新增 `requirements-legacy.txt`，README 标注
  CustomTkinter 界面不随核心安装；`python main.py` 缺依赖时打印改用
  `python -m desktop` 的提示；
- **体积按实测修正**：核心安装（PySide6 + requests）实测约 706 MB。

---

## v0.6.1 修复（验收清单，不新增功能）

- **真实流式单终态**：`RealStreamWorker` 成功/停止只发 `finished_text`，异常只发
  `failed(错误, 已写内容)`，二者互斥；失败不会再被「生成完成，保留 0 字」覆盖，
  已写内容仍保存到 `drafts/NNNN.partial.md`；
- **设定库损坏保护**：加载时逐文件校验，解析失败直接报 `BibleDegradedError`，
  不再把空结构当正常数据；保存前比对磁盘条目数，现有文件非空而内存为空/加载失败
  时拒绝覆盖，并先备份到 `story_bible/backup/<时间戳>/`；每次成功保存还会更新
  `story_bible/backup/last-good/`，损坏后可用 `restore_last_good()` 或手动复制恢复；
- **依赖拆分**：`requirements.txt` 只留核心（PySide6 + requests，实测安装后约 706 MB）；
  `requirements-optional.txt` 放 chromadb（下载约 200 MB，安装后额外约 500 MB，
  实测虚拟环境约 1.2 GB，按需）；
  `requirements-dev.txt` 供测试；不再安装项目从未 import 的 torch / CUDA（约 5.8 GB）；
- **检索降级进界面**：检索降级原因写入 `ChapterResult.degraded`，章表状态栏直接显示，
  不必再去翻 `drafts/NNNN.context.json`；
- **fsync 可配置**：默认批量/延迟落盘；`AINOVEL_FSYNC=1` 时逐次 `fsync`，
  耗时记录在 `ainovel.util.write_stats()`；
- **导入无副作用**：`import novel_generator` / `import main` 不再在 CWD 创建
  `app.log` 或 `config.json`，日志与配置只在 `main()` 启动时初始化。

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

## 4. 测试（v0.6 新增，v0.6.1 补充回归）

先装测试依赖（会一并装核心与可选运行时）：

```bash
python -m pip install -r requirements-dev.txt
```

再跑全量测试：

```bash
python -m pytest tests -q
```

没有显示器 / Linux 服务器上跑 Qt 测试时：

```bash
QT_QPA_PLATFORM=offscreen python -m pytest tests -q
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

v0.6.1 回归用例：

- 真实流式「服务未启动」只发一次 `failed`，不会紧接着发 `finished_text`；
- 设定库 JSON 损坏 → 加载报错 → 保存被拒 → 备份生成 → 从备份恢复后可正常读取；
- `import novel_generator` / `import main` 不在 CWD 生成 `app.log` / `config.json`；
- `AINOVEL_FSYNC` 开关与写盘耗时统计。

v0.6.2 回归用例：

- 本地 mock HTTP 服务验证 OpenAI / LM Studio / Ollama 三种嵌入调用（含 Azure 头与乱序 index）；
- `characters.json` 损坏 → `status=degraded`、`committed=False`、`patch_incomplete=True`，
  不写终稿/delta；恢复 `last-good` 后可继续提交；
- `python main.py` 缺依赖时退出码 2 并打印 `python -m desktop` 与 `requirements-legacy.txt`；
- 核心依赖包含 requests、文档体积为实测 706 MB、版本号 0.6.2。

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
旧 CustomTkinter 界面（`main.py` / `ui/`）保留为历史代码，不随核心依赖安装，
也不再保证兼容；如需尝试：

```bash
python -m pip install -r requirements-legacy.txt
python main.py
```

日常使用请走 `ainovel/` + `desktop/`。
