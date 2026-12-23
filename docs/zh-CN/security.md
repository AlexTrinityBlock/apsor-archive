# 安全与隐私

[English](../security.md) · [繁體中文](../zh-TW/security.md) · **简体中文**

## 安全与隐私

- 默认情况下，首次启动会以随机密码创建 `root`，因此公开的设置表单从一开始就
  是关闭的。该密码只会写入权限为 `0600` 的文件 `data/initial-root-password`，
  绝不写入日志；首次登录时必须更改，更改后该文件即被删除。若设置
  `APSOR_ROOT_AUTO_INIT=false`，在没有任何账户时 `/api/v1/auth/setup` 仍是
  公开的；请先完成设置，再让此类实例可通过 tunnel 访问。
- 任何能运行 `docker compose exec api apsor-archive reset-root-password` 的人
  都能接管 root：该命令会替换 root 的密码，让 root 的所有会话以及 root 发起的
  模拟会话登出，并只打印一次新密码。因此在宿主机上操作容器的权限等同于 root，
  就像获取数据库凭据一样。
- 一个 root 加上普通账户保护档案。密码使用 Argon2 哈希；会话令牌在
  `user_session` 中只存储为 SHA-256 哈希。cookie 是 HttpOnly、
  SameSite=Lax，并在 `APSOR_COOKIE_SECURE=true` 时启用 Secure。
  临时密码只返回一次，从不记录或缓存，账户必须在加载内容之前更改它。
- 每条私有行都携带 `user_id`；复合外键把谱系限制在一个账户内，
  `apsor_app` 上的 PostgreSQL 强制行级安全会拒绝跨账户读写，即使
  缺少服务过滤条件。仅 root 的路由守卫保护账户和全局设置，但 root
  不是数据超级用户，无法通过普通 API 查询读取另一个账户的档案。
  root 密码重置和显式模拟是刻意的受信任恢复能力，可以把登录访问权
  转移给目标账户；停止模拟需要 root 密码、删除该会话并签发新的 root
  会话。请把 root 视为最高信任凭据，不要把 RLS 当作针对恶意 root
  的保护。
- **故事记忆是继文件共享之后的第二种共享读取。** 图书馆员的中央故事以全局行
  存放在 `memory` 表中（`subject = 'story'`、`user_id IS NULL`）。
  `memory_story_read` 与 `chunk_story_read` 让每个
  已登录的账号都能 SELECT 恰好这些没有所有者的行（以及它们的分块）；`*_story_root_write` 只允许 root 事务新增、更新或删除它们。任何有所有者
  的行（`user` 或 `agent` 记忆及其分块）都不会对其他账号可见，档案查询也仍会
  过滤所有者与种类。用户与 Agent 都无法更改故事记忆（`story_memory_read_only`）。
- **生活故事是第三个例外：伙伴管理范围，仅限 `subject='life_story'`，只能读取与
  更新，并留下记录。** 图书馆员为某个账号写下的生活故事，是该账号自己的
  `memory` 行（`subject = 'life_story'`，永远有所有者），和任何记忆一样切成
  `life_story` 窗口；`companion_generated_story` 保留它的元数据与
  `memory_id`。两条策略 `memory_life_story_admin_read`（SELECT）与
  `memory_life_story_admin_update`（UPDATE）只在事务身份为 root、带有
  `app.admin_scope = 'companion'`，且行为 `subject = 'life_story'` 时生效。
  它们永远不会匹配到 `user`、`agent` 或 `story` 记忆，也永远不能新增；root 的删除
  是设置 `deleted_at` 的软删除。`chunk` 与嵌入向量没有这类策略，因此 root 读不到
  任何窗口。`memory` 上的两个触发器在每个会话中都成立：`memory_identity_fixed`
  拒绝任何对记忆 `user_id` 或 `subject` 的更改；`memory_life_story_guard` 拒绝对
  生活故事的每一次新增、更新或删除，只有伙伴流程的写入者（事务范围内的
  `app.life_story_writer = 'worker'`，仅由 `LifeStoryMemoryRepository` 在所有者的
  会话中设置）例外，以及在伙伴管理范围内只更改 `title`、`content`、
  `updated_at` 与 `deleted_at` 的更新。所有者与主体的固定不依赖任何设置，在每个
  会话中都成立。写入者标志是防范应用程序错误的纵深防御，不是权限边界：任何
  `apsor_app` 事务都能设置它，因此它只防止流程以外的代码路径误写生活故事。
  移除软删除故事的记忆，以及编辑后重新切分
  窗口，都以 `sync` 后台任务在所有者自己的会话中运行。
  用户与 Agent 都无法写入生活故事（`life_story_read_only`）；Agent 只有在写下它的
  图书馆员说话时才读得到它，档案搜索永远看不到它。
- **伙伴管理是明文规定的例外。** 在 `/api/v1/admin/companions` 下，root
  的请求会另外设置事务范围内的 `app.admin_scope = 'companion'`。数据库策略
  因此允许 root 跨账号读取与管理伙伴相关数据：伙伴选择与策略、故事进度
  （羁绊）、root 的人格覆盖设置、生活故事任务与元数据，以及
  **生活故事的全文**（通过上述生活故事策略）——这些故事取材自该账号自己的记忆。
  此范围永远不会触及档案馆的其他部分（`file`、`chunk`、嵌入向量、对话，以及生活
  故事以外的所有 `memory` 行），除 root 之外的角色一律拒绝，
  在模拟会话中也不适用。每次阅读生活故事全文、每次对账号伙伴的更改，
  都会追加到 `companion_admin_access_log`（root 只能新增与读取，任何人都
  无法修改或删除），而故事列表永远不含正文。账号的伙伴页面会明确告知
  管理员可以阅读这些故事。
