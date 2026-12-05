# 系统架构

[English](../architecture.md) · [繁體中文](../zh-TW/architecture.md) · **简体中文**

## 技术栈

| 层 | 选择 |
|---|---|
| API | Python 3.13、FastAPI、SQLAlchemy 2 async、Alembic、psycopg 3 |
| 存储 | PostgreSQL 17 搭配 pgvector（`vector`/`halfvec` 嵌入，不使用近似索引），并以 `pg_trgm` 进行路径模糊搜索；原始字节位于 RustFS（默认）、Cloudflare R2、任何 S3 兼容存储桶或本地磁盘 |
| 缓存 | Valkey / Redis 兼容，带内存回退 |
| 检索 | CJK 二元组 + 拉丁词元 n-gram、BM25、精确的 pgvector 余弦召回（带符号哈希或托管的嵌入模型）、RRF |
| AI | DeepSeek `deepseek-flash`、Anthropic Claude，或任何 OpenAI 兼容的聊天端点 |
| 前端 | React 19、TypeScript、Vite、React Router、React Query、Orval |
| 部署 | Docker Compose（Caddy + Cloudflare Tunnel），或使用 `uv` 的裸机 |

## 检索如何工作

1. **规范化**：使用 NFKC 并转为小写。标点变成空白。
2. **索引** 重叠的 CJK 二元组、拉丁词和拉丁三元组。每个分块存储
   一个唯一的 n-gram 列表及其词频。
3. **BM25** 对候选打分（`k1=1.2`、`b=0.75`）。像
   `automobile ford` 这样的并集查询会自然偏向同时包含两个词的分块。
