# 记忆与对话上下文

本页说明两件相关的事：Apsor Archive 如何记住事情（用户本人的记忆、代理自己的记忆，以及馆员们共享的故事），以及与代理的长对话如何保持在 AI 模型一次能读取的范围之内。账号所有者都能看到这些内容，这里没有任何秘密。

延伸阅读：[架构](./architecture.md)、[功能](./features.md)、[安全](./security.md)。

## 1. 用白话说明

**三种记忆。** 想象三本笔记本。

- **你的笔记本**记录你想留下的内容：“奶奶的食谱来自台南”、“我们在 2019 年 3 月搬家”。放什么由你决定。只有在你明确要求并确认措辞后，代理才会往这本里写。
- **代理自己的笔记本**记录助理或馆员在工作中想记住的事：“这个人偏好简短的回答”、“2019 年的照片在 /Trips”。代理可以随意写入，不必询问。它仅属于你的账号，由该账号的每位馆员与普通助理共用，也绝不会混进你的档案馆搜索。
- **馆员的故事**是一座共享的只读背景设定资料库，供馆员角色使用。只有 root 账号能编辑，每个账号读取的是自己故事语言（英文、繁体中文或简体中文）的那一份。其他人都无法修改。

三者存放在同一张数据库表（`memory`）中，以一个字段 `subject` 区分。因为本质相同，代理的记忆与你的记忆运作方式完全一样：标题、用新笔记取代旧笔记、让不再正确的笔记退役，以及搜索。

**为什么对话需要压缩（compaction）。** AI 模型一次只能读取有限的文本量（称为“上下文窗口”）。一段很长的对话，加上代理读过的工具结果与文档，最终会装不下。Apsor Archive 不会悄悄截掉最旧的部分，而是请代理替自己写一份简短的交接笔记，就像换班时的交班记录，然后从这份笔记接着进行。完整的对话绝不会被删除：之前的消息仍然保存且可搜索，代理也可以按编号重新打开任何一条。

示例：经过两小时的研究，对话累积了 60,000 个“token”（token 大约等于三到四个英文本符，或约一个汉字）。代理写下笔记：目标、决定、附带来源的结果、死路、下一步。接下来的请求看到的是这份笔记、你之前的请求清单，以及你最新请求的逐字内容，而不是整整两小时的全部内容。

## 2. 记忆数据表

### 2.1 主体（subject）

`memory.subject` 是四个值之一（`backend/app/module/knowledge/model/memory_model.py`）。

| `subject` | 属于谁 | `user_id` | `locale` | 写入者 |
|---|---|---|---|---|
| `user` | 用户本人的档案馆 | 所有者 | `NULL` | 用户本人（记忆页面），或代理在用户明确要求并经批准后 |
| `agent` | 该账号自己的代理记忆 | 所有者 | `NULL` | 代理，通过 `save_memory` 并指定 `subject="agent"`，无需批准 |
| `story` | 馆员们共享的故事 | `NULL`（全局） | `en`、`zh-TW` 或 `zh-CN` | 仅 root，通过中央故事编辑器 |
| `life_story` | 馆员为此账号写下的人生故事 | 所有者 | `en`、`zh-TW` 或 `zh-CN` | 人生故事 worker；root 可在伙伴管理范围内编辑 |

数据库约束保证这些规则：`subject_valid`、`story_global`（故事行没有所有者，其他行都有）与 `story_locale`（故事行与人生故事行有语言区域，其他行没有）。一个部分唯一索引限制每个标题与语言区域只能有一条有效的故事记忆。

行级安全（RLS，数据库针对每一行的权限过滤机制）照常适用。普通行仅限所有者访问。故事行是本项目记录的第二种共享读取：`memory_story_read` 让每个已登录账号只能 `SELECT` 无所有者的故事行，而 `memory_story_root_write` 只允许 root 写入。账号读取的是自己 `app_user.story_locale` 的故事行。人生故事是所有者的行；第三个记录的例外——**伙伴管理范围，仅限 `subject='life_story'`，只能读取与更新，并留下记录**——让 root 能读取与编辑它们的文本（`memory_life_story_admin_read`、`memory_life_story_admin_update`），永远碰不到它们的窗口，也永远碰不到其他主体。完整的账号边界请见[安全](./security.md)。

### 2.2 谁能写什么