- **存储清理只让 root 看到汇总，永远看不到名称。** 在
  `/api/v1/admin/storage-cleanup` 下，root 只看到各账号的数量与大小：纸篓
  项目、文件与字节数，以及非当前的旧版本与其字节数。任何文件名称、路径或
  内容都不会离开账号。这里没有新增管理范围或档案馆策略：计数与删除都在各所有者
  自己的 RLS 会话中执行，而执行记录（`storage_cleanup_run`）只有 root
  事务能读写。执行时必须重复一份 24 小时内取得的预览，必须再次输入 root
  密码；若会移除的项目比确认过的预览更多就会被拒绝
  （`409 storage_cleanup_preview_changed`），而且只移除开始时清点的项目或文件
  ID（记录中只保存 ID，永远不存名称）。它由后台工作进程以持久任务执行，并以
  尝试次数作为隔离依据；后台工作进程消失三次的执行会被标记为失败。它会保留为
  审计记录（谁、何时、条件、各账号的数量与字节、状态）。清除旧版本会保留每个当前版本与每个文件最新的 K 个
  旧版本，永远不会动到纸篓项目、故事记忆，或仍有摄取任务在处理的文件。每个
  受影响的账号每次执行都会收到一则仅所有者可见的 `storage_cleanup_notice`，
  它与每批清除在同一个事务中写入，所以崩溃也不会隐藏任何移除；通知显示在其
  纸篓页面上（“管理员于 <日期> 清除了 N 个项目”）。被清除的版本会留下仅所有者
  可见的 `storage_cleanup_tombstone`，因此其旧链接会返回
  `file_version_cleaned_up`，其他找不到的情况仍是普通的 `file_not_found`。
- **只读共享是唯一由所有者授予的例外。** 所有者可以把一个文件或一个文件夹
  与另一个账号共享（`file_share`）。接收者可以列出发给自己的共享记录；而只有
  在专用的“与我共享”服务中——它只在自己的读取前后设置事务范围内的
  `app.share_scope = 'recipient'`——仅限 SELECT 的 `file_share_read` /
  `folder_share_read` 策略才会在共享文件（或共享文件夹及其下所有内容）仍为
  当前版本且未删除时开放读取。服务也会在 SQL 中重复检查所有者与子树边界。
- **共享文件可由其接收者搜索（所有者决定，2026-12-07）。** 再多一条仅限 SELECT
  的策略 `chunk_share_read`，让接收者在同一范围下只能读取：有效共享所覆盖、
  当前版本且未删除之文件的当前、非暂存 `source_kind = 'file'` chunk。嵌入向量存放
  在 `chunk` 上，因此不会开放其他数据表。`file_share_read` 与 `chunk_share_read`
  使用同一个判断式，也就是 invoker 函数 `file_share_covers(owner, file_id, path)`，
  因此文件与其 chunk 在完全相同的共享下可见。此范围只由“与我共享”repository
  在共享搜索的语句前后设置，这些语句与账号自己的搜索分开执行；它在普通查询中
  永远不会生效，没有它，该策略就无法匹配。搜索结果会以所有者的显示名称与共享
  标示共享命中，且只显示相对于共享根的路径；chunk 的上下文检索上下文永远不会为
  接收者读取。Agent 的 `read_file` 通过“与我共享”服务打开共享命中（只有已索引的
  chunk 文本）。所有者档案馆的其他部分（其他文件、记忆、摘要、对话历史、其他 chunk
  种类、缩略图、对话）都没有共享策略，因此时间线、关联记忆与其他所有读取都保持
  私有。搜索缓存键包含可见的共享 id 与每位共享所有者的索引版本，因此即使是缓存
  的查询，撤销也会立即生效。该策略开放的是整条 `chunk` 数据行；不让接收者读到
  chunk 的 `context` 与 `embedding` 是应用程序层级的规则，只在一处强制执行：
  “与我共享”repository 只选取 `_SHARED_CHUNK_COLUMNS`（文本与位置），向量比对
  在查询内完成，不会返回向量本身。
  接收者永远无法更新、锁定、移动或删除所有者的数据行；撤销共享（或删除
  项目、停用所有者）会在下一次请求时结束访问，且接收者只会看到相对于共享
  文件夹的路径。共享对象搜索只返回调用者以外的启用中账号，只含 id、用户名与
  显示名称，至少需要两个字符，每页最多 20 条。
- **移动永远不会悄悄扩大或缩小共享范围。** 文件夹共享涵盖文件夹内的一切，因此把
  文件或文件夹移进共享文件夹，会让该共享的接收者获得读取权限；移出则会取消他们的
  权限（被移动项目本身的共享按编号跟着它走）。馆员的 `move_file_directory` 在这类
  移动之前一律先询问本人，不论馆员权限开关如何设置；审批卡片以显示名称（绝不使用
  电子邮件）列出获得或失去权限的账号，若文件或共享在执行前有所变动，已批准的移动
  会以 `approval_stale` 拒绝。本人在文件库中自行移动属于本人的选择，不会询问。
