# 数据模型

本页说明 Apsor Archive 的 PostgreSQL 数据库中的每一张数据表：它存放什么、谁可以读写、与其他数据表如何关联。内容同时写给好奇的读者与开发者，因此每个章节都先讲概念，再列出精确名称。数据表由 `backend/app/module/*/model/` 中的 SQLAlchemy 模型定义，并由 `backend/alembic/versions/` 中的 Alembic 版本（revision）创建。

延伸阅读：[系统架构](./architecture.md)（各组件如何配合）、[安全性](./security.md)（威胁模型）、[功能](./features.md)（产品能做什么）。

## 目录

1. [概览](#概览)
2. [访问类别](#访问类别)
3. [结构变更如何进行](#结构变更如何进行)
4. [1. 身份与设置](#1-身份与设置)
5. [2. 档案馆的文件与文件夹](#2-档案馆的文件与文件夹)
6. [3. 检索索引](#3-检索索引)
7. [4. 记忆与摘要](#4-记忆与摘要)
8. [5. 摄取与维护任务](#5-摄取与维护任务)
9. [6. 纸篓、共享与清理](#6-纸篓共享与清理)
10. [7. 代理对话](#7-代理对话)
11. [8. 代理工具与集成](#8-代理工具与集成)
12. [9. 伙伴与图书馆员](#9-伙伴与图书馆员)
13. [10. 供应商与全局设置](#10-供应商与全局设置)
14. [术语表](#术语表)

## 概览

**数据库里有什么。** PostgreSQL 17 是系统所知一切事物的唯一真实来源：账号、文件与文件夹清单、从文件切出的可搜索文本片段、记忆、代理（agent）的对话、后台任务状态，以及各项设置。它**不**存放你的原始文件。你上传的 PDF、照片或电子表格，其字节会存放在本机磁盘、私有的 Cloudflare R2 存储桶，或兼容 S3 的存储桶（每个文件由 `file.storage_backend` 决定）。数据库只保存指向这些字节的指针（`file.storage_key`），以及由它们衍生出的所有内容。PostgreSQL 中仅有的二进制数据都很小：文件缩略图（每张最多 32 KiB，存于 `file_thumbnail.data`）与加密后的供应商密钥。Valkey（缓存与进度总线）和 RabbitMQ（可选的 worker 唤醒提示）都是可丢弃的，不保存任何真实数据；请见[系统架构](./architecture.md)。

**每条私有数据行只有一位所有者。** Apsor Archive 是为家庭或小型团队设计，每个人都有私有的档案馆。因此几乎每张数据表都有 `user_id` 列，标明该数据行属于哪一个账号。这道界线由 PostgreSQL 本身以行级安全（RLS，下文说明）强制执行，而不只靠应用程序代码。

**示例。** 你上传 `/Trips/Italy/itinerary.pdf`（30 页）。原始字节会存放到对象存储的不透明 key 下，例如 `users/<user_id>/files/ab/<32 个十六进制字符>.pdf`。数据库则会得到：

- 一条 `file` 数据行（版本、路径、大小、哈希与存储 key），
- 在 worker 读取并建立索引期间，一条 `file_ingest_job` 数据行，
- 约 40 条 `chunk` 数据行（可搜索的片段，各自带有向量嵌入），
- 一条 `file_thumbnail` 数据行（小预览图）。

这一切都标有你的 `user_id`，因此其他账号完全看不到。

**数据表如何分组。** 61 张应用程序数据表分成十组，即下方的编号章节。第 62 张数据表 `alembic_version` 属于迁移工具。

| # | 分组 | 数据表 |
|---|------|--------|
| 1 | 身份与设置 | `app_user`、`user_session`、`user_profile_card`、`frequently_used_prompt`、`librarian_access` |
| 2 | 档案馆的文件与文件夹 | `file`、`folder`、`file_thumbnail` |
| 3 | 检索索引 | `chunk` |
| 4 | 记忆与摘要 | `memory`、`memory_summary` |
| 5 | 摄取与维护任务 | `file_ingest_job`、`file_index_rebuild_job`、`url_download` |
| 6 | 纸篓、共享与清理 | `trash_entry`、`file_share`、`storage_cleanup_run`、`storage_cleanup_notice`、`storage_cleanup_tombstone` |
| 7 | 代理对话 | `account_chat_endpoint_grant`、`agent_conversation`、`agent_entry`、`agent_run`、`agent_approval`、`chat_upload_backfill`、`agent_web_source`、`saved_question`、`agent_schedule` |
| 8 | 代理工具与集成 | `mcp_server`、`mcp_server_tool`、`mcp_lan_host`、`connector_oauth_client`、`connector_connection`、`auth_identity`、`connector_oauth_state` |
| 9 | 伙伴与图书馆员 | 19 张 `companion*` 数据表 |
| 10 | 供应商与全局设置 | `chat_provider_config`、`embedding_provider_config`、`web_search_provider_config`、`web_fetch_provider_config`、`provider_error_notice`、`agent_config`、`ingest_config`、`file_index_config`、`vector_search_config`、`system_prompt_section` |

整体概况，以一张图表示：

```text
                         app_user（身份，不受 RLS 管辖）
                              |  下列几乎每条数据行都有 user_id
   +--------------+-----------+-------------+------------------+
   |              |                         |                  |
 file/folder   memory/summary        agent_conversation    companion*
   |              |                         |
   +----> chunk <-+----- 对话历史窗口 ------+   （唯一的检索数据表，
            |                                     按 source_kind 多态）

 全局设置（所有人可读，仅 root 可写）：供应商、限制值、
 提示词分区、伙伴世界内容、MCP 局域网允许列表。
```

## 访问类别

每张数据表都恰好属于一个访问类别，类别决定谁能读写它。每次运行测试时，`backend/tests/conftest.py` 中的结构 fixture 都会检查这个分类（`PRIVATE_TABLES`、`GLOBAL_TABLES` 与其他列表），所以新数据表不可能在没有刻意选择类别的情况下上线。

**白话说明行级安全。** 行级安全（RLS）是 PostgreSQL 的功能，会在数据表上挂一道过滤条件：不论应用程序发出什么 SQL，查询都只能看到（或修改）过滤条件允许的数据行。此处的过滤条件会比对数据行的 `user_id` 与应用程序在每个数据库事务开头设置的 `app.user_id`。请求与限定范围的 worker 工作都以低权限、不可登录的数据库角色 `apsor_app` 运行，私有数据表使用 `FORCE ROW LEVEL SECURITY`，并采用默认拒绝：没有匹配的策略就看不到任何数据行。事务局部设置会在 commit 或 rollback 时消失，因此连接池中的连接不会把某位用户的身份带进下一个请求。会话辅助函数位于 `backend/app/infrastructure/database/session.py`。

| 类别 | 数据表 | 谁能读 | 谁能写 |
|------|--------|--------|--------|
| **私有，仅所有者** | 大多数档案馆、记忆、任务、代理、MCP、Google 连接（`connector_connection`）与伙伴数据表 | 所属账号 | 所属账号 |
| **身份认证** | `app_user`、`user_session`、`auth_identity`、`connector_oauth_state` | 不受 RLS 管辖（见下文） | 认证服务与 root 的账号管理 |
| **所有者可读、root 可写** | `account_chat_endpoint_grant` | 所属账号 | 仅 root |
| **全局设置** | 供应商数据表、`agent_config`、`ingest_config`、`file_index_config`、`vector_search_config`、`system_prompt_section`、`provider_error_notice`、`mcp_lan_host`、`connector_oauth_client`，以及伙伴世界数据表 | 每个已登录的请求 | 仅 root |
| **仅限 root** | `storage_cleanup_run` | 仅 root | 仅 root |
| **管理员代管的私有数据** | `companion_account_policy`、`companion_user_config`、`companion_admin_story_override` | 所属账号（只读） | root，须在伙伴管理范围内 |
| **审计** | `companion_admin_access_log` | root，须在伙伴管理范围内 | 仅限由 root 在伙伴管理范围内追加写入 |

### 私有的仅所有者数据表

每条数据行都有 `user_id bigint NOT NULL`（唯一例外是下文的故事记忆）。名为 `<table>_owner` 的策略只在 `user_id` 等于事务的 `app.user_id` 时才允许 `ALL` 命令，`USING` 与 `WITH CHECK` 子句皆然，因此账号既看不到、也无法替别人创建数据行。

父子数据行以**复合 `(id, user_id)` 外键**连接。例如 `chunk.rebuild_job_id` 搭配 `user_id` 指向 `file_index_rebuild_job(id, user_id)`，而 `file.supersedes_file_id` 搭配 `user_id` 指向 `file(id, user_id)`。由于所有者是键的一部分，即使不依赖 RLS，数据行也无法引用属于其他账号的父数据行。因此每个父数据表都声明唯一约束，例如 `uq_file_id_user_id`。只该清除链接的删除行为使用 PostgreSQL 的列列表语法，例如 `ON DELETE SET NULL (supersedes_file_id)`，所以所有者列永远不会被设为空值。

账号会先被停用（`app_user.disabled_at`）。之后根账号可以永久删除已停用的普通账号（`POST /api/v1/accounts/{user_id}/delete`，需再次输入该账号的用户名与根账号密码）。账号私人数据行指向 `app_user` 的每个外键都是 `ON DELETE CASCADE`，因此删除 `app_user` 那一行会在同一个事务中移除整个典藏；存储的对象（文件字节、伙伴画格、头像）会在该事务中列出，并在提交后删除。只要后台工作者仍持有该账号的任务，删除就会被拒绝。指向根账号的两个外键（`app_user.created_by_user_id` 与 `companion_admin_access_log.actor_user_id`）保持 `ON DELETE RESTRICT`，根账号本身无法删除。

### 不受 RLS 管辖的身份认证数据表

`app_user`、`user_session`、`auth_identity` 与 `connector_oauth_state` 刻意不使用 RLS。登录时必须先查询用户名，再查询 session cookie，此时还没有任何用户上下文，数据库无从知道“是谁在问”。这些数据表保存的是身份而非档案馆内容。session 只存储 cookie 令牌的 SHA-256 哈希，待处理的 Google 登录也只存储其 `state` 的哈希。接触这些数据表的代码路径很小，位于 auth 模块中。

### 全局设置数据表

整个部署共用的设置（供应商端点、运行时限制、提示词分区、伙伴世界文本）不属于任何账号。每张这类数据表有两条策略：`<table>_read` 让任何请求都能读取，`<table>_root_write` 只让 `app.user_role` 为 `root` 的事务写入。因此普通账号可以读取塑造自己体验的设置，却无法更改。这些数据表中的 API 密钥一律加密存储，绝不以明文返回。

### 仅限 root 的数据表

`storage_cleanup_run` 只有一条 `storage_cleanup_run_root` 策略，所有命令都要求 `app.user_role = 'root'`。它是管理员存储空间清理的审计账本，只存各账号的计数，绝不存文件名、路径或内容。请见[第 6 节](#6-纸篓共享与清理)。

### 共享的故事记忆数据行（`user_id IS NULL`）

图书馆员有一份所有账号都能读的共享故事。这些数据行放在同样的 `memory` 与 `chunk` 数据表中，但**没有所有者**：`user_id IS NULL`。检查约束把这两项事实绑在一起（`memory.story_global`：`(subject = 'story') = (user_id IS NULL)`，`chunk` 对 `source_kind = 'story_memory'` 也有相同规则）。额外的策略（`memory_story_read`、`chunk_story_read`）让任何已登录账号只能 `SELECT` 无所有者的数据行，而 `*_story_root_write` 只让 root 写入。所有者策略仍覆盖其他一切，所以账号自己的数据行不会变成无所有者，普通账号也永远无法写入故事数据行。

### 人生故事与伙伴管理范围（`subject = 'life_story'`）

图书馆员为某个账号写下的人生故事，是该账号自己的 `memory` 数据行，`subject = 'life_story'`：它永远有所有者，因此和任何私有数据行一样受所有者策略覆盖。这是继 `file_share` 与故事记忆之后，第三个经所有者批准的共享例外：**伙伴管理范围，仅限 `subject='life_story'`，只能读取与更新，并留下记录**。`memory` 上的两条额外策略 `memory_life_story_admin_read`（`SELECT`）与 `memory_life_story_admin_update`（`UPDATE`，`USING` 与 `WITH CHECK` 使用同一条件）只在 `app.user_role = 'root'`、`app.admin_scope = 'companion'` 且 `subject = 'life_story'` 时生效。它们永远不会匹配到 `user`、`agent` 或 `story` 数据行，没有新增或删除策略（root 的删除是设置 `deleted_at` 的软删除），`chunk` 上也没有：root 能读取与编辑人生故事的文本，但永远碰不到它的窗口或嵌入。两个行触发器在每个会话中都成立，迁移角色也不例外。`memory_identity_fixed`（BEFORE UPDATE）拒绝任何对 `user_id` 或 `subject` 的更改，因此没有记忆能移到其他所有者或主体。`memory_life_story_guard`（BEFORE INSERT、UPDATE、DELETE）拒绝对人生故事的每一次写入，只有伙伴流程的写入者例外（它设置事务范围内的 `app.life_story_writer = 'worker'`，仅有 `LifeStoryMemoryRepository` 在所有者的会话中这么做），以及在伙伴管理范围内只更改 `title`、`content`、`updated_at` 与 `deleted_at` 的更新。所有者、代理，以及该范围外的 root 都会被拒绝（`life_story_read_only`）。移除软删除故事的记忆，以及编辑后重新切分窗口，都以 `companion_story_job` 中的 `sync` 任务进行，由 worker 在所有者自己的会话中执行。每一次全文读取与每一次编辑都会追加记录到 `companion_admin_access_log`。

### 只读文件共享（`file_share` 与接收者范围）

所有者可以把单个文件或单个文件夹子树以只读方式共享给指定账号。这项授权就是一条 `file_share` 数据行。接收者只能通过“与我共享”服务读取被共享的数据行，该服务会在自己的语句期间设置事务设置 `app.share_scope = 'recipient'`（`session.py` 中的 `share_recipient_scope`）。只有此时，三条仅限 `SELECT` 的策略才会生效：`file` 上的 `file_share_read`、`folder` 上的 `folder_share_read`，以及 `chunk` 上的 `chunk_share_read`。最后一条（所有者的决定，2026-12-07）让接收者可以搜索被共享的文件：它只放行一个当前、未删除、且有有效共享覆盖的文件的当前、非暂存 `source_kind = 'file'` 片段，并与 `file_share_read` 共用同一个谓词函数 `file_share_covers(owner, file_id, path)`。嵌入存放在 `chunk` 上，所以不涉及其他数据表。其他数据表都没有共享策略，所以时间线、记忆、摘要、对话历史与对话都不会暴露其他账号的数据行。`file_share` 本身有所有者策略，并加上 `file_share_recipient_read`，让接收者看得到发给自己的授权。

### 伙伴管理范围

root 可以为每个账号配置伙伴功能，这需要接触属于这些账号的数据行。在 `/api/v1/admin/companions` 之下，root 的事务还会带有 `app.admin_scope = 'companion'`（`apply_admin_scope`；除非角色已经是 `root`，否则它会拒绝，因此被代理登录的会话永远无法开启它）。该范围只会开启伙伴数据表上名为 `<table>_companion_admin` 的额外策略：`companion_bond`、`companion_story`、`companion_story_job`、`companion_generated_story`（所有命令）、`companion` 与 `companion_preference`（只读，让 root 能看到自定义伙伴名称），以及管理员代管的数据表。在 `memory` 上它只开启人生故事数据行（读取与更新，见上文）；它不开启任何其他档案馆数据表，也不开启任何片段。root 每一次读取人生故事全文、每一次对单个账号伙伴设置的变更，都会追加记录到 `companion_admin_access_log`，账号的伙伴页面也会明说这件事。

### 代理登录（impersonation）

root 可以刻意以另一个账号的身份登录以协助排除问题。这是受信任的恢复功能，而不是 RLS 的例外：root 启动一个*有标记*的会话（`user_session.impersonator_user_id` 设为 root 的 id），此后每项授权决定都由**目标账号的角色与 `user_id`** 驱动，因此该会话看到的恰是该账号所见，也无法开启管理范围。回到 root 需要再次输入 root 密码。代理登录对被登录的账号用户是可见的。root 是整个部署中信任度最高的凭据；RLS 描述的是正常运行时账号之间如何分隔，不应被理解为防范恶意 root 的保护。

### Worker 会话

后台 worker 需要跨所有账号寻找工作（下一个排队的任务、租约过期的任务）。它们用具特权的维护会话完成这件事，该会话只返回 id，接着切换到任务所有者的限定范围会话去做真正的事。维护会话从不读取或更改其他所有者的私有内容。请见 `session.py` 中的 `maintenance_session`。

## 结构变更如何进行

结构以 **Alembic** 做版本管理。迁移工具会多建一张数据表 `alembic_version`，只有一行，记录最新已应用版本的 id；它是记账用途，不是应用程序数据。模型的变更要在 `backend/alembic/versions/` 中有对应的版本做出同样变更才算完成（目前约有 90 个版本，串成单一链）。版本除了列与索引，也包含行级安全的角色、授权与策略。新的私有数据表需要 `user_id`、所有者安全的复合外键、RLS 策略、给 `apsor_app` 的授权，以及测试 fixture 数据表分类中的一个条目；新的全局设置数据表需要“所有人可读、root 可写”的策略。测试套件会对可丢弃的数据库运行整条 Alembic 链并验证策略，但升级与降级仍应在开发数据库上试一次。请见[开发指南](./development.md)。

---

## 1. 身份与设置

*账号是谁、如何登录，以及每个人自己的偏好。*

```text
app_user 1 ---- * user_session          （cookie 会话，可含代理登录者）
   |  1 ---- * user_profile_card
   |  1 ---- * frequently_used_prompt
   |  1 ---- 0..1 librarian_access
   *----> chat_provider_config           （四个端点槽位，见第 10 节）
```

### `app_user`

- **用途：** 每个账号一行；同时保存该账号的配额、用量计数、AI 端点指派与头像引用。
- **访问：** 身份认证数据表，不受 RLS 管辖。root 通过 API 管理账号。
- **重要列：**
  - `username`（唯一，最多 64 字符，不可变）、`display_name`（1 到 80 字符）、`password_hash`、`role`（`root` 或 `user`）。
  - 生命周期：`is_active`、`disabled_at`（有检查约束把两者绑在一起：启用就不能有 `disabled_at`）、`must_change_password`、`password_changed_at`、`created_by_user_id`、`last_login_at`。
  - `story_locale`（`en`、`zh-TW` 或 `zh-CN`）：此账号所读的图书馆员故事所用语言。
  - 用量计数：`prompt_tokens`、`completion_tokens`、`total_tokens`、`cached_tokens`、`api_calls`、`agent_turns`、`embedding_characters`、`web_search_calls`、`web_fetch_calls`、`last_agent_activity_at`（皆为非负数）。
  - 各类别配额（`chat`、`embedding`、`web_search`、`web_fetch`）：`*_enabled`、`*_granted`（NULL 表示无限制），以及 `*_used_before_reset`，即上次管理员重置时记下的终身计数，因此当前周期用量为终身计数减去此值。
  - AI 端点槽位：`chat_provider_config_id`（主要）、`aux_provider_config_id`（辅助）、`chat_backup_provider_config_id`、`aux_backup_provider_config_id`、`schedule_provider_config_id`（定时任务槽位）与 `schedule_backup_provider_config_id`，另有 `chat_compaction_threshold_tokens`（1,000 到 1,000,000）。账号只存储端点 id，绝不存储模型、推理强度或密钥。辅助或定时任务槽位为 NULL 时继承主要端点（定时任务备用为 NULL 时，只有在定时任务槽位继承时才继承主要备用）；删除端点会把指名它的槽位设为 NULL（`ON DELETE SET NULL`）。
  - 头像：`avatar_storage_backend`、`avatar_storage_key`、`avatar_sha256`、`avatar_updated_at`，必须全部设置或全部为 NULL。
- **不变式：** 恰好一个 root，由部分唯一索引 `uq_app_user_single_root`（`role` 且 `role = 'root'`）强制。账号只会停用，不会删除。
- **关联：** 通过 `user_id` 成为几乎所有其他数据表的父表；它引用 `chat_provider_config`（身份认证切片通往知识切片的唯一结构连接）以及自身（`created_by_user_id`）。

### `user_session`

- **用途：** 一次浏览器登录。
- **访问：** 身份认证数据表，不受 RLS 管辖。
- **列：** `token_hash`（cookie 令牌的 SHA-256，唯一；令牌本身绝不存储）、`user_id`、`impersonator_user_id`（仅在有标记的代理登录会话设置）、`created_at`、`expires_at`、`last_seen_at`。
- **关联：** `user_id` 与 `impersonator_user_id` 都引用 `app_user`（`ON DELETE CASCADE`）。

### `user_profile_card`

- **用途：** 简短、有顺序的卡片（“关于我”、“我喜欢的回答方式”），向代理描述这个账号。整组卡片会在新对话创建时，以 `user_profile` 分区冻结进去。
- **访问：** 仅所有者。
- **列：** `title`（1 到 120 字符）、`content`（1 到 2000）、`sort_order`（非负数）。
- **关联：** `user_id` 引用 `app_user`（`CASCADE`）。

### `frequently_used_prompt`

- **用途：** 账号在空白聊天页看到的快捷提示。
- **访问：** 仅所有者。
- **列：** `title`（1 到 80）、`prompt_text`（1 到 4000）、`sort_order`。服务层限制每个账号最多 20 行（`MAX_FREQUENT_PROMPTS`）。id 是 `GENERATED BY DEFAULT AS IDENTITY` 值，PostgreSQL 永不重复使用，因此过期的浏览器标签页不会不小心编辑到刚创建的提示。

### `librarian_access`

- **用途：** 账号针对图书馆员改动档案馆时“先问我”的开关。
- **访问：** 仅所有者；root 没有跨账号视图。
- **列：** `user_id`（主键，所以每个账号至多一行）、`ask_before_write`、`ask_before_move`、`ask_before_trash`（默认皆为 false）。没有这一行表示所有开关都关闭。开关只决定图书馆员是先问人还是自动执行；无论哪一种，图书馆员都能做这三种变更。

---

## 2. 档案馆的文件与文件夹

*档案馆：有哪些文件、放在哪里、字节在哪里。*

```text
folder（树状，parent_id）         file（每个版本一行）
   path "/Trips/Italy"   ...     raw_file_path "/Trips/Italy/itinerary.pdf"
                                    |  supersedes_file_id -> 较旧版本
                                    |  1 ---- 0..1 file_thumbnail
                                    |  trash_entry_id -> trash_entry（第 6 节）
```

### `file`

- **用途：** 档案馆中每个已存储**版本**一行。
- **访问：** 仅所有者，另有给共享接收者的只读 `file_share_read` 策略（在接收者范围下，仅限当前且未删除的被共享数据行）。
- **重要列：**
  - 身份与位置：`raw_file_path`（可见路径）、`file_name`、`extension`、`mime_type`、`size_bytes`、`content_hash`（SHA-256 十六进制）。
  - 字节：`storage_key` 与 `storage_backend`（`local`、`r2` 或 `s3`）。该 key 是不透明的（`users/<user_id>/files/<2 个十六进制>/<32 个十六进制><扩展名>`，由 `FileService.new_storage_key` 生成），所以移动或重命名文件只会改变 `raw_file_path`，不会动到字节。检查约束要求 `storage_key` 与 `storage_backend` 必须同时设置或同时为 NULL。
  - 版本管理：`version`（至少 1）、`supersedes_file_id`（前一版本）、`is_current`、`deleted_at`（软删除）、`trash_entry_id`。
  - 衍生内容：`ai_summary`、`ai_tags`、`document_type`、`extraction_method`、`total_chunks`。
  - 索引状态：`chunk_profile`（当前片段切分时所用的形状：`windows:256:32:w1`；任何其他值表示文件是在窗口之前切分的，在重建重新切分之前视为过期）、`page_index_version`（NULL 表示片段早于页码功能）、`staging_token`（worker 尚未发布的版本等待期间设置；用来隔离重试与过期的 worker）。
  - 视觉：`vision_prompt_sha256`、`vision_prompt_mode`（`image` 或 `document`）、`vision_description_language`，记录图片或扫描文档是如何被描述的。
- **不变式：** 部分唯一索引 `uq_file_current_path` 让每个 `(user_id, raw_file_path)` **只能有一个当前且未删除的版本**。重新上传同一路径会插入新数据行并把旧数据行标为非当前；id 永不重复使用，软删除之后也一样。`trash_entry_id` 只有在设置了 `deleted_at` 时才能设置。`raw_file_path` 上的 trigram 索引支持路径搜索。
- **关联：** `supersedes_file_id` 指向另一条 `file`（`SET NULL`）；`trash_entry_id` 指向 `trash_entry`；子表为 `file_thumbnail`、`chunk`（以 `source_kind = 'file'`）、`file_ingest_job` 与 `file_share`。

### `folder`

- **用途：** 明确的文件夹记录，让空文件夹、文件夹身份与文件夹移动不必依赖文件存在。文件叶节点不存在这里；它们的位置是 `file.raw_file_path`。
- **访问：** 仅所有者，另有给文件夹共享接收者的 `folder_share_read`。
- **列：** `parent_id`、`path`、`name`、`depth`（至少 1）、`system_role`（NULL、账号聊天上传文件夹的 `chat_upload`，或其下载文件夹的 `downloads`）。
- **不变式：** `(user_id, path)` 唯一。父链接是复合的 `(parent_id, user_id)`，删除时级联删除。每个账号至多一个文件夹具有某个特定的 `system_role`（部分唯一索引）；系统文件夹是靠其角色找到的，绝不靠名称。两者都位于根目录，具有固定的标准 `path`（`/Chat uploads`、`/Downloads`），无法重命名、移动或删除（`409 system_folder_locked`）；界面以读者的语言显示其名称。

### `file_thumbnail`

- **用途：** 每个文件版本一张小预览图。
- **访问：** 仅所有者。
- **列：** `file_id`（主键）、`status`（`ready`、`none` 或 `failed`）、`data`（WebP 字节，最多 32,768，仅在需要时加载）、`width` 与 `height`（1 到 512）、`sha256`、`generator_version`、`error_code`、`attempts`。检查约束要求数据、哈希与尺寸恰在状态为 `ready` 时才存在。
- **关联：** 复合 `(file_id, user_id)` 指向 `file`，`ON DELETE CASCADE`，所以丢弃暂存文件时缩略图会一并移除。

---

## 3. 检索索引

*系统如何找到正确的片段：一张文本片段数据表，每个片段都带一个向量。*

**片段（chunk）** 是从来源切出的短篇文本（一份 30 页的 PDF 大约变成 40 个片段），并连同**向量嵌入**（以一串数字捕捉其语义）一起存储，用于相似度搜索。**BM25** 是经典的关键字排序公式；它不会被存储：搜索先用向量取出最接近的片段，再只对这些候选片段在内存中计算 BM25，并融合两种排序。运作机制请见[系统架构](./architecture.md)。

```text
file ------------\
memory ----------+--> chunk (source_kind, source_id, chunk_index)
memory_summary --/        ^
agent_entry（对话历史）---+     无所有者数据行（user_id NULL）= 故事记忆
```

### `chunk`

- **用途：** 所有可搜索内容的单一多态数据表。来源细节留在来源自己的数据表，并以 `(source_kind, source_id)` 连接。
- **访问：** 仅所有者；无所有者的 `story_memory` 数据行可由每个已登录账号读取，仅 root 可写。任何管理范围都不会开启片段；在接收者共享范围下，`chunk_share_read` 让共享接收者读取（绝不写入）共享给他们的文件的当前文件片段。
- **重要列：**
  - `source_kind`：`file`、`memory`、`summary`、`history`（过去的对话消息；`source_id` 是不可变的 `agent_entry` id，内容是一个 256 字符窗口）、`agent_memory`、`story_memory` 或 `life_story`（已发布人生故事的窗口，由 worker 在所有者的会话中写入）。档案馆搜索会列出自己的类型并过滤所有者，所以代理自己的数据池不会泄漏到档案馆结果中。
  - `chunk_index`（至少 1）、`content`（绝不改写）、`context`（仅限文件片段：模型撰写的简短说明，把这个片段放进其文档语境；嵌入与索引词项由 context 加 content 构建）、`char_count`、`token_count`（索引词项数；不再是 BM25 统计值，因为 BM25 是在内存中对向量候选片段计算）。
  - `char_start` 与 `char_end`：片段覆盖的文件规范化文本的半开区间，用于逐字读取。在记录范围功能之前写入的片段两者皆为 NULL；回填作业（`chunk_range_backfill`）会补上。
  - `page_start` 与 `page_end`：从 1 起算的页码范围（PDF 页、幻灯片或 DOCX 页），或两者皆为 NULL。
  - `embedding`（pgvector `halfvec`，未指定维度，因为更换供应商可能留下多种大小的数据行；它是唯一的向量列，存放经 L2 归一化的嵌入，并由 `UnitHalfVector` 列类型在每次写入时舍入为 fp16，每维度约 2 字节）、`embedding_model`、`embedding_failures`（仅计单个片段的失败；低于重试上限而 embedding 为 NULL 的仍视为待处理）。
  - `is_current`（旧版本的片段为非当前）、`rebuild_job_id`（仅在文件索引重建暂存此数据行期间设置）。
- **不变式：** 在当前的数据行中，`(user_id, source_kind, source_id, chunk_index)` 唯一；`context` 只能出现在文件片段；`(source_kind = 'story_memory') = (user_id IS NULL)`；重建暂存的数据行必须是非当前的文件片段。向量读取只比较当前 `embedding_model` 及其维度的数据行。
- **关联：** `rebuild_job_id`（连同 `user_id`）指向 `file_index_rebuild_job`（`CASCADE`）。
- **索引：** `ix_chunk_user_current_kind_cover` 用于统计所有者当前的 chunk 数量。此前的 `chunk_ngram` 倒排数据表（BM25 词频）已由迁移 `f3a8c1e6b2d9` 删除；其降级会重建一张空表。在 `hnsw` 模式下，worker 维护一个部分表达式 HNSW 索引 `ix_chunk_embedding_hnsw_<维度>_<哈希>`，建在 `(embedding::halfvec(N)) halfvec_ip_ops` 上，条件为 `WHERE embedding_model = '<model>' AND vector_dims(embedding) = N`；名称哈希了模型、维度、`m` 与 `ef_construction`。它只由 worker 建立和删除，从不由迁移建立（`bff9e9e9f736` 的降级会删除现存的这类索引）。

---

## 4. 记忆与摘要

*人（以及图书馆员）所记得的事，按时间线排列。*

**记忆（memory）** 是关于发生过或重要之事的简短笔记，带有时间。记忆不会被悄悄覆盖：修改会创建一条新记忆来*取代*旧的，旧的被标为弃用但仍保留。

```text
memory (subject = user | agent | story | life_story)
   |  supersedes_ids[] / superseded_by_id  （线性历史）
   +--> chunk (source_kind = memory | agent_memory | story_memory | life_story)
memory_summary --source_memory_ids[]--> memory ... --> chunk (source_kind = summary)
```

### `memory`

- **用途：** 唯一的记忆数据表。`subject` 指出数据行是谁的记忆：`user`（本人的档案馆记忆）、`agent`（账号自己的代理记忆，私有，由该账号的所有图书馆员与普通助手共用），以及 `story`（图书馆员的中央故事：带有 `locale` 的全局数据行，由该故事语言的每个账号读取，仅 root 可写），以及 `life_story`（图书馆员为此账号写下的人生故事：带有 `locale` 的所有者数据行，元数据在 `companion_generated_story`）。
- **访问：** `user`、`agent` 与 `life_story` 数据行仅所有者。`story` 数据行无所有者（`user_id IS NULL`）：每个已登录账号可读（`memory_story_read`），仅 root 可写（`memory_story_root_write`）。root 在伙伴管理范围内也可以读取与更新 `life_story` 数据行（`memory_life_story_admin_read`、`memory_life_story_admin_update`）。用户与代理永远无法更改故事记忆或人生故事（`story_memory_read_only`、`life_story_read_only`）；代理只有在写下人生故事的图书馆员说话时，且仅在它已发布时，才读得到它。
- **列：** `title`（1 到 120）、`content`、`memory_time`（事情发生的时间）、`source`（`manual`、`ai` 或 `import`）、`status`（`active` 或 `deprecated`）、`supersedes_ids`（数组）、`superseded_by_id`、`deprecated_at`、`deprecated_reason`（最多 500 字符）、`subject`、`locale`（仅故事与人生故事数据行）、`deleted_at`（软删除）。
- **不变式：** 弃用的数据行需要后继者或 `deprecated_at`（`deprecated_has_provenance`）；`locale` 恰好在故事与人生故事数据行设置；故事数据行没有所有者；每个 `(locale, title)` 只能有一条有效的故事记忆。被弃用记忆只有它的搜索片段会变成非当前，数据行与文本都保留，因此整条链仍可读取。
- **关联：** `(superseded_by_id, user_id)` 指向 `memory`（`SET NULL (superseded_by_id)`）；其文本以 `memory`、`agent_memory`、`story_memory` 或 `life_story` 的 `source_kind` 索引在 `chunk` 中。部分索引 `ix_memory_life_story_user` 服务账号仍有效的人生故事。

### `memory_summary`

- **用途：** 对记忆时间线某一段时期的叙事摘要。
- **访问：** 仅所有者。
- **列：** `content`、`period_start`、`period_end`、`memory_count`、`source_memory_ids`（数组）、`themes`（数组）、`generator`（默认 `extractive`）、`model`。
- **关联：** 其文本以 `source_kind = 'summary'` 索引在 `chunk` 中。`source_memory_ids` 是单纯的数组（有 GIN 索引），不是外键。

---

## 5. 摄取与维护任务

*持久、可重新启动的后台任务，让崩溃永远不会丢失上传。*

一条任务数据行同时是队列条目、进度账本与崩溃恢复记录。RabbitMQ 可能提醒 worker 醒来，但这些数据表才是唯一的账本。大型内容绝不存放在其中：上传的字节留在对象存储，重新摄取任务则指向既有文件。

```text
file_ingest_job --file_id--> file（暂存／已发布版本）
              \--source_file_id--> file（重新摄取的来源）
file_index_rebuild_job <--rebuild_job_id-- chunk（暂存片段，非当前）
```

### `file_ingest_job`

- **用途：** 针对一个路径的一次持久摄取尝试：解析、切分、嵌入、摘要、发布。
- **访问：** 仅所有者。
- **重要列：**
  - `source_kind`：`upload`、`text`（由代理或 API 直接写入的文本）或 `reingest`（重新提取既有文件）；`reingest_mode`（`vision` 或 `pages`，仅限重新摄取任务；NULL 视为 `vision`）。
  - `path`、`file_name`、`mime_type`、`size_bytes`、`storage_key` 与 `storage_backend`（重新摄取时皆为 NULL）、`occurred_at`。
  - `status`：`queued`、`parsing`、`chunking`、`embedding`、`summarizing`、`ready` 或 `failed`；`stage`（显示在进度条旁的句子）、`progress_pct`（0 到 100）、`stage_done`/`stage_total`/`stage_unit`、`chunks_total`、`chunks_contextualized`（上下文检索未运行时为 NULL）、`chunks_embedded`、有长度限制的 `error_code`/`error_detail`。
  - `attempts`（每次被认领就加一，所以重试次数有上限）、`started_at`、`finished_at`。
  - 隔离机制：`attempt_token`（每次认领生成的新值；运行中尝试的每一次写入都必须仍带有它，因此失去租约的 worker 无法更改任务或其文件）、`base_file_id` 与 `base_known`（任务排入队列时该路径的当前文件；只有它仍然成立时，任务才会发布）、`target_file_id`（文本任务预留的文件 id，让代理在 worker 创建数据行之前就能读取新文件）。
- **不变式：** 每个 `(user_id, path)` 只能有**一个进行中的任务**（针对五种进行中状态的部分唯一索引）；每个来源文件至多一个进行中的重新摄取；重新摄取任务必须有来源文件且没有存储 key。
- **关联：** `(file_id, user_id)` 指向 `file`（`CASCADE`）；`(source_file_id, user_id)` 指向 `file`（`RESTRICT`）。只有当任务发布时，文件与其片段才成为当前版本。

### `file_index_rebuild_job`

- **用途：** 把账号的当前文件重新切分成档案馆的窗口，由 worker 执行，例如针对在窗口出现之前切分的文件。
- **访问：** 仅所有者（请求可由所有者提出、由 root 代为提出，或由 worker 的自动重新索引提出，记录在 `requested_by`：`self`、`root` 或 `system`；`system` 任务沿用旧的上下文，不调用任何模型）。
- **列：** `status`（`queued`、`running`、`paused`、`cancelling`、`cancelled`、`completed`、`failed`）、`scope`（`outdated` 或 `all`）、`cancel_requested`、`cursor_file_id`（续行位置）、计数器（`files_total`、`files_done`、`files_skipped`、`chunks_written`、`contexts_generated`、`contexts_missing`）、`estimate`（JSON）、`error_code`、`attempts`、`lease_until` 与时间戳。
- **不变式：** 每个账号只能有一个进行中的重建（`queued`、`running`、`paused` 或 `cancelling`）。运行期间，新片段以 `is_current = false` 与此任务的 id 暂存，让搜索忽略它们。
- **关联：** 通过 `(rebuild_job_id, user_id)` 成为暂存 `chunk` 数据行的父表。

### `url_download`

- **用途：** 代理的 `download_url` 工具排入的一次下载：worker 抓取一个公开网址、
  将它流式写入存储，再交给一个普通的上传摄取任务。
- **访问：** 仅限所有者（`url_download_owner`）。worker 在维护会话中认领与
  回收数据行（只有 id 与一个防护令牌），其余工作都在所有者的会话中进行。
- **列：** `url`（原本请求的网址，最多 2,048 个字符）、`final_url`（重定向之后）、
  `folder_path`、`requested_file_name`、`file_name`、`target_path`、`status`
  （`queued`、`downloading`、`ingesting`、`ready`、`failed`、`canceled`）、
  `bytes_done`、`bytes_total`（大小未知时为 NULL）、`bytes_per_second`、
  `mime_type`、`storage_key`／`storage_backend`（一起设置，只在有部分对象时存在；
  摄取任务接手字节后清除）、`ingest_job_id` 与 `file_id`（摄取任务与保留文件的
  单纯 id，没有外键，所以之后的删除不会被挡住）、`error_code`／`error_detail`、
  `cancel_requested`、`attempts`、`attempt_token` 与 `lease_expires_at`
  （进行中尝试的防护）、`wake_agent` 与 `origin_run_id`（工具调用排入它的代理运行，单纯的 id、没有外键；只在唤醒开启时设置），以及时间戳。
- **不变式：** 进行中尝试的每次写入都带着它的 `attempt_token`；租约到期会重新排入
  队列，总共最多认领三次，之后即失败。失败或已取消的下载不保留任何存储对象。
- **关联：** `user_id` 指向 `app_user`，`(conversation_id, user_id)` 指向
  `agent_conversation`，两者都是 `ON DELETE CASCADE`。删除账号时会把 `storage_key`
  与其他存储对象一起列出，并在某个下载仍持有有效租约时等待。

---

## 6. 纸篓、共享与清理

*安全的删除、只读共享，以及管理员的存储空间整理。*

从档案馆删除是**软删除**：文件保留字节、片段与历史，并进入纸篓（`trash_entry`），因此可以还原。管理员之后可以清空纸篓或修剪旧版本，但只能通过严格受限、并会留下通知的流程。

```text
file.trash_entry_id --> trash_entry
file_share（所有者 -> 接收者）--> file | folder
storage_cleanup_run（仅 root）--run_id--> storage_cleanup_notice, storage_cleanup_tombstone
```

### `trash_entry`

- **用途：** 纸篓中的一个条目：被删除的文件，或被删除的文件夹连同其中所有内容。同一路径删除两次会产生两个条目。
- **访问：** 仅所有者。
- **列：** `kind`（`file` 或 `folder`）、`name`、`original_path`、`parent_path`、`folder_paths`（仅文件夹条目：根目录之下的每个子文件夹，包括空的，让还原时能重建）、`file_count`、`folder_count`、`size_bytes`（条目当前仍包含的量；从文件夹条目还原单个文件会使这些值减少）、`deleted_by`（`user` 或 `agent`）、`conversation_id`（由其代理移动的对话，仅限代理删除）、`deleted_at`、`modified_at`（必填：删除前文件库显示的“修改日期”，即文件的 `updated_at`，文件夹则为其文件中最新的 `updated_at`；此列出现之前就存在的数据行带有回填的近似值，绝不晚于 `deleted_at`）。
- **索引：** `(user_id, deleted_at, id)` 与 `(user_id, lower(name), id)` 配合键集游标，支持纸篓表格的默认排序与名称排序。
- **关联：** 条目内的文件通过 `file.trash_entry_id` 指回；`(conversation_id, user_id)` 指向 `agent_conversation`（`SET NULL`，由迁移添加，让知识模型不必依赖代理切片）。

### `file_share`

- **用途：** 所有者把单个文件或单个文件夹子树，以只读方式授权给另一个账号。
- **访问：** 所有者管理（`file_share_owner`）；接收者可读取发给自己的数据行（`file_share_recipient_read`）。接收者读取被共享的文件与文件夹本身，仅能通过上述接收者范围。
- **列：** `user_id`（所有者）、`recipient_user_id`、`item_kind`（`file` 或 `folder`）、`file_id` 或 `folder_id`（恰好是与类型相符的那一个）、`folder_path`（镜像被共享文件夹的路径，由 `trg_folder_share_path` 触发器保持最新，让文件夹策略不必读取 `folder` 本身）、`permission`（唯一值为 `read`）。文件共享会通过 `trg_file_share_version` 触发器跟随该文件到最新版本。
- **不变式：** 账号不能共享给自己；每个所有者、条目与接收者的组合唯一。
- **关联：** `(file_id, user_id)` 指向 `file`，`(folder_id, user_id)` 指向 `folder`（`CASCADE`）；`recipient_user_id` 指向 `app_user`。

### `storage_cleanup_run`

- **用途：** 由 root 请求的清理任务及其审计记录：清空纸篓，或修剪旧的非当前文件版本，对象为单个账号或全部账号。
- **访问：** 仅 root。worker 在 root 的系统会话中认领它。
- **列：** `requested_by_user_id`、`requested_by_username`、`action`（`empty_basket` 或 `prune_versions`）、`target_user_id`（NULL 表示所有账号）、`older_than_days`（0 到 36,500）、`keep_versions`（0 到 1,000，仅限修剪）、`as_of`、`cutoff_at`、`status`（`queued`、`running`、`completed`、`failed`）、`preview` 与 `results`（只含各账号计数的 JSON 列表）、`targets`（运行开始时所计的条目或文件 id，以账号为键；worker 只会移除这些，因此一次运行绝不会移除超过它所预览的内容）、进度计数器、`error_code`、`attempts`、`lease_until`。
- **不变式：** 同一时间只能有一个排队中或运行中的清理。worker 消失三次的运行会被标为失败，不再重新排队。它绝不存储文件名、路径或内容。
- **关联：** `requested_by_user_id` 与 `target_user_id` 指向 `app_user`（`SET NULL`）；被通知与墓碑数据表引用。

### `storage_cleanup_notice`

- **用途：** 告诉账号管理员的清理从它的档案馆移除了什么（“管理员于某日清除了 N 个条目”）。
- **访问：** 仅所有者。
- **列：** `run_id`、`action`、`items`、`files`、`bytes`、`dismissed_at`。
- **不变式：** 每次运行与每个账号一条通知，与每个清除批次在同一个事务中累计；`(run_id, user_id)` 唯一。
- **关联：** `run_id` 指向 `storage_cleanup_run`（`SET NULL`）。

### `storage_cleanup_tombstone`

- **用途：** 每个被修剪移除的文件版本一行，让旧链接返回“此版本已被清理”（`file_version_cleaned_up`），而不是单纯的找不到。
- **访问：** 仅所有者。
- **列：** `(user_id, file_id)` 主键、`run_id`、`created_at`。与移除动作在同一个事务中写入。
- **关联：** `run_id` 指向 `storage_cleanup_run`（`SET NULL`）。修剪绝不会动到当前版本、纸篓条目或故事记忆。

---

## 7. 代理对话

*常驻代理的逐字记录、运行，以及它等待的批准。*

对话是**仅追加的日志**：条目从不被编辑。更正是一条指回被更正条目的新条目。这让历史可审计，也让模型的上下文保持稳定（关于 KV cache，请见[系统架构](./architecture.md)）。*运行（run）* 是一次用户消息的提交，以及回答它的模型工作。它与请求分开存储，所以关闭浏览器标签页或进程重启后运行仍然存在。

```text
agent_conversation 1 --- * agent_entry（不可变日志）
        |  1 --- * agent_run  --user_entry_id--> agent_entry
        |  1 --- * agent_approval（待决定项，用来让等待中的运行继续）
        |  1 --- * agent_web_source（被引用的网页）
        *<-- saved_question.conversation_id
        *<-- agent_schedule.conversation_id（一个定时任务的对话）
agent_schedule 1 --- * agent_run.schedule_id（该定时任务启动的运行）
```

### `agent_conversation`

- **用途：** 一场对话的范围，加上可编辑的元数据。提示词与工具存在条目中，不在此处。
- **访问：** 仅所有者。
- **列：** `title`、`provider` 与 `model`（回答者）、`provider_session_id`（UUID，每个账号唯一）、`status`（`active` 或 `archived`）、`parent_conversation_id` 与 `fork_at_entry_id`（对话从另一场分叉时设置）、`last_entry_at`、`archived_at`、`deleted_at`（软删除）、`seen_at`（用户上次打开的时间）与 `background_activity_at`（无头运行结算或追加了唤醒通知；API 的 `unread` 在它比 `seen_at` 新时为 true），以及 `chat_provider_config_id`（所选的 AI 端点，可为 NULL；NULL 表示跟随槽位；定时任务的对话从 `agent_schedule` 读取它的选择；随端点删除而 `ON DELETE SET NULL` 清除）。
- **关联：** 父链接与分叉条目链接都是使用 `SET NULL (列)` 的复合 `(id, user_id)` 引用。

### `agent_entry`

- **用途：** 一条不可变的逐字记录事件。
- **访问：** 仅所有者。
- **列：** `conversation_id`、`kind`（`pi.user`、`pi.assistant`、`pi.tool-result`、`pi.page-context`、`pi.system`、`pi.reset`、`pi.compaction`、`pi.full-summary`、`pi.compaction-request`、`ui.notice` 之一）、`model`（JSON：供应商所见的原样内容；消息类型必填）、`data`（给界面与诊断用的 JSON，绝不发给供应商）、`head_entry_id` 与 `edits`（更正如何指向被更正之处）、`by_run_id`，以及 `commit_seq`（来自 `agent_commit_seq` 序列；同一事务写入的条目共用一个值）。页面快照是同一份日志中的 `pi.page-context` 条目，不是独立数据表。
- **不变式：** `pi.tool-result` 必须带有 `tool_call_id`，但 `run_code` 程序的步骤例外：它的 `model` 是空的（提供者永远不会收到它），而它的 `data` 指出所属的 `run_code` 调用（`parent_call_id`）与它自己的 id（`call_id`，`<parent>#<n>`）。
- **关联：** 复合 `(conversation_id, user_id)` 指向 `agent_conversation`（`CASCADE`）；`by_run_id` 指向 `agent_run`（`SET NULL`）。`source_kind = 'history'` 的 `chunk` 数据行为其文本建立索引。

### `agent_run`

- **用途：** 一次提交的持久运行状态。
- **访问：** 仅所有者。
- **列：** `conversation_id`、`request_id`（每场对话的幂等键）、`user_entry_id`、`purpose`（`message` 或 `compaction`）、`status`（`running`、`waiting`、`completed`、`failed` 或 `cancelled`）、`abort_requested`、`last_entry_id`、`error_code`、`error_detail`、token 用量计数器（`prompt_tokens`、`completion_tokens`、`total_tokens`、`cached_tokens`、`api_calls`）、`origin`（`user`、`wakeup` 或 `schedule`）、`schedule_id`（启动 `schedule` 运行的定时任务；定时任务删除后为 NULL）、`headless`（由 worker 执行、没有浏览器连着；批准后继续会让它变回 `false`）、`attempt_token` 与 `lease_expires_at`（无头执行器的防护与租约），以及时间戳。
- **不变式：** 一场对话至多一个 `running` 的运行（`uq_agent_run_running`），且请求 id 在其中唯一。
- **不变式（续）：** 只有 `origin` 为 `schedule` 的运行才会设置 `schedule_id`（`ck_agent_run_schedule_origin`）。
- **关联：** 复合键指向 `agent_conversation`（`CASCADE`）与 `agent_entry`；`(schedule_id, user_id)` 指向 `agent_schedule`（`SET NULL (schedule_id)`）。

### `agent_approval`

- **用途：** 需要确认的工具调用所对应的持久人工决定（例如账号要求“先问我”时的写入）。运行会等待；批准或拒绝后才继续。
- **访问：** 仅所有者。
- **列：** `conversation_id`、`run_id`、`tool_call_id`、`tool_name`、`status`（`pending`、`approved`、`rejected` 或 `expired`）、`arguments`（已验证的 JSON）、`preview`（可安全显示）、`resume_state`（继续同一个运行所需的循环快照）、`resolved_by_entry_id`、`requested_at`、`resolved_at`，以及 `sandbox_snapshot`（bytea，可为空）。当调用在 `run_code` 程序内等待时，`tool_call_id` 是 `run_code` 调用，`tool_name`、`arguments` 与 `preview` 描述嵌套调用，`resume_state.run_code` 保存程序的状态（代码、目前为止的输出、等待中的调用、尚待询问的调用），`sandbox_snapshot` 则是 Monty 解释器转储（最多 16 MiB）。转储会在批准被处理或过期时清除（迁移 `d4b8e1f6a2c3`）。当批准因定时任务而过期时，`expired_reason` 说明原因：`newer_run`（定时任务再次触发）或 `schedule_deleted`；其他情况为 NULL。
- **不变式：** 每个 `(run_id, tool_call_id)` 至多一条待决批准。逐字记录保持仅追加：助手的工具调用已存储，真正的工具结果只在批准被处理时才追加。暂停中程序的批准按其在步骤中的位置排序（`resume_state.parallel_index`），因此再次暂停的程序会保有它的顺位。转储未经认证，因此只存在于这个仅所有者的行中，且只加载到新的沙箱；该沙箱除了三个宿主函数之外，没有任何宿主访问。

### `chat_upload_backfill`

- **用途：** 迁移 `e3c9a7d1f5b8` 的账本，该迁移让临时聊天图片（`agent_chat_attachment`）退役。每一行是一张当时仍有存储的图片；worker 的回填会把它作为普通文件移入所有者的聊天上传文件夹，并保留该行作为附件 id 到文件 id 的对应表。
- **访问：** 仅所有者。
- **列：** `id`（旧的附件 id）、`conversation_id`、`entry_id`、旧的 `storage_key` 与 `storage_backend`、`file_name`、`mime_type`、`size_bytes`、`width`、`height`、`content_hash`、`created_at`、`status`（`pending`、`moved`、`done`、`missing`、`failed`）、`file_id`（新文件）、`attempts`、`error_code`、`updated_at`。
- **关联：** 复合键指向 `agent_conversation` 与 `agent_entry`（`SET NULL` 只作用于 id 列）。

用户条目在 `data.attachments` 中列出随它发送的文件：每个文件一项 `{file_id, file_name, mime_type, size_bytes, image_ref?}`，其中 `image_ref` 描述模型看到的图像副本。无法移动的已退役图片，其项目保留旧的 `{id, ...}` 形式。

### `agent_wakeup`

- **用途：** 应该唤醒代理的后台工作账本。每个完成的工作一条数据行，由触发器 `trg_url_download_wakeup` 在下载终止状态转换（`ready` 只会在它的摄取任务完成之后，或 `failed`、`canceled`）的同一个事务中写入；由 worker 中的调度器投递（[代理](./agent.md#唤醒与无头运行)）。
- **访问：** 仅所有者（`agent_wakeup_owner`，强制 RLS）。调度器在维护会话中认领数据行（只有 id 与一个防护令牌），其余工作都在所有者的会话中进行。
- **列：** `conversation_id`、`origin_run_id`（工具调用启动该工作的运行；共用它的数据行会一起投递）、`source_kind`（`url_download`）、`source_id`、`wakeup_key`（`url_download:<id>`）、`status`（`pending`、`waiting_barrier`、`delivered`、`merged`、`canceled` 或 `failed`）、`payload`（JSON：告诉代理的终止状态、文件 id、路径、大小与错误）、`reason`（数据行为何没有启动运行就结束）、`created_at`、`deliver_after`（调度器何时再看一次）、`delivered_at`、`delivered_run_id`、`attempt_token` 与 `lease_expires_at`。
- **不变式：** `UNIQUE (user_id, wakeup_key)` 让重复的终止转换不会插入任何东西（幂等）。触发器也会把该运行处于 `waiting_barrier` 的数据行的 `deliver_after` 移到现在，让屏障在下一个下载结束时重新查看。
- **关联：** `user_id` 指向 `app_user`（`ON DELETE CASCADE`，所以账号硬删除会一并移除），并以所有者安全的复合键指向 `agent_conversation`（`CASCADE`）与 `agent_run`（`origin_run_id` 为 `CASCADE`；`delivered_run_id` 为 `SET NULL`）。

### `agent_schedule`

- **用途：** 一个账号的每日定时任务：代理在设定的时间、于定时任务自己的对话中执行的常驻指令（[代理](./agent.md#每日定时任务)）。每个账号最多 50 个。
- **访问：** 仅所有者（`agent_schedule_owner`，强制 RLS）。worker 的定时任务调度器在维护会话中认领到期的数据行（只有 id 与一个防护令牌），并在所有者的会话中触发它们。
- **列：** `name`（1 到 120 个字符，也是对话的标题）、`instruction`（数据库中为 1 到 100,000 个字符；新的或修改过的指令必须符合 `agent_config.schedule_instruction_max_chars`）、`recurrence`（`daily`、`weekdays`、`weekly`、`interval` 或 `once`）、`time_of_day`（本地时间，日历型预设与 `once` 使用）、`run_date`（仅 `once`：本地日期；触发后定时任务自动关闭）、`weekdays`（仅 `weekly`：位掩码，第 0 位为星期一）、`interval_minutes`（仅 `interval`，5 到 1,440）、`time_zone`（IANA 名称）、`locale`（新对话使用的界面语言）、`enabled`、`auto_approve`（文本数组：此定时任务的运行不经卡片即可执行的 Google 操作，以工具名称表示；默认为空）、`chat_provider_config_id`（所选的 AI 端点，可为 NULL，会对应到定时任务的对话，因为对话在第一次触发前可能还不存在）、`conversation_id`、`next_run_at`（下一次定期时间；暂停时为 NULL）、`anchor_at`（间隔的起算点）、`run_now_requested_at`（待处理的“立即运行”）、`retry_after`（被推迟的触发在此时再查看）、`history`（JSON：最近 10 次触发，`{at, scheduled_for, manual, merged_count, entry_id, conversation_id, run_id, error_code}`）、`attempt_token`、`lease_expires_at`、`created_at`、`updated_at`。
- **不变式：** CHECK 约束固定周期的取值、每个预设使用哪些字段、文本长度、`enabled = (next_run_at IS NOT NULL)`，以及 `auto_approve` 只能列出 `gmail_send`、`gmail_trash`、`calendar_create_event`、`calendar_update_event` 或 `calendar_delete_event`（migration `c3f7a2e9d5b1` 取代了单一的 `allow_mail_calendar_writes` 开关：true 变成全部五个）。部分索引 `ix_agent_schedule_due`（`next_run_at WHERE enabled`）与 `ix_agent_schedule_run_now` 供认领使用。
- **关联：** `user_id` 指向 `app_user`（`ON DELETE CASCADE`，所以账号硬删除会一并移除）；`(conversation_id, user_id)` 指向 `agent_conversation`（`SET NULL (conversation_id)`）。删除定时任务会保留它的对话与运行。

触发追加的通知是一条 `pi.user` 条目，它的 `data.schedule`（`schedule_id`、`name`、`scheduled_for`、`time_zone`、`manual`、`merged_count`、`expired_run_id`、`expired_approval_ids`）标明这不是本人写的内容。定时任务的 `auto_approve` 让 Google 工具不经卡片执行时，其结果带有 `data.auto_approved = "schedule"`。只有本人能设置 `auto_approve`：在定时任务页面上，或在批准代理的 `manage_schedule` 请求卡片时于卡片上勾选操作。

### `agent_web_source`

- **用途：** 为代理看过的每个公开网页分配简短而稳定的编号，让 `[web:w3]` 这样的引用在整场对话中都指向同一个网页。
- **访问：** 仅所有者。
- **列：** `conversation_id`、`ref_no`（`wN` 中的 N，按首次出现顺序分配，相同 URL 重复使用）、`url`（1 到 2048 字符）、`title`。
- **不变式：** `(user_id, conversation_id, url)` 唯一，且 `(user_id, conversation_id, ref_no)` 唯一。

### `saved_question`

- **用途：** 账号的问答库：一个问题、它最新的答案，以及生成答案的对话。
- **访问：** 仅所有者。
- **列：** `question`（1 到 32,000 字符，由用户撰写）、`answer`、`citations`（JSON 数组，内容如 `file:12#1` 的标记）、`conversation_id`、`run_status`（最近一次提问的结果）、`error_code`、`error_detail`、`last_asked_at`。失败的尝试会保持可见，而不会重置问题。
- **关联：** 复合 `(conversation_id, user_id)` 指向 `agent_conversation`（`SET NULL (conversation_id)`）。

---

## 8. 代理工具与集成

*账号为其代理连接的远程工具服务器（MCP）。*

**MCP**（Model Context Protocol，模型上下文协议）是让助手调用外部服务器上工具的标准方式。每个账号可以连接自己选择的远程 Streamable HTTP MCP 服务器。系统绝不安装或运行 MCP 软件包，也绝不启动本地命令。

```text
mcp_server 1 --- * mcp_server_tool        mcp_lan_host（全局允许列表）
  （每个账号各自拥有，复合 (server_id, user_id) 键）
```

### `mcp_server`

- **用途：** 账号连接的一个远程 MCP 服务器，连同其凭据。
- **访问：** 仅所有者。凭据加密存储，绝不共用，也绝不用于档案馆自己的模型调用。
- **列：** `slug`（`^[a-z0-9_-]{1,32}$`，每个账号唯一）、`display_name`、`url`、`transport`（仅 `streamable_http`）、`auth_kind`（`none`、`bearer`、`api_key_header`、`custom`）、`headers_encrypted`（整份请求头映射，以供应商密钥加密器加密）、`header_names` 与 `key_hint`（唯一会被返回的部分）、`enabled`、`ask_before_changes`、`protocol_era`（`modern` 或 `legacy`）与 `protocol_version`、`server_info`、`instructions`（服务器对自己的说明；显示给所有者，绝不发给模型）、最近一次测试结果（`last_tested_at`、`last_test_status`、`last_error_code`）、`tools_refreshed_at`、`ttl_seconds`。
- **关联：** 是 `mcp_server_tool` 的父表。

### `mcp_server_tool`

- **用途：** 服务器列出的一个工具，连同账号的批准与权限。
- **访问：** 仅所有者。
- **列：** `server_id`、`name`、`title`、`description`、`input_schema`、`output_schema`、`annotations`、`position`、`definition_hash`（最近看到的规范化定义的 SHA-256）、`approved_hash`（账号所批准的那个）、`permission`（`allow`、`ask` 或 `off`）、`state`（`active` 或 `pending`）。
- **不变式：** `(server_id, name)` 唯一。新出现或哈希改变的工具为 `pending`：模型看不到它，`mcp_call` 也会拒绝它，直到账号再次批准，所以服务器无法悄悄改变工具的行为。
- **关联：** 复合 `(server_id, user_id)` 指向 `mcp_server`。
- **工具搜索列：** `embedding`（halfvec 单位向量，可为空）、`embedding_model`（可为空）与 `embedding_hash`（可为空；计算该向量时所用的 `definition_hash`）。仅供智能体的工具搜索使用，并延后填充：当向量缺失，或其模型、维度、哈希与当前的嵌入模型及 `definition_hash` 不符时，视为过期并重新嵌入。若定义在期间改变，该次写入会被跳过。

### `mcp_lan_host`

- **用途：** 家庭网络允许列表：即使解析为私有地址或使用纯 `http`，MCP 服务器仍可使用的主机。
- **访问：** 全局；所有人可读，root 可写。回环（loopback）、链路本地（link-local）与元数据地址无论如何都保持封锁。
- **列：** `pattern`（主机名、IP 地址或 CIDR 网络，唯一，最多 253 字符）、`note`（最多 200）。

### Google 连接器数据表

四张数据表支撑 [Google 连接器](./google.md)：root 的 OAuth 客户端、各账号已关联的 Google 账号、登录身份，以及待处理的授权请求。

```text
connector_oauth_client（全局，一条）
app_user 1 --- 0..1 connector_connection   （仅限所有者，刷新令牌已加密）
app_user 1 --- 0..1 auth_identity          （不受 RLS 管辖，Google 登录查询用）
app_user 1 --- * connector_oauth_state     （不受 RLS 管辖，十分钟的待处理请求）
```

### `connector_oauth_client`

- **用途：** 部署的 Google OAuth 客户端，由 root 在向导中设置。
- **访问：** 全局；所有人可读（登录页需要知道是否提供 Google），仅 root 可写（`connector_oauth_client_read`、`connector_oauth_client_root_write`）。
- **列：** `provider`（`google`，唯一）、`client_id`、`client_secret_encrypted`（提供商密钥加密方式；绝不返回）、`redirect_uri`（最多 2048 字符）、`enabled`、`verified_at`（凭据测试上次通过的时间）。

### `connector_connection`

- **用途：** 一个账号已关联的 Google 账号。
- **访问：** 仅限所有者，强制 RLS（`connector_connection_owner`）。
- **列：** `provider`（`google`）、`external_account_id`（Google subject）、`account_label`（地址）、`scopes`（文本数组）、`refresh_token_encrypted`（绝不返回或记录）、`status`（`active`、`revoked` 或 `error`）、`last_error_code`、`connected_at`。
- **不变式：** `(user_id, provider)` 唯一。`user_id` 以 `ON DELETE CASCADE` 引用 `app_user`，所以删除账号就会删除令牌。

### `auth_identity`

- **用途：** 把 Google subject 绑定到一个账号，让登录能在还没有用户上下文时找到账号。
- **访问：** 不受 RLS 管辖，与 `app_user` 和 `user_session` 相同；只有连接器与 auth 的代码路径会接触。
- **列：** `user_id`（`ON DELETE CASCADE`）、`provider`、`subject`。
- **不变式：** `(provider, subject)` 唯一，且 `(user_id, provider)` 唯一：一个 Google 账号最多属于一个档案馆账号，一个账号最多一个。

### `connector_oauth_state`

- **用途：** 关联或登录时待处理的授权请求。
- **访问：** 不受 RLS 管辖，与 `user_session` 相同，因为登录在任何用户上下文存在之前就已开始。
- **列：** `state_hash`（state 的 SHA-256，唯一；state 本身绝不存储）、`provider`、`purpose`（`link` 或 `login`）、`user_id`（`link` 必填，`ON DELETE CASCADE`）、`code_verifier_encrypted`（PKCE verifier）、`nonce`、`expires_at`（创建后十分钟）、`consumed_at`。
- **不变式：** 每条只能使用一次。已消耗或已过期超过一小时的数据行会被顺手清除。

---

## 9. 伙伴与图书馆员

*会动的图书馆员、他们的个性，以及他们讲的故事。*

**伙伴（companion）** 是显示在聊天旁的角色。预设伙伴（图书馆员）随产品提供；账号也可以创建自定义伙伴。每个伙伴都有人设，并能回想共享世界故事的片段。root 可以全局配置这项功能，也可以针对单个账号配置。这是最大的一组（19 张数据表），因此分成四个部分。

```text
全局内容（root 可写）：
  companion_preset 1-* companion_preset_text            companion_config
  companion_world_doc 1-* companion_world_doc_revision  companion_canon_entity
  companion_prompt_template   companion_seed_state

每个账号私有：
  companion 1-* companion_frame     companion_preference（一行）
  companion_story   companion_bond
  companion_story_job 1-* companion_generated_story 1-1 memory (subject = life_story)
  life_story_ref_map   life_story_ref_rewrite   (migration ledgers)

root 为每个账号代管（账号仅能读取）：
  companion_account_policy   companion_user_config
  companion_admin_story_override    + companion_admin_access_log（审计）
```

### 9a. 账号自己的伙伴

#### `companion`

- **用途：** 账号创建的自定义伙伴。
- **访问：** 仅所有者；root 也可在伙伴管理范围内读取（`companion_companion_admin_read`）以查看自定义名称。
- **列：** `name`（1 到 40）、`gender`（`female`、`male`、`other` 或 NULL）。
- **关联：** 是 `companion_frame` 与自定义 `companion_story` 数据行的父表。

#### `companion_frame`

- **用途：** 伙伴某个动作动画的一张编码帧。字节在对象存储中；数据行保存元数据。
- **访问：** 仅所有者。
- **列：** `companion_id`、`action`（`idle`、`greet`、`listening`、`thinking`、`searching`、`reading`、`writing`、`calculating`、`browsing`、`presenting`、`speaking`、`waiting`、`success`、`confused`、`sleeping`、`held` 之一）、`position`（动作内的帧顺序）、`storage_backend`、`storage_key`（唯一）、`mime_type`（`image/avif` 或 `image/webp`）、`width`（1 到 384）、`height`（1 到 576）、`size_bytes`、`sha256`（同时是 ETag 与缓存版本；帧上传后永不改变）。
- **关联：** 复合 `(companion_id, user_id)` 指向 `companion`。

#### `companion_preference`

- **用途：** 一个账号的伙伴选择与外观。
- **访问：** 仅所有者，另加 root 在伙伴管理范围内的只读。
- **列：** `user_id`（主键）、`selected`（伙伴引用；NULL 表示没有）、`enabled`、`motion`（`full`、`reduced`、`off`）、`size`（`compact`、`medium`、`full`）、`opacity_mode`（`opaque`、`translucent`、`auto`）、`scale`（0 到 1，NULL 表示使用 `size`）、`position_x` 与 `position_y`（同为 NULL，或同在 0 到 1 之间）。

### 9b. 账号的故事状态

#### `companion_story`

- **用途：** 账号针对某个伙伴与某个语言的写时复制（copy-on-write）人设覆盖。
- **访问：** 仅所有者，另加 root 在伙伴管理范围内。
- **列：** `preset_id` **或** `companion_id`（恰好设置其一：预设伙伴的故事或自定义伙伴的故事）、`locale`（`en`、`zh-TW`、`zh-CN`）、`persona`（1 到 4000 字符，或 NULL）。
- **关联：** `(companion_id, user_id)` 指向 `companion`（自定义伙伴的故事随它级联删除）。每个账号、伙伴或预设伙伴、与语言的组合唯一。

#### `companion_bond`

- **用途：** 账号认识某个伙伴多久：完成的运行数、不同的对话数，以及初次相遇的时间。它决定故事时刻或人生故事出现的频率。
- **访问：** 仅所有者，另加 root 在伙伴管理范围内。
- **列：** `(user_id, companion_ref)` 主键（引用是字符串，所以与语言无关；删除自定义伙伴时由服务清除）、`completed_runs`、`first_met_at`、`last_story_run`、`conversations`、`last_conversation_id`、`last_life_story_conversations`、`admin_adjusted_at`。

#### `companion_story_job`

- **用途：** 撰写*人生故事*（依据账号记忆生成的简短、符合角色的回忆）的一个持久任务。
- **访问：** 仅所有者，另加 root 在伙伴管理范围内。
- **列：** `companion_ref`、`locale`、`trigger` 与 `trigger_key`（触发原因，以及每个账号唯一的键，所以同一个触发不会排入两次；`sync` 会在 root 更改人生故事后重新切分该账号的人生故事窗口，或移除已删除故事的记忆，且永远不计为故事任务）、`replaces_story_id`、`status`（从 `queued` 开始，接着 `running`，然后是终止状态）、`skip_reason`、`attempts`、`not_before`、`lease_until`、`error_code`、`finished_at`。

#### `companion_generated_story`

- **用途：** 一个任务为某个账号与伙伴写出的人生故事的元数据。它的文本是 `memory` 数据行 `memory_id`（`subject = 'life_story'`），因此在她说话时，能像她的任何记忆一样被读取、搜索与打开。草稿也是记忆；只有已发布的故事对代理可见。
- **访问：** 仅所有者，另加 root 在伙伴管理范围内；root 的每次全文读取都会被记录。
- **列：** `companion_ref`、`locale`、`fragment_key`（内部使用）、`title`（最多 120）、`memory_id`、`weight`（`everyday`、`past` 或 `heart`）、`themes`、`status`（默认 `published`）、`source_refs`（含记忆与文件 id 及计数的 JSON，绝不含内容）、`job_id`、`model`、`provider_config_id`、token 计数、`template_version`、`admin_edited_at`。
- **关联：** 复合 `(job_id, user_id)` 指向 `companion_story_job`；复合 `(memory_id, user_id)` 指向 `memory`（`fk_companion_generated_story_memory_user`），`memory_id` 唯一。

#### `life_story_ref_map` 与 `life_story_ref_rewrite`

- **用途：** 把人生故事移入 `memory` 的迁移 `a7d3e9c1f5b2` 的账本。`life_story_ref_map` 把每个已退役的 `g-<id>` 引用对应到它的记忆 id；`life_story_ref_rewrite` 保存迁移改写过的每个对话记录值的改写前内容，让降级能逐字节还原。代理若仍传入已退役的引用，会得到 `legacy_ref_unmapped`。
- **访问：** 仅所有者。
- **列：** 映射表：`user_id`、`story_id`、`old_ref`、`memory_id`、`created_at`（主键 `(user_id, old_ref)`）；改写表：`user_id`、`table_name`、`row_id`、`column_name`、`before_value`、`created_at`（主键 `(table_name, row_id, column_name)`）。

### 9c. root 代管的单个账号设置

账号可以读取这些数据行（`<table>_owner_read`），让它的伙伴页面能解析 root 设置了什么，但只有 root 在伙伴管理范围内（`<table>_companion_admin`）才能写入。因此数据库保证账号无法更改 root 为它设置的内容。

#### `companion_account_policy`

- **用途：** root 对某个账号的伙伴策略。
- **列：** `user_id`（主键）、`default_ref`、`allowed_refs`（JSON 列表；NULL 表示所有已启用的预设伙伴，加上账号自己的伙伴）、`allow_custom`、`pinned_ref`、`pin_enabled`。

#### `companion_user_config`

- **用途：** 对全局故事调节参数的单个账号覆盖。列为 NULL 时继承 `companion_config` 中的值。
- **列：** `user_id`（主键）、`max_recalled_fragments`、`topical_min_similarity`、`untold_bonus`、`told_penalty`、`told_penalty_cap`、`story_moment_every_runs`、`self_query_window`、`max_contributions_per_run`，以及人生故事覆盖 `life_story_enabled`、`life_story_every_conversations`、`life_story_weight`、`life_story_max_per_30d`、`life_story_require_review`。

#### `companion_admin_story_override`

- **用途：** root 为某个账号、伙伴与语言设置的人设。它位于账号自己的编辑之下。
- **列：** `(user_id, companion_ref, locale)` 主键、`persona`。

#### `companion_admin_access_log`

- **用途：** 仅追加的审计记录，记下 root 读取或更改某人的伙伴故事，并显示在该人的伙伴页面。
- **访问：** root 在伙伴管理范围内读取与插入（`companion_admin_access_log_root_read`、`..._root_insert`）；没有更新或删除策略。
- **列：** `actor_user_id`、`target_user_id`、`story_id`、`companion_ref`、`action`、`at`。

### 9d. 全局伙伴世界内容

这些数据表保存图书馆员世界的现行版本。随产品附带、位于 `backend/app/module/companion/lore/` 的文件是种子数据；root 可以编辑现行数据行，适用“所有人可读、root 可写”的策略。种子数据行会记录 `seed_hash`（随产品附带的文本）、`upstream_seed_hash`（在 root 已编辑该数据行时，等待审阅的较新随附文本）、`admin_modified` 与 `updated_by_user_id`。

#### `companion_preset`

- **用途：** 预设图书馆员：`id`（字符串键）、`position`、`enabled` 与 `is_global_default`。

#### `companion_preset_text`

- **用途：** 预设伙伴在各语言的 `name` 与 `persona`，以 `(preset_id, locale)` 为键。

#### `companion_canon_entity`

- **用途：** 正典实体在各语言的 `name` 与 `summary`，以 `(entity_id, locale)` 为键。

#### `companion_world_doc` 与 `companion_world_doc_revision`

- **用途：** 某语言的世界文档（圣经、词汇表、世界、术语或角色）（`doc_key`、`locale`、`kind`、`title`、`body_md`、`version`），以及其正文的先前版本（`doc_key`、`locale`、`version`、`body_md`、`created_by_user_id`），让编辑可被审查。
- **关联：** 每个修订以 `(doc_key, locale)` 引用其文档。

#### `companion_config`

- **用途：** 所有伙伴故事调节参数的单例（`id = 1`），以及单个账号数据表所覆盖的默认值：召回（`max_recalled_fragments`、`topical_min_similarity`）、已讲／未讲加权、故事时刻出现频率（`story_moment_every_runs`）、词表（`self_query_phrases`、`self_canon_terms`、`banned_address_terms`）、全部人生故事限制（`life_story_enabled`、`life_story_every_conversations`、`life_story_weight`、`life_story_max_per_30d`、记忆与正典字符限制、输出 token、最大字符数、是否需审阅、轮询秒数、尝试次数）、`said_memory_since` 与 `version`。

#### `companion_prompt_template`

- **用途：** 某语言的引导字符串或提示词模板（`template_key`、`locale`、`body`、`required_placeholders`、`version`）。

#### `companion_seed_state`

- **用途：** 已应用哪个种子包以及现行内容版本（`bundle`、`seed_version`、`content_hash`、`content_version`、`applied_at`），让启动时知道随附内容是否改变。

---

## 10. 供应商与全局设置

*部署可以调用哪些 AI 服务，以及共用的运行时限制。*

这里所有数据表都是全局的：任何请求都可读，只有 root 可写。四张数据表共用同一种列布局，每种能力一张：聊天、嵌入、网络搜索与网页抓取。刻意没有第五张共用数据表。

```text
chat_provider_config <--6 个槽位-- app_user        （账号只指名端点）
chat_provider_config <-- account_chat_endpoint_grant, agent_conversation, agent_schedule
embedding_provider_config, web_search_provider_config, web_fetch_provider_config
          各自是有序的链；priority 0 为主要，1.. 为备份
agent_config, ingest_config, file_index_config, vector_search_config,
system_prompt_section：设置
provider_error_notice：运维中断记录
```

### `account_chat_endpoint_grant`

- **用途：** root 让某个账号可为单个对话选择的额外聊天端点。已分配给账号任一槽位的端点不需要数据行就可选。
- **访问：** 所有者可读自己的数据行（`account_chat_endpoint_grant_owner_read`）；只有 root 可写（`account_chat_endpoint_grant_root_write`），root 自己的事务可读每一行。
- **列：** `user_id`、`chat_provider_config_id`、`created_at`；主键为 `(user_id, chat_provider_config_id)`。
- **关联：** `user_id` 指向 `app_user`，`chat_provider_config_id` 指向 `chat_provider_config`，两者皆为 `ON DELETE CASCADE`（迁移 `b6d2e8f4a1c9`）。

### 四张供应商数据表

`chat_provider_config`、`embedding_provider_config`、`web_search_provider_config` 与 `web_fetch_provider_config` 每行存储一个已保存的供应商。

- **共用列：** `provider`、`label`（最多 80 字符）、`model`、`base_url`、`api_key_ciphertext`（密钥，加密存储，绝不以明文返回）、`api_key_hint`（简短而安全的提示）、`dimension`、`is_active`、`priority`（0 以上）。
- **允许的 `provider` 值：** 聊天：`anthropic`、`deepseek`、`gemini`、`openai`、`openai-compatible`、`openai-responses`、`none`；嵌入：`hashing`、`openai`、`openai-compatible`、`none`；网络搜索与网页抓取：`tavily`、`exa`、`deepseek`、`none`。`web_search` 与 `web_fetch` 各自保有独立的凭据。
- **有序的链，每个位置一行：** 对 `priority`、条件为 `is_active` 的部分唯一索引，保证同一能力中两个启用的数据行永不占用同一位置。`is_active` 的意思是“在这条链中”；priority 0 是主要，其余为备份；未启用的数据行保留已保存的配置但永不被调用。没有独立的“enabled”标志或指向启用项的指针数据表。
- **各能力的规则：** 嵌入的 `model` 必填，`dimension` 为 16 到 4096；网络数据行没有 `model` 与 `dimension`；聊天数据行必须有 `model`，没有 `dimension`。
- **聊天数据行就是“AI 端点”。** 聊天数据行另外存储 `max_output_tokens`（256 到 131,072，NULL 表示部署默认值）、`supports_vision`（NULL 表示自动）、`reasoning_effort`（NULL 表示省略该字段；在 `deepseek` 端点上会关闭思考）、`model_version`（自由文本备注，绝不发给供应商）与 `verified_at`（最近一次通过的连接测试；每次保存都会用该数据行自己的模型、强度与密钥运行简短测试（最多 1,024 个输出令牌；消息为一句自然的问候或不会保存的 `test_prompt`））。聊天数据行必须有非空白的 `label`。账号通过 `app_user` 的四个槽位指向聊天数据行；模型与强度一律来自端点，因此编辑端点会改变所有指派到它的账号。唯一的备份是槽位明确指定的备份数据行。

### `provider_error_notice`

- **用途：** 整条供应商链失败的去重记录，显示给 root 于账号页面。
- **列：** `capability`（`chat`、`embedding`、`web_search`、`web_fetch`）、`operation`、`error_code`、`status_code`、`detail`（已脱敏）、`attempts`（依次尝试的 JSON 列表）、`count`、`first_seen_at`、`last_seen_at`、`resolved_at`、`resolved_by_user_id`。

### `agent_config`

- **用途：** 代理运行时限制的单例（`id = 1`）。它不含模型、上下文窗口或输出上限；这些来自模型目录或端点数据行。
- **列：** `compaction_threshold_tokens`（1,000 到 1,000,000）、`compaction_trigger_percent`（50 到 95；达到阈值的这个比例时，会要求代理撰写自己的交接笔记）、`compaction_budget_chars`、`compaction_last_user_percent`、`compaction_display_summary_chars`、`max_parallel_tools`（1 到 24）、`max_page_context_chars`、绘图限制（`max_plot_points`、`max_plot_bytes`、`max_plot_nodes`）、`schedule_instruction_max_chars`（1,000 到 100,000，默认 10,000；定时任务可保存的最长指令），以及开关 `model_escalation_enabled`、`auto_compaction_enabled`、`parallel_tools_enabled` 与 `save_memory_requires_approval`。

### `ingest_config`

- **用途：** worker 设置的单例（`id = 1`）：`poll_seconds`（0.25 到 30）、`extract_workers`（1 到 8）、`max_inflight_jobs`（1 到 4）、`embedding_concurrency`（1 到 32）、`vision_description_language`、`max_upload_bytes`（单个文件上传上限，1 MiB 到 1 GiB，默认 100 MiB；每次上传、分享复制与网址下载都在开始时读取它），以及可选的 `vision_image_prompt` 与 `vision_document_prompt` 模板（NULL 表示使用内置默认）。

### `file_index_config`

- **用途：** 决定搜索对每个种类返回多少结果的单例（`id = 1`）：`file_search_top_k`、`memory_search_top_k` 与 `summary_search_top_k`（1 至候选池大小，默认各 16）；检查约束只要求值至少为 1，上限（候选池，`search_candidate_limit`，默认 256）由 API 强制执行。分块形状不存储在这里：每一种文本都切成相同的 256 字符窗口。

### `vector_search_config`

- **用途：** 决定向量通道如何召回的单例（`id = 1`）：`mode`（`exact` 或 `hnsw`）、HNSW 构建参数 `m` 与 `ef_construction`，以及查询设置 `ef_search`、`iterative_scan`、`max_scan_tuples` 与 `scan_mem_multiplier`。检查约束保持 pgvector 的范围与 `ef_construction >= 2 * m`。每个已登录的请求和 worker 都会读取；只有 root 能写入。

### `system_prompt_section`

- **用途：** 系统提示词的有序分区，在每场新对话创建时冻结进去。默认种子与编辑过的分区是同一种数据行；全都可编辑、删除与重新排序。
- **列：** `title`（1 到 200）、`body`（1 到 32,000）、`sort_order`。id 是永不重复使用的 identity，所以过期的页面不会打到新分区。

---

## 术语表

- **Alembic：** 为数据库结构变更做版本管理并应用的工具。
- **BM25：** 关键字排序公式，在一次搜索中对向量候选片段于内存中计算；不存储任何东西。
- **片段（chunk）：** 从文件、记忆、摘要或对话消息切出的简短可搜索段落。
- **复合外键：** 以两个列建立的连接，这里是 `(id, user_id)`，使跨账号的引用成为不可能。
- **嵌入（embedding）：** 捕捉文本语义的一串数字，用于相似度搜索（以 pgvector 存储）。
- **MCP：** Model Context Protocol，让助手调用外部服务器上工具的标准。
- **RLS（行级安全）：** 过滤查询可看到或修改哪些数据行的 PostgreSQL 功能。
- **软删除：** 把数据行标记为已删除（`deleted_at`）而不是移除它。
- **故事记忆：** 图书馆员共享故事中，全局、无所有者的 `memory` 数据行。
