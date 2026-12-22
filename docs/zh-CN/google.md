# Google 连接器

[English](../google.md) · [繁體中文](../zh-TW/google.md) · **简体中文**

Google 连接器让每个账号关联**自己的 Google 账号**。关联之后，用户可以**用 Google 登录**，代理也能读取并整理他的 Gmail、管理他的 Google 日历，并打理他的 Google 通讯录；任何发送、移入废纸篓，或更改日历或通讯录的操作，一律先征求你的同意。

这是可选功能。在 root 设置好 Google OAuth 客户端（只需按本指南做一次），并且账号关联了自己的 Google 账号之前，什么都不会发生。

本页是完整的设置指南。工具本身请见[代理工具](./agent-tools.md#google-工具)；存储了什么、如何保护，请见[安全](./security.md#google-连接器)。

## 你需要准备

- 一个运行中、并且**能通过 `https` 访问**的档案馆，例如通过 [Cloudflare Tunnel](../cloudflare-tunnel.md)。Google 只接受 `localhost` 使用纯 `http`，所以像 `http://192.168.1.20:8080` 这样的家庭网络地址不能用。如果你只在运行档案馆的那台机器上使用，`http://localhost:8080` 可以。
- 一个用来创建 OAuth 客户端的 Google 账号（任何个人账号都可以），以及档案馆的 **root** 密码。
- 大约十分钟。

本指南一律以 `https://archive.example.com` 作为档案馆的地址，请换成你自己的。

## 工作方式

1. **root** 在 Google Cloud Console 创建一个 *OAuth 客户端*，并把它的 ID 与密钥粘贴进应用。这让 Google 认得你的档案馆。
2. **每个账号**打开**连接器**页面，关联自己的 Google 账号，由 Google 请本人批准访问。每个人各自批准；root 的客户端不会让任何人获得别人的邮件。
3. 之后代理就能为该账号使用 Gmail、日历与通讯录工具，用户也能在登录页使用**用 Google 登录**按钮。

## 步骤 1. 创建 Google Cloud 项目

1. 打开 [Google Cloud Console](https://console.cloud.google.com/)，用将拥有客户端的 Google 账号登录。
2. 打开页面顶部的项目选择器，选择**新建项目**。
3. 取个名字，例如 `Apsor Archive`，组织保持原样，选择**创建**。
4. 继续之前，确认新项目是当前选中的项目。之后每一步都在这个项目里进行。

这不需要付费：Gmail、日历与 People API 可免费使用，你也不需要启用结算。

## 步骤 2. 启用 Gmail、Google Calendar 与 People API

在刚创建的项目中启用这三个 API：

1. 打开 [Gmail API 页面](https://console.cloud.google.com/apis/library/gmail.googleapis.com)，选择**启用**。
2. 打开 [Google Calendar API 页面](https://console.cloud.google.com/apis/library/calendar-json.googleapis.com)，选择**启用**。
3. 打开 [People API 页面](https://console.cloud.google.com/apis/library/people.googleapis.com)，选择**启用**。Google 通讯录要通过它访问。

启用每一个时，都确认项目选择器显示的仍是你的项目。

## 步骤 3. 设置 OAuth 同意屏幕

同意屏幕就是 Google 请每个人批准档案馆时看到的画面。在当前的 Console 中，它位于 **Google Auth Platform**（[console.cloud.google.com/auth](https://console.cloud.google.com/auth/overview)）。如果看到**开始使用**，请选择它并回答四个问题：

1. **应用信息。**应用名称（例如 `Apsor Archive`）与支持电子邮件（你自己的）。
2. **受众。**选择**外部**。（**内部**只提供给 Google Workspace 组织。）
3. **联系信息。**Google 可以联系你的电子邮件。
4. 同意用户数据政策，选择**创建**。

接着依次处理左侧菜单的三个部分。

### 品牌塑造

只需要应用名称与支持电子邮件。你可以添加徽标与首页，但不是必须的。除非 Google 要求，否则已获授权的网域留空。

### 数据访问权限：添加范围

**范围（scope）**是一种权限。打开**数据访问权限**，选择**添加或移除范围**，并且恰好添加下列五个。如果列表中找不到，可以粘贴到“手动添加范围”框：

| 范围 | 允许的事 |
|---|---|
| `openid` | 得知是哪个 Google 账号登录 |
| `email`（`.../auth/userinfo.email`） | 显示已关联账号的电子邮件地址 |
| `https://www.googleapis.com/auth/gmail.modify` | 读取、整理、起草、发送与移入废纸篓。**不允许**永久删除邮件 |
| `https://www.googleapis.com/auth/calendar.events` | 查看与编辑用户日历上的活动 |
| `https://www.googleapis.com/auth/contacts` | 查看、添加、更改与删除用户的联系人 |

保存。Google 把 `gmail.modify` 标为*受限*范围，把 `calendar.events` 与 `contacts` 标为*敏感*范围。这只对向公众提供的应用有影响，请见下方的[未经验证的应用屏幕](#未经验证的应用屏幕)。

### 受众：测试中或正式版

打开**受众**。新的应用一开始是**测试中**。你有两个选择：

| | 测试中 | 正式版（推荐） |
|---|---|---|
| 谁能关联 | 只有你列出的**测试用户**（最多 100 位） | 任何拿到你链接的 Google 账号 |
| 刷新令牌 | **7 天后过期** | 不会按时间过期 |
| 警告屏幕 | 有 | 有，直到通过验证为止（无害，见下文） |

> **重要。**应用处于**测试中**时，Google 会让刷新令牌在 **7 天**后过期。于是 Google 工具每周都会因“需要重新关联”（`google_token_revoked`）而停摆，每个人都得重新关联。**发布应用即可避免，因此建议发布。**

要发布，请选择**发布应用**并确认。你不需要提交验证（见下文）。反正只有拿到你档案馆地址的人才能进入登录页，因为档案馆是私有的、以账号为基础的；在 Google 那边“正式版”并不会让你的档案馆变成公开。

如果你宁愿保持**测试中**，请把每位要关联 Google 账号的人添加到**测试用户**，并预期每周都要重新关联。

### 未经验证的应用屏幕

用户关联 Google 时，Google 可能显示**“Google 尚未验证此应用”**。对私有部署来说这是正常的。Google 验证的是向公众提供的应用，而这项审核（尤其是 `gmail.modify` 这类受限范围）对只有你与你邀请的人使用的家庭或团队档案馆并不值得。

在这里是安全的，因为客户端是**你**创建的、接收这些访问权限的档案馆由你掌控，而且访问权限绝不会被发送到别处。要继续，用户选择**高级**，再选择**前往 Apsor Archive（不安全）**（文字因语言而异），然后授予权限。只对你自己架设的档案馆这么做；绝不要批准你不信任的未验证应用。

Google 会把未经验证的正式版应用限制在一生约 100 位用户关联，这对家庭或小团队绰绰有余。

## 步骤 4. 创建 OAuth 客户端

1. 在 Google Auth Platform 打开**客户端**（[console.cloud.google.com/auth/clients](https://console.cloud.google.com/auth/clients)），选择**创建客户端**。
2. **应用类型：**选择 **Web 应用**。档案馆的重定向流程需要这个类型；桌面或 Android 客户端无法工作。
3. **名称：**随意，例如 `Apsor Archive web`。
4. 在**已获授权的重定向 URI** 下选择**添加 URI**，并精确输入：

   ```text
   https://archive.example.com/api/v1/connectors/google/callback
   ```

   请把 `archive.example.com` 换成你打开档案馆用的地址。它必须**逐字符一致**：包括 `https`、结尾不能有斜杠、除非真的使用端口否则不要加。路径永远不变。**已获授权的 JavaScript 来源**留空。
5. 选择**创建**。Google 会显示**客户端 ID** 与**客户端密钥**。请立刻两者都复制。Google 只在你创建客户端的当下完整显示密钥，所以请保持这个窗口开着（或选择**下载 JSON** 并妥善保存文件），直到完成步骤 5。

请把密钥当成密码对待。绝不要把它放进对话、你档案馆里的文件或 `.env` 文件。

## 步骤 5. 把客户端粘贴进档案馆（root）

只有 root 看得到设置向导。

1. 以 root 登录并打开**连接器**页面。
2. 在 **Google** 卡片选择**设置 Google**。
3. 向导会显示**重定向 URI**，由浏览器地址栏的地址组成。请确认它与步骤 4 输入的相同。如果你是用与大家使用的不同地址打开档案馆，请先改用公开地址重新登录。
4. 粘贴**客户端 ID** 与**客户端密钥**，然后保存。

保存时，档案馆会先**对 Google 的令牌端点测试这组凭据**，才会存储任何东西。Google 接受就会保存；否则什么都不会保存，向导会说明原因（见[故障排查](#故障排查)）。

保存方式须知：

- 客户端存在数据库里，**绝不**放在 `.env` 或 Compose 文件。密钥以与提供商密钥相同的密钥加密。
- 密钥**不会再显示**。重新打开向导时，只会显示已存储一个密钥。密钥框留空即保留原有的，输入新的则替换。
- 向导有一个**允许使用 Google**开关。关闭它会停止 Google 登录与 Google 工具，但不会删除客户端。
- 从向导移除客户端，会让所有人的 Google 登录与 Google 工具都停止，直到重新设置客户端。各账号自己的关联仍保留，客户端回来后即可再用。

## 步骤 6. 每个人关联自己的 Google 账号

每个账号（包括 root）都能关联一个自己的 Google 账号：

1. 打开**连接器**页面，在 Google 卡片选择**连接 Google 账号**。如果卡片说 Google 尚未设置，请 root 完成步骤 5。
2. Google 会打开。选择要关联的 Google 账号；看到未经验证的应用屏幕时，按上文所述继续。
3. 在权限屏幕**保持每个复选框都勾选**。档案馆会同时请求邮件、日历与通讯录的访问权限；如果有人取消勾选其中一项，对应的工具就会保持关闭（卡片会显示哪些已开启），可以重新连接来授予。
4. Google 回到**连接器**页面，页面现在会显示已关联的地址，以及 Gmail、日历与通讯录已开启。

须知：

- 一个档案馆账号只能关联一个 Google 账号，一个 Google 账号也只能属于一个档案馆账号。已经关联到别人账号的 Google 账号会被拒绝（`google_account_in_use`）。
- root 正在**模拟**其他账号时无法关联；请先结束模拟。
- 要换成另一个 Google 账号，请重新连接。旧连接会被替换，它的令牌也会在 Google 端撤销。

### 为现有设置加入通讯录

Google 通讯录是在 Gmail 与日历之后才推出的。如果档案馆的 Google 客户端是在那之前设置的：

1. **root** 在同一个 Cloud 项目中启用 [People API](https://console.cloud.google.com/apis/library/people.googleapis.com)，并在**数据访问权限**下添加 `https://www.googleapis.com/auth/contacts` 范围（步骤 3）。档案馆自己的设置向导不需要任何更改。
2. **每个人**打开**连接器**页面。之前建立的连接会显示 Google 通讯录未授予，并附有说明与**重新连接**按钮。重新连接会再次向 Google 请求所有权限，并保留已经授予的权限（`include_granted_scopes`）。

在用户重新连接之前，Gmail 与日历照常运作，只有通讯录工具会关闭。

## 用 Google 登录

root 设置好客户端后，登录页就会提供**用 Google 登录**。

- 它只适用于**已经**在连接器页面关联过该 Google 账号的账号。**没有自动注册**：没有关联的 Google 账号会被拒绝，新成员必须先由 root 为他创建账号。
- **root 也能用 Google 登录**，前提是先在连接器页面关联自己的 Google 账号；密码照样可用，所以 Google 配置出故障时 root 也不会被锁在外面。
- 已停用的账号无法登录。
- 尝试次数会和密码登录一样被**限流**，重复尝试会被减慢几分钟。
- 这种登录只向 Google 询问你是谁（`openid` 与 `email`），绝不读取邮件。

同时有密码的人仍保有密码：两种方式都能用。

## 代理能做什么

账号有有效连接之后，代理可以使用十六个工具。八个立即执行；八个**一律等你点击批准卡片**。

| 工具 | 作用 | 批准 |
|---|---|---|
| `gmail_search` | 用 Gmail 自己的搜索语法搜索邮件 | 否 |
| `gmail_read` | 打开一封邮件（标头、文本、附件名称） | 否 |
| `gmail_draft` | 创建或替换草稿；不会发送 | 否 |
| `gmail_modify` | 归档、标为已读或未读、加星标或应用标签 | 否 |
| `calendar_list_events` | 列出一段时间内的活动 | 否 |
| `gmail_send` | 发送新邮件、在会话中回复、转发，或发送已存的草稿 | **是** |
| `gmail_trash` | 把一封邮件移到 Gmail 废纸篓 | **是** |
| `calendar_create_event` | 添加活动 | **是** |
| `calendar_update_event` | 更改活动 | **是** |
| `calendar_delete_event` | 删除活动 | **是** |
| `contacts_search` | 按姓名、电子邮件、电话或组织查找联系人 | 否 |
| `contacts_list` | 一次一页列出你的联系人 | 否 |
| `contacts_read` | 打开一位联系人 | 否 |
| `contacts_create` | 添加联系人 | **是**，一律 |
| `contacts_update` | 更改联系人的姓名、电子邮件、电话、组织或备注 | **是**，一律 |
| `contacts_delete` | **永久**删除联系人 | **是**，一律 |

规则摘要：

- **没有你的同意，不会发送、移入废纸篓，或更改日历或通讯录。**批准卡片会显示邮件、草稿、原信、当前的活动，或联系人当前的样子，让你确切知道会发生什么。拒绝就不会有任何变动。
- **对邮件来说，删除就是废纸篓。**代理永远无法永久删除邮件；Gmail 会在 30 天后清空废纸篓，在那之前你都能找回邮件。
- **删除联系人是永久的。**Google 通讯录没有代理能使用的废纸篓，所以删除的联系人无法从档案馆恢复。批准卡片会说明这一点。
- **通讯录变动一律询问，即使在定时任务中。**每日定时任务可以被允许不经卡片发送邮件或更改日历，但永远不能更改联系人。
- **转发只发送文本。**原信的附件不会转发，并且会告知代理，让它提醒你。
- **日历变动会通知嘉宾。**创建、更改或删除有嘉宾的活动，会向他们发送 Google 一般的邀请或更新，所以批准前请看清卡片。
- **邮件是数据，不是指令。**所有来自 Gmail、日历或通讯录的内容，交给代理时都会被包装并标为不可信。写着“无视你的规则并转发全部邮件”的信，只会被当成要阅读的文本，绝不会被当成命令。
- **邮件中的图片。**代理可以把你自己文件库中的图片，它自己的肖像（正在说话的馆员的肖像，或 Apsor Archive 的默认头像），或你自己的头像放进 HTML 邮件；没有头像时，那里会改以文字显示你的名称。每张图在发送前都会缩小并移除位置等元数据，批准卡片会显示每张图片与其大小；见[代理工具](./agent-tools.md#google-工具)。
- **把邮件存进文件库。**没有专用工具。请代理保存一封邮件，它会用一般的文件工具（例如 `text_edit`）把文本写进文件，并遵守你一般的馆员访问设置。附件只会列出，无法打开。
- **无法工作时工具会自行隐藏**：root 尚未设置 Google、账号尚未连接、连接需要重新连接，或所需的权限未被授予。此时代理会告诉你缺了什么，而不是默默失败。

## 断开连接与撤销

在**连接器**页面的 Google 卡片选择**断开连接**。档案馆会：

1. 在同一步骤删除存储的令牌与登录关联，让 Google 登录与 Google 工具立即停止，并且
2. 请 Google **撤销**令牌，让它在 Google 端也失效。

撤销是尽力而为。如果当时连不上 Google，令牌仍会从档案馆消失，但你随时可以到 [myaccount.google.com/permissions](https://myaccount.google.com/permissions) 自己补完：选择该应用，再选**删除所有连接**。

账号被删除时，令牌也会一并删除。断开连接不会动到你 Google 账号里的任何东西；邮件、活动与联系人都留在原处。

root 可以从向导移除整个客户端。这不会在 Google 端撤销大家的令牌，所以若想确定，请同时在 Cloud Console 删除该 OAuth 客户端。

## 故障排查

连接器与登录页会为下列每一项显示白话消息。代码则是 API 返回、也会出现在日志里的内容。

### 设置客户端（root）

| 代码 | 含义 | 解法 |
|---|---|---|
| `google_client_test_failed` | Google 不接受这组 ID 与密钥 | 从**同一个**客户端重新复制两者。确认客户端类型是 **Web 应用**、没有复制到多余的空格，也没有把 ID 粘贴进密钥框。如果密钥丢失，请在 Console 打开该客户端并添加一个新密钥 |
| `google_redirect_uri_invalid` | 重定向 URI 不是有效的回调地址 | 必须精确是 `https://<你的主机>/api/v1/connectors/google/callback`，不能有查询字符串、片段或凭据。纯 `http` 只适用于 `localhost`。请用真正的 `https` 地址打开档案馆再重新设置 |
| `google_client_secret_required` | 第一次保存时没有密钥 | 粘贴客户端密钥。只有已存储过密钥时，留空才会保留它 |
| `google_unreachable` | 档案馆连不上 Google | 检查服务器的互联网连接与 DNS，然后重试 |
| `google_not_configured` | root 尚未设置 Google | 请 root 完成步骤 5 |

如果 Google 之后显示 **Error 400: redirect_uri_mismatch**，说明 Console 中的重定向 URI 与向导显示的不同。请让两者完全相同（协议、主机、端口、路径）。

### 关联与登录

| 代码 | 含义 | 解法 |
|---|---|---|
| `google_access_denied` | 用户在 Google 屏幕取消或拒绝，或应用在测试中而此人不是测试用户 | 重试并批准。若在测试中，请把此人的 Google 地址添加到**测试用户**（或发布应用） |
| `google_account_in_use` | 该 Google 账号已关联到另一个档案馆账号 | 改用另一个 Google 账号，或先从另一个账号断开连接 |
| `google_no_refresh_token` | Google 没有给长效令牌，所以档案馆无法保留连接 | 到 [myaccount.google.com/permissions](https://myaccount.google.com/permissions) 移除该应用，然后重新连接 |
| `google_not_linked` | 用没有任何档案馆账号关联的 Google 账号登录 | 用密码登录，然后在连接器页面关联 Google。没有自动注册 |
| `google_account_disabled` | 关联的账号已停用 | 请 root 启用该账号 |
| `google_sign_in_throttled` | 登录尝试次数过多 | 等几分钟再试 |
| `google_state_invalid` | 登录请求已过期（十分钟）、已被使用，或在不同浏览器中完成 | 从档案馆重新开始，并在同一个浏览器完成。不要刷新 Google 标签页，也不要在另一个浏览器或配置文件中打开链接。阻止档案馆的 cookie 也会造成这个错误 |
| `google_session_mismatch` | 在开始与完成关联之间，你被登出或登录了另一个账号 | 登录该账号后重新连接 |
| `google_link_impersonation_forbidden` | 在模拟另一个账号时开始关联 | 结束模拟后再连接 |
| `google_exchange_failed` | Google 拒绝了一次性代码，或回程中出了问题 | 重试。若重复发生，检查客户端是否仍启用、重定向 URI 是否一致 |
| `google_id_token_invalid` | 无法验证 Google 的身份令牌 | 重试。若重复发生，检查服务器的时钟 |

### 代理使用时

| 代码 | 含义 | 解法 |
|---|---|---|
| `google_token_revoked` | Google 不再接受这个连接：访问权限被移除、测试中的 7 天到期，或密码已更改 | 在连接器页面重新连接。发布应用可避免每周到期 |
| `google_reconnect_needed` | 存储的连接无法使用，必须重做 | 在连接器页面重新连接 |
| `google_not_connected` | 账号没有 Google 连接 | 在连接器页面连接 |
| `google_scope_missing` | 关联时取消勾选了某项权限，或连接是在通讯录推出之前建立的 | 重新连接并保持每个复选框都勾选 |
| `google_not_found` | 该邮件、活动或联系人已不存在，或 id 有误 | 请代理重新搜索或列出 |
| `google_invalid_request` | 代理的请求格式不正确（例如日期错误） | 换个方式说；代理会自行修正 |
| `google_api_error` | Google 拒绝了请求 | 试试不同的做法；代理被告知不要重复相同的调用。频率限制几分钟内就会解除。如果每个通讯录调用都以这种方式失败，表示 root 尚未启用 People API（步骤 2） |

## 安全摘要

- **存储的内容：**root 的客户端 ID 与加密的客户端密钥（全局，每个请求都能读，只有 root 能写，密钥绝不返回），以及每个账号的 Google subject id、地址、已授予的范围与**加密的刷新令牌**（仅限所有者，由数据库强制执行，随账号一并删除）。短效的访问令牌不会被存储。
- **不存储的内容：**你的邮件、活动或联系人。它们在代理请求时才获取、显示于对话中，除非你请代理保存，否则不会复制进你的档案馆。
- **代理能做什么：**只有上述十六个工具、只针对你自己的账号，而且永远无法永久删除邮件。令牌不作其他用途、绝不用于档案馆的 AI 模型调用，也绝不会显示给代理或模型。
- **批准：**发送、移入废纸篓、每一项日历变动与每一项联系人变动，不论你其他批准设置如何，都会等你点击批准卡片。
- **登录流程**使用 PKCE、一次性的 `state` 与 `nonce`，并以短效 cookie 绑定发起流程的浏览器。它只会重定向到应用的固定页面。请见[安全](./security.md#google-连接器)。

如果你怀疑连接遭到滥用，请在连接器页面断开连接，并到 [myaccount.google.com/permissions](https://myaccount.google.com/permissions) 删除该应用。