- **由同一套地址策略决定什么是公共地址。** 网络研究与 MCP 共用
  `backend/app/shared/net/address_policy.py`，它建立在标准库（`ipaddress` 与
  `socket`）之上。主机会先转成浏览器会使用的 ASCII 形式：含有 `%` 的主机会被
  拒绝（抓取端可能把 `127%2e0%2e0%2e1` 解码），非 ASCII 主机则通过 `idna` 包以
  IDNA 2008 / UTS #46 处理，与浏览器使用的映射方式相同，因此全角或圆圈字符与
  `。` 都无法藏住地址或保留名称（`１２７.０.０.１` 就是 `127.0.0.1`，`ⓛocalhost`
  就是 `localhost`），而 `faß.example` 会变成 `xn--fa-hia.example`；HTTP 客户端
  接着收到的就是这个已转成 ASCII 的主机。`idna` 拒绝的主机，或含有无效 `xn--` 标签
  的主机，都会被拒绝。结果必须是 IP 字面量，或由字母、数字、`-` 与 `_`
  组成的标签，因此反斜杠（抓取端会把它读成 `/`，例如 `127.0.0.1\x.example`）或
  引号都会被拒绝。所有检查都在这个 ASCII 主机上进行，发送或存储的也是它。MCP
  检查的正是其 HTTP 客户端（httpx2）实际连接时使用的 ASCII 主机名。地址必须
  不是私有、环回、链路本地、多播、未指定、保留或 IPv6 站点
  本地（`fec0::/10`）地址，而且可在全球路由，才算公共地址；后者也排除了运营商级
  NAT（`100.64.0.0/10`）、文档示例与基准测试网段。IPv6 中内嵌的 IPv4 也会被
  判断：IPv4 映射（`::ffff:0:0/96`）或 NAT64（`64:ff9b::/96`、`64:ff9b:1::/48`）
  地址以它所携带的 IPv4 地址判断；6to4（`2002::/16`）或 Teredo（`2001::/32`）
  地址则同时以 IPv6 本身与内嵌的 IPv4 地址判断，因此即使内嵌的 IPv4 地址是公共
  地址，也永远不算公共地址（除非 root 把它加入允许列表，否则 MCP 会拒绝这种
  6to4 地址）。浏览器与
  C 库仍接受的旧式 IPv4 写法（`127.1`、`0x7f000001`、`2130706433`、
  `0177.0.0.1`）会以 `inet_aton` 读成它所代表的点分地址，并以该地址判断；最后
  一段是数字、却不是有效地址的主机（`0x.1`、`1.2.3.4.5`）绝不会被当成名称。
  `localhost`、`local`、`internal` 以及其下的所有名称都是保留名称。`web_fetch`
  只检查 URL 文本，因为 URL 由 DeepSeek、Tavily 或 Exa 在自己那一端解析并抓取：
  它会拒绝保留名称与非公共的地址字面量，并以点分形式发送旧式写法。这是纵深
  防御，而不是 DNS 检查。
- **网址下载只连到公开互联网。** 代理的 `download_url` 工具只排入一条数据行；
  专用的 worker 以与 MCP 相同的固定地址设计（`app/infrastructure/net/`）抓取网址：网址
  不可带账号密码，保留名称与非公开的地址字面值会在任何查询之前被拒绝，主机只解析一次
  且每个解析出的地址都必须是公开的（下载没有家庭网络允许列表），连接固定在已审核的
  地址上，TLS 会验证主机名，proxy 变量会被忽略，重定向以手动跟随（最多 5 次，
  每一跳都重新审核，绝不从 `https` 重定向到 `http`）。内容受 `APSOR_URL_DOWNLOAD_MAX_BYTES`
  与单个文件上传上限限制，下载停止时会删除部分对象，日志只记录网址的协议与主机，绝不记录
  其路径或查询字符串。
- **MCP 服务器是各账号私有的资源。** 每个账号的远程 MCP 服务器
  （`mcp_server`、`mcp_server_tool`）在 RLS 下只有所有者可见，标头值以与供应商
  密钥相同的加密方式存储，只会以标头名称与简短提示返回。这是“不提供每位用户
  各自的供应商密钥”的唯一一项经所有者批准的例外：这些密钥属于该账号自己选择的
  服务，绝不与其他账号共享，也绝不会用于档案库本身的模型。本档案库绝不安装或运行
  MCP 软件包，只接受远程 Streamable HTTP 服务器。协议本身（版本协商、会话、
  JSON-RPC、SSE）由官方 MCP Python SDK（`mcp`）处理，版本以哈希锁定，因此会
  出现在 SBOM 与依赖审计中；本档案库只提供 SDK 所使用的 HTTP 客户端，并由这个
  客户端执行以下规则。对外连接会在 DNS 解析时检查并固定地址：每个解析出的地址
  都必须通过上述地址策略（环回、私有、链路本地、站点本地、运营商级 NAT、元数据
  地址，以及它们的 IPv4 映射、NAT64、6to4 或 Teredo 形式都会被拒绝）；
  `localhost`、`*.localhost`、`local`、`internal` 与 `metadata.google.internal`
  这些名称，以及任何不是标准 IP 字面量的数字写法，在查询之前就会被拒绝；TLS 仍以
  主机名验证，请求只发往保存的 URL，绝不跟随重定向（连 SDK 原本会接受的同源
  重定向也不例外），响应超过 4 MiB 即中止，绝不打开由服务器发起的 GET 流，也会
  忽略 `HTTP(S)_PROXY` 环境变量。root 可以在全局的 `mcp_lan_host` 表（所有账号
  可读、只有 root 可写）中允许指定的家庭网络主机（包括以 DNS 响应判断的
  `.local` 与 `.internal` 名称）或私有网段。允许列表中的 IPv4 网段也会匹配内嵌
  在 IPv4 映射、NAT64、6to4 或 Teredo 地址中的 IPv4 地址。即使如此，环回、链路
  本地、元数据、多播、未指定与保留地址，包括内嵌在映射、NAT64、6to4 或 Teredo
  地址中的这些地址，仍会被阻止。工具定义会计算哈希，更改过的工具在所有者
  再次批准前不会让模型看到。工具参数会用官方 `jsonschema` 验证器，按 schema 声明的
  方言（默认为 Draft 2020-12）对照已批准的输入 schema 检查。它的引用注册表没有获取
  函数，因此 `$ref` 只会在 schema 内部解析，schema 永远无法让档案库去获取某个 URL；
  无效或引用到自身之外的 schema 会拒绝调用。正则表达式关键字（`pattern`、
  `patternProperties`，以及依赖它们的 `unevaluatedProperties`）和 `format` 不会被
  强制检查：Python 的正则表达式没有时间上限，来自不可信服务器的模式可能回溯好几
  分钟，让档案库对每个账号都停摆。只有在 schema 没有 `patternProperties` 时，
  `additionalProperties` 才会只对照 `properties` 判断；有 `patternProperties` 时
  则完全不判断，因为决定哪些键可被接受的模式从不执行。检查本身也有上限：含有
  超过 100 个项目的数组的参数不会被检查，而花费超过固定工作预算的检查会被放弃。
  预算会计入每个被评估的关键字、关键字所列出的每个子 schema 或名称、关键字套用子
  schema 的每个项目或键、`$ref` 所需的每个 JSON 指针片段或整个 schema 的搜索，以及
  每个找到的错误，再加上 `enum` 与 `const` 所比较之值的大小、`uniqueItems` 所比较之
  数组的大小，以及错误所针对之值的大小；最多只会描述八个问题，每个只指明一个属性。
  schema 本身对照其 meta-schema 的有效性检查，每个 schema 在每个进程中只执行一次，
  结果会被缓存。含有超过 400 个 JSON 值或含有超过 300 个项目的数组的 schema 会跳过
  这项 meta-schema 检查（因为这项检查不计入预算），但它的参数仍会在预算内被检查；
  如果这样的 schema 含有无法评估的关键字值，参数会未经检查地交给服务器，而不会被
  拒绝；但 jsonschema 仍可评估的格式错误关键字可能会拒绝参数。含有大到无法比较的
  数字的参数也会交给服务器判断。我们在大小上限内找到的最慢 schema 与参数，在 schema 第一次检查时约花费
  0.1 秒和几 MB 内存（大部分是 meta-schema 检查），结果缓存或跳过之后约花费
  0.03 秒（中位数；在负载很重的主机上，单次运行曾达 0.25 秒）。被跳过的参数会未经
  检查地交给服务器，服务器仍会自行判断自己的参数，而跳过这件事只会以计数记录在
  日志中。检查在
  加载工具的数据库事务关闭之后才执行。结果会被包装成不可信的第三方数据，二进制内容会被
  丢弃，链接绝不获取，服务器的说明也绝不会发送给模型。凡是所有者没有设为“允许”
  的工具，调用前都会等待批准并显示每个参数。残余风险：所有者信任的 MCP 服务器
  仍可能返回误导性的文字，而被允许的只读工具仍会收到模型选择的任何参数；在意时
  请把工具设为“询问”或“关闭”。