4. **向量召回** 会把查询向量与已存储的分块向量比对；这些向量以 pgvector 存放在
   PostgreSQL 中，召回是在数据库内的精确扫描，不使用近似索引。默认的嵌入器是
   离线、384 维的带符号特征哈希模型，不需要密钥。托管的 OpenAI 兼容模型，例如
   `text-embedding-3-small`（1536 维），能提供语义召回，因此搜索 `car` 也会找到
   `automobile`。如果你有 API 密钥，在家使用时推荐选择托管模型；哈希则是不需要
   密钥的选项。请见[我需要嵌入模型密钥吗？](#我需要嵌入模型密钥吗)。
5. **融合**：使用倒数排名融合。每种档案来源类型保留自己的顶部
   `result_number`，因此摘要不会被文件分块挤掉。
6. **去重**：按分块 id 去重，然后填充文件、记忆或摘要行。
7. **对话历史**：走另一条扁平索引通道。每条超过 256 字符的用户或 assistant
   消息会被切成 256 字符、32 字符重叠（步幅 224）的窗口。查询嵌入按余弦
   相似度取前 128 个窗口；BM25 为每个召回的窗口评分；倒数排名融合会重新排序
   并集，并保留前 15 名。无论档案历史开关如何，历史窗口始终纳入。每个命中都
   带有稳定的 `agent_entry` id，Agent 会用 `history_message` 展开它。
   `pi.compaction` 条目中由模型撰写的 `<summary>`（助手自己的交接笔记）也会切成窗口放进同一条通道，
   并标记为压缩摘要及其覆盖的条目范围。若该显示摘要被缩短，完整摘要会以
   `pi.full-summary` 分段保存在同一个对话中，每一段以自己的 id 切成窗口放进
   这条通道，并标记其位置与前后分段的 id。已删除的对话会被标记为非当前，并从
   这条通道消失。

如果向量召回不可用，搜索仍然返回 BM25 结果。嵌入失败绝不会丢失段落：
当提供方额度用完（例如 OpenAI 的 `insufficient_quota`）、拒绝密钥、无法连接，
或账号的嵌入用量额度已用完时，每一条摄取路径（持久化 worker 任务、同步文本、
Markdown 编辑、记忆、摘要和对话历史）仍会保存分块的文本和 n-gram，让关键词
搜索立即能找到，并把向量标为*待补*（`embedding IS NULL`）。专用 worker 的
`EmbeddingBackfill` 循环（`APSOR_EMBEDDING_BACKFILL_ENABLED`，默认开启）会自动
补上待补的向量：

- 提供方错误（计费、额度、认证、速率限制、服务中断）会让循环以指数退避暂停，
  最长 30 分钟，而且不会算到段落头上。退避结束后会自动恢复；嵌入提供方配置
  变更时，或 root 在充值后于系统通知按下**立即重试**时，会立即恢复。
- 嵌入用量额度已用完的账号会先跳过，直到 root 提高额度或周期重置；补嵌入
  和其他嵌入一样会记录用量。
- 被提供方以输入错误拒绝的段落（HTTP 400/413/422）会单独重试，最多五次，
  之后只保留关键词搜索。

root 可以在系统通知中看到待补数量、worker 状态和下次重试时间
（`GET /api/v1/system/embedding-backfill`；`POST
/api/v1/system/embedding-backfill/retry`）。只有在持久化任务进行中，提供方
重新加载后会改变模型或维度时，该任务才会失败，避免同一个文件混用两种向量空间。

### 文件片段的上下文检索

从文档中段切出的片段，常常缺少说明它在讲什么的词语。上下文检索（contextual
retrieval）**只针对文件片段**解决这个问题：

1. 切分片段后，持久化 worker 会请账户的**辅助**聊天模型（与撰写标题、摘要
   相同的分配；没有全局或环境变量的回退）为每个片段生成一段简短上下文。提示词
   包含文件路径、最多前两个片段、片段本身，以及最多后两个片段。只有一个片段
   的文件则改为整份文档的简短摘要。上下文用来定位片段（哪份文档、哪个章节、
   “它”指的是谁或什么、日期），而不是复述片段内容，并以文档本身的语言撰写。
2. 每次请求的输出上限为 **100 个 token**，并要求一到三句话。OpenAI 兼容端点
   会以关闭推理的方式调用；Anthropic 端点使用最低的推理强度（`low`）。被上限
   截断的回复会修剪到最后一个完整句子。提示词把固定指示和文件路径放在最前面，
   让支持前缀缓存的提供方能在同一文件的多个片段之间复用。
3. 上下文存放在 `chunk.context`；`chunk.content` 永远不会改变，因此显示、引用、
   `read_file` 和 grep 看到的都是原始文本。嵌入、BM25 n-gram 和 BM25 文档长度
   都以 `context + "\n\n" + content` 构建，所以向量和关键词搜索都能匹配到只出现
   在上下文中的词语。嵌入补齐和嵌入重建索引也使用同样的组合文本。
4. 调用以 worker 内所有任务共享的有限并发数执行，并以指数退避重试。若账户没有
   分配辅助模型、聊天额度已用尽、文件片段数超过上限，或调用仍然失败，该片段会
   保持 `context IS NULL`，并和以前完全一样以纯文本嵌入。生成上下文永远不会让
   摄取失败。用量会计入账户的聊天 token 额度。
5. 进度会在嵌入之前以 `chunking` 状态显示为“Contextualizing chunks n/total”
   （60–80 %）。

请求路径的写入（粘贴的文本、Markdown 编辑、复制）不会调用模型，因此不含上下文。
已有片段不会在读取或部署时被改写。若要补上缺少的上下文，请运行
[配置](./configuration.md#上下文检索) 中说明的显式命令。

**成本。** 每个片段是一次请求，输入大约是片段本身加上最多四个相邻片段（约为
片段大小的五倍，再加上约 250 个 token 的指示），输出最多 100 个 token。以默认
256 个词元的段落来说，每个片段约 1,500 个输入 token；由于段落小、调用次数
多很多，一个文件的输入 token 仍大约是其长度的五倍。worker 也会相应变慢；这是
有意的取舍。

### 文件片段的页码

每个文件片段都可以记录其文字来自原始文档的哪些页，存放在
`chunk.page_start` / `chunk.page_end`（从 1 开始，含首尾）：

| 格式 | “页”指的是 |
|---|---|
| PDF（文字层） | PDF 页面；没有文字的页面仍保留其页码 |
| 扫描 PDF（视觉） | 产生该段视觉文字、表格或版面说明的那一个渲染页面 |
| PPTX | 幻灯片编号 |
| DOCX | Word 上一次排版时的页面（`w:lastRenderedPageBreak`）；文件没有排版分页标记时，改用作者显式插入的分页符。这是近似值，因为其他渲染器的分页可能不同 |
| 其他格式 | 没有页码（`NULL`） |

提取会返回文字以及每一页的字符范围；提取出的文字完全不变，因此片段边界和嵌入
都与以前一样。切片之后，系统会依序在该文字中定位每个片段（忽略空白，因为切片器
会重新拼接句子），并记录片段字符所覆盖的页面；跨越分页的片段会记录范围。无法
定位的片段保持 `NULL`。两种分页标记都没有的 DOCX 文件也保持 `NULL`。文件索引重建
和文件复制会从已存储的片段重新切片，因此会把旧片段的页码带到新片段。

代理的结果会显示页码：从 `archive-tools-v30` 起，`search_knowledge` 的文件
`<source>`、`read_file` 的 `<chunk>`，以及 `read_file` grep 的 `<match>` 会带有
`page="12"` 或 `pages="3-4"`（较早冻结的对话保持原有的结果格式）。引用标签仍是
`[file:id#chunk]`；代理可以在标签旁提及页码。在聊天中，文件引用标签和“引用”分页
会显示“第 12 页”／“第 3–4 页”，打开被引用的 PDF、PPTX 或 DOCX 时，查看器会从
该页开始（DOCX 会滚动到查看器排版出的对应页面，尽力而为）。没有页码时，查看器
照旧打开。

`file.page_index_version` 会标记每个以页码感知方式导入的文件版本。较早导入的
文件在重新导入前没有页码；显式的 `apsor-archive reindex-pages` 命令会排入这些
重新导入（参见 [配置](./configuration.md#页码重新索引)）。

### 我需要嵌入模型密钥吗？

不需要。默认的带符号特征哈希嵌入器离线运行，并提供真正的词法向量
召回。基于 CJK 二元组的 BM25 处理精确术语和人名。如果你想要语义或
跨语言召回，请把服务指向 OpenAI 兼容的嵌入端点：

```bash
mkdir -p .secrets
cat > .secrets/openai.env <<'EOF'
APSOR_EMBEDDING_PROVIDER=openai
APSOR_EMBEDDING_BASE_URL=https://api.openai.com/v1
APSOR_EMBEDDING_MODEL=text-embedding-3-small
APSOR_EMBEDDING_DIMENSION=1536
APSOR_EMBEDDING_API_KEY=sk-...
EOF
chmod 755 .secrets
sudo chgrp 10001 .secrets/openai.env
chmod 640 .secrets/openai.env
```

设置页面也可以把此配置存储在数据库中。更改嵌入模型后，打开设置并
运行 **重新嵌入文件库**（或调用
`POST /api/v1/settings/providers/embedding/reindex`），以便现有分块
获得新维度的向量。在此之前，文本搜索仍然有效，向量搜索会跳过不
兼容的分块。

### 什么是带符号哈希嵌入器？

它是一种确定性的特征哈希向量化器，而不是训练过的神经网络模型。
每个词元（CJK 二元组、拉丁词或拉丁三元组）都会用 BLAKE2b 哈希到
384 个桶之一。摘要的一位成为符号，因此冲突会部分抵消，而不是总是
累加。桶值会被累加，向量会进行 L2 归一化。

```text
token -> BLAKE2b -> bucket 0..383 + sign(+1/-1) -> accumulate -> normalize
```

结果：

- **没有模型下载、没有 GPU、没有密钥。** 它在 CPU 上运行，每个
  分块只需微秒级时间，每个向量只需几 KB 内存。
- **是词法的，不是语义的。** `car` 和 `automobile` 是不同的词元。
  BM25 处理精确术语，但查询措辞很重要。
- **确定性的。** 相同的文本总是产生相同的向量，这使得摄取和测试
  可复现。

### 向量搜索如何存储与扫描

以下适用于所有嵌入器，无论是哈希还是托管模型。

- **存储在 pgvector。** 每个分块的嵌入是 `chunk.embedding` 中的 pgvector
  `vector`（float32）。维度跟随配置的模型：哈希嵌入器为 384，
  `text-embedding-3-small` 为 1536。更换模型后，旧维度的行会被向量搜索跳过
  （文本搜索仍能找到），直到 **重新嵌入文件库** 更新它们为止。
- **在个人规模下进行精确扫描。** 召回按 `id` 顺序扫描所有者最多 20,000 个向量
  （`APSOR_SEARCH_VECTOR_SCAN_LIMIT`），全程在一条 SQL 语句中完成，且不使用
  近似索引（HNSW 或 IVFFlat）。扫描先为触发器维护的 fp16 副本
  （`chunk.embedding_half`，按 2 的幂缩放）评分，并保留一份可证明包含精确
  前几名全部行的候选清单；只有这些行会用精确的 float32 余弦（`<=>`）重新评分
  并排序，因此结果与精确的完整扫描相同。边界的证明位于
  `backend/app/module/knowledge/domain/vector_recall_domain.py`。档案库与对话
  历史的向量扫描与 BM25 并发执行，各自使用带有同一所有者 RLS 上下文的短期
  会话。在大得多的语料上，近似索引或托管的向量存储会以精确度换取速度；
  `EmbedderProtocol` 边界保持不变。

## 数据模型

架构遵循三条规则：源元数据存放在其所属表中，统一的分块表只存储
源键，每条私有行恰好携带一个所有者。

```text
file ─────────────┐
folder ───────────┤
memory ───────────┼──> chunk ──> chunk_ngram
memory_summary ───┤
agent_entry ──────┘  (source_kind = history)
```

下面的私有档案表携带 `user_id bigint NOT NULL`。例外是全局配置表
（`agent_config`、`ingest_config`、`system_prompt_section`、`mcp_lan_host` 和四张
提供商表），它们是共享部署配置；以及认证表（`app_user`、
`user_session`），它们保存身份而不是档案内容。私有表中的父/子链接
使用复合 `(id, user_id)` 外键，因此一行无法指向另一个账户的谱系。
`apsor_app` 角色上的强制 PostgreSQL 行级安全是数据库兜底；请求事务
在一个事务期间设置 `app.user_id`。认证表刻意留在 RLS 之外，因为
登录和会话查找发生在用户上下文存在之前；全局配置表是读全部/root 写。
`storage_cleanup_run` 是唯一仅限 root 的表（存储清理的审计记录，只有 root
事务能读写）；其各账户计数与删除都在各所有者自己的 RLS 会话中执行，永远
不通过放宽的策略，并留下仅所有者可见的 `storage_cleanup_notice`（以及每个
被清除版本的 `storage_cleanup_tombstone`）。

- `file`：每个版本一行。`is_current` 和 `deleted_at` 是软状态；id
  永远不会被复用。文件叶不会在文件夹表中重复：它们的位置是
  `raw_file_path`。`storage_backend` 记录原始字节的 `local`、`r2` 或 `s3`，
  并且当且仅当 `storage_key` 为 null 时为 null。
- `folder`：显式的文件夹记录（`parent_id`、`path`、`name`、
  `depth`）。空文件夹和文件夹身份独立于文件而存在。唯一性按账户：
  `(user_id, path)`。
- `chunk`：`(source_kind, source_id, chunk_index)`，带有一个可选的
  pgvector `vector` 嵌入，以及由触发器维护的 `halfvec` 副本。`source_kind` 是 `file`、`memory`、`summary` 或 `history`；
  历史分块的 `source_id` 是不可变的 `agent_entry` id，内容是一个原始的
  256 字符窗口。
- `chunk_ngram`：BM25 使用的倒排索引。
- `memory`：线性时间线，带有自动生成的 `title`、`supersedes_ids`、
  `superseded_by_id`、`status=active|deprecated`，以及直接停用的来源
  信息 `deprecated_at` / `deprecated_reason`。已弃用的行必须有一个
  后继者或一个 `deprecated_at` 时间戳。
- `memory_summary`：周期、源记忆 id、主题、生成器和模型。
- `chat_provider_config` / `embedding_provider_config` /
  `web_search_provider_config` / `web_fetch_provider_config`：每个
  已保存提供商一行，带有加密的 API 密钥、安全提示，以及模型/基础
  URL/维度。`chat_provider_config` 还存储可选的 `max_output_tokens`，
  并接受 `anthropic`、`deepseek`、`openai-compatible` 和 `none`；聊天行
  是账户所分配的端点。`is_active` 上的部分唯一索引强制每种能力只有一行
  活动记录。`web_search` 和 `web_fetch` 是独立的凭据。
- `app_user`：每个账户一行。`role` 是 `root` 或 `user`；`is_active`、
  `must_change_password`、`disabled_at`、`created_by_user_id` 以及
  密码审计时间戳描述账户生命周期。五个分配字段是 AI 端点行 ID
  `chat_provider_config_id`、`aux_provider_config_id`、
  `chat_backup_provider_config_id` 和 `aux_backup_provider_config_id`，
  加上可选的 `chat_compaction_threshold_tokens`（账户唯一的上下文上限）；
  模型和推理强度始终来自端点行。
  部分唯一索引强制恰好一个 root，
  用户名保持全局唯一且不可变。
- `user_profile_card`：描述账户的有序标题/内容卡片；完整集合会作为
  `user_profile` 区段冻结到新对话中。
- `frequently_used_prompt`：用于空聊天页面的私有、账户可编辑快捷
  方式，按 `sort_order` 排序，每个账户最多 20 行。
- `librarian_access`：账号对馆员更改文件库的可选“先询问”开关
  （`ask_before_write`、`ask_before_move`、`ask_before_trash`）；仅所有者可见，
  没有行就代表每个开关都关闭。
- `agent_conversation` / `agent_entry` / `agent_run`：持久化 agent 的
  对话记录范围、不可变条目日志和每次提交的运行状态。
  `agent_commit_seq` 对在一个事务中写入的条目进行分组。页面快照是
  同一日志中的 `pi.page-context` 条目，而不是单独的表。
- `agent_approval`：针对需要确认的写入的持久化待处理/已批准/已拒绝/
  已过期人工决定，带有经过校验的参数、安全预览，以及用于恢复等待
  运行的循环快照。
- `mcp_server` / `mcp_server_tool`：账号的远程 MCP 服务器及每台服务器列出的
  工具。服务器行保存网址、加密的标头映射、标头名称、密钥提示、协商出的协议
  世代与版本、最近的测试结果，以及服务器自己的 `instructions`（只显示给所有者，
  绝不发送给模型）。工具行保存定义、其 SHA-256 `definition_hash`、
  `approved_hash`、所有者设置的 `permission`（`allow`/`ask`/`off`）与 `state`
  （`active` 或 `pending`），并通过复合键 `(server_id, user_id)` 引用所属服务器。
  两者在 RLS 下都只有所有者可见。`mcp_lan_host` 是全局、由 root 写入的家庭网络
  允许列表。
- `agent_config`：一行（`id=1`），带有 agent 循环和设置 API 使用的十六个
  经过校验的运行时限制，包括压缩阈值（唯一的上下文上限）与升级开关。它不保存
  上下文窗口、输出上限或压缩模板：模型的窗口和最大输出来自模型目录或端点行。
- `saved_question`：账户的问答库。`question` 由用户撰写；`answer`、
  `citations`、`conversation_id` 以及运行状态/错误字段只由提问写入。
  `conversation_id` 使用 `ON DELETE SET NULL`，`last_asked_at` 记录
  最近一次尝试。
- `file_ingest_job`：持久化摄取队列。它存储源类型、路径、负载键和
  后端、状态/阶段、`progress_pct`、分块计数、有界错误字段以及尝试/
  时间戳。每个账户的一条路径只能有一个活动任务。任务指向其暂存
  文件，失败时清除该链接，并且只有任务发布文件时，文件及其分块才会
  成为当前。
- `file_thumbnail`：每个文件版本一张极小的 WebP，以 `file_id` 为键，带有
  `status`（`ready`、`none` 或 `failed`）、像素尺寸、SHA-256、生成器版本和
  尝试次数。它会随其文件一起级联删除。
- `companion` / `companion_frame` / `companion_preference`：账户的自定义聊天
  伙伴、每个动作经编码的 AVIF（或 WebP）帧及其位置、大小和 SHA-256，以及账户
  的伙伴选择、是否显示、动态程度和位置。
- `companion_story` / `companion_bond`：账户按语言覆写的伙伴人设，以及完成的
  运行与对话次数，和初次相遇的时间。
- `memory.subject` 把同一张记忆表分成三类：`user`（档案）、`agent`（账户自己的
  Agent 记忆，由该账户所有图书馆员与普通助手共用），以及 `story`（图书馆员的中央
  故事：`user_id IS NULL` 并带有 `locale` 的全局行，该故事语言的每个账户都能
  读取，只有 root 能写入）。它们的分块使用同样的 `chunk` / `chunk_ngram` 表，
  `source_kind = 'agent_memory'` 或 `'story_memory'`；档案搜索会列出自己的种类并
  过滤所有者，因此永远看不到这两类。Agent 的 `scope="self"` 查询在每条通道上执行
  一条 SQL 语句，条件为 `(subject = 'agent' AND user_id = <account>) OR
  (subject = 'story' AND locale = <account's story_locale>)`，并在应用上限之前
  过滤。
- `ingest_config`：一行（`id=1`），带有经过校验的 worker 轮询、
  提取、在途、嵌入和分块大小设置。它不是分块来源；队列引用最终
  发布的文件。

原始字节不存储在 PostgreSQL 中。它们位于本地磁盘、私有 R2 存储桶，或
S3 兼容存储桶（默认为 RustFS）中，由每个文件的 `storage_backend` 选择；提取的分块及其 n-gram
保留在 PostgreSQL 中。

上传与下载以 1 MiB 的分块流式传输原始字节，而不是把整个文件加载到内存。
`POST /files/async`、已弃用的同步 `POST /files`、聊天图像与伙伴帧都逐块读取
请求体，并在流式传输期间执行各自的上传上限：超过上限的上传会在超出上限的第一个
字节处停止，并返回与之前相同的 `413` 错误。在本地磁盘上，每次写入都先写到目标文件夹中的临时文件，
直到最后一个分块完成后才通过重命名放到位。在 R2 与 S3 兼容存储上，小于一个
8 MiB 分段的文件以单个请求写入；较大的文件使用 8 MiB 分段的 S3 multipart
upload，任何失败、拒绝或被取消的请求都会中止该 multipart upload，因此不会
留下不完整的对象或孤立的分段。内联内容、附件下载、共享文件下载与文件夹 ZIP
都从存储流式读取，HTTP `Range` 请求则由后端自身的范围读取提供（磁盘上的 seek、
对象存储上的范围 `GET`）；存储端自行拒绝的范围（S3 `InvalidRange`）会以 `416`
与 `Content-Range: bytes */size` 响应，而不会被当作存储服务中断。文件夹复制、
单个文件复制、复制共享项目与聊天图像的持久保存，都会从一个已存储对象流式写入
另一个，并在传输途中计算哈希。

需要随机访问完整文件的解析器（PDF、DOCX、PPTX、电子表格、缩略图与图像解码）
不会收到放在内存中的原始文件。提取 worker 与同步 `POST /files` 会把原始文件流式
写入私有临时文件，再把它的路径交给解析器，因此内存中只有一个分块加上解析器解码的
内容；提取结束时，无论成功或失败，临时文件都会被删除。聊天图像与伙伴帧同样从
这种临时文件解码，因此内存中只有解码后的图像与小型的重新编码结果。仍有三种
输入会整份读入，因为使用方需要单个缓冲区：纯文本原始文件（解码为单个字符串，受
上传上限约束）、以内联方式发送给视觉提供方的图像，以及附在 agent 回合中的聊天
图像。

代码、注释和文档以英语编写，英语为规范版本。界面和本 README 也提供完整的
繁体中文与简体中文翻译，并与英文源一起更新。