`save_memory` 工具（`backend/app/module/agent/domain/tool_catalog.py`，`tool_args.py` 中的 `SaveMemoryArgs`）接受 `content`（最多 8,000 字符）、`supersedes`（最多 50 个 id）、`reason`（最多 500 字符）、`occurred_at`，以及 `subject`（默认 `"user"`，或 `"agent"`）。

- **`subject="user"`** 需要用户的明确要求与确认过的措辞。该工具需要确认：当 `save_memory_requires_approval` 开启时，运行会暂停（`waiting`）并创建一条 `agent_approval`；在用户批准或拒绝之前不会写入任何内容。模型自行提供的 `user_confirmed` 标志永远不能授权写入。
- **`subject="agent"`** 无需批准。`AgentToolRegistry.requires_confirmation` 将它排除在外（`_writes_agent_memory`）。默认的 Instructions 告诉代理，只要学到或决定了什么就立刻存成自己的记忆，并通过取代或退役来保持记忆最新。
- **故事记忆**除了 root 之外，对所有人只读。用户或代理任何写入或退役故事记忆的尝试都会失败，错误为 `story_memory_read_only`（`StoryMemoryReadOnlyError`）。root 通过 `StoryMemoryService` 编辑。
- **人生故事**对本人与代理只读：写入或退役都会失败，错误为 `life_story_read_only`（`LifeStoryReadOnlyError`），记忆页面也从不列出它们。worker 在所有者的会话中写入它们；root 在伙伴管理页面编辑或删除人生故事后，worker 会重新切分它的窗口（`sync` 任务）。

### 2.3 标题

每条记忆都有 1 到 120 字符的标题（`title_length`）。保存时，服务会在单次插入之前，请账号的辅助文本模型生成简洁的标题（2 到 10 个词，最多 80 字符），因此记忆不会在没有标题的情况下被保存。若未配置模型或调用失败，则以内容的前 80 个字符作为确定性的备用标题。编辑记忆时会重新生成标题，避免标题过时（`MemoryService._generate_title`，`backend/app/module/knowledge/service/memory_service.py`）。

### 2.4 取代与退役：取代链

记忆构成按 `memory_time`（所记事件发生的时间，默认为现在）排序的线性时间线。事实改变时不会删除任何东西。

- **取代（Supersede）。** 以 `supersedes=[3, 5]` 保存记忆，会创建新行，其 `supersedes_ids = [3, 5]`。记忆 3 与 5 变成 `deprecated`，其 `superseded_by_id` 指向新行，它们的搜索 chunk被标记为非当前（`is_current = false`）。旧行的文本仍可阅读。
- **不取代的退役。** 调用 `save_memory` 时不给 `content`，只给 `supersedes`（可选择附上 `reason`），会直接让这些行失效：写入 `deprecated_at` 与 `deprecated_reason`，不新增任何行。整批会先全部验证，因此只要有一个 id 过期，所有行都保持有效。
- **来源规则。** 已失效的行必须有后继者或 `deprecated_at`（`deprecated_has_provenance`）。
- **读取历史。** 带 `trace_history` 的 `read_memory` 会双向遍历取代链（最多 20 条记忆），`memory_walk` 另外加上时间上单侧最多 10 条的相邻记忆（负数较早、正数较新）。每条记忆每次最多读 4,000 字符，请求的那条从 `offset` 开始。已失效的记忆不会出现在普通搜索结果中，但永远可以按 id 打开。
- **原地编辑**（记忆页面）会替换内容、将每个旧窗口标记为非当前并写入新文本的窗口，全在一个事务中完成。已失效的记忆仍保持失效，也不在搜索中。
- `source` 的其他值记录记忆的来源：`manual`、`ai` 或 `import`。

```text
之前：  memory 3 (active)      memory 5 (active)
之后：  memory 3 (deprecated)  memory 5 (deprecated)   memory 9 (active)
        superseded_by_id = 9   superseded_by_id = 9    supersedes_ids = [3, 5]
```

### 2.5 各主体如何建立索引并在搜索中分开

每条记忆都切成档案馆的 256 字符窗口（32 字符重叠，与文件和对话历史使用相同的 `text_windows` 规则），并由与文件相同的 `IndexerService` 生成嵌入（只写入 `chunk` 数据行，没有存储的关键词索引）。不超过 256 字符的记忆就是一个窗口。`chunk.source_kind` 记录窗口属于哪个池：

