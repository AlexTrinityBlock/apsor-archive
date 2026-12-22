# 存储：文件、文件夹与字节如何保存

[English](../storage.md) · [繁體中文](../zh-TW/storage.md) · **简体中文**

本文用白话说明：你在应用里看到的文件库（文件夹、文件、版本、纸篓）如何对应到 PostgreSQL 的数据行，以及存储空间中的对象。这里没有任何秘密：这个对应刻意设计得很简单，任何人都能自行检查自己的数据放在哪里。

相关文档：[系统架构](./architecture.md)、[安全](./security.md)、[配置](./configuration.md)、[功能](./features.md)。

## 一分钟看懂

文件库是“**目录＋仓库**”。

- **目录**是 PostgreSQL。它记录可见路径（`/Trips/2024/kyoto.pdf`）、版本、大小、用于搜索的 chunk，以及纸篓。移动或重命名只会修改目录。
- **仓库**是对象存储（本机磁盘上的文件夹、私有的 Cloudflare R2 存储桶，或任何兼容 S3 的存储桶，例如内置的 RustFS）。它以**不透明的 key** 保存每个文件的原始字节，key 形如 `users/42/files/ab/3f9c...e1.pdf`：包含账号 id、随机分片（`ab`）与随机名称，**绝不**包含可见路径或文件名。

因为仓库的 key 从不提及可见路径，所以重命名或移动文件、甚至整个文件夹，都不会动到任何一个已存储的字节。

```text
 你看到的                  PostgreSQL（目录）                       对象存储（仓库）
 ------------              ----------------------                 --------------------------
 /Trips/2024/kyoto.pdf --> file.raw_file_path = /Trips/2024/kyoto.pdf
                           file.storage_key   = users/42/files/ab/3f9c...e1.pdf  ---> users/42/files/ab/3f9c...e1.pdf
                           file.storage_backend = s3 | r2 | local                     （PDF 的原始字节）
                           folder 数据行：/Trips（depth 1）、/Trips/2024（depth 2）
                           chunk 数据行、file_thumbnail 数据行、file_ingest_job 数据行
```

## 实例：一个文件的一生

假设 42 号账号把 `kyoto.pdf`（一份 12 页的行程单）上传到 `/Trips/2024/`。

### 1. 上传

