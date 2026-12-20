# 系统架构

[English](../architecture.md) · [繁體中文](../zh-TW/architecture.md) · **简体中文**

## Apsor Archive 是什么

Apsor Archive 是为家庭或小型团队打造的私人记忆之家。你放入文件（照片、PDF、笔记、电子表格）并写下记忆。系统会读取它们、切成可搜索的小段落，让你用日常语言搜索或提问。AI 图书馆员会根据你自己的资料回答，并指出用了哪些段落。它运行在你掌控的机器上，每个账号都有自己的私人档案，设计上没有任何隐藏之处：[延伸阅读](#延伸阅读)中链接的文档会说明每个数据表、任务与工具。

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

   api 与 worker ──▶ AI 供应商（聊天、嵌入、网络搜索／抓取、MCP 服务器）
```

- **PostgreSQL 是事实来源。** 账号、元数据、提取的文本、向量、记忆、对话与可持久化的任务队列都在这里。
- **Valkey 是可丢弃的。** 它负责缓存并传递进度事件；丢失它不会失去任何永久数据。
- **RabbitMQ 只是提醒。** 它让 worker 快速醒来；唯一的任务账本是 PostgreSQL 中的任务表，所以消息丢了也无妨。
- **对象存储存放原始字节**，绝不放在 PostgreSQL。
- **worker 是独立的进程**，负责耗时的工作，让请求保持快速。

详情：[存储](./storage.md)与[后台工作](./background-work.md)。

## 一次请求：提出问题

1. 浏览器带着会话 cookie，把问题发到 `/api/v1`。
2. 认证依赖项查询 cookie（`user_session` 中只存令牌的 SHA-256 哈希），找出账号及其角色。
3. 请求以不可登录的 `apsor_app` 角色开启数据库事务，并为该事务设置 `app.user_id` / `app.user_role`。从此刻起，PostgreSQL 本身只会显示调用者自己的数据行。
4. 路由器校验输入并调用服务。服务决定该做什么，并调用仓库执行 SQL。
5. 对于代理问题，API 会启动一次**代理运行**：保存问题，然后在账号的聊天模型与工具（搜索档案、读取文件、保存记忆……）之间循环。搜索先按语义召回段落，再用关键字评分重新排序。运行过程不会在整个生命周期中持有请求范围的数据库会话。事件会实时流式返回浏览器。
6. 回答会引用段落（`[file:id#chunk]`），并保存在对话记录中。

请见[代理](./agent.md)与[分块与检索](./chunks-and-retrieval.md)。

## 一次上传：添加文件

1. 浏览器把文件 POST 到 `POST /api/v1/files/async`。内容以 1 MiB 为单位读取，并在流式传输期间执行上传上限。
2. API 以不透明的键（`users/{user_id}/files/{2 hex}/{32 hex}{ext}`；可见的文件库路径不在键中）把字节写入对象存储，并在 PostgreSQL 创建一条可持久化的 `file_ingest_job` 数据行。接着向 RabbitMQ 发出唤醒提示并立即返回。
3. **worker** 领取任务（特权维护会话可以跨账号领取任务，之后切换到任务所有者的上下文），提取文本（PDF、DOCX、PPTX、电子表格、带视觉识别的图片等），切成分块，还可以请辅助模型为每个分块写一段简短的上下文，计算嵌入，并写入 `chunk` 数据行（文本与嵌入）。
4. 只有在任务发布时，新的文件版本才会成为当前版本。进度通过 Valkey 事件显示在浏览器中。
5. 若出错（例如嵌入供应商额度用完），分块文本仍会保存，嵌入则保持待处理。等补填循环填入向量后，该段落才能被搜索到。

请见[存储](./storage.md)、[后台工作](./background-work.md)与[分块与检索](./chunks-and-retrieval.md)。

## 技术栈

| 层次 | 选择 |
|---|---|
| API | Python 3.13、FastAPI、SQLAlchemy 2 async、Alembic、psycopg 3 |
| 存储 | PostgreSQL 17 搭配 pgvector（fp16 `halfvec` 嵌入，由 root 选择 HNSW 索引或精确扫描），并以 `pg_trgm` 进行路径模糊搜索；原始字节位于 RustFS（默认）、Cloudflare R2、任何 S3 兼容存储桶或本地磁盘 |
| 缓存 | Valkey／兼容 Redis，附内存内回退 |
| 队列提示 | RabbitMQ（`apsor.ingest`），可选 |
| 检索 | 精确的 pgvector 内积召回（本地嵌入模型或 OpenAI 兼容的嵌入 API）、对 CJK 双字组与拉丁单词做内存中 BM25、RRF |
| AI | DeepSeek `deepseek-flash`、Anthropic Claude、OpenAI GPT、Google Gemini，或任何 OpenAI 兼容的聊天端点；DeepSeek、OpenAI 与 OpenAI 兼容的聊天、视觉和嵌入调用使用官方的 `openai` Python SDK，Claude 使用官方的 `anthropic` SDK，Gemini 使用官方的 `google-genai` SDK（其无状态的 Interactions API） |
| 前端 | React 19、TypeScript、Vite、React Router、React Query、Orval |
| 部署 | 搭配 Caddy 与 Cloudflare Tunnel 的 Docker Compose，或端口 8080 的家庭网络模式 |

## 组件与各自的职责

| 组件 | 负责 |
|---|---|
| `frontend/` SPA | 英文、繁体中文与简体中文界面；通过 React Query 与由 `frontend/openapi.json` 生成并提交的 Orval 客户端处理服务器状态。在 Docker 镜像内编译。 |
| `api`（`backend/app/main.py`） | 认证、账号、`/api/v1` 路由、SPA 回退（API 路由优先）、文件与记忆写入、搜索、持久化代理、设置。 |
| `worker`（`apsor-archive worker`、`backend/app/worker.py`） | 可持久化摄取任务的默认处理者，另外运行嵌入、缩略图、分块范围、索引重建、窗口重新索引、存储清理、聊天上传回填、历史索引器与伙伴生平故事等循环。`APSOR_INGEST_WORKER_ENABLED=true` 会在 API 内运行相同的循环，供单进程开发使用。 |
| PostgreSQL | 每一项持久的事实、行级安全、向量、任务队列。 |
| Valkey | 缓存、进度事件、SVG 渲染缓存。可丢弃。 |
| RabbitMQ | 低延迟的任务唤醒。绝不是第二本账本。 |
| 对象存储 | 原始字节。 |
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
- `backend/app/infrastructure/` 放适配器（数据库会话、缓存、文件、队列、AI 供应商、安全、MCP 客户端）；`backend/app/shared/` 放小型纯辅助函数。
- `uv run lint-imports` 会强制执行 `backend/pyproject.toml` 中的契约：服务、领域、协议与仓库不导入 Web 框架；领域是纯的；服务通过协议访问持久层与适配器；任何切片都不会深入另一个切片的内部。前端则由 `bun run check:boundaries` 强制执行工作区边界。

完整的项目结构与检查项目请见[开发](./development.md)。

## 安全模型简述

简单来说：一个 root 账号管理人员与全局设置，每个账号都有自己的私人档案，而数据库本身会拒绝把一个账号的数据行显示给另一个账号。

- **一个 root，多个账号。** 只存在一个 `root` 账号（由部分唯一索引强制）；其他人都是普通 `user`。root 管理账号与全局运行设置，但**不是**数据超级用户，无法通过普通 API 查询读取其他账号的档案。
- **会话。** 密码以 Argon2 哈希。会话令牌只以 SHA-256 哈希存在 `user_session`；cookie 为 HttpOnly、SameSite=Lax，并在 HTTPS 后方设为 Secure。
- **行级安全（RLS）作为后盾。** 每个私有数据行都带有 `user_id`，复合 `(id, user_id)` 外键让关联留在同一个账号内，`apsor_app` 角色上强制的 RLS 即使在服务忘了加过滤时，也会拒绝跨账号读写。认证数据表不在 RLS 内（登录发生在用户存在之前）；全局配置数据表为所有人可读、root 可写。请见[数据模型](./data-model.md)。
- **加密的供应商密钥。** 保存在数据库中的 API 密钥会加密存放（Fernet），绝不记录、绝不以明文返回，也绝不放进 URL。R2 凭据以只读方式挂载，不会成为环境变量。
- **受信任的恢复。** root 可以重置密码，也可以明确地模拟某个账号。模拟是可见的，使用有标记的目标会话，结束时需要 root 密码。请把 root 视为信任级别最高的凭据；RLS 不是对抗恶意 root 的保护。
- **狭窄且有文档记载的例外。** 与指名账号只读共享单个文件或文件夹子树（`file_share`，只在“与我共享”服务内读取，该服务也让接收者搜索被共享文件的当前片段）；图书馆员的全局故事记忆（每个已登录账号可读，只有 root 可写）；带有加密静态标头的每账号 MCP 服务器；伙伴管理（root 可看伙伴数据表，并有访问记录，绝不包含档案数据表）；以及存储清理（root 只看到每账号的计数）。其他档案数据表都没有共享或管理策略。
- **AI 端点是每账号指派。** 账号被指派 AI 端点（`chat_provider_config` 的数据行）；模型、推理强度与密钥都在端点上，由 root 全局管理。

完整模型与威胁说明请见[安全与隐私](./security.md)。

## 语言政策

英语为规范版本：代码、注释、文档、提交信息与 pull request 都以英语编写。界面与每份文档都提供完整的繁体中文（zh-TW）与简体中文（zh-CN）翻译，并与英文源一起更新。用户的档案内容、文件名、引用与模型输出绝不翻译。

## 检索简述

搜索以向量优先，分三个步骤找出段落。查询只嵌入一次，并通过 PostgreSQL 内的内积搜索（默认为精确扫描，或 pgvector 的 HNSW 索引）为每个来源种类各自召回最接近的 256 个当前段落。接着只对这些段落，在内存中以 CJK 双字组与拉丁单词计算 **BM25** 关键字评分（BM25 按段落的词与查询的吻合程度排序）；数据库中不存储任何关键字索引。最后，**倒数排名融合**（RRF）合并向量顺序与 BM25 顺序，每类来源各自保留一份靠前的结果列表，避免摘要被文件分块挤掉。另一条通道以 256 字符窗口，对对话历史做同样的处理。嵌入模型是必需的：没有查询向量时搜索不会返回任何结果，而嵌入失败的分块虽会立即存储，却要等 worker 的 `EmbeddingBackfill` 循环补上向量后才能被搜索到。细节与设计理由：[分块与检索](./chunks-and-retrieval.md)。

### 文件片段的上下文检索

从文档中段切出的分块，常缺少点明主题的词。仅针对文件分块，worker 可以请账号的辅助聊天模型为每个分块写一段简短上下文（输出最多 100 个 token），并存入 `chunk.context`。原始的 `chunk.content` 绝不改变；嵌入与 BM25 评分都使用上下文加内容。它绝不会让摄取失败。完整说明请见[分块与检索](./chunks-and-retrieval.md)；补填命令请见[配置](./configuration.md#上下文检索)。

### 文件片段的页码

来自 PDF、PPTX 幻灯片与 DOCX 文件的文件分块，可以记录文本所在的页码（`chunk.page_start` / `chunk.page_end`，从 1 起算）。代理结果与引用标签会显示页码，打开被引用的文件时查看器会从该页开始。完整说明请见[分块与检索](./chunks-and-retrieval.md)；重新索引较旧文件的说明请见[配置](./configuration.md#页码重新索引)。

## 嵌入常见问题

### 我需要嵌入模型吗

需要。搜索以向量优先，因此每个分块都需要嵌入，没有查询向量的搜索不会返回任何结果。Compose 已经为你运行了一个。

**默认：内置的小型模型。** `docker-compose.yml` 会运行一个 `embedding` 服务，使用 `blink-multilingual-64M`
（MIT 许可、256 维，用官方 model2vec 库运行，约 550 MiB 内存）。它不需要密钥、不开放主机端口，镜像构建后也不需要联网，
所以运行 `docker compose up -d --build` 就够了。

**更强的本地模型。** 把 a8m 覆盖文件加入 `.env` 的 `COMPOSE_FILE`，即可换成 `bekko-embedding-v1-a8m`
（384 维、用官方 sentence-transformers 库的 OpenVINO CPU 后端运行、空闲约 1 GiB 内存、处理长分块后峰值约 2.5 GiB、重新嵌入时每秒约 10 个分块）：

```bash
COMPOSE_FILE=docker-compose.yml:docker-compose.embedding-a8m.yml
docker compose up -d --build
```

**外部的 OpenAI 兼容嵌入 API。** 把 `docker-compose.embedding-external.yml` 加入 `COMPOSE_FILE`，
即可停止本地服务并移除它的默认值，然后在设置 -> 供应商注册表 -> 嵌入中配置该 API（推荐；密钥会加密存储），
或写在以只读方式挂载的 `.secrets/openai.env`。根目录 `.env` 中的 `APSOR_EMBEDDING_*` 不会传进容器。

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

在配置好 API 之前，搜索不会有任何结果，上传的文件也会等待嵌入。在设置页选择的供应商始终优先于 Compose 默认值。
详情见[配置](./configuration.md#选择嵌入模型)。

嵌入模型更换后，worker 会自行重新嵌入现有分块，然后重建向量索引；期间搜索持续可用，覆盖已重新嵌入的分块。见[后台工作](./background-work.md#411-向量维护)。

### 什么是带符号哈希嵌入器

它是代码中离线的默认值，只作为薄弱的后备保留，**不建议使用**。它是一个确定性的特征哈希向量化器，不是训练过的神经网络模型。每个词元（CJK 双字组、拉丁单词或拉丁三字符序列）都会以 BLAKE2b 哈希到 384 个桶之一。哈希摘要的一个比特会成为正负号，因此碰撞会部分抵消，而不是总是叠加在一起。桶值会累积，向量则会进行 L2 归一化。

```text
token -> BLAKE2b -> bucket 0..383 + sign(+1/-1) -> accumulate -> normalize
```

结果：

- **没有模型下载、没有 GPU、没有密钥。** 它在 CPU 上运行，每个分块只需几微秒，且每个向量只需几 KB 的内存。
- **词汇层面，而非语义。** `car` 与 `automobile` 是不同的词元，因此召回效果仅略优于词语重叠，向量优先的搜索也会继承这一弱点。想要好的结果，请使用真正的嵌入模型。
- **确定性。** 相同的文本永远产生相同的向量，这让摄取与测试可重现。

## 数据模型简述

模式遵循三条规则：来源元数据放在其所属数据表，统一的 chunk 数据表只存来源键，且每个私有数据行都恰好有一位所有者。文件、文件夹、记忆、摘要与代理历史条目都喂入同一个 `chunk` 数据表（文本加嵌入，不存储关键字索引）。应用共有 57 个数据表。私有数据表带有 `user_id` 并强制行级安全；全局配置数据表为所有人可读、root 可写；认证数据表（`app_user`、`user_session`）位于 RLS 之外，因为登录发生在用户上下文存在之前。唯一仅限 root 的数据表是 `storage_cleanup_run`。每个数据表及其访问类别都记载于[数据模型](./data-model.md)。

## 原始字节简述

原始字节不会存放在 PostgreSQL 中。它们位于本地磁盘、私有 Cloudflare R2 存储桶，或 S3 兼容存储桶（默认为 RustFS），由 `file.storage_backend` 按文件选择。存储键是不透明的，因此可见的文件库路径可以改变而不动到字节；提取出的分块则留在 PostgreSQL。包含版本、纸篓、清除与清理在内的细节，请见[存储](./storage.md)。

### 流式传输与内存使用

上传与下载以 1 MiB 的分块流式传输原始字节，而不是把整个文件加载到内存。
`POST /files/async`、已弃用的同步 `POST /files`、聊天上传与伙伴帧都逐块读取
请求体，并在流式传输期间执行各自的上传上限：超过上限的上传会在超出上限的第一个
字节处停止，并返回与之前相同的 `413` 错误。在本地磁盘上，每次写入都先写到目标文件夹中的临时文件，
直到最后一个分块完成后才通过重命名放到位。在 R2 与 S3 兼容存储上，小于一个
8 MiB 分段的文件以单个请求写入；较大的文件使用 8 MiB 分段的 S3 multipart
upload，任何失败、拒绝或被取消的请求都会中止该 multipart upload，因此不会
留下不完整的对象或孤立的分段。内联内容、附件下载、共享文件下载与文件夹 ZIP
都从存储流式读取，HTTP `Range` 请求则由后端自身的范围读取提供（磁盘上的 seek、
对象存储上的范围 `GET`）；存储端自行拒绝的范围（S3 `InvalidRange`）会以 `416`
与 `Content-Range: bytes */size` 响应，而不会被当作存储服务中断。文件夹复制、
单个文件复制与复制共享项目，都会从一个已存储对象流式写入
另一个，并在传输途中计算哈希。

需要随机访问完整文件的解析器（PDF、DOCX、PPTX、电子表格、缩略图与图像解码）
不会收到放在内存中的原始文件。提取 worker 与同步 `POST /files` 会把原始文件流式
写入私有临时文件，再把它的路径交给解析器，因此内存中只有一个分块加上解析器解码的
内容；提取结束时，无论成功或失败，临时文件都会被删除。随聊天消息发送的图像与伙伴帧同样从
这种临时文件解码，因此内存中只有解码后的图像与小型的重新编码结果。仍有三种
输入会整份读入，因为使用方需要单个缓冲区：纯文本原始文件（解码为单个字符串，受
上传上限约束）、以内联方式发送给视觉提供方的图像，以及随聊天消息发送的图像
副本。

### 让事件循环保持顺畅

API 用同一个 asyncio 事件循环处理所有请求、SSE 流与 Agent 运行，因此任何运行一段时间的同步函数都会拖慢它们全部。每个进程（API 与工作进程）因此保有一个有上限的线程池专门处理纯 CPU 工作（`APSOR_CPU_WORKERS` 个线程，默认 `min(2, CPU 数)`），由 `bootstrap.py` 创建，以 `state.cpu_runner` 交给服务使用。每个搜索池（文件、记忆、摘要、历史，以及 Agent 自己的记忆池）在内存中的 BM25 重新排序都在那里以纯字符串运行；数据行先在循环上读出，数据库会话或 ORM 对象从不进入线程。纯 Python 函数运行时仍持有 GIL，所以线程池不会让它变快；它让循环每隔几毫秒就能轮到一次，而不必等整个函数跑完。重新排序的文本规范化也改为每个字符只分类一次，之后以 C 的速度转换整个字符串，让重新排序便宜约五分之一，产生的词项完全相同。

另有两项改动让 Agent 的一个步骤不再卡住循环。一个步骤只加载一次对话记录，并在压缩检查、上下文与状态测量之间重复使用（过去会把整段对话加载三次；条目只会追加，中间也不会写入任何东西）。这次加载以文本读出条目的 JSON 列：查询在循环上运行，把 JSON 解码成对话记录条目则以纯字符串在 CPU 线程池上运行，让长对话数十毫秒的解码不占用循环（历史索引器与回填在工作进程中读取条目，保持不变）。DeepSeek 的官方 token 计数改用分词器会释放 GIL 的批量调用，在工作线程上一次编码一段 64,000 字符；原来的调用每段会持有 GIL 约 40 毫秒。两种做法的结果、工具结果与发给模型的上下文都逐字节相同（`tests/test_event_loop_offload.py`）。

三种 INFO 日志行说明时间花在哪里，沿用 `key=value` 格式，且从不包含用户文本：`search phases`（缓存键与查询、查询嵌入、各池的召回、分块计数、重新排序、补全数据、写入缓存）、`search_knowledge phases`（搜索、生成工具结果、历史标签）与 `agent tool phases`（工具本身与一旁伙伴的回想），以及每次调用提供商前的 `agent step phases`（加载对话记录、补充内容、构建上下文、计数计划与官方计数、压缩检查（包含它自己的加载与计数）、提供的工具、状态块与请求）。同时进行的阶段分别计时，所以一行的各项加总可能超过它的 `total_ms`。

API 也运行一个事件循环延迟监视器：一个每次睡 250 毫秒的计时器，醒来时若晚了至少 `APSOR_EVENT_LOOP_LAG_WARN_MS`（默认 100，`0` 关闭），就以 WARNING 记录 `event loop lag lag_ms=... threshold_ms=...`。出现这一行代表有东西占住了循环，当时进行中的每个请求都跟着等待。

## 延伸阅读

| 文档 | 内容 |
|---|---|
| [数据模型](./data-model.md) | 每个数据表，分组并附上访问类别（RLS、认证、全局配置、共享故事数据行、共享）。 |
| [分块与检索](./chunks-and-retrieval.md) | 文本如何变成带有字符范围与页码的分块、上下文检索、嵌入，以及向量优先、搭配内存中 BM25 与 RRF 的搜索。 |
| [记忆与上下文](./memory-and-context.md) | 统一的记忆数据表、摘要、时间线、代理记录、仅追加的上下文与压缩。 |
| [存储](./storage.md) | 文件库路径与存储键、后端、版本、文件夹、纸篓、清除、清理、共享与聊天上传。 |
| [代理](./agent.md) | 运行循环、工具目录、`file_id` 寻址、批准与图书馆员权限、网络与 MCP。 |
| [代理工具](./agent-tools.md) | 每个代理工具的完整参考：参数、结果、错误码、批准与示例。 |
| [后台工作](./background-work.md) | 摄取任务、worker 与每个后台循环、RabbitMQ、Valkey 缓存与 SVG 沙箱。 |
| [功能详解](./features.md) | 产品逐页的功能。 |
| [配置](./configuration.md) | 供应商、每个账号的模型、代理与摄取设置。 |
| [部署](./deployment.md) | 一步步安装、家庭网络、存储、更新。 |
| [开发](./development.md) | 本地环境、检查、项目结构。 |
| [安全与隐私](./security.md) | 账号隔离、密钥与有文档记载的例外。 |
| [Cloudflare Tunnel](../cloudflare-tunnel.md) | 无需开放端口即可发布档案（英文）。 |
