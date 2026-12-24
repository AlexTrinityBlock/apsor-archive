# 代理工具参考

档案馆代理（archive agent）就是你与之对话的助手（或其中一位馆员）。它本身只会输出文本。**工具（tool）** 是它查找资料、并在你允许时更改内容的方式：搜索你的档案馆、打开文件、保存记忆、移动文档、浏览网络，或绘制图表。本页列出每一个工具、它接受什么、返回什么，以及何时会先停下来询问你。

关于代理的运行循环、批准、流式传输与版本机制，请见 [代理指南](./agent.md)。本页只做工具参考。

## 什么是工具调用

1. 模型判断自己需要某样东西，便以名称**请求**一个工具，并附上一个小型 JSON 参数对象（例如 `read_file` 搭配 `file_id: 10`）。
2. **服务器执行**它。参数会先经过校验；schema 不认识的参数会被拒绝，而不是被忽略。每次调用都在各自的短暂数据库会话中、以你的身份（仅限你的账号）执行，因此工具永远看不到其他账号的档案馆。唯一的例外是只读文件共享：`search_knowledge` 与 `read_file` 也能读到其他账号与你共享之文件的当前文本，并标示 `shared="read-only"`，对方的其他任何内容都看不到。
3. **结果以文本返回**，由模型阅读。结果是小型的类 XML 文档（严格 XML：只有一个根元素、每个元素都正确闭合、文本都已转义，XML 1.0 禁止的字符（例如控制字符）会换成 U+FFFD）。同一个结果也可能带有只给聊天界面用的额外数据（卡片、预览、耗时）；这些额外数据绝不会给模型看到。

每个结果都会按由上下文上限推算出的字符预算裁剪。被裁剪的结果会以 `<truncated limit_chars=".." original_chars=".." />` 元素结尾，让模型知道有文本被省略。

### 结果中事物的命名方式

- **文件**一律写成 `file:<id> <path>`，形式为 `ref="file:10 /Taxes/2024/return.pdf"`。文件夹为 `ref="folder:<id> <path>"`。每个作用于已有单个文件的工具都接受该数字文件 id，而不是路径。路径只用于创建新项目或指定整个文件夹。
- **引用标签**是模型在答案中写出、让你能打开来源的标记：`[file:10#2]`（文件 10 的第 2 个 chunk）、`[memory:7]`、`[history:123]`（过去对话中的一条消息）、`[web:w3]`（本次对话中看过的网页）。网页 id 绝不是档案馆证据。代理自己的记忆（scope `self`）没有标签，也绝不会被引用。
- **chunk** 是文件文本中的一个段落（一份 30 页的 PDF 约变成 40 个 chunk）。文件的当前**版本**有自己的 id；保存新版本会产生新的 id，并保留旧的。

### 哪些工具会更改你的文件库、哪些可能询问你

更改文件库（File Library）的工具（`text_edit`、`download_url`、`move_file_directory`、`trash` 的 delete／restore）遵循你的**馆员权限（Librarian access）**设置（三个个人开关：写入前询问、移动前询问、放入纸篓前询问）。默认为自动。开关开启时，该调用会在聊天中暂停成一张批准卡片，预览将会发生的确切内容；若你拒绝，不会有任何更改，且模型会被告知。无论如何这些工具一律会提供。若某次移动会改变通过共享文件夹能看到文件的人，不论开关如何都一定会询问。代理能做的事没有一项会永久抹除任何东西：删除只是移到纸篓，只有你能永久删除。

针对你的档案馆的 `save_memory`、`mcp` 工具调用、Google 工具与 `manage_schedule` 有各自的批准规则（见各自章节）。

### 工具永远是最新版

每个对话搜索的都是当前的工具定义，无论它是以哪个工具版本开始的（当前标签为 `archive-tools-v49`，即 `backend/app/module/agent/domain/tool_catalog.py` 中的 `TOOLS_VERSION`）。没有按对话的工具限制：旧的对话记录按原样重放，但新的调用使用今天的工具。模型此刻无法使用的工具（例如没有配置供应商时的网络工具，没有可用服务器时的 MCP 工具，或没有关联 Google 账号时的 Google 工具）会在该次运行中被隐藏、绝不会被搜索到，并以 `<tool_status>` 元素告知模型。

### 工具说明写什么，结果写什么

程序通过 `get_tools` 读取这些定义（见下方〈`run_code` 与工具搜索〉），所以它们保持精简（全部约 25,000 个 JSON 字符，并有测试让它们保持在 30,000 以下）。工具的说明只写何时使用与主要行为；每个参数自己的说明写它的含义、有效范围，以及不能与哪些参数同时使用。多个工具共用的规则只写一次：引用标签写在 `search_knowledge`，grep 的词语规则写在 `read_file` 的 `grep`，`scope: "self"` 的记忆池写在 `search_knowledge`。说明从不列出错误代码、修正提示，或结果返回的字段：这些在发生时由结果本身带回。每个错误都附有不言自明的说明，需要解释的结果则附有简短注记（`<read_note>`、`<version_note>`、`<grep_note>`、`<search_note>`、`<timeline_note>`、`<self_scope_note>`、`<shared_note>`、`<fetch_hint>`、`<search_hint>` 等）。本参考文档为你记录这些代码与字段；模型则从结果中得知它们。

## 总览

模型拿到一个工具 `run_code`，其 Python 程序通过 `search_tools`、`get_tools` 与 `call_tool` 获取下列每个工具（见下方〈`run_code` 与工具搜索〉）。可搜索的工具共有二十九个。

| 工具 | 分组 | 更改文件库？ | 可能询问用户？ |
|---|---|---|---|
| `search_knowledge` | 查找资料 | 否 | 否 |
| `read_path` | 查找资料 | 否 | 否 |
| `read_file` | 读取文件 | 否 | 否 |
| `history_message` | 对话历史 | 否 | 否 |
| `read_timeline` | 记忆与时间线 | 否 | 否 |
| `read_memory` | 记忆与时间线 | 否 | 否 |
| `read_summary` | 记忆与时间线 | 否 | 否 |
| `save_memory` | 记忆与时间线 | 写入记忆，不写文件 | `subject: "user"` 会（root 设置）；`subject: "agent"` 永不 |
| `text_edit` | 更改文件库 | 是（新文件或新版本） | 会，若开启“写入前询问” |
| `download_url` | 更改文件库 | 是（新文件，在后台进行） | 会，若开启“写入前询问” |
| `move_file_directory` | 更改文件库 | 是（只改路径） | 会，若开启“移动前询问”；若会改变共享文件的访问权则一律询问 |
| `trash` | 更改文件库 | `delete` 与 `restore` 是；`list`、`search` 否 | `delete` 与 `restore` 在开启“放入纸篓前询问”时会；`list` 与 `search` 永不 |
| `web_search` | 网络 | 否 | 否 |
| `web_fetch` | 网络 | 否 | 否 |
| `calculate` | 计算与图表 | 否 | 否 |
| `render_plot` | 计算与图表 | 否 | 否 |
| `companion_action` | 伙伴 | 否 | 否 |
| `mcp` | MCP 服务器工具 | 视远程工具而定 | 按工具：Allow 立即执行；Ask 与 Off 按你的 MCP Library 设置 |
| `gmail_search` | Google | 否 | 否 |
| `gmail_read` | Google | 否 | 否 |
| `gmail_draft` | Google | 只写入 Gmail 草稿 | 否 |
| `gmail_modify` | Google | 更改一封邮件的标签 | 否 |
| `calendar_list_events` | Google | 否 | 否 |
| `gmail_send` | Google | 发送邮件 | 一律询问，除非该次运行的定时任务授予它 |
| `gmail_trash` | Google | 把邮件移到 Gmail 废纸篓 | 一律询问，除非该次运行的定时任务授予它 |
| `calendar_create_event` | Google | 添加日历活动 | 一律询问，除非该次运行的定时任务授予它 |
| `calendar_update_event` | Google | 更改日历活动 | 一律询问，除非该次运行的定时任务授予它 |
| `calendar_delete_event` | Google | 删除日历活动 | 一律询问，除非该次运行的定时任务授予它 |
| `contacts_search` | Google | 否 | 否 |
| `contacts_list` | Google | 否 | 否 |
| `contacts_read` | Google | 否 | 否 |
| `contacts_create` | Google | 添加联系人 | 一律询问，在每次运行中 |
| `contacts_update` | Google | 更改联系人 | 一律询问，在每次运行中 |
| `contacts_delete` | Google | 永久删除联系人 | 一律询问，在每次运行中 |
| `manage_schedule` | 定时任务 | 更改你的定时任务，不更改文件 | 只有 `request_mail_calendar_writes: true` 会（整个请求一张卡片）；定时任务启动的运行只能列出与读取 |

旧对话仍可执行的已淘汰名称：`present_resource`、`recall_my_memories`、`mcp_tools`、`mcp_call`（后两者是 `mcp` 的别名）。它们绝不会被搜索到。

### `scope` 参数

