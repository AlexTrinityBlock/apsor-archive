# 档案馆代理

代理（agent）是 Apsor Archive 中你直接对话的部分。你输入问题或请求，语言模型读取后，会到你的档案馆查找资料（如果你允许，也会上网查），再写出回答。它也能做出修改，例如编辑文本文件或移动文件夹，但只能通过一小组指定名称的工具，而且有风险的修改可以先等你批准。

本页说明一轮对话如何运行、代理能做什么、它如何指代文件、批准如何运作，以及工具与提示词的版本如何处理。记忆与上下文压缩请见 [memory-and-context.md](./memory-and-context.md)。每个工具的完整参数请见 [agent-tools.md](./agent-tools.md)；产品层面的功能列表请见 [features.md](./features.md)。

## 发送消息后会发生什么

1. 你的消息会作为新条目存入只追加的对话记录（记录中的内容永远不会被修改或删除）。
2. 后端组出模型的上下文：冻结的系统提示词、唯一的工具 `run_code`（它的简短 Python 程序通过 `search_tools`、`get_tools` 与 `call_tool` 获取其他所有工具）、之前的条目，以及附上当前时间的新消息。
3. 模型回复一个答案，或是一个以上的**工具调用**（例如“在档案馆搜索‘护照’”）。
4. 后端校验每个调用，以你的身份执行（在你账号的数据库上下文中，因此只能看到你自己的档案馆），并追加**工具结果**。
5. 模型阅读结果后，要么继续调用工具，要么写出最终答案，答案会以流的形式传到你的浏览器。

核心的安全理念是：**模型从不直接接触你的数据。** 它只看得到工具调用与工具结果，每个调用都要经过后端，由后端校验、套用你账号的规则，遇到有风险的修改时还要等人来批准。模型无法自行批准自己的修改：模型自带的 `user_confirmed` 标志会被忽略。

### 普通助手与馆员

