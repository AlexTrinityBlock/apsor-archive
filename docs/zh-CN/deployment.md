# 部署

[English](../deployment.md) · [繁體中文](../zh-TW/deployment.md) · **简体中文**

## 快速开始

Apsor Archive 用 Docker Compose 在一台机器上运行。你需要
[Docker](https://docs.docker.com/get-docker/)（含 `docker compose` 命令），以及
大约 4 GB 的可用内存。你可以用下列两种方式之一访问它：

- **只在家里用**：从家庭网络里的电脑和手机打开。不需要域名，也不需要其他外部
  账户。请见[家庭网络](#家庭网络不使用-tunnel)。
- **从任何地方用**：通过 Cloudflare Tunnel 放到互联网上。路由器保持关闭，
  不需要设置端口转发。请见 [Cloudflare Tunnel](#cloudflare-tunnel)。

两种方式的开头步骤都一样：

1. 下载代码并运行设置向导。它会问你几个问题，然后替你写好设置和机密文件。

   ```bash
   git clone https://github.com/AlexTrinityBlock/apsor-archive.git
   cd apsor-archive
   ./start.sh setup        # or: make setup
   ```

2. 创建数据文件夹，并把它交给容器用户：

   ```bash
   mkdir -p data && sudo chown -R 10001:10001 data
   ```

3. 启动。在家使用：

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build
   ```

   使用 Cloudflare Tunnel：

   ```bash
   docker compose up -d --build
   ```

4. 显示第一个 root 密码，在浏览器中打开地址，并以 `root` 登录。你会立即设置
   新密码。之后由 root 从 **账户** 添加其他人，并从 **设置** 添加 AI 提供商。

   ```bash
   docker compose exec api apsor-archive show-initial-root-password
   ```

   详细说明以及遗失 root 密码时的重置方式，请见 [Root 账户](#root-账户)。

### 设置向导做了什么

整个栈是 **Caddy → API + 摄取 worker**，并在私有的 Compose 网络上运行
PostgreSQL、Valkey、RabbitMQ，以及（默认）随附的 RustFS 对象存储。使用 Tunnel
时，`cloudflared` 位于 Caddy 前方，不发布任何主机端口；家庭网络覆盖文件只发布
Caddy 的 8080 端口。

向导会询问公开主机名、存储后端（默认为随附的 **RustFS**，也可选 Cloudflare R2、
任何 S3 兼容端点或本地磁盘）、会话时长、可选的 DeepSeek 密钥，以及 Cloudflare
Tunnel 令牌。它会写出非机密的 `.env`，生成 RustFS 与 RabbitMQ 凭据，把粘贴的
密钥存入 `.secrets/*.env` 与 `secrets/*.txt` 且不回显，除非你确认覆盖，否则保留
任何现有文件，并打印容器读取机密文件所需的 `sudo chgrp` 命令。
`./setup.sh --defaults` 以非交互方式运行同一流程（生产环境搭配 RustFS）；加上
`--dev` 则写出开发用的 `.env`。

使用 Tunnel 时，把 Cloudflare Tunnel 的公开主机指向 **HTTP `caddy:80`**，然后打开
`https://$APSOR_PUBLIC_HOST`。请把 `APSOR_PUBLIC_HOST` 放进 `.env`，重启后
才能保留主机匹配设置。首次启动时会以随机密码创建 `root` 账户（见
[Root 账户](#root-账户)）。root 随后可以从
**账户** 创建普通账户；每个新账户会收到一次性临时密码，并必须在首次登录时
更改。新账户还会继承部署的主要聊天端点与模型，因此聊天和后台 AI 可立即
使用；如果部署没有活动的聊天端点，账户会保持未分配，root 必须先分配。
PostgreSQL 使用命名卷；本地原始字节和生成的密钥文件位于宿主机的 `./data`
目录下。原始文件字节会写入向导所选的后端；请见
[对象存储](#对象存储rustfsr2s3-或本地)。

> 注意：`./data` 会以绑定挂载方式挂入容器，容器进程以 uid `10001`
> 运行。请在首次启动前创建该目录并修正其所有者，否则上传和
> 原始字节写入会失败。如果宿主用户已经是 uid `10001`，可以跳过
> `sudo chown`。

`postgres-data` 卷被固定为显式的物理名称：
`docker-compose.yml` 使用 `apsor-archive_postgres-data`，
`docker-compose.dev.yml` 使用 `apsor-archive-dev_postgres-data`，
因此 Compose 项目重命名不会让数据库成为孤儿。在此次重命名之前
创建的栈使用了不同的物理卷名，因此启动前请把那个卷的内容复制到
新卷（或在本地 Compose 文件中保留旧名称）。否则 PostgreSQL 会
初始化一个空数据库。

`db` 服务由 `docker/postgres/Dockerfile` 构建：使用相同的 `postgres:17-alpine`
基础镜像，并编入 pgvector 扩展（固定版本并校验校验和）。嵌入以 pgvector
`vector` 存储，第一个需要它的迁移会以 `apsor` 超级用户执行
`CREATE EXTENSION vector`。由于基础镜像和主版本不变，现有的 `postgres-data`
卷会照常启动。要把现有安装换到此镜像，请先备份，然后在应用执行迁移之前，
只重新构建并重建数据库容器：

```bash
docker compose exec db pg_dump -U apsor -Fc apsor_archive > apsor-archive.dump
docker compose build db
docker compose up -d --no-deps db
docker compose up -d --build
```

API 会在启动时用一个迁移转换已存储的嵌入，完成后才开始服务请求：每个分块约
2.3 毫秒，40,000 个分块约 90 秒。

Docker 构建会在前端阶段从 `frontend/` 编译前端，因此修改前端代码后
直接运行 `docker compose up --build` 即可，不需要手动构建。只有想在本机
预览时才需要运行 `cd frontend && bun run build`。

要启用 AI 回答和 AI 摘要：

```bash
mkdir -p .secrets
printf 'APSOR_DEEPSEEK_API_KEY=sk-your-key\n' > .secrets/deepseek.env
chmod 755 .secrets
sudo chgrp 10001 .secrets/deepseek.env
chmod 640 .secrets/deepseek.env
docker compose up -d --build
```

Compose 文件以只读方式挂载 `.secrets/`。应用自己读取该 env 文件，
因此密钥永远不会成为容器环境变量，也不会出现在
`docker compose config` 中。API 容器以 uid `10001` 运行，因此该文件必须能被
这个 uid 读取：组 `10001` 搭配权限 `640`，或在单用户主机上使用 `644`。密钥被
gitignore，API 也从不返回它。
没有密钥时，摘要会回退到确定性的抽取式形式，图像上传使用
文件名说明文字，Agent 消息返回 `503 agent_not_configured`。

### 对象存储（RustFS、R2、S3 或本地）

`APSOR_STORAGE_BACKEND` 为新原始字节选择默认后端。设置向导会设置它；除了
`local` 之外，所有选项都使用同一个 S3 兼容适配器。

| 值 | 字节写入位置 | 凭据 |
|---|---|---|
| `rustfs` | 随附的 RustFS 服务（以 `COMPOSE_PROFILES=rustfs` 启动）。新安装的默认值。 | 由向导生成到 `.secrets/s3.env` 与 `secrets/rustfs_*_key.txt` |
| `r2` | 私有的 Cloudflare R2 存储桶 | `.secrets/r2.env` |
| `s3` | 任何 S3 兼容端点（AWS S3、MinIO、另一个 RustFS） | `.secrets/s3.env` |
| `local` | `APSOR_DATA_DIR`；开发和测试的默认值 | 无 |
| `auto` | `.secrets/r2.env` 完整时用 R2，否则用 S3，再否则用本地 | — |

`rustfs` 是 `s3` 的别名。未设置 `APSOR_STORAGE_BACKEND` 时，生产 Compose 文件会
使用 `auto`，因此现有的 R2 部署无需修改 `.env` 就会继续写入 R2。每一行都会记录
保存其字节的后端（`local`、`r2` 或 `s3`），而设置完整的每个后端都保持可读，
因此分阶段迁移可以提供混合档案。

非机密设置放在 `.env`：

- R2：`APSOR_R2_ENDPOINT_URL`（`https://<account-id>.r2.cloudflarestorage.com`，
  没有默认值）、`APSOR_R2_BUCKET`（`apsor-archive`）、`APSOR_R2_REGION`
  （`auto`）、`APSOR_R2_PREFIX`。
- S3／RustFS：`APSOR_S3_ENDPOINT_URL`（Compose 默认 `http://rustfs:9000`）、
  `APSOR_S3_BUCKET`（`apsor-archive`）、`APSOR_S3_REGION`（`us-east-1`）、
  `APSOR_S3_PREFIX`、`APSOR_S3_ADDRESSING_STYLE`（`path` 或 `virtual`），以及
  `APSOR_S3_CREATE_BUCKET`（首次写入时创建缺失的存储桶；随附的 RustFS 需要它）。

访问密钥绝不放进 `.env` 或容器环境变量。Compose 以只读方式挂载 `.secrets/`，
由应用自己读取 `r2.env`／`s3.env`；RustFS 容器则以 Docker secrets 读取自己的
密钥对。它们都以 uid `10001` 运行，因此这些文件需要组 `10001` 与权限 `640`
（向导会打印 `sudo chgrp` 命令）。存储桶保持私有：没有预签名 URL，没有公开
访问，也不对 `files/` 设置生命周期过期。`data/.secret_key` 是 Fernet 主密钥，
始终留在本地；请与 PostgreSQL 分开备份。若 `APSOR_SECRET_KEY` 是口令，请备份口令与
salt 文件 `data/.secret_key_salt`。请把 `apsor-archive_rustfs-data` 卷
（或外部存储桶）与数据库一起备份为同一组备份。

要把现有档案从本地磁盘迁移到 R2，请停止 API 和 worker，并在
`backend/` 下运行存储 CLI：

```bash
uv run python -m script.migrate_storage_to_r2 --dry-run
uv run python -m script.migrate_storage_to_r2 --copy
uv run python -m script.migrate_storage_to_r2 --verify
# only after a verified backup and rollback window
uv run python -m script.migrate_storage_to_r2 --delete-local
```

`--copy` 会先上传并校验大小和 SHA-256，然后把匹配的 `file` 行和
可重试的 `file_ingest_job` 行标记为 `storage_backend='r2'`。请把
PostgreSQL 转储、数据目录备份和 R2 存储桶内容作为一个备份集一起
保存。使用版本控制或对象同步任务备份存储桶；纸篓里的文件在被永久删除
前会保留其对象。

### Cloudflare Tunnel

生产 Compose 栈已包含 `cloudflared`、Caddy 和 API。请在 Cloudflare
仪表板添加一个公开主机：

- **Service type**：`HTTP`
- **URL**：`caddy:80`

`cloudflared` 主动向外连接，因此不需要路由器端口转发。Caddy 只服务
`APSOR_PUBLIC_HOST` 指定的主机，并对其他所有主机返回 `404`；不要把第二个
公网主机名加入 tunnel 入口。令牌权限见 `secrets/README.md`，完整的英文
部署、备份、安全与疑难解答指南见
[`docs/cloudflare-tunnel.md`](../../docs/cloudflare-tunnel.md)。

### 家庭网络（不使用 Tunnel）

想在自己的电脑或家庭网络上试用时，可以跳过 Tunnel，让 Caddy 直接开放 8080 端口：

```bash
./start.sh setup                     # 选择 "production"；Tunnel 令牌留空即可
# 在 .env 中把 APSOR_PUBLIC_HOST 设为你在浏览器里输入的名称，
# 例如：APSOR_PUBLIC_HOST=localhost
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build
```

然后打开 `http://localhost:8080`（或 `http://<该名称>:8080`）。覆盖文件
`docker-compose.local.yml` 会关闭 Tunnel 连接器，并让登录 Cookie 在普通 HTTP 下也能工作。
想更换端口，在 `.env` 中设置 `APSOR_LOCAL_PORT`。它还会让 Caddy 不信任任何转发标头，
因此登录限流看到的是每个浏览器自己的地址，网络上也没有人能冒用别人的地址。
凡是会从互联网访问的部署，都请改用 Cloudflare Tunnel。

### Root 账户

首次启动时，如果还没有 root 账户，API 会创建一个名为 `root` 的账户并设置随机
密码，然后把该密码写入 `./data/initial-root-password`（容器内为
`/data/initial-root-password`，权限 `0600`）。日志只写出文件位置，绝不写出
密码。用以下命令显示密码：

```bash
docker compose exec api apsor-archive show-initial-root-password
# 或在宿主机上：sudo cat data/initial-root-password
```

以 `root` 和该密码登录。系统会先要求你设置新密码，其他页面才会打开；root
一更改密码，该文件就会被删除。`APSOR_ROOT_USERNAME` 可为第一个 root 改用其他
名称；`APSOR_ROOT_AUTO_INIT=false` 会关闭自动创建，改由浏览器的设置表单要求
创建 root 账户。`docker compose exec api apsor-archive init-root` 会手动执行
同样的初始化并只打印一次密码；如果 root 已存在则会拒绝。

如果忘记了 root 密码，从宿主机重置：

```bash
docker compose exec api apsor-archive reset-root-password
```

该命令会在标准输出打印一次新的随机密码（状态信息写到标准错误，且不会进入任何
日志），要求下次登录时更改密码，让 root 在所有浏览器中登出，结束 root 发起的
所有模拟会话，并在 root 被停用时重新启用。加上 `--username <名称>` 可同时为
root 改名。若要自行指定密码，请使用 `--password-stdin`（在终端上会询问两次，
或从管道读取一行）；自定义密码至少需要 10 个字符，且不会被要求更改。运行
`apsor-archive reset-root-password --help` 可查看完整选项。登录失败次数会按
浏览器地址和用户名在 Valkey 中限流（见[安全](security.md)）；锁定会在五分钟的
登录时间窗结束后解除。由于时间窗按地址分开计算，陌生人从其他地址造成的失败
永远不会把你锁在门外。

如果要在时间窗结束前解除登录锁定，请从 Valkey 删除限流键（这只会移除所有限流
时间窗，不影响其他数据）。删除在 Valkey 内部执行，因此键名中的恶意用户名无法
让它失败：

```bash
docker compose exec cache valkey-cli EVAL "for _,k in ipairs(redis.call('KEYS',ARGV[1])) do redis.call('DEL',k) end return 1" 0 'apsor:login-throttle*'
```

如果尝试发生时 Valkey 正好停机，时间窗会改存在 API 进程中；运行
`docker compose restart api` 即可清除。

### 内存上限

`docker-compose.yml` 将摄取用的 `worker` 限制在 2 GB（`mem_limit: 2g`），
让单个恶意或超大的上传无法耗尽整台机器的内存；RabbitMQ 和 RustFS 也各有
较小的上限。若 worker 在读取非常大的文档时重新启动，请在 `docker-compose.yml`
中调高这个值，再运行一次启动命令。

Valkey `cache` 最多使用 256 MB（`--maxmemory 256mb`），满了就淘汰最久未使用
的键（`allkeys-lru`）。除了搜索结果，它也保存馆员查看 SVG 文件时绘制的图
（每张保留一小时，超过 1.5 MB 的不保存），因此被淘汰的条目只是需要重新绘制。
在内存很小的机器上可以调低这个值；缓存是空的，档案库照样正常运行。

### 连接池（PgBouncer，可选）

不使用时，API 与 worker 各自保有一个小的 PostgreSQL 连接池，远低于数据库 50 个
连接的上限。如果你运行更多进程或接近这个上限，可以启用事务模式（transaction mode）
的 PgBouncer：它让所有客户端共用少数几个服务器连接，每个只在一个事务期间被占用。

1. 从数据库已存储的密码密文生成 PgBouncer 的用户列表。这个文件不含明文密码，
   也不会进入 git：

   ```bash
   docker compose exec -T db psql -U apsor -d apsor_archive -Atc \
     "SELECT format('\"%s\" \"%s\"', rolname, rolpassword) FROM pg_authid WHERE rolname = 'apsor'" \
     > secrets/pgbouncer_userlist.txt
   chmod 644 secrets/pgbouncer_userlist.txt
   ```

   修改数据库密码后请再运行一次。
2. 在 `.env` 的 `COMPOSE_FILE` 中加上这个覆盖文件，放在你已使用的 embedding
   覆盖文件之后：

   ```bash
   COMPOSE_FILE=docker-compose.yml:docker-compose.pgbouncer.yml
   ```

3. 运行 `docker compose up -d`。`pgbouncer` 服务会启动，API 与 worker 会以两个
   数据库地址重新启动：
   - `APSOR_DATABASE_URL` 指向 `pgbouncer:6432`，用于所有常规工作。
   - `APSOR_DATABASE_DIRECT_URL` 指向 `db:5432`。启动时的数据库迁移与 HNSW
     搜索索引维护使用它，因为它们持有一把随单个连接存活的锁，而 PgBouncer 在
     事务模式下无法保留。运维脚本与 `alembic` 也使用它。它为空时（默认），
     直连地址就是 `APSOR_DATABASE_URL`，所以不使用 PgBouncer 时一切不变。

配置位于 `docker/pgbouncer/pgbouncer.ini`：`pool_mode = transaction`，最多
100 个客户端，最多 30 个服务器连接（`default_pool_size`，以
`max_db_connections` 为上限），在 50 个的上限下为直连与你自己的 `psql` 留出
空间。连接池必须覆盖 API 与 worker 同时可能持有的所有连接（各 15 个：`APSOR_DATABASE_POOL_SIZE` 加上 `APSOR_DATABASE_MAX_OVERFLOW`，见[单台主机的同时使用量](#单台主机的同时使用量)）：
一次搜索会在请求事务仍未结束时再打开四个会话，因此较小的连接池可能让每个服务器
连接都在等待另一个，直到 PgBouncer 两分钟后放弃。每多一个 API 或 worker 进程，
请把这两个值以及 PostgreSQL 的 `max_connections` 各加 15。API 与 worker 通过 PgBouncer 连接时，会关闭 psycopg 的自动预备语句
（prepared statement），因为下一条语句可能在另一个服务器连接上执行。要关闭
PgBouncer，请从 `COMPOSE_FILE` 中移除这个覆盖文件，再运行
`docker compose up -d --remove-orphans`。

在 PgBouncer 后面运行的代码的规则（见 `backend/AGENTS.md`）：所有数据库状态
都只在事务内有效。使用 `SET LOCAL` 与 `set_config(..., true)`，绝不使用普通的
`SET` 或 `set_config(..., false)`；使用 `pg_advisory_xact_lock`，绝不使用
`pg_advisory_lock`；不使用 `LISTEN`、临时表或 `WITH HOLD` 游标。PgBouncer
会把服务器连接原样交给下一个客户端，因此任何会话级别的设置，尤其是 RLS 角色，
都会泄漏到另一个账号的事务中。确实需要单个会话的工作使用直连引擎
（`Database.direct_engine`）。

### 单台主机的同时使用量

一台主机运行一个 API 进程与一个 worker。能同时使用的人数由三件事决定，通常按这个顺序：

1. **模型供应商。** 一轮对话大部分时间都在等模型，供应商的速率限制与速度，通常比主机更早限制同时进行的对话数。
2. **CPU。** API 是一个进程、一个事件循环：组装每一轮的上下文、流式输出回复、搜索都共用它。
3. **数据库连接。** 每个进程有自己的连接池：保持 5 个打开，负载高时最多再多开 10 个（`APSOR_DATABASE_POOL_SIZE`、`APSOR_DATABASE_MAX_OVERFLOW`）。一个请求一次只拿一个连接，做一段短事务；对话流在等模型时不占用任何连接。所有连接都忙时，请求最多等 `APSOR_DATABASE_POOL_TIMEOUT_SECONDS`（30 秒）然后失败，日志中会出现 `QueuePool limit ... reached`。

在一台主机上实测，API 限用 2 个 CPU 核心、连接池用默认值，并以本地替代模型在 1.5 秒内流式输出 30 个 token、不调用工具：

| 负载 | 结果（中位数） |
|---|---|
| 16 人不间断地列出对话 | 没有失败；每次 0.47 秒（p95 0.95 秒） |
| 64 人不间断地列出对话 | 没有失败；每次 1.7 秒（p95 3.2 秒） |
| 10 个对话在同一秒发送 | 全部完成；2.7 秒出现第一个字，4.3 秒完成 |
| 30 个对话在同一秒发送 | 全部完成；4.9 秒出现第一个字，6.3 秒完成 |
| 60 个对话在同一秒发送 | 全部完成；10.7 秒出现第一个字，14.2 秒完成 |

这些峰值远高于一个家庭的使用量：很少有人在同一秒按下发送。超过大约 30 个同时进行的对话后，决定速度的是 CPU 而不是连接池；连接池加倍（10 与 20）时对话时间相同。实际的一轮对话还会调用工具，每次工具调用在自己的短暂工作期间占用一个连接（搜索运行时会再多开几个），所以除非日志中出现连接池超时，否则请保持默认值。

**调整连接池大小。** API 与 worker 同时可能持有的所有连接，都必须在数据库的上限内：

- 不使用 PgBouncer：（连接池大小 + 额外连接）× 2 个进程 = 30，低于 PostgreSQL 的 `max_connections` 50，为迁移与你自己的 `psql` 留出空间。
- 使用 PgBouncer：它的 30 个服务器连接必须覆盖两个进程的连接池（见上文）。如果调大连接池设置，请把 `docker/pgbouncer/pgbouncer.ini` 的 `default_pool_size` 与 `max_db_connections`，以及 `docker-compose.yml` 中 PostgreSQL 的 `max_connections`，加上相同的数量。
- 较短的 `APSOR_DATABASE_POOL_TIMEOUT_SECONDS` 会让过载的请求更早失败，而不是一直等待。

### 更新

请先备份（见英文指南的 [Backups](../cloudflare-tunnel.md#7-backups)）。然后拉取新
代码，并运行你安装时用的同一条启动命令。Compose 会重新构建镜像，API 启动时会
自动应用数据库变更：

```bash
git pull
docker compose up -d --build
# 在家使用时：docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build
```

想停止所有服务并保留数据，运行 `docker compose down`（在家使用时，加上同样的两个
`-f` 选项）。千万不要加 `-v`：它会删除数据库卷。