- **模型编写的代码在没有宿主访问的沙箱中运行。** 代理唯一的工具 `run_code` 会在
  Monty（Pydantic 用 Rust 编写的解释器，`pydantic-monty`，固定版本并锁定哈希）中、
  于 worker 子进程内运行模型的 Python。每次运行都使用全新的 worker；不挂载任何东西，
  程序没有文件系统、网络、环境、子进程或时钟休眠：这类调用会在程序内被拒绝。它对外
  的唯一途径是三个宿主函数（`search_tools`、`get_tools`、`call_tool`），而
  `call_tool` 走的路径与直接的工具调用完全相同：参数校验、账号开关、批准、MCP
  权限、配额，以及所有者的 RLS 会话。每次运行在执行时间、堆内存、递归、宿主调用
  与打印输出上都有上限，每个进程同时最多运行 `APSOR_AGENT_CODE_WORKERS` 个程序；
  达到上限或崩溃的 worker 会被丢弃，该次运行报告错误。因批准而暂停的程序会以
  Monty 转储存储在仅所有者的 `agent_approval` 行上；转储未经认证，因此绝不存储在
  其他地方，会在批准被处理或过期时清除，且只恢复到新的沙箱中，在那里它拥有同样的
  三个函数，别无其他。残余风险：这个沙箱是个年轻的项目；它只是一层防护，其后的
  工具路径仍保有各自的检查。
- **RLS 是应用边界，而不是主机边界。** 部署登录是用于迁移和维护的
  PostgreSQL 超级用户；应用会为请求事务切换到 `apsor_app`。任何
  本地操作系统用户、数据库/缓存网络上的任何容器，或任何能读取
  `.secrets/`/`.env` 的人，都可以绕过 API 和 RLS。请保持主机可信，
  把数据库和缓存绑定到 localhost 或内部网络，使用不同的主机账户，
  为任何共享主机设置强数据库/缓存密码，并在暴露后轮换凭据。未来的
  加固步骤是专用的非超级用户运行时登录加上单独的维护凭据。
- **HNSW 索引不是访问途径。** worker 以部署登录身份，在自己的 autocommit
  连接上建立和删除向量索引，因为 `CREATE INDEX CONCURRENTLY` 不能在事务中
  运行。DDL 不会把任何行读进应用程序，而它用来规划的维护会话只返回所有者 ID
  和数量。索引覆盖同一模型下每个账户的行，但搜索只能在自己的 `user_session`
  中使用它：查询会筛选 `user_id` 和当前的模型，而强制 RLS 会在返回之前移除
  其他账户的行。root 的向量搜索状态只显示数量和索引名称，从不显示内容。仍有一个
  残余的旁路：HNSW 遍历也会经过其他账户的行，所以搜索的延迟会略微受到其他账户
  存储量的影响。它不会泄露内容；如果连这点都在意，请使用 `exact` 模式。
- 生产 Compose 文件不发布任何主机端口；Cloudflare Tunnel 连接到 Caddy，
  Caddy 再连接到 API。
