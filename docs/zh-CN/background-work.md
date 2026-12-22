# 后台作业与支撑服务

[English](../background-work.md) · [繁體中文](../zh-TW/background-work.md) · **简体中文**

## 这是什么、为什么需要它

当你上传一份 30 页的 PDF，档案馆有一大堆耗时的工作要做：读取每一页（有时要用视觉模型）、把文字切成小段、请嵌入（embedding）模型为每一段算出向量、画一张小预览图，再把一切写下来。这可能花上几秒到好几分钟，而网页请求不该等那么久，所以网页服务器只做快的那一部分：存下原始字节、写入一行“请处理这个文件”的数据，然后立刻响应。另一个程序，也就是 **worker**，会把这一行接过去，做慢的那一部分。

这一行称为一个**任务（job）**。所有任务构成任务队列，存放在 PostgreSQL（`file_ingest_job` 表）。PostgreSQL 是唯一记得“有哪些任务、做到哪里”的地方。另有两个辅助服务让系统更快，但两者都不是事实的来源：

- **RabbitMQ** 是可选的门铃。任务一进入队列就按铃通知 worker，让它不必等到下一次轮询。门铃坏了或根本没有，worker 也只是每秒查一次数据库。
- **Valkey**（与 Redis 兼容的内存存储）是用完即弃的笔记本，存放缓存与实时进度消息。它被清空或连不上时什么都不会丢失，只是在重新填满之前稍微慢一点。

除了摄取（ingestion），worker 还会运行几个小型的内务循环（为对话历史建立索引、给旧文件补缩略图、补上缺少的嵌入向量等等）。下面逐一说明，并解释每个循环如何留在单个账号的隐私边界内，以及 worker 在中途被终止时会发生什么。

相关文档：[系统架构](./architecture.md)、[配置](./configuration.md)、[功能详解](./features.md)、[安全与隐私](./security.md)、[分块与检索](./chunks-and-retrieval.md)、[存储](./storage.md)。

## 目录