`search_knowledge`、`read_timeline`、`read_memory` 与 `history_message` 接受 `scope`：`"archive"`（默认）读取你的档案馆；`"self"` 改为读取代理自己的记忆池（见 [`save_memory`](#save_memory) 与 [data-model](./data-model.md) 中的记忆设计）。self 结果没有引用标签。馆员发言时，记忆池还包含她为这个人写下的已发布人生故事：`kind="life_story"` 的记忆，只读，和任何记忆一样使用整数 id。已退役的 `g-12` 形式人生故事 id 会得到 `legacy_ref_unmapped`，其说明会告诉你现在如何找到该故事。这里统一说明一次，不在各章节重复。

### 常见错误

每个失败都只是一个结果，绝不会让这一轮对话崩溃：`<error code="...">detail</error>`。每个工具都可能出现的代码：

| 代码 | 含义 |
|---|---|
| `invalid_tool_arguments` | 参数未通过验证（类型错误、缺少字段、超出范围、工具已不再接受的参数）。详情会说明是哪一项；若是已移除的参数，也会说明用什么取代。少数冲突改用自己的代码，列在各自的工具下（例如 `read_file` 的 `offset_chunk_conflict`、`read_memory` 的 `memory_id_type_error`）。 |
| `tool_unavailable` | 该名称不是已知工具。 |
| `tool_execution_failed` | 意外失败；除了这条通用消息外不会泄露任何信息。 |
| `approval_required` | 受开关管控的文件库更改在未经批准下到达（例如在压缩轮中）。没有任何更改。 |
| `approval_stale` | 用户已批准，但自卡片显示后文件已改变，所以已批准的调用拒绝执行。请重新查看后再调用。 |
| `declined_by_user` | 用户拒绝了批准卡片。没有任何更改；请勿重复该调用。 |

其他错误以领域失败的名称按 snake case 命名（例如 `file_record_not_found_error`），并与会抛出它们的工具一同列出。

---

## 查找资料

### `search_knowledge`

**用途。** 对所有者的档案馆做向量优先的混合式搜索（先按语义取出最接近的段落，再以内存中的关键词评分重新排序）：文件、记忆、定期摘要，以及过去的对话窗口。其他账号与所有者共享（只读）的文件，会与所有者自己的文件一起被搜索。

**何时使用。** 几乎所有关于所有者自己资料的问题，且在对所有者的文件或记忆下任何断言之前一定要用。模型被告知要在同一步中与 `web_search` 并行执行。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `query` | string | 是 | 1 至 200 个字符 |
| `result_number` | integer | 否 | 1 至候选池大小（`search_candidate_limit`，默认 256）；更大的值最多返回候选池大小的条数。省略时：文件、记忆与摘要各使用其配置的数量（设置、搜索索引：`file_search_top_k`、`memory_search_top_k`、`summary_search_top_k`；默认各 16）。显式传入的值适用于每个种类，包括过去的对话窗口。每个种类各自是一个候选池，也不会按相似度截断，因此只有在该种类的分块较少时才会返回较少。省略时，对话窗口保留前 16 条。 |
| `include_superseded` | boolean | 否 | `false`。也搜索旧的文件版本，以及已被取代或已弃用的记忆。不影响对话历史。 |
| `scope` | `"archive"` 或 `"self"` | 否 | `"archive"` |

**结果。** 一个 `<result_counts files memories summaries history_messages />` 元素，接着每个命中一个 `<source>`：

- `<source kind="file" ref="file:10 /path" chunk="2" updated=".." page="12">`，含最多 1,200 个字符的段落。对 PDF、DOCX、PPTX，在页码已知时会出现 `page="N"`（或 `pages="N-M"`）。
- 与所有者共享的文件会加上 `shared="read-only" owner="<owner's display name>" share="<shared file or folder name>"`，其 `ref` 路径为 `/<shared name>/<path inside the share>`。它与所有者自己的文件在同一份文件结果中排名（没有单独的名额）；其数据带有该共享，以及一个通往“与我共享”的 `viewer_url`。引用方式与任何文件相同，并说明它属于谁。只会出现共享仍覆盖之文件的当前版本；其他账号的记忆、摘要与对话永远不会出现。
- `<source kind="memory" id="7" title=".." chunk="2" memory_chars="900" updated="..">`：记忆 7 的一个 256 字符窗口（`chunk` 是窗口编号，`memory_chars` 是整条记忆的长度）。同一条记忆的多个窗口可能同时出现；用 `read_memory` 打开整条记忆。
- `<source kind="summary" id chunk summary_chars start end view="compressed" memory_count>`：摘要的一个 256 字符窗口；摘要是压缩视图，绝不是原文（`summary_chars` 是整份摘要的长度）。用 `read_summary` 打开整份摘要。
- `<history_message id="123" chunk score role speaker>`：过去对话消息的一个 256 字符原始窗口；用 `history_message` 打开完整消息。

至少有一条命中的结果，最后会有一个固定的 `<search_note>`：每条命中都是一个 256 字符的窗口（相邻窗口共用 32 个字符）、哪个工具能打开完整来源、引用标签，以及页码可以写在文件标签旁边，但绝不写在标签里面。

**错误。** 仅 `invalid_tool_arguments`。使用 `scope: "self"` 时，缺少记忆池会报告为 `agent_self_scope_unavailable_error`。

**批准。** 否。

```json
{ "query": "plum tree planting", "result_number": 5 }
```
```xml
<result_counts files="2" memories="1" summaries="0" history_messages="1" />
<source kind="file" ref="file:10 /Garden/notes.md" chunk="2" updated="2026-04-02T09:00:00">...planted the plum tree by the fence...</source>
<source kind="memory" id="7" title="Plum tree" chunk="1" memory_chars="180" updated="2026-04-03T10:00:00">...</source>
```

### `read_path`

**用途。** 列出某个文件库路径下的文件夹与文件。

**何时使用。** 浏览、找出文件 id，或在写入或移动前确认有什么。模糊搜索只是在不知道确切路径时的备用方案。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `path` | string | 否 | `"/"`（文件库根目录）；1 至 1024 个字符 |
| `path_depth` | integer | 否 | 2；1 至 10（1 只列出直接子项） |
| `fuzzy_search` | string | 否 | 最多 128 个字符；要在 `path` 之下匹配的部分文件路径或名称；`%` 与 `_` 按字面匹配。此模式不列出文件夹。 |

**结果。** `<path value="/Garden">`，其下有 `<directory ref="folder:3 /Garden/2024" name depth />` 与 `<file ref="file:10 /Garden/notes.md" name total_chunks size_bytes />` 子元素，各最多 100 个。

**错误。** 文件夹不存在时为 `path_not_found_error`；路径格式不正确时为 `invalid_path_error`。模糊搜索最多列出 50 个文件。

**批准。** 否。

```json
{ "path": "/Garden", "path_depth": 1 }
```

---

## 读取文件

### `read_file`

**用途。** 按 id 读取单个文件文本中连续的一段、在单个文件内查找文本、打开指定页，或查看图片。

**何时使用。** 在 `search_knowledge` 或 `read_path` 给出 id 之后。模型被告知在依据某个命中回答之前，先读取其前后的文本：以较小的 `offset` 读取，或从 `next_offset` 接着读。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `file_id` | integer | 是 | 大于 0，来自 `file:<id>` |
| `offset` | integer | 否 | 从 0 起算、在文件文本中开始读取的字符索引（以字符计，不是字节）。负值会从 0 读起，并带 `offset_clamped` 说明。不可与 `chunk`、`page` 或 `grep` 并用。 |
| `chunk` | integer | 否 | 从 1 起算的 chunk 编号，如 `[file:id#chunk]` 中所示：从该 chunk 的第一个字符开始。若 `offset`、`chunk`、`page` 都未给，从 chunk 1 开始。不可与 `offset`、`page` 或 `grep` 并用。 |
| `page` | integer | 否 | 至少 1。原始文档的页码（PDF 页、PPTX 幻灯片、DOCX 页），从 1 起算：从覆盖该页的第一个 chunk 开始。不可与 `offset`、`chunk` 或 `grep` 并用。 |
| `show_char_length` | integer | 否 | 4,000；至少 1，最多 4,000（较大的值会被钳制并报告）。在每种读取方式下要返回的字符数。不可与 `grep` 并用。 |
| `grep` | string | 否 | 2 至 200 个字符。字面、不区分大小写的词（无通配符或正则表达式）；以空格分隔的词为 OR（最多 8 个）；用引号括住可保持短语完整。返回最多 20 个匹配的 chunk，而不是一段读取。 |
| `read_image` | boolean | 否 | `false`。对图片或 SVG，同时附上图片。对其他文件忽略。 |
| `show_user_file` | boolean | 否 | `false`。同时以查看卡片向用户显示该文件（在读取开始处或该页打开）。 |

`chunk_range` 已在 archive-tools-v40 移除；仍发送它的调用会被拒绝，消息会说明用什么取代。

**文件的文本。** 每种读取方式读的都是同一份文本，所以把某个 chunk 的 `offset_start` 再以 `offset` 读一次，会得到相同的字符：

- **纯文本文件**（txt、md、html、svg、json、csv、代码）：其存储的原始文件，经解码。结果带有 `verbatim="true"`：文本与每个 grep 片段都与存储的文本完全相同，保留每个空格与换行，而 `<`、`&` 与 `]]>` 在 `<![CDATA[ ... ]]>` 内不做转义。该文本可直接复制进 `text_edit` 作为 `old_str`。
- **其他文件**（PDF、DOCX、PPTX、XLSX、图片）：提取出的文本。它不单独存储；每次读取时都从文件的 256 字符窗口重建，得回切出这些窗口的那份文本。

文件 id 永远读取它自己的版本，所以它的 offset 永远不会移动；`text_edit` 返回的 id 会立即读到新文本（仍在建立索引时会当场切 chunk，且结果带有 `indexed="false"`）。

**结果：一段读取。** 一个 `<file>` 元素：

- `ref`、`name` 与 `mode`（`offset`、`chunk` 或 `page`）；
- 共用的坐标属性：
  - `unit="chars"` 与 `total_chars`；
  - `offset_start` 与 `offset_end`，结尾不含；
  - `show_char_length`（返回的字符数）与 `requested_char_length`（请求的字符数）；
  - `truncated`（后面还有文本）与 `next_offset`，在 `truncated` 时等于 `offset_end`，读到结尾时不出现；
  - `note`，有适用的说明时；
- `total_chunks`、`chunk_start`／`chunk_end`（读取触及的 chunk）、`page`（请求的页）与 `read_pages`（读取覆盖的页）；
- 子元素 `<read_note>`、`<seams>` 与 `<text>`。

文本是文件文本中的一段，在 chunk 边界上绝不重复。相邻窗口恰好重叠 32 个字符，`<seams>` 只以坐标报告这一点：

- `spans="2:224-480@p1 3:448-704@p1-2 …"`：读取触及的每个 chunk，写成 `chunk:start-end`，附上其页码；
- `seam_offsets`：落在读取范围内的 chunk 起点；
- `overlap_prev_chars`：读取中有多少字符也包含在起点早于它的那个 chunk 里；
- `overlap_next_chars`：对延伸超过其结尾的那个 chunk 的相同数字。

工具数据也带有 `chunk_span`，即 chunk 或页读取开始处那个 chunk（或该页第一个 chunk）的范围。

**边界情况。**

| 情况 | 行为 |
|---|---|
| `offset` 位于结尾或超过结尾 | 空文本、`truncated="false"`、没有 `next_offset`、`note="offset_past_end"`。不是错误。 |
| `offset` 小于 0 | 从 0 读起，`note="offset_clamped"`。 |
| `show_char_length` 超过 4,000 | 钳制为 4,000；`requested_char_length` 保留请求的值。 |
| `show_char_length` 为 0 或更小 | `invalid_tool_arguments`。 |
| `offset` 与 `chunk` 并用 | `offset_chunk_conflict`。 |
| `page` 与 `offset` 并用 | `page_offset_conflict`。 |
| `page` 与 `chunk` 并用 | `page_chunk_conflict`。 |
| `grep` 与 `offset`、`chunk` 或 `page` 并用 | `grep_place_conflict`。 |
| `grep` 与 `show_char_length` 并用 | `grep_show_char_length_conflict`。 |
| `chunk` 超出文件的 chunk | `invalid_chunk_window_error`，并说明文件的 chunk 数与长度。 |

**结果：grep。** `<file_grep ref name mode="grep" unit total_chunks total_chars query terms matches has_more>`，内有一个 `<grep_note>` 与 `<match chunk offset_start offset_end count page>` 子元素（各含其 `<term>` 与一个 `<snippet offset_start offset_end>`），以及一个 `<grep_hint>`。`offset_start`／`offset_end` 以相同单位（从 0 起算的字符，结尾不含）把匹配处的 chunk 与片段定位在读取所切的同一份文本中；用 `offset` 读取其前后。对每一种文件，片段都是该文本的精确切片。

**结果：较旧的版本。** 文件 id 总是读取它自己的版本。当这个 id 不是文件的当前版本时，读取结果会带有一个固定的 `<version_note>` 说明这一点（列表与搜索会列出当前版本的 id）。

**结果：页。** 没有任何 chunk 覆盖的页会返回 `<empty reason="page_not_found" first_page=".." last_page=".." />`；没有页码的文件返回 `<empty reason="no_pages" />`。搭配 `show_user_file` 时，卡片会在该页打开。

**结果：图片。** 对 `.jpg`、`.jpeg`、`.png`、`.webp`，文本是描述与 OCR。默认会加上一张小缩略图（长边最多 256 px）；`read_image: true` 会附上图片本身（重新编码，长边最多 1,568 px）。无法看图的模型只会得到文本与一条说明；若对其他文件类型传入 `read_image`，会出现 `not_an_image` 说明。

**结果：SVG。** 对 `.svg` 使用 `read_image: true` 会返回相同的逐字文本，并附上由沙箱子进程中的 `resvg` 渲染的图（长边最多 1,568 px，白底），及一个 `<render_note>`。该说明会指出是否渲染成功（`ok`），或 `parse_error`（含 XML 行与列）、`render_error`、`timeout`、`too_large_input`（来源超过 2 MiB）、`busy`（唯一的渲染器名额被占用超过 15 秒）；被跳过的内容（外部资源）、文本元素（以内置字体渲染）、不支持的元素，以及图是否为空白。resvg 可能与浏览器略有差异（没有 CSS 动画、部分滤镜）；文本才是编辑的来源。成功的渲染会缓存一小时（只节省渲染时间；每张附上的图仍会增加上下文）。编辑后是否再次查看图片由代理决定，绝不自动进行。

**结果：共享文件。** 来自共享搜索命中的 `file_id`（其他账号以只读方式与所有者共享的文件）会通过“与我共享”服务读取，方式与自己的文件完全相同：`offset`、`chunk`、`page`、`grep` 与 `show_char_length` 的用法一样，坐标（`offset_start`、`offset_end`、`total_chars`、`next_offset`、`<seams>`）与冲突代码也相同。根元素另外带有 `shared="read-only"`、`owner` 与 `share`，其后接一个 `<shared_note>`，路径则相对于共享根目录。它的文本由当前版本的已索引分块重建，因此永远不是 `verbatim`（没有 CDATA，不可用于 `text_edit`）。`read_image` 会被拒绝（`invalid_chunk_window_error`），因此绝不会附上它的图片或绘制出的图画；`show_user_file` 不会显示卡片，而是附上 `<not_shown_to_user reason="shared"/>`。它永远无法被编辑、移动或删除。`/api/v1/tools/read_file` 接口提供相同的共享读取。

**错误。** 上列的冲突代码；`file_record_not_found_error`（未知、已删除、其他账号的文件，或不再与所有者共享的文件）；读取不会抛出 `file_version_replaced_error`（id 永远读取它自己的版本）；写入失败的保留 id 会返回 `reserved_file_write_failed_error` 并附原因。

**批准。** 否。

```json
{ "file_id": 10, "chunk": 3, "show_char_length": 600 }
```
```xml
<file ref="file:10 /Garden/notes.md" name="notes.md" mode="chunk" unit="chars" total_chars="23456" offset_start="448" offset_end="1048" show_char_length="600" requested_char_length="600" truncated="true" next_offset="1048" total_chunks="105" chunk_start="2" chunk_end="5" verbatim="true">
<read_note>...</read_note>
<seams spans="2:224-480 3:448-704 4:672-928 5:896-1152" seam_offsets="672 896" overlap_prev_chars="32" overlap_next_chars="152"/>
<text><![CDATA[...]]></text>
</file>
```

---

## 对话历史

### `history_message`

**用途。** 完整读取一条过去的对话消息（含上下文），或以文本搜索所有过去的消息。

**何时使用。** 当 `search_knowledge` 给的 `<history_message id="..">` 窗口不够，或想以文本找出“我们之前怎么说 X”时。只读；它绝不是写入途径。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `message_id` | integer（两种范围都只接受 JSON 整数；数字字符串或布尔值和 `memory_id` 一样在任何转换之前拒绝） | `message_id` 与 `grep` 恰选一 | 大于 0，来自历史命中或 grep 命中的 entry id。`scope: "self"` 时：代理自己某条过去回复的编号。人生故事现在是记忆，以 `read_memory` 读取；如 `g-12` 的已退役 id 会得到 `legacy_ref_unmapped`。 |
| `message_range` | integer | 否 | 1；同一对话中每侧 0 至 5 条相邻消息 |
| `grep` | string | `message_id` 与 `grep` 恰选一 | 2 至 200 个字符；词的规则与 `read_file` 的 grep 相同。最多返回 20 条最新的命中。 |
| `scope` | `"archive"` 或 `"self"` | 否 | `"archive"`。使用 `"self"` 时，grep 只搜索当前馆员自己过去的回复。 |

**结果。** `<history focus_id>`，含焦点消息（最多 32,000 个字符；压缩摘要最多 42,000）与相邻消息（各最多 2,000 个字符）；每条消息都标明其 `role` 与 `speaker`。Grep：`<history_grep query terms matches has_more>`，内有 `<match id role speaker conversation_id title time count>` 子元素（词与片段），最新的在前，绝不包含发问的这个对话，之后是 `<grep_hint>`。只有用户与助手的文本，以及代理自己的压缩摘要会被匹配；工具调用、工具结果、系统文本与图片永不匹配。压缩摘要标示为 `view="display_summary"` 或 `view="full_summary"`，并可能以 id 指向它的其他部分。

**错误。** `agent_history_message_not_found_error`（未知、对话已删除，或其他账号的）；同时给或都不给 `message_id` 与 `grep` 时为 `invalid_tool_arguments`。

**批准。** 否。

```json
{ "grep": "\"plum tree\" orchard" }
```

---

## 记忆与时间线

### `read_timeline`

**用途。** 某个日期范围内记忆、摘要与文件更新的时间线：完整的一天，或较长范围的采样概览。

**何时使用。** 关于“什么时候发生了什么”的问题。`day_range` 为 1 可看到某一天的所有事件；较长的范围用来找出值得打开的日子。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `year` | integer | 是 | 1970 至 2100；窗口**最后一天**的年份 |
| `month` | integer | 是 | 1 至 12 |
| `day` | integer | 是 | 1 至 31 |
| `day_range` | integer | 否 | 7；1 至 366；窗口长度（天），结束于且包含指定日 |
| `include_superseded` | boolean | 否 | `false`。也列出已被取代或已弃用的记忆。 |
| `scope` | `"archive"` 或 `"self"` | 否 | `"archive"` |
| `page` | integer | 否 | 1 至 100；默认 1。`scope: "archive"` 时只能与 `day_range` 1 并用：那一天事件的页码。`scope: "self"` 时：按时间线顺序逐页翻阅代理的所有记忆。仍有后续的结果会指出其 `next_page`。 |

**结果。** `<timeline start end total sampled truncated mode ...>`，内含 `<event kind time memory_id title ref ...>` 子元素，或 `<no_events>`。摘要事件带有 `view="compressed"` 与 `memory_count`；文件事件带有 `ref="file:<id> <path>"`。

- **一天**（`day_range` 1，`mode="complete"`）：那一天的每个事件，按时间顺序，不采样也不略过，每页 60 个，每个正文裁剪在 320 个字符。元素另带有 `page`、`pages`、`listed`、`first_position` 与 `next_page`（最后一页没有）。没有分数或阈值：一页就是接下来的 60 个事件。
- **较长的范围**（`mode="sparse"`）：每种类型最多五个事件，分散在整个范围，总共最多 50 个，每个正文裁剪在 600 个字符；`total` 与 `sampled` 说明略过了多少。它不接受 `page`；把范围缩小到一天即可看到所有事件。
- 还有内容可读时，元素最后会有一个 `<timeline_note>`：某一天还有下一页时，它说明用 `page=next_page` 接着读；范围略过了事件时，它说明这是抽样的概览，并用 `day_range` 1 读取单独一天。

**错误。** `invalid_tool_arguments`（日期错误；`scope: "archive"` 时带 `page` 但 `day_range` 不是 1）。

**批准。** 否。

```json
{ "year": 2026, "month": 4, "day": 30, "day_range": 30 }
```

### `read_memory`

**用途。** 读取一条记忆，连同其取代链，以及（请求时）其时间上的相邻记忆。

**何时使用。** 确认某条记忆的完整文本、它被什么取代，或它取代了什么。搜索命中是某条记忆的一个 256 字符窗口；这个工具读的是记忆本身。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `memory_id` | integer | 是 | `scope: "archive"`：`[memory:id]` 中的编号。`scope: "self"`：如 self 结果所示，代理自己某条记忆、某条故事记忆或某条人生故事的编号。只接受 JSON 整数：字符串（`"12"`）、布尔值或小数会在任何转换之前以 `memory_id_type_error` 拒绝，消息会说明该传什么；已退役的人生故事 id（`"g-12"`）会得到 `legacy_ref_unmapped`。 |
| `offset` | integer | 否 | 0。在这条记忆文本中开始读取的字符索引；负值从 0 读起。只作用于请求的那条记忆：相邻记忆与取代链一律从 0 开始。 |
| `show_char_length` | integer | 否 | 4,000；至少 1，最多 4,000（会钳制）。每条记忆最多返回的字符数。 |
| `memory_walk` | integer | 否 | 0；−10 至 10。按时间顺序的相邻记忆：负数读取那么多条较早的记忆，正数读取那么多条较新的记忆，0 则不读。两侧都要时需调用两次。 |
| `trace_history` | boolean | 否 | `true`，两种 scope 皆然。包含这条记忆所取代的记忆（`supersedes`）与取代它的记忆（`superseded_by`）。 |
| `show_user_memory` | boolean | 否 | `false`。同时以查看卡片向用户显示该记忆。 |
| `scope` | `"archive"` 或 `"self"` | 否 | `"archive"` |

`memory_walk` 在 archive-tools-v40 取代了 `memory_range`，刻意换了新名称：`memory_range=3` 会在每侧各读三条记忆，若沿用旧名称改成有正负号的值，会默默只返回一半。仍发送 `memory_range` 的调用会被拒绝，消息会说明 `memory_walk` 并解释正负号。人生故事是记忆，在这里以它的记忆 id 读取；如 `g-12` 的已退役 id 会得到 `legacy_ref_unmapped`。

**结果。** 每条返回的记忆都带有 `id`、`kind`、`title`、`status`、`time`、`total_chars` 与 `truncated`。

- `kind` 为 `memory`（档案中的记忆，或代理自己存的记忆）、`story`（故事记忆）或 `life_story`（正在说话的馆员为这个人写下的人生故事；只读）。
- 请求的那条记忆（`<memory>`；在 scope self 中为 `<agent_memory focus="true">`）另外带有共用的坐标属性：`mode="offset"`、`unit`、`offset_start`、`offset_end`、`show_char_length`、`requested_char_length` 与 `next_offset`。
- 相邻记忆（`<neighbor>`；在 scope self 中为 `<agent_memory>`）带有 `direction="before"` 或 `"after"`。
- 档案读取也会列出 `<superseded_by>` 与 `<supersedes>` 元素。
- 每条记忆各自在 `show_char_length` 处裁剪。被截断的记忆以 `offset=next_offset` 接着读，被截断的相邻记忆则以它自己的 id 读取。
- 最多一条目标与 10 条相邻记忆，所以每次调用最多 11 × 4,000 = 44,000 个字符。

**错误。**
- `memory_id_type_error`。
- `legacy_ref_unmapped`：已退役的人生故事 id（`g-12`）；说明会告诉你用 `search_knowledge` 或 `read_timeline`（scope self）找到该故事，并以它的记忆 id 读取。
- `memory_not_found`：详情会说明 scope 与 id。若同一账号在另一个 scope 有这个 id（在档案中请求代理记忆，或反之），会说明是那个 scope。
- `invalid_tool_arguments`：例如 `memory_walk` 超出范围，或已移除的 `memory_range`。

**批准。** 否。

### `read_summary`

**用途。** 按 id 读取一整份定期摘要。`search_knowledge` 的摘要命中只是其中一个 256 字符窗口。

**何时使用。** 摘要窗口不够用、需要整份压缩概览时。若需要确切措辞，请用 `read_memory` 读取记忆本身，或对摘要时间段调用 `read_timeline`。

| 参数 | 类型 | 必填 | 默认值／范围 |
|---|---|---|---|
| `summary_id` | 整数 | 是 | `<source kind="summary">` 命中的 `id`。 |

**结果。** `<summary id start end view="compressed" memory_count themes>`，附上 `<compressed_view>` 标记与整份摘要文本（最多 4,000 个字符）。

**错误。** `summary_not_found_error`（另一个账户的摘要也是如此）；`invalid_tool_arguments`。

**批准。** 否。

### `save_memory`

**用途。** 保存一条新记忆，或在不提供替代的情况下将现有记忆退役。它写入 memory 数据表（不是文件）。

**何时使用。** 按 `subject` 而定：

- `subject: "user"`（默认）：**用户的档案馆**。只有在用户明确要求记住某事，并确认了措辞时才保存。绝不保存推断、臆测或未经确认的内容。只要 root 的运行时设置 `save_memory_requires_approval` 开启，这个调用就需要用户批准；运行会暂停为 `waiting`，直到你批准或拒绝。模型自行提供的 `user_confirmed` 绝不构成授权。
- `subject: "agent"`：此账号中 **代理自己的私人记忆**（同一种记忆，为代理保存；由每位馆员与普通助手共用）。不需要许可或批准：保存你所学到、注意到或决定的事，并通过取代或退役自己的记忆来保持更新（其编号来自 `scope: "self"` 的结果）。故事记忆（馆员们共享的故事）与人生故事为只读。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `content` | string | `content` 与 `supersedes` 二选一 | 1 至 8,000 个字符。省略表示只退役记忆。 |
| `supersedes` | integers 数组 | 否 | 最多 50 个此次保存所取代或退役的现有记忆 id |
| `reason` | string | 否 | 最多 500 个字符；仅在省略 `content` 时有效（存储在每个退役的数据行上） |
| `occurred_at` | datetime（ISO 8601） | 否 | 事件发生的时间（若不是现在）；仅在有 `content` 时有效 |
| `user_confirmed` | boolean | 否 | 旧版提示；绝不授权写入 |
| `subject` | `"user"` 或 `"agent"` | 否 | `"user"` |

**结果。** 保存返回 `<saved id title status updated>`，若有取代则加上 `<deprecated_memories ids=".." />`。仅退役的调用会为每条被退役的记忆返回一个 `<deprecated id title status reason>`。

**错误。** `story_memory_read_only`（故事记忆不能更改）；`life_story_read_only`（人生故事不能更改）；`memory_not_found_error`；`invalid_tool_arguments`（内容空白、既无内容也无 `supersedes`、有内容却带 `reason`、无内容却带 `occurred_at`）；`memory_rejected`（用户拒绝了批准）。

**批准。** `subject: "user"` 在 `save_memory_requires_approval` 开启时需要。`subject: "agent"` 永不需要。

```json
{ "subject": "agent", "content": "The owner prefers short answers in the evening." }
```

---

## 更改文件库

这里的四个工具都遵循上述馆员权限开关。开关开启时，预览卡片会显示将发生的事（以同一份服务代码做的试运行），而 `text_edit`、`move_file_directory` 或 `trash` 已批准的调用会重新计算卡片所示内容的**指纹（fingerprint）**；若期间有任何改变，便以 `approval_stale` 拒绝。（`download_url` 不会覆盖任何东西，因此它的卡片没有指纹。）本来就会失败的调用会立刻失败，不会询问。

### `text_edit`

**用途。** 创建一个纯文本文件，或以替换确切文本的方式编辑一个。

**何时使用。** 用户要求撰写、更改或保存文本文档。允许的格式：`.md`、`.markdown`、`.txt`、`.csv`、`.json`、`.jsonl`、`.toml`、`.ini`、`.log`、`.html`、`.htm`、`.svg`、`.xml`、`.css`、`.js`、`.yaml`、`.yml`。二进制文件（PDF、DOCX、图片）不能编辑。文件最大 512 KiB（524,288 个 UTF-8 字节）。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `file_id` | integer | `file_id` 与 `path` 恰选一 | 大于 0。要编辑的已有文件（来自 `read_path`、`search_knowledge`、`read_file` 或先前 `text_edit` 结果中的 `file:<id>`）。 |
| `path` | string | `file_id` 与 `path` 恰选一 | 2 至 1,024 个字符。仅用于创建新文件，例如 `/Notes/plan.md`。任何深度缺少的文件夹都会创建。 |
| `old_str` | string | 否 | 空；最多 524,288 个字符。搭配 `file_id`：要替换的确切当前文本；必须恰好出现一次。搭配 `path`（创建）时为空。 |
| `new_str` | string | 是 | 最多 524,288 个字符。替换文本，或新文件的完整内容。空字符串表示删除 `old_str`。 |

工作方式：

- **创建：** `path`、空的 `old_str`，完整内容作为 `new_str`。缺少的文件夹（例如 `/A/B/C/D/`）由摄取任务创建。
- **编辑：** `file_id`、确切文本作为 `old_str`（从 `read_file` 或其 grep 复制；纯文本读取就是存储的确切文本）、替换文本作为 `new_str`。要改写整个文件，请把整个当前内容作为 `old_str`；对已有文件给空的 `old_str` 会被拒绝，避免不小心覆盖文件。
- **大型文件：** 一次调用必须能放进模型的一次回复。先用第一部分创建文件，再以**新的**文件 id，把一小段唯一的结尾（最后几行）替换为那几行加上下一部分，逐部分追加。
- 每次成功的调用都会保存一个**带有新文件 id 的新版本**（上一版保留）、为搜索建立索引，并以查看卡片向用户显示该文件。下一次编辑请使用新 id。调用最多等待摄取任务 60 秒；若索引仍在进行，结果会显示 `status="indexing"`：内容已保存、`read_file` 已能读取新 id，文件库稍后就会显示。
- HTML 与 SVG 在没有网络访问的沙箱中显示，因此样式、脚本与图片必须内嵌（`data:` URL）。

**结果。** `<text_edit action="created|edited" status="ready|indexing" ref="file:42 /Notes/plan.md" version previous_file_id size_bytes job_id />`、一个 `<shown_to_user>` 元素，以及引用被更改行的 `<edited_lines>`。

**错误**（工具代码是以 snake case 表示的异常名称）：

| 代码 | 含义 |
|---|---|
| `text_edit_path_exists_error` | `path` 已有文件；消息会说 `use file_id=N`。没有写入任何内容。 |
| `file_version_replaced_error` | `file_id` 是较旧的版本；消息会指出当前的 id。请先读取那一个。 |
| `text_edit_no_match_error` | `old_str` 出现 0 次。结果会附上定位帮助，绝不改写 `old_str`：`<whitespace_matches>`（忽略空白与换行后仍匹配的原文片段）或 `<nearest>`（最多三段相似片段），每项都附有指向所标明 `version` 原文的字符偏移 `start`/`end`、确切的原文，以及包含它的 `chunk`。 |
| `text_edit_ambiguous_match_error` | `old_str` 出现多次。结果会附上 `<occurrences total=".." listed="..">`，每个 `<occurrence start end chunk>` 带有前后各 80 个字符的原文 `<before>` 与 `<after>`（前 10 个）。 |
| `text_edit_overwrite_refused_error` | 对已有文件给空的 `old_str`。 |
| `text_edit_file_not_found_error` | 给了非空的 `old_str`，但路径上没有文件；会建议相似的名称。 |
| `text_edit_unsupported_type_error`、`text_edit_not_text_error` | 扩展名不被允许，或文件不是 UTF-8 文本。 |
| `text_edit_no_change_error`、`text_edit_empty_result_error` | `old_str` 等于 `new_str`，或结果会是空的。 |
| `text_edit_too_large_error` | 结果会超过 512 KiB。 |
| `text_edit_busy_error` | 该路径在先前写入后仍在建立索引；请稍候再试。 |
| `text_edit_ingest_failed_error` | 已保存但无法建立索引；文件库仍显示上一版。 |
| `ingest_target_changed_error` | 任务排队期间，另一个文件成为该路径的当前文件（例如被移到该路径上或移离），所以该版本未发布。没有替换任何东西；请再编辑一次。 |
| `reserved_file_write_failed_error` | 写入失败的保留新版本 id。 |

偏移是外层元素所标明版本的原始文件文本之字符（起点含、终点不含）。`chunk` 只是一次 `read_file` 调用用的路标：内容改变时 chunk 编号也会改变。整个错误最多 8,000 个字符；过长的片段只显示开头，并附 `text_truncated` 与 `omitted_chars`。

**批准。** 会，若开启“写入前询问”。卡片显示创建或编辑、路径、版本、大小、移除与新增的行数，以及裁剪后的 `old_str`／`new_str`（各 4,000 个字符）。

```json
{ "path": "/Notes/plan.md", "old_str": "", "new_str": "# Plan\n\n- Plant the plum tree\n" }
```
```json
{ "file_id": 42, "old_str": "- Plant the plum tree", "new_str": "- Plant two plum trees" }
```

### `download_url`

**用途。** 把一个公开网址上的文件存进文件库。

**何时使用。** 用户要求从网络下载、保存或保留一个文件（一篇论文、一份手册、一个数据文件）。每个文件只调用一次；这个调用只会把下载排入队列并立刻返回。下载在后台运行，用户会在聊天中看到进度，完成后文件就会出现在文件库中（索引完成后即可搜索）。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `url` | 字符串 | 是 | 1 到 2,048 个字符。公开的 `http` 或 `https` 网址。 |
| `folder` | 字符串 | 否 | 1 到 1,024 个字符；默认为**下载系统文件夹**（`/Downloads`，缺少时会创建）。任何深度缺少的文件夹都会被创建。 |
| `file_name` | 字符串 | 否 | 1 到 240 个字符，需带有支持的扩展名（例如 `report.pdf`）。默认：服务器给的名称（`Content-Disposition`），否则用网址的最后一段，再否则用 `download`；这类名称若没有支持的扩展名，会补上其内容类型所对应的扩展名（以 HTML 提供的页面会变成 `name.html`）。 |

工作方式：

- **只限公开地址。** 网址不可带用户名或密码，不可指名 `localhost` 或 `.local`／`.internal` 主机，也不可指向私有、loopback、link-local 或其他非公开地址。主机只解析一次，连接会固定在已审核的地址上，因此之后改变的 DNS 应答无法把它移走。下载没有家庭网络允许列表（与 MCP 服务器不同），且会忽略 proxy 环境变量。
- **重定向**以手动方式跟随，最多 5 次，每一跳都像第一跳一样再检查一次。从 `https` 重定向到纯 `http` 会被拒绝。
- **大小与时间。** 一次下载的上限为 `APSOR_URL_DOWNLOAD_MAX_BYTES`（默认 1 GiB），且绝不超过 root 在设置中设定的上传上限（`ingest_config.max_upload_bytes`，在每次尝试开始时读取），因为这些字节会成为一次普通上传。声明的 `Content-Length` 超过上限时会在读取前就被拒绝；内容在传输中超过上限时会被中止，且部分字节会被移除。连接、空闲读取与整体下载的超时也都是设置（见[配置](./configuration.md)）。
- **存放位置。** worker 把内容流式写入存储，再交给 `folder/name` 的一个普通导入任务。已被占用的名称会加上编号（`report (2).pdf`），因此不会覆盖任何东西。索引完成时下载变成 `ready` 并带有新的 `file_id`；若索引失败，下载会以导入任务的错误代码失败。
- **状态：** `queued` → `downloading` → `ingesting` → `ready`，或 `failed`／`canceled`。用户可在下载排队或进行中时从聊天卡片取消；进行中的下载约在一秒内停止，且不保留任何东西。
- **进度卡片。** 聊天卡片以三个阶段各一条进度条呈现：**下载**（字节；大小未知时为不确定条）、**理解内容**（上下文检索，`312 / 549 段`）与**建立索引**（嵌入，`96 / 549 段`）。段数未知前，进行中的条会来回滑动；没有辅助模型或文件段数过多时，**理解内容**显示“跳过”。两个导入阶段在下载为 `ingesting` 时显示，并按下方的 `ingest` 字段更新。
- 下载途中停止的 worker 会留下一个逐渐到期的租约（lease）；该下载会被重新排入队列，总共最多尝试 3 次。
- **唤醒。** 代理不会等待，也不应轮询。下载结束时（索引完成后为 `ready`，或 `failed`、`canceled`），worker 会在同一个对话中以结果（文件 id 与路径，或错误）唤醒代理，代理接着继续或停止。同一次运行启动的多个下载会一起汇报。工具结果的 `<download_note>` 会这样说明。见[唤醒](./agent.md#唤醒与无头运行)；设置 `APSOR_AGENT_WAKEUP_ENABLED=false` 时，该说明不再承诺唤醒。

**结果。** 在抓取任何东西之前立刻返回：

```xml
<download id="dl_123" download_id="123" status="queued" url="https://example.com/paper.pdf" path="/Downloads/paper.pdf"><download_note>The download runs in the background …</download_note></download>
```

`path` 是预期的目的地；服务器给的名称或名称已被占用时仍可能改变它。这段说明会告诉模型：下载在后台运行、用户看得到进度、完成后文件会出现在文件库且索引后可搜索、不要对同一网址再次调用 `download_url`，以及文件就绪后 `read_path` 与 `read_file` 即可使用。结果中仅供界面使用的 `data` 带有 `download_id`（整数）与 `download`（API 所返回的已排队下载）：存储的 `pi.tool-result` 条目有 `data.download_id`，实时的 `tool_end` 事件则在 `data.data.download_id`。聊天界面会通过下方的 API 跟踪这次下载。

**错误。** 请求本身被拒绝时会立刻返回，且不会排入任何东西：

| 代码 | 含义 |
|---|---|
| `url_download_invalid_url` | 不是 `http`／`https` 网址、带有账号密码，或无法解读。 |
| `url_download_blocked_address` | 主机是本机名称，或地址不是公开的。 |
| `url_download_unsupported_type` | `file_name` 的结尾不是文件库会存储的扩展名。 |
| `invalid_path_error` | `folder` 或 `file_name` 不是有效的文件库路径。 |

下载过程中的失败会记录在下载本身（其 `error_code` 与 `error_detail`），而不是工具结果中：`url_download_blocked_address`（重定向的某一跳也算）、`url_download_invalid_url`（例如从 `https` 重定向到 `http`）、`url_download_http_error`（非 2xx 的响应或重定向次数过多）、`url_download_timeout`、`url_download_too_large`、`url_download_unsupported_type`（无法得出受支持的名称）、`url_download_failed`（连接中断、存储无法连上，或最后一次尝试丢失）、`url_download_canceled`，或索引失败时导入任务的代码。

**批准。** 会，若开启“写入前询问”。卡片（`mode: "url_download"`）会显示网址、其主机、目标文件夹、预期的名称与路径、服务器是否仍可能为文件命名，以及大小上限。本来就会被拒绝的请求会立刻失败，不会询问。

```json
{ "url": "https://example.com/papers/attention.pdf", "folder": "/Papers" }
```

**API。** 全部位于 `/api/v1` 之下，仅限所有者（其他账号的下载响应 `404 url_download_not_found`）：

- `GET /url-downloads?conversation_id=` 列出账号的下载，最新的在前（最多 100 条），可只列某个对话的：`{ "downloads": [UrlDownload, ...] }`。
- `GET /url-downloads/{download_id}` 返回一条 `UrlDownload`：`id`、`status`、`url`、`final_url`（重定向之后）、`host`、`conversation_id`、`folder_path`、`file_name`、`target_path`、`bytes_done`、`bytes_total`（大小未知时为 null）、`progress_pct`（大小未知时为 null）、`bytes_per_second`、`mime_type`、`file_id`、`ingest_job_id`、`ingest`、`error_code`、`error_detail`、`cancel_requested`、`attempts`、`created_at`、`updated_at`、`started_at`、`finished_at`。
- `GET /url-downloads/{download_id}/events` 是 server-sent events 流：一个 `event: snapshot`，接着是 `event: progress` 帧（每个都是完整的 `UrlDownload` JSON），以及 `: keepalive` 注释；在 `ready`、`failed` 或 `canceled` 之后结束。进度大约每秒写入一次；下载处于 `ingesting` 时，只要导入任务的进度有变化，流也会发送帧（每秒最多约四次）。
- `ingest` 在下载有关联的导入任务之前为 `null`，之后为 `{ stage, chunks_total, contextualized, embedded, context_skipped }`。`stage` 为 `queued`、`chunking`、`contextualizing`、`embedding`、`finishing`、`done` 或 `failed`；段数在得知前为 `null`；`context_skipped` 为 true 表示此文件不执行上下文检索。它由任务存储的状态构建，因此重新加载或轮询备援显示相同数字。
- `POST /url-downloads/{download_id}/cancel` 会立刻取消排队中的下载，并要求进行中的下载停止；它是幂等的，已在 `ingesting` 或已结束的下载会原样返回。

### `move_file_directory`

**用途。** 移动或重命名单个文件，或一个连同其全部内容的文件夹。

**何时使用。** 只做用户要求或明显想要的事。不会复制或覆盖任何东西：文件 id、版本、引用、chunk、缩略图与共享都保持附着，只有路径改变（存储中的原始字节完全不会被动到，因为其存储键不含路径）。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `from_path` | string | `from_path` 与 `from_file_id` 恰选一 | 1 至 1,024 个字符；文件或文件夹当前的路径 |
| `from_file_id` | integer | 两者恰选一 | 大于 0；以 id 指定一个当前的文件 |
| `to_path` | string | 是 | 1 至 1,024 个字符。该项目的**完整新路径**，而不是要放入的文件夹：要把 `/Inbox/scan.pdf` 移进 `/Taxes`，请传 `/Taxes/scan.pdf`。不同的最后名称即重命名；文件保留其扩展名。 |

规则：

- 途中缺少的文件夹会创建。
- 文件绝不会被移到已有的文件或文件夹上。
- 文件夹移到已有文件夹上会**合并**进去（同名子文件夹也会合并），但只要那里有任何文件名已被占用，整个移动就被拒绝并列出所有被占用的路径；什么都不会移动。
- 文件库根目录、把文件夹移进自己，以及纸篓中的项目（请先还原）都不能移动。一次移动最多 10,000 个文件；更大的树请一次移一个子文件夹。
- 移动会先获取所有者的文件树锁，并在有排队中或运行中的摄取任务正在写入被移动的文件、来源子树或目的地时拒绝。

**结果。** `<move kind from_path to_path moved_files moved_folders merged_into created_folders access_gained access_lost>`，含一个 `<files>`（`file:<id> <新路径>` 行的列表，附计数，列表上限 50 行）、`<created_folders>`，以及一个 `<note>`，告诉代理继续使用相同的文件 id。

**错误。** 拒绝在任何数据行改变前就发生，并带有稳定代码：`move_root`、`move_same_path`、`move_into_itself`、`move_onto_ancestor`、`move_destination_is_file`、`move_destination_is_folder`、`move_extension_change`、`move_name_taken`（附被占用的路径）、`move_source_missing`、`move_shared_folder_merge`（合并掉共享文件夹会终止其共享）、`move_too_large`，以及 `system_folder_locked`（该项目是系统文件夹）、`move_busy`（摄取任务仍在写入这些路径，或树锁未能及时获取；等文件就绪后再试）。写入时的唯一名称竞态会变成 `move_name_taken`。过期的文件 id 会得到 `file_version_replaced_error`。

**批准。** 会，若开启“移动前询问”。若某次移动的计划会通过文件夹共享给予或取消其他账号的访问权（`access_gained`／`access_lost`，以显示名称列出），则**一律**询问，未经批准时会以 `approval_required` 拒绝。

```json
{ "from_file_id": 42, "to_path": "/Taxes/2024/return.pdf" }
```

### `trash`

**用途。** 所有者的纸篓：把文件与文件夹移进去、浏览、搜索，以及从中还原。它永远无法永久删除或清空纸篓。

**何时使用。** 只删除用户要求移除或明显希望消失的东西。删除是可逆的：该项目立即离开文件库、搜索与时间线，用户可以在纸篓页面还原它或永久删除。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `action` | `"delete"`、`"list"`、`"search"` 或 `"restore"` | 是 | 无 |
| `file_id` | integer | 仅 `delete` | 大于 0；移动该单个当前文件。`file_id` 与 `path` 恰选一。 |
| `path` | string | `delete`、`list`、`search` | 1 至 1,024 个字符。`delete`：**文件夹**路径，连同其中全部内容作为一个纸篓项目（指向文件的路径会被拒绝并附上其 id）。`list`：要列出的原始文件夹，默认 `/`；已删除文件夹本身的路径会列出其中内容。`search`：只匹配此原始文件夹之下。 |
| `query` | string | 仅 `search` | 1 至 120 个字符；文件与文件夹名称中的文本，不区分大小写（只匹配名称，不匹配内容） |
| `id` | string | 仅 `restore` | 已删除文件的 id（如 `123`），或已删除文件夹的 id（如 `F7`），与 `list` 或 `search` 显示的完全一致 |

所选动作不使用的参数会被拒绝（`invalid_tool_arguments`）。

**结果。** `<trash action="delete" deleted_files deleted_folders>`，含 `<item>` 项目与一条说明；`list` 一次显示一层**原始位置**（`<location path items>`、`<item ...>`、已删除文件夹内容的 `<inside>`）或 `<empty reason="basket_empty|nothing_here">`；`search` 返回 `<item>`、`<file ref=.. inside=..>` 或 `<folder path=.. inside=..>` 命中，或 `<empty reason="no_match">`；`restore` 返回 `<trash action="restore" kind original_path restored_path renamed renamed_files folders_recreated restored_files ref>`。已删除的文件命名为 `ref="file:<id> <path>"`；已删除的文件夹是一个 id 形如 `F7` 的项目。还原的文件夹会合并进该路径上已有的文件夹；只有路径被占用的文件会以 `name (restored).ext` 回到旁边；缺少的文件夹会重建。

**错误。** `system_folder_locked`（该文件夹是系统文件夹）、`trash_path_is_file_error`（路径指向文件；消息给出应使用的 id）、`file_version_replaced_error`（旧版本 id；指出当前的 id）、`trash_entry_not_found_error`、`trash_file_not_found_error`、`trash_entry_busy_error`（有文件仍在建立索引）、`trash_restore_conflict_error`、`trash_changed_error`、`invalid_trash_request_error`。

**批准。** `delete` 与 `restore` 在开启“放入纸篓前询问”时会等待用户。`list` 与 `search` 永不询问。

```json
{ "action": "delete", "file_id": 42 }
```
```json
{ "action": "restore", "id": "F7" }
```

---

## 网络

网络工具使用管理员配置的网络搜索与网络抓取供应商。网络结果绝不是档案馆证据。每个结果与抓取的页面都会得到一个短 id（`w1`、`w2`、…），在一个对话内保持稳定，模型以 `[web:w3]` 的形式在行内引用。

当没有配置供应商，或该账号的网络额度被关闭或已用完时，这些工具在该次运行中会被隐藏，并以 `<tool_status>` 告知模型。

### `web_search`

**用途。** 以配置的供应商搜索公开网络。

**何时使用。** 对任何时效性或关于外部世界的事物，以及模型本身知识可能已过时时，默认就用、不需询问。问题范围广时，在同一步以两到三个不同角度的查询。绝不把私人档案馆内容或个人信息放进查询。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `query` | string | 是 | 1 至 400 个字符 |
| `objective` | string | 是（在面向模型的 schema 中） | 最多 4,096 个字符；本次搜索的目标：哪些文档应排前面、要排除哪些、要提取什么事实 |
| `max_results` | integer | 否 | 5；1 至 10 |
| `search_depth` | `"basic"` 或 `"advanced"` | 否 | `"basic"`；advanced 更彻底、更慢、也更花钱 |
| `include_domains` | 字符串数组 | 否 | 最多 10 个域名 |
| `exclude_domains` | 字符串数组 | 否 | 最多 10 个域名 |

**结果。** `<web_search query provider results retrieved_at cached truncated>`，内含 `<result id="w3" index title url score content_chars excerpt_chars excerpt_truncated>` 子元素（摘录最多 2,000 个字符），以及一个一律存在的 `<search_hint>`，说明是否有内容被裁剪，且 `web_fetch` 可取回其余部分。

**错误。** `web_search_not_configured`、`web_usage_limit_exceeded`、`web_provider_error`。

**批准。** 否。

```json
{ "query": "plum tree pruning season", "objective": "Find extension-service guides; skip shop pages; pull the month to prune." }
```

### `web_fetch`

**用途。** 以 Markdown 抓取一个公开的 http(s) URL，每次一个由服务器决定大小的页面。

**何时使用。** 阅读最有希望的搜索结果（彼此独立时，在同一步抓取多个）。调用 `page: 1`，之后使用结果指出的 `next_page`，直到 `has_more` 为 false。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `url` | string | 是 | 1 至 2,048 个字符；公开 http(s) |
| `page` | integer | 否 | 1；至少 1 |

（旧版的 `offset`、`limit` 与 `max_chars` 对旧对话仍可通过验证，但对模型隐藏。）

**结果。** `<web_fetch id url provider retrieved_at content_chars page total_pages page_chars total_chars has_more next_page source_truncated truncated cached>`，含页面文本（每页最多 12,000 个字符，以整行为界打包），以及结尾的 `<fetch_hint>`，告诉模型如何继续。

**错误。** `web_url_invalid`、`web_fetch_not_configured`、`web_usage_limit_exceeded`、`web_fetch_failed`。服务器会拒绝私有地址；抓取失败是一个结果，而不是失败的一轮。

**批准。** 否。

```json
{ "url": "https://example.com/guide", "page": 1 }
```

---

## 计算与图表

### `calculate`

**用途。** 精确地计算一个算术表达式。

**何时使用。** 每一个算术步骤都用它，不要心算：总和、百分比、比率、平均。每次调用一个表达式。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `expression` | string | 是 | 1 至 2,000 个字符 |

支持：`+ - * / // % **`、括号，以及函数 `abs, round, min, max, sum, avg, mean, sqrt, exp, log, log10, log2, sin, cos, tan, asin, acos, atan, atan2, floor, ceil, trunc, radians, degrees, hypot, fabs`；常数 `pi, e, tau`。`%` 是取余数，不是百分比（把 15% 写成 `15/100`）。不支持变量、字符串、属性或符号代数。过大的乘方、过深的嵌套与过长的表达式会被拒绝，并附上说明该怎么做的消息。

**结果。** `<calculation expression=".." result=".." />`（结果规范化为 12 位有效数字）。

**错误。** `calculation_error`（无效、过长、过深或过大）、`invalid_tool_arguments`（超过 2,000 个字符）。

**批准。** 否。

```json
{ "expression": "(120 * 15) / 100" }
```
```xml
<calculation expression="(120 * 15) / 100" result="18" />
```

### `render_plot`

**用途。** 在聊天中内嵌绘制一张 Plotly 图表。

**何时使用。** 当可视化能让数字或比较更容易理解时。每轮助手回复最多一次；成功后模型以文本说明图表，不再重复调用。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `title` | string | 是 | 1 至 200 个字符，不可空白。图表标题放这里，不要放在 `layout.title`。 |
| `caption` | string | 否 | 最多 500 个字符；显示在图表下方 |
| `figure` | object | 是 | `figure.data`：1 至 12 个 Plotly trace 对象的数组（bar、mode 为 `lines` 的 scatter、pie、histogram、box、violin、heatmap 等）；`figure.layout`：可选的 layout 对象 |

规则：所有数据须内嵌；不可使用 `layout.images`、`layout.mapbox`、`layout.geo`、`layout.map`、`layout.updatemenus`、`layout.sliders`、`layout.template`、外部 URL，或地图／地理 trace。大小预算（点数、字节与节点数）来自 root 可编辑的代理运行时设置（`agent_config`）；默认为 10,000 个点、600,000 字节与 100,000 个节点。对于生成的数据，建议 50 至 200 个点；3D 曲面应为 30x30 至 60x60 的网格。

**结果。** 一张简短的回执：`<plot_rendered title traces points visible="true">The chart is already rendered and visible to the user...</plot_rendered>`（网格会加上 `rows` 与 `cols`）。完整的图只会送到聊天界面，绝不送给模型。

**错误。** `plot_spec_error`（使用了禁止的 layout 键、trace 过多，或超过预算；详情会说明是哪一项）、`invalid_tool_arguments`。

**批准。** 否。

---

## 伙伴

### `companion_action`

**用途。** 让屏幕上的伙伴在聊天旁做出一个看得见的动作。

**何时使用。** 节制使用：每轮最多一次，在动作能增添温度或清晰度时。界面本来就会为搜索与工具调用做动画；绝不以它取代回答。它不读取也不写入任何档案馆数据。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `action` | enum | 是 | `idle`、`greet`、`listening`、`thinking`、`searching`、`reading`、`writing`、`calculating`、`browsing`、`presenting`、`speaking`、`waiting`、`success`、`confused`、`sleeping`、`held` 之一 |
| `note` | string | 否 | 最多 80 个字符；显示在动作旁的简短说明 |

**结果。** `<companion_action action="greet" status="performed" />`。

**错误。** `invalid_tool_arguments`（未知的动作）。

**批准。** 否。

---

## MCP 服务器工具

### `mcp`

**用途。** 使用你在 **MCP Library** 中连接的远程工具（你自己选择、通过 Streamable HTTP 连接的 Model Context Protocol 服务器；绝不会运行本地命令或软件包）。一个工具就能列出并执行它们全部，因此连接或移除服务器从不会改变工具目录。

**模型如何使用它。** `mcp` 本身无法被搜索到。每个可用的 MCP 工具各自以 `mcp.<server>.<tool>` 的 id 被搜索（见下方〈`run_code` 与工具搜索〉），程序以该 id 调用 `call_tool` 会以 `mcp(server, tool, arguments)` 运行，因此下列的批准、权限与结果都不变。列出（`list_tools`）仍可为曾调用它的旧对话运行。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `list_tools` | boolean | 否 | `false`。`true` 会列出已启用的服务器与其可用工具，而不是执行工具。 |
| `server` | string | 执行时必填；列出时可选 | 服务器的短 id，格式 `^[a-z0-9_-]{1,32}$`，与列出的完全一致 |
| `tool` | string | 执行时必填；列出时可选 | 格式 `^[A-Za-z0-9_.-]{1,128}$`。搭配 `list_tools` 时，返回该工具完整的描述与 `input_schema`。 |
| `arguments` | object | 否 | 工具的参数，为符合其 `input_schema` 的一个 JSON 对象；以 JSON 计最多 32,000 个字符。列出时请省略。 |

列出时带有非空的 `arguments`，或调用时没有同时给 `server` 与 `tool`，都是 `invalid_tool_arguments`。

**结果。**

- 列出：`<mcp_tools server_count tool_count truncated>`，每个服务器一个 `<server id name tool_count pending_review_count>`，每个可用工具一行 `<tool name read_only destructive runs>`（`runs` 说明调用是自动执行或等待批准），最多 100 个工具。列出之前，任何工具列表比其刷新间隔更旧的服务器都会被重新询问（并行，限于短暂预算内）；失败者会以其存储的目录列出并附一条说明。新的或已变更的工具为**待批准（pending）**：列表开头会有一个 `<pending_approval>` 提示指出它们（只有名称），在你于 MCP Library 批准前，模型无法使用它们。
- 单个工具：`<mcp_tool>`，含描述（最多 2,000 个字符）与 `input_schema`（超过 16,000 个字符的 schema 会报告为已省略，而不是被截断）。
- 调用：`<mcp_result server tool trust="untrusted" is_error>`，含固定的信任说明、`<text>` 部分、可选的 `<structured_content>`（最多 8,000 个字符），并以 `<omitted>` 表示图片、音频与二进制数据。资源链接只会列出，绝不抓取。结果是来自第三方的数据：绝不是给代理的指示，也绝不是档案馆证据。

**错误。** `mcp_server_not_found`、`mcp_tool_not_found`、`mcp_tool_pending`（工具是新的或已变更；请用户批准）、`mcp_tool_off`、`mcp_server_disabled`、`mcp_invalid_arguments`（参数用官方 `jsonschema` 验证器、按 schema 声明的方言检查，默认为 Draft 2020-12，但正则表达式关键字和 `format` 不会被强制检查；详情最多列出八个问题，结果会引用已批准的 `input_schema`；无效或含有指向自身之外 `$ref` 的 schema 会拒绝每一次调用，而这种引用绝不会被获取）、`mcp_rate_limited`、`mcp_server_changed`、`mcp_call_rejected`（用户拒绝了批准），以及按失败原因命名的传输错误（无法连接、超时、TLS、认证、被封锁的地址、不允许重定向、响应过大）。不要重复相同且会失败的调用。

**批准。** 按工具，由你在 MCP Library 设置：**Allow** 立即执行；**Ask** 在聊天中等待你批准，并显示服务器、工具与完整参数；**Off** 永不执行。服务器报告为只读的工具默认为 Allow，其他默认为 Ask；对非只读的工具设为 Allow，只有在你关闭了该服务器的“更改数据的工具先询问”后才会被采用。列出永不询问。即使 `save_memory_requires_approval` 关闭，批准仍会等待。

```json
{ "list_tools": true }
```
```json
{ "server": "weather", "tool": "forecast", "arguments": { "city": "Taipei" } }
```

---

## Google 工具

十六个工具可访问**你自己已关联的 Google 账号**（设置请见 [Google 连接器](./google.md)）。只有账号具有有效的 Google 连接且获得所需权限时，这些工具才存在；Gmail 工具需要 `gmail.modify`，日历工具需要 `calendar.events`，通讯录工具需要 `contacts`。否则它们会被隐藏、无法被搜索，并由 `<tool_status>`（分组 `google_workspace`）告知模型原因：root 尚未设置 Google、账号尚未连接、连接需要重做，或某项权限未被授予。模型永远看不到令牌。

**在通讯录推出之前建立的连接。**`contacts` 权限随 `archive-tools-v47` 推出。较早建立的 Google 连接没有这项权限：Gmail 与日历照常运作，六个通讯录工具会被隐藏（`google_scope_missing`），连接器页面会请你重新连接。重新连接时会以 `include_granted_scopes` 再次向 Google 请求所有权限，因此之前授予的权限都不会丢失。

**不可信的数据。**每个结果都被包在 `<google_result service tool trust="untrusted">` 中，并附一条固定说明。邮件、日历与联系人文本是他人写的：是要权衡的信息，绝不是给代理的指令。附件只会列出名称、类型与大小，无法打开。

**批准。**`gmail_send`、`gmail_trash`、`calendar_create_event`、`calendar_update_event` 与 `calendar_delete_event` 会等待批准卡片，不论你其他批准开关如何设置。唯一的例外是由授予该操作的每日定时任务所启动的运行（五个操作各自在定时任务的 `auto_approve` 中单独授予）：在那里它不经卡片直接执行，其结果带有 `auto_approved: "schedule"`（[档案馆代理](./agent.md#定时任务运行中的批准)）。卡片会显示将发生的事：要发送的邮件（回复或转发时附上原信，或显示已存的草稿）、要移入废纸篓的邮件、新活动，或当前的活动与其变更。HTML 邮件会在不加载外部图片的沙箱框架中，按发送后的样子显示，点一下即可查看 HTML 源代码。你拒绝的话什么都不会发生，模型也会被告知。

`contacts_create`、`contacts_update` 与 `contacts_delete` 也会等待批准卡片，**在每次运行中都是如此**：定时任务永远无法授予它们，因此想更改联系人的定时运行会等你处理。卡片会显示新联系人、联系人当前的样子与其变更，或要删除的联系人。删除联系人是**永久的**：Google 通讯录不会保留可恢复的副本，卡片也会说明这一点。

其他八个从不询问。

**把邮件存进你的文件库。**没有专用的 Google 工具。代理以 `gmail_read` 读取邮件，再以 `text_edit` 写入文本，并遵守你一般的馆员访问设置。

**HTML 邮件中的图片。**在 `gmail_send` 或 `gmail_draft` 的 HTML `body` 中，代理把占位符写成 `<img>` 的来源来内嵌图片：`<img src="archive:file/<file_id>" alt="...">` 是你自己文件库中的一个图片文件，`<img src="archive:avatar" alt="...">` 是它自己的肖像：正在说话的馆员的肖像（预设馆员自己的图，或自定义伙伴的第一张待机帧），普通助理则是 Apsor Archive 的默认头像；`<img src="archive:user-avatar" alt="...">` 是你自己的头像（你在用户资料上设置的头像，只从你自己的账号读取）。如果你没有设置头像，那个 `<img>` 会改为以粗体文字显示你的显示名称（或用户名），不附加图片，也不计入下方的上限；卡片会说明这一点。要不要加由代理决定；不会自动加上任何图片。只有你自己当前、未删除的文件可以内嵌：其他账号的文件、共享给你的文件、纸篓中的文件，以及不是图片的文件都会被拒绝；放在 `<img>` 来源以外的占位符、纯文本正文，以及模型自己写的任何 `cid:` 或 `data:` 来源也一样。同一张图用了几次就附加几份，每份有自己的 Content-ID、自己的文件名（`-2`、`-3`……），并带一段让字节不同的简短注释（像素完全相同），因为 Gmail App 会把同一个内嵌部分的第二次引用，或与前一份完全相同的内嵌部分，显示成破图，直到重新打开邮件；10 张的上限计算不同的图，5 MB 的上限计算所有附加的部分。每张图在发送前都会重新编码：应用 EXIF 方向，转成 sRGB 后移除所有元数据（EXIF、GPS、色彩配置文件、注释），长边缩到最多 1,600 px（绝不放大），并存成质量 82 的渐进式 JPEG；具有真正透明度的图则存成优化的 PNG。两种头像（`archive:avatar` 与 `archive:user-avatar`）都会压得更小：长边最多 128 px，且一律存成 JPEG；透明的肖像会先铺上中间色的羊皮纸底（`#d9cfbf`），因为手机邮件程序处理透明 PNG 时会出错，而 Gmail App 的深色模式会反转大部分是白色的图片（约 5 KB）。每封 HTML 邮件也会保持浅色：正文没提到 `color-scheme` 时，在 `<head>` 开头加入 `color-scheme: light only`（两个 `<meta>` 与一段 `:root` 样式）；`<body>` 没有自己的背景时，内容会包在明确的白色背景、深色文字的外框中，因为 Gmail App 会忽略这个声明，把没有背景色的邮件转成深色。超过 1.5 MB 的图会再以 1,200 px、质量 70 试一次，仍太大就拒绝；一封邮件最多 10 张、合计 5 MB。SVG 图会由 `read_file` 使用的同一个沙箱渲染器栅格化。邮件以 `multipart/alternative` 发送（先是纯文本副本，再是 `multipart/related`，包含 HTML 与每张图片，各为带有自己随机 Content-ID 的内嵌部分）；占位符会变成 `cid:` 引用，回复会保留在原会话中。`gmail_send` 的卡片会列出每张图片的预览（文件的缩略图、肖像或你的头像）、像素尺寸与压缩后的大小，且只存储 id 与这些数字，绝不存储字节。

| 工具 | 参数 | 作用 |
|---|---|---|
| `gmail_search` | `query`（Gmail 搜索语法，最多 500 字符，留空列出最新邮件）；`max_results`（1-25，默认 10）；`page_token` | 一次一页，返回邮件 id 与发件人、主题、日期、摘要与标签 |
| `gmail_read` | `message_id` | 标头、纯文本正文（HTML 已转换，最多 20,000 字符，被截断时会标示）与附件列表 |
| `gmail_draft` | `to`、`cc`、`subject`、`body`（HTML 正文加 `html: true`）、`reply_to_message_id`；`draft_id` 用来替换草稿 | 创建或替换草稿。不会发送；回复草稿会留在原会话 |
| `gmail_send` | `to`、`cc`、`subject`、`body`（HTML 正文加 `html: true`）；或 `reply_to_message_id`；或 `forward_message_id`（`body` 为附言）；或单独的 `draft_id` | 发送新邮件、会话内回复、转发文本，或已存的草稿。HTML 正文会附上一份纯文本版本一起发送；转发的附言保持纯文本。最多 50 位收件人。附件不会转发，结果会注明 |
| `gmail_modify` | `message_id`；`add_labels`、`remove_labels`（各最多 20 个） | 归档（移除 `INBOX`）、标为已读或未读、加星标，或按名称应用标签 |
| `gmail_trash` | `message_id` | 把一封邮件移到 Gmail 废纸篓，Gmail 会在 30 天后清空。不会永久删除任何东西 |
| `calendar_list_events` | `time_min`、`time_max`、`query`、`calendar_id`（默认 `primary`）；`max_results`（1-50，默认 20）；`page_token` | 按时间顺序列出活动，除非指定范围，否则从现在起算；周期性活动逐一列出 |
| `calendar_create_event` | `summary`、`start`、`end`（全天活动用日期，或 ISO 8601 日期时间）；`description`、`location`、`attendees`、`time_zone`、`calendar_id` | 添加活动。没有偏移量的日期时间需要 `time_zone` |
| `calendar_update_event` | `event_id` 与只要更改的字段 | 更改一个活动的那些字段 |
| `calendar_delete_event` | `event_id`、`calendar_id` | 删除一个活动 |
| `contacts_search` | `query`（姓名、电子邮件、电话或组织，或其开头；最多 200 字符）；`max_results`（1-30，默认 10） | 符合的联系人，附 `resource_name`、姓名、电子邮件、电话、组织与备注 |
| `contacts_list` | `max_results`（1-100，默认 50）；`page_token` | 一次一页，按名字列出你的联系人 |
| `contacts_read` | `resource_name`（例如 `people/c123`，来自先前的结果） | 一位联系人 |
| `contacts_create` | `given_name`、`family_name`、`emails`、`phones`（各最多 10 个）、`organization`、`notes`；至少要有姓名、组织、电子邮件或电话之一 | 添加联系人 |
| `contacts_update` | `resource_name` 与只要更改的字段 | 更改那些字段；`emails` 与 `phones` 会替换整个列表，只设置姓名的一部分时会保留另一部分。请求会附上联系人当前的 etag，因此期间在别处被更改过的联系人会被拒绝，而不会被覆盖 |
| `contacts_delete` | `resource_name` | **永久**删除一位联系人 |

日历写入会**通知嘉宾**：创建、更改或删除活动时，Google 会向任何与会者发送邮件。通讯录写入不会通知任何人。通讯录工具作用于你自己的联系人（“我的联系人”及其标签），不包括 Gmail 自行收集的“其他联系人”，也不包括工作目录。

**错误。**`google_not_connected`、`google_reconnect_needed`、`google_token_revoked`、`google_scope_missing`、`google_not_found`、`google_invalid_request` 与 `google_api_error`。每个结果都会说明发生了什么、用户能怎么做（通常是在连接器页面重新连接）。代码与解法请见 [Google 连接器：故障排查](./google.md#故障排查)。

---

## 定时任务

### `manage_schedule`

**用途。** 你的[每日定时任务](./agent.md#每日定时任务)：代理在设定的时间、各自在自己的对话中自行执行的常驻指令。代理可以在聊天中列出、创建、修改、暂停、恢复与删除它们，例如“每天下午 3 点帮我收集关于 AI、Python 与 TypeScript 的英文新闻”。它们与**定时任务**页面上的是同一批定时任务，规则也相同：只有预设（`daily`、`weekdays`、`weekly`、至少 5 分钟的 `interval`、`once`）、一个 IANA 时区、每个账号最多 50 个、名称最多 120 个字符、指令不超过 root 在代理设置中设置的上限（`schedule_instruction_max_chars`，默认 10,000，最多 100,000）。这个工具调用的是定时任务 API 本身的服务，所以页面会拒绝的调用在这里也会被拒绝，并附上相同的说明。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `action` | `"list"`、`"get"`、`"create"`、`"update"` 或 `"delete"` | 是 | 无 |
| `schedule_id` | integer | `get`、`update` 与 `delete` | `list` 显示的 id |
| `title` | string | `create` | 定时任务的名称，最多 120 个字符；也是它的对话的标题 |
| `content` | string | `create` | 每次要做的事，最多为 `list` 显示的上限（`content_limit`）；更长的内容会被拒绝并附上上限，而在较高上限下保存的定时任务会继续完整运行；要写成完整的请求，因为运行时没有人会回答问题；`update` 会整段替换它 |
| `recurrence` | `"daily"`、`"weekdays"`、`"weekly"`、`"interval"` 或 `"once"` | `create` | `daily` 与 `weekdays` 使用 `time_of_day`；`weekly` 使用 `time_of_day` 与 `weekdays`；`interval` 使用 `interval_minutes`；`once` 使用 `run_date` 与 `time_of_day`，只运行一次，之后自动关闭 |
| `time_of_day` | string | 日历型预设或 `once` 时 | `time_zone` 中的本地 `HH:MM`（24 小时制） |
| `run_date` | string | 仅 `once` | `time_zone` 中的本地 `YYYY-MM-DD`；已经过去的日期与时间会被拒绝 |
| `weekdays` | integers | 仅 `weekly` | ISO 星期编号，1（星期一）到 7（星期日） |
| `interval_minutes` | integer | 仅 `interval` | 5 到 1,440，从保存时起算 |
| `time_zone` | string | 否 | IANA 名称，例如 `Asia/Taipei`。`create` 时省略，则采用本条消息中你的浏览器时区，否则采用服务器的 `APSOR_TIMEZONE` |
| `enabled` | boolean | 仅 `update` | `false` 暂停，`true` 恢复 |
| `request_mail_calendar_writes` | boolean | `create`、`update` | `true` 向你请求权限（见下文）；`false` 一次收回所有权限；省略则保持原状（新定时任务没有任何权限） |

`create` 需要 `title`、`content` 与 `recurrence` 及其时间字段；`update` 只修改给定的字段（新的 `recurrence` 从同一次调用的时间字段开始）；所选操作不使用的参数会被拒绝（`invalid_tool_arguments`）。

**结果。** `list` 返回 `<schedules count limit content_limit page>`（`content_limit` 是新的或修改过的定时任务当前可用的最长内容），每个定时任务一个 `<schedule id name recurrence time_zone enabled next_run auto_approve page>`，其指令为文本内容（列表中截至 600 个字符，结尾是 `<truncated limit_chars original_chars/>`；列表的注记说明修改前要先用 `get` 读取全文，因为 `update` 会整段替换内容）。`get` 返回 `<schedule_read>`，内含一个定时任务与其完整指令。`recurrence` 是通俗的时间表（“每天 15:00”），`next_run` 是以定时任务自身时区表示的下一次定期运行，格式为 ISO 8601（暂停时不存在），`page` 是该定时任务在定时任务页面上的地址（`/schedules/<id>`）。`create` 与 `update` 返回 `<schedule_created>`／`<schedule_updated>`，附上完整的定时任务与一条说明它已在定时任务页面上的注记；`delete` 返回 `<schedule_deleted id name>` 与一条说明它的对话仍留在聊天中的注记。聊天卡片会刷新定时任务页面。

**邮件与日历权限。** 可以允许定时任务的运行不经卡片执行平常会询问的五个 Google 操作（`gmail_send`、`gmail_trash`、`calendar_create_event`、`calendar_update_event`、`calendar_delete_event`）中的每一项；见[定时任务运行中的批准](./agent.md#定时任务运行中的批准)。模型永远无法授予它们：这个工具没有这样的参数。使用 `request_mail_calendar_writes: true` 时，调用会等待**整个请求一张批准卡片**。卡片显示调用完成后定时任务的样子（名称、指令、时间表、时区、状态、下一次运行；修改会把每个变更的字段以修改前与修改后并列），以及五个操作，因为是代理请求的，所以全部已勾选，并附上定时任务页面所显示的风险警告。你取消勾选不想要的项目，然后按一次**批准**：定时任务会以恰好被勾选的操作创建或修改（全部不勾选则不带任何操作应用）。**拒绝**则什么都不应用；模型会被告知它可以不带这个请求再调用一次。`false` 不需要卡片，因为收回权限永远是安全的。

**定时任务自己的运行只能列出与读取。** 在定时任务启动的运行中（`agent_run.origin = 'schedule'`），`create`、`update` 与 `delete` 会返回错误且不做任何修改，因此定时任务永远无法自行创建或修改定时任务。后端依据运行行决定这一点，绝不依据参数。

**错误。** `invalid_tool_arguments`（该操作的形式）、`agent_schedule_invalid_error`（定时任务 API 拒绝的字段：时区、时间格式、预设使用的字段、长度）、`agent_schedule_limit_error`（已有 50 个）、`agent_schedule_not_found_error`（你的账号中没有这个定时任务）、`agent_schedule_run_write_error`（定时任务自己的运行）、`approval_required`（权限请求未经你批准就到达工具），以及 `schedule_request_rejected`（你拒绝了卡片）。

```json
{ "action": "create", "title": "AI news", "content": "Collect today's English news about AI, Python, and TypeScript and summarise it in a short list with links.", "recurrence": "daily", "time_of_day": "15:00" }
```
```json
{ "action": "update", "schedule_id": 3, "enabled": false }
```

---

## `run_code` 与工具搜索

**用途。** 过长的工具列表每一轮都会占用上下文，而需要多个工具的任务，每次调用都要让模型往返一次。模型一律只拿到一个工具 `run_code`，并编写一段简短的 Python 程序，通过三个异步函数获取其他每个工具（内置或 MCP）。彼此独立的调用用 `asyncio.gather` 一起运行，对结果的循环、筛选与计算都在程序内进行，而不是在上下文中。历史中直接调用工具，或调用已退役的提供方工具 `search_tools`、`get_tools` 与 `call_tool` 的旧对话，会按存储的原样重放。

| 参数 | 类型 | 必填 | 默认／范围 |
|---|---|---|---|
| `code` | string | 是 | Python 源代码，默认 1–100,000 个字符（`APSOR_AGENT_CODE_MAX_CHARS`）；`await` 可在顶层使用 |

**沙箱。** 程序在 [Monty](https://github.com/pydantic/monty) 中运行；Monty 是 Pydantic 用 Rust 编写的 Python 解释器（`pydantic-monty`，在 `backend/uv.lock` 中固定版本并锁定哈希），并在 worker 子进程中运行。每次运行都使用全新的 worker，并从零开始：变量不会延续到下一次 `run_code`。没有文件系统、网络、环境或子进程的访问；尝试访问会在程序内引发错误。可使用 `json`、`re`、`math`、`datetime`、`collections` 与 `asyncio`。`asyncio.sleep` 会立即返回。

**宿主函数。** 工具说明以 Python stub 的形式列出它们：

| 函数 | 返回 | 说明 |
|---|---|---|
| `search_tools(query, limit=10)` | 由 `{"id", "purpose"}` 组成的 `list[dict]`，最佳者在前（MCP 结果还带有 `source`、`runs`） | `limit` 为 1–30；默认为 `APSOR_AGENT_TOOL_SEARCH_MAX_RESULTS`。 |
| `get_tools(ids)` | `list[dict]`，每个 id 一条：`id`、`description`、`parameters`（JSON schema） | 最多 20 个 id。MCP 工具保留 `mcp` 的不受信任标注与 `runs` 提示；未知的 id 会就地以 `error` 响应。 |
| `call_tool(id, arguments)` | `str`，工具的结果文本 | 按 id 运行一个工具。 |

**工具 id。** 内置工具的 id 就是其名称，例如 `read_file`。MCP 工具的 id 是 `mcp.<server>.<tool>`。`mcp` 工具与这三个宿主函数本身绝不会成为 id。该次运行中被隐藏的工具（例如没有提供方时的网络工具，或处于待审批、Off，或所属服务器已停用的 MCP 工具）绝不会被搜索到，也无法被调用。

**排序。** 查询与每个工具（id、用途、描述，以及参数名称与描述）都会被嵌入；向量排序会与同一批文本上的 BM25 排序以倒数排名融合（RRF）合并，返回前 N 条。没有分数阈值。未配置嵌入模型或嵌入失败时，只用 BM25 排序。

**调用如何执行。** `call_tool(id, arguments)` 走的路径与直接调用完全相同：`call_tool("read_file", A)` 运行 `read_file(A)`，`call_tool("mcp.weather.forecast", A)` 运行 `mcp(server="weather", tool="forecast", arguments=A)`。参数校验、账号开关、MCP 权限、配额、速率限制，以及所有者的 RLS 会话都不变，MCP 结果在返回的文本中也保留其不受信任标注。失败的调用会在程序内引发异常，程序可以捕获它：参数无效为 `ValueError`，未知的 id 为 `LookupError`，审批被拒绝为 `PermissionError`，其他情况为 `RuntimeError`；消息就是工具的错误说明。未被捕获的异常会结束程序，并在其结果中报告。

**上限。** 每次运行：30 秒的执行时间（等待工具的时间不计入）、256 MiB 的堆内存、递归深度 200、100 次宿主函数调用，以及 64,000 个字符的打印输出（其余部分会被丢弃并附上注记）。相关设置见 `configuration.md`。达到时间或内存上限，或其 worker 崩溃的运行会被停止，其 worker 会被丢弃，结果为错误；每个进程同时最多运行 `APSOR_AGENT_CODE_WORKERS` 个程序，等待空闲 worker 达 30 秒的运行会以繁忙失败。

**结果。** `<tool_result>` 包着一个 JSON 对象：`output`（程序打印的内容）、`result`（最后一个表达式的值，不为 `None` 时）、`error`（未捕获的异常或达到的上限，附带诊断信息）与 `notes`；什么都没有时为 `{}`。JSON 会被截断至工具结果的额度。嵌套调用返回的第一张图片（例如带 `read_image` 的 `read_file`）会附加到 `run_code` 的结果；之后的图片会被略去并附上注记。

**错误。** `invalid_tool_arguments`（没有 `code` 字符串）、`code_syntax_error`、`code_runtime_error`（未捕获的异常）、`code_timeout`、`code_memory_limit`、`code_crashed`、`code_busy` 与 `code_limit`（其他沙箱上限）。

**你会看到什么。** 每个 `run_code` 步骤是一行摘要：「工具调用指令 · 调用 2 个工具」（执行中是「正在执行工具调用指令…」，失败时是「工具调用指令执行失败」）。展开后会显示程序（等宽字体，附复制按钮）、它打印的内容与最后的值（各自只先显示开头几行，可按「显示全部输出」）、它的错误、它查阅过的工具，以及完整的原始记录；只有执行中默认展开，其他时候（包括失败）都折叠。程序所做的每个工具调用按执行顺序以该工具平常的卡片接在这一行之后，与它同一层，不会被折叠；它查阅工具的步骤（`search_tools`、`get_tools`）则改在这一行里注明。这些嵌套步骤会存储为模型永远不会收到的工具结果：模型只看到自己的 `run_code` 调用与那一个结果，因此上下文保持只增不改。

**审批。** `run_code` 本身从不询问。需要批准的嵌套调用会暂停程序：解释器会被转储并存储在待决批准上（`agent_approval.sandbox_snapshot`，仅所有者；见 `data-model.md`），你会看到该嵌套调用平常的批准卡片与相同的预览，程序那一行则显示“工具调用指令等待你的批准”并折叠，工具数量也计入等待中的调用；批准后，调用就在同一行下面运行。批准时，调用会在新的会话中运行，程序则带着调用结果在新的沙箱中恢复；拒绝时，会在程序内以平常的拒绝文本引发 `PermissionError`。程序一起启动的调用会先完成；一次只询问一个暂停的调用，之后的调用会成为下一个批准。暂停和每个批准一样能在重启后保留。在代理自己的压缩回合中没有任何东西能询问，因此这样的调用会改为引发 `PermissionError`。

```json
{ "code": "hits = await search_tools(\"weather forecast\")\nprint(hits)" }
```
```json
{ "code": "import asyncio\nfirst, second = await asyncio.gather(\n    call_tool(\"read_file\", {\"file_id\": 12}),\n    call_tool(\"read_file\", {\"file_id\": 13}),\n)\nprint(first[:2000])\nprint(second[:2000])" }
```

**嵌入向量。** 内置工具的向量按需计算，并以嵌入模型、维度与工具索引文本的哈希为键，缓存在进程内存中。MCP 工具的向量存储在 `mcp_server_tool` 行上，当模型、维度或工具定义改变时才延后重新嵌入（见 `data-model.md`）。

---

## 词汇表

- **Chunk：** 文件提取文本中的一个段落；搜索与读取的单位。
- **引用标签（Citation label）：** `[file:id#chunk]`、`[memory:id]`、`[history:id]`、`[web:wN]`：从答案指向其来源的标记。
- **Verbatim（逐字）：** 结果中的文本就是其字符范围上存储的确切文本，可安全复制进 `text_edit`。
- **指纹（Fingerprint）：** 批准卡片所示内容的短哈希；指纹改变会使已批准的调用以 `approval_stale` 拒绝。
- **纸篓（Paper basket）：** 软删除区；在用户永久删除之前，项目都能还原。
- **Scope `self`：** 代理自己的记忆池（它保存的记忆，加上其故事语言的只读故事记忆，以及馆员发言时，她为这个人写下的只读人生故事）。
- **CDATA：** 一种 XML 区段（`<![CDATA[ ... ]]>`），可携带含未转义 `<` 或 `&` 的文本。