| 记忆 subject | `chunk.source_kind` | chunk 所有者 |
|---|---|---|
| `user` | `memory` | 所有者 |
| `agent` | `agent_memory` | 所有者 |
| `story` | `story_memory` | 无（无所有者的窗口，每条故事记忆一组） |
| `life_story` | `life_story` | 所有者（仅已发布的故事） |

共用此表的其他种类为 `file`、`summary` 与 `history`（`backend/app/module/knowledge/model/chunk_model.py`）。分离在 SQL 中完成，且在任何 limit 之前：

- 每一个档案馆读取（搜索、时间线、摘要、统计、相关记忆）都过滤 `subject = 'user'`，且只列出档案馆的来源种类，因此代理与故事记忆绝不会出现在用户的档案馆搜索中。
- 代理的 `scope="self"` 读取经由 `AgentMemoryPoolService`，它返回该账号的 `agent` 行，加上其故事语言的 `story` 行。当馆员发言时，还包含她为此账号写下的已发布人生故事（`life_story` 记忆，`kind="life_story"`）与她自己过去的回复。排序方式与归档搜索相同：精确内积前 256 个候选窗口、对其在内存中计算 BM25、倒数排名融合，保留前 `limit` 个窗口，没有相似度阈值（没有独立的词法 SQL 通道）。
- 搜索命中（无论在档案馆中还是在 `scope="self"` 中）是一个窗口：同一条记忆的多个窗口可能同时出现，每个都标明其记忆与窗口编号。代理用 `read_memory` 读取整条记忆。馆员的不自主回想会呈现整条记忆，每条按其最佳窗口排名。
- 嵌入回填与供应商重建索引，把无所有者的故事 chunk视为多一位“所有者”，在 root 系统会话中处理。

### 2.6 摘要、时间线与相关记忆

- **摘要**（`memory_summary`）是针对一段用户记忆生成的派生视图，并像其他文本一样以 `summary` 窗口建立索引（搜索命中是一个窗口；代理用 `read_summary` 读取整份摘要）。当未摘要的记忆累积到足够数量（默认阈值 10，即 `auto_summary_threshold` 设置）或按要求时，会创建摘要。它记录时间段、`memory_count`、`source_memory_ids`、`themes` 与 `generator`：`extractive`（确定性的，均匀取样的摘录）或 AI 模型，以 extractive 作为备用。文本上限为 4,000 字符。只有 `subject="user"` 的保存会触发自动摘要。代理看到摘要时，会以 `view="compressed"` 与 `<compressed_view>` 元素呈现，说明覆盖范围与压缩了多少条记忆；默认的 Instructions 告诉模型不要把它当成原文引用，需要确切措辞时改用 `read_memory` 或 `read_timeline`。
- **时间线**（`TimelineService`）合并记忆、摘要与当前的文件更新。**稀疏**读取（代理的 `read_timeline` 工具在超过一天时，以及默认 API）每种类型最多取样五个锚点，并报告略过了多少项目。代理的 `read_timeline` 在 `day_range=1` 时则完整读取那一天，每页 60 个事件。**完整**读取（`complete=true`，供人类使用的时间线页面使用）返回整个窗口，不做取样。
- **相关记忆**（`RelatedMemoryService`）复用摄取时已保存的数据，为某条记忆或文件推荐相关记忆：对已保存的嵌入做向量相似度（“相似”通道：256 个向量候选中的前 40 名，不设相似度过滤），以及用来源最常见的 12 个词项，对 256 个向量记忆候选在内存中计算 BM25（“关键词”通道），以倒数排名融合（reciprocal rank fusion）合并，若两者出现在同一份摘要中还会加分。不会调用任何 AI 供应商，也不消耗嵌入额度。来源本身与其取代链会被排除。

## 3. 代理对话记录

### 3.1 数据表

对话是保存下来的，而不是只存在内存中（`backend/app/module/agent/model/agent_model.py`）。

- `agent_conversation` 是一个账号的一段聊天。
- `agent_entry` 是**不可变、仅追加的条目日志**。每行有 `kind`（`pi.system`、`pi.user`、`pi.assistant`、`pi.tool-result`、`pi.page-context`、`pi.compaction`、`pi.compaction-request`、`pi.full-summary`、`pi.reset`、`ui.notice`）、恰好是发给供应商内容的 `model` 负载，以及供界面与遥测使用、绝不发给供应商的 `data` 负载。条目永远不会被更新或删除；更正是通过新的边界条目或更换 `head_entry_id` 来完成。同一事务中一起写入的条目共用一个 `agent_commit_seq`。
- `agent_run` 是单轮对话的运行状态（`running`、`waiting`、`completed`、`failed`、`cancelled`）。每段对话同一时间最多只能有一个 `running` 或 `waiting` 的运行，而请求 id 让重试具有幂等性。运行不会在整个生命周期中持有数据库会话。