**普通助手**是默认角色：精确而安静。**馆员**（librarian）是一个伙伴角色（见 [features.md](./features.md)）：同一个代理、同样的工具、同一个档案馆，只是系统提示词多了角色段落、一行关系状态，以及她自己的传说与记忆。对话会冻结成开始时启用的角色；之后切换发言者，会随下一条消息一并记录。馆员对你的文件没有额外权力：馆员能做什么，由[批准与馆员权限](#批准与馆员权限)所述的同一组账号开关决定。

```text
 你 ──消息──▶ 后端 ──上下文──▶ 模型
                ▲                  │ 工具调用
                │                  ▼
            工具结果 ◀── 校验 / 授权 / 以你的身份执行
                │                  │ 有风险？──▶ 等待你批准
                ▼
             回答（SSE 流）
```

## 运行循环

### 记录

| 数据表 | 作用 |
|---|---|
| `agent_conversation` | 一个聊天：标题、归档状态、冻结的角色引用。 |
| `agent_entry` | 不可变的对话记录行。`model` 正好是供应商看到的内容；`data` 是界面与遥测数据，绝不会发送给供应商。种类：`pi.system`、`pi.user`、`pi.assistant`、`pi.tool-result`、`pi.page-context`、`pi.compaction`、`pi.full-summary`、`pi.reset`、`ui.notice`。 |
| `agent_run` | 一轮对话的一次执行。 |
| `agent_approval` | 待处理的人工决定（见下）。 |
| `chat_upload_backfill` | 把已退役的聊天图片一次性移入档案馆的账本。 |
| `agent_config` | 由 root 编辑的运行时上限，只有一行。 |

修正永远是新增行（边界条目、`edits` 列表，或新的 `head_entry_id`）；一个事务会预留一个 `agent_commit_seq`，由同时写入的所有条目共用。细节：`backend/app/module/agent/AGENTS.md`。

### 运行状态

`agent_run` 的状态是 `running`、`waiting`、`completed`、`failed` 或 `cancelled`。每个对话同时只能有一个 `running` 或 `waiting` 的运行。请求 id 是幂等的，因此重发的 POST 不会创建第二轮。

```mermaid
stateDiagram-v2
    [*] --> running: begin_message
    running --> waiting: 工具需要批准
    waiting --> running: 批准或拒绝
    running --> completed: 最终答案
    running --> failed: 供应商或工具失败
    running --> cancelled: 用户停止
    failed --> running: 重试（新运行）
    cancelled --> running: 重试（新运行）
```

重试会为最新一个失败或已取消的用户条目创建新的运行；它不会重复你的消息，已完成的运行不能重试。

### 模型与工具循环

`AgentService._run_loop`（`backend/app/module/agent/service/agent_service.py`）循环执行：调用模型、保存回复、执行其中的工具调用、追加结果，直到模型不再调用工具、直接作答。**没有步数上限、没有工具调用次数上限，也没有每轮累计的 token 上限。** 一轮对话在最终答案、用户取消，或恢复机制无法修复的供应商失败时结束。

- **`run_code`。** 模型唯一的工具在 Monty 沙箱中运行 Python 程序（每次运行使用全新的 worker 子进程，没有文件系统、网络或环境）。程序所做的每个工具调用都走直接调用的路径，并存储为模型永远不会收到的嵌套步骤；模型只看到 `run_code` 调用与它的一个结果。上限与错误请见 [agent-tools.md](./agent-tools.md#run_code-与工具搜索)。
- **并行工具。** 同一条回复中彼此独立的调用会一起执行（`asyncio.gather` 加信号量）。运行时默认同时执行 6 个（`max_parallel_tools`，范围 1 到 24，位于 `agent_config`），也可以关闭并行模式。无论完成顺序如何，结果的保存与 `tool_end` 事件都按模型调用的顺序。
- **唯一的上下文上限。** 压缩阈值（账号自己的值，否则取 `agent_config` 默认的 75,000 token）是唯一的上下文上限。当对话记录超过其触发百分比时，会请代理自己写交接笔记；见 [memory-and-context.md](./memory-and-context.md)。
- **工具结果上限。** 单个工具结果最多只能占用阈值的四分之一放进上下文，且不少于 4,000 字符；同一批并行调用平均分摊这份额度（各自至少 4,000）。较长的结果会被截断，并附上明显的 `<truncated>` 标记。模型通过每次调用末尾的 `<agent_status>` 块得知这些限制（上限、被隐藏的工具，以及上下文预算数字），该块绝不会进入缓存的前缀。
- **被隐藏的工具。** 本次运行无法使用的工具（没有网络供应商、网络开关关闭或额度用完、没有 MCP 服务器）不会提供给模型，状态块会说明原因，因此模型不会假装用过它。
- **重试与恢复。** 暂时性的供应商错误（限流、过载、5xx、超时、网络）最多重试 3 次，每次间隔一秒，并遵守最多 5 秒的 `Retry-After`。上下文长度被拒绝，或触及输出上限却没有答案时，会对该步骤触发一次压缩恢复。被截断的工具调用重试一次；被截断的答案会续写一次并标记为 `continued`。余额、认证、权限、找不到模型与无效请求的错误不重试。每条供应商返回的字符串在存储或发送到浏览器之前，都会先屏蔽敏感内容。
- **升级（escalation）。** 启用 `model_escalation_enabled`（默认开启）时，一次运行最多可以**升级一次**，换到同一端点上同一模型系列在目录中的下一档，但仅限循环卡住时：连续三次工具参数无效、得到无法使用的补全，或模型拒绝回答。上下文窗口被拒绝、输出上限、5xx、超时、认证或余额失败都不会升级。目录中不认识的模型永远不升级。

### 打开对话

聊天页面用一个请求打开对话：`GET /api/v1/agent/conversations/{id}/view`（`getAgentConversationView`，可选的 `limit` 指定条目页大小，默认 50）。各字段与单一资源端点的响应完全相同：`conversation`（`GET /conversations/{id}`，含最新一页条目的详情）、`active_run`（`GET .../active-run`）、`pending_approvals` 与 `expired_approvals`（`GET .../approvals?status=pending` 与 `?status=expired`，后者是被定时任务较新的运行设为过期的批准），以及 `web_sources`（`GET .../web-sources`）。服务在同一个账号范围的读取事务中组合这些端点所用的同一批读取；其他账号的对话返回 `404 agent_conversation_not_found`。页面用响应填入各个资源的缓存，单一资源端点则保留给有针对性的刷新：一轮对话之后、一次批准之后，以及空闲时对进行中运行的轮询。浏览器刚创建的对话已知是空的，所以它的页面在发送第一条消息前不读取任何内容：对话一创建，消息请求就立即发出，而在创建对话期间，用户的消息已经显示出来。

### 流式（SSE）或 JSON

`messages` 与 `retry` 端点默认返回 `text/event-stream`；如果请求带有 `Accept: application/json`，客户端则在运行完成后一次性得到结果。事件：`run_start`、`message_start`、`message_delta`、`reasoning_delta`、`tool_call_delta`、`message_end`、`tool_start`、`tool_end`、`approval_required`、`step_retry`、`run_end`、`error`（压缩轮另有 `compaction_start`、`compaction_progress` 与 `compaction_end`；见[记忆与对话上下文](memory-and-context.md#46-看着压缩进行)）。助手的 delta 仅用于传输：助手条目在 `message_end` 才存入。`reasoning_delta` 在供应商返回思考文本时承载这些文本；它只供显示，以有上限的长度存在 `data`，绝不会发回给供应商。`tool_call_delta`（`call_index`、`name`、`arguments_delta`）在模型编写工具调用时流式传输其参数的一段原始 JSON 片段，所有供应商皆如此（OpenAI 格式的 `tool_calls` delta、Anthropic 的 `input_json_delta`、Gemini Interactions 的 `arguments_delta`）；聊天用它在 `run_code` 程序编写时即显示出来。`call_index` 与该调用之后的 `parallel_index` 相同，`name` 在调用的第一个片段上到达，同一索引的片段拼接起来就是参数。它只用于显示且永不存储；调用只以完整且经过验证的参数执行，`discarded: true` 的 `step_retry` 会丢弃它。每个供应商客户端都把文本、推理和参数片段报告给同一个流监听者（观察者模式）；片段算作已流式输出，因此出现片段后，槽位的备用端点就不再接管。响应会禁用代理服务器（proxy）的缓冲。

### 中断运行的恢复

循环从不持有请求的数据库会话；每次追加与每次工具调用都会开启短暂的会话，因此一次运行是持久的记录，而不是内存里的聊天数组。启动时，过时的 `running` 运行会被标为 `interrupted` 失败。`waiting` 的运行只有在存在有效的待处理批准时才能熬过重启；否则会以 `approval_orphaned` 失败；已结束的运行或已删除对话上的待处理批准会被设为过期。

### 每个账号的模型端点

账号只指定 AI **端点**，不指定模型。`app_user` 存六个槽位：主要、辅助、定时任务，以及各自的备用，各是一个 `chat_provider_config` 行 id。端点行保存模型、推理强度与（加密的）密钥；编辑端点会改变所有分配到它的账号。解析按精确的行 id 进行，没有隐藏的全局后备。唯一的后备是该槽位明确指定的备用端点，`FallbackTextGenerator` 会在流式输出开始前遇到超时、传输错误、非 2xx 状态或格式错误的响应时立即切换过去（上下文窗口或输出上限的错误则不切换）。空的辅助或定时任务槽位会继承主要端点（继承期间，空的备用会继承主要备用）。对话也可以用创建或 PATCH 时的 `chat_endpoint_id`（定时任务则设在定时任务上，供它的对话使用）选择一个**可选**端点（槽位已指定的端点，或 root 列在 `account_chat_endpoint_grant` 的端点）；不可选的端点会返回 `422 endpoint_not_selectable`。每个对话的解析顺序：所选端点（可选且可用时），否则为定时任务槽位（当有定时任务拥有该对话时），否则为主要端点。这个选择只替换端点，槽位的备用仍在，分支会保留选择，被撤销或不可用的选择会静默退回槽位。查询以对话为索引，所以批准后恢复或重试时使用的端点与 worker 相同。步骤的标签会显示实际响应的端点所属的提供商。分配与端点管理请见 [features.md](./features.md) 与 `backend/README.md`。

## 唤醒与无头运行

一般的运行活在浏览器的请求里：答案通过一条 SSE 连接流式返回。有些工作会在很久之后才结束，例如 `download_url` 的下载。**唤醒（wake-up）** 让代理在那项工作结束时自行继续对话，方式是由 worker 执行、没有浏览器连着的**无头运行（headless run）**。

### 唤醒如何发生

1. `download_url` 排入下载后立刻返回；下载会记住是哪一次运行请求的（`origin_run_id`）。工具结果会告诉模型：下载结束时会唤醒它，所以不需要轮询。
2. 下载到达终止状态（`ready` 只会在它的摄取任务完成之后，文件才可搜索；或 `failed`；或 `canceled`）时，数据库触发器会在同一个事务中记录一条 `agent_wakeup` 数据行。重复的状态转换不会插入任何东西（`UNIQUE (user_id, wakeup_key)`）。
3. worker 的**调度器**（[后台作业](./background-work.md#413-代理唤醒与无头运行)）取得该数据行并投递。它会先在**屏障**处等待，直到同一次运行启动的所有下载都结束，所以同一次运行的下载会一起、只投递一次。TTL（下载的总超时加上 `APSOR_AGENT_WAKEUP_BARRIER_MARGIN_SECONDS`）会结束等待：已完成的照常投递，其余标为 `timed_out`。
4. 接着它会**在对话有进行中的运行时等待**，不论是哪一种（每隔 `APSOR_AGENT_WAKEUP_RETRY_SECONDS` 重试，绝不空转）。如果你在工作开始之后写了消息，该次投递会标为 `merged`，并告诉代理你已经写了新的消息。
5. 然后检查账号的聊天额度（见下）。否则它会追加一条通知条目，并以 `origin = wakeup` 启动一个无头运行。

通知是一条新的 `pi.user` 条目，与其他条目一样只追加；先前的上下文绝不改写。它的 `model` 是提供者看到的 `<background_work_finished>` 区块，每个下载一个 `<background_task_result>`（状态、文件 `ref`、路径、大小，或错误），外加一行可信的指示：如果原本的请求还有剩下的部分就继续，否则停止。它的 `data.wakeup` 标示这是通知而不是你写的内容，所以聊天会显示分隔行（“后台工作完成，馆员继续处理”）而不是消息气泡，“最后一条真正的用户消息”的规则也会忽略它。

### 无头运行

无头运行是 `headless = true` 的一般 `agent_run`。worker 的执行器只领取它一次，在任何 HTTP 请求之外构建该账号的代理，并驱动与浏览器轮次相同的循环：相同的工具、批准、用量额度、MCP、压缩与只追加的对话记录。代理以平常的方式停止，也就是不调用工具直接回复；它也可以启动新的后台工作，再次唤醒自己。

- **附加（attach）。** 运行期间，聊天页面用 `GET /api/v1/agent/conversations/{id}/runs/{run_id}/events`（SSE）附加到它。第一帧是 `snapshot`（该运行、它到目前为止追加的条目、待处理的批准）；接着是实时事件（名称与消息轮次相同）、每 15 秒一次的 `: keepalive` 注释，最后是 `run_end`。执行器以尽力而为的方式把事件发布到每个运行一个的 Valkey 频道；重新连接会得到新的快照。若实时频道不可用，流会发送 `live_unavailable`，页面改为轮询条目与 `GET /api/v1/agent/conversations/{id}/active-run`。对话的详情也带有 `active_run`。
- **停止。** 一般的停止按钮调用 `POST /api/v1/agent/conversations/{id}/runs/{run_id}/cancel`。它会设置 `abort_requested`；执行器大约每秒检查一次，并把运行结算为 `cancelled`。取消 `waiting` 的运行会立即生效，并使其批准过期。取消已结束的运行不会改变任何东西。
- **未读。** 无头运行结算或追加唤醒通知时，对话会得到 `background_activity_at`；你打开它时则更新 `seen_at`（`POST /api/v1/agent/conversations/{id}/seen`）。活动比你上次看到的时间新时 `unread` 为 true，对话列表会显示标记。

### 自动接续的限制

自动接续没有次数上限：代理会持续搜索与下载，直到达成目标。限制来自账号的聊天额度、后台运行上的停止按钮，以及下载的大小与超时限制。

用完聊天额度的账号会得到原因为 `wakeup_failed`（`usage_limit_exceeded`）的 `ui.notice`，该唤醒变成 `failed`，不会启动运行。

### 批准与 worker 丢失

- **批准。** 需要批准的无头运行与浏览器运行一样暂停：变成 `waiting`，附加流以 `run_end` `waiting` 结束，批准卡片出现在聊天中。既有的批准与拒绝端点会把它当作一般绑定请求的运行继续（`headless` 变为 `false`，`origin` 仍是 `wakeup`），并通过该请求流式返回，所以批准对唤醒没有任何特殊之处。
- **Worker 丢失。** 执行器每隔几秒续一次租约（`APSOR_AGENT_HEADLESS_LEASE_SECONDS`），并以尝试令牌防护。若 worker 崩溃，租约会到期，该运行会以 `interrupted` 失败，与任何中断的运行规则相同。无头运行绝不会重跑，因为某个步骤可能只做到一半。此时唤醒本身已经是 `delivered`；请发送消息或使用重试来继续。
- **关闭。** 设置 `APSOR_AGENT_WAKEUP_ENABLED=false` 时，`download_url` 不记录唤醒意愿、不写入唤醒数据行、也不运行调度器；工具结果不再承诺会被唤醒。

## 每日定时任务

**定时任务（schedule）** 是一项常驻指令，代理会在设定的时间自行执行，例如“每个工作日 08:00 总结新邮件”。定时任务位于**定时任务**页面（`/api/v1/agent/schedules`）；每个账号最多保留 50 个。指令的长度上限是 root 的代理设置 `schedule_instruction_max_chars`（默认 10,000，最多 100,000；[配置](./configuration.md#代理定时任务)）；调低它不会影响已有的定时任务，它会继续完整触发。定时任务通过相同的唤醒路径以完整的工具集启动代理：一条通知条目与一次无头运行。

### 定时任务何时触发

只提供周期预设，绝不使用 cron 语法：`daily`（一个时间）、`weekdays`（周一至周五，一个时间）、`weekly`（一个或多个星期几与一个时间），`interval`（每 N 分钟，至少 5、最多 1,440，从定时任务创建或上次修改时间设置时起算），以及 `once`（在某个本地日期与时间运行一次）。一次性定时任务只有在日期与时间尚未到来时才能以开启状态保存；运行后它会自动关闭，并连同对话与记录留在页面上，选择之后的日期即可再次开启。每个定时任务存储一个 IANA `time_zone`，它的时间是该时区的本地时间：夏令时切换时被跳过的时间会往后移动相同的间隔（春季拨快那晚的 02:30 会在 03:30 触发），重复出现的时间只触发一次。

- **恰好一次。** worker 的定时任务调度器以 `FOR UPDATE SKIP LOCKED` 与受防护的租约领取到期的定时任务，并在同一个事务中追加通知、创建运行，以及推进 `next_run_at`。
- **错过的触发会合并。** 若 worker 曾停止，定时任务会为所有错过的时间只触发一次（`merged_count`），`next_run_at` 则跳到现在之后的下一个时间。
- **每个定时任务一个对话。** 第一次触发会创建一个以定时任务名称为标题的对话；之后每次触发都追加到它，重命名定时任务也会重命名对话。如果你删除该对话，下一次触发会开始新的对话。删除定时任务会保留对话。
- **仍在进行的运行。** 对话的运行为 `running` 时，触发会等待（每次 `APSOR_AGENT_SCHEDULE_RETRY_SECONDS`），然后触发一次；时间表不会移动。正在 `waiting` 批准的运行会结算为 `cancelled`，其批准以原因 `newer_run` 过期：新的触发优先。
- **立即运行**会在 worker 看到时让定时任务触发一次，即使定时任务已暂停也一样，而且绝不移动下一次的定期运行。
- **未读。** 每次触发都会把对话标为未读，即使代理没有发现任何新内容；没有静默模式。
- **聊天额度。** 用完聊天额度的账号会得到一条可见的 `ui.notice`（原因 `schedule_failed`、`usage_limit_exceeded`），且不会启动运行。停用账号的定时任务不会触发；删除账号会一并删除它们。
- 代理也能在任何对话中用 `manage_schedule` 管理定时任务（[见下文](#代理管理定时任务)）。

通知是一条新的 `pi.user` 条目，与其他条目一样只追加。它的 `model` 是一个严格的 `<scheduled_task name=... scheduled_for=... time_zone=...>` 块，内含（已转义的）指令，外加一行可信的指示：现在就执行任务，即使没有任何变化也要回复结果。它的时间上下文使用定时任务的时区。它的 `data.schedule`（`schedule_id`、`name`、`scheduled_for`、`time_zone`、`manual`、`merged_count`、`expired_run_id`、`expired_approval_ids`）标明这不是你写的内容，所以聊天会显示分隔条而不是消息气泡，每条“最后一条真正的用户消息”规则也会忽略它，与 `data.wakeup` 相同。

### 定时任务运行中的批准

默认情况下，所有批准规则都照常适用：需要决定的定时运行会带着卡片等待。每个定时任务可逐个操作选择开放，改变这一点：**`auto_approve`**，一份列表，列出平常会询问的五个 Google 操作（`gmail_send`、`gmail_trash`、`calendar_create_event`、`calendar_update_event`、`calendar_delete_event`）中的各项，默认为空。在该定时任务启动的运行中（`origin = schedule`，带有它的 `schedule_id`），以及你在该定时任务所拥有的对话中输入启动的运行中（所有者 2026-12-26 的决定），列表中列出的操作不经卡片直接执行；其他操作仍会询问。定时任务页面在风险警告下方以每个操作一个复选框设置它们；代理只能请求它们（[见下文](#代理管理定时任务)）。后端依据运行行与定时任务行决定，绝不依据模型的参数；唤醒与其他所有对话仍会询问，定时任务已被删除的运行也一样（已删除的定时任务不授予任何权限）。每个这类调用存储的结果都带有 `auto_approved: "schedule"`，让对话记录显示它未经询问就执行。其他批准（档案馆修改、`save_memory`、MCP）不受影响。

删除定时任务会让其等待中运行的待处理批准以原因 `schedule_deleted` 过期。过期的批准带有 `expired_reason`（`newer_run` 或 `schedule_deleted`），让卡片能说明原因。

### 代理管理定时任务

`manage_schedule` 工具（[参考](./agent-tools.md#manage_schedule)）按 id 列出、读取、创建、修改、暂停、恢复与删除账号的定时任务，使用与 `/api/v1/agent/schedules` 相同的 `AgentScheduleService` 与 schema，因此预设、时区、限制与每个账号 50 个的上限都完全相同。没有 `time_zone` 的新定时任务会采用本轮消息上存储的浏览器时区（`data.client_timezone`），否则采用 `APSOR_TIMEZONE`。结果会显示每个定时任务的 id、名称、通俗的时间表、时区、状态，以及以其自身时区表示的下一次运行，并附上它的 `/schedules/<id>` 地址。有两条规则：

- **模型绝不授予邮件与日历操作。** 工具没有 `auto_approve` 参数。`request_mail_calendar_writes: true` 会让整个创建或修改等待一张批准卡片：卡片显示定时任务将呈现的样子（修改会把每个变更的字段以修改前与修改后并列）以及预先勾选的五个操作。用户取消勾选不想要的操作，并批准一次；后端以恰好被勾选的操作应用定时任务，这些操作以 `grants` 放在 `POST /api/v1/agent/approvals/{id}/approve` 的请求体中发送，且只有这种批准接受它（否则为 `400 invalid_request`）。拒绝则什么都不应用（`schedule_request_rejected`）。`request_mail_calendar_writes: false` 会一次清除所有操作，不需卡片。
- **定时任务自己的运行只能列出与读取。** 在 `origin = 'schedule'` 的运行中（依据运行行判断），`create`、`update` 与 `delete` 会以 `agent_schedule_run_write_error` 失败且不做任何修改，因此定时任务永远无法自行创建或修改定时任务。

其他调用都会立即执行，不需卡片。运行过这个工具的聊天会刷新定时任务页面。

## 工具目录

代理通过 `run_code` 获取这些工具（目录位于 `backend/app/module/agent/domain/tool_catalog.py`）。每个一行；参数、结果与错误码请见 [agent-tools.md](./agent-tools.md)。

**读取档案馆**

- `search_knowledge` - 对文件、记忆、摘要与过去的对话窗口做向量优先的混合搜索（语义，再以关键词重新排序）；`scope="self"` 搜索代理自己的记忆。
- `read_path` - 列出一个文件库文件夹；每个条目都显示 id。
- `read_file` - 以 `file_id` 读取一个文件：chunk 窗口、`grep`、页码、`show_user_file`（查看器卡片），以及 `read_image`（附上图片；见 [SVG 渲染](#read_image-的-svg-渲染)）。
- `read_timeline` - 按时间段读取记忆与文件事件。
- `read_memory` - 按编号打开一条记忆，或以卡片显示（`show_user_memory`）。
- `read_summary` - 按 id 打开一整份定期摘要（压缩视图）。
- `history_message` - 读取或 grep 之前的对话消息。

**写入与整理**（三个由开关控制的工具见[批准](#批准与馆员权限)）

- `save_memory` - 写入记忆，或让记忆退场。`subject="agent"` 是代理自己的记忆（不需批准）；`subject="user"` 写入个人的档案馆，默认需要批准。
- `text_edit` - 编辑或创建纯文本文件。
- `move_file_directory` - 移动或重命名文件或文件夹子树。
- `trash` - 把文件或文件夹放进纸篓，并可列出、搜索与还原。它永远无法永久删除或清空纸篓。
- `manage_schedule` - 按 id 列出、创建、修改与删除用户的[定时任务](#代理管理定时任务)；请求邮件与日历权限时会等待一张批准卡片。

**计算与呈现**

- `calculate` - 精确的算术运算（表达式最多 2,000 字符）。
- `render_plot` - 在对话中内嵌 Plotly 图表，点数、字节与节点数均有上限。
- `companion_action` - 屏幕上伙伴的一个可见动作；不读取也不写入任何数据。

**档案馆之外**

- `web_search`、`web_fetch` - 公开网络研究，需已配置供应商且账号允许。
- `mcp` - 账号所连接的远程 MCP 服务器上的工具。

已退役的名称（`present_resource`、`recall_my_memories`、`mcp_tools`、`mcp_call`，以及先前的提供方工具 `search_tools`、`get_tools` 与 `call_tool`）不再提供给任何人，但对它们的调用仍会执行，因此旧的历史记录与待处理的批准继续有效。

## 文件寻址

每个对单个既有文件操作的工具都使用它的 `file_id`：`read_file(file_id)`、`text_edit(file_id)`、`trash` delete（`file_id`），以及 `move_file_directory(from_file_id)`。id 是模型从列表中复制的数字，绝不是猜出来的。

- **列表用 id 指代条目。** `read_path`、`search_knowledge` 的来源、`read_file`、`read_timeline` 的文件事件、`trash` 列表与移动结果，文件一律输出为 `ref="file:<id> <path>"`，文件夹则是 `ref="folder:<id> <path>"`。
- **路径只用来创建。** `text_edit` 只在创建新文件（`old_str` 为空）时使用 `path`；缺少的文件夹会递归创建。若 `path` 上已有文件，会被拒绝并附上该文件的 id（`text_edit_path_exists_error`）。`trash` 只在处理文件夹时使用 `path`；指向文件的路径会被拒绝并附上它的 id（`trash_path_is_file_error`）。
- **过期的版本 id 会被拒绝。** 编辑文件会存成带新 id 的新版本，并保留旧版本。使用较旧版本的 id 会被 `file_version_replaced_error` 拒绝，并指出当前的 id（`FileService.require_current_file` 沿着 `supersedes_file_id` 找到它）。id 解析之后才被移动的文件，会被追踪到新位置。
- **预留 id。** 代理刚写入的文本文件由后台任务建立索引。该任务会预先保留它将发布的 `file.id`（`file_ingest_job.target_file_id`），因此 `text_edit` 能立刻返回新 id，`read_file` 也能马上读取（`indexed="false"`，当场切分 chunk，编号与建立索引后存储的一致）。如果任务失败，该 id 会返回 `file_not_found`。
- **`text_edit` 的匹配错误只负责定位，不代为改写。** `old_str` 必须在文件中恰好出现一次。如果匹配到多处或一处也找不到，错误会给出**指向原始文本的字符偏移**与周围文本，以及忽略空白差异的匹配项或最相近的窗口。它绝不会替模型编造 `old_str`。对纯文本文件，`read_file` 返回原样存储的文本（`verbatim="true"`，在 CDATA 内不转义），因此复制的文本可直接当作 `old_str`。文件最大为 `TEXT_EDIT_MAX_BYTES` 字节的 UTF-8；二进制文件不能编辑。

## 批准与馆员权限

### 批准流程

当调用需要人来决定时，后端会创建一条 `agent_approval` 行（`status`：`pending`、`approved`、`rejected`、`expired`；带有校验过的 `arguments`、安全的 `preview` 卡片，以及继续循环所需的 `resume_state`），把运行改为 `waiting`，发出 `approval_required` 事件，并以 `run_end {status: "waiting"}` 结束流。此时还没有任何工具结果。

- **批准**（`POST /api/v1/agent/approvals/{id}/approve`）只会认领该行一次，以后端授权执行调用，追加真实结果，并在下一个模型步骤恢复循环。
- **拒绝**会追加拒绝结果（`memory_rejected`、`declined_by_user`、`mcp_call_rejected`、`google_action_rejected`、`schedule_request_rejected`），不做任何修改就恢复；模型会看到调用被拒绝并继续。
- 批准按最早者优先处理（`409 agent_approval_out_of_order`）；重复、已过期或孤立的处理会返回 `409 agent_approval_not_pending`。
- **过期的批准。** 每个文件修改预览都带有 `fingerprint`，记录试运行时看到的状态。批准时，后端会在执行前于同一事务中重新计算；如果期间文件或目录树已发生变化，调用会以 `approval_stale` 被拒绝，且不写入任何内容。

哪些调用会询问：

| 调用 | 何时询问 |
|---|---|
| `save_memory`，`subject="user"` | `save_memory_requires_approval` 开启时（默认） |
| `save_memory`，`subject="agent"` | 从不 |
| `text_edit` | 账号的 `ask_before_write` 开启 |
| `move_file_directory` | `ask_before_move` 开启，或这次移动会改变谁能看到已共享的文件（一律询问） |
| `trash` 的 `delete` / `restore` | `ask_before_trash` 开启时（`list` 与 `search` 从不询问） |
| `mcp` 调用 | MCP Library 未把该工具设为 Allow |
| `gmail_send`、`gmail_trash`、`calendar_create_event`、`calendar_update_event`、`calendar_delete_event` | 一律询问，除非是由 `auto_approve` 列出该操作的定时任务所启动的运行（[每日定时任务](#定时任务运行中的批准)） |
| `contacts_create`、`contacts_update`、`contacts_delete` | 一律询问，在每次运行中（定时任务永远无法授予它们） |
| `manage_schedule` | 仅在 `request_mail_calendar_writes: true` 时（整个请求一张卡片；用户勾选要授予的操作） |

**在 `run_code` 之内。** 程序中需要批准的调用会暂停整个程序。它的解释器转储存储在批准行上（`sandbox_snapshot`，仅所有者，批准被处理或过期时清除），卡片会以平常的预览显示该嵌套调用。批准时会执行该调用，并带着结果在新的沙箱中恢复程序；拒绝时会在程序内以平常的拒绝文本引发 `PermissionError`。接着程序继续运行，直到结束（这会存储它的 `run_code` 结果），或在另一个调用上暂停（该调用会在同一处成为下一个批准）。暂停能在重启后保留。

在为文件修改创建批准行之前，调用会先试运行（会回滚的 SAVEPOINT）。会失败的调用会直接返回其错误，不会来问你。

### 馆员权限开关

`librarian_access` 中的三个个人开关（`GET`/`PUT /api/v1/agent/librarian-access`，仅限所有者）：`ask_before_write`、`ask_before_move`、`ask_before_trash`。每个开关在**询问本人**（即上述批准流程）与**自动**之间二选一。默认（包括没有行时）是自动。**馆员永远能做这三件事**：工具始终会提供，开关只决定是否先问你。纸篓里的任何操作都不是不可逆的，所以除非你开启它的开关，`trash` 不需要批准。如果读取开关失败，后端会选择询问。

### 移动与谁能看到文件

会改变访问权限的移动一律询问，不论开关如何设置。`FileMoveService` 规划移动并报告 `access_gained` 与 `access_lost`（来源或目的地周围文件夹共享的接收者显示名称）。不会复制任何东西：文件 id、版本、chunk 与文件共享都保持关联；文件夹共享的路径通过触发器跟随；合并掉已共享的文件夹会被拒绝。

移动的安全措施：

- 每个拒绝都有稳定的代码，并发生在任何行被改动之前（`move_root`、`move_same_path`、`move_into_itself`、`move_onto_ancestor`、`move_destination_is_file`、`move_destination_is_folder`、`move_extension_change`、`move_name_taken`（附全部冲突项）、`move_source_missing`、`move_shared_folder_merge`、`move_too_large`）。
- **每账号的目录树锁。** 移动在改动任何行之前，会先以独占方式获取所有者的文件树 advisory lock（整个事务期间持有的 PostgreSQL 锁）；每次上传、重试与重建索引则以共享方式持有它。如果未能及时获取，结果是 `move_busy`。
- **发布栅栏（publish fence）。** 当有已排队或运行中的摄取任务正在写入被移动的文件、源子树或目的地时，移动会被拒绝（`move_busy`）。上传与文本任务在入队时会记录当时的当前文件（`base_file_id`），如果发布前该路径的当前文件已换成另一个文件，则以 `ingest_target_changed` 失败。
- 已批准的移动会在持有树锁、锁定预览所读取的行之前，重新检查它的 fingerprint。

## 工具版本与系统提示词

### 工具永远是最新的

`TOOLS_VERSION` 是 `archive-tools-v38`。**不按对话限制工具**：每个发出的请求都能搜索完整的当前工具集，不论对话是在哪个版本创建的。已存储的 `pi.system` 条目以及每个已存的调用与结果都会原样重放（上下文必须只增不改，供应商的前缀缓存，即 KV cache，才会持续有效；见 [memory-and-context.md](./memory-and-context.md)）。对旧对话而言，缓存的前缀只会变化一次，之后保持只增不改。对已退役的旧调用的重放仍然有效。

### 提示词版本与指引更新

`PROMPT_VERSION` 是 `archive-agent-v36`。新对话会冻结一条 `pi.system` 条目，依次包含：root 可编辑的段落（`system_prompt_section`：Identity、Instructions、Examples、Context protocol）、由代码定义的 `<agent_status>` 指南、有内容时的账号个人资料卡，以及最后的伙伴角色段落。编辑段落只影响新对话。如果对话中已有馆员发言，且记录的指引版本比 `PROMPT_VERSION` 旧，则会在下一条消息之后以 `guidance_refresh` 块附上一次当前的角色与规则；冻结的系统条目本身绝不会被改写。

默认的 Instructions 包含一行可选的**日记**：代理可以在自己的笔记文件夹（`diary/YYYY-MM-DD.md`）写日记，当天写、保持原始与未结论：记忆存放结论，日记存放它当时还不知道的事。

从 `archive-agent-v36` 起，默认的 Instructions 以一条规则开头：每个新任务，代理都先在 `run_code` 中调用 `search_tools`，因为对方很可能期待用某个工具完成目标。同一版本在不删除任何规则的前提下精简了四个默认段落、`<agent_status>` 指南与馆员角色规则：重复的叙述被合并（每个上下文标记，例如 `<compaction>` 或 `<current_time>`，只在 Instructions 中说明一次；Context protocol 保留格式说明），措辞也更精简。默认系统消息从约 11,900 个字符缩短到约 9,400 个字符（约 2,600 降到 2,100 个 DeepSeek token）。迁移 `c4d7e2a9f1b3` 只在已存储段落的内容仍等于较早的默认文本（v35 的默认，或从零开始迁移的数据库所持有的 Instructions 与 Context protocol 文本）时才替换，因此 root 编辑过或改名的段落保持不变；降级会把持有新文本的行还原为 v35 的默认。角色规则是伙伴模板，因此伙伴种子程序会在下次启动时更新未编辑的副本，并将已编辑的副本标记为待检查。现有对话保留其冻结的提示词；有馆员的对话会通过指引刷新收到一次新的角色规则。

## `read_image` 的 SVG 渲染

SVG 是文本，所以 `read_file` 原样返回它的源码。加上 `read_image=true` 时，它还会把图画以图片附上，让模型检查它的样子。由于 SVG 可能引用外部文件、脚本与巨大的图，渲染是在沙箱中进行：

- 它在独立的子进程中用 `resvg` 渲染文件的**原始字节**（绝不是 chunk 文本），长边最多 1,568 px（小图会放大到 768 px，最多放大 4 倍），白色背景。
- 外部引用（`href`）会被移除并计入 `skipped_external`；不会抓取任何东西。
- 有大小限制（超过 1.5 MB 的输入与结果不缓存；超过图片字节上限的 PNG 会重新编码为 JPEG）。渲染器只有一个槽位；等待超过 15 秒会得到 `busy`。
- 结果附带 `<render_note>`，内含状态（`ok`、附行列的 `parse_error`、`render_error`、`timeout`、`too_large_input`、`busy`）、尺寸、`skipped_external`、`unsupported` 元素、图片是否 `blank`，以及 `cached`。渲染结果与浏览器略有差异（没有 CSS 动画、部分滤镜）。
- 成功的渲染在 Valkey 缓存**一小时**（另有内存后备），失败十分钟，`busy` 不缓存。缓存键包含渲染版本、用户 id、文件 id 与内容哈希，重放时会先重新检查所有权。渲染在任何数据库会话之外进行。
- 没有视觉能力的模型只会得到文本与一条说明，没有图片。渲染失败绝不会导致工具失败。

## 网络研究与 MCP 服务器

### 网络研究

`web_search` 与 `web_fetch` 使用由 root 配置的供应商。只有在供应商存在且账号额度允许时才会提供。搜索结果是有上限的摘录，末尾附有 `<search_hint>`；`web_fetch` 一次返回公开网址的一页（最多 12,000 字符），并附带 `page`/`total_pages`/`has_more`。每个结果都有短 id `w1`、`w2`……，存在 `agent_web_source`，以 `[web:wN]` 引用；网络 id 绝不是档案馆引用。提示词要求模型绝不把档案馆的私密内容放进查询或网址。

### MCP 服务器

MCP（Model Context Protocol）让账号连接它自己选择的远程工具服务器。它们是每账号的（`mcp_server`、`mcp_server_tool`），在行级安全（RLS）下仅限所有者，只支持远程 Streamable HTTP：**没有 stdio、没有本地命令、不安装软件包**，不跟随重定向，并在 DNS 解析时检查地址（家用网络主机需要由 root 管理的 `mcp_lan_host` 允许列表）。请求头凭据使用与供应商密钥相同的加密器加密，只以头名称与提示的形式返回。

- 工具只有在它已批准的定义哈希与服务器当前的定义相符时才能使用；新增或变动的工具会在 MCP Library 中等待本人批准。
- 每个工具是 **Allow**（立即执行）、**Ask**（批准流程会显示完整参数）或 **Off**。列出工具从不询问。
- 结果以 `<mcp_result trust="untrusted">` 返回：是数据，不是指令也不是档案馆证据；图片、音频与二进制内容会被省略，资源链接只列出但绝不抓取，服务器自己的 `instructions` 绝不会到达模型。

## 词汇表

- **工具调用 / 工具结果**：模型请求执行某个具名函数，以及后端返回的结果。
- **SSE（server-sent events）**：基于 HTTP 的单向事件流，用来边生成边显示答案。
- **KV cache**：供应商对已处理过的提示词前缀的缓存；只有在之前的上下文从不改变时才有用。
- **Advisory lock**：由代码按名称获取、用来协调工作的 PostgreSQL 锁，这里指每个账号的文件树锁。
- **RLS（行级安全）**：把每个查询限制在已登录账号的数据行上的 PostgreSQL 规则。
- **Fingerprint**：试运行时所见状态的哈希，用来在已批准的写入前检测变动。
- **端点（endpoint）**：账号被分配到的具名模型连接（模型、强度、密钥）。