- **登录限流。** 密码尝试次数用 `limits` 库的移动时间窗
  （`MovingWindowRateLimiter`）记录在 Valkey 中，因此所有 API 进程共用同一份
  计数，每个键也会自行过期。每次尝试都会在查询账户和 Argon2 验证之前以原子
  操作（`hit`）计入，因此并发请求无法验证超过上限的密码次数。时间窗按客户端
  地址和用户名分开计算：在 `APSOR_LOGIN_WINDOW_MINUTES`（默认 5）分钟内尝试
  `APSOR_LOGIN_ATTEMPT_LIMIT` 次（默认 10）后，之后的尝试会返回
  `429 login_throttled`，直到时间窗移过为止；输入正确密码会清除计数。IPv4
  地址（包括映射到 IPv4 的 IPv6 地址）各自一个时间窗；IPv6 地址则扩大到其
  /64，也就是一个用户通常分配到的地址块，因此在其中轮换地址毫无帮助。结束
  模拟会话和确认存储清理各自使用独立的计数，上限相同。如果无法连接 Valkey，
  限流会改用进程内的内存时间窗，与缓存的做法一致：Valkey 是可丢弃的，它停机
  时既不会把所有账户锁在门外（fail closed），也不会停止限流（fail open）。
  失败后 15 秒内不再尝试 Valkey（每次调用 Valkey 最多等待 0.5 秒），并且每次
  停机和每次恢复各记录一次。停机期间记在内存中的尝试，不会在 Valkey 恢复时
  复制过去，因此每次停机最多可能让每个地址和用户名多出一个时间窗的尝试次数。
  Valkey 以 `allkeys-lru` 运行，内存紧张时可能在
  时间窗结束前淘汰限流键；这些键相对于 256 MB 的上限非常小，但请把限流视为
  刹车，而不是保证。我们刻意不设只看用户名的上限：不区分地址的计数器会让任何
  人都能锁住任何账户（包括 root），而这正是按地址分开计数要防止的拒绝服务。
  分布式猜测则由各地址的时间窗（每 5 分钟 10 次猜测就需要另一个 IPv4 地址或
  另一个 IPv6 /64）、至少 10 个字符的密码和 Argon2 的计算成本来限制；如需更多
  防护，可在 Tunnel 前添加 Cloudflare 的速率限制规则。[部署](deployment.md)
  说明如何提前解除锁定。
- **未知用户名与错误密码耗时相同。** 每次登录都会执行一次 Argon2 验证：针对
  账户的哈希，或在用户名不存在时，针对一个以相同参数只创建一次的固定假哈希。
  两者都返回 `401 invalid_credentials`，因此响应内容和耗时都不会透露哪些用户名
  存在。
- **大量登录尝试。** 每次 Argon2 哈希和验证都在专用的两个线程上执行（每次约
  64 MiB），这限制了 Argon2 的内存占用，也不占用其他工作共用的执行器。仅靠
  线程池并不能限制排在它前面的队列，而每个等待中的登录都占着一条数据库连接，
  因此另有两道限制，避免大量尝试拖垮 API：
  - 先检查一个不区分用户名、按地址计算的时间窗，上限为每个用户名上限的三倍
    （默认每 5 分钟 30 次）。单个地址无法靠轮换捏造的用户名塞满队列。它只会
    暂停来自该地址的登录，绝不会锁住账户，输入正确密码也不会清除它。如果
    `FORWARDED_ALLOW_IPS` 没有覆盖 Caddy 的地址，所有访客都会共用 Caddy 的地址，
    这个时间窗就会变成每 5 分钟 30 次登录的全局上限；请见下方关于客户端地址的
    说明。
  - 当已有 8 个密码检查在排队或执行时，登录、修改密码、结束模拟会话和 root
    密码确认会立即返回 `429 login_throttled`，而不是等待。在动到任何时间窗之前
    会先做一次低成本的队列检查，因此因队列过深而被拒的请求通常不会消耗该地址的
    额度（通过低成本检查、但被线程池本身的检查拒绝的请求，已经用掉了时间窗）。修改密码另有按地址和账户计算的时间窗（上限同每个用户名），输入正确的
    当前密码后会清除。

  只有以下工作仍会排队而不被拒绝：root 的主机命令（`init-root`、
  `reset-root-password`）、启动时的工作（假哈希和首次运行的 root 账户）、root
  创建账户和重置密码，以及修改密码在验证当前密码之后对新密码的哈希。除了首次运行的
  `/auth/setup` 表单（只在还没有任何账户时响应；请在对外开放前先创建 root），
  匿名访客都碰不到这些工作。分散在许多地址的大量尝试仍可能达到队列上限，让登录暂时
  被拒，但不会拖住其他请求；如果这很重要，请在登录路径上添加一条 Cloudflare
  速率限制规则。
- **客户端地址只来自受信任的转发节点。** 限流按 uvicorn 报告的地址计算，它必须
  是访客本人，而不是 Caddy，也不能是访客自己写入的值。在 Tunnel 后面，链路是
  Cloudflare → `cloudflared` → Caddy → uvicorn：
  1. Cloudflare 把 `CF-Connecting-IP` 设为连接到其边缘节点的地址。Cloudflare
     建议使用它而不是 `X-Forwarded-For`；后者只会被追加，左侧部分是客户端自行
     发送的内容。
  2. 在这个栈中 Caddy 不发布任何端口，只有 `cloudflared` 和同一网络的容器能
     连接它。Caddy 信任这些对端（`APSOR_CADDY_TRUSTED_PROXIES=private_ranges`），
     并且只从 `CF-Connecting-IP` 读取访客地址（`client_ip_headers`）。
  3. Caddy 用这一个地址替换 `X-Forwarded-For`
     （`header_up X-Forwarded-For {client_ip}`），而不是在后面追加，并移除
     api 从不读取的 `CF-Connecting-IP`（`header_up -CF-Connecting-IP`）。
  4. Uvicorn 的 `ProxyHeadersMiddleware` 只接受 `FORWARDED_ALLOW_IPS` 中对端
     发送的 `X-Forwarded-For`。api 不发布端口，只有 Compose 网络中的容器能连接
     它；由于 Caddy 容器的地址在启动时才分配，列表使用私有地址范围。绝对不要
     设为 `*`。

  在家庭网络安装（`docker-compose.local.yml`）中，浏览器以私有地址直接连接
  Caddy 的 8080 端口，因此 Caddy 只信任自己的回环地址（`127.0.0.1/32 ::1/128`）：
  它忽略所有转发标头，改用连接本身的地址。因此客户端发送的标头永远不会成为它的
  地址：Caddy 的值不是来自 Cloudflare 就是来自 TCP 连接，并且一定会覆盖发送到
  uvicorn 的标头。Compose 网络上的进程仍可向 api 声称任意地址；该网络属于下方
  所述受信任主机的范围。如果不通过 Compose 运行 API，uvicorn 保持默认，只信任
  回环地址。

  信任这些转发节点的影响：
  - Caddy 的访问日志（`caddy-logs` 卷中的 `access.log`，每 100 MiB 轮换、保留
    五个文件、最多七天）和 uvicorn 的访问日志，现在记录的是每位访客的真实
    地址，而不是 Tunnel 的地址。请把它们视为个人数据，并缩短保留期限。
  - Uvicorn 也会采用同一批对端发送的 `X-Forwarded-Proto`，因此通过 HTTPS 连接
    Cloudflare 的请求，在应用中会显示为 `https`。
  - `FORWARDED_ALLOW_IPS` 假定 Docker 分配的是 RFC 1918 网段（其默认值）。如果
    daemon 的 `default-address-pools` 使用其他范围，api 就不再信任 Caddy，所有
    访客又会共用 Caddy 的地址；请把该网段加入 `docker-compose.yml` 的
    `FORWARDED_ALLOW_IPS`。