### 3.2 冻结的系统条目

创建对话时，会收到恰好一条 `pi.system` 条目（`backend/app/module/agent/domain/system_entry_domain.py`，`build_system_data`）。它按顺序冻结：

1. `system_prompt_section` 中按顺序排列的行（默认为 Identity、Instructions、Examples 与 Context protocol；所有者可以编辑、重新排序或删除）。从 `archive-agent-v36` 起，默认的 Instructions 一开头就要求代理在每个新任务先搜索工具（在 `run_code` 中调用 `search_tools`），且每个上下文标记只说明一次。
2. 每次请求的 `<agent_status>` 块说明，由代码生成，因此一定与程序实际发送的内容一致。
3. 可选的**用户资料**部分，由账号显示名称与其 `user_profile_card` 卡片（标题与内容成对）组成。
4. 馆员对话中，**伙伴人设（companion persona）**作为最后一个部分（人设，然后是优先于它的规则）。
5. 工具快照，以及 `prompt_version` 与 `tools_version` 字符串。

**为什么要冻结。** 模型供应商会缓存每个请求的开头（KV 缓存，即已处理过文本的注意力状态）。如果请求的开头与上一次逐字节相同，供应商就能跳过重新处理，既更快也更便宜。因此编辑提示部分只影响新的对话；已有对话保留其开始时的确切文本。

### 3.3 仅追加的上下文规则

发给模型的上下文只能在末尾增长。

- 之前的上下文**绝不重新渲染**。写入时生成的文本（工具结果、`<current_time>`、`<page_context>`、馆员交接）保存在条目中，只有新条目才可能不同。
- 新的指引是**追加**的。切换馆员，或默认指引版本比对话的新时，会把一次性的 `companion_handoff` 块追加在下一条用户消息之后，而不是编辑冻结的系统条目。
- 末尾的 `<agent_status>` 系统消息携带会变化的数字（已用上下文、剩余量、距离自动压缩的 token 数）。它最后才加入，且绝不进入缓存前缀。
- 工具定义永远是最新的（`TOOLS_VERSION` `archive-tools-v38`），并通过工具搜索获取：请求只带着 `run_code`，其程序会调用 `search_tools`、`get_tools` 与 `call_tool`，因此缓存的前缀不会随工具目录增长。程序自己的工具调用会保存为提供者永远不会收到的嵌套步骤。保存的快照与每一条已保存的工具调用逐字重放；旧对话的前缀只会改变一次，之后保持稳定。

这个取舍是刻意接受的：某些文本（例如人设措辞）会在追加的块中重复出现。

## 4. 压缩（Compaction）

### 4.1 上限

只有**一个**上下文上限，即**压缩阈值**（`agent_config.compaction_threshold_tokens`，默认 75,000 个 token，范围 1,000 到 1,000,000）。账号可以用 `app_user.chat_compaction_threshold_tokens` 覆盖。root 也可以编辑**触发百分比**（`compaction_trigger_percent`，50 到 95，默认 80）：当测得的上下文超过阈值的这个比例（默认为 60,000 token）时，会请代理写交接笔记，让笔记有足够的空间写出来。模型本身的窗口来自模型目录，只在状态块中报告；阈值不会被悄悄调低。

上下文以供应商自己报告的数字来测量（`backend/app/module/agent/service/context_token_meter.py`）：