1. API 验证并规范化路径（见[安全](#安全)），并把字节以**流式**方式直接写入存储空间的新 key，例如 `users/42/files/ab/3f9c...e1.pdf`，过程中同时计算大小与 SHA-256。超过上限（`ingest_config.max_upload_bytes`，默认 100 MiB，由 root 在设置中设定，并在上传开始时读取）的上传会在超出的第一个字节就被中止，并返回 `413`。
2. 它新增一条 `file_ingest_job` 数据行（持久化队列），记住路径、存储 key 与后端。请求返回 `202`；此时还不能被搜索。
3. 专用 worker 接手任务，把对象复制成私有临时文件交给解析器，并提取文本。
4. worker 接着以**暂存（staged，尚不可见）**的版本写入：
   - 一条 `file` 数据行：`raw_file_path = /Trips/2024/kyoto.pdf`、`file_name`、`extension`、`mime_type`、`size_bytes`、`content_hash`（字节的 SHA-256）、`storage_key`、`storage_backend`、`version = 1`，发布前 `is_current = false`；
   - 缺少的 **folder 数据行**：`/Trips`（depth 1，无上级）与 `/Trips/2024`（depth 2，上级为 `/Trips`）；已存在的文件夹则不动；
   - 一组 **chunk** 数据行（文本的 256 字符窗口，每个与前一个重叠 32 字符，见[分块与检索](./chunks-and-retrieval.md)）及其嵌入向量；它们的 `source_kind` 是 `file`，`source_id` 是该 file 数据行的 id；
   - 一条 `file_thumbnail` 数据行，保存第 1 页的微型 WebP 缩略图（它存放在 PostgreSQL，不在对象存储）。
5. 全部成功后，worker 才**发布**：该数据行变成 `is_current = true`，它的 chunk 也在同一步变成当前版本。在这之前宕机，不会有任何东西变得可见。上传的对象**就是**这个文件的原件：沿用同一个 key，字节不会被复制。

### 2. 编辑

重新上传到同一路径、在应用中编辑 Markdown／文本文件，或图书馆员执行 `text_edit`，都会产生**新版本**：

- 以新的 key 写入一个新对象（旧对象保留）；
- 新增一条 `file` 数据行，`version = 2`，`supersedes_file_id` 指向旧数据行；
- 旧数据行 `is_current = false`，它的 chunk 不再是当前版本，所以搜索只会看到新文本；
- 新数据行有自己的 chunk 与缩略图。

每个路径只能有一条当前版本（`user_id, raw_file_path` 上的部分唯一索引，条件为 `is_current AND deleted_at IS NULL`）。旧版本会作为历史保留，直到有人清除它们（见[root 存储清理](#root-存储清理)）。

### 3. 移动或重命名

把 `/Trips/2024/kyoto.pdf` 移到 `/Archive/kyoto-itinerary.pdf`（或重命名整个文件夹），只是**目录层面**的变更：

- 同一条数据行的 `file.raw_file_path` 与 `file.file_name` 被更新；缺少的上级 folder 数据行会被创建；移动或重命名文件夹时，会改写 folder 数据行的 `path`、`depth`、`name`，以及其下当前文件的路径；
- 文件 id、版本、chunk、嵌入向量、缩略图、`storage_key` 与 `storage_backend` 都不变；
- **存储空间中没有任何对象被读取、写入或改名。**

被移动的文件必须保留扩展名，且目标必须是空的（该处已有当前文件或文件夹时返回 `409 tree_path_conflict`）。若有摄取任务正在旧路径或新路径写入，移动会被拒绝。

### 4. 复制

复制是唯一会创建**新对象**的操作：原件以对象到对象的方式流式传输（每次一个 1 MiB 的块）到新的 key，过程中同时对字节计算哈希，并新增一条有自己 `storage_key` 的 `file` 数据行（`version = 1`）。单个文件的复制会重新切 chunk 并重新嵌入文本；文件夹复制则直接复制 chunk 数据行（含其嵌入向量），不重新嵌入。字节完全相同的内容会复用缩略图，而不是重新绘制。

### 5. 删除（移到纸篓）

删除是**软删除**，不会动到任何字节：

- 文件数据行被设置 `deleted_at`、`is_current = false` 与 `trash_entry_id`；它的 chunk 不再是当前版本，因此从搜索中消失；
- 一条 `trash_entry` 数据行把这次删除的内容归成一组（`kind` 为 `file` 或 `folder`、`original_path`、数量、`size_bytes`，以及 `deleted_by` 是本人还是图书馆员）。删除文件夹是一个条目：folder 数据行被移除，条目在 `folder_paths` 中记住每个相对的子文件夹路径，所以空文件夹也能重建；
- 对象仍留在存储空间，并且仍计入已用空间。

### 6. 还原

还原是把同一条数据行翻回来：清除 `deleted_at` 与 `trash_entry_id`、`is_current = true`、chunk 重新成为当前版本、重建缺少的上级文件夹。文件保留原来的 id。若原路径在这段期间被当前的文件或文件夹占用，文件会以 `name (restored).pdf` 还原，之后是 `(restored 2)`，依此类推，位于同一文件夹（并缩短以符合路径长度上限）。还原的文件夹会合并到该路径上已存在的文件夹。同样地，存储空间没有任何变化。

### 7. 永久删除

只有本人能这么做（图书馆员没有这个工具）：在纸篓中对单个条目选“永久删除”，或选“清空”。在同一个数据库事务中，服务会移除文件的每个版本（整条 `supersedes_file_id` 链）、它们的 chunk、缩略图、共享、已结束的任务，以及 `trash_entry`。它会收集不再被任何剩余数据行引用的存储 key。**只有在事务提交之后**，这些对象才会逐个从存储空间删除。若删除某个对象失败，只会记录并跳过：数据行已经不存在，遗留的对象无害（也没有任何数据行能触及它）。

## 对应关系详解

### `file` 数据表：每个版本一条数据行

| 字段 | 含义 |
| --- | --- |
| `id` | 永不复用。代理工具与链接以此 id 指向文件。 |
| `user_id` | 所有者；每条私有数据行都带有它（行级安全 RLS 依它过滤）。 |
| `raw_file_path` | 可见路径，例如 `/Trips/2024/kyoto.pdf`。已规范化（见下），最多 1,024 个字符。 |
| `file_name`、`extension`、`mime_type` | 由路径与内容推导。 |
| `size_bytes`、`content_hash` | 已存储原件的大小与 SHA-256。哈希用于 ETag、缩略图复用与复制校验，**不**用于去重：同样的字节上传两次会存成两个对象。 |
| `storage_key` | 不透明的对象 key：`users/{user_id}/files/{2 hex}/{32 hex}{ext}`（`FileService.new_storage_key`）。绝不包含路径。 |
| `storage_backend` | `local`、`r2` 或 `s3`。仅在 `storage_key` 为空时才为空（检查约束 `storage_backend_key_pair`）；旧的纯文本数据行可能没有已存储的原件。 |
| `version`、`supersedes_file_id`、`is_current` | 版本号（从 1 开始）、上一版本的 id，以及此数据行是否为现行版本。 |
| `deleted_at`、`trash_entry_id` | 纸篓状态（`trash_entry_id` 需要 `deleted_at`）。 |
| `staging_token` | 仅在 worker 的版本处于暂存、尚未发布时才有值。 |
| `total_chunks`、`chunk_profile`、`page_index_version` | 此版本如何被切 chunk。 |

两个值得知道的结果：

- 多条 `file` 数据行可以合法地共用同一个 `storage_key`。**重新摄取**（所有者要求的视觉重新摄取，或重建页码索引）会创建新的版本数据行并指向同一个已存储的原件，而不是复制它。这就是为什么永久删除只会移除**没有任何剩余数据行引用**的对象。
- 路径与 key 相互独立。同一个对象明天可以显示在不同的路径下。

### `folder` 数据表：文件夹是真实的数据行

文件是由 `raw_file_path` 标识的叶节点；文件夹则是明确的数据行（`folder`：`id`、`user_id`、`parent_id`、`path`、`name`、`depth`），每个账号内以 `(user_id, path)` 唯一。这让**空文件夹**得以存在，并让文件夹的身份独立于文件。

- 创建是**幂等且递归**的。`ensure_folder_chain`（`backend/app/module/knowledge/service/folder_chain.py`）依次走过 `/Trips`、`/Trips/2024`，并补上每个缺少的层级（`add_if_absent`），所以创建已存在的文件夹会成功，创建很深的路径会创建所有缺少的上级。图书馆员把文件写进尚不存在的文件夹时，靠的就是这个机制。
- 一个路径不能同时是两者：若某个文件夹路径上已有当前文件（或某个文件路径上已有文件夹），会返回 `409 tree_path_conflict`。
- 根目录 `/` 没有数据行；顶层文件夹的 `depth = 1` 且没有上级。

### 路径与 id

人用路径思考；系统以 id 为键。路径会变（移动、重命名、加上“(restored)”的还原），id 不会。因此图书馆员的工具以 **`file_id`** 指向单个文件：列表会打印 `file:<id> <path>` 与 `folder:<id> <path>`，只有在要创建新东西时才用路径。版本 id 永远指向它自己的版本，所以读取 `file:7` 一定得到该版本的文本。

### 规范化

每个路径在使用前都会被规范化：Unicode NFC、必须以 `/` 开头、最多 1,024 个字符、不得有反斜杠、控制字符、空段（`//`），也不得有 `.` 或 `..` 段。文件路径不得以 `/` 结尾。这些规则（`backend/app/module/knowledge/domain/path_domain.py`）确保路径不可能跳出文件库，而存储 key（由系统生成，并非由输入推导）则完全不受其影响。

## 存储后端

适配器位于 `backend/app/infrastructure/files/`，全都实现同一个小型协议：`save_stream`、`open_stream`、`size` 与 `delete`（另有整块缓冲区的 `save` 与 `read`，仅供下列少数调用者使用）。

| 后端 | 字节存放处 | 备注 |
| --- | --- | --- |
| `local` | 数据目录（`APSOR_DATA_DIR`）下的文件，以 key 作为相对路径，例如 `<data dir>/users/42/files/ab/3f9c...e1.pdf`。 | 会跳出数据目录的 key 会被拒绝。 |
| `r2` | 私有的 Cloudflare R2 存储桶。 | 使用 S3 API 与 R2 默认值（`auto` 区域、path-style 寻址、不创建存储桶）。 |
| `s3` | 任何私有的兼容 S3 存储桶：内置的 RustFS 服务（Compose profile `rustfs`）、MinIO、AWS S3。配置中接受 `rustfs` 作为别名；数据行一律存 `s3`。 | 可在每个 key 前加上可选前缀（`APSOR_R2_PREFIX`／`APSOR_S3_PREFIX`）。 |

应用从不生成预签名或公开的 URL：每个字节都在权限检查之后经由 API 传送。R2 的凭据是机密文件，而非环境变量（[配置](./configuration.md)）。

### 选择与混用后端

`APSOR_STORAGE_BACKEND`（`local`、`r2`、`s3` 或 `auto`）决定**新**写入的去向。`auto` 在 R2 完整配置时选 R2，否则在 S3 完整配置时选 S3，否则选本机。读取则跟着**数据行**：存储路由器（`storage_router.py`）用 `file.storage_backend` 找到对象，只有空值才会退回配置的默认值。因此迁移期间档案馆可以混用，且每个配置完整的适配器都会被构建，让旧数据行仍可读取。

### 写入：流式、原子、可中止

- **本机磁盘**：每次写入先写到目标文件夹中的临时文件（`.<name>.<random>.part`），最后一个块写完后 flush 并 `fsync`，再以重命名（`os.replace`）放到位。读取者永远看不到不完整的原件，失败或被取消的上传不会留下任何东西。
- **R2／S3**：适配器缓冲一个分段。短于一个 8 MiB 分段的流变成单个 `PUT`；较长的则变成使用 8 MiB 分段的 S3 **分段上传（multipart upload）**。任何错误、超过大小上限而被拒，或请求被取消，都会**中止**该分段上传，不留下孤立的分段。
- 上传（`POST /files/async`、聊天上传、伙伴帧）逐块读取，并在流式过程中强制执行上限。
- 每次传输的峰值内存：本机磁盘约一个块；对象存储约一个分段加一个块，与文件大小无关。

### 读取：1 MiB 块与 Range 请求

下载、内嵌查看、被共享文件的下载与文件夹 ZIP，都以 1 MiB 块从存储空间流式传输。对象在响应开始前就先打开，所以缺少对象会干净地失败，而不是传到一半才出错。HTTP `Range` 请求由后端自己的范围读取处理（磁盘上是 seek，对象存储上是范围 `GET`）；PDF 查看器与媒体播放器就是靠这个跳着读。存储空间拒绝的范围会返回 `416` 与 `Content-Range: bytes */size`，绝不会当成存储服务故障。

### 哪些会整个读入，以及原因

流式是原则。以下是例外，每一个都有上限：

- **需要随机访问的解析器**（PDF、DOCX、PPTX、电子表格、缩略图、图片解码）绝不会拿到内存中的整个文件。原件被流式写入私有临时文件，再把其路径交给解析器；用完即删，失败时也一样。
- **纯文本原件**会被解码成单个字符串（受上传上限限制）；逐字的 chunk 读取与 chunk 范围回填，只有在已存储对象不大于上传上限时才会整个读入。
- 发给视觉供应商的**内嵌图片**，以及**随聊天消息发送的图片**的缩小副本，各需要一个完整缓冲区。

### 错误

存储失败会被转成安全的错误（`StorageObjectMissingError`、`StorageRangeNotSatisfiableError`、`StorageUnavailableError`、`StorageConfigurationError`）；供应商的消息会被丢弃，因此 API 响应不会包含端点细节或凭据。

### 在后端之间迁移

因为数据行记录了自己的后端，迁移就是“复制、校验、更新”的任务，须在停止 API 与 worker 后执行（`backend/script/`）：

- `migrate_storage_to_r2.py`：本机磁盘迁移到 R2（`--dry-run`、`--copy`、`--verify`，最后 `--delete-local`）。只有在远端字节与内容哈希相符后才更新数据行，且除非明确要求，绝不删除本机数据。
- `migrate_storage_user_prefix.py`：把早于 `users/{user_id}/` 前缀的旧 key 移到该前缀之下（读取、写入、校验、更新每一条共用该 key 的 `file` 与 `file_ingest_job` 数据行，再删除旧对象）。

务必先备份并验证 PostgreSQL 与存储空间。存储桶不得设置会删除已存储对象的生命周期到期规则。

## 其他被存储的东西

| 东西 | 存放处 | 备注 |
| --- | --- | --- |
| 文件库原件 | 对象存储，`users/{user_id}/files/{2 hex}/{32 hex}{ext}` | 如上所述。 |
| 缩略图 | PostgreSQL 数据表 `file_thumbnail`（微型 WebP，长边 320 px，通常小于 12 KiB，存于 `bytea` 字段） | 每个文件版本一张，与文件数据行在同一事务中写入，并随之级联删除。`status` 为 `ready`、`none`（没有可画的内容）或 `failed`。SVG 在受严格限制的子进程中栅格化。**不在对象存储中。** |
| 伙伴帧 | 对象存储，`users/{user_id}/companions/{companion_id}/{token}.avif` 或 `.webp` | 仅限账号自己的自定义伙伴；`companion_frame` 保存 `storage_key`、`storage_backend`、大小与 SHA-256。内置伙伴的图片随前端一起发行，不会按账号存储。 |

### 聊天上传

随聊天消息发送的文件是普通的文件库文件。它通过一般路径上传（流式传输、暂存，再建立持久摄取任务；大小上限与接受的类型相同）到账号的**聊天上传文件夹**，所以它的原件和其他文件一样位于 `users/{user_id}/files/...` 之下。

- 该文件夹是带有 `system_role = 'chat_upload'` 的 `folder` 数据行（每个账号一个，由部分唯一索引强制），固定位于根目录路径 `/Chat uploads`；界面会按读者的语言显示名称。它是系统文件夹：无法重命名、移动或删除（`409 system_folder_locked`），但其中的内容可照常管理。它按角色按需创建；若该路径已有普通文件夹，该文件夹会成为系统文件夹。`downloads` 角色标记 `download_url` 默认存入的 `/Downloads` 文件夹，规则相同。
- 每次上传都是一个新文件；名称已被使用时会加上 " (2)"、" (3)" 等后缀。不会去重，也不会就地建立版本。
- 摄取任务在排入队列时就预留文件 id，所以消息能在索引完成前指名该文件。在输入框移除文件标签或离开聊天，会中止进行中的上传，但绝不会删除已存储的文件。
- 较早版本的临时聊天图片（`chat-temp/`、`chat-images/`）已由一次性的 worker 回填移入各所有者的聊天上传文件夹；见[后台工作](./background-work.md)。

### 哪些“不”在对象存储中

chunk、嵌入向量、记忆、摘要、对话、缩略图、设置与摄取队列都是 PostgreSQL 数据行。Valkey 只保存可丢弃的缓存与进度数据。RabbitMQ 只保存唤醒提示。供应商 API 密钥在 PostgreSQL 中加密保存。纸篓没有单独的存储：纸篓中的文件保持在原处。

## 生命周期与安全

### 纸篓规则

- 删除一律先移到纸篓。图书馆员的 `trash` 工具是同样的软删除，可以还原；只有本人能永久删除。
- 同一路径删除两次会产生两个条目。
- 还原规则见[还原](#6-还原)。从文件夹条目中只还原单个文件，会降低该条目的数量，并在变空时移除该条目。
- 纸篓中的条目仍计入存储用量。“清空”只会移除确认窗口打开时就存在的条目；若之后又新增了，则什么都不删除，由本人重新查看。
- 若条目中的文件仍有进行中的摄取任务，永久删除会被拒绝。

### root 存储清理

root 可以释放空间，却无法窥看账号内部。在 `/api/v1/admin/storage-cleanup` 之下：

- root 只看得到**每个账号的汇总**：纸篓条目、文件与字节数，以及旧的非当前版本的数量与字节。绝不包含名称、路径或内容。
- 两种动作：`empty_basket`（早于截止时间的纸篓条目）与 `prune_versions`（超过最新 `keep_versions` 个之外、且在截止时间前被取代的历史版本）。当前版本、纸篓条目与故事记忆绝不会被动到。
- 计数与删除都在**每位所有者自己的会话**（其 `user_id`）中执行，使用与本人“永久删除”相同的清除代码。没有放宽任何 RLS 策略。
- 一次执行需要新鲜的**预览**（不超过 24 小时），重复该预览的选项，只移除开始时所计数的 id，且需要再次输入 root **密码**。执行是一条持久的 `storage_cleanup_run` 数据行（审计记录），由 worker 认领；租约三度丢失的执行会被标为失败。
- 每个受影响的账号，每次执行会收到一条仅限所有者的 `storage_cleanup_notice`（条目、文件、字节），可自行关闭；每个被清除的版本还会有一条 `storage_cleanup_tombstone`，让旧链接返回 `404 file_version_cleaned_up`，而不是单纯的“找不到”。
- 与任何清除相同，字节在数据库提交之后才删除，且仅当没有任何剩余数据行引用该 key。

### 只读共享

所有者可以把**单个文件或单个文件夹子树**共享给指名的账号（`file_share`：`item_kind` 为 file 或 folder、`file_id` 或 `folder_id` 加 `folder_path`、`recipient_user_id`、`permission = 'read'`；每个条目最多 100 条共享，不能共享给自己）。没有任何东西被复制：接收者的“与我共享”服务通过范围很窄、仅能 SELECT 的策略读取所有者的数据行，并流式传输所有者的对象。接收者可以搜索被共享的文件：在同一个接收者范围下，另一条仅能 SELECT 的策略只公开共享所覆盖文件的当前文件 chunk（以及它们的嵌入向量），搜索会把这些结果标记为共享。记忆、摘要、对话历史与对话没有共享策略，所以所有者的其他内容永远看不到。

接收者可以把被共享的条目**复制**到自己的文件库。这会把字节流式写成**接收者自己前缀下的新对象**，并排入普通的摄取任务（每次复制最多 200 个文件与 256 MiB），所以副本完全独立。永久删除文件会一并移除指向它的共享。

### 安全

- **路径规范化**让每个路径都留在文件库内（见[规范化](#规范化)）。存储 key 由服务器以账号 id 与随机值生成，本机适配器也会拒绝任何解析后跳出数据目录的 key。
- **账号前缀**：每个 key 都以 `users/{user_id}/` 开头，所以不同账号的对象不会共用目录，而且在打开任何 key 之前，访问一律先由 PostgreSQL（RLS）决定。
- **应用来源（origin）上不执行任何东西。** 原件一律带 `X-Content-Type-Options: nosniff`、`Content-Disposition` 头与严格的 Content-Security-Policy：除 PDF 外一律为 `default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox`，因此上传的 HTML 或 SVG 文件无法执行脚本，也碰不到应用的 cookie。PDF 使用 `default-src 'none'; frame-ancestors 'self'`，让浏览器的 PDF 查看器能打开它们。缩略图以 `default-src 'none'; sandbox` 提供。SVG 文件只在独立、受沙箱限制的子进程中栅格化。
- **字节路径上没有凭据**：R2 凭据以只读文件挂载，存储错误也从不带有供应商消息。

## 术语表

- **对象存储（object storage）**：以 key 寻址、名为对象（blob）的扁平存储；没有真正的文件夹。R2 与 S3 都是对象存储。
- **Key**：对象的名称，这里是 `users/{user_id}/files/{2 hex}/{32 hex}{ext}`。
- **不透明（opaque）**：不含可被读回的含义（key 完全不透露文件的路径或名称）。
- **分段上传（multipart upload）**：S3 把大对象分段上传、最后组合的方式；可以中止。
- **Range 请求**：只请求文件部分字节的 HTTP 请求。
- **Chunk**：文件文本中短而重叠的窗口，是搜索的单位。
- **RLS**：PostgreSQL 的行级安全，把每个查询限制在当前账号的数据行。
- **软删除（soft delete）**：把数据行标记为已删除，但不真正移除。
- **墓碑（tombstone）**：一条小记录，表示某物被刻意移除。
