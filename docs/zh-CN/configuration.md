# 配置

[English](../configuration.md) · [繁體中文](../zh-TW/configuration.md) · **简体中文**

### 在应用中配置提供商

设置页面是配置提供商的标准方式，且只有 root 账户能编辑全局注册表。它会写入
四张相互独立的能力表，因此一种能力永远不会覆盖另一种：

- **聊天** —— `chat_provider_config`：DeepSeek、Anthropic Claude、OpenAI
  （GPT）、Google Gemini、Mistral、Z.ai GLM、任何 OpenAI 兼容的聊天端点，或任何
  OpenAI 兼容服务器的 Responses API（提供商种类 `deepseek`、`anthropic`、`openai`、
  `gemini`、`mistral`、`zai`、`openai-compatible`、`openai-responses`；
  `openai-compatible` 调用各自必填的基础 URL 下的 `/chat/completions`，
  `openai-responses` 则调用 `/responses`；`openai`、`gemini`、`mistral` 和 `zai`
  种类默认使用 `https://api.openai.com/v1`、`https://generativelanguage.googleapis.com`、
  `https://api.mistral.ai` 和 `https://api.z.ai/api/paas/v4`；Z.ai 的中国大陆平台请设置
  `https://open.bigmodel.cn/api/paas/v4`）。`mistral` 使用官方 `mistralai` SDK，
  `zai` 使用官方 `zai-sdk`，因此它们的推理内容（Mistral 的 thinking 块、GLM 的
  `reasoning_content`）会实时显示在对话中。聊天行是账户所分配的 **AI 端点**。它的 `label`
  是必填的 **AI 端点名称**，凡是选择或显示该端点的地方都以它识别（提供商
  种类只是次要信息；空白标签会改用提供商 ID）。除了 **模型**，它还保存
  **推理力度**（空值表示省略该字段）和可选的 **模型版本** 备注（最多 64 个
  字符，例如日期快照或发行名称），只显示给 root，绝不发送给提供商。每个
  分配到该端点的账户都使用它的模型和力度。对服务器识别的模型，力度是文档
  所列值的下拉菜单（见下文 **推理力度**）；其他模型则是最多 32 个字符的
  自由文本。保存聊天端点前会先测试它（见下文 **端点保存测试**）。它有可选的
  `max_output_tokens` 上限（256–131,072；留空则发送模型本身的最大值，见下文
  **输出上限**），以及可选的 `supports_vision`
  覆盖（**图像输入**：自动、支持或不支持）。自动（`null`）让模型目录判断已知
  模型，未知模型只有在 Anthropic 端点上才被视为能看图；agent 的 `read_file`
  工具只在分配的模型能看图时才附上图像。
- **嵌入** —— `embedding_provider_config`：`hashing`（离线、较弱、不推荐）、`openai` 或
  `openai-compatible`。托管行（`openai`、`openai-compatible`）必须填写维度。多行可以组成一条链，但每个活动行都必须使用相同的
  模型和维度。没有任何活动的嵌入行时，启动会为内置的本地服务添加一行（见 **选择嵌入模型**）。
- **网页搜索** —— `web_search_provider_config`：Tavily、Exa 或 DeepSeek。
  多行可以同时处于活动状态，组成一条有序的链。
- **网页抓取** —— `web_fetch_provider_config`：Tavily `extract`、Exa
  `contents` 或 DeepSeek `fetch`。网页搜索和网页抓取被刻意分为不同的行，
  因此它们可以使用不同的提供商或不同的凭据。

每张表都存储从零开始的 `priority`，并对 `priority WHERE is_active` 设有部分
唯一索引。对嵌入、网页搜索和网页抓取而言，链中的第一行是主行，其余是备用；
只有在提供商或传输失败时才会前进到下一行，且所有行都失败后操作才失败。
聊天不同：每个账户的每个槽位被分配到一个确切的聊天行，调用只会故障转移到
该槽位明确设置的备用端点，永远不会转移到链中的其他行。嵌入备用必须与主行共享模型和维度，因为混合向量空间会损坏
每个所有者的索引。删除一行不会复用其身份 ID。

