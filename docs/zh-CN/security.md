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
- **故事记忆是文件共享之外唯一的共享读取。** 图书馆员的中央故事以全局行
  存放在 `memory` 表中（`subject = 'story'`、`user_id IS NULL`）。
  `memory_story_read`、`chunk_story_read` 与 `chunk_ngram_story_read` 让每个
  已登录的账号都能 SELECT 恰好这些没有所有者的行（以及它们的分块与字符
  组）；`*_story_root_write` 只允许 root 事务新增、更新或删除它们。任何有所有者
  的行（`user` 或 `agent` 记忆及其分块）都不会对其他账号可见，档案查询也仍会
  过滤所有者与种类。用户与 Agent 都无法更改故事记忆（`story_memory_read_only`）。
- **伙伴管理是明文规定的例外。** 在 `/api/v1/admin/companions` 下，root
  的请求会另外设置事务范围内的 `app.admin_scope = 'companion'`。数据库策略
  因此允许 root 跨账号读取与管理伙伴相关数据：伙伴选择与策略、故事进度
  （羁绊）、root 的人格覆盖设置、生活故事任务，以及
  **生活故事的全文**——这些故事取材自该账号自己的记忆。此范围永远不会触及
  档案馆本身（`file`、`memory`、`chunk`、对话），除 root 之外的角色一律拒绝，
  在模拟会话中也不适用。每次阅读生活故事全文、每次对账号伙伴的更改，
  都会追加到 `companion_admin_access_log`（root 只能新增与读取，任何人都
  无法修改或删除），而故事列表永远不含正文。账号的伙伴页面会明确告知
  管理员可以阅读这些故事。
- **只读共享是唯一由所有者授予的例外。** 所有者可以把一个文件或一个文件夹
  与另一个账号共享（`file_share`）。接收者可以列出发给自己的共享记录；而只有
  在专用的“与我共享”服务中——它只在自己的读取前后设置事务范围内的
  `app.share_scope = 'recipient'`——仅限 SELECT 的 `file_share_read` /
  `folder_share_read` 策略才会在共享文件（或共享文件夹及其下所有内容）仍为
  当前版本且未删除时开放读取。所有者档案馆的其他部分（其他文件、chunk、
  嵌入向量、记忆、摘要、缩略图、对话）都没有共享策略，因此搜索、时间线、关联
  记忆与 Agent 永远看不到共享的数据行；服务也会在 SQL 中重复检查所有者与子树
  边界。接收者永远无法更新、锁定、移动或删除所有者的数据行；撤销共享（或删除
  项目、停用所有者）会在下一次请求时结束访问，且接收者只会看到相对于共享
  文件夹的路径。共享对象搜索只返回调用者以外的启用中账号，只含 id、用户名与
  显示名称，至少需要两个字符，每页最多 20 条。
- **MCP 服务器是各账号私有的资源。** 每个账号的远程 MCP 服务器
  （`mcp_server`、`mcp_server_tool`）在 RLS 下只有所有者可见，标头值以与供应商
  密钥相同的加密方式存储，只会以标头名称与简短提示返回。这是“不提供每位用户
  各自的供应商密钥”的唯一一项经所有者批准的例外：这些密钥属于该账号自己选择的
  服务，绝不与其他账号共享，也绝不会用于档案库本身的模型。本档案库绝不安装或运行
  MCP 软件包，只接受远程 Streamable HTTP 服务器。对外连接会在 DNS 解析时检查并
  固定地址：环回、私有、链路本地、运营商级 NAT、元数据地址，以及它们的 IPv4
  映射、NAT64 或 6to4 形式都会被拒绝；TLS 仍以主机名验证，绝不跟随重定向，也会
  忽略 `HTTP(S)_PROXY` 环境变量。root 可以在全局的 `mcp_lan_host` 表（所有
  账号可读、只有 root 可写）中允许指定的家庭网络主机或私有网段；即使如此，环回、
  链路本地与元数据地址仍会被阻止。工具定义会计算哈希，更改过的工具在所有者
  再次批准前不会让模型看到。结果会被包装成不可信的第三方数据，二进制内容会被
  丢弃，链接绝不获取，服务器的说明也绝不会发送给模型。凡是所有者没有设为“允许”
  的工具，调用前都会等待批准并显示每个参数。残余风险：所有者信任的 MCP 服务器
  仍可能返回误导性的文字，而被允许的只读工具仍会收到模型选择的任何参数；在意时
  请把工具设为“询问”或“关闭”。
- **RLS 是应用边界，而不是主机边界。** 部署登录是用于迁移和维护的
  PostgreSQL 超级用户；应用会为请求事务切换到 `apsor_app`。任何
  本地操作系统用户、数据库/缓存网络上的任何容器，或任何能读取
  `.secrets/`/`.env` 的人，都可以绕过 API 和 RLS。请保持主机可信，
  把数据库和缓存绑定到 localhost 或内部网络，使用不同的主机账户，
  为任何共享主机设置强数据库/缓存密码，并在暴露后轮换凭据。未来的
  加固步骤是专用的非超级用户运行时登录加上单独的维护凭据。
- 生产 Compose 文件不发布任何主机端口；Cloudflare Tunnel 连接到 Caddy，
  Caddy 再连接到 API。登录限流在内存中，因此是单进程的；请运行一个
  API 进程，或在横向扩展前把限流迁移到 Valkey。
- 路径会拒绝遍历段、反斜杠、控制字符和过长的值。上传限制为 10 MB，
  并受扩展名允许列表限制。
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
  不会被放进框架，文件库卡片和缩略图只以文本显示 HTML 与 SVG。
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