- **基准。** 当前上下文段中最新一次完成的模型调用，由供应商报告的输入 token 数：该回复 `data.usage` 中的 `prompt_tokens`；对 Anthropic 而言，它已经把缓存读取与缓存创建的 token 加到未缓存的输入上。只有下一次由同一个端点、同一个模型回答时才使用它：每条回复都记录由哪个端点与模型回答，因此切换到备用端点、模型升级或重新分配之后，会改为计算整个请求。
- **增量。** 只有该次调用之后追加的内容（它自己的回复、工具结果、新消息）会另外计算，并使用供应商的官方计数器。Anthropic 端点通过官方 SDK 使用 Messages API 的 token 计数端点（`messages.count_tokens`，免费的调用，上限 5 秒，使用同一把密钥、不跟随重定向、不发送 SDK 遥测标头）。提供 `deepseek-*` 模型的 `deepseek` 端点则使用 DeepSeek 随开放权重发布的 `tokenizer.json`，由 Hugging Face 官方的 `tokenizers` 库在事件循环之外读取（每 1,000 字符约 0.5 毫秒）。镜像构建时会从固定的版本下载这个文件并检查其 SHA-256；它绝不提交进仓库，也绝不在运行时下载。该次调用之后加入的每张图片（随消息发送的图片，或代理人打开的图片）都按像素大小计算。
- **没有官方计数器。** OpenAI 兼容网关或未知模型只对增量沿用确定性的离线估算：非 CJK 文本使用模型的每 token 字符数比例，CJK 文本每 token 按 1.6 个字符计，图片按像素大小计算，绝不使用其 base64 长度。这类网关可能只报告未缓存的输入，因此这个总数绝不低于整个请求的估算。官方供应商报告的数字则照原样采信。
- **尚无基准**（第一次调用、压缩改写上下文后的第一次调用，或上一次由其他端点或模型回答）：整个请求以官方计数器计算，没有计数器时则以估算计算。

若计数器失败（网络、超时、主要端点无法使用，或在镜像之外缺少 tokenizer 文件），该次运行的其余部分都改用估算，只记录一条仅写出错误类型的警告，轮次照常继续。计数绝不改变发送的内容，因此只追加的上下文及其缓存都不受影响。再次压缩前所需的增长（见 4.5）也以同样方式计算，作为边界之后加入内容的一个片段。单个工具结果的上限为阈值的四分之一（至少 4,000 字符）。

### 4.2 代理自己写交接笔记（自我压缩）

压缩由主代理在自己的模型上亲自完成，绝不使用另一个摘要模型（`backend/app/module/agent/domain/self_compaction_domain.py`，`AgentService._self_compaction`）。在供应商步骤之前，当测得的上下文超过触发点时，运行会：

1. 追加一条 `pi.compaction-request` 条目，这是系统撰写、用户角色的消息，读起来就像对话中一个普通的回合。它与代理看到的其他系统撰写消息形状相同（一个 `<compaction_request>` 元素包着一段平实的第二人称正文），开头先说明为什么现在要写笔记：“Before we go on: this conversation has nearly filled your context, so please pause here and write yourself a handoff note.”手动压缩会说是用户要求的，恢复则会说上一步放不下。它会说明这条消息来自系统、不是来自用户；如果用户的消息正在等待，会请代理先不要回答。
2. 让代理最多使用四个步骤的工具（`SELF_COMPACTION_MAX_TOOL_STEPS`），例如用 `save_memory` 与 `subject="agent"` 保存持久的事实、用 `history_message` 找出确切的条目编号，或用 `text_edit` 处理已存在于用户文件中的工作。超过上限后不再提供工具。
3. 将代理最后的纯文本回复（一条普通的助手回复）当作笔记。

这段措辞是一个请求修订版（`self-compaction-v2`，记录在请求的 `data.prompt_version` 与边界的 `data.summary_prompt_version`）。它只改变说法，从不改变指示，而且只有在它之后写入的请求才会使用：按照只追加规则，已保存的请求会完全按保存时的样子重放。

笔记有六个固定的英文标题：Goal and completion criteria、Decisions and constraints、Progress and results（每个结果结尾附上确切的引用标签，例如 `[file:12#3]`、`[memory:7]`、`[history:88]`）、Dead ends、Open questions 与 Next steps。代理以显示大小为目标（默认 15,000 字符，最多为触发点的四分之一）；较长的笔记会完整保存在相连的 `pi.full-summary` 部分中，而显示版本保留四个受保护的部分，以及放得下的前几项结果。

如果第一次尝试没有产生可用的笔记，会重复请求一次。若仍失败，或该轮超时（300 秒）、额度用尽、或供应商拒绝该上下文，则会在不调用任何模型的情况下保存**确定性备用摘要**：之前的摘要加上最近几轮对话，标记为 `compaction_status = "fallback"` 并附上原因。按下停止不会写入边界，也不会改变任何东西。

### 4.3 `<compaction>` 消息

笔记之后的一切都由代码组装，从保存的对话记录复制而来：