1. [各个进程与分工](#1-各个进程与分工)
2. [摄取管线](#2-摄取管线)
3. [重新摄取与文本任务](#3-重新摄取与文本任务)
4. [worker 运行的每个循环](#4-worker-运行的每个循环)
5. [显式的维护命令](#5-显式的维护命令)
6. [Valkey](#6-valkey)
7. [RabbitMQ](#7-rabbitmq)
8. [SVG 沙箱](#8-svg-沙箱)
9. [供应商故障绝不让摄取失败](#9-供应商故障绝不让摄取失败)
10. [术语表](#10-术语表)

## 1. 各个进程与分工

```text
 browser ──► API process (FastAPI) ──► PostgreSQL  (the ledger: jobs, files, chunks)
                │      │                   ▲
                │      └─ wake-up ──► RabbitMQ ─┐   (optional hint)
                │                               ▼
                └─ progress events ◄── Valkey ◄── worker process
                                (cache + pub/sub, disposable)
```

| 进程 | 职责 |
| --- | --- |
| API（`api` 服务） | 校验请求、存储原始字节、写入任务行、发出 RabbitMQ 唤醒消息、通过 SSE 转发进度。默认不会去消化队列。 |
| Worker（`worker` 服务、`apsor-archive worker`、`make worker`；代码在 `backend/app/worker.py`） | 领取并运行任务，并运行第 4 节的每个循环。 |

`backend/app/bootstrap.py` 为两个进程创建相同的资源（数据库、缓存、进度总线、存储、密钥加密器、AI 运行时）。worker 再加上 `BackgroundServices`，也就是那组循环。

**单进程开发模式。** 设置 `APSOR_INGEST_WORKER_ENABLED=true`（默认 `false`）时，API 会在自己的进程内一并运行摄取循环、RabbitMQ 消费者、聊天上传回填、历史索引器与存储空间清理 worker（`backend/app/main.py`）。缩略图、嵌入、人生故事、文件索引重建、窗口重新索引、分块范围与向量维护的循环只由专用 worker 启动。两种模式使用同一个 PostgreSQL 队列与同一套租约，所以任何一方都能接手另一方留下的队列。

`apsor-archive worker --once` 让每个循环各运行一次（有 drain 的循环就排空）然后退出，用于测试与调试。

### 循环如何留在单个账号的隐私边界内

每个私有表都启用强制的行级安全（RLS：当连接不是以所有者身份行事时，PostgreSQL 本身就拒绝让它看到该行；见 [安全与隐私](./security.md)）。因此 worker 处处遵循同一个模式：

1. **维护会话（maintenance session）** 只用来找出 *id*（任务 id、文件 id、所有者 id），绝不读取名称、路径或内容。
2. 所有对账号数据的实际工作，都在该所有者的 `user_session(user_id, role)` 内进行，它会在事务内设置 `app.user_id` / `app.user_role`。
3. 工作途中的提交使用 `commit_and_reapply`，因为单纯的 `commit()` 会悄悄把连接还给所有者登录角色并丢失 RLS 上下文。
4. 在调用缓慢的模型、嵌入供应商或存储时，不会让数据库事务一直开着。

只有 root 专用的存储空间清理 worker 在做法上是例外：它用 root 的 `system_session` 处理自己的账本，但仍在各账号自己的 `user_session` 内清除数据（见 [4.8](#48-存储空间清理-worker)）。

## 2. 摄取管线

### 2.1 任务状态

```text
queued ─► parsing ─► chunking ─► embedding ─► summarizing ─► ready
   ▲          │          │            │            │
   │          └──────────┴────────────┴────────────┴──► failed
   └─────────────── retry (failed jobs, bounded) / stale-lease requeue
```

`file_ingest_job.status` 为 `queued`、`parsing`、`chunking`、`embedding`、`summarizing`、`ready`、`failed` 之一（`backend/app/module/knowledge/model/ingest_job_model.py`）。`summarizing` 是最后的“发布”步骤。另有一句给人看的 `stage` 文字显示在进度条旁。

主要列：`source_kind`（`upload`、`text` 或 `reingest`）、`path`、`storage_key` / `storage_backend`（载荷；重新摄取时为 NULL）、`attempts`、`attempt_token`、`target_file_id`、`base_file_id` / `base_known`、`source_file_id`、`reingest_mode`、`chunk_profile`、`error_code`、`error_detail`，以及下列进度字段。一个部分唯一索引限制每个 `(user_id, path)` 只能有一个进行中的任务，所以同一路径的两次上传不会同时运行。

### 2.2 领取与租约

worker 用 `SELECT ... FOR UPDATE SKIP LOCKED` 领取最旧的排队任务：已被其他 worker 锁住的行会被跳过而不是等待，所以两个 worker 绝不会拿到同一个任务。领取时会设置 `status = parsing`、`attempts` 加一，并写入新的随机 `attempt_token`。

- **租约就是心跳。** 任务运行期间，汇报器大约每秒写入一次进度，每次写入都会更新 `updated_at`。处理中的任务若 `updated_at` 比 `APSOR_INGEST_JOB_STALE_SECONDS`（默认 300 秒）还旧，就视为已被遗弃。
- **令牌就是栅栏。** 每次进度写入、检查点提交与发布，都以任务仍带有该次尝试的 `attempt_token` 为条件（`owns_attempt` 会锁住该行）。失去租约的尝试（例如卡住了十分钟的 worker）什么都改不了：它会回滚自己以该令牌暂存的内容并停止（`IngestLeaseLostError`）。
- **过期恢复。** worker 启动时（`IngestWorker.startup`），以及 RabbitMQ 消息指向已过期租约时，`requeue_stale` / `requeue_one` 会把被遗弃的任务放回 `queued` 并清除令牌。恢复不会多消耗一次尝试。`attempts` 已达 `APSOR_INGEST_JOB_MAX_ATTEMPTS`（默认 3）的任务会变成 `failed`，`error_code = ingest_worker_lost`，其临时载荷也会被删除。被中断那次尝试留下的半成品文件版本，会先在所有者的会话内丢弃。
- **重试。** 所有者可通过 API 重试失败的任务；尝试次数不会清零，所以重试是有上限的。以 `ingest_target_changed` 失败的任务永远不能重试（见第 3 节）。

由环境变量提供初始值、并可在运行时于 `ingest_config` 修改的限制：轮询间隔（`APSOR_INGEST_POLL_SECONDS`，1 秒）、同时运行的任务数（`APSOR_INGEST_MAX_INFLIGHT_JOBS`，2）、提取线程（`APSOR_INGEST_EXTRACT_WORKERS`，2，供解析与切块共用的 `ThreadPoolExecutor`）、嵌入并发数（`APSOR_INGEST_EMBEDDING_CONCURRENCY`，6，共用的 semaphore）、嵌入批次大小（16），以及单个文件上传上限（`APSOR_MAX_UPLOAD_BYTES`，100 MiB，在每次上传开始时读取）。见 [配置](./configuration.md)。

循环（`IngestWorker.run_forever`）在队列有任务时不休眠地持续领取，只在队列为空时等待 `poll_seconds`。收到 SIGINT/SIGTERM 时停止领取，并让已领取的任务做完。供应商设置只在批次之间重新加载，所以修改密钥绝不会在运行中的任务底下更换客户端。

### 2.3 暂存行与原子发布

新版本的文件绝不能以半成品的样子出现。所以 worker 把新版本的一切都写成**暂存（staged）**行：带有 `staging_token` 的 `file` 行，以及 `is_current = false` 的 `chunk` 行。搜索、文件库与代理全都忽略暂存行。检查点会定期提交暂存行（以令牌为栅栏），让崩溃后能清理干净。

最后由一个短事务 `FileService.publish_pending` 一次完成切换：把前一版标为非当前、把新文件与其分块标为当前、必要时创建父文件夹、递增搜索缓存版本，并把任务设为 `ready`。若更早的步骤失败，暂存行会被删除（`discard_pending`，只针对仍带暂存令牌的行，绝不碰已发布的版本）。*重新摄取*所用的原始文件与现行文件共用，所以失败与恢复都不会删掉它。

### 2.4 进度与 SSE 实时更新

处于 `parsing` 或 `chunking` 时，可为 NULL 的 `stage_done`、`stage_total`、`stage_unit` 说明当前在做什么（“第 7 页，共 30 页”“第 12 个分块，共 40 个”、DOCX 的段落或行、PPTX 的幻灯片、已渲染的 PDF 页）。它们在进入嵌入、发布与终止状态时清除。电子表格的进度较粗略（以工作表为单位）。`chunks_total` / `chunks_embedded` 跟踪嵌入进度。

实时进度只是一种优化：

1. 每次提交的更新，都会在 Valkey 频道 `apsor:ingest:progress:{job_id}` 发布一条精简事件。发布有一秒超时；总线故障只意味着少一次界面更新，绝不会拖慢提取时间。
2. `GET /api/v1/files/ingest-jobs/{id}/events` 以 Server-Sent Events（SSE）流式传输事件，每 15 秒发送一次 keep-alive。
3. 若 Valkey 不可用，同一个端点会退回以一秒为间隔、限定所有者的数据库轮询，直到任务进入终止状态。JSON 任务端点则是退路中的退路，数据是持久的。

## 3. 重新摄取与文本任务

三种 `source_kind` 都走同一条 worker 管线、遵守同样的暂存与发布规则；差别只在字节从哪里来。

| `source_kind` | 由谁创建 | 载荷 |
| --- | --- | --- |
| `upload` | `uploadFileAsync`（以及复制进档案馆） | 原始字节已存放在任务的 `storage_key` 之下 |
| `text` | 直接传入文本，以及代理的 `text_edit` 工具 | 完整的 UTF-8 文本，存成小型临时载荷，worker 事后会删除 |
| `reingest` | 所有者的“重新摄取”操作，以及 `apsor-archive reindex-pages` | 无：通过限定所有者的文件服务读取现行文件的原始文件（`source_file_id`） |

**重新摄取模式**（`reingest_mode`，只设置在重新摄取的行）。`vision` 是所有者显式要求的重新摄取，会以当前的提示词强制执行视觉步骤（旧行的 NULL 视为 `vision`）。`pages` 是页码重新索引：文件像新上传一样提取（只在常规规则要求时才用视觉，不需要视觉供应商），让它的分块获得页码。无论哪种，新版本都以 `expected_current_file_id` 暂存并发布：若期间有更新的上传成为当前版本，发布会以 `ingest_source_stale` 失败，较新的文件保持不变。

**来自 `text_edit` 的文本任务。** 代理自己从不写入字节或数据行；它只排入一个普通的文本任务，所以存储、切块、嵌入、版本管理与 RLS 都是常规的那一套。让这件事安全的细节：

- **预留文件 id。** 排入队列时，任务会预留它即将发布的版本 id（`target_file_id`，每位所有者唯一）。因此代理在该行存在之前就能指名新文件，worker 暂存版本时也使用这个 id。若先前某次尝试已发布预留 id、却在把任务标为完成前崩溃，重试会直接视为完成（`ReservedFileAlreadyPublishedError`），绝不会把同样的文本再发布到较新的版本之上。
- **每次尝试各自的暂存令牌。** 每次尝试以自己的 `attempt_token` 暂存，所以第二次尝试只能丢弃或发布属于自己的那一行。
- **发布栅栏 `ingest_target_changed`。** 上传或文本任务会记下排入队列时该路径上的现行文件（`base_file_id`，路径原本空着则为 NULL；`base_known` 标示有记录的任务）。发布时，若该路径现在是另一个文件（有东西被移到这个路径），或预期的那个文件不见了（被移走），任务就以 `ingest_target_changed`（HTTP 409 代码）失败且无法重试：否则它会盖住被移动的文件，或悄悄丢失一次编辑。
- **每个账号一把目录树 advisory lock。** *Advisory lock（咨询锁）* 是 PostgreSQL 在一个事务内持有的具名锁，不锁任何数据行。每个账号有一把树锁。每次排入队列（以及每次重试）以**共享**方式获取；移动或重命名则以**独占**方式获取（尝试几秒，之后报告忙碌，而不是排在一次长时间复制之后）。因此移动会看见在它之前排入的每个任务，而且移动做决定时不会有新任务排入。
- **每个路径一把锁。** `text_edit` 另外对 `(user_id, path)` 获取事务级别的 advisory lock，并在该路径仍有进行中的任务时拒绝，所以两次编辑不会从同一个版本同时出发。

## 4. worker 运行的每个循环

`backend/app/worker.py` 的 `run_worker` 以并发任务启动以下循环（第二列是 `bootstrap.py` 中的 asyncio 任务名称）。间隔为默认值。

| 循环 | 任务名称 | 节奏 | 可在何处运行 |
| --- | --- | --- | --- |
| 摄取 | `ingest-worker` | 持续运行；空闲时每 `poll_seconds`（1 秒）一次 | worker；API 开发模式 |
| RabbitMQ 消费者 | `ingest-rabbitmq-consumer` | 事件驱动 | worker；API 开发模式 |
| 聊天上传回填 | `chat-upload-backfill` | 启动时运行；仅在仍有行等待时每 300 秒重试，之后停止 | worker；API 开发模式 |
| 对话历史索引器 | `conversation-history-indexer` | 每批 100 条连续处理；空闲时 30 秒 | worker；API 开发模式 |
| 缩略图补齐 | `file-thumbnail-backfill` | 每批 50 个连续处理；空闲时 60 秒 | 仅 worker |
| 嵌入补齐 | `embedding-backfill` | 每批 32 个连续处理；空闲或断路器打开时 30 秒 | 仅 worker |
| 文件索引重建 | `file-index-rebuild` | 有下一个任务就立即接着做；空闲时每 5 秒轮询 | 仅 worker |
| 窗口重新索引 | `window-reindex` | 每 300 秒；文件重建在启动时排入，之后最多每天一次 | 仅 worker |
| 存储空间清理 | `storage-cleanup` | 有下一个任务就立即接着做；空闲时每 5 秒轮询 | worker；API 开发模式 |
| 人生故事 | `companion-life-stories` | 按配置轮询，至少 5 秒 | 仅 worker |
| 分块范围补齐 | `chunk-range-backfill` | 每批 20 个连续处理；空闲时 300 秒 | 仅 worker |
| 向量维护 | `vector-maintenance` | 重新嵌入时连续处理；空闲或暂停时 30 秒 | 仅 worker |
| 网址下载 | `url-downloads` | 每 1 秒轮询；同时最多 2 个下载 | worker；API 开发模式 |
| 代理唤醒 | `agent-wakeups` | `APSOR_AGENT_WAKEUP_POLL_SECONDS`（2 秒）；下载结束时会立即催促 | worker；API 开发模式 |
| 代理定时任务 | `agent-schedules` | `APSOR_AGENT_SCHEDULE_POLL_SECONDS`（2 秒） | worker；API 开发模式 |
| 无头代理运行 | `agent-headless-runs` | 每 1 秒轮询，调度器创建运行时立即催促；同时最多 4 个 | worker；API 开发模式 |

某个周期失败时会记录日志（只含 id 与数量，绝不含内容），循环继续；一个坏项目绝不会让循环停下。

### 4.1 摄取 worker

见第 2 节。崩溃后：租约过期，启动恢复把任务重新排入队列，暂存残留物被丢弃。

### 4.2 RabbitMQ 消费者

见[第 7 节](#7-rabbitmq)。崩溃后，未确认的消息会被重新投递；无论如何，任务都会从数据库重新读取。

### 4.3 聊天上传回填

*做什么。* 较早的版本把粘贴的聊天图片放在一个临时区域（`agent_chat_attachment`）。迁移 `e3c9a7d1f5b8` 把仍有存储的每张图片复制到 `chat_upload_backfill` 账本，并删除了那张数据表；这个循环把每张图片作为普通文件移入其所有者的聊天上传文件夹。对每一行，它读取旧对象（对象不存在时，该行标记为 `missing`，对话记录保留一条“已不可用”的说明），通过一般的聊天上传路径上传字节（暂存原件、持久摄取任务、预留的文件 id），把对话记录中每个指名该图片的项目改写为指名该文件，并把该行标记为 `moved`，全部在同一个事务中完成。只有在提交之后，才会删除旧对象并把该行标记为 `done`。*节奏。* 启动时运行一次；只有在仍有行处于 `pending` 或 `moved` 时才每 300 秒重复，账本处理完毕后即停止（全新安装没有任何事要做）。*RLS。* 维护会话只返回行 id 与所有者 id；每一次读取、上传与改写都在所有者的会话内进行。*崩溃。* 幂等：提交前崩溃会让该行保持 `pending`（最坏情况是存储中留下一份未被引用的副本）；提交后崩溃，该行已是 `moved`，只需重做删除。读取或上传失败五次的行会标记为 `failed`；已是 `moved`、但旧对象尝试删除五次仍失败的行也会标记为 `failed`（行一旦移入，尝试次数就重新计算，并保留其文件 id）。两种情况都会作为记录留在账本中。

### 4.4 对话历史索引器

*做什么。* 代理可以搜索过去的对话。这个循环把每条用户消息、助手消息与模型撰写的压缩摘要，切成原始的 256 字符窗口（32 字符重叠），写成 `history` 分块，让常规的搜索机制找得到。*节奏。* 只要还有候选项目，就每批 100 条不休眠地处理，之后每 30 秒一次。*RLS。* 维护会话只返回条目 id；文本在各所有者的会话内读取并建立索引。它也会把已删除对话的窗口标为非当前。*崩溃。* 游标存在内存中，进程启动时从 id 0 开始；已建立索引的条目会被跳过，所以重启是安全的，而第一次部署会补齐所有过去的对话。

### 4.5 缩略图补齐

*做什么。* 每个可摄取的文件版本在 `file_thumbnail` 都有一张小小的 WebP 缩略图（长边 320 px）。这个循环为缩略图出现前的旧文件补画缺少的缩略图、重试先前的失败，并重画旧版生成器所生成的行。*节奏。* 只要还有候选项目，就每批 50 个文件连续处理；一次扫描没找到东西时休眠 60 秒。*规则*（`backend/app/module/knowledge/domain/thumbnail_domain.py`）：`GENERATOR_VERSION` 为 7；低于当前版本的 `none`/`failed` 行会重做；低于 `MIN_READY_GENERATOR_VERSION`（2）的 `ready` 行会重画，文本类快照（4）、SVG（5）与从解码后文本开头绘制的快照，即文本、`.env`、Markdown 与 CSV（7，共用文本解码与 `.env` 遮蔽修正之后）有更高的门槛，所以只改动快照时只会重画那些文件。失败的渲染最多重试 `MAX_THUMBNAIL_ATTEMPTS`（3）次。版本 7 的发行说明：除了重画已就绪的文本开头快照之外，这次升版也会让每种格式的每个 `none` 与 `failed` 行重新排入一次，因为这些行只要版本低于 `GENERATOR_VERSION` 就会重做。字节完全相同的内容（复制、重新上传、文件夹复制）会复用现有缩略图而不再重画。渲染失败会被记录，但绝不让摄取失败。*RLS。* id 由维护会话找出；每个文件在其所有者的会话内通过 `FileService` 渲染。*崩溃。* 游标存在内存中，扫描到尾端后再从 id 0 重新开始；缺少或过时的行就是待办清单，所以重启永远安全。可用 `APSOR_THUMBNAIL_BACKFILL_ENABLED=false` 关闭（它会把每个原始文件读一遍）。SVG 会经过[第 8 节](#8-svg-沙箱)的沙箱。

### 4.6 嵌入补齐

*做什么。* 嵌入供应商宕机、额度用尽、拒绝密钥，或账号额度已花完时，摄取仍会成功：分块保留文本，`embedding` 为 NULL。由于检索以向量优先，待处理的分块在这个循环嵌入它之前无法被搜索；循环会在提供商与账号允许时立刻补上向量，让东西不会悄悄丢失。*节奏。* 每批 32 个；有进展时连续处理，空闲或断路器打开时休眠 30 秒。*失败处理*（`backend/app/module/knowledge/domain/embedding_backfill_domain.py`）：系统性错误（账务、配额、认证、速率限制、宕机、网络）会打开**全局断路器**，以指数退避 30 秒、60 秒、120 秒……最长 30 分钟，且绝不计入任何一行的失败次数。归咎于文本本身的错误（HTTP 400、413、422）会逐个分块重试，并累计在 `chunk.embedding_failures`；累计到 5 次就不再重试。嵌入供应商配置变更时，或 root 点击重试时（`POST /system/embedding-backfill/retry`；提示通过 Valkey 传递，所以 API 能通知 worker），断路器会立刻关闭。循环会在 Valkey 发布一条小型状态记录（TTL 24 小时），供 `GET /system/embedding-backfill` 使用。带上下文的分块以与摄取时相同的组合文本嵌入。重建用的暂存行会被排除。*RLS。* 维护会话只返回所有者 id（无所有者的故事记忆分块算作多一位“所有者”，在 root 系统会话内处理）；分块的读写在各所有者的会话内，以短的、各自提交的批次进行。*崩溃。* `embedding IS NULL` 就是待办清单。关闭开关：`APSOR_EMBEDDING_BACKFILL_ENABLED`。

### 4.7 文件索引重建 worker 与窗口重新索引

*做什么。* 每个文件版本都记录了它被切块时使用的 `chunk_profile`；在 256 字符窗口之前切块的文件即为过时。重建（`file_index_rebuild_job`）可由所有者要求、由 root 为所有账号要求，或由下文的窗口重新索引要求（`requested_by = 'system'`）。这个 worker 逐文件执行：规划（短的所有者会话）→ 切成窗口并为每个窗口提供上下文，系统任务沿用旧分块的上下文，否则请账号的辅助模型生成（不开会话）→ 以 `is_current = false` 与任务 id 暂存新分块，分批嵌入 → 交换（一个短事务：锁住文件，若它仍是当前版本就替换其分块，否则丢弃暂存行）。搜索全程持续运行，因为每个文件不是完全旧的就是完全新的。聊天或嵌入额度用尽时，会在碰下一个文件之前暂停任务；由所有者之后再继续，而下方的窗口重新索引会在下一次每日处理时，把因嵌入额度而暂停的 `system` 任务重新排入队列（若额度仍不足，它会再次暂停）。*节奏。* 每 5 秒轮询，每个周期最多领取一个排队中的任务；运行中的任务每 60 秒更新租约，租约为 10 分钟。每个周期一开始会先处理没人持有的取消请求，并把过期租约重新排入队列。*RLS。* 维护会话找 id；每个文件都在所有者的会话内运行。*崩溃。* 租约过期、任务重新排入队列，被中断的那个文件的暂存行从未对搜索可见；只有完成的交换才会改变当前版本。

*窗口重新索引*（`backend/app/module/knowledge/service/window_reindex_worker.py`）。把每个在 256 字符窗口之前切块的索引改为窗口形状。启动时以及之后最多每天一次，它会为每个仍有过时文件的账号排入一个 `requested_by = 'system'` 的 `outdated` 重建（已有进行中任务的账号不受影响）。每 300 秒，它会重新切分仍有长于一个窗口的当前分块的记忆，每个事务处理一条记忆：锁住记忆行，把旧分块标记为非当前，并在提交前写入其窗口，所以搜索看到的不是旧分块就是新窗口。只有仍在使用中（active、未删除）的记忆会被重新切分，且状态条件会在锁住的行上重新检查，因此期间被淘汰的记忆会保留其已淘汰的分块。若该账户的嵌入额度不足以覆盖这条记忆，或任何新窗口没有拿到嵌入向量（嵌入服务停摆），事务就会回滚，旧分块仍可被搜索，该账户等到下一个周期再处理。*RLS。* 账号 id 由维护会话找出；每个账号的记忆在其自己的会话内处理；无所有者的故事记忆在 root 系统会话内处理。*崩溃。* 无害：旧形状的分块就是待办清单。

### 4.8 存储空间清理 worker

*做什么。* root 可以永久移除旧的纸篓条目与旧的非当前版本以释放磁盘空间。root 只看得到每个账号的数量与字节数，看不到名称或内容，并且必须重新输入 root 密码才能开始一次运行。这个 worker 负责执行。*节奏。* 每 5 秒轮询。*做法。* 运行账本 `storage_cleanup_run` 仅限 root，并在 root 的 `system_session` 内领取。领取时 `attempts` 加一，这个**尝试编号会作为栅栏**，挡住之后每一次进度写入与租约更新，所以失去租约的 worker 无法覆盖接手者的运行（租约 10 分钟）。失去 worker 三次（`CLEANUP_MAX_ATTEMPTS`）的运行会被标为失败。每个账号在该所有者自己的 `user_session` 内以小批次清除（一次一个纸篓条目，或一次 100 个版本）；所有者的 `storage_cleanup_notice` 总数与 `storage_cleanup_tombstone` 行，与每个批次在同一个事务内更新，存储的字节在提交后才删除。一次运行只移除它开始时计数过的那些 id。*崩溃。* 租约过期后，下一次尝试从通知总数与每账号游标继续。详见 [功能详解](./features.md) 与 [安全与隐私](./security.md)。

### 4.9 人生故事 worker

*做什么。* 依据该账号自己的记忆与文件，使用该账号的辅助模型与聊天额度，为每位伙伴（companion）撰写该账号专属的人生故事。*阶段。* 准备（所有者会话：检查、角色设定、有界的素材挑选、额度）→ 撰写（不开会话；一次有输出上限的模型调用）→ 保存（所有者会话：取消检查、评判输出、将故事存为所有者的 `life_story` 记忆并写入其元数据行、切分窗口、更新羁绊）。*同步任务。* root 编辑或删除人生故事后，管理服务会排入一个 `sync` 任务（永远不计为故事任务）；worker 会优先在所有者的会话中运行它：重新切分已发布故事的窗口、移除草稿与已退役故事的窗口，并删除已删除故事的记忆。缺少必要条件时，任务以带有固定代码的 `skipped` 结束。*节奏。* 按配置的 `life_story.poll_seconds` 轮询（绝不低于 5 秒），一次一个任务；每个周期开始时恢复过期租约（600 秒），超过配置的最大尝试次数即让任务失败。*RLS。* 维护会话找 id；每个任务在其所有者的会话内运行。日志只含 id 与代码。

### 4.10 分块范围补齐

*做什么。* 较新的分块会记录 `char_start` / `char_end`，也就是该分块在原始文件中的字符范围，让 `read_file` 能显示逐字摘录。在范围字段出现之前写入的分块（以及由重建或复制重新切出的分块）保持 NULL。这个循环一次处理一个文件来补上，不会在请求路径上重新读取任何东西。纯文本文件的分块会在其存储的原始文件中定位，所以范围与新分块一样精确对应原始文件；其他文件的分块则放进由它们重组出的文本中。纸篓中的文件也会补（其原始文件保留到永久删除为止）。只写入仍为 NULL 的行，所以是幂等的。*节奏。* 只要还有候选项目，就每批 20 个文件连续处理，空闲时休眠 300 秒。*游标与跳过集合。* 游标存在内存中。分块无法定位的文件会加入内存中的跳过集合，直到进程重启前不再理会，所以一次扫描一定会结束，坏文件也不会每个周期被重读。*RLS。* id 来自维护会话；每个文件在所有者的会话内通过 `FileService.backfill_chunk_ranges` 处理。*崩溃。* 无害：NULL 的范围就是待办清单。

### 4.11 向量维护

*做什么*（`backend/app/module/knowledge/service/vector_maintenance_worker.py`）。让存储的向量和 HNSW 索引跟上当前的嵌入模型和 root 的向量搜索设置。每个周期都会刷新提供商快照，所以设置页的更改或换用另一个 Compose 嵌入服务（blink 256、a8m 384 或外部 API）无需重启就会被察觉。**重新嵌入。** `embedding_model` 与当前模型不同、或向量维度不同的分块都是过时的；循环通过 `EmbeddingReindexer` 重新嵌入它们，这与 root 的 **重新嵌入文件库** 是同一条批处理路径：每批 64 个分块，每个账户每周期最多 8 批，让每个账户都有进展；批次在所有者的会话中读取，调用提供商时不持有任何会话，而每行只有在 `updated_at` 未变时才写入（期间被编辑的分块保留较新的状态）。提供商拒绝的文本（HTTP 400、413、422）或返回格式错误向量的文本会逐个重试；仍被拒绝的分块变为待处理（NULL 嵌入，`embedding_failures` 加一），交给嵌入补齐，所以单个坏文本永远不会卡住整个流程。向量维度与嵌入器报告的不同意味着模型配置错误：循环会暂停，而不是无休止地重新嵌入。**索引。** 没有过时行且模式为 `hnsw` 时，它在 autocommit 连接上用 `CREATE INDEX CONCURRENTLY` 为当前模型和维度建立 pgvector 的 HNSW 索引（`maintenance_work_mem = 512MB`，不使用并行构建进程，因为 Docker 默认 64 MB 的 `/dev/shm` 放不下并行构建的共享内存），并用 PostgreSQL advisory lock 保护，两个 worker 永远不会同时构建。然后删除其他所有受管理的索引（旧模型的、旧 `m` / `ef_construction` 的，或在 `exact` 模式下全部）。模型更改会立即删除旧索引，并在重新嵌入完成后建立新索引。*期间的搜索。* 召回只为当前模型的行评分，因为旧模型的查询向量已无法生成；重新嵌入期间，搜索覆盖已重新嵌入的行，并随循环推进而扩大。规划器在索引有效之前会忽略它，所以构建完成前搜索以精确扫描执行，永远不必等待。*失败处理。* 提供商失败会打开嵌入补齐的断路器（30 秒起倍增至 30 分钟）并暂停循环；模型更改会立即关闭它。构建失败会删除无效索引，并在相同的退避后重试；构建途中被终止的 worker 会留下无效索引，下一个周期会删除并重建。*状态。* 循环把它的状态（`idle`、`reembedding`、`building`、`paused`、`disabled`）、最后的错误代码和最后一次构建时间发布到 Valkey（24 小时 TTL）；`GET /api/v1/settings/vector-search`（root）再从 PostgreSQL 加上过时和当前分块的数量以及索引列表。*RLS。* 所有者 ID 和数量来自维护会话；每次分块读写都在所有者的会话中（无所有者的故事分块在 root 系统会话中）。DDL 不触及任何行内容。*崩溃。* 无害：过时的行就是重新嵌入的待办清单，系统目录就是索引的待办清单。`apsor-archive worker --once` 会把它处理完。

### 4.12 网址下载

*做什么*（`backend/app/module/knowledge/service/url_download_service.py`）。执行代理的 `download_url` 工具排入的下载。工具只插入一条 `url_download` 数据行；HTTP 连接由这个循环持有。*节奏。* 每 `APSOR_URL_DOWNLOAD_POLL_SECONDS`（1 秒）轮询一次，同时最多执行 `APSOR_URL_DOWNLOAD_CONCURRENCY`（2）个下载；没有 RabbitMQ 消息。*方式。* 在维护会话中认领时只返回 id 与新的 `attempt_token`（`FOR UPDATE SKIP LOCKED`）；其余一切都在所有者的 `user_session` 中执行。跨越网络 I/O 时不会开着任何数据库事务：受防护的抓取器（只限公开地址、固定连接、手动重定向且每一跳都重新审核）打开网址，内容在字节上限内流式写入存储，进度则以简短的所有者事务写入，大约每秒最多一次。每次进度写入都会续租、读取 `cancel_requested`，并发布到 Valkey（`apsor:url-download:progress:<id>`）供聊天的 SSE 流使用。存储好的字节接着交给一个位于可用路径的普通上传摄取任务（已被占用的名称会加上编号），数据行变成 `ingesting`；每个周期都会结算摄取任务已结束的数据行（`ready` 并带文件 id，或以该任务的错误代码 `failed`）。被拒绝、失败或已取消的下载会删除其部分对象。*崩溃。* 租约到期（至少 120 秒，且为空闲读取超时的两倍加 30 秒）的下载会重新排入队列并重置字节，总共最多认领 `APSOR_URL_DOWNLOAD_MAX_ATTEMPTS`（3）次；之后以 `url_download_failed` 失败。`apsor-archive worker --once` 会在摄取处理之前先把队列处理完。细节：[代理工具](./agent-tools.md#download_url)。

### 4.13 代理唤醒与无头运行

*做什么*（`backend/app/module/agent/service/wakeup_dispatcher.py`、`headless_run_executor.py`）。两个循环一起启动（`start_agent_wakeups`），把完成的后台工作变成一个代理轮次。worker 不认识模型，调度器也不知道工作是怎么做的：下载结束时（`ready` 只会在它的摄取任务完成之后，或 `failed`、`canceled`），`url_download` 上的数据库触发器会在同一个事务中写入一条 `agent_wakeup` 数据行，重复的转换不会插入任何东西。设置 `APSOR_AGENT_WAKEUP_ENABLED=false` 时不会创建调度器，`download_url` 也不记录唤醒意愿；无头执行器仍会执行已存在的任何无头运行。

*调度器的节奏。* 每 `APSOR_AGENT_WAKEUP_POLL_SECONDS`（2 秒）查找一次到期的数据行，同一进程内的下载一结束就立即查找；轮询是 API 端取消或其他进程的保底。*方式。* 在维护会话中认领时只返回 id：同一次来源运行的所有未结数据行在一个租约之下（尝试令牌、`FOR UPDATE SKIP LOCKED`，每个周期最多 20 次运行）。其余工作都在所有者自己的会话中进行。对一次来源运行，它会：

1. **屏障。** 只要该次运行的另一个下载仍在进行，数据行就保持 `waiting_barrier`，下一个下载一结束，生产者触发器就会立即释放它们。TTL 为 `APSOR_URL_DOWNLOAD_TOTAL_TIMEOUT_SECONDS` 加上 `APSOR_AGENT_WAKEUP_BARRIER_MARGIN_SECONDS`（900 秒），到期即结束等待：已完成的照常投递，每个缺少的下载标为 `timed_out`。
2. **进行中的运行。** 只要对话有 `running` 或 `waiting` 的运行（不论绑定请求或无头），数据行就等待 `APSOR_AGENT_WAKEUP_RETRY_SECONDS`（5 秒）后再试。期间若用户发了消息，该次投递会标为 `merged`。
3. **额度。** 用完聊天额度的账号会得到 `wakeup_failed` 通知，数据行变成 `failed`。对话已删除或账号已停用时数据行同样会结束（`reason` 说明原因）。
4. 否则它会追加一条通知条目（只追加），并在同一个事务中创建一个无头 `agent_run`（`origin = wakeup`）；数据行变成 `delivered` 并带有 `delivered_run_id`。

连续唤醒没有次数上限。剩余的限制是账号的聊天额度、后台运行上的停止按钮，以及下载的大小与超时限制。

*无头执行器。* 它轮询没有尝试令牌的 `headless` 运行（`ix_agent_run_headless_running`），每 1 秒一次，调度器创建运行时立即进行，同时最多执行 `APSOR_AGENT_HEADLESS_CONCURRENCY`（4）个。在维护会话中认领时返回运行 id 与新的 `attempt_token`，租约为 `APSOR_AGENT_HEADLESS_LEASE_SECONDS`（60 秒）。接着在任何请求之外构建所有者的 `AgentService`，驱动一般的轮次循环；每个 `AgentStreamEvent` 都以尽力而为的方式发布到每个运行一个的 Valkey 频道，供附加端点使用。心跳大约每秒一次，续租约（以令牌防护）并读取 `abort_requested`；收到停止请求就取消循环，运行结算为 `cancelled`。暂停等待批准的运行在此以 `waiting` 结束；由批准端点以绑定请求的方式继续。租约到期（worker 崩溃）的运行会以 `interrupted` 失败，绝不重跑。运行结算后会设置对话的 `background_activity_at`。

*失败。* 失败的周期会被记录（只有 id 与数量），循环继续。若无法连到模型（未分配端点、端点停用、额度），运行会以对应的代码失败，用户在聊天中看到失败。唤醒数据行与运行都是所有者存档中的私有数据行，会随账号一起移除。产品行为见 [代理](./agent.md#唤醒与无头运行)。

### 4.14 代理定时任务

*做什么*（`backend/app/module/agent/service/schedule_dispatcher.py`）。把每个账号到期的定时任务（[代理](./agent.md#每日定时任务)）触发到定时任务自己的对话中，沿用唤醒路径：一条通知条目与一个无头 `agent_run`（`origin = schedule`、`schedule_id`），由上述的无头执行器执行。它与唤醒循环一起启动（`start_agent_wakeups`）；设置 `APSOR_AGENT_SCHEDULE_ENABLED=false` 时不会创建它，也不会触发任何定时任务（数据行会保留）。API 绝不运行它，`APSOR_INGEST_WORKER_ENABLED` 开发模式除外。

*节奏。* 每 `APSOR_AGENT_SCHEDULE_POLL_SECONDS`（2 秒）查找一次到期的定时任务。定时任务在启用且 `next_run_at` 已到，或有等待中的“立即运行”请求（`run_now_requested_at`）时到期；被推迟的定时任务会等到 `retry_after`。*方式。* 在维护会话中认领时返回 id、所有者的角色、账号是否启用，以及新的尝试令牌（`FOR UPDATE SKIP LOCKED`，租约为 `APSOR_AGENT_HEADLESS_LEASE_SECONDS`，至少 30 秒）。其余一切都在所有者自己的会话中执行：

1. **对话。** 若定时任务的对话已不存在（已删除或归档），会先以定时任务名称为标题创建新的对话，在它自己的简短会话中、于触发事务之前完成。
2. **触发事务。** 定时任务被锁定，并与认领的令牌比对（丢失租约时不触发任何东西）。对话中有 `running` 的运行时，触发会推迟 `APSOR_AGENT_SCHEDULE_RETRY_SECONDS`（15 秒）；`next_run_at` 不变。`waiting` 的运行会被取消，其批准过期（`expired_reason = newer_run`）。
3. **合并。** 定期触发会计算它错过的次数（`merged_count`），并把 `next_run_at` 移到现在之后的下一个时间。“立即运行”的触发则保持 `next_run_at` 不变。
4. **额度。** 用完聊天额度的账号会得到 `schedule_failed` 通知，不会启动运行。
5. 否则它会追加一条通知条目并创建无头运行；条目、运行、推进后的定时任务，以及触发在 `history` 中的那一行（最近 10 次触发）一起提交，所以定时任务恰好触发一次。

停用账号的到期时间会被跳过（`next_run_at` 继续前进，对话记录不写入任何东西）。

*失败。* 失败的周期会被记录（只有 id 与数量），循环继续；租约到期后，之后的周期会再次认领该定时任务。定时任务是私有数据行（`agent_schedule`，仅所有者的 RLS），会随账号一起移除。删除定时任务会保留它的对话与运行（`schedule_id` 变为 NULL）。

## 5. 显式的维护命令

这些命令不会自己启动，由运维人员执行。在 Docker 内，请在 `worker`（或 `api`）容器中运行，例如 `docker compose exec worker apsor-archive recontextualize --dry-run`。

| 命令 | 作用 |
| --- | --- |
| `apsor-archive worker [--once]` | worker 进程（`backend/app/cli.py` 转交给 `backend/app/worker.py`）。 |
| `apsor-archive recontextualize [--user ID] [--limit N] [--dry-run]` | 为 `context` 为 NULL 的现行文件分块补上**上下文检索（contextual retrieval）**的上下文，并只重新嵌入那些分块。它使用各账号的辅助聊天模型与嵌入额度，应用前会重新读取分块，且绝不碰记忆、摘要或历史。`--dry-run` 会打印 `recontextualize_candidate_files=N`。 |
| `apsor-archive reindex-pages [--user ID] [--limit N] [--dry-run]` | 为每个 `file.page_index_version` 为 NULL 的现行 PDF、DOCX、PPTX 文件排入一个 `reingest_mode = 'pages'` 的 `reingest` 任务，让其分块获得页码。所有者 id 来自维护会话；候选与任务写入发生在各所有者的会话内。曾经有过页码重新索引任务（任何状态）的文件绝不会被排两次。实际工作由 worker 在账号常规的额度下完成。 |
| `apsor-archive reset-root-password`、`init-root`、`show-initial-root-password` | 主机端的 root 账号恢复（`backend/app/root_cli.py`）。 |
| `python -m script.backfill_thumbnails --dry-run` 或 `--apply [--user-id N] [--regenerate]` | 缩略图循环的一次性版本，用来立即完成工作，或在渲染器改版后重画。输出只有数量。 |
| `script/migrate_storage_to_r2.py`、`migrate_storage_user_prefix.py` | 一次性的存储迁移（`--dry-run` / `--apply`）：把原始文件搬到 R2，以及把键搬到 `users/{user_id}/...` 之下。 |
| `script/export_openapi.py`、`script/ingest_wikipedia.py` | 开发工具：导出 OpenAPI 文档；通过 API 加载维基百科示例文章。 |

## 6. Valkey

Valkey 是与 Redis 兼容的内存存储（`docker-compose.yml` 中的 `valkey/valkey:8-alpine`，以 `--maxmemory 256mb --maxmemory-policy allkeys-lru` 启动）。它满了就静静地忘掉最久没用到的键；这正是缓存该有的行为。

**里面有什么**

| 用途 | 说明 |
| --- | --- |
| 搜索与读取缓存 | 私有数据的键形如 `apsor:u:{user_id}:{version}:{namespace}:{hash}`。`version` 是同一个存储中的计数器（`apsor:u:{user_id}:{scope}:version`）。对文件、记忆、摘要或文件夹的任何变更都会**递增版本**，旧的条目因此不会再被读取，只会自然过期：不需删除任何东西就完成失效。默认条目存活时间 `APSOR_CACHE_TTL_SECONDS` = 120 秒。私有数据的缓存键一律包含 `user_id`。 |
| 网络研究缓存 | 搜索结果 900 秒，抓取的网页 3600 秒（`web_search_cache_ttl_seconds`、`web_fetch_cache_ttl_seconds`）。 |
| 小型配置缓存 | 系统提示词（30 秒）、常用提示词（60 秒）、供应商注册表（30 秒）。 |
| `read_image` 的 SVG 渲染结果 | 绘图的渲染结果缓存 1 小时（超过 1,500,000 字节不缓存）；失败的渲染（解析错误、超时、过大）记住 10 分钟，免得有问题的文件每次读取都要花一次渲染。重放提示（重放的绘图当初显示了什么）保留 24 小时，占位图保留 7 天。 |
| 嵌入补齐的状态与提示 | `apsor:embedding-backfill:status` 与 `:nudge`，24 小时。 |
| 摄取进度 pub/sub | 频道 `apsor:ingest:progress:{job_id}`；不存储任何东西。 |

**为什么丢失它是无害的。** Valkey 里没有任何东西是某件事的记录。每个缓存值都能从 PostgreSQL 重新算出，每条进度消息都能从任务行重新读取。`ResilientCache`（`backend/app/infrastructure/cache/resilient_cache.py`）包住 Valkey 客户端，遇到任何错误就记录一次警告，并退回到每个进程各自的内存缓存（`memory_cache.py`）；版本递增会应用到两层，所以 Valkey 恢复后不会读到过时的版本。如果整个存储以空白状态重启，搜索只会重新计算一次。进度总线会退回数据库轮询。你唯一会察觉的是速度。

## 7. RabbitMQ

RabbitMQ（`rabbitmq:4-management-alpine`，内存上限 384 MB，只在 Compose 网络内）是可选的；随附的 Compose 文件中，worker 的 `APSOR_RABBITMQ_ENABLED` 为 `true`。拓扑（`backend/app/infrastructure/queue/rabbitmq.py`）：持久的 direct exchange `apsor.ingest`；持久的队列 `apsor.ingest.jobs`（routing key `job`）；重试队列 `apsor.ingest.jobs.retry`（routing key `retry`），消息 TTL 为 30 秒（`rabbitmq_retry_ttl_ms`），到期后以 dead-letter 方式回到主队列。

- API 在任务行提交之后，发布一条持久消息 `{job_id, retry_count}`。消息不含载荷也不含状态。发布有一秒超时，所以消息代理（broker）的问题绝不会拖慢上传的响应。
- 消费者使用**手动确认（manual ack）**与 **prefetch 1**：处理函数返回之后才确认消息，所以进程崩溃时消息保持未确认，RabbitMQ 会重新投递。
- 处理函数从 `file_ingest_job` 重新读取任务并在那里领取。若任务尚未可领取（租约仍新，或状态正在变动），消费者会把 `retry_count + 1` 的延迟副本发布到重试队列，并确认原消息。超过 `rabbitmq_max_dispatch_retries`（20）次后就放弃并确认；轮询的 worker 反正会找到那个任务。
- 消费者以有上限的指数退避（1 秒到 30 秒）重新连接。

重复、迟到或丢失的消息最多只会增加延迟，因为一切都由数据库的领取决定。

## 8. SVG 沙箱

SVG 文件是 XML，原则上可以引用其他文件或运行脚本，渲染器也曾出过漏洞。因此档案馆绝不在 API 或 worker 进程内渲染 SVG（`backend/app/module/knowledge/service/svg_rasterizer.py`、`svg_raster_child.py`）。同一个沙箱负责渲染 SVG 缩略图，以及代理的 `read_file(read_image=true)` 图片。

- **子进程。** 每次渲染都启动 `python -I`（隔离模式：没有用户 site、没有 `PYTHON*` 变量），使用**空的环境变量**与空的工作目录，10 秒后强制终止（`SVG_RENDER_TIMEOUT`）。
- **资源限制**在子进程内设置：地址空间 512 MiB（`RLIMIT_AS`）、CPU 15 秒、64 个打开文件、文件写入 0 字节、不生成 core dump。它也会尝试使用空的网络命名空间，但仅是尽力而为（Docker 会拒绝，所以设计上绝不依赖它）。
- **安全解析。** XML 以 `defusedxml` 解析（没有外部实体）。每个不是 `#fragment` 或 `data:` 的 `href` 都会在渲染前移除，并在白色背景上渲染；否则渲染器（resvg）可能会从任何本地路径读取 `<image>` 或 `<feImage>` 的来源。`script` 与 `foreignObject` 元素只被计数，不会被执行。
- **只有一个渲染名额。** 每个进程同一时间只运行一个子进程（有界 semaphore）。代理的读取最多等待该名额 15 秒，否则报告 `busy`。
- **大小上限。** 超过 2 MiB 的 SVG 改以文本快照绘制；子进程的输出上限为 16 MiB。读取时渲染的长边最多 1,568 px。
- **失败是数据，不是异常。** 子进程写出一行 JSON 报告（被移除的引用、元素计数、渲染器版本，或拒绝原因）；父进程把任何失败转成状态（`svg_timeout`、`svg_invalid`、`svg_render_failed`、`busy`、`blank`），并附上已脱敏的消息。缩略图失败绝不让摄取失败，且最多重试 3 次。
- **容器是第二道墙。** `docker-compose.yml` 中的 worker 服务设有 `mem_limit: 2g`，所以即使是恶意的 PDF、Office 文件或 SVG，也无法耗尽整台主机的内存。

## 9. 供应商故障绝不让摄取失败

供应商（聊天、视觉、嵌入）是别人的服务器，会以很无聊的方式出问题：额度用完、速率限制、宕机、密钥错误。设计原则是：**供应商的问题只会延迟聪明的部分，绝不会丢失文件。**

- **嵌入。** 嵌入失败会让分块保留文本，向量为 NULL；文件是 `ready`，但其分块要等嵌入补齐（4.6）补上向量后才能被搜索。唯一会让严格 worker 任务失败的嵌入错误，是任务途中嵌入模型或维度被更换（`EmbeddingConfigurationChangedError`），因为那会让分块混在一起。
- **上下文检索。** 若没有辅助模型、额度已用尽、供应商在有限次重试后仍持续失败，或文件的分块数超过 `APSOR_CONTEXTUAL_RETRIEVAL_MAX_CHUNKS`（2,000），分块就在没有上下文的情况下建立索引。它绝不会让任务失败。
- **给运维者的通知。** 整条供应商链都失败时，`ProviderErrorNoticeService`（`backend/app/module/knowledge/service/provider_error_notice_service.py`）会在自己的短系统会话内，把一行经过清理的数据写入 `provider_error_notice`，所以调用方绝不占用连接。通知在未解决且 15 分钟内看到的情况下，以 `(capability, operation, error_code)` 去重；凭证与授权头会被脱敏；这个表绝不存储提示词、文档或档案馆内容。root 在系统通知面板看得到它们，并可从那里重试嵌入补齐。
- **聊天端点**在超时、传输错误、非 2xx 响应或格式错误的响应发生于任何流式输出之前时，会切换到各自显式指定的备用端点（见 [系统架构](./architecture.md)）。

## 10. 术语表

- **任务（Job）**：`file_ingest_job` 中的一行持久数据，意思是“处理这个文件”。
- **Worker**：领取并运行任务与内务循环的独立进程。
- **账本（Ledger）**：唯一可信的状态记录；在这里就是 PostgreSQL。
- **租约／心跳（Lease / heartbeat）**：被 worker 领取的任务会被“租用”一段时间；频繁的进度写入会续租，租约过期则让别的 worker 接手。
- **`SKIP LOCKED`**：PostgreSQL 的选项，让查询跳过被其他事务锁住的行，所以 worker 不会争抢同一个任务。
- **Advisory lock（咨询锁）**：具名、限于事务的锁，守护的是一条规则（例如“正在排入任务时不得移动”），而不是某一行数据。
- **暂存行（Staged row）**：已写入但标为非当前的行，在发布之前对所有读取者都不可见。
- **RLS（行级安全）**：PostgreSQL 的逐行访问规则，这里以所有者账号为依据。
- **SSE（Server-Sent Events）**：通过普通 HTTP 从服务器单向流式传输到浏览器。
- **Pub/sub**：发布／订阅消息；消息只发给当下正在听的人，之后就消失。
- **断路器（Circuit breaker）**：连续失败后，以逐渐拉长的间隔暂停尝试，而不是不断冲撞一个坏掉的服务。
- **嵌入／分块／BM25**：见 [功能详解](./features.md) 与 [系统架构](./architecture.md)。
- **KV cache**（语言模型的缓存，与 Valkey 无关）：见 [系统架构](./architecture.md)。