提供商行属于全局部署配置：只有 root 账户可以列出、编辑、测试或删除它们，
普通用户永远不会收到提供商机密或全局运行时设置。API 从不返回明文密钥：
浏览器只会收到诸如 `...14f8` 的提示。`APSOR_SECRET_KEY` 提供 Fernet 主密钥。
如果未设置，会在 `data/.secret_key`（Docker 中为 `/data/.secret_key`）创建
权限为 `0600` 的密钥文件，因此加密值能在重启后保留。`APSOR_SECRET_KEY` 若是
Fernet 密钥，会原样使用。其他任何值都视为口令，用 PyCA `cryptography` 的
Argon2id（64 MiB、3 次迭代、4 条 lane）加上随机 16 字节 salt 进行延展；salt
由第一次启动写入 `data/.secret_key_salt`（权限 `0600`）。相同的口令与 salt
文件总是得到相同的密钥，因此部署可以正常重启；请把 salt 文件与口令一起保存，
丢失 salt 文件会让已存储的密钥无法读取。较早的版本以单次、无 salt 的
SHA-256 推导口令密钥。这些密文仍可解密，而每次 API 与 worker 启动都会把剩下的
密文改用 Argon2id 密钥重新加密。详见[安全](security.md#提供商密钥加密)。`APSOR_TAVILY_API_KEY`
是两种网页能力可选的环境回退。Exa 密钥可以放在被 gitignore 的
`.secrets/exa.env` 中，名为 `EXA_API_KEY`（或 `APSOR_EXA_API_KEY`）；加密的
提供商行仍然优先。聊天所用的同一个 `APSOR_DEEPSEEK_API_KEY` 也是 DeepSeek
网页搜索和网页抓取提供商的环境回退，因此不需要单独的网页凭据。Anthropic
密钥可以放在 `.secrets/anthropic.env` 中，名为 `ANTHROPIC_API_KEY`（或
`APSOR_ANTHROPIC_API_KEY`）；端点行上的数据库密钥仍然优先。同样地，`openai`
端点的 OpenAI 密钥可以放在 `.secrets/openai.env` 中，名为 `OPENAI_API_KEY`
（或 `APSOR_OPENAI_API_KEY`）；`gemini` 端点的 Gemini 密钥可以放在
`.secrets/gemini.env` 中，名为 `GEMINI_API_KEY`（或 `APSOR_GEMINI_API_KEY`）；
`mistral` 端点的 Mistral 密钥可以放在 `.secrets/mistral.env` 中，名为
`MISTRAL_API_KEY`（或 `APSOR_MISTRAL_API_KEY`）；`zai` 端点的 Z.ai 密钥可以放在
`.secrets/zai.env` 中，名为 `ZAI_API_KEY`（或 `APSOR_ZAI_API_KEY`）。
`openai-compatible` 和 `openai-responses` 端点没有部署密钥，且需要基础 URL。
端点编辑器会为两者显示示例：`openai-compatible` 为本地服务器（vLLM 服务器
`http://192.168.1.20:8000/v1` 上的 `qwen3-32b`，或 Ollama 的
`http://localhost:11434/v1`）；`openai-responses` 则为服务器的 API 根地址，例如
`https://api.example.com/v1`。选择 `mistral` 或 `zai` 时，尚未手动输入的字段会自动
填入厂商名称、基础 URL、模型（`mistral-5-flash`、`glm-5.3-flash`）、文档所列的默认
推理强度，以及 GLM 的 131,072 令牌输出上限；`zai` 端点另外提供区域选择（国际版或
中国大陆），两者都附有前往厂商 API 密钥页面的链接。编辑器可以更改已有端点的种类，
已保存的密钥会保留。

聊天端点拥有其密钥，而不是账户。多个账户可以共享一个端点，轮换或清除该端点
的密钥会影响分配到它的每个账户。没有加密密钥的行可以使用提供商范围的环境
密钥作为行补充，但不存在每用户密钥，也不存在部署全局的聊天回退：未分配的
账户永远不会被另一个活动行或单独的环境密钥挽救。

嵌入、网页搜索和网页抓取的优先顺序为：**活动的数据库链 → 环境 → 内置
默认值**。就聊天而言，账户分配按 ID 选择端点行；提供商范围的环境密钥只能
补全该行。设置页面会标注每个提供商的来源并显示链的顺序。更改嵌入模型（在
设置页，或换用另一个 Compose 嵌入服务）会被 worker 察觉，它会自行重新嵌入
由其他模型写入的每个分块；见[向量搜索](#向量搜索精确或-hnsw)。分块重新嵌入
之前，向量搜索会跳过它，因为其他模型的向量永远不会与新模型的查询比较。
**重新嵌入文件库**（`POST /api/v1/settings/providers/embedding/reindex`）
仍可一次重新嵌入所有当前的分块。

提供商注册表 API：

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/api/v1/settings/providers` | 四个能力组、掩码提示、有序的链、重建索引建议 |
| `POST` | `/api/v1/settings/providers/{capability}` | 创建一个已保存的提供商；可选择将其追加到链中 |
| `PUT` | `/api/v1/settings/providers/{capability}/{provider_id}` | 替换一个已保存的提供商，不重新排序链 |
| `DELETE` | `/api/v1/settings/providers/{capability}/{provider_id}` | 删除一个已保存的提供商并填补链中的空缺 |
| `POST` | `/api/v1/settings/providers/{capability}/{provider_id}/activate` | 追加该行，或传入 `priority=0` 使其成为主行 |
| `POST` | `/api/v1/settings/providers/{capability}/{provider_id}/deactivate` | 从链中移除一行并填补空缺 |
| `POST` | `/api/v1/settings/providers/{capability}/deactivate` | 清空整条链；嵌入／网页回退到环境／默认值，聊天分配变为未启用 |
| `POST` | `/api/v1/settings/providers/{capability}/{provider_id}/test` | 发送一个小型提供商请求并测量延迟 |
| `POST` | `/api/v1/settings/providers/embedding/reindex` | 用活动提供商重新嵌入每个当前分块 |

`{capability}` 是 `chat`、`embedding`、`web_search` 或 `web_fetch` 之一。
注册表响应会在 `providers` 缓存范围下缓存 30 秒；每次提供商写入都会刷新该
范围。

当整条链都失败时，API 和 worker 会记录一条经过清理的 `provider_error_notice`
行，root 会在账户页面看到它。通知会在 15 分钟的窗口内按能力、操作和错误代码
去重；重复发生时 `count` 和 `last_seen_at` 会前进。这张表只保存提供商元数据，
绝不保存提示词或档案内容。root 可以列出通知、解决单条通知，或全部解决：

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/api/v1/system/provider-notices?status=open\|all&limit=50` | 未解决的通知与未解决数量 |
| `POST` | `/api/v1/system/provider-notices/{notice_id}/resolve` | 解决一条通知 |
| `POST` | `/api/v1/system/provider-notices/resolve-all` | 解决所有未解决的通知 |

### 选择嵌入模型

搜索需要嵌入模型。一次搜索会把你的问题转成向量，每个种类（含过往对话）各自找出最接近的段落
（默认 256 个，由 `APSOR_SEARCH_CANDIDATE_LIMIT` 设置；这个候选池也是所有结果数量的上限），在内存中按字词给这些段落打分，再把两种排名合并。
没有嵌入模型时，搜索不会有任何结果。嵌入尚未完成的段落（服务中断或额度用完）
在 worker 的嵌入补全任务填好之前，无法被搜索到。共有三种设置，第一种不需要你做任何事。

**默认：内置的小型模型。**`docker-compose.yml` 已经运行一个 `embedding` 服务，使用
[blink-multilingual-64M](https://huggingface.co/minishlab/blink-multilingual-64M)
（MIT 许可、256 维，支持中文、英文等多种语言）。它是静态的词元嵌入模型：文本的向量是
其词元向量的平均值，再做 L2 归一化。镜像完全按照模型卡的写法，用官方
[model2vec](https://github.com/MinishLab/model2vec) 库运行它（先
`StaticModel.from_pretrained`，再 `model.encode`），不需要 PyTorch；依赖记录在带哈希值的
uv lock（`docker/embedding/blink/uv.lock`）中，由 `make audit` 检查。它占用约 550 MiB 内存
（加载时短暂约 800 MiB；上限 1 GiB），每秒可重新嵌入数千个分块。
它只在 Compose 网络内响应，不开放任何端口、不需要密钥，镜像构建完成后也不需要联网。
没有任何环境变量指定模型：当没有活动的嵌入行时，启动（API 和 worker）会为这个服务添加一行
（`openai-compatible`、`http://embedding:8000/v1`、`blink-multilingual-64M`、256 维），
除非已经有基础 URL 相同的行（所以你停用的行不会被覆盖）。
设置 `APSOR_EMBEDDING_SEED_ENABLED=false` 可关闭这项添加。
无需任何配置：运行 `docker compose up -d --build` 即可。

**更强的本地模型：bekko-embedding-v1-a8m。**如果你能多给约 2.5 GiB 内存，并接受较慢的建立索引速度，
可以把服务换成
[bekko-embedding-v1-a8m](https://huggingface.co/hotchpotch/bekko-embedding-v1-a8m)
（MIT 许可、384 维）。镜像完全按照模型卡的 CPU 示例运行它：使用官方
[sentence-transformers](https://www.sbert.net/) 库的 OpenVINO 后端
（`SentenceTransformer(..., backend="openvino")`，再调用
`model.encode(..., normalize_embeddings=True)`），搭配仅限 CPU 的 PyTorch；依赖是一份用哈希固定的 uv
锁定文件（`docker/embedding/a8m/uv.lock`），由 `make audit` 检查。pip-audit 查不到仅限 CPU 的 PyTorch 包，所以 `make audit` 也会检查 PyPI 上相同版本的 torch 与 torchvision。每段文本最多读到模型完整的 8192 个词元。

1. 在 `.env` 的 `COMPOSE_FILE` 中加入这个覆盖文件（原本已在用的文件要保留，用 `:` 分隔）：

   ```bash
   COMPOSE_FILE=docker-compose.yml:docker-compose.embedding-a8m.yml
   # 家庭网络：docker-compose.yml:docker-compose.local.yml:docker-compose.embedding-a8m.yml
   ```

2. 运行 `docker compose up -d --build`。第一次构建会下载约 165 MB 的模型文件
   （从固定版本获取并用 SHA-256 校验）以及 Python 包（包括 PyTorch）；镜像约 2.6 GB。
3. 这个覆盖文件只替换容器。请以 root 身份打开 **设置 → 供应商注册表 → 嵌入**，把内置的行
   （`http://embedding:8000/v1`）改成模型 `bekko-embedding-v1-a8m`、维度 384；文件库随后会自动重新嵌入。
   如果你用其他方式切换模型，请运行一次 **重新嵌入文件库**。

它空闲时占用约 1 GiB 内存，嵌入过长分块后峰值约 2.5 GiB，之后会保持在这个水平附近，仍在 3 GiB 上限之内；
重新嵌入时每秒约 10 个分块。它一次只编码一段文本，所以内存占用以一个 8192 词元的长度为上限。它同样只在 Compose 网络内响应，
不需要密钥，也不会把任何数据发送到互联网。

这个镜像的旧版本会把每段文本截断在 512 个词元。512 个词元以内的分块，向量与之前相同；
较长的分块现在会得到整个分块的向量。如果你在这次变更之前就使用 a8m 模型，请运行一次
**重新嵌入文件库**，让长分块以新的方式嵌入。

**外部嵌入 API，关闭本地模型。**任何兼容 OpenAI 的 `/v1/embeddings` 端点都可以，
例如 OpenAI `text-embedding-3-small`。把 `docker-compose.embedding-external.yml` 加入 `COMPOSE_FILE`：

```bash
COMPOSE_FILE=docker-compose.yml:docker-compose.embedding-external.yml
```

它会让 `embedding` 服务不启动（通过 Compose profile 实现），并设置 `APSOR_EMBEDDING_SEED_ENABLED=false`，
所以不会添加内置的行。然后你必须把该 API 配置成一行：以 root 身份打开
**设置 → 供应商注册表 → 嵌入**，添加端点、模型、维度（托管模型必填）和密钥并启用。
密钥会加密存储；该行也可以不存密钥，改用 `.secrets/openai.env` 里的
`APSOR_EMBEDDING_API_KEY`，该文件会以只读方式挂载进容器：

```bash
APSOR_EMBEDDING_API_KEY=<你的密钥>
```

把 `APSOR_EMBEDDING_API_KEY` 写在根目录的 `.env` 中 **没有用**：该文件只是 Compose 自己的变量文件，
不会传进容器。

在配置好 API 之前，搜索不会有任何结果，上传的文件也会等待嵌入。

然后运行 `docker compose up -d --build`。

**模型存放在哪里。**嵌入模型和维度只来自 **设置 → 供应商注册表 → 嵌入** 中的行；环境变量最多只提供它的
API 密钥。无论用哪种方式切换模型，worker 都会自动重新嵌入现有分块（root 也可以运行 **重新嵌入文件库**）。

内置的离线 `hashing` 嵌入器只是你可以在行上选择的一个选项。它匹配的是字词而不是
意思，实测明显较差，因此不推荐使用。

在 6 核的家用服务器上，大致如下：

| | 默认（blink） | a8m 本地模型 | 外部 API |
|---|---|---|---|
| 内存 | 约 550 MiB，上限 1 GiB | 空闲约 1 GiB，处理长分块后峰值约 2.5 GiB，上限 3 GiB | 无额外占用 |
| 维度 | 256 | 384 | 由模型决定 |
| 建立索引 | 每秒数千个分块 | 每秒约 10 个分块 | 受供应商限制 |
| 费用与隐私 | 免费，数据不会离开你的机器 | 免费，数据不会离开你的机器 | 付费，段落会发送给供应商 |

质量以 200 个真实查询评估（nDCG@10，由 LLM 打分）：在相同流程下，a8m 得 63.1，默认的 blink 模型得 58.6，
低了 4.4（95% 置信区间 -7.0 至 -1.8）。实际上第一条结果的质量差不多，但当答案需要多份文件时，
blink 会漏掉较多相关项目。完整数字见[分块与检索](./chunks-and-retrieval.md)。你的结果可能不同。

要在这几种设置之间切换，请修改 `COMPOSE_FILE`（并运行
`docker compose up -d --build --remove-orphans`）或设置页的供应商，然后再运行一次
**重新嵌入文件库**。

### 每个账户的模型分配

每个账户都有两个聊天槽位。**主** 槽位负责 Agent 聊天。**辅助** 槽位负责
摘要、记忆整合、摄取标题与标签、文档分析、提取以及视觉。root 从
**账户 → 模型** 分配它们，方式只有选择已保存的 AI 端点：账户没有自己的
模型、推理力度或密钥。对话框以只读方式显示所选端点的名称、提供商、主机、
模型和力度，并保留可选的压缩阈值。普通账户从 **设置 → 模型** 读取同样的
槽位；该视图是只读的。

| 槽位 | 选择 | 留空表示 |
| --- | --- | --- |
| 主 | 必填的 AI 端点 | 未分配；AI 功能会失败关闭。 |
| 主备用 | 可选的 AI 端点 | 没有备用。 |
| 辅助 | 可选的 AI 端点 | **与主要端点相同**：使用主端点及其模型和力度。 |
| 辅助备用 | 可选的 AI 端点 | 辅助槽位与主要端点相同时为 **与主要备用相同**，否则没有备用。 |
| 定时任务 | 可选的 AI 端点 | **与主要端点相同**：使用主端点及其模型和力度。 |
| 定时任务备用 | 可选的 AI 端点 | 定时任务槽位与主要端点相同时为 **与主要备用相同**，否则没有备用。 |

因为模型和力度属于端点，编辑端点会在下一次调用时改变分配到它的每个账户。
若要让后台工作使用比聊天更低的力度，请另存一个提供商和模型相同、力度较低
的端点，并把它分配为辅助。新账户创建时会分配到部署的主要 AI 端点（第一个
活动的端点），辅助槽位为 **与主要端点相同**；只有在没有活动的聊天端点时，
新账户才会以未分配状态开始。删除端点会取消分配每个指定它的槽位（辅助或定时任务槽位
随后会变为 **与主要端点相同**）。

#### 为单个对话选择端点

root 也可以让账户为单个对话挑选端点。账户可以选的端点称为 **可选端点**：已经分配给它任一槽位的每个端点，
加上 root 在模型对话框的 **可选端点** 勾选的额外端点（存储在 `account_chat_endpoint_grant`；
`PUT` 会替换整份列表）。用户通过聊天输入区的模型按钮挑选，定时任务的表单也有同样的选择。
每个对话的解析顺序是：所选端点（仍可选且可用时），否则为定时任务槽位（当有定时任务拥有该对话时），否则为主端点。
这个选择只替换端点；槽位的备用仍留在其后。它以对话为索引，所以之后恢复的批准或重试的运行会使用同一个端点，
分支也会保留它。如果 root 撤销授权，或端点变得不可用，对话会静默退回它的槽位。
选择不可选的端点会返回 `422 endpoint_not_selectable`。对话中每个步骤的标签会显示实际响应的端点所属的提供商。

#### 推理力度

服务器维护一份目录，列出它识别的模型系列在文档中记载的力度值
（`GET /api/v1/model-catalog/reasoning-efforts`，仅 root）。AI 端点编辑器
会在你输入时，以提供商种类和输入的模型匹配该目录：识别的模型会得到列出其
取值的下拉菜单，并标出推荐值；未识别的模型则得到带建议的自由文本字段。
如果保存的值不在识别模型的文档所列范围内，会以
`422 invalid_provider_config` 拒绝。力度留空会省略该字段，由提供商应用
自己的默认值；在 DeepSeek 端点上，客户端此时会关闭思考（通过 SDK 的
`extra_body` 发送 DeepSeek 的 `thinking: {"type": "disabled"}`）。

| 提供商种类 | 模型 | 力度 | 提供商默认值 |
| --- | --- | --- | --- |
| Anthropic | Claude Fable 5.x、Mythos 5.x | `low`、`medium`、`high`、`xhigh`、`max` | `high` |
| Anthropic | Claude Opus 5.5、Haiku 5.5 | `low`、`medium`、`high`、`xhigh`、`max` | `medium` |
| Anthropic | Claude Sonnet 5.5 | `low`、`medium`、`high`、`xhigh`、`max`（推荐 `medium`） | `high` |
| Anthropic | Claude Opus 5、Sonnet 5、Opus 4.7–4.8 | `low`、`medium`、`high`、`xhigh`、`max` | `high` |
| Anthropic | Claude Opus 4.6、Sonnet 4.6 | `low`、`medium`、`high`、`max` | `high` |
| Anthropic | Claude Opus 4.5 | `low`、`medium`、`high` | `high` |
| Anthropic | Claude Sonnet 4.5、Haiku 4.5 | 无（留空） | — |
| DeepSeek/OpenAI 兼容 | `deepseek-flash`、`deepseek-v4-pro` | `low`、`high`、`max` | `high` |
| OpenAI 兼容 | GPT-6 系列 | `low`–`max`（部分也接受 `none`） | `medium` |
| OpenAI 兼容 | GPT-5.5/5.2/5.4/5.1/5、o 系列 | 按模型，`none`/`minimal`–`xhigh` | 按模型 |
| OpenAI 兼容 | Gemini 2.5/3 Flash/4、Grok 4.3–4.7 | 按模型 | 按模型 |
| OpenAI | 与 OpenAI 兼容相同的 GPT 和 o 系列行 | 按模型 | 按模型 |
| OpenAI 兼容（Responses） | 与 OpenAI 兼容相同的 GPT、o 系列和 Grok 行 | 按模型 | 按模型 |
| Gemini | Gemini 4 Neon/Hydrogen、Helium | `low`–`xhigh`（Helium 另有 `minimal`） | `high` |
| Gemini | Gemini 4 Carbon、3.8 Flash、3.6 Flash、3.1 Pro、3 Pro | 按模型，`minimal`/`low`–`high` | 按模型 |
| Gemini | Gemini 3.5/3.1 Flash-Lite、3 Flash | `minimal`–`high` | 按模型 |
| Gemini | Gemini 2.5 Pro/Flash/Flash-Lite | `low`、`medium`、`high` | 动态 |
| Mistral | Mistral Large 4 | `low`、`medium`、`high` | `high` |
| Mistral | Mistral Small 4、Medium 3.5 | `none`、`high` | — |
| Mistral | Mistral 上的 GLM 5.3（`zai-glm-5-3`） | `low`、`high`、`max` | — |
| Z.ai | GLM-5.4、5.3、5.3 Flash | `low`、`high`、`max` | `max` |
| Z.ai | GLM-5.2 | `none`–`max` | `max` |
| Z.ai | GLM-5.1、5、4.7、4.6 | `disabled`、`enabled` | `enabled` |

目录的每一行都引用了提供商文档。目录以外的模型，例如网关别名、Qwen 或
Moonshot，仍是自由文本。

在 `gemini` 端点上，力度在每个模型上都会转成 Interactions API 的
`generation_config.thinking_level`（按模型支持 `minimal`、`low`、`medium`、
`high`、`xhigh`）。Interactions API 没有令牌 `thinking_budget`，因此 `none`
或整数的力度在那里无法表达：它会被省略并在日志中留下警告，改用模型默认值。

在 `mistral` 端点上，力度以 `reasoning_effort` 发送（Mistral Large 4：`low`、
`medium`、`high`；Mistral Small 4 和 Medium 3.5：`none`、`high`）；目录未列出的模型，
例如 `mistral-5-flash`，可输入自由文本。在 `zai` 端点上，力度对应到 GLM 的 `thinking`
开关：`none` 或 `disabled` 发送 `thinking: {type: disabled}`，`enabled` 开启思考，
其他值（GLM-5.4 / 5.3：`low`、`high`、`max`；GLM-5.2：`none` 到 `max`）则开启思考并
发送该 `reasoning_effort`；较旧的 GLM 模型（5.1、5、4.7、4.6）只提供 `disabled` 和
`enabled`。力度留空时两者都省略，使用模型默认值（开启思考）。在每一种类上，只有推理
关闭时才会发送 `temperature`。在 `openai`、`gemini`、`mistral` 和 `zai` 端点上，简短的后台调用（摘要、
标题）会请求模型文档所列的最低力度，因为在那里省略力度表示使用模型默认值，
而不是不思考。

#### 端点保存测试

每次创建或更新聊天端点，都会在保存任何内容之前，以该端点的模型、力度和
密钥执行一次真实的简短生成（最多 1,024 个输出令牌；默认消息是一句自然的问候，编辑器的**测试消息**字段可在这次测试中取代它；这条消息不会保存）：使用新输入的密钥，否则使用已保存的密钥，
再否则使用提供商的部署密钥（`APSOR_DEEPSEEK_API_KEY`、`ANTHROPIC_API_KEY`、
`OPENAI_API_KEY` 或 `GEMINI_API_KEY`）。把全部预算用于思考的推理模型在
所有供应商类型上仍会通过测试。如果测试失败、超时或没有密钥，请求返回
`422 endpoint_test_failed`，附带 HTTP 状态码和错误类别（绝不包含密钥），
不会保存任何内容，已保存的端点保持不变，编辑器也会保持打开并显示错误。
测试通过会在端点上记录 **已验证**。停用或删除端点不会测试，而 **测试**
按钮仍可测试已保存的端点而不更改它。

保存分配不会再次调用提供商：每个指定的端点都必须已激活、未禁用且有密钥
（`422 invalid_model_assignment`），并且已通过其保存测试。在这项测试出现
之前保存的端点，会在第一次有分配指定它时，以它自己的模型和力度探测一次；
失败会返回 `422 model_probe_failed`，并且不写入任何内容。删除分配会清除
每个槽位，使账户保持未分配。

模型目录只是建议，永远不是允许列表。已知模型可能会提供价格、层级和分词
比例；未知模型以 `tier=None` 接受，不进行路由、不自动升级，成本显示为
`unpriced`。目录认识 `deepseek-v4-pro`（1M 令牌上下文、384K 输出、支持工具、
不支持图片输入）和 `deepseek-v4-flash`（已由 `deepseek-flash` 取代的旧模型）。
两者都没有层级，因此永远不会成为升级目标。

端点行拥有 Fernet 加密密钥。多个账户可以共享一个端点；轮换或清除其密钥
会影响分配到该端点的每个账户。不存在每用户密钥，也不存在全局或环境聊天
回退：缺失、未激活、已禁用或没有密钥的端点会失败关闭，唯一的回退是该槽位
明确设置的备用端点（见下文）。

#### 每个槽位的备用端点

每个槽位还可以指定一个可选的 **备用**：另一个已保存的 AI 端点，以它自己的
模型和力度运行。root 在 **账户 → 模型** 中于该槽位旁设置。保存时会像检查
槽位本身一样检查它（失败时会标明 `primary_backup` 或
`auxiliary_backup`）。`PUT` 是完整替换，
因此省略备用就会清除它；重置分配会清除两个备用。

切换是立即的，并在同一次调用中完成。槽位的端点失败时，会直接运行备用，
不会先重试失败的端点。“正常”就是 2xx 响应加上格式正确的正文或流。
我们观察到两个受支持的 API 成功时都只返回 HTTP 200：DeepSeek
`/chat/completions` 返回 `application/json`（非流式）或
`text/event-stream`（流式），错误模型返回 400、错误密钥返回 401；
Anthropic `/v1/messages` 返回相同的两种内容类型，错误模型返回 404、错误
密钥返回 401。其他一切都会切换：

- 超时：连接、读取，或非流式调用的总期限（提供商超时的五倍，默认
  DeepSeek 为 300 秒、Anthropic 为 600 秒），以及只发送 keep-alive 或
  ping 超过提供商超时的流；
- 传输错误（连接被拒绝或重置、DNS、TLS、协议错误）；
- 任何非 2xx 状态码，包括 3xx、400、401、403、404、408、409、429 和所有
  5xx；
- 格式错误、为空或被截断的响应。

DeepSeek 和所有 OpenAI 兼容端点（聊天、文档视觉和嵌入）都通过官方的
[`openai` Python SDK](https://github.com/openai/openai-python) 调用，方式与
DeepSeek 自己的 API 文档相同：用端点的 `base_url` 和密钥创建 `AsyncOpenAI`。
SDK 的自动重试已关闭（`max_retries=0`），让切换保持立即，也不会跟随重定向。
它的异常对应到上面的列表：`APITimeoutError` 和 `APIConnectionError` 是超时和
传输错误，`APIStatusError` 是任何非 2xx 状态码；SDK 无法读成响应的 2xx 正文
属于格式错误，流中不是 JSON 的一行或流内的 `error` 对象也是。
`finish_reason` 为 `length` 且没有答案的响应是输出上限错误，消息指出上下文
长度的状态码则是上下文窗口错误。

部分流式细节与 SDK 取代的手写客户端不同：

- 流中不是 JSON 的一行现在会让整个调用失败，即使文本已经到达读者（之前的
  客户端会跳过它）。在任何输出之前由备用接手；有输出之后则由 Agent 自己的
  重试接手。
- 没有数据的事件（例如 `event: ping` 后接一个空行）以相同方式失败，并报告为
  没有数据的事件。SDK 的流会在错误处结束，因此无法跳过。
- SDK 会自行处理 `data: [DONE]`，所以以工具调用结束、但没有 `finish_reason`
  的流：每个工具调用都有名称，且参数不为空、是完整的 JSON 对象时（没有参数
  的工具会发送 `{}`），视为工具调用的回答，否则视为被截断。
- 同样的原因，在工具调用开始之前就正常关闭的流，无法与完成的回答区分：没有
  `[DONE]` 也没有 `finish_reason` 时，目前收到的文本就被当作回答。

只有端点行会配置提供商。SDK 自己的环境变量（`OPENAI_API_KEY`、
`OPENAI_ADMIN_KEY`、`OPENAI_BASE_URL`、`OPENAI_ORG_ID`、`OPENAI_PROJECT_ID`
和 `OPENAI_CUSTOM_HEADERS`）会在 api 和 worker 进程启动时移除，并记录一条列出
其名称的警告；每个请求只带端点行的密钥作为唯一的 `Authorization` 标头，且不带
组织或项目标头。SDK 的 `X-Stainless-*` 标头描述主机（操作系统、架构、Python
运行时与版本、SDK 版本）以及请求的重试次数与读取超时，会从每个请求中移除。
聊天请求只保留 `X-Stainless-Raw-Response: true` 或 `stream`，这是 SDK 自己用来
返回原始响应的开关。
没有密钥的端点（例如本地嵌入服务）会收到
`Authorization: Bearer EMPTY`，因为 SDK 必须有密钥；`EMPTY` 是 vLLM 为不需要
密钥的服务器记载的占位值。

有两个刻意的例外。上下文窗口或输出上限错误永不切换，因为 Agent 会自行
恢复（见下文 **单一上下文上限与恢复**）。而一旦任何流式文本或推理已经到达
读者，之后的失败也不会切换：第二个端点会重复可见的输出，因此改由 Agent
自己的暂时性重试接手（见下文 **提供商失败**）。整次调用的重试（Agent 的
暂时性重试和情境检索的尝试）包住这一对端点，所以每次重试都会再从槽位的
端点开始。Agent 升级会把备用保留在升级后的模型之后，辅助的视觉
提取也使用同一对端点。

Anthropic 适配器通过官方的 `anthropic` Python SDK（`AsyncAnthropic.messages.create`，
流式或非流式）调用 Messages API，并关闭 SDK 自身的重试（`max_retries=0`）、
不跟随重定向，因此失败的端点只会尝试一次就交给备用，密钥也永远不会发到
重定向的目标。密钥与改用 SDK 之前一样放在 `X-Api-Key` 标头中发送，做法是
API 版本迁移指南所记载的 `auth` 钩子；SDK 默认的 `Authorization: Bearer` 标头
永远不会发送，因此只读取 `X-Api-Key` 的自定义 Anthropic 兼容端点仍可正常工作，而
Claude API 两者都接受。SDK 的 `X-Stainless-*` 遥测标头会被省略，环境变量
`ANTHROPIC_CUSTOM_HEADERS` 则会被移除并忽略。是否切换由 SDK 的类型化错误决定：
`APITimeoutError` 和 `APIConnectionError` 是超时或传输错误（底层原因为超时、
网络或协议错误时可重试），`APIStatusError` 是非 2xx 状态（或流中的 `error`
事件）。413 `request_too_large` 错误表示请求超过 API 接受的最大字节数；它与
消息指出提示词过长的 400 一样走上下文窗口的路径，因为缩短上下文就是恢复的方法。
停止原因 `model_context_window_exceeded`，以及既无文本也无工具调用的
`max_tokens`，则是上下文和输出上限的情况。这些都不会切换。

`openai` 端点使用与 DeepSeek 相同的 `openai` SDK 客户端，但采用 OpenAI 自己的
请求形式：输出上限以 `max_completion_tokens`（而非 `max_tokens`）发送，不发送
`temperature`（推理模型会拒绝它），力度以 `reasoning_effort` 发送，且绝不发送
DeepSeek 的 `thinking` 开关。`openai-compatible` 和 `deepseek` 的请求内容不变。

`openai-responses` 端点通过同一个官方 `openai` SDK 客户端（`responses.create`，
流式或非流式；`max_retries=0`、不跟随重定向、不发送 `X-Stainless-*` 标头）调用
服务器的 **Responses API**（基础 URL 下的 `POST /responses`）。每个请求都是无状态的：
它发送 `store: false` 和完整对话作为 `input` 项目，绝不发送 `previous_response_id`
或 `conversation`，因此 PostgreSQL 仍是唯一的对话记录，每个请求都只在前一个请求之后
追加内容。系统和用户消息成为消息项目（图片为 `input_image`），助手回复成为其文本，
后面接着每个工具调用各一个 `function_call` 项目，工具结果则成为带有相同 `call_id`
的 `function_call_output`。工具以 `strict: false` 的函数工具发送。力度以
`reasoning: {"effort": ...}` 发送（对话也会请求 `summary: "auto"`，让推理摘要以推理
内容流式输出），此时不发送 `temperature`；没有力度时会发送温度并省略 `reasoning`。
输出上限以 `max_output_tokens` 发送。对话会请求
`include: ["reasoning.encrypted_content"]`：带有加密内容的推理项目会存放在助手消息上，
并在之后的轮次中、在其文本和工具调用之前发回，而且只发回同一个基础 URL，因此推理模型
不需要服务器端状态也能保有推理上下文。指明 `include`、推理摘要、`reasoning` 或
`max_output_tokens` 的 400 会移除该字段后重发一次，前三者在进程重新启动前，对该端点和
模型都会持续省略。在 `max_output_tokens` 处以 `incomplete` 停止的响应是 `length`
结束（既无文本也无工具调用时为输出上限错误）；`failed` 响应、`error` 事件，或在终止
事件前关闭的流都是提供商错误，因此在任何输出之前由该槽位的备用端点接手。
`openai-compatible` 种类继续使用 Chat Completions，不受影响。

Gemini 适配器通过 Google 官方的 `google-genai` Python SDK
（`client.aio.interactions.create`，流式或非流式）调用 Gemini 的
**Interactions API**，绝不使用手写的 HTTP 或 SSE 客户端。每次调用（聊天或后台）
都是无状态的：发送 `store=False` 并把整段对话作为 `input` 步骤发送，从不使用
`previous_interaction_id` 或后台模式，且 SDK 的自动续接已关闭，因此 PostgreSQL
仍是唯一的对话记录，一次请求就是一次调用。SDK 的重试已关闭（只尝试一次），
超时为端点的超时，基础 URL 通过 `HttpOptions` 传入，不跟随重定向，丢弃 SDK
的 `x-goog-api-client` 遥测标头，密钥一律显式传入，并移除 SDK 的
`GOOGLE_GENAI_*` 和 `GOOGLE_GEMINI_BASE_URL` 环境变量，因此密钥的去向只由端点
行决定。SDK 的状态错误对应到上方的状态列表（重定向是会切换备用的失败），
传输错误属于传输情况，上下文长度的 400 走上下文窗口路径，没有输出的 `incomplete`
交互是输出上限（有输出时以 `length` 结束），安全或政策拦截报告为不可重试、并指出
拦截原因的提供商错误，流中的 `error` 事件或在 `interaction.completed` 之前结束
的流则是提供商失败。聊天会在文本、思考摘要（`thinking_summaries: "auto"`）和
函数调用参数（`stream_function_call_arguments`）到达时即流式传输。工具调用会往返
传递 Gemini 的**思考签名**：签名出现在 `thought` 步骤上，随助手消息存在其后的工具
调用（或回复文本）上，并按 Gemini 3 以后的要求，在该调用或文本之前以 `thought`
步骤发回。先前 `generate_content` 适配器存下的签名形式相同，以同样方式重发。由其他
端点产生的工具调用（例如备用切换之前）则改为附上 Google 文档所述的
`skip_thought_signature_validator` 值。以 400 拒绝输出上限、思考设置或流式函数
调用参数的模型，会不带该设置重试一次，并记住该端点与模型。

备用也失败时，错误会指出真正失败的端点（备用），而不是槽位的第一个端点。
其细节会在 `attempts` 中列出之前各端点的失败。

每次切换都会记录一行 `provider fallback`，包含账户 ID、槽位、失败的端点
行 ID、状态码和错误类别，永远不包含密钥、提示词或响应正文。只有在备用也
失败（或没有备用）时，才会为 root 记录提供商通知，规则与全局提供商链相同。
速率限制或被拒绝的请求永远不会产生通知；余额不足、密钥被拒、缺少权限或未知
模型则一定会，因为只有 root 能修正，而且它们仍会先故障转移到备用。如果槽位自己的
端点变得不可用（未激活、已禁用、已删除或没有密钥），而备用仍可用，则由备用
单独服务该槽位。不可用的备用会被跳过，并以 `backup_unusable` 警告报告；它
永远不会让分配降级。当辅助槽位为 **与主要端点相同** 且没有自己的备用时，
也会继承主备用，并使用该端点的力度。备用永远不是隐式的：绝不会尝试其他
端点行、全局链或环境密钥。

#### 单一上下文上限与恢复

压缩阈值是唯一的上下文上限。它是可选的每账户覆盖值
（`chat_compaction_threshold_tokens`）；空白值继承 `agent_config` 的
`compaction_threshold_tokens`（默认 75,000）。低于它时不会裁减任何内容：
Agent 永远不会为了让请求放得下而重新裁剪较早的工具结果、丢弃页面上下文，
或缩短当前消息。模型真正的上下文窗口来自模型目录，而不是设置。当阈值等于或
高于目录模型的上下文窗口时，分配 API 会警告 `threshold_above_window`；超过
模型的长提示词计价阈值时警告 `long_prompt_step`；未知模型两者都不会有。

一个工具结果最多可放入压缩阈值四分之一的上下文，按模型的每令牌字符数换算
（至少 4,000 个字符，但永远不超过阈值的四分之一）。一个步骤同时运行多个工具
调用（并行批次）时，它们平均分摊这份预算，每个调用至少保有 4,000 个字符的
下限，但永远不超过单个结果的上限。逐个运行的调用（并行工具关闭时，以及在
压缩轮次中）不分摊：每个都得到完整的单个结果上限。并行工具开启时，
`<agent_status>` 区块还会列出 `parallel_tool_results_text_max_chars_total`，
也就是一个并行批次的调用共同分摊的总量。这个上限由阈值推导而来，不是独立的
设置；更长的结果会以可见的 `<truncated />` 标记裁剪。

每一种“放不下”的情况都走同一条恢复路径，也就是助手自己的压缩：

1. 主动触发：上下文超过阈值的 `compaction_trigger_percent`，助手写下交接
   笔记（见功能指南的 **压缩与清空**）。
2. 提供商拒绝上下文长度（DeepSeek 或 OpenAI 兼容端点关于上下文长度的 400、
   Anthropic 关于上下文的 400、413 `request_too_large`，或 Anthropic 的
   `model_context_window_exceeded` 停止）。
3. 输出上限：推理用完了整个输出预算，却没有留下回答也没有工具调用。

对于 2 和 3，Agent 会先在对话中追加一条诚实的错误条目：一条失败的助手条目，
带有错误代码、说明和提供商细节，以及 `data.recovery = "compaction"`，并以
**详细信息** 区块显示。流会立即以 `step_failed` 事件发送这条条目，因此实时
对话显示的内容与重新加载后相同。接着运行普通的自我压缩：请求会在 `<provider_error>`
区块中附上提供商的原始错误；如果是输出上限，还会在 `<unfinished_thinking>`
区块中附上该步骤被截断的思考（非常长时只取最新的部分，最多到工具结果上限）。
本轮自己的步骤和工具结果会接在新边界之后（缩短到放得下，见下文），同一次运行再以
`<retry_notice>` 重试该步骤，提示会告诉模型带过来的工具结果可能已被缩短
（每处裁剪都有说明标示；保存的结果是完整的）。每个步骤最多恢复一次。如果压缩轮次本身失败，
会改用代码构建的备用边界，并引用未完成的思考。如果该步骤再次以同样方式
失败，运行会以诚实的警告停止。这些失败不会进行模型升级。
`auto_compaction_enabled` 关闭时，它们会立即以诚实的警告停止。

恢复用的压缩永远不会在提供商拒绝过的上下文上发送。调整时只计算请求真正发送
的内容：从最新的压缩边界开始的活动区段，不含失败的助手回复；更早的区段
永远不会被计算或缩短。这份对外发送的副本会缩短到阈值以内；如果是上下文被
拒绝，则最多缩短到被拒绝的请求所发送部分的四分之三：最长的
工具结果最先缩短，保留开头和结尾，并附上中间已省略的说明。未完成的思考也会
修剪到放得下。新边界之后，本轮带过来的步骤和工具结果会缩短到触发点以下
剩余的空间。只有对外发送的副本会改变；保存的对话条目永远不变。

有文本但停在输出上限（`finish_reason` 为 `length`）的回答不会被压缩。它会
原样保存，标记为 `data.truncated = true`，永远不会显示为完整。运行会接续它
一次：流发送 `kind = "continue"`、`discarded = false` 的 `step_retry` 事件，
因此对话会保留文本，下一个步骤的状态区块会带有接续提示。接续的助手条目会
保存 `data.continued_from_entry_id`，也就是被截断条目的 id；只有在后续条目以
该字段指名某个被截断的回答时，对话才会将它标示为“已在下方继续”。JSON 轮次
结果的 `answer`，以及保存问题的回答和引用，会把被截断的回答与其接续合并。
同一次运行中第二次被截断的回答会被保留、标记，并结束运行。

在参数中途被输出上限截断的工具调用（例如非常长的 `text_edit` `new_str`）
不会被压缩，其中任何部分都不会执行或保存。Agent 会追加一条诚实的错误条目
（`data.recovery = "retry"`；细节列出结束原因、用量、端点、模型、工具，以及
已收到的参数字符数），并以针对该工具的提示重试该步骤一次。对 `text_edit`，
提示会要求分段写入大文件：先用第一段创建文件，再通过替换文件中一小段唯一的
结尾来加入下一段。对 `render_plot`，提示会要求使用 50–100 个数据点和紧凑的
图表。第二次截断会以诚实的输出上限警告停止运行。

#### 输出上限

档案馆永远不会把聊天回复的上限设得比模型允许的更低。Agent 聊天调用在端点
设置了 `max_output_tokens` 时发送它，否则发送模型目录中的最大输出。对未知
模型，OpenAI 兼容或 DeepSeek 请求会省略 `max_tokens`，由提供商应用自己的
上限；Anthropic Messages API 要求该字段，因此适配器会发送 128,000，如果 API
以高于模型上限为由拒绝，就用错误中指出的上限重试一次。学到的上限会在进程中
按端点主机和模型记住一小时，且只在数字是从错误消息中读出时才记住。客户端在
每次运行时都会重建，因此之后在相同主机和模型上的运行会沿用它；其他主机或
其他模型则不会。
`APSOR_DEEPSEEK_MAX_TOKENS`（1,800）和 `APSOR_ANTHROPIC_MAX_TOKENS`（2,000）
仍只限制简短的摘要和提取调用。

#### 提供商失败

失败的提供商调用会先依 HTTP 状态码，再依提供商自己的错误类型和代码，归类为
一个稳定代码。表示余额、密钥、权限或模型的字词，只有在 401、402、403、404 或
429，或没有状态码时，才会从自由的消息文本中读取。400 的消息永远不会这样读取，
因为它可能只是回显请求内容；唯一的例外是 Anthropic 的 400“Your credit
balance is too low”，它属于余额错误。

| 代码 | 时机 | 是否重试 |
|---|---|---|
| `provider_insufficient_balance` | 402、余额类型或代码（例如 429 `insufficient_quota`），或 Anthropic 的 400“Your credit balance is too low” | 否；由 root 充值 |
| `provider_auth_failed` | 401 | 否；由 root 修正密钥 |
| `provider_permission_denied` | 403 | 否；由 root 修正权限 |
| `provider_model_not_found` | 404 | 否；由 root 修正模型名称 |
| `provider_invalid_request` | 与上下文长度无关的 400、413 或 422 | 否 |
| `provider_rate_limited` | 429 | 是 |
| `provider_overloaded` | 503，或 Anthropic 529 | 是 |
| `provider_server_error` | 500 及其他 5xx | 是 |
| `provider_timeout` | 408，或调用超时 | 是 |
| `provider_network_error` | 连接、DNS 或 TLS 失败 | 是 |
| `provider_empty_response` | DeepSeek 推理之后结束，却没有回答也没有工具调用，且结束原因不是 `length` | 是 |
| `context_too_long` | 提供商拒绝上下文长度 | 通过压缩恢复（见上文） |
| `output_limit` | 输出停在 `finish_reason` 为 `length` | 通过压缩、重试或接续恢复（见上文） |
| `provider_error` | 其他所有情况 | 仅当适配器标记为可重试时 |

暂时性失败最多重试三次，每次固定等待一秒，不会逐次延长等待。提供商的
`Retry-After` 如果不超过五秒会被遵守；更长的则立即停止运行。部分流式输出
之后的重试会丢弃已产生的部分输出：流会发送 `step_retry` 事件（`kind`、
`reason`、`retry`、`max_retries`、`delay_s`、`discarded`、`provider`），对话
会清除部分文本并显示正在重试。`kind` 说明发生了什么：`reconnect`（用同一个
请求重试暂时性失败）、`compaction`、`tool_retry`（被截断的工具调用）或
`continue`（被截断的回答）。`step_failed` 事件（`entry_id`、`code`、
`detail`、`provider`、`recovery`：`compaction` 或 `retry`）带有 Agent 已从中
恢复的步骤所保存的错误条目。重试的请求会附上 `<provider_error>` 提示，包含类别
和提供商经过脱敏的消息。最后一次重试之后，运行会以该类别的标题停止，标题会
说明谁能修正。只有在调用确实重试过时，标题才会提到尝试了几次。

失败条目会在 `data.error.provider` 中保存 `category`、`status_code`、
`error_code`、`error_type`、`message`、`request_id`、`endpoint`、`model`、
`attempt`/`max_attempts`、`finish_reason`、`max_tokens`、`reasoning_chars`、
`retry_after_s`、`tool`、`argument_chars` 和 `attempts`（备用链中之前端点的
失败）（视情况而定）。密钥、bearer 和 basic 值、授权和 `X-Api-Key` 标头
值、名称带有机密含义的 JSON 成员（例如 `"api_key"`），以及 URL 中的凭据，在
保存、发送或记录任何内容之前都会被脱敏。`token <value>` 只有在值看起来像
密钥时（至少 20 个字符且同时含有字母和数字，前面可带 `api`、`access`、
`auth` 或 `bearer`）才会被脱敏，因此像“token limit exceeded”这类普通用语会
保留。保存和流式发送的消息会裁剪到 300 个字符；记录的异常文本会被脱敏但不会
缩短。`error` SSE 事件带有相同的
`provider` 对象，对话会在可折叠的 **详细信息** 区块中显示它。

提供商失败已恢复或结束了运行之后，Agent 还会在对话中追加一条永久通知
（`ui.notice`，`data.reason = "provider_failure"`）：类别、端点、模型、状态码、
提供商代码、经过脱敏的消息，以及 `action`（`compaction`、`retry` 或
`stopped`）。它的 `<provider_failure>` 消息会留在之后的每个请求中，让模型知道
发生了什么，而恢复用的压缩会把它带过新边界。它只会被追加，永远不会改写进
较早的上下文。

#### 模型升级

开启 `model_escalation_enabled` 时，Agent 每次运行最多升级一次，沿目录
上升一层，并在同一个端点上。只有在连续三次无效参数的工具调用、无法使用的
补全，或拒绝回答之后才会升级。上下文窗口拒绝或输出上限永不升级；它们只有那
一次压缩恢复。5xx、超时、401/403 或余额错误永不升级。
一条 `ui.notice` 记录
`reason`、`from_model` 和 `to_model`。未知模型没有层级，因此永不升级。

#### 分配 API

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/api/v1/model-assignments` | 每个账户的存储值、有效值和警告字段（仅 root） |
| `GET` | `/api/v1/model-assignments/me` | 调用者自己的分配，含 `selectable_endpoints`（每个已认证账户） |
| `PUT` | `/api/v1/model-assignments/{user_id}` | 检查指定的端点（只探测从未验证过的端点），再保存六个端点 id（主、辅助、定时任务及其备用）、`granted_endpoint_ids` 和压缩阈值（仅 root） |
| `DELETE` | `/api/v1/model-assignments/{user_id}` | 清除每个槽位、每个备用、可选端点授权和压缩阈值（仅 root） |
| `GET` | `/api/v1/chat-endpoints` | 已保存的聊天端点，只有主机名，绝不包含密钥或完整 URL |
| `GET` | `/api/v1/model-catalog` | 按升级顺序排列的建议目录；其他模型字符串仍然合法 |
| `GET` | `/api/v1/model-catalog/reasoning-efforts` | 每个可识别模型系列有文档记载的推理力度值（仅 root） |

稳定的分配错误：

| 状态 | 代码 | 时机 |
|---|---|---|
| `409` | `model_not_assigned` | 账户没有主端点/模型 |
| `409` | `provider_inactive` | 分配的端点未激活、已禁用或没有密钥 |
| `422` | `endpoint_not_selectable` | 对话或定时任务选了（`chat_endpoint_id`）账户不能选的端点 |
| `422` | `invalid_model_assignment` | 指定的端点不存在、未激活、已禁用、没有密钥或没有模型 |
| `422` | `model_probe_failed` | 从未验证过的端点未通过一次性探测；未写入任何内容 |
| `422` | `endpoint_test_failed` | 保存聊天端点时连接测试失败；未保存任何内容 |

目录价格仅供参考；现有的每账户令牌配额仍是强制执行机制，并且没有美元
成本读数。`GET /api/v1/ai/status` 仍报告部署级运行时供 root 诊断；它不是
每账户的分配。

### 网页研究工具

Agent 有两个用于外部研究的只读工具：

| 工具 | 作用 |
|---|---|
| `web_search` | 使用活动的 `web_search` 提供商搜索公共网络；返回标题、URL、可选的分数和有界摘录。 |
| `web_fetch` | 使用活动的 `web_fetch` 提供商抓取一个公共 `http(s)` URL，并返回一个由服务器定义的 Markdown 页面。 |

已实现的适配器有 Tavily（`/search` 和 `/extract`）、Exa（`/search` 和
`/contents`）以及 DeepSeek（`/v1/tools/search` 和 `/v1/tools/fetch`）。提供商
接缝是一个协议，因此可以在不更改工具层的情况下加入另一个搜索或抓取 API。
搜索结果在 `providers` 缓存作用域下缓存 15 分钟；写入提供商会使其
失效。`web_fetch` 会拒绝非 HTTP(S)、URL 中的凭据、
`localhost`/`.local`/`.internal`，以及私有或特殊用途的 IP 字面量，包括
`127.1` 或 `0x7f000001` 这类旧式 IPv4 写法，以及内嵌在映射、NAT64、6to4 或
Teredo IPv6 地址中的 IPv4（见[安全](./security.md)）。公共地址的旧式写法会以
点分形式发送。

Tavily 适配器调用官方的 `tavily-python` SDK（`AsyncTavilyClient.search` 和
`AsyncTavilyClient.extract`），与其他依赖一样固定版本并以哈希锁定，并把档案库
自己的 HTTP 客户端交给它。密钥始终来自配置好的提供商行：SDK 原本会读取的
`TAVILY_API_KEY`、`TAVILY_PROJECT`、`TAVILY_ORG_ID` 和 `TAVILY_HTTP(S)_PROXY`
变量都会被忽略，SDK 的 `X-Client-Source` 遥测请求头也不会发送。响应在流式传输时
计算大小，搜索超过 2 MB、提取超过 5 MB、错误内容超过 4 KB 即中止；请求会要求
未压缩的响应，压缩过的响应会被拒绝。每个请求都使用配置的
`web_search_timeout_seconds` 或 `web_fetch_timeout_seconds`，而提取会要求 Tavily
在 40 秒内完成；不会重试，也不跟随重定向。

Exa 适配器调用官方的 `exa-py` SDK（`AsyncExa.search` 和
`AsyncExa.get_contents`），同样固定版本并以哈希锁定。密钥只来自提供商行，基础
URL 只来自适配器，因此 `EXA_API_KEY` 和 `EXA_BASE_URL` 只会经由档案库自己的配置
传入（部署的 `EXA_API_KEY` 由档案库的配置读取，成为提供商行的默认密钥，SDK
永远不会读取它）。`AsyncExa` 会自行创建 HTTP 客户端，也无法接受外部提供的
客户端，因此 Exa 的响应没有客户端的字节上限，而是由 Exa 文档记载的请求参数限制：
搜索只请求重点摘录，且最多为工具的结果数；内容请求最多请求 2,000,000 个字符的
文本，也就是 web-fetch 缓存的上限。档案库会把该文档缓存一次，再逐页提供。每个
请求都以配置的超时作为 SDK 的客户端超时；SDK 不会重试，也不跟随重定向。除了
密钥之外，SDK 还会发送 `User-Agent: exa-py/<version>`，而它没有提供移除的方法。
Exa 针对请求返回的警告会用 SDK 文档记载的过滤器静音，因此其文字（可能引用查询
或某个 URL）绝不会出现在控制台；日志中只会留下警告的数量和代码。

`web_fetch` 会为每个 URL 缓存完整的提取文档一小时，因此翻页永远
不会再次调用提供商。结构可疑的提取结果（标题后紧跟同级或更高级的标题，或
文档以标题结尾）不会被缓存，因此之后的页面请求会重新查询提供商，而不是
固定住不完整的文档。最后一页的页脚会写着 `End of extracted content.`，并在
某个标题到下一个标题之间没有正文时附加警告。它面向模型的参数只有 `url` 和 `page`
（从 1 开始，默认 1）。服务器会把每一行源文本硬换行到 800 字符，
并把整行装入最多 12,000 字符的页面（或者更小的已配置
`web_fetch_max_chars`，绝不低于 801），因此一页永远不会超出预算，
并且始终至少包含一行。没有需要计数的行号，也没有需要计算的偏移量：
调用 `page=1`，然后 `page=2`，依此类推，直到 `has_more=false`。
每个结果都会报告 `page`/`total_pages`、`page_chars`、
`total_chars`、`has_more`、`next_page` 和 `source_truncated`，
正文以一个 `<fetch_hint>` 元素结尾，例如：

```xml
<fetch_hint>Page 1 of 2. More content: call web_fetch again with page=2.</fetch_hint>
```

只要 `has_more=true`，`next_page` 就是精确的。把所有页面拼接起来会
恰好覆盖缓存文档一次，没有缺口或重叠。规范化后的完整文档上限为
2,000,000 字符；超出部分会被截断并置 `source_truncated=true`，
因此最后一页的页脚会说明源已被截断。两个工具都返回携带
`provider`、`retrieved_at`、`cached` 和 `truncated` 的 XML，
并且 Agent 被指示引用 URL 和检索时间。

每个对话都会收到当前的 `web_fetch` 架构（自 `archive-tools-v38` 起，工具
一律是最新的）。旧的 `offset`、`limit` 和 `max_chars` 参数仍会被
接受，但对面向模型的架构隐藏；它们的存在只是为了让 `archive-tools-v4`/`v5`
对话所存储的调用继续通过校验。分页模式会忽略
`max_chars` 和 `limit`，而旧式 `offset` 只会选择包含该行的页面。

摘要搜索结果和时间线摘要事件会被明确标记为压缩视图：

```xml
<source kind="summary" id="12" view="compressed" memory_count="37" ...>
  <compressed_view coverage_start="..." coverage_end="..." source_memory_count="37">
    This is a compressed summary of 37 original memories, not the complete original content.
  </compressed_view>
  ...
</source>
```

Agent 会在工具结果本身中看到 `view="compressed"`、覆盖窗口和原始
记忆数量，因此不会把摘要当作完整的对话记录。

### MCP 服务器与家庭网络允许列表

每个账号都在 **MCP 工具库**页面管理自己的远程 MCP 服务器，没有相关的环境变量。
上限固定在代码中：每个账号 20 台服务器、每台服务器 200 个工具、每个账号每分钟
30 次工具调用、连接测试 20 秒、调用超时 60 秒，每个响应上限 4 MiB。

默认情况下，每台 MCP 服务器都必须在公共地址上使用 `https`。root 可以在
**设置 → MCP 网络**（`/api/v1/admin/mcp/lan-hosts`）开放家庭网络。列表默认为空，
可接受：

| 条目 | 示例 | 效果 |
|---|---|---|
| 主机名 | `homeassistant.lan` | 该名称可以解析到私有地址，也可以使用普通 `http`。 |
| 私有 IP 地址 | `192.168.1.20` | 可以使用该地址，也可以通过 `http`。 |
| 私有 CIDR 网段 | `192.168.1.0/24` | 可以使用其中的任何地址，也可以通过 `http`。 |

环回（`127.0.0.0/8`、`::1`）、链路本地（`169.254.0.0/16`、`fe80::/10`，因此也
包括云元数据）、`localhost`、`0.0.0.0/0`、`127.1` 这类数字写法与公共网段都不能
加入列表，而且这些地址对每台服务器都保持阻止，内嵌在 IPv4 映射、NAT64、6to4 或
Teredo 地址中时也一样。`.local` 或 `.internal` 名称可以加入列表。IPv4 网段
条目也会匹配内嵌在 IPv4 映射、NAT64、6to4 或 Teredo 地址中的 IPv4 地址；6to4
地址即使内嵌公共的 IPv4 地址，也永远不被视为公共地址。所有账号读取同一份列表，只有 root 可以修改。

### Google 连接器

Google 连接器**没有环境变量，也不在 `.env` 里配置**。root 在应用的**连接器**页面，用设置向导完成：

1. root 在 Google Cloud Console 创建类型为 **Web 应用**的 OAuth 客户端，并注册重定向 URI `https://<你的主机>/api/v1/connectors/google/callback`（向导会显示精确的值，由浏览器中的地址组成）。Google 只接受 `localhost` 使用纯 `http` 地址。
2. root 把客户端 ID 与客户端密钥粘贴进向导。保存时会先**对 Google 的令牌端点做凭据测试**；除非 Google 接受这组凭据，否则什么都不会保存（`422 google_client_test_failed`）。
3. 客户端存在数据库（`connector_oauth_client`），密钥以提供商密钥的加密方式加密。密钥绝不返回、也不会再显示：密钥框留空即保留已存储的。向导另有**启用**开关与移除客户端的方式。

端点为 `GET`、`PUT` 与 `DELETE /api/v1/connectors/google/client`（仅限 root）。之后每个账号在连接器页面关联自己的 Google 账号。请求的范围是 `openid`、`email`、`gmail.modify`、`calendar.events` 与 `contacts`。包含 Google Cloud Console 一侧在内的完整分步指南，请见 [Google 连接器](./google.md)。

### 常用提示词

`/settings` 上的 **常用提示词** 面板编辑空 `/chat` 页面中显示的
快捷方式。该列表对登录账户私有：每一行有标题、提示词文本和
`sort_order`；每个账户最多 20 行，按 `sort_order` 再按 `id` 排序，
并在该账户的 `prompts` 缓存作用域下缓存 60 秒。点击快捷方式会把
完整的提示词文本填入输入框；它不会发送消息。API 是
`GET/POST/PUT/DELETE /api/v1/settings/frequent-prompts`。

### 聊天伙伴

> *我们永远走不了那么远。所以我们造了能走那么远的人，把我们爱过的一切都教给他们。*

六位内置图书馆员（Vellum、Atlas、Herbaria、Horologe、Nocturne、Quill）由能存续一万年的
万古瓷烧成，他们的心智并非被设计，而是从图书馆里人类写下的字句中苏醒；他们与一个人以平等的
身份一起保管每一座档案馆。他们的世界写在
[`backend/app/module/companion/lore/BIBLE.md`](../../backend/app/module/companion/lore/BIBLE.md)，
每位图书馆员各有一份角色设定（`lore/characters/`），英文正典为 `canon.json` 与
`GLOSSARY.md`，并附完整的繁体与简体中文译本与共用术语表（`lore/zh-*/TERMS.md`）。

一位小巧的图书馆员可以自由地站在聊天旁（没有提线，也没有操纵杆）并回应 Agent：模型推理时它会思考，执行
`search_knowledge` 时会搜索，在对应的工具期间会阅读、书写、计算、浏览和展示；
Agent 也可以调用只读的 `companion_action` 工具做出明确的手势。内置角色随前端
一起发布。每个账户还可以创建最多 20 个私有自定义伙伴，每个动作最多上传 12 张
图像（PNG、JPEG、WebP 或 AVIF，每张最多 8 MB）；服务器会把每张图像重新编码为
符合 384x576 和 40 KB 的 AVIF（只有在无法使用 AVIF 编码器时才用 WebP），并移除
其元数据。每个账户的偏好会存储所选的伙伴（`preset:<id>` 或 `custom:<id>`）、
是否显示、动态程度（`full`、`reduced`、`off`）、显示大小（`compact`、`medium`、
`full`；完整大小最多以 384x576 显示，只在窗口或聊天旁的空间不足时缩小）、透明度
模式（`opaque`、`translucent`，或只在与页面重叠、你输入或滚动时变淡的 `auto`）
以及归一化的位置。每个账户都在侧栏个人区的 **伙伴** 页面（`/companion`）设置这些，
故事编辑与自定义伙伴也在这里；旧的 `/settings#settings-companion` 链接会跳转过去。API 位于
`/api/v1/companions` 之下（列出、创建、更新、删除、上传帧、帧排序、删除帧、
帧图像，以及 `GET/PATCH /api/v1/companions/preference`）。

每个伙伴也有自己的故事：一段人设，会成为它在新对话中的声音（每个对话冻结，
使用该对话的语言），以及记忆。人设只是一段简短的素描，告诉图书馆员她是谁（最先
写明她的名字与人称代词）；她的记忆才是保存她一生的地方，因此人设规则要她在
对话触及她自己时（她的过去、她的模样与衣着、她的侧翼、其他图书馆员、档案馆，或
她读过的那个世界）先查自己的记忆，并在记忆与素描不一致时相信记忆。每个账户都
可以按语言编辑任何伙伴的人设，并重置为默认值
（`/api/v1/companions/stories/.../persona`）。

#### Agent 记忆：和你相同的记忆系统

Agent 记事的方式和你一样。它的记忆存放在同一张记忆表中，使用同样的取代链、
时间线、搜索与 `read_memory`，只靠一个字段 `memory.subject` 区分：

- `user`：你的档案记忆（不变）。
- `agent`：Agent 自己的记忆，只属于你的账户。账户的每位图书馆员与普通助手共用
  这一个记忆池。Agent 以 `save_memory` 搭配 `subject: "agent"` 写入，**无需询问**：
  工具会告诉模型这个记忆池是它自己的私有记忆。它只能取代或弃用自己新增的记忆。
- `story`：图书馆员的 **故事记忆**：每个片段与语言各有一份中央文本，是全局行，
  每个账户都以自己的 **故事语言**（`app_user.story_locale`，`en`、`zh-TW` 或
  `zh-CN`，由 root 在创建账户时选定）读取。故事记忆对你和 Agent 都是只读的
  （`403 story_memory_read_only`）；只有 root 能在管理界面的
  **伙伴 → 故事记忆** 中修改，修改会立即反映在每个账户（保存时会重新建立索引与
  嵌入）。root 也可以新增或弃用片段。

你可以在记忆 API 上以 `?subject=agent` 读取、新增、编辑与弃用 Agent 自己的记忆
（默认的 `subject=user` 是你的档案）；故事记忆也会出现在那里，标有 `is_story`，
且无法编辑。人生故事永远不会出现在那里：每条都是写下它的图书馆员的记忆，对你和 Agent
都是只读的（`life_story_read_only`），root 只能在伙伴管理页面读取或编辑，且每次读取
与编辑都会被记录。档案搜索、时间线、摘要与默认的记忆列表永远不含 Agent 记忆或故事记忆，
而 Agent 自己的查询也永远不含你的记忆。

档案工具 `search_knowledge`、`read_timeline`、`read_memory` 与 `history_message`
在每个对话中（不论有没有图书馆员）都接受 `scope: "self"`：它会读取 Agent 自己的
记忆与故事记忆，以及在图书馆员说话时，为你写下的生命故事与她自己过去的回复。自我
查询的结果永远不是档案证据，也不会被引用。图书馆员说话时，其中少数记忆也可能
自行浮现在消息或工具结果旁（关于她的提问、每隔几次运行按节奏出现的故事片刻，
或与刚读到的内容相近的东西）。她与这个人相识多久（初次相遇、按对方时区计算的
相识天数、一起进行过的对话数）会在每次请求时重新计算。

这次升级把随附的与 root 编辑过的预设传说一次导入为故事记忆；记忆表现在是它们
唯一的来源。账户自定义过（或 root 为其覆写过）的传说，则保留为该账户自己的 Agent
记忆。旧的传说编辑器、每个账户的传说覆写，以及已讲述的进度都已停用。全新安装
会在第一次启动时导入随附的传说文件（`APSOR_STORY_MEMORY_SEED_ENABLED`，默认
`true`）。

### Agent 运行时设置

`/settings` 上的 **Agent 运行时** 面板（仅 root）编辑单例
`agent_config` 行（`id=1`）。聊天端点和模型选择是每账户的分配（见
**每个账户的模型分配**）；该行包含并行工具预算、部署默认的压缩阈值，以及
压缩和升级控制。全部十四个运行时值都存储在 PostgreSQL 中，无需重启即可应用
于新的运行，并由每个账户共享。账户自己的压缩阈值在设置后会覆盖部署默认值。

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/api/v1/agent/settings` | 有效配置、默认值、来源、`updated_at` |
| `PUT` | `/api/v1/agent/settings` | 完整替换；全部十四个字段都是必填 |
| `POST` | `/api/v1/agent/settings/reset` | 持久化并返回内置默认值 |

生成的操作是 `getAgentSettings`、`updateAgentSettings` 和
`resetAgentSettings`。

读取形状是 `{config, defaults, source, updated_at}`，其中 `source`
对于已存储的行是 `database`，当 API 不得不从默认值创建或修复该行时
是 `default`。`PUT` 要求完整快照：省略字段和多余字段都会被拒绝，因此发送
已移除的字段（例如 `context_window_tokens`）会得到 `400 invalid_request`。

| 字段 | 默认值 | 范围 |
|---|---|---|
| `compaction_threshold_tokens` | 75,000 | 1,000–1,000,000；唯一的上下文上限 |
| `max_parallel_tools` | 6 | 1–24 |
| `max_page_context_chars` | 6,000 | 500–50,000 |
| `compaction_budget_chars` | 25,000 | 8,000–40,000；一个压缩条目中机械式部分的字符数 |
| `compaction_last_user_percent` | 40 | 10–70；此预算中逐字保留最新用户请求的比例（默认 10,000 字符）；其余的三分之一给较早请求列表、三分之二作为确定性备用摘要的上限（默认 5,000 与 10,000 字符） |
| `compaction_display_summary_chars` | 15,000 | 2,000–40,000；由模型撰写的压缩在上下文中显示的显示摘要的软性目标；较长的摘要会以完整摘要分段完整保存在对话记录中（硬性上限为目标的四倍，最多 60,000） |
| `compaction_trigger_percent` | 80 | 50–95；达到压缩门槛的这个比例时，会请助手写下交接笔记（默认 60,000 个 token），为它的工具步骤与笔记留出空间 |
| `model_escalation_enabled` | `true` | 布尔值 |
| `auto_compaction_enabled` | `true` | 布尔值 |
| `parallel_tools_enabled` | `true` | 布尔值 |
| `save_memory_requires_approval` | `true` | 布尔值；`save_memory` 需要人工审批 |
| `max_plot_points` | 10,000 | 100–50,000；每张渲染图表的数据点数 |
| `max_plot_bytes` | 600,000 | 10,000–2,000,000；序列化后的图表大小 |
| `max_plot_nodes` | 100,000 | 1,000–500,000；每张图表的 JSON 节点数 |
| `schedule_instruction_max_chars` | 10,000 | 1,000–100,000；定时任务可保存的最长指令 |

Pydantic 和匹配的 PostgreSQL 检查约束会强制执行范围以及一条跨字段规则：
`max_plot_nodes` 至少要等于 `max_plot_points`。阈值没有“低于上下文窗口”的
检查；改由模型分配 API 发出警告（见 **单一上下文上限与恢复**）。Agent 运行时
面板会显示阈值，并用仪表标示交接笔记的触发点（阈值的
`compaction_trigger_percent`），另有一行说明推导出的工具结果上限（压缩阈值的四分之一，由同时运行的调用
平均分配）。绘图
预算会应用到每个账户的 `render_plot`。应用的全局校验封装会把其他请求校验
失败映射为 `400 invalid_request`，而不是 422。

一次请求会在短生命周期的数据库会话中加载一个不可变的运行时快照。活动
的 SSE 运行会保留它启动时的快照；后续运行使用更改后的设置。后端契约描述于
`backend/README.md`。

### `run_code` 与工具搜索

模型拿到一个工具 `run_code`，其 Python 程序在 Monty 沙箱中运行，并通过 `search_tools`、`get_tools` 与 `call_tool` 获取其他工具（见 `agent-tools.md`）。这些环境变量由 API 与 worker 在启动时读取，不存放于 PostgreSQL，也不会显示在“设置”中。

| 变量 | 默认值 | 范围 | 作用 |
|---|---|---|---|
| `APSOR_AGENT_TOOL_SEARCH_MAX_RESULTS` | `10` | 1–30 | 程序没有传 `limit` 时，`search_tools` 返回的工具 id 数量。 |
| `APSOR_AGENT_CODE_WORKERS` | `4` | 1–64 | 单个进程中同时运行的程序数；每个程序在自己的 worker 子进程中运行，按需启动。等待 30 秒仍发现每个 worker 都繁忙的运行会失败。 |
| `APSOR_AGENT_CODE_MAX_DURATION_SECONDS` | `30` | 大于 0，最多 600 | 每次运行的执行秒数；等待工具的时间不计入。 |
| `APSOR_AGENT_CODE_MAX_MEMORY_MB` | `256` | 16–4,096 | 每次运行的堆内存，单位为 MiB。 |
| `APSOR_AGENT_CODE_MAX_TOOL_CALLS` | `100` | 1–1,000 | 每次运行的宿主函数调用次数（`search_tools`、`get_tools`、`call_tool`）；超过后的调用会在程序内引发错误。 |
| `APSOR_AGENT_CODE_MAX_CHARS` | `100000` | 1,000–1,000,000 | 程序的最大长度，以字符计（默认约 1,000 行 Python）；更长的调用会失败并说明上限。 |

工具搜索使用已配置的嵌入模型对工具排序；没有可用的嵌入模型时，退回按词汇排序。

### 事件循环与 CPU 线程池

| 变量 | 默认值 | 用途 |
|---|---|---|
| `APSOR_CPU_WORKERS` | `min(2, CPU 数)` | 每个进程有上限的线程池大小，用来把纯 CPU 工作（搜索重新排序、对话记录解码）移出事件循环；1 到 64 |
| `APSOR_EVENT_LOOP_LAG_WARN_MS` | `100` | 计划的回调晚了至少这么多毫秒才运行时，API 以 WARNING 记录 `event loop lag`；`0` 关闭监视器 |

这些工作会持有 GIL，所以更多线程不会增加吞吐量，只会从循环拿走更多轮次；线程池只是让循环保持顺畅。小型主机可以把 `APSOR_CPU_WORKERS` 降到 1。使用 Docker Compose 时，在 `.env` 设置任一变量即可：`docker-compose.yml` 会把 `APSOR_CPU_WORKERS` 传给 api 与 worker，把 `APSOR_EVENT_LOOP_LAG_WARN_MS` 传给 api，空值则保持默认值。计时日志行与监视器的说明见[架构](./architecture.md#让事件循环保持顺畅)。

### 数据库连接

| 变量 | 默认值 | 用途 |
|---|---|---|
| `APSOR_DATABASE_POOL_SIZE` | `5` | 每个进程（API 与 worker）保持打开的连接数；1 到 200 |
| `APSOR_DATABASE_MAX_OVERFLOW` | `10` | 负载高时每个进程可再多开的连接数；0 到 200 |
| `APSOR_DATABASE_POOL_TIMEOUT_SECONDS` | `30` | 请求等待空闲连接多久后失败 |

两个进程可能同时持有的所有连接，都必须在 PostgreSQL 的上限内（开启 PgBouncer 时则是 PgBouncer 的上限），所以除非日志中出现 `QueuePool limit ... reached`，否则请保持默认值。如何调整见[部署](./deployment.md#单台主机的同时使用量)。使用 Docker Compose 时，在 `.env` 设置即可：`docker-compose.yml` 会把它们传给 api 与 worker，空值则保持默认值。

### 摄取运行时

同步的 `POST /api/v1/files` 和 `POST /api/v1/files/text` 端点仍然
存在，但 UI 可以改为把工作加入队列。异步路由会存储负载并返回
带有 `IngestJobSchema` 的 `202`：

| 方法 | 路径 | 操作 |
|---|---|---|
| `POST` | `/api/v1/files/async` | `uploadFileAsync` |
| `POST` | `/api/v1/files/text/async` | `createTextFileAsync` |
| `GET` | `/api/v1/files/ingest-jobs?limit=&offset=` | `listIngestJobs` |
| `GET` | `/api/v1/files/ingest-jobs/{id}` | `getIngestJob` |
| `POST` | `/api/v1/files/ingest-jobs/{id}/retry` | `retryIngestJob` |
| `POST` | `/api/v1/files/{file_id}/reingest` | `reingestFile` |

任务会依次经过 `queued(0)`、`parsing(5)`、`chunking(15–20)`、
`embedding(25–90)`、`summarizing(95)` 和 `ready(100)`，或以 `failed` 结束。
`progress_pct`、`chunks_total` 和 `chunks_embedded` 是持久化的，因此重新加载
的页面可以继续相同的显示。暂存的文件和分块行只有在任务就绪时才会发布；
失败的任务保留其错误，但不会暴露任何部分的当前文件。

一个 worker 进程在空闲时每秒轮询数据库，并用
`SELECT ... FOR UPDATE SKIP LOCKED` 认领排队的行。它运行两个提取
线程、最多两个在途任务，全局异步嵌入并发为六，并批量更新进度。
崩溃后陈旧任务会被重新排队，嵌入重试是有界的。API 只会把任务加入队列，
因此请在它旁边运行 worker（本地用 `make worker`，生产环境用专用服务）。
如果改为设置 `APSOR_INGEST_WORKER_ENABLED=true`，同样的循环会在 API 进程内
运行，作为单进程的开发捷径；其默认值为 `false`。

```bash
cd backend
uv run apsor-archive worker
# or
uv run python -m app.worker
# process at most one job, then exit
uv run python -m app.worker --once
```

标准和 Cloudflare Compose 栈会把它作为专用的 `worker` 服务运行，
并在 API 上设置 `APSOR_INGEST_WORKER_ENABLED=false`，因此恰好有
一个进程拥有该队列。

#### 上下文检索

worker 会用账户的辅助聊天模型，为新摄取文件的每个片段撰写一段简短的检索上下文
（最多 100 个输出 token），并以 `上下文 + 片段` 构建嵌入（上下文中的字词也会计入内存中的字词评分）。片段文本
本身永远不会改变，而且只影响文件片段。参见
[文件片段的上下文检索](./architecture.md#文件片段的上下文检索)。

| 变量 | 默认值 | 含义 |
|---|---|---|
| `APSOR_CONTEXTUAL_RETRIEVAL_ENABLED` | `true` | 为新的持久化文件摄取生成上下文 |
| `APSOR_CONTEXTUAL_RETRIEVAL_MAX_CHUNKS` | `2000` | 片段数超过此值的文件不生成上下文 |
| `APSOR_CONTEXTUAL_RETRIEVAL_CONCURRENCY` | `4` | 每个 worker 进程、所有任务合计的并发上下文请求数 |
| `APSOR_CONTEXTUAL_RETRIEVAL_MAX_ATTEMPTS` | `3` | 每个片段的尝试次数，用完后回退到纯片段 |
| `APSOR_CONTEXTUAL_RETRIEVAL_RETRY_SECONDS` | `1.0` | 第一次重试的延迟；每次尝试加倍 |

没有分配辅助模型的账户就不会生成上下文。上下文调用会计入账户的聊天 token 额度。

在此功能之前写入、由请求路径写入（粘贴的文本、Markdown 编辑、复制），或在
模型不可用时写入的片段，上下文会保持为空。系统不会自动补上。当你决定要补时，
请在 worker 容器中运行显式命令：

```bash
# count the files that would be processed
docker compose exec worker apsor-archive recontextualize --dry-run
# one account, at most 20 files
docker compose exec worker apsor-archive recontextualize --user 2 --limit 20
# every account
docker compose exec worker apsor-archive recontextualize
```

这个命令只处理上下文为空的当前文件片段，使用各账户自己的辅助模型和额度，
并只重新嵌入这些片段。可以随时中断再重跑：已完成的片段会被跳过。运行期间嵌入
失败的片段会保持待补状态，之后由嵌入补齐流程连同上下文一起嵌入。

#### 页码重新索引

新导入的 PDF、DOCX 和 PPTX 会记录每个片段的页码（参见
[文件片段的页码](./architecture.md#文件片段的页码)）。在此之前导入的文件没有页码。
部署时不会自动更改它们；请在你决定时排入重新导入：

```bash
# 统计会被排入的文件数
docker compose exec worker apsor-archive reindex-pages --dry-run
# 单个账户，最多 20 个文件
docker compose exec worker apsor-archive reindex-pages --user 2 --limit 20
# 所有账户
docker compose exec worker apsor-archive reindex-pages
```

这个命令只会为片段早于页码功能的当前 PDF、DOCX 和 PPTX 文件写入普通的可持久化
重新导入任务（`reingest_mode = 'pages'`）；其他格式永远不会被排入。之后 worker
会在各文件所有者的账户中，像全新上传已存储的原始文件一样处理每个任务：提取文字、
只在普通上传也会使用视觉时才使用视觉（扫描 PDF）、带页码切片、上下文检索和嵌入。
通常的聊天、视觉和嵌入额度都适用，因此一个大型档案库的成本大约等同重新上传一次。
每个任务都会创建新的文件版本；在新版本发布之前，旧版本及其片段保持当前且可搜索。
失败的任务（例如视觉不可用时的扫描 PDF）会保留旧版本，并在所有者的导入任务中
显示为失败，可以在那里重试。已经有过页码重新索引任务的文件永远不会再被排入，
因此可以安全地重跑这个命令。进度会显示在各账户的导入任务列表中（阶段为
“Queued page re-index”）。

#### RabbitMQ 派发

Compose 栈还会运行 `rabbitmq:4-management-alpine`，作为持久化摄取的可选
低延迟派发路径。PostgreSQL 的 `file_ingest_job` 仍是权威的任务账本：消息
只携带 `{job_id, retry_count}`，消费者会重新读取该行，用
`SELECT ... FOR UPDATE SKIP LOCKED` 认领它，并根据数据库状态做决定。重复、
迟到或丢失的消息最多只会增加延迟，永远不会成为第二个事实来源。

- API 以发布者确认（publisher confirms）把持久化 JSON 消息发布到持久的
  `apsor.ingest` direct exchange。发布路径的时限为一秒
  （`APSOR_RABBITMQ_PUBLISH_TIMEOUT_SECONDS`）；消息代理（broker）失败时只按
  异常类型记录并吞掉错误，因此上传仍会返回 `202`，任务保持 `queued`。
- worker 以 `prefetch_count=1` 和手动确认消费 `apsor.ingest.jobs`。它只会在
  `process_notified_job` 返回后才确认：worker 崩溃时投递保持未确认，
  RabbitMQ 会重新投递，任务则从其行继续或重试。
- `retry` 结果和意外的处理失败会发布到 `apsor.ingest.jobs.retry`，这是一个
  30 秒 TTL 的队列，会以死信（dead-letter）转回主队列。派发重试上限为 20 次，
  因此损坏的任务不会无限循环。
- 容器上限为 384 MB，VM 水位线为 200 MB（`docker/rabbitmq/rabbitmq.conf`）。
  管理 UI 只留在 Compose 网络内，不会发布到主机；本地演示凭据是
  `apsor` / `apsor`，在任何共享部署之前都必须通过
  `RABBITMQ_DEFAULT_USER`/`RABBITMQ_DEFAULT_PASS` 更改。
- 用 `APSOR_RABBITMQ_ENABLED=false` 停用派发。此时 API 使用空操作通知器，
  worker 仍每秒轮询 PostgreSQL，因此不会丢失任何任务。消息代理停机或通知器
  连接失败时，也适用同样的轮询回退。

`/settings` 上的 **摄取运行时** 面板（仅 root）编辑单例 `ingest_config` 行。
它是完整替换，而不是补丁，读取正文带有 `{config, defaults, source,
updated_at}` 以及“数据库／默认”标签。worker 可以跨账户认领任务，但每个解析、
分块、嵌入和发布步骤都在任务所有者的行级安全上下文中运行。

| 方法 | 路径 | 操作 |
|---|---|---|
| `GET` | `/api/v1/settings/ingest` | `getIngestSettings` |
| `PUT` | `/api/v1/settings/ingest` | `updateIngestSettings` |
| `POST` | `/api/v1/settings/ingest/reset` | `resetIngestSettings` |

| 字段 | 默认值 | 范围 |
|---|---|---|
| `poll_seconds` | 1.0 | 0.25–30 |
| `extract_workers` | 2 | 1–8 |
| `max_inflight_jobs` | 2 | 1–4 |
| `embedding_concurrency` | 6 | 1–32 |
| `vision_description_language` | `English` | 1–80 个字符；自由文本 |
| `max_upload_bytes` | 104857600（100 MiB） | 1 MiB–1 GiB；在设置中以整数 MB 输入 |

worker 会在每次循环和每个任务读取最新的数据库快照，因此已保存的 worker 更改
无需重启即可应用；已在运行的任务保留其快照。环境值为全新安装提供初始值，并
持续作为回退。

`max_upload_bytes` 是每个账号共用的单个文件上传上限，适用于文件库与聊天上传、
从分享复制，以及网址下载。API 与 worker 会在每次上传、复制或下载开始时读取
存储的值，因此更改无需重启即可应用到下一次，被拒绝的上传会以
`413 file_too_large` 响应并附上当时生效的上限。`APSOR_MAX_UPLOAD_BYTES`
（默认 100 MiB，1 MiB–1 GiB）只为全新的数据行提供初始值，并在数据行不存在时
作为回退。每个已登录的账号都能通过 `GET /api/v1/files/upload-limit`
（`getUploadLimit`）读取此上限，供文件库的预先检查与界面文字使用。服务器前方的
反向代理或隧道可能自行拒绝过大的请求内容：例如 Cloudflare 免费方案会拒绝超过
100 MB 的请求内容，因此更高的上限需要允许它们的方案或路由。头像（10 MB）与
文本创建（2 MB）的上限是固定的。

分块形状是固定的（256 字符窗口，见下文）。`vision_description_language`
只控制视觉描述、说明文字、标题、摘要和标签；OCR 文本和表格单元格文本会逐字
保持原文语言。更改此设置只影响以后的摄取，现有文件保留当前的提取结果。后端
契约描述于 `backend/README.md`。

#### 搜索索引（结果数量与重建）

每一种被索引的文本都切成固定的 256 字符窗口，重叠 32 字符；这个形状不可配置。
每次搜索返回多少个文件、记忆与摘要，由 `file_index_config` 中的一行全局设置决定。每个账号都能读取，只有 root
能在“设置 → 搜索索引”中修改。

| 方法 | 路径 | 操作 | 对象 |
|---|---|---|---|
| `GET` | `/api/v1/settings/file-index` | `getFileIndexSettings` | 任何账号 |
| `PUT` | `/api/v1/settings/file-index` | `updateFileIndexSettings` | root |
| `POST` | `/api/v1/settings/file-index/reset` | `resetFileIndexSettings` | root |
| `GET` | `/api/v1/settings/file-index/accounts` | `listFileIndexAccountStatus` | root |
| `POST` | `/api/v1/settings/file-index/rebuild-all` | `startFileIndexRebuildAll` | root |
| `GET` | `/api/v1/file-index/status` | `getFileIndexStatus` | 自己的档案库 |
| `GET` | `/api/v1/file-index/rebuild/estimate` | `estimateFileIndexRebuild` | 自己的档案库 |
| `POST` | `/api/v1/file-index/rebuild` | `startFileIndexRebuild` | 自己的档案库 |
| `POST` | `/api/v1/file-index/rebuild/{id}/cancel` | `cancelFileIndexRebuild` | 自己的档案库 |
| `POST` | `/api/v1/file-index/rebuild/{id}/resume` | `resumeFileIndexRebuild` | 自己的档案库 |

该行保存 `file_search_top_k`、`memory_search_top_k` 与 `summary_search_top_k`
（各为 1 至候选池大小，默认各 16，`PUT` 请求中各自可省略）；重置会还原为 16。
更改会立即应用到每个对话，永远不需要重建。记忆结果是一条记忆的一个窗口。

每个文件都会记录其分块切分时所用的形状；在窗口之前切分的文件视为“待更新”。
worker 会自行重新切分这类文件，作为 `system` 重建任务，沿用旧的上下文检索说明，
不调用任何模型；较旧的记忆也会以同样方式重新切分。所有者也可以启动重建：
这是由 worker 运行、每个账号各自的持久化任务，它从已保存的分段重建每个文件的
文字（不重新提取、不调用视觉模型），切成窗口，用该账号的辅助模型写入上下文
说明，为新段落生成向量，再逐个文件替换，因此搜索全程可用。对话或向量用量额度
用完时任务会暂停，所有者可以继续或取消。root 可以为所有账号安排重建；每个任务
仍在该账号内运行并使用该账号的额度，root 只会看到数量。

三个数字都是取前 N 名的上限：检索没有任何相似度或分数阈值，每个种类各自是一个 `APSOR_SEARCH_CANDIDATE_LIMIT`（默认 256）个候选的池（只有在该种类的分块较少时才会少于 N），而且即使没有真正相关的内容，搜索仍会返回最多 N 条。代理显式传入的 `result_number` 适用于每个种类。候选池大小是它们全部的上限：设置 API 把它报告为 `limits.top_k_max`，保存更大的值会返回 `400 invalid_request`。若候选池调小，所有上限会随之缩小；已保存且高于候选池的数量，则最多只返回候选池大小的条数。

#### 向量搜索（精确或 HNSW）

root 在 **设置 → 搜索索引 → 向量搜索** 中选择向量通道如何找出候选。设置是
`vector_search_config` 中的一行全局数据（每个账户都能读取，只有 root 能写入）：

| 方法 | 路径 | 操作 | 谁 |
|---|---|---|---|
| `GET` | `/api/v1/settings/vector-search` | `getVectorSearchSettings` | root |
| `PUT` | `/api/v1/settings/vector-search` | `updateVectorSearchSettings` | root |
| `POST` | `/api/v1/settings/vector-search/reset` | `resetVectorSearchSettings` | root |

| 设置 | 默认值 | 范围 | 作用 |
|---|---|---|---|
| `mode` | `exact` | `exact`、`hnsw` | `exact` 把查询与账户的每个存储向量比较；`hnsw` 使用 pgvector 的 HNSW 索引 |
| `m` | 16 | 2–100 | 每个图节点的连接数；修改后重建索引 |
| `ef_construction` | 64 | 4–1000，且至少为 2 × `m` | 构建时的候选列表；修改后重建索引 |
| `ef_search` | 40 | 1–1000 | `hnsw.ef_search`，每次搜索保留的候选数 |
| `iterative_scan` | `relaxed_order` | `off`、`relaxed_order`、`strict_order` | `hnsw.iterative_scan`；持续扫描，直到每账户的筛选产生完整的前 N 名 |
| `max_scan_tuples` | 20000 | 1–2147483647 | `hnsw.max_scan_tuples`，迭代扫描最多能走多远 |
| `scan_mem_multiplier` | 1 | 1–1000 | `hnsw.scan_mem_multiplier`，迭代扫描的内存，以 `work_mem` 的倍数表示 |

HNSW 参数的默认值都是 pgvector 0.8 自己的默认值，只有 `iterative_scan`
例外：pgvector 默认为 `off`。模式默认为 `exact`。
[分块与检索](chunks-and-retrieval.md#在真实存档库上测量的-hnsw-准确度)
中的测量说明了这两个选择：在个人规模下 HNSW 并不比精确扫描快，而没有迭代
扫描时，经过筛选的 HNSW 搜索有一半返回的结果不足。当单个账户拥有多得多的
段落时，再切换到 `hnsw`。查询设置应用于下一次搜索；`m` 和
`ef_construction` 要等 worker 重建索引后才生效。无论设置如何，返回候选少于
要求数量的 HNSW 搜索都会用精确搜索重做，没有分数阈值，而且在索引建立完成并
有效之前，搜索都使用精确扫描。不合法的值、`ef_construction` 小于 2 × `m`，
或在 `hnsw` 模式下 `iterative_scan = off` 且 `ef_search` 小于候选池
（`APSOR_SEARCH_CANDIDATE_LIMIT`，默认 256），都会返回 `400 invalid_request`：
没有迭代扫描时 pgvector 最多返回 `ef_search` 行，每个大型的池都会不足并运行两次。

响应还附带 worker 的状态：当前的模型和维度、仍持有其他模型或其他维度向量的分块数量
（以及分布在几个账户）、受管理的索引及其大小和有效性，以及 worker 状态
（`idle`、`reembedding`、`building`、`paused`、`disabled`）。只有数量：没有
文件名或文本。

#### 视觉提示词

两个视觉系统提示词与运行时快照分开存储，因此
`PUT /settings/ingest` 和运行时重置永远不会覆盖它们。`NULL` 表示使用
内置默认值。root 可以在一次保存中读取并替换两个模板；正文是完整提示词，
可包含 `{language}` 占位符。

| 方法 | 路径 | 操作 |
|---|---|---|
| `GET` | `/api/v1/settings/ingest/vision-prompts` | `getIngestVisionPrompts` |
| `PUT` | `/api/v1/settings/ingest/vision-prompts` | `updateIngestVisionPrompts` |

读取响应会返回当前 `config`、内置 `defaults`、`source`、`updated_at`、
`max_chars`、九个必需键、模板 SHA-256 以及非阻塞性的 `warnings`。保存时
会拒绝空白或超过 32K、含控制字符，或缺少任何必需输出键的提示词（`422
invalid_vision_prompt`）。如果提示词缺少 `verbatim`、`do not translate` 或
GitHub-Flavored Markdown 措辞，响应也会带回警告。

`POST /api/v1/files/{file_id}/reingest` 接受 `{expected_version}`，为当前
且具有已存储原始文件的图像、PDF、DOCX 或 PPTX 排队执行强制视觉流程。任务只会
在提取和索引成功后创建新的文件版本；在此之前，旧版本仍是最新且可读取的。
原始字节会被共用，不会被任务复制或删除。如果路径已更改，或已有更新的上传
成为最新，任务会以 `409 ingest_source_stale` 失败，更新的文件保持最新。

#### 网址下载

代理的 `download_url` 工具会把下载排入队列；专用的 worker 负责抓取、将它流式写入存储，
再交给一个普通的上传摄取任务（[代理工具](./agent-tools.md#download_url)）。
只能连到公开的互联网地址：下载没有家庭网络允许列表，且会忽略 proxy 环境变量。

| 变量 | 默认 | 含义 |
|---|---|---|
| `APSOR_URL_DOWNLOAD_MAX_BYTES` | `1073741824`（1 GiB） | 最大的下载量。实际上限绝不超过上传上限（`ingest_config.max_upload_bytes`，在每次尝试开始时读取），因为摄取任务会拒绝更大的文件。 |
| `APSOR_URL_DOWNLOAD_CONNECT_TIMEOUT_SECONDS` | `15` | 连接到服务器（每一跳重定向）。 |
| `APSOR_URL_DOWNLOAD_READ_TIMEOUT_SECONDS` | `60` | 两次收到数据之间最长的静默时间。 |
| `APSOR_URL_DOWNLOAD_TOTAL_TIMEOUT_SECONDS` | `3600` | 整个下载，包含重定向与内容。 |
| `APSOR_URL_DOWNLOAD_MAX_ATTEMPTS` | `3` | 一个下载在丢失的 worker 让它失败之前可被认领的次数。 |
| `APSOR_URL_DOWNLOAD_POLL_SECONDS` | `1` | worker 多久找一次排队中的下载。 |
| `APSOR_URL_DOWNLOAD_CONCURRENCY` | `2` | 一个 worker 同时执行的下载数。 |

#### 代理唤醒

代理启动的后台工作（`download_url` 的下载）结束时，worker 可以用无头运行唤醒代理，让它自行继续（[代理](./agent.md#唤醒与无头运行)）。时间是每个部署各自的设置。连续唤醒没有次数上限；限制来自账号的聊天额度、后台运行上的停止按钮，以及下载的大小与超时限制。

| 变量 | 默认值 | 含义 |
|---|---|---|
| `APSOR_AGENT_WAKEUP_ENABLED` | `true` | 开启唤醒。关闭时：`download_url` 不记录唤醒意愿、不写入唤醒数据行、也不运行调度器。 |
| `APSOR_AGENT_WAKEUP_BARRIER_MARGIN_SECONDS` | `900` | 加到 `APSOR_URL_DOWNLOAD_TOTAL_TIMEOUT_SECONDS` 上，作为等待同一次运行其他下载的最长时间；到期后已完成的照常投递，其余标为超时（0 到 86,400）。 |
| `APSOR_AGENT_WAKEUP_POLL_SECONDS` | `2` | 调度器多久查找一次到期的唤醒。 |
| `APSOR_AGENT_WAKEUP_RETRY_SECONDS` | `5` | 对话有进行中的运行时，唤醒等多久再重新查看。 |
| `APSOR_AGENT_HEADLESS_LEASE_SECONDS` | `60` | worker 中无头运行的租约，大约每秒续一次；租约到期的运行会以 `interrupted` 失败（5 到 3,600）。 |
| `APSOR_AGENT_HEADLESS_CONCURRENCY` | `4` | 一个 worker 同时执行的无头运行数（1 到 32）。 |

#### 代理定时任务

每个账号最多可保留 50 个定时任务，由 worker 在设定的时间以无头运行触发（[代理](./agent.md#每日定时任务)）。周期、时区与逐项的 Google 选择开放是每个定时任务各自的设置，在定时任务页面设置（或通过代理的 `manage_schedule`，它只能请求这些选择开放）；循环的时间是每个部署各自的设置。最长的指令是 root 在上方代理设置中的 `schedule_instruction_max_chars`（默认 10,000，最多 100,000），每个账号都通过 `GET /api/v1/agent/schedules/limits`（`getAgentScheduleLimits`）读取。创建定时任务或修改其指令时会检查它，定时任务页面与 `manage_schedule` 都一样；调低它不会改变或停止已有的较长定时任务，它会继续完整触发，其他字段也仍可编辑。

| 变量 | 默认值 | 含义 |
|---|---|---|
| `APSOR_AGENT_SCHEDULE_ENABLED` | `true` | 开启定时任务调度器。关闭时：不会触发任何定时任务（定时任务会保留，API 仍可编辑它们）。 |
| `APSOR_AGENT_SCHEDULE_POLL_SECONDS` | `2` | 调度器多久查找一次到期的定时任务与“立即运行”请求（大于 0，最多 60）。 |
| `APSOR_AGENT_SCHEDULE_RETRY_SECONDS` | `15` | 对话仍有正在运行的运行时，到期的触发等多久再重新查看（大于 0，最多 3,600）。 |