```text
<compaction>
  <user_requests count="N">
    <request n="1" entry_id="..">first earlier request</request>
    <request n="2" entry_id="..">...</request>
  </user_requests>
  <summary>the agent's handoff note</summary>
  <last_user_input label="Latest user request (verbatim)" entry_id="..">
    the person's latest message, word for word
  </last_user_input>
</compaction>
```

共用的字符预算（`compaction_budget_chars`，默认 25,000，其中 `compaction_last_user_percent` 默认 40% 留给最新请求）决定请求日志与逐字副本的大小。被截断的请求带有 `truncated="true"` 与其 `entry_id`，Instructions 告诉模型在意思不清楚时用 `history_message` 打开原文。压缩会开启新的上下文分段；之前的行不会被改写。

### 4.4 上下文适配（Context-fit）

供应商拒绝（“上下文太长”）之后的压缩，不能在同一个过大的上下文上发送。`context_fit_domain.py` 只对外发的请求创建缩短的副本：最长的文本（工具结果优先）被裁剪到共同长度，保留头尾并在中间加注说明，直到请求符合预算（最多为供应商所拒绝内容的四分之三）。保存的对话记录绝不改变。在普通对话中没有逐步裁剪的机制；之前的上下文绝不会为了让请求装得下而被裁切。

### 4.5 继续、手动压缩与清除

- **继续。** 压缩在供应商步骤之前、用户消息保存之后进行，因此同一次运行会在压缩后的上下文上继续。等待中的消息不会被折叠；它的副本接在边界之后，然后是最新的页面上下文。下一次压缩需要先累积约触发点四分之一的新上下文。
- **恢复。** 供应商的上下文窗口拒绝，或输出上限却没有答案，由同一次压缩轮恢复，然后附上重试通知将该步骤重试一次。失败会留下永久的 `ui.notice` 记录。
- **手动压缩。** `POST /api/v1/agent/conversations/{id}/compact` 执行相同的压缩轮（以流式返回，或在 80 秒内以 JSON 返回）。
- **清除。** `.../clear` 追加一个 `pi.reset` 边界。两种边界都保留完整的对话记录。
- **分叉（Fork）** 将截至选定位置的条目复制到新的对话。

### 4.6 看着压缩进行

压缩可能要花一些时间：模型要读一份快满的上下文，可能会思考、可能会使用工具，
然后写出最多 15,000 个字符的笔记。对话会通过与用户消息相同的流实时显示整个压缩轮，
所以界面永远不会看起来像是卡住了。

流在 `compaction_start` 与 `compaction_end` 之间承载这个压缩轮。其中每个步骤都像普通
回复一样流式传输（`message_start`、`reasoning_delta`、`message_delta`、`tool_start`、
`tool_end`、`message_end`），另外还有一个仅用于传输的事件说明压缩轮进行到哪里。这些都不会被保存。

| 事件 | 字段 |
| --- | --- |
| `compaction_start` | `compaction_run_id`、`reason`、`auto`，以及压缩轮的上限：`max_attempts`（2）、`max_tool_steps`（4）、`timeout_s`（300）、`estimated_tokens`、`trigger_tokens` |
| `compaction_progress` | `compaction_run_id`、`phase`、`attempt`、`max_attempts`、`step`（在该次尝试中从 1 起算，保存时为 `null`）、`max_tool_steps`、`tools_offered`、`remaining_s`、`retry_reason`（上一次尝试为何无法使用，出现在第二次尝试的第一步）、`fallback`、`fallback_reason` |
| `compaction_end` | `compaction_run_id`、`entry_id`、`status`（`agent_summary`、`fallback`、`stopped` 或 `ended`）、`fallback_reason` |

`compaction_progress` 会在每个步骤的 `message_start` 之前发送，并在写入边界之前再发送一次。
它的 `phase` 是 `working`（仍可使用工具，或直接写笔记的步骤）、`writing_note`（不提供工具、
必须写出笔记的步骤），或 `saving`（正在写入边界：笔记，或在 `fallback` 为 true 时由代码构建的
后备内容）。只由代码构建的边界（没有可用的模型，或没有新内容）只会发送 `compaction_start`
与 `compaction_end`，且压缩轮 id 为 null。较旧的客户端会忽略这个事件。

在对话中，这个压缩轮是回复里的一张卡片，采用与已保存压缩相同的安静边界样式：