- 路径会拒绝遍历段、反斜杠、控制字符和过长的值。上传限制为 root 在设置中
  设定的单个文件上传上限（`ingest_config.max_upload_bytes`，默认 100 MB，1 MB 到 1 GB），
  在流式传输时强制执行，并受扩展名允许列表限制。
- 来自文件和记忆的 HTML 通过 React 作为文本渲染。Agent Markdown
  使用 `skipHtml`；DOCX 预览在禁用脚本的沙箱中运行，PPTX 幻灯片则绘制到本地
canvas。UI 从不使用
  `dangerouslySetInnerHTML`。
- **HTML 与 SVG 预览**会运行文件本身的标记（包括脚本），并以各自独立的
  多层防护隔离：
  1. iframe 只有 `sandbox="allow-scripts"`，因此页面具有不透明源：它无法
     读取应用的 cookie、存储、DOM 或 API，也无法提交表单、打开弹出窗口或
     导航顶层窗口；
  2. `srcdoc` 文档的第一个 `<head>` 元素是策略
     `default-src 'none'; script-src 'unsafe-inline'; style-src
     'unsafe-inline'; img-src data: blob:`（再加上 `data:` 字体与媒体），因此
     它无法从网络加载任何东西。文件之后添加的策略只能增加限制，因为请求必须
     通过每一条策略；
  3. 只有一个消息通道：应用只接受来自该框架自身窗口的
     `{type: "apsor-frame-height", height: number}`，高度限制在 80–20,000 px，
     其他一律忽略；
  4. 应用文档附带 `Content-Security-Policy: frame-src 'self'`，因此框架
     无法（通过脚本、链接或 meta refresh）把自己导航到其他网站并在 URL 中
     携带数据。
  残余风险：沙盒中的脚本仍可占用 CPU，且并非每个浏览器的 WebRTC 都受 CSP
  管控，因此恶意页面可能尝试借此向外传递信息；它能泄露的只有文件本身的内容。
  将来可选择从独立的用户内容域名（例如 `usercontent.archive.example.com`）
  提供预览，使即使沙盒被突破也只会落在另一个源上。HTML 文件的索引分块永远
  不会被放进框架，浏览器也永远不会把 HTML 或 SVG 原始文件加载成图片：文件库卡片以
  文本显示 HTML，SVG 则显示下述由服务器生成的缩略图。
- **SVG 缩略图**在服务器上转成位图，但绝不在 API 或 worker 进程本身中进行。一个短暂的
  子进程（`python -I`、空的环境变量、空的工作目录）从标准输入接收最多 2 MiB，并在
  10 秒后被终止，且每个进程同一时间最多只运行一个这样的子进程。它会限制自己的地址
  空间（512 MiB）、CPU 时间、打开文件数和文件写入。它也会尝试进入空的网络命名空间，
  但这只是尽力而为：Docker 的默认配置会拒绝，因此在一般部署中子进程仍保有容器的网络；
  真正的防护是转换器没有网络客户端，且所有外部引用都会先被移除。worker 容器的内存
  上限为 2 GB。SVG 以
  `defusedxml` 解析（不接受外部实体），所有不是同文档 `#fragment` 或 `data:` URL 的
  `href` 都会被移除，因为转换器否则会从任何本地路径读取 `<image>` 或 `<feImage>`，
  例如其他账号的原始文件；接着由 resvg 绘制：它不运行脚本、没有网络客户端，也忽略
  `foreignObject`。超时或无效的文件会记录为缩略图失败，最多重试三次；几 KB 却展开成
  数百万个图形的绘图，最多只占用一个子进程十秒，绝不影响浏览器。单元测试检查
  `<use>` 大量展开会超时、本地文件和远程 URL 永远不会被加载，以及脚本不会运行。
  聊天中 HTML 或 SVG 文件的卡片通过同一个框架组件渲染，沙盒、`srcdoc` 和消息
  过滤都完全相同，没有第二条渲染路径。框架位于卡片打开按钮的旁边，绝不放在
  按钮或链接之内；在读者点击之前它是惰性的（不接受指针或键盘输入），只在
  接近屏幕时创建，且同时最多运行四个，借此限制一段充满页面的长对话所能使用的
  CPU。超过 512 KiB、没有保存原始文件或加载失败的文件保持文本卡片。单元测试会
  检查聊天路径只渲染 `sandbox="allow-scripts"` 与 `buildSandboxedSrcdoc` 生成
  的文档，且没有任何聊天模块自行创建框架。
- 原始文件永远不会在应用源上执行。`/content` 会发送 `nosniff`，并对 PDF
  以外的所有类型发送 `default-src 'none'; img-src data:; style-src
  'unsafe-inline'; sandbox`；`/download` 会发送附件 disposition、`nosniff` 和
  `default-src 'none'; sandbox`，因此直接打开的 HTML 或 SVG 原始文件不会起作用。
