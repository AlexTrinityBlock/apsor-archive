# 系统架构

[English](../architecture.md) · [繁體中文](../zh-TW/architecture.md) · **简体中文**

## Apsor Archive 是什么

Apsor Archive 是为家庭或小型团队打造的私人记忆之家。你放入文件（照片、PDF、笔记、电子表格）并写下记忆。系统会读取它们、切成小段可搜索的段落，让你用日常语言搜索或提问。AI 图书馆员会根据你自己的资料回答，并指出用了哪些段落。它运行在你掌控的机器上，每个账号都有自己的私人档案，设计上没有任何隐藏之处：[延伸阅读](#延伸阅读)中链接的文档会说明每个数据表、任务与工具。

本页是整套系统的前门：展示整体面貌，追踪一次请求与一次上传在系统中的流程，说明各组件及其职责，介绍代码的组织方式，并简述安全模型。每个更深入的主题都有各自的文档。

## 整体面貌

```text
 浏览器（React 单页应用）
        │  HTTPS
        ▼
 Cloudflare Tunnel ──▶ Caddy（反向代理）        （家庭网络：浏览器 ──▶ Caddy／端口 8080）
                          │
                          ▼
              ┌──────────────────────┐        ┌────────────────────────┐
              │ api  (FastAPI)       │        │ worker                 │
              │  /api/v1  + SPA      │        │  摄取任务、补填循环、
              │  代理运行、搜索      │        │  清理、历史索引器
              └─┬──────┬──────┬────┬─┘        └─┬──────┬──────┬────┬───┘
                │      │      │    │            │      │      │    │
                ▼      ▼      ▼    ▼            ▼      ▼      ▼    ▼
         PostgreSQL  Valkey  RabbitMQ  对象存储     （两个进程共用这四者）
         （事实来源、 （缓存、  （唤醒    （原始字节：
          RLS、        进度总线） 提示）  RustFS / R2 / S3 / 本地磁盘）
          pgvector）

   api 与 worker ──▶ AI 提供商（聊天、嵌入、网络搜索／抓取、MCP 服务器）
```

- **PostgreSQL 是事实来源。** 账号、元数据、提取的文本、向量、记忆、对话与可持久化的任务队列都在这里。
- **Valkey 是可丢弃的。** 它负责缓存并传递进度事件；丢失它不会失去任何永久数据。
- **RabbitMQ 只是提醒。** 它让 worker 快速醒来；唯一的任务账本是 PostgreSQL 中的任务表，所以消息丢失也无妨。
- **对象存储存放原始字节**，绝不放在 PostgreSQL。
- **worker 是独立的进程**，负责耗时的工作，让请求保持快速。

详情：[存储](./storage.md)与[后台工作](./background-work.md)。

## 一次请求：提出问题

1. 浏览器带着会话 cookie，把问题发到 `/api/v1`。
2. 认证依赖项查询 cookie（`user_session` 中只存令牌的 SHA-256 哈希），找出账号及其角色。
3. 请求以不可登录的 `apsor_app` 角色开启数据库事务，并为该事务设置 `app.user_id` / `app.user_role`。从此刻起，PostgreSQL 本身只会显示调用者自己的数据行。
4. 路由器校验输入并调用服务。服务决定该做什么，并调用仓库执行 SQL。
5. 对于代理问题，API 会启动一次**代理运行**：保存问题，然后在账号的聊天模型与工具（搜索档案、读取文件、保存记忆……）之间循环。搜索结合关键字与向量匹配。运行过程不会在整个生命周期中持有请求范围的数据库会话。事件会实时流式返回浏览器。
6. 回答会引用段落（`[file:id#chunk]`），并保存在对话记录中。

请见[代理](./agent.md)与[分块与检索](./chunks-and-retrieval.md)。

## 一次上传：添加文件

1. 浏览器把文件 POST 到 `POST /api/v1/files/async`。内容以 1 MiB 为单位读取，并在流式传输期间执行上传上限。
2. API 以不透明的键（`users/{user_id}/files/{2 hex}/{32 hex}{ext}`；可见的文件库路径不在键中）把字节写入对象存储，并在 PostgreSQL 创建一条可持久化的 `file_ingest_job` 数据行。接着向 RabbitMQ 发出唤醒提示并立即返回。
3. **worker** 领取任务（特权维护会话可以跨账号领取任务，之后切换到任务所有者的上下文），提取文本（PDF、DOCX、PPTX、电子表格、带视觉识别的图片等），切成分块，可选择请辅助模型为每个分块写一段简短上下文，计算嵌入，并写入 `chunk` 与 `chunk_ngram` 数据行。
4. 只有在任务发布时，新的文件版本才会成为当前版本。进度通过 Valkey 事件显示在浏览器中。
5. 若出错（例如嵌入提供商额度用完），文本与关键字索引仍会保存，向量稍后由补填循环补上。

请见[存储](./storage.md)、[后台工作](./background-work.md)与[分块与检索](./chunks-and-retrieval.md)。

## 技术栈

| 层次 | 选择 |
|---|---|
| API | Python 3.13、FastAPI、SQLAlchemy 2 async、Alembic、psycopg 3 |
| 存储 | PostgreSQL 17 搭配 pgvector（`vector`/`halfvec` 嵌入，不使用近似索引），并以 `pg_trgm` 进行路径模糊搜索；原始字节位于 RustFS（默认）、Cloudflare R2、任何 S3 兼容存储桶或本地磁盘 |
| 缓存 | Valkey／兼容 Redis，附内存内回退 |
| 队列提示 | RabbitMQ（`apsor.ingest`），可选 |
| 检索 | CJK 双字组 + 拉丁词元 n-gram、BM25、精确的 pgvector 余弦召回（带符号哈希或托管的嵌入模型）、RRF |
| AI | DeepSeek `deepseek-flash`、Anthropic Claude，或任何 OpenAI 兼容的聊天端点 |
| 前端 | React 19、TypeScript、Vite、React Router、React Query、Orval |
| 部署 | 搭配 Caddy 与 Cloudflare Tunnel 的 Docker Compose，或端口 8080 的家庭网络模式 |

## 组件与各自的职责

| 组件 | 负责 |
|---|---|
| `frontend/` SPA | 英文、繁体中文与简体中文界面；通过 React Query 与由 `frontend/openapi.json` 生成并提交的 Orval 客户端处理服务器状态。在 Docker 镜像内编译。 |
| `api`（`backend/app/main.py`） | 认证、账号、`/api/v1` 路由、SPA 回退（API 路由优先）、文件与记忆写入、搜索、持久化代理、设置。 |
| `worker`（`apsor-archive worker`、`backend/app/worker.py`） | 可持久化摄取任务的默认处理者，另外运行嵌入、缩略图、分块范围、索引重建、存储清理、对话附件清理、历史索引器与伙伴生平故事等循环。`APSOR_INGEST_WORKER_ENABLED=true` 会在 API 内运行相同的循环，供单进程开发使用。 |
| PostgreSQL | 每一项持久的事实、行级安全、向量、任务队列。 |
| Valkey | 缓存、进度事件、SVG 渲染缓存。可丢弃。 |
| RabbitMQ | 低延迟的任务唤醒。绝不是第二本账本。 |
| 对象存储 | 原始字节与对话附件。 |
| Caddy + Cloudflare Tunnel | 终止 TLS 的入口，无需开放端口；Caddy 代理到 `api`。 |

两个进程都在 `backend/app/bootstrap.py` 中创建共用资源（数据库、缓存、进度总线、存储、密钥加密器、AI 运行时），并通过 `app.state` 提供。

## 代码布局：垂直切片

后端代码按功能分组，而不是按技术层次。`backend/app/module/` 下的每个切片（`knowledge`、`agent`、`auth`、`companion`、`mcp`、`prompt`、`web_research`）都有相同的文件夹：`router`、`schema`、`service`、`repository`、`model`、`domain`、`protocol`、`exception`，以及 `dependencies.py`。

```text
请求 ─▶ router ─▶ service ─▶ repository ─▶ PostgreSQL
        (HTTP)    (规则)      (SQL)
                   │
                   └─▶ domain（纯函数）／ protocols（适配器）
```

- **router** 只处理 HTTP。**service** 持有规则，绝不导入 FastAPI。**repository** 负责 SQL。**domain** 模块是纯逻辑。
- 每个切片自行组装自己的依赖项。跨切片的接线只发生在 `dependencies.py`（以及入口层的 `bootstrap.py`）。
- `backend/app/infrastructure/` 放适配器（数据库会话、缓存、文件、队列、AI 提供商、安全、MCP 客户端）；`backend/app/shared/` 放小型纯辅助函数。
- `uv run lint-imports` 会强制执行 `backend/pyproject.toml` 中的契约：服务、领域、协议与仓库不导入 Web 框架；领域是纯的；服务通过协议访问持久层与适配器；任何切片都不会深入另一个切片的内部。前端则由 `bun run check:boundaries` 强制执行工作区边界。

完整的项目结构与检查项目请见[开发](./development.md)。

## 安全模型简述

简单来说：一个 root 账号管理人员与全局设置，每个账号都有自己的私人档案，而数据库本身会拒绝把一个账号的数据行显示给另一个账号。

- **一个 root，多个账号。** 只存在一个 `root` 账号（由部分唯一索引强制）；其他人都是普通 `user`。root 管理账号与全局运行设置，但**不是**数据超级用户，无法通过普通 API 查询读取其他账号的档案。
- **会话。** 密码以 Argon2 哈希。会话令牌只以 SHA-256 哈希存在 `user_session`；cookie 为 HttpOnly、SameSite=Lax，并在 HTTPS 后方设为 Secure。
- **行级安全（RLS）作为后盾。** 每个私有数据行都带有 `user_id`，复合 `(id, user_id)` 外键让关联留在同一个账号内，`apsor_app` 角色上强制的 RLS 即使在服务忘了加过滤时，也会拒绝跨账号读写。认证数据表不在 RLS 内（登录发生在用户存在之前）；全局配置数据表为所有人可读、root 可写。请见[数据模型](./data-model.md)。
- **加密的提供商密钥。** 保存在数据库中的 API 密钥会加密存放（Fernet），绝不记录、绝不以明文返回，也绝不放进 URL。R2 凭据以只读方式挂载，不会成为环境变量。
- **受信任的恢复。** root 可以重置密码，也可以明确地模拟某个账号。模拟是可见的，使用有标记的目标会话，结束时需要 root 密码。请把 root 视为最高信任的凭据；RLS 不是对抗恶意 root 的保护。
- **狭窄且有文档记载的例外。** 与指名账号只读共享单个文件或文件夹子树（`file_share`，只在“与我共享”服务内读取）；图书馆员的全局故事记忆（每个已登录账号可读，只有 root 可写）；带有加密静态标头的每账号 MCP 服务器；伙伴管理（root 可看伙伴数据表，并有访问记录，绝不包含档案数据表）；以及存储清理（root 只看到每账号的计数）。其他档案数据表都没有共享或管理策略。
- **AI 端点是每账号指派。** 账号被指派 AI 端点（`chat_provider_config` 的数据行）；模型、推理强度与密钥都在端点上，由 root 全局管理。

完整模型与威胁说明请见[安全与隐私](./security.md)。

## 语言政策

英语为规范版本：代码、注释、文档、提交信息与 pull request 都以英语编写。界面与每份文档都提供完整的繁体中文（zh-TW）与简体中文（zh-CN）翻译，并与英文源一起更新。用户的档案内容、文件名、引用与模型输出绝不翻译。

## 检索简述

搜索以三个步骤找出段落。文本经规范化后，以 CJK 双字组与拉丁单词建立索引，供 **BM25** 关键字评分使用（BM25 依段落的词与查询的吻合程度排序）。每个分块也有一个以 pgvector 存在 PostgreSQL 的嵌入向量，召回是在数据库内的精确扫描（不使用近似索引）。最后，**倒数排名融合**（RRF）合并关键字与向量的排名，每种来源各自保留一份前段名单，让摘要不会被文件分块挤掉。另一条通道以 256 字符窗口搜索对话历史。若向量召回不可用，仍会返回 BM25 结果；嵌入失败绝不会丢失段落：其文本与 n-gram 会立即保存，向量稍后由 worker 的 `EmbeddingBackfill` 循环补上。详情：[分块与检索](./chunks-and-retrieval.md)。

### 文件片段的上下文检索

从文档中段切出的分块，常缺少点明主题的词。仅针对文件分块，worker 可以请账号的辅助聊天模型为每个分块写一段简短上下文（输出最多 100 个 token），并存入 `chunk.context`。原始的 `chunk.content` 绝不改变；嵌入与关键字索引由上下文加内容构建。它绝不会让摄取失败。完整说明请见[分块与检索](./chunks-and-retrieval.md)；补填命令请见[配置](./configuration.md#上下文检索)。

### 文件片段的页码

来自 PDF、PPTX 幻灯片与 DOCX 文件的文件分块，可以记录其文本所属的页码（`chunk.page_start` / `chunk.page_end`，从 1 起算）。代理结果与引用标签会显示页码，打开被引用的文件时查看器会从该页开始。完整说明请见[分块与检索](./chunks-and-retrieval.md)；重新索引较旧文件的说明请见[配置](./configuration.md#页码重新索引)。

## 嵌入常见问题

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

## 数据模型简述

模式遵循三条规则：来源元数据放在其所属数据表，统一的 chunk 数据表只存来源键，且每个私有数据行都恰好有一位所有者。文件、文件夹、记忆、摘要与代理历史条目都喂入同一个 `chunk` 数据表（`chunk_ngram` 是关键字索引）。应用共有 57 个数据表。私有数据表带有 `user_id` 并强制行级安全；全局配置数据表为所有人可读、root 可写；认证数据表（`app_user`、`user_session`）位于 RLS 之外，因为登录发生在用户上下文存在之前。唯一仅限 root 的数据表是 `storage_cleanup_run`。每个数据表及其访问类别都记载于[数据模型](./data-model.md)。

## 原始字节简述

原始字节不会存放在 PostgreSQL 中。它们位于本地磁盘、私有 Cloudflare R2 存储桶，或 S3 兼容存储桶（默认为 RustFS），由 `file.storage_backend` 按文件选择。存储键是不透明的，因此可见的文件库路径可以改变而不动到字节；提取出的分块及其 n-gram 则留在 PostgreSQL。包含版本、纸篓、清除与清理在内的细节，请见[存储](./storage.md)。

### 流式传输与内存使用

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

## 延伸阅读

| 文档 | 内容 |
|---|---|
| [数据模型](./data-model.md) | 每个数据表，分组并附上访问类别（RLS、认证、全局配置、共享故事数据行、共享）。 |
| [分块与检索](./chunks-and-retrieval.md) | 文本如何变成带有字符范围与页码的分块、上下文检索、嵌入，以及 BM25 + 向量 + RRF 搜索。 |
| [记忆与上下文](./memory-and-context.md) | 统一的记忆数据表、摘要、时间线、代理记录、仅追加的上下文与压缩。 |
| [存储](./storage.md) | 文件库路径与存储键、后端、版本、文件夹、纸篓、清除、清理、共享与对话附件。 |
| [代理](./agent.md) | 运行循环、工具目录、`file_id` 寻址、审批与图书馆员权限、网络与 MCP。 |
| [代理工具](./agent-tools.md) | 每个代理工具的完整参考：参数、结果、错误码、审批与示例。 |
| [后台工作](./background-work.md) | 摄取任务、worker 与每个后台循环、RabbitMQ、Valkey 缓存与 SVG 沙箱。 |
| [功能详解](./features.md) | 产品逐页的功能。 |
| [配置](./configuration.md) | 提供商、每个账号的模型、代理与摄取设置。 |
| [部署](./deployment.md) | 一步步安装、家庭网络、存储、更新。 |
| [开发](./development.md) | 本地环境、检查、项目结构。 |
| [安全与隐私](./security.md) | 账号隔离、密钥与有文档记载的例外。 |
| [Cloudflare Tunnel](../cloudflare-tunnel.md) | 无需开放端口即可发布档案（英文）。 |