- **进行中**时卡片是展开的。标题为“正在总结这段对话…”并附上小小的脉动点，状态栏说明代理
  正在做什么（阅读对话、思考、存记忆、回顾对话、写交接笔记、保存笔记）、提供工具时相对于
  上限的步骤（“第 2 步，共 4 步”）、重新要求笔记时的尝试次数（“第 2 次尝试，共 2 次”）、
  笔记已写了多少字符，以及经过的时间。下方依次是以常规工具步骤卡片呈现的步骤、以常规思考
  面板呈现的当前思考，以及正在流式写出的笔记本身；笔记放在可滚动的框中，会带着实时光标跟随到
  结尾，除非读者在框中向上滚动。
- **完成**时卡片会收起成普通的压缩卡片（“已总结这段对话”，附上步骤数与耗时），回复接着在
  下方继续。读者自己展开或收起过卡片时，会保留该选择，流结束、由已保存的卡片接手后也一样。
- **后备**会显示“这段对话没能总结完成”与“已改用后备方案”徽章，说明沿用先前的摘要与最近的
  回合，以及原因（例如“原因：时间不够了”）。**停止**会显示“已停止总结”并说明没有任何
  变更。在写入边界前就结束的压缩轮也会以同样方式说明。

读者要求减少动态效果时，脉动点与光标会停止闪动；笔记框会直接跳到结尾，而不是平滑滚动。

## 5. 之前上下文的历史与检索

边界会让之前的条目不在活动的上下文内，因此 Apsor Archive 让它们重新可被搜索。

- **索引器**（`backend/app/module/agent/service/history_indexer.py`）在 worker 中运行。每 30 秒取一批最多 100 条新条目，以只返回 id 的特权会话找出所有者，再在各所有者自己的上下文中读取其条目。
- 它通过同一个 `IndexerService`，将原始文本切成 **256 字符的窗口**（32 字符重叠，步幅 224），以 `source_kind = 'history'` 写入 `chunk`。id 是不可变的 `agent_entry` id；XML 外封只在检索时加上，绝不保存。
- 它为用户与助理的文本，以及模型撰写之压缩的 `<summary>` 建立索引。绝不索引工具结果、页面上下文、系统提示、随消息发送之文件的字节、复制的请求日志或备用摘要。已软删除对话的窗口会被标记为非当前。
- **搜索。** `search_knowledge` 最多返回 16 个历史窗口（向量召回共用候选池（默认 256 个）、内存中 BM25、倒数排名融合，没有相似度阈值），每个都以 `<history_message id="...">` 呈现；显式传入的 `result_number` 也会像其他种类一样限制它们。
- **读取。** 只读的 `history_message` 工具可完整打开一个条目（附几条相邻消息），或以 `grep` 在各条目中查找字面文本。界面中也可以打开 `[history:id]` 引用。

因此活动的上下文很小，但什么都不会丢失：笔记按编号指向条目，代理可以读取原始消息或之前长摘要的任何部分。

## 6. 可选的馆员日记

默认的 Instructions 包含一行可选的内容（由迁移 `e7c2a9d4f1b6` 加入；`PROMPT_VERSION` 没有提升，所以馆员对话不会多出一次指引更新）：代理可以在自己的笔记文件夹中写日记（`diary/YYYY-MM-DD.md`），当天写、保持原始且未解决的状态，并读取最新一篇来接续线索。它是以 `text_edit` 写入的普通文本文件，因此遵循普通的文件规则与馆员访问开关。

与记忆的关系：**记忆存放结论，日记存放当时还不知道的事。** 记忆是可以被取代或退役的定论。日记条目则是工作笔记，例如未解的问题或尚未成形的想法。迁移只会把这一行加到未被 root 编辑过的默认 Instructions 行；已编辑的行不受影响。新对话会冻结新的文本，已有对话则保留原本的。

## 词汇表

- **Token**：模型读取的单位，约三到四个英文本符，或约一个汉字。
- **上下文窗口（Context window）**：模型一次请求中可以读取多少 token。
- **KV 缓存**：供应商对请求开头已处理文本的缓存，只有在开头逐字节相同时才会复用。
- **RLS（行级安全）**：PostgreSQL 的过滤机制，决定数据库角色可以看到哪些行。
- **BM25**：一种关键词排名公式，评估文本与搜索词的匹配程度；在这里是在一次搜索中对向量候选于内存中计算。
- **RRF（倒数排名融合）**：合并多份排名列表的方法。
- **取代（Supersede）**：以较新的记忆取代旧记忆，同时让旧记忆仍可阅读。
- **交接笔记（Handoff note）**：代理在压缩时替自己写的摘要。