- DeepSeek 密钥位于 `.secrets/deepseek.env` 或环境中。它永远不会被
  记录、返回或提交。从设置页面保存的密钥在 PostgreSQL 中加密，并且
  只作为四字符提示返回。
- 对象存储凭据位于被 gitignore 的 `.secrets/r2.env` 或 `.secrets/s3.env`
  （随附的 RustFS 另有 `secrets/` 下的 Docker secret 文件），以只读方式挂载，
  永远不会成为容器环境变量。存储桶是私有的，没有预签名或公开 URL。
- 摘要和 agent 轮次会发生 AI 调用。如果提供商失败，API 会返回稳定
  的错误，而不是编造答案。

## Google 连接器

所有者批准了对“禁止每位用户各自持有提供商密钥”的第二个狭窄例外：**每个账号的 Google 连接**。用户指南是 [Google 连接器](./google.md)；本节说明存储了什么、如何保护。

- **root 的 OAuth 客户端**是一条全局数据行（`connector_oauth_client`）：客户端 ID、以提供商密钥加密方式加密的客户端密钥、重定向 URI、启用开关，以及凭据测试上次通过的时间。它与其他全局设置一样，所有人可读、仅 root 可写。密钥绝不返回、记录，也不会放进 URL 或环境变量，而且只在对 Google 令牌端点的凭据测试通过后才会保存。
- **每个账号的连接**（`connector_connection`）是一条仅限所有者、强制 RLS 的数据行：Google 账号的 subject id、作为标签的地址、已授予的范围、以同一种加密方式加密的**刷新令牌**，以及状态。每个账号最多一条。令牌绝不返回、记录或共享，随账号删除（`ON DELETE CASCADE`），而且只用于该账号自己的 Gmail、日历与通讯录工具，绝不用于档案馆的 AI 模型调用。短效的访问令牌不会存储。模型永远看不到令牌。root 无法通过普通 API 查询读取其他账号的连接，连接端点也不带任何密钥。
- **登录身份**（`auth_identity`）把 Google subject id 绑定到一个账号，让登录能在还没有用户上下文时找到账号，因此与 `user_session` 一样不受 RLS 管辖。一个 subject 最多属于一个账号，一个账号最多一个身份。它只会让已关联、启用中的账号登录，root 也包含在内（root 密码照样可用）：**没有自动注册**。模拟期间禁止关联，登录与密码登录使用同一种限流。
- **OAuth 流程**使用官方的 `google-auth`、`google-auth-oauthlib` 与 `google-api-python-client` 库，绝不自己手写 OAuth 或 REST。它使用 **PKCE**、一次性的 **`state`**，以及在验证过的 ID 令牌中检查的 OpenID **`nonce`**。待处理的请求（`connector_oauth_state`，不受 RLS 管辖）只存储 state 的 SHA-256、加密的 PKCE verifier、nonce、用途与十分钟的过期时间；第一次使用即被消耗。流程以短效的 `HttpOnly`、`SameSite=Lax` cookie 绑定到发起它的浏览器，且该 cookie 必须与 state 一致。回调只会以重定向到固定的内部页面作答，错误代码来自允许列表，因此不可能成为开放重定向，也不会反射来自 Google 的文本。失败的流程所获得的刷新令牌会立即撤销。登录只请求 `openid` 与 `email`；关联则另外请求 Gmail、日历与通讯录范围，并带上 `include_granted_scopes`，因此重新连接会保留先前授予的权限。
- **重定向 URI** 必须是 `https`（纯 `http` 只限 `localhost`），以 `/api/v1/connectors/google/callback` 精确结尾，且不得带有查询字符串、片段或凭据。
- **代理工具。**范围是 `gmail.modify`（读取、整理、起草、发送、移入废纸篓；**邮件永远不会被永久删除**，“删除”就是 Gmail 废纸篓）、`calendar.events` 与 `contacts`（People API；**删除的联系人就永远消失了**，Google 不保留副本）。`gmail_send`、`gmail_trash`、三项日历写入与三项通讯录写入会等待用户的批准卡片，不受任何其他批准设置影响，卡片会显示邮件、活动，或联系人当前的样子。通讯录写入一律询问：没有任何定时任务能授予它们。其他操作唯一的例外是每日定时任务的逐个操作选择开放（`agent_schedule.auto_approve`，默认为空）：在该定时任务启动的运行中，它列出的每项操作都不经卡片直接执行。后端依据运行的 `origin = schedule` 与 `schedule_id` 以及定时任务行决定，绝不依据模型的参数；用户启动的运行一律会询问，每个这类结果都以 `auto_approved = "schedule"` 存储。代理的 `manage_schedule` 工具没有任何方式设置它们：它只能在一张批准卡片上请求，由用户勾选操作，而定时任务启动的运行只能列出与读取定时任务，因此定时任务永远无法自行创建定时任务或扩大定时任务的权限。由于定时运行会在无人看管时读取不可信的邮件，每项选择开放都是所有者有意的选择，并附有醒目的警告（[代理](./agent.md#定时任务运行中的批准)）。转发只发送文本，日历写入会通知嘉宾。日历、邮件与联系人内容被包成不可信的第三方数据（`<google_result ... trust="untrusted">`），所以恶意邮件无法对代理下命令；就算模型仍被误导，批准关卡也会限制损害。附件只列出、绝不打开。除非账号有具备所需范围的有效连接，否则工具会被隐藏。
- **断开连接**会在同一个事务中删除连接与身份，然后请 Google 撤销令牌（尽力而为；不论如何令牌都已从档案馆消失）。Google 报告已撤销或过期的令牌，会把连接标记为需要重新连接并停止工具。root 移除客户端会停止登录与工具，但不会在 Google 端撤销令牌。
- **不存储：**邮件、活动与联系人。它们按需获取，只出现在对话中，除非用户请代理保存。

残余风险与 MCP 相同：用户若批准了模型依据恶意邮件所写的邮件或活动，仍可能被诱骗，所以接受批准卡片之前请先阅读。

## 提供商密钥加密

提供商与端点密钥、MCP 标头值、Google 客户端密钥与 Google 刷新令牌，都以 Fernet 令牌（PyCA `cryptography`）
存储。主密钥来自以下三种来源之一：

- **生成的密钥文件（默认）。** 未设置 `APSOR_SECRET_KEY` 时，第一次启动会把
  随机的 Fernet 密钥写入 `data/.secret_key`（Docker 中为 `/data/.secret_key`，
  权限 `0600`），之后每次启动都读取它。
- **Fernet 密钥。** `APSOR_SECRET_KEY` 中的有效 Fernet 密钥（32 字节的
  url-safe base64）会原样使用，不经任何推导。
- **口令。** `APSOR_SECRET_KEY` 的其他任何值，都用 `cryptography` 的 Argon2id
  延展，这是其 Fernet 指南为密码规定的做法
  （[Using passwords with Fernet](https://cryptography.io/en/latest/fernet/#using-passwords-with-fernet)）：
  输出 32 字节、3 次迭代与 64 MiB 内存（该页引用 RFC 9106 给内存受限应用的
  数值）、4 条 lane，以及 16 字节的随机 salt
  （[Argon2id 参考文档](https://cryptography.io/en/latest/hazmat/primitives/key-derivation-functions/#argon2id)
  要求 16 字节以上的随机 salt）。第一次启动会把 salt 以 base64 编码写入
  `data/.secret_key_salt`（权限 `0600`）；API 与 worker 共用它，每次启动都会
  从相同的口令与 salt 推导出相同的密钥。

需要备份的内容：PostgreSQL 只保存密文。默认路径请保存 `data/.secret_key`；
口令路径请一起保存口令与 `data/.secret_key_salt`。两者都放在同一组备份中，
但与数据库转储分开存放。salt 不是机密，但没有它就无法用口令重建密钥。salt
文件丢失时，启动会写入新的 salt 并记录警告，然后在改动任何机密之前先清点已
存储的机密。若至少存储了一个机密，且没有任何一个能用任何密钥解密，就说明 salt
已丢失：该次启动会删除自己刚写入的 salt 文件，并以指出口令与 salt 文件的错误
停止。由于新的 salt 已被删除，每次重启（Compose 会自动重启服务）都会以同样
方式停止，直到恢复原来的 `data/.secret_key_salt`、更正口令，或清除已存储的密钥为止
（见下方“若 salt 永久丢失”）。API 与 worker
会依次做出这个判断，因此两者都不会在对方已删除的 salt 上继续运行。若部分机密
可以解密、部分不行（例如以较早的 `APSOR_SECRET_KEY` 保存的行），启动会继续：
旧密钥的行会被轮换，其余保持不动，只以 ERROR 记录其数量；请重新输入那些密钥。

较早的版本以单次、无 salt 的 SHA-256 把口令转成密钥。在口令路径上，这把旧
密钥会留在 `MultiFernet` 中作为只用于解密的回退，因此旧密文与恢复的较旧备份
仍可解密。随后每次 API 与 worker 启动都会用 `MultiFernet.rotate` 改写每个
未使用 Argon2id 密钥的密文：四个提供商表在 root 的 `system_session` 中处理；
`mcp_server` 行则先由 `maintenance_session` 只列出所有者 id，再在各所有者
自己的 `user_session` 中处理。每次更新都是针对旧密文的比较并设置，因此不会
覆盖同时发生的变更，日志也只记录数量。已使用 Argon2id 密钥的行不会再被改动，
所以每行只会轮换一次。Fernet 密钥与密钥文件路径没有旧密钥，永远不需要轮换。

轮换是单向的：若要回退到较早的版本，请恢复升级前获取的数据库转储，或重新输入
提供商密钥。升级前获取的数据库转储仍保存旧的无 salt 密文；升级稳定后请淘汰
它们，若口令可能泄露，请更换口令（并按下方步骤清除后重新输入密钥）。

### 若 salt 永久丢失

salt 停止会挡下整个档案库，而不只是 AI 功能。无法恢复原来的
`data/.secret_key_salt` 时，请改为放弃已存储的密钥：没有它就无法解密这些
密钥。有意更换口令时也适用相同步骤，因为新的口令同样无法解密旧密钥。

1. 停止使用密钥的服务，让数据库继续运行：`docker compose stop api worker`。
2. 以数据库所有者登录（随附的 Compose 文件中为 `apsor`）清除每个已存储的
   密钥。该登录是超级用户（或具有 BYPASSRLS），这些启用 FORCE ROW LEVEL
   SECURITY 的表需要如此；仅是所有者的话，更新不会影响任何行：

   ```bash
   docker compose exec -T db psql -U apsor -d apsor_archive <<'SQL'
   UPDATE chat_provider_config SET api_key_ciphertext = NULL, api_key_hint = NULL;
   UPDATE embedding_provider_config SET api_key_ciphertext = NULL, api_key_hint = NULL;
   UPDATE web_search_provider_config SET api_key_ciphertext = NULL, api_key_hint = NULL;
   UPDATE web_fetch_provider_config SET api_key_ciphertext = NULL, api_key_hint = NULL;
   UPDATE mcp_server SET headers_encrypted = NULL, key_hint = NULL;
   DELETE FROM connector_oauth_state;
   DELETE FROM connector_oauth_client;
   UPDATE connector_connection SET refresh_token_encrypted = NULL, status = 'revoked',
     last_error_code = 'google_token_revoked';
   SQL
   ```

3. 正常启动（`docker compose up -d`）。没有已存储的密钥后，启动会写入新的
   salt 并继续。
4. root 在设置中重新输入提供商与端点密钥，各账户重新输入自己 MCP 服务器的
   标头。root 重新设置 Google 客户端，各账户重新关联 Google。
