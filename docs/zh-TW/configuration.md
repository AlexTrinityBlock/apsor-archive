# 設定

[English](../configuration.md) · **繁體中文** · [简体中文](../zh-CN/configuration.md)

### 在應用程式內設定供應商

設定頁是設定供應商的標準方式，且只有 root 帳號能編輯全域登錄。它會寫入
四張各自獨立的能力資料表，因此一種能力永遠不會覆寫另一種：

- **對話** —— `chat_provider_config`：DeepSeek、Anthropic Claude、OpenAI
  （GPT）、Google Gemini、Mistral、Z.ai GLM、任何 OpenAI 相容的對話端點，或任何
  OpenAI 相容伺服器的 Responses API（供應商種類 `deepseek`、`anthropic`、`openai`、
  `gemini`、`mistral`、`zai`、`openai-compatible`、`openai-responses`；
  `openai-compatible` 呼叫各自必填的基礎 URL 下的 `/chat/completions`，
  `openai-responses` 則呼叫 `/responses`；`openai`、`gemini`、`mistral` 與 `zai`
  種類預設使用 `https://api.openai.com/v1`、`https://generativelanguage.googleapis.com`、
  `https://api.mistral.ai` 與 `https://api.z.ai/api/paas/v4`；Z.ai 的中國大陸平台請設定
  `https://open.bigmodel.cn/api/paas/v4`）。`mistral` 使用官方 `mistralai` SDK，
  `zai` 使用官方 `zai-sdk`，因此它們的推理內容（Mistral 的 thinking 區塊、GLM 的
  `reasoning_content`）會即時顯示在對話中。對話資料列是帳號所指派的 **AI 端點**。它的
  `label` 是必填的 **AI 端點名稱**，凡是選擇或顯示該端點的地方都以它識別
  （供應商種類只是次要資訊；空白標籤會改用供應商 ID）。除了 **模型**，它還
  儲存 **推理力度**（空值表示省略該欄位）與選用的 **模型版本** 備註（最多
  64 字元，例如日期快照或發行名稱），只顯示給 root，絕不傳送給供應商。
  每個指派到該端點的帳號都使用它的模型與力度。對伺服器認得的模型，力度是
  文件所列值的下拉選單（見下文 **推理力度**）；其他模型則是最多 32 字元的
  自由文字。儲存對話端點前會先測試它（見下文 **端點儲存測試**）。它有選用的
  `max_output_tokens` 上限（256–131,072；留空則送出模型本身的最大值，見下文
  **輸出上限**），以及選用的 `supports_vision`
  覆寫（**圖像輸入**：自動、支援或不支援）。自動（`null`）讓模型目錄判斷已知
  模型，未知模型只有在 Anthropic 端點上才視為能看圖；代理的 `read_file`
  只在指派的模型能看圖時才附上圖像。
- **嵌入** —— `embedding_provider_config`：`hashing`（離線、較弱、不建議）、`openai` 或
  `openai-compatible`。託管的資料列（`openai`、`openai-compatible`）必須填寫維度。多個資料列可以組成一條鏈結，但每個使用中的資料列都
  必須使用相同的模型與維度。沒有任何使用中的嵌入資料列時，啟動會為內建的本機服務新增一列（見 **選擇嵌入模型**）。
- **網路搜尋** —— `web_search_provider_config`：Tavily、Exa 或 DeepSeek。
  多個資料列可以同時使用中，組成一條有順序的鏈結。
- **網路取得** —— `web_fetch_provider_config`：Tavily `extract`、Exa
  `contents` 或 DeepSeek `fetch`。網路搜尋與網路取得刻意分成不同資料列，
  因此它們可以使用不同的供應商或不同的憑證。

每張資料表都儲存從零開始的 `priority`，並對 `priority WHERE is_active` 設有
部分唯一索引。對嵌入、網路搜尋與網路取得而言，鏈結中的第一列是主要，其餘
是備援；只有在供應商或傳輸失敗時才會前進到下一列，且所有資料列都失敗後
操作才失敗。對話不同：每個帳號的每個插槽會指派到一個明確的對話資料列，
呼叫只會容錯移轉到該插槽明確設定的備援端點，永遠不會移轉到鏈結中的其他
資料列。嵌入備援必須共用主要的模型與維度，因為
混合向量空間會損壞每位擁有者的索引。刪除資料列不會重複使用其身分 ID。

供應商資料列屬於全域部署設定：只有 root 帳號可以列出、編輯、測試或刪除
它們，一般使用者永遠不會收到供應商祕密或全域執行階段設定。API 永遠不會
傳回明文金鑰：瀏覽器只會收到例如 `...14f8` 的提示。`APSOR_SECRET_KEY`
提供 Fernet 主金鑰。若未設定，會在 `data/.secret_key`（Docker 中為
`/data/.secret_key`）建立 `0600` 權限的金鑰檔案，因此加密值能承受重新
啟動。`APSOR_SECRET_KEY` 若是 Fernet 金鑰，會原樣使用。其他任何值都視為
通關密語，以 PyCA `cryptography` 的 Argon2id（64 MiB、3 次迭代、4 條
lane）加上隨機 16 位元組 salt 延展；salt 由第一次啟動寫入
`data/.secret_key_salt`（權限 `0600`）。相同的通關密語與 salt 檔案永遠得到
相同的金鑰，因此部署可以正常重新啟動；請把 salt 檔案與通關密語一起保存，
遺失 salt 檔案會讓已儲存的金鑰無法讀取。較早的版本以單次、無 salt
的 SHA-256 推導通關密語金鑰。這些密文仍可解密，而每次 API 與 worker 啟動
都會把剩下的密文改以 Argon2id 金鑰重新加密。詳見
[安全性](security.md#供應商金鑰加密)。`APSOR_TAVILY_API_KEY` 是兩種網路能力可選的環境備援。Exa 金鑰可以
放在已列入 gitignore 的 `.secrets/exa.env` 中，名為 `EXA_API_KEY`（或
`APSOR_EXA_API_KEY`）；加密的供應商資料列仍然優先。對話所用的同一個
`APSOR_DEEPSEEK_API_KEY` 也是 DeepSeek 網路搜尋與網路取得供應商的環境備援，
因此不需要另外的網路憑證。Anthropic 金鑰可以放在 `.secrets/anthropic.env`
中，名為 `ANTHROPIC_API_KEY`（或 `APSOR_ANTHROPIC_API_KEY`）；端點資料列上的
資料庫金鑰仍然優先。同樣地，`openai` 端點的 OpenAI 金鑰可以放在
`.secrets/openai.env` 中，名為 `OPENAI_API_KEY`（或 `APSOR_OPENAI_API_KEY`）；
`gemini` 端點的 Gemini 金鑰可以放在 `.secrets/gemini.env` 中，名為
`GEMINI_API_KEY`（或 `APSOR_GEMINI_API_KEY`）；`mistral` 端點的 Mistral 金鑰可以放在
`.secrets/mistral.env` 中，名為 `MISTRAL_API_KEY`（或 `APSOR_MISTRAL_API_KEY`）；
`zai` 端點的 Z.ai 金鑰可以放在 `.secrets/zai.env` 中，名為 `ZAI_API_KEY`（或
`APSOR_ZAI_API_KEY`）。`openai-compatible` 與 `openai-responses` 端點沒有部署金鑰，
且需要基礎 URL。端點編輯器會為兩者顯示範例：`openai-compatible` 為本機伺服器
（vLLM 伺服器 `http://192.168.1.20:8000/v1` 上的 `qwen3-32b`，或 Ollama 的
`http://localhost:11434/v1`）；`openai-responses` 則為伺服器的 API 根網址，例如
`https://api.example.com/v1`。選擇 `mistral` 或 `zai` 時，尚未手動輸入的欄位會自動
填入廠商名稱、基礎 URL、模型（`mistral-5-flash`、`glm-5.3-flash`）、文件所列的預設
推理強度，以及 GLM 的 131,072 權杖輸出上限；`zai` 端點另外提供區域選擇（國際版或
中國大陸），兩者都附有前往廠商 API 金鑰頁面的連結。編輯器可以變更既有端點的種類，
已儲存的金鑰會保留。

對話端點擁有其金鑰，而不是帳號。多個帳號可以共用一個端點，輪替或清除該
端點的金鑰會影響每個指派到它的帳號。沒有加密金鑰的資料列可以使用供應商
範圍的環境金鑰作為資料列補充，但沒有每位使用者的金鑰，也沒有部署全域的
對話備援：未指派的帳號永遠不會被另一個使用中的資料列或單獨的環境金鑰
拯救。

嵌入、網路搜尋與網路取得的優先順序為：**使用中的資料庫鏈結 → 環境 →
內建預設值**。就對話而言，帳號指派會依 ID 選取端點資料列；供應商範圍的
環境金鑰只能補足該資料列。設定頁會標示每個供應商的來源與鏈結順序。變更
嵌入模型（在設定頁，或改用另一個 Compose 嵌入服務）會被 worker 察覺，它會
自行重新嵌入由其他模型寫入的每個分塊；見[向量搜尋](#向量搜尋精確或-hnsw)。
分塊重新嵌入之前，向量搜尋會略過它，因為其他模型的向量永遠不會與新模型的
查詢比較。**重新嵌入檔案庫**（`POST /api/v1/settings/providers/embedding/reindex`）
仍可一次重新嵌入所有目前的分塊。

供應商登錄 API：

| 方法 | 路徑 | 用途 |
|---|---|---|
| `GET` | `/api/v1/settings/providers` | 四個能力群組、遮蔽提示、有順序的鏈結、重新索引建議 |
| `POST` | `/api/v1/settings/providers/{capability}` | 建立一個儲存的供應商；可選擇將其附加到鏈結 |
| `PUT` | `/api/v1/settings/providers/{capability}/{provider_id}` | 取代一個儲存的供應商，不重新排序鏈結 |
| `DELETE` | `/api/v1/settings/providers/{capability}/{provider_id}` | 刪除一個儲存的供應商並補上鏈結空缺 |
| `POST` | `/api/v1/settings/providers/{capability}/{provider_id}/activate` | 附加該資料列，或傳入 `priority=0` 使其成為主要 |
| `POST` | `/api/v1/settings/providers/{capability}/{provider_id}/deactivate` | 從鏈結移除一個資料列並補上空缺 |
| `POST` | `/api/v1/settings/providers/{capability}/deactivate` | 清除整個鏈結；嵌入／網路退回環境／預設值，對話指派則變為未啟用 |
| `POST` | `/api/v1/settings/providers/{capability}/{provider_id}/test` | 送出一個小型供應商請求並測量延遲 |
| `POST` | `/api/v1/settings/providers/embedding/reindex` | 以使用中的供應商重新嵌入每個目前的分塊 |

`{capability}` 是 `chat`、`embedding`、`web_search` 或 `web_fetch` 之一。
登錄回應會在 `providers` 快取範圍下快取 30 秒；每次供應商寫入都會更新該
範圍。

當整條鏈結都失敗時，API 與 worker 會記錄一筆經過清理的
`provider_error_notice` 資料列，root 會在帳號頁看到它。通知會在 15 分鐘的
視窗內依能力、操作與錯誤代碼去重；重複發生時 `count` 與 `last_seen_at` 會
前進。這張資料表只保存供應商中繼資料，絕不保存提示詞或典藏內容。root 可以
列出通知、解決單一通知，或全部解決：

| 方法 | 路徑 | 用途 |
|---|---|---|
| `GET` | `/api/v1/system/provider-notices?status=open\|all&limit=50` | 未解決的通知與未解決數量 |
| `POST` | `/api/v1/system/provider-notices/{notice_id}/resolve` | 解決一則通知 |
| `POST` | `/api/v1/system/provider-notices/resolve-all` | 解決所有未解決的通知 |

### 選擇嵌入模型

搜尋需要嵌入模型。一次搜尋會把你的問題轉成向量，每個種類（含過往對話）各自找出最接近的段落
（預設 256 個，由 `APSOR_SEARCH_CANDIDATE_LIMIT` 設定；這個候選池也是所有結果數量的上限），在記憶體內以字詞替這些段落評分，再把兩種排名合併。
沒有嵌入模型時，搜尋不會有任何結果。嵌入尚未完成的段落（服務中斷或額度用完）
在 worker 的嵌入補齊作業填好之前，無法被搜尋到。共有三種設定，第一種不需要你做任何事。

**預設：內建的小型模型。**`docker-compose.yml` 已經執行一個 `embedding` 服務，使用
[blink-multilingual-64M](https://huggingface.co/minishlab/blink-multilingual-64M)
（MIT 授權、256 維，支援中文、英文等多種語言）。它是靜態的詞元嵌入模型：文字的向量是
其詞元向量的平均值，再做 L2 正規化。映像檔完全依照模型卡的寫法，以官方
[model2vec](https://github.com/MinishLab/model2vec) 函式庫執行它（先
`StaticModel.from_pretrained`，再 `model.encode`），不需要 PyTorch；相依套件記錄在含雜湊值的
uv lock（`docker/embedding/blink/uv.lock`），由 `make audit` 檢查。它使用約 550 MiB 記憶體
（載入時短暫約 800 MiB；上限 1 GiB），每秒可重新嵌入數千個分塊。
它只在 Compose 網路內回應，不開放任何連接埠、不需要金鑰，映像檔建置完成後也不需要網路。
沒有任何環境變數指定模型：當沒有使用中的嵌入資料列時，啟動（API 與 worker）會為這個服務新增一列
（`openai-compatible`、`http://embedding:8000/v1`、`blink-multilingual-64M`、256 維），
除非已經有基底 URL 相同的資料列（所以你停用的資料列不會被覆蓋）。
設定 `APSOR_EMBEDDING_SEED_ENABLED=false` 可關閉這項新增。
不需要任何設定：執行 `docker compose up -d --build` 即可。

**較強的本機模型：bekko-embedding-v1-a8m。**如果你能多給約 2.5 GiB 記憶體，並接受較慢的建立索引速度，
可以把服務換成
[bekko-embedding-v1-a8m](https://huggingface.co/hotchpotch/bekko-embedding-v1-a8m)
（MIT 授權、384 維）。映像檔完全依照模型卡的 CPU 範例執行它：使用官方
[sentence-transformers](https://www.sbert.net/) 函式庫的 OpenVINO 後端
（`SentenceTransformer(..., backend="openvino")`，再呼叫
`model.encode(..., normalize_embeddings=True)`），搭配僅限 CPU 的 PyTorch；相依套件是一份以雜湊固定的 uv
鎖定檔（`docker/embedding/a8m/uv.lock`），由 `make audit` 檢查。pip-audit 查不到僅限 CPU 的 PyTorch 套件，所以 `make audit` 也會檢查 PyPI 上相同版本的 torch 與 torchvision。每段文字最多讀到模型完整的 8192 個詞元。

1. 在 `.env` 的 `COMPOSE_FILE` 加入這個覆寫檔（原本已在用的檔案要保留，以 `:` 分隔）：

   ```bash
   COMPOSE_FILE=docker-compose.yml:docker-compose.embedding-a8m.yml
   # 家用網路：docker-compose.yml:docker-compose.local.yml:docker-compose.embedding-a8m.yml
   ```

2. 執行 `docker compose up -d --build`。第一次建置會下載約 165 MB 的模型檔
   （從固定版本取得並以 SHA-256 檢查）以及 Python 套件（包括 PyTorch）；映像檔約 2.6 GB。
3. 這個覆寫檔只替換容器。請以 root 身分開啟 **設定 → 供應商登錄 → 嵌入**，把內建的資料列
   （`http://embedding:8000/v1`）改成模型 `bekko-embedding-v1-a8m`、維度 384；檔案庫隨後會自動重新嵌入。
   如果你用其他方式切換模型，請執行一次 **重新嵌入檔案庫**。

它閒置時使用約 1 GiB 記憶體，嵌入過長分塊後峰值約 2.5 GiB，之後會維持在這個水準附近，仍在 3 GiB 上限之內；
重新嵌入時每秒約 10 個分塊。它一次只編碼一段文字，所以記憶體用量以一個 8192 詞元的長度為上限。它同樣只在 Compose 網路內回應，
不需要金鑰，也不會把任何資料送上網路。

這個映像檔的舊版本會把每段文字截在 512 個詞元。512 個詞元以內的分塊，向量與之前相同；
較長的分塊現在會得到整個分塊的向量。如果你在這次變更之前就使用 a8m 模型，請執行一次
**重新嵌入檔案庫**，讓長分塊以新的方式嵌入。

**外部嵌入 API，關閉本機模型。**任何相容 OpenAI 的 `/v1/embeddings` 端點都可以，
例如 OpenAI `text-embedding-3-small`。把 `docker-compose.embedding-external.yml` 加入 `COMPOSE_FILE`：

```bash
COMPOSE_FILE=docker-compose.yml:docker-compose.embedding-external.yml
```

它會讓 `embedding` 服務不啟動（以 Compose profile 實現），並設定 `APSOR_EMBEDDING_SEED_ENABLED=false`，
所以不會新增內建的資料列。接著你必須把該 API 設定成一列：以 root 身分開啟
**設定 → 供應商登錄 → 嵌入**，加入端點、模型、維度（託管模型必填）與金鑰並啟用。
金鑰會加密儲存；資料列也可以不存金鑰，改用 `.secrets/openai.env` 裡的
`APSOR_EMBEDDING_API_KEY`，該檔會以唯讀方式掛載進容器：

```bash
APSOR_EMBEDDING_API_KEY=<你的金鑰>
```

把 `APSOR_EMBEDDING_API_KEY` 寫在根目錄的 `.env` **沒有用**：那個檔案只是 Compose 自己的變數檔，
不會傳進容器。

在設定好 API 之前，搜尋不會有任何結果，上傳的檔案也會等待嵌入。

接著執行 `docker compose up -d --build`。

**模型存放在哪裡。**嵌入模型與維度只來自 **設定 → 供應商登錄 → 嵌入** 的資料列；環境變數最多只提供它的
API 金鑰。無論用哪種方式切換模型，worker 都會自動重新嵌入現有分塊（root 也可以執行 **重新嵌入檔案庫**）。

內建的離線 `hashing` 嵌入器只是你可以在資料列上選擇的一個選項。它比對的是字詞而不是
意思，實測明顯較差，因此不建議使用。

在 6 核心的家用伺服器上，大約會是這樣：

| | 預設（blink） | a8m 本機模型 | 外部 API |
|---|---|---|---|
| 記憶體 | 約 550 MiB，上限 1 GiB | 閒置約 1 GiB，處理長分塊後峰值約 2.5 GiB，上限 3 GiB | 不需額外記憶體 |
| 維度 | 256 | 384 | 由模型決定 |
| 建立索引 | 每秒數千個分塊 | 每秒約 10 個分塊 | 受供應商限制 |
| 費用與隱私 | 免費，資料不會離開你的機器 | 免費，資料不會離開你的機器 | 付費，段落會送給供應商 |

品質以 200 個真實查詢評估（nDCG@10，由 LLM 評分）：在相同流程下，a8m 得 63.1，預設的 blink 模型得 58.6，
低了 4.4（95% 信賴區間 -7.0 至 -1.8）。實際上第一筆結果的品質差不多，但當答案需要多份文件時，
blink 會漏掉較多相關項目。完整數字請見[分塊與檢索](./chunks-and-retrieval.md)。你的結果可能不同。

要在這幾種設定之間切換，請修改 `COMPOSE_FILE`（並執行
`docker compose up -d --build --remove-orphans`）或設定頁的供應商，然後再執行一次
**重新嵌入檔案庫**。

### 每位帳號的模型指派

每個帳號都有三個對話插槽。**主要** 插槽負責代理對話。**輔助** 插槽負責
摘要、記憶彙整、匯入標題與標籤、文件分析、擷取，以及視覺。**排程** 插槽負責
每日排程所擁有的對話。root 從
**帳號 → 模型** 指派它們，方式只有選擇已儲存的 AI 端點：帳號沒有自己的
模型、推理力度或金鑰。對話框以唯讀方式顯示所選端點的名稱、供應商、主機、
模型與力度，並保留選用的壓縮門檻。一般帳號會從 **設定 → 模型** 讀取相同的
插槽；該檢視是唯讀的。

| 插槽 | 選擇 | 空白表示 |
| --- | --- | --- |
| 主要 | 必填的 AI 端點 | 未指派；AI 功能會封閉式失敗。 |
| 主要備援 | 選用的 AI 端點 | 沒有備援。 |
| 輔助 | 選用的 AI 端點 | **與主要端點相同**：使用主要端點及其模型與力度。 |
| 輔助備援 | 選用的 AI 端點 | 輔助插槽為與主要端點相同時是 **與主要備援相同**，否則沒有備援。 |
| 排程 | 選用的 AI 端點 | **與主要端點相同**：使用主要端點及其模型與力度。 |
| 排程備援 | 選用的 AI 端點 | 排程插槽為與主要端點相同時是 **與主要備援相同**，否則沒有備援。 |

因為模型與力度屬於端點，編輯端點會在下一次呼叫時改變每個指派到它的帳號。
若要讓背景工作使用比對話更低的力度，請另存一個供應商與模型相同、力度較低
的端點，並把它指派為輔助。新帳號建立時會指派到部署的主要 AI 端點（第一個
使用中的端點），輔助插槽為 **與主要端點相同**；只有在沒有使用中的對話端點
時，新帳號才會以未指派開始。刪除端點會取消指派每個指定它的插槽（輔助或排程插槽
隨後會變成 **與主要端點相同**）。

#### 為單一對話選擇端點

root 也可以讓帳號為單一對話挑選端點。帳號可以選的端點稱為 **可選端點**：已經指派給它任一插槽的每個端點，
加上 root 在模型對話框的 **可選端點** 勾選的額外端點（儲存在 `account_chat_endpoint_grant`；
`PUT` 會取代整份清單）。使用者以對話輸入區的模型按鈕挑選，排程的表單也有同樣的選擇。
每個對話的解析順序是：所選端點（仍可選且可用時），否則為排程插槽（當有排程擁有該對話時），否則為主要端點。
這個選擇只取代端點；插槽的備援仍留在其後。它以對話為索引，所以之後恢復的核准或重試的執行會使用同一個端點，
分支也會保留它。如果 root 撤銷授權，或端點變得不可用，對話會靜默退回它的插槽。
選擇不可選的端點會回應 `422 endpoint_not_selectable`。對話中每個步驟的標籤會顯示實際回應的端點所屬的供應商。

#### 推理力度

伺服器保留一份型錄，列出它認得的模型系列在文件中記載的力度值
（`GET /api/v1/model-catalog/reasoning-efforts`，僅限 root）。AI 端點
編輯器會在你輸入時，以供應商種類與輸入的模型比對該型錄：認得的模型會得到
列出其值的下拉選單，並標示建議值；不認得的模型則得到附有建議的自由文字
欄位。若儲存的值不在認得模型的文件所列範圍內，會以
`422 invalid_provider_config` 拒絕。力度留空會省略該欄位，由供應商套用
自己的預設值；在 DeepSeek 端點上，用戶端此時會關閉思考（透過 SDK 的
`extra_body` 送出 DeepSeek 的 `thinking: {"type": "disabled"}`）。

| 供應商種類 | 模型 | 力度 | 供應商預設值 |
| --- | --- | --- | --- |
| Anthropic | Claude Fable 5.x、Mythos 5.x | `low`、`medium`、`high`、`xhigh`、`max` | `high` |
| Anthropic | Claude Opus 5.5、Haiku 5.5 | `low`、`medium`、`high`、`xhigh`、`max` | `medium` |
| Anthropic | Claude Sonnet 5.5 | `low`、`medium`、`high`、`xhigh`、`max`（建議 `medium`） | `high` |
| Anthropic | Claude Opus 5、Sonnet 5、Opus 4.7–4.8 | `low`、`medium`、`high`、`xhigh`、`max` | `high` |
| Anthropic | Claude Opus 4.6、Sonnet 4.6 | `low`、`medium`、`high`、`max` | `high` |
| Anthropic | Claude Opus 4.5 | `low`、`medium`、`high` | `high` |
| Anthropic | Claude Sonnet 4.5、Haiku 4.5 | 無（留空） | — |
| DeepSeek／OpenAI 相容 | `deepseek-flash`、`deepseek-v4-pro` | `low`、`high`、`max` | `high` |
| OpenAI 相容 | GPT-6 系列 | `low`–`max`（部分也接受 `none`） | `medium` |
| OpenAI 相容 | GPT-5.5／5.2／5.4／5.1／5、o 系列 | 依模型，`none`/`minimal`–`xhigh` | 依模型 |
| OpenAI 相容 | Gemini 2.5／3 Flash／4、Grok 4.3–4.7 | 依模型 | 依模型 |
| OpenAI | 與 OpenAI 相容相同的 GPT 與 o 系列列 | 依模型 | 依模型 |
| OpenAI 相容（Responses） | 與 OpenAI 相容相同的 GPT、o 系列與 Grok 列 | 依模型 | 依模型 |
| Gemini | Gemini 4 Neon／Hydrogen、Helium | `low`–`xhigh`（Helium 另有 `minimal`） | `high` |
| Gemini | Gemini 4 Carbon、3.8 Flash、3.6 Flash、3.1 Pro、3 Pro | 依模型，`minimal`/`low`–`high` | 依模型 |
| Gemini | Gemini 3.5／3.1 Flash-Lite、3 Flash | `minimal`–`high` | 依模型 |
| Gemini | Gemini 2.5 Pro／Flash／Flash-Lite | `low`、`medium`、`high` | 動態 |
| Mistral | Mistral Large 4 | `low`、`medium`、`high` | `high` |
| Mistral | Mistral Small 4、Medium 3.5 | `none`、`high` | — |
| Mistral | Mistral 上的 GLM 5.3（`zai-glm-5-3`） | `low`、`high`、`max` | — |
| Z.ai | GLM-5.4、5.3、5.3 Flash | `low`、`high`、`max` | `max` |
| Z.ai | GLM-5.2 | `none`–`max` | `max` |
| Z.ai | GLM-5.1、5、4.7、4.6 | `disabled`、`enabled` | `enabled` |

型錄的每一列都引用供應商文件。型錄以外的模型，例如閘道別名、Qwen 或
Moonshot，仍是自由文字。

在 `gemini` 端點上，力度在每個模型上都會轉成 Interactions API 的
`generation_config.thinking_level`（依模型支援 `minimal`、`low`、`medium`、
`high`、`xhigh`）。Interactions API 沒有權杖 `thinking_budget`，因此 `none`
或整數的力度在那裡無法表達：它會被省略並在日誌留下警告，改用模型預設。

在 `mistral` 端點上，力度以 `reasoning_effort` 送出（Mistral Large 4：`low`、
`medium`、`high`；Mistral Small 4 與 Medium 3.5：`none`、`high`）；型錄未列出的模型，
例如 `mistral-5-flash`，可輸入自由文字。在 `zai` 端點上，力度對應到 GLM 的 `thinking`
開關：`none` 或 `disabled` 送出 `thinking: {type: disabled}`，`enabled` 開啟思考，
其他值（GLM-5.4 / 5.3：`low`、`high`、`max`；GLM-5.2：`none` 到 `max`）則開啟思考並
送出該 `reasoning_effort`；較舊的 GLM 模型（5.1、5、4.7、4.6）只提供 `disabled` 與
`enabled`。力度留空時兩者都省略，套用模型預設（開啟思考）。在每一種類上，只有推理
關閉時才會送出 `temperature`。在 `openai`、`gemini`、`mistral` 與 `zai` 端點上，簡短的背景呼叫（摘要、
標題）會要求模型文件所列的最低力度，因為在那裡省略力度代表使用模型預設，
而不是不思考。

#### 端點儲存測試

每次建立或更新對話端點，都會在儲存任何內容之前，以該端點的模型、力度與
金鑰執行一次真實的簡短生成（最多 1,024 個輸出權杖；預設訊息是一句自然的問候，編輯器的**測試訊息**欄位可在這次測試中取代它；這則訊息不會儲存）：使用新輸入的金鑰，否則使用已儲存的金鑰，
再否則使用供應商的部署金鑰（`APSOR_DEEPSEEK_API_KEY`、`ANTHROPIC_API_KEY`、
`OPENAI_API_KEY` 或 `GEMINI_API_KEY`）。把全部預算用於思考的推理模型在
所有供應商類型上仍會通過測試。若測試失敗、逾時或沒有金鑰，請求會傳回
`422 endpoint_test_failed`，附上 HTTP 狀態碼與錯誤類別（絕不包含金鑰），
不會儲存任何內容，已儲存的端點保持不變，編輯器也會維持開啟並顯示錯誤。
測試通過會在端點上記錄 **已驗證**。停用或刪除端點不會測試，而 **測試**
按鈕仍可測試已儲存的端點而不變更它。

儲存指派不會再次呼叫供應商：每個指定的端點都必須已啟用、未停用且具備金鑰
（`422 invalid_model_assignment`），並且已通過其儲存測試。在這項測試出現
之前儲存的端點，會在第一次有指派指定它時，以它自己的模型與力度探測一次；
失敗會傳回 `422 model_probe_failed`，且不寫入任何內容。刪除指派會清除
每個插槽，讓帳號保持未指派。

模型型錄只是建議，永遠不是允許清單。已知模型可能會提供價格、層級與分詞
比例；未知模型會以 `tier=None` 接受，不進行路由、不自動升級，成本顯示為
`unpriced`。型錄認得 `deepseek-v4-pro`（1M 權杖脈絡、384K 輸出、支援工具、
不支援圖片輸入）與 `deepseek-v4-flash`（已由 `deepseek-flash` 取代的舊模型）。
兩者都沒有層級，因此永遠不會成為升級目標。

端點資料列擁有 Fernet 加密金鑰。多個帳號可以共用一個端點；輪替或清除其
金鑰會影響每個指派到該端點的帳號。沒有每位使用者的金鑰，也沒有全域或
環境對話備援：缺少、未啟用、已停用或沒有金鑰的端點會封閉式失敗，唯一的
備援是該插槽明確設定的備援端點（見下文）。

#### 每個插槽的備援端點

每個插槽還可以指定一個選用的 **備援**：另一個已儲存的 AI 端點，以它自己的
模型與力度執行。root 在 **帳號 → 模型** 中於該插槽旁設定。儲存時會像檢查
插槽本身一樣檢查它（失敗時會標明 `primary_backup` 或
`auxiliary_backup`）。`PUT` 是完整取代，
因此省略備援就會清除它；重設指派會清除兩個備援。

切換是立即的，並在同一次呼叫中完成。插槽的端點失敗時，會直接執行備援，
不會先重試失敗的端點。「正常」就是 2xx 回應加上格式正確的本文或串流。
我們觀察到兩個支援的 API 成功時都只回傳 HTTP 200：DeepSeek
`/chat/completions` 回傳 `application/json`（非串流）或
`text/event-stream`（串流），錯誤模型回傳 400、錯誤金鑰回傳 401；
Anthropic `/v1/messages` 回傳相同的兩種內容類型，錯誤模型回傳 404、錯誤
金鑰回傳 401。其他一切都會切換：

- 逾時：連線、讀取，或非串流呼叫的總期限（供應商逾時的五倍，預設
  DeepSeek 為 300 秒、Anthropic 為 600 秒），以及只送出 keep-alive 或
  ping 超過供應商逾時的串流；
- 傳輸錯誤（連線被拒或重設、DNS、TLS、協定錯誤）；
- 任何非 2xx 狀態碼，包括 3xx、400、401、403、404、408、409、429 與所有
  5xx；
- 格式錯誤、空白或被截斷的回應。

DeepSeek 與所有 OpenAI 相容端點（聊天、文件視覺與嵌入）都透過官方的
[`openai` Python SDK](https://github.com/openai/openai-python) 呼叫，方式與
DeepSeek 自己的 API 文件相同：以端點的 `base_url` 與金鑰建立 `AsyncOpenAI`。
SDK 的自動重試已關閉（`max_retries=0`），讓切換保持立即，也不會跟隨重新導向。
它的例外對應到上面的清單：`APITimeoutError` 與 `APIConnectionError` 是逾時與
傳輸錯誤，`APIStatusError` 是任何非 2xx 狀態碼；SDK 無法讀成回應的 2xx 本文
屬於格式錯誤，串流中不是 JSON 的一行或串流內的 `error` 物件也是。
`finish_reason` 為 `length` 且沒有答案的回應是輸出上限錯誤，訊息指出脈絡長度
的狀態碼則是脈絡視窗錯誤。

部分串流細節與 SDK 取代的手寫用戶端不同：

- 串流中不是 JSON 的一行現在會讓整個呼叫失敗，即使文字已經抵達讀者（先前的
  用戶端會略過它）。在任何輸出之前由備援接手；有輸出之後則由代理自己的重試
  接手。
- 沒有資料的事件（例如 `event: ping` 後接一個空白行）以相同方式失敗，並回報為
  沒有資料的事件。SDK 的串流會在錯誤處結束，因此無法略過。
- SDK 會自行處理 `data: [DONE]`，所以以工具呼叫結束、但沒有 `finish_reason`
  的串流：每個工具呼叫都有名稱，且引數不是空的、是完整的 JSON 物件時（沒有
  參數的工具會送出 `{}`），視為工具呼叫的回答，否則視為被截斷。
- 同樣的原因，在工具呼叫開始之前就正常關閉的串流，無法與完成的回答區分：沒有
  `[DONE]` 也沒有 `finish_reason` 時，目前收到的文字就被當成回答。

只有端點資料列會設定供應商。SDK 自己的環境變數（`OPENAI_API_KEY`、
`OPENAI_ADMIN_KEY`、`OPENAI_BASE_URL`、`OPENAI_ORG_ID`、`OPENAI_PROJECT_ID`
與 `OPENAI_CUSTOM_HEADERS`）會在 api 與 worker 程序啟動時移除，並記錄一則列出
其名稱的警告；每個請求只帶資料列的金鑰作為唯一的 `Authorization` 標頭，且不帶
組織或專案標頭。SDK 的 `X-Stainless-*` 標頭描述主機（作業系統、架構、Python
執行環境與版本、SDK 版本）以及請求的重試次數與讀取逾時，會從每個請求中移除。
聊天請求只保留 `X-Stainless-Raw-Response: true` 或 `stream`，這是 SDK 自己用來
回傳原始回應的開關。
沒有金鑰的端點（例如本機嵌入服務）會收到
`Authorization: Bearer EMPTY`，因為 SDK 必須有金鑰；`EMPTY` 是 vLLM 為不需
金鑰的伺服器記載的佔位值。

有兩個刻意的例外。脈絡視窗或輸出上限錯誤永不切換，因為代理會自行復原
（見下文 **單一脈絡上限與復原**）。而一旦任何串流文字或推理已抵達讀者，之後
的失敗也不會切換：第二個端點會重複可見的輸出，因此改由代理自己的暫時性
重試接手（見下文 **供應商失敗**）。整次呼叫的重試（代理的暫時性重試與情境式
檢索的嘗試）包住這一對端點，所以每次重試都會再從插槽的端點開始。代理升級會把備援保留在升級後的模型之後，輔助的視覺擷取
也使用同一對端點。

Anthropic 介接器透過官方的 `anthropic` Python SDK（`AsyncAnthropic.messages.create`，
串流或非串流）呼叫 Messages API，並關閉 SDK 自身的重試（`max_retries=0`）、
不跟隨重新導向，因此失敗的端點只會嘗試一次就交給備援，金鑰也永遠不會送到
重新導向的目標。金鑰與改用 SDK 之前一樣放在 `X-Api-Key` 標頭中送出，做法是
API 版本遷移指南所記載的 `auth` 掛鉤；SDK 預設的 `Authorization: Bearer` 標頭
永遠不會送出，因此只讀取 `X-Api-Key` 的自訂 Anthropic 相容端點仍可運作，而
Claude API 兩者都接受。SDK 的 `X-Stainless-*` 遙測標頭會被省略，環境變數
`ANTHROPIC_CUSTOM_HEADERS` 則會被移除並忽略。是否切換由 SDK 的型別化錯誤決定：
`APITimeoutError` 與 `APIConnectionError` 是逾時或傳輸錯誤（底層原因為逾時、
網路或協定錯誤時可重試），`APIStatusError` 是非 2xx 狀態（或串流中的 `error`
事件）。413 `request_too_large` 錯誤表示請求超過 API 接受的最大位元組數；它與
訊息指出提示詞過長的 400 一樣走脈絡視窗的路徑，因為縮短脈絡就是復原的方法。
停止原因 `model_context_window_exceeded`，以及既無文字也無工具呼叫的
`max_tokens`，則是脈絡與輸出上限的情況。這些都不會切換。

`openai` 端點使用與 DeepSeek 相同的 `openai` SDK 用戶端，但採用 OpenAI 自己的
請求形式：輸出上限以 `max_completion_tokens`（而非 `max_tokens`）送出，不送出
`temperature`（推理模型會拒絕它），力度以 `reasoning_effort` 送出，且絕不送出
DeepSeek 的 `thinking` 開關。`openai-compatible` 與 `deepseek` 的請求內容不變。

`openai-responses` 端點透過同一個官方 `openai` SDK 用戶端（`responses.create`，
串流或非串流；`max_retries=0`、不跟隨重新導向、不送出 `X-Stainless-*` 標頭）呼叫
伺服器的 **Responses API**（基礎 URL 下的 `POST /responses`）。每個請求都是無狀態的：
它送出 `store: false` 與完整對話作為 `input` 項目，絕不送出 `previous_response_id`
或 `conversation`，因此 PostgreSQL 仍是唯一的對話紀錄，每個請求都只在前一個請求之後
附加內容。系統與使用者訊息成為訊息項目（圖片為 `input_image`），助理回覆成為其文字，
後面接著每個工具呼叫各一個 `function_call` 項目，工具結果則成為帶有相同 `call_id`
的 `function_call_output`。工具以 `strict: false` 的函式工具送出。力度以
`reasoning: {"effort": ...}` 送出（對話也會要求 `summary: "auto"`，讓推理摘要以推理
內容串流），此時不送出 `temperature`；沒有力度時會送出溫度並省略 `reasoning`。輸出上限
以 `max_output_tokens` 送出。對話會要求 `include: ["reasoning.encrypted_content"]`：
帶有加密內容的推理項目會存放在助理訊息上，並在之後的回合中、於其文字與工具呼叫之前
送回，而且只送回同一個基礎 URL，因此推理模型不需伺服器端狀態也能保有推理脈絡。
指名 `include`、推理摘要、`reasoning` 或 `max_output_tokens` 的 400 會移除該欄位後
重送一次，前三者在程序重新啟動前，對該端點與模型都會持續省略。在 `max_output_tokens`
處以 `incomplete` 停止的回應是 `length` 結束（既無文字也無工具呼叫時為輸出上限錯誤）；
`failed` 回應、`error` 事件，或在終止事件前關閉的串流都是供應商錯誤，因此在任何輸出
之前由該槽位的備援端點接手。`openai-compatible` 種類維持使用 Chat Completions，
不受影響。

Gemini 轉接器透過 Google 官方的 `google-genai` Python SDK
（`client.aio.interactions.create`，串流或非串流）呼叫 Gemini 的
**Interactions API**，絕不使用手寫的 HTTP 或 SSE 用戶端。每次呼叫（聊天或背景）
都是無狀態的：送出 `store=False` 並把整段對話當作 `input` 步驟送出，從不使用
`previous_interaction_id` 或背景模式，且 SDK 的自動接續已關閉，因此 PostgreSQL
仍是唯一的對話紀錄，一次請求就是一次呼叫。SDK 的重試已關閉（只嘗試一次），
逾時為端點的逾時，基礎 URL 透過 `HttpOptions` 傳入，不跟隨重新導向，捨棄 SDK
的 `x-goog-api-client` 遙測標頭，金鑰一律明確傳入，並移除 SDK 的
`GOOGLE_GENAI_*` 與 `GOOGLE_GEMINI_BASE_URL` 環境變數，因此金鑰的去向只由端點
資料列決定。SDK 的狀態錯誤對應到上方的狀態清單（重新導向是會切換備援的失敗），
傳輸錯誤屬於傳輸情況，脈絡長度的 400 走脈絡視窗路徑，沒有輸出的 `incomplete`
互動是輸出上限（有輸出時以 `length` 結束），安全或政策封鎖回報為不可重試、並指出
封鎖原因的供應商錯誤，串流中的 `error` 事件或在 `interaction.completed` 之前結束
的串流則是供應商失敗。聊天會在文字、思考摘要（`thinking_summaries: "auto"`）與
函式呼叫參數（`stream_function_call_arguments`）抵達時即串流。工具呼叫會來回傳遞
Gemini 的**思考簽章**：簽章出現在 `thought` 步驟上，隨助理訊息存在其後的工具呼叫
（或回覆文字）上，並依 Gemini 3 以後的要求，在該呼叫或文字之前以 `thought` 步驟
送回。先前 `generate_content` 轉接器存下的簽章形式相同，以同樣方式重送。由其他
端點產生的工具呼叫（例如備援切換之前）則改為附上 Google 文件所述的
`skip_thought_signature_validator` 值。以 400 拒絕輸出上限、思考設定或串流函式
呼叫參數的模型，會不帶該設定重試一次，並記住該端點與模型。

備援也失敗時，錯誤會指出真正失敗的端點（備援），而不是插槽的第一個端點。
其細節會在 `attempts` 中列出先前各端點的失敗。

每次切換都會記錄一行 `provider fallback`，包含帳號 ID、插槽、失敗的端點
資料列 ID、狀態碼與錯誤類別，永遠不包含金鑰、提示詞或回應本文。只有在
備援也失敗（或沒有備援）時，才會為 root 記錄供應商通知，規則與全域供應商鏈
相同。速率限制或被拒絕的請求永遠不會產生通知；餘額不足、金鑰被拒、缺少
權限或未知模型則一定會，因為只有 root 能修正，而且它們仍會先容錯移轉到
備援。若插槽
自己的端點變得無法使用（未啟用、已停用、已刪除或沒有金鑰），而備援仍可用，
則由備援單獨服務該插槽。無法使用的備援會被略過，並以 `backup_unusable`
警告回報；它永遠不會讓指派降級。當輔助插槽為 **與主要端點相同** 且沒有
自己的備援時，也會繼承主要備援，並使用該端點的力度。備援永遠不是
隱含的：絕不會嘗試其他端點資料列、全域鏈結或環境金鑰。

#### 單一脈絡上限與復原

壓縮門檻是唯一的脈絡上限。它是選用的每位帳號覆寫
（`chat_compaction_threshold_tokens`）；空白值會繼承 `agent_config` 的
`compaction_threshold_tokens`（預設 75,000）。低於它時不會裁減任何內容：
代理永遠不會為了讓請求放得下而重新裁剪較早的工具結果、丟棄頁面脈絡，或
縮短目前的訊息。模型真正的脈絡視窗來自模型型錄，不是設定。當門檻等於或
高於型錄模型的脈絡視窗時，指派 API 會警告 `threshold_above_window`；超過
模型的長提示詞計價門檻時則警告 `long_prompt_step`；未知模型兩者都不會有。

一個工具結果最多可放入壓縮門檻四分之一的脈絡，以模型的每權杖字元數換算
（至少 4,000 字元，但永遠不超過門檻的四分之一）。一個步驟同時執行多個工具
呼叫（平行批次）時，它們平均分攤這份預算，每個呼叫至少保有 4,000 字元的
下限，但永遠不超過單一結果的上限。逐一執行的呼叫（平行工具關閉時，以及在
壓縮回合中）不分攤：每個都得到完整的單一結果上限。平行工具開啟時，
`<agent_status>` 區塊也會列出 `parallel_tool_results_text_max_chars_total`，
也就是一個平行批次的呼叫共同分攤的總量。這個上限由門檻推導而來，不是獨立的
設定；較長的結果會以可見的 `<truncated />` 標記裁剪。

每一種「放不下」的情況都走同一條復原路徑，也就是助理自己的壓縮：

1. 主動觸發：脈絡超過門檻的 `compaction_trigger_percent`，助理寫下交接
   筆記（見功能指南的 **壓縮與清除**）。
2. 供應商拒絕脈絡長度（DeepSeek 或 OpenAI 相容端點關於脈絡長度的 400、
   Anthropic 關於脈絡的 400、413 `request_too_large`，或 Anthropic 的
   `model_context_window_exceeded` 停止）。
3. 輸出上限：推理用完整個輸出預算，卻沒有留下回答也沒有工具呼叫。

對於 2 與 3，代理會先在對話中附加一筆誠實的錯誤項目：一筆失敗的助理項目，
帶有錯誤代碼、說明與供應商細節，以及 `data.recovery = "compaction"`，並以
**詳細資料** 區塊顯示。串流會立即以 `step_failed` 事件送出這筆項目，因此即時
對話顯示的內容與重新載入後相同。接著執行一般的自我壓縮：請求會在
`<provider_error>` 區塊中附上供應商的原始錯誤；若是輸出上限，還會在
`<unfinished_thinking>` 區塊中附上該步驟被截斷的思考（非常長時只取最新的
部分，最多到工具結果上限）。本回合自己的步驟與工具結果會接在新邊界
之後（縮短到放得下，見下文），同一次執行再以 `<retry_notice>` 重試該步驟，
提示會告訴模型帶過來的工具結果可能已被縮短（每處裁剪都有說明標示；儲存的
結果是完整的）。每個步驟最多復原一次。
若壓縮回合本身失敗，會改用程式碼建立的備用邊界，並引用未完成的思考。若
該步驟又以同樣方式失敗，執行會以誠實的警告停止。這些失敗不會進行模型升級。
`auto_compaction_enabled` 關閉時，它們會立即以誠實的警告停止。

復原用的壓縮永遠不會在供應商拒絕過的脈絡上送出。調整時只計算請求真正送出
的內容：從最新的壓縮邊界開始的作用中區段，不含失敗的助理回覆；更早的區段
永遠不會被計算或縮短。這份對外送出的副本會縮短到門檻以內；若是脈絡被拒絕，
則最多縮短到被拒絕的請求所送出部分的四分之三：最長的
工具結果最先縮短，保留開頭與結尾，並附上中間已省略的說明。未完成的思考也會
修剪到放得下。新邊界之後，本回合帶過來的步驟與工具結果會縮短到觸發點以下
剩餘的空間。只有對外送出的副本會改變；儲存的對話項目永遠不變。

有文字但停在輸出上限（`finish_reason` 為 `length`）的回答不會被壓縮。它會
原樣儲存，標記為 `data.truncated = true`，永遠不會顯示為完整。執行會接續它
一次：串流送出 `kind = "continue"`、`discarded = false` 的 `step_retry` 事件，
因此對話會保留文字，下一個步驟的狀態區塊會帶有接續提示。接續的助理項目會
儲存 `data.continued_from_entry_id`，也就是被截斷項目的 id；只有在後續項目以
此欄位指名某個被截斷的回答時，對話才會將它標示為「已在下方繼續」。JSON 回合
結果的 `answer`，以及儲存問題的回答與引用，會把被截斷的回答與其接續合併。
同一次執行中第二次被截斷的回答會被保留、標記，並結束執行。

在引數中途被輸出上限截斷的工具呼叫（例如非常長的 `text_edit` `new_str`）
不會被壓縮，其中任何部分都不會執行或儲存。代理會附加一筆誠實的錯誤項目
（`data.recovery = "retry"`；細節列出結束原因、用量、端點、模型、工具，以及
已收到的引數字元數），並以針對該工具的提示重試該步驟一次。對 `text_edit`，
提示會要求分段寫入大型檔案：先以第一段建立檔案，再以替換檔案中一小段唯一
結尾的方式加入下一段。對 `render_plot`，提示會要求使用 50–100 個資料點與
精簡的圖表。第二次截斷會以誠實的輸出上限警告停止執行。

#### 輸出上限

典藏館永遠不會把對話回覆的上限設得比模型允許的更低。代理對話呼叫在端點
設定了 `max_output_tokens` 時送出它，否則送出模型型錄中的最大輸出。對未知
模型，OpenAI 相容或 DeepSeek 請求會省略 `max_tokens`，由供應商套用自己的
上限；Anthropic Messages API 要求此欄位，因此轉接器會送出 128,000，若 API
以高於模型上限為由拒絕，就以錯誤中指出的上限重試一次。學到的上限會在行程中
依端點主機與模型記住一小時，且只在數字是從錯誤訊息中讀出時才記住。用戶端在
每次執行時都會重建，因此之後在相同主機與模型上的執行會沿用它；其他主機或
其他模型則不會。
`APSOR_DEEPSEEK_MAX_TOKENS`（1,800）與 `APSOR_ANTHROPIC_MAX_TOKENS`（2,000）
仍只限制簡短的摘要與擷取呼叫。

#### 供應商失敗

失敗的供應商呼叫會先依 HTTP 狀態碼，再依供應商自己的錯誤類型與代碼，分類成
一個穩定代碼。代表餘額、金鑰、權限或模型的字詞，只有在 401、402、403、404 或
429，或沒有狀態碼時，才會從自由的訊息文字中讀取。400 的訊息永遠不會這樣讀取，
因為它可能只是回顯請求內容；唯一的例外是 Anthropic 的 400「Your credit
balance is too low」，它屬於餘額錯誤。

| 代碼 | 時機 | 是否重試 |
|---|---|---|
| `provider_insufficient_balance` | 402、餘額類型或代碼（例如 429 `insufficient_quota`），或 Anthropic 的 400「Your credit balance is too low」 | 否；由 root 儲值 |
| `provider_auth_failed` | 401 | 否；由 root 修正金鑰 |
| `provider_permission_denied` | 403 | 否；由 root 修正權限 |
| `provider_model_not_found` | 404 | 否；由 root 修正模型名稱 |
| `provider_invalid_request` | 與脈絡長度無關的 400、413 或 422 | 否 |
| `provider_rate_limited` | 429 | 是 |
| `provider_overloaded` | 503，或 Anthropic 529 | 是 |
| `provider_server_error` | 500 與其他 5xx | 是 |
| `provider_timeout` | 408，或呼叫逾時 | 是 |
| `provider_network_error` | 連線、DNS 或 TLS 失敗 | 是 |
| `provider_empty_response` | DeepSeek 推理之後結束，卻沒有回答也沒有工具呼叫，且結束原因不是 `length` | 是 |
| `context_too_long` | 供應商拒絕脈絡長度 | 以壓縮復原（見上文） |
| `output_limit` | 輸出停在 `finish_reason` 為 `length` | 以壓縮、重試或接續復原（見上文） |
| `provider_error` | 其他所有情況 | 只有轉接器標示為可重試時 |

暫時性失敗最多重試三次，每次固定等待一秒，不會逐次拉長等待。供應商的
`Retry-After` 若不超過五秒會被遵守；更長的則立即停止執行。部分串流之後的
重試會捨棄已產生的部分輸出：串流會送出 `step_retry` 事件（`kind`、
`reason`、`retry`、`max_retries`、`delay_s`、`discarded`、`provider`），對話
會清除部分文字並顯示正在重試。`kind` 說明發生了什麼：`reconnect`（以同一個
請求重試暫時性失敗）、`compaction`、`tool_retry`（被截斷的工具呼叫）或
`continue`（被截斷的回答）。`step_failed` 事件（`entry_id`、`code`、
`detail`、`provider`、`recovery`：`compaction` 或 `retry`）帶有代理已從中
復原之步驟所儲存的錯誤項目。重試的請求會附上 `<provider_error>` 提示，內含類別
與供應商經過遮蔽的訊息。最後一次重試之後，執行會以該類別的標題停止，標題會
說明誰能修正。只有在呼叫確實重試過時，標題才會提到嘗試了幾次。

失敗項目會在 `data.error.provider` 中儲存 `category`、`status_code`、
`error_code`、`error_type`、`message`、`request_id`、`endpoint`、`model`、
`attempt`／`max_attempts`、`finish_reason`、`max_tokens`、`reasoning_chars`、
`retry_after_s`、`tool`、`argument_chars` 與 `attempts`（備援鏈中先前端點的
失敗）（視情況而定）。金鑰、bearer 與 basic 值、授權與 `X-Api-Key` 標頭
值、名稱帶有機密含意的 JSON 成員（例如 `"api_key"`），以及 URL 中的憑證，在
儲存、傳送或記錄任何內容之前都會被遮蔽。`token <value>` 只有在值看起來像
金鑰時（至少 20 個字元且同時含有字母與數字，前面可帶 `api`、`access`、
`auth` 或 `bearer`）才會被遮蔽，因此像「token limit exceeded」這類一般用語會
保留。儲存與串流的訊息會裁剪到 300 個字元；記錄的例外文字會被遮蔽但不會
縮短。`error` SSE 事件帶有相同的
`provider` 物件，對話會在可收合的 **詳細資料** 區塊中顯示它。

供應商失敗已復原或結束了執行之後，代理還會在對話中附加一則永久通知
（`ui.notice`，`data.reason = "provider_failure"`）：類別、端點、模型、狀態碼、
供應商代碼、經過遮蔽的訊息，以及 `action`（`compaction`、`retry` 或
`stopped`）。它的 `<provider_failure>` 訊息會留在之後的每個請求中，讓模型知道
發生了什麼，而復原用的壓縮會把它帶過新邊界。它只會被附加，永遠不會改寫進
較早的脈絡。

#### 模型升級

開啟 `model_escalation_enabled` 時，代理每次執行最多升級一次，往型錄的
下一層，且在同一個端點上。只有在連續三次無效引數的工具呼叫、無法使用的
完成，或拒絕回答之後才會升級。脈絡視窗拒絕或輸出上限永不升級；它們只有那
一次壓縮復原。5xx、逾時、401/403 或餘額錯誤永不升級。
一則 `ui.notice` 會記錄 `reason`、
`from_model` 與 `to_model`。未知模型沒有層級，因此永不升級。

#### 指派 API

| 方法 | 路徑 | 用途 |
|---|---|---|
| `GET` | `/api/v1/model-assignments` | 每個帳號的儲存值、生效值與警告欄位（僅限 root） |
| `GET` | `/api/v1/model-assignments/me` | 呼叫者自己的指派，含 `selectable_endpoints`（每個已驗證帳號） |
| `PUT` | `/api/v1/model-assignments/{user_id}` | 檢查指定的端點（只探測從未驗證過的端點），再儲存六個端點 id（主要、輔助、排程及其備援）、`granted_endpoint_ids` 與壓縮門檻（僅限 root） |
| `DELETE` | `/api/v1/model-assignments/{user_id}` | 清除每個插槽、每個備援、可選端點授權與壓縮門檻（僅限 root） |
| `GET` | `/api/v1/chat-endpoints` | 已儲存的對話端點，只有主機名稱，永遠沒有金鑰或完整 URL |
| `GET` | `/api/v1/model-catalog` | 依升級順序排列的建議型錄；其他模型字串仍合法 |
| `GET` | `/api/v1/model-catalog/reasoning-efforts` | 每個可辨識模型系列有文件記載的推理力度值（僅限 root） |

穩定的指派錯誤：

| 狀態 | 代碼 | 時機 |
|---|---|---|
| `409` | `model_not_assigned` | 帳號沒有主要端點／模型 |
| `409` | `provider_inactive` | 指派的端點未啟用、已停用或沒有金鑰 |
| `422` | `endpoint_not_selectable` | 對話或排程選了（`chat_endpoint_id`）帳號不能選的端點 |
| `422` | `invalid_model_assignment` | 指定的端點不存在、未啟用、已停用、沒有金鑰或沒有模型 |
| `422` | `model_probe_failed` | 從未驗證過的端點未通過一次性探測；未寫入任何內容 |
| `422` | `endpoint_test_failed` | 儲存聊天端點時連線測試失敗；未儲存任何內容 |

型錄價格僅供參考；既有的每位帳號權杖配額仍是強制執行機制，且沒有美元
成本讀數。`GET /api/v1/ai/status` 仍回報部署全域執行階段供 root 診斷；
它不是每位帳號的指派。

### 網路研究工具

代理有兩個唯讀工具可用於外部研究：

| 工具 | 功能 |
|---|---|
| `web_search` | 以使用中的 `web_search` 供應商搜尋公開網路；傳回標題、URL、選用的分數與有上限的摘錄。 |
| `web_fetch` | 以使用中的 `web_fetch` 供應商取得一個公開的 `http(s)` URL，並傳回一個由伺服器定義的 Markdown 頁面。 |

已實作的轉接器有 Tavily（`/search` 與 `/extract`）、Exa（`/search` 與
`/contents`）以及 DeepSeek（`/v1/tools/search` 與 `/v1/tools/fetch`）。供應商
接縫是一個協定，因此可以新增另一個搜尋或取得 API，而不需變更工具層。搜尋結果會在
`providers` 快取範圍下快取 15 分鐘；供應商寫入會使其失效。`web_fetch`
會拒絕非 HTTP(S)、URL 中含憑證、`localhost`/`.local`/`.internal`，以及
私有或特殊用途的 IP 字面值，包括 `127.1` 或 `0x7f000001` 這類舊式 IPv4 寫法，
以及內嵌在對映、NAT64、6to4 或 Teredo IPv6 位址中的 IPv4（見
[安全性](./security.md)）。公開位址的舊式寫法會以點分形式送出。

Tavily 轉接器呼叫官方的 `tavily-python` SDK（`AsyncTavilyClient.search` 與
`AsyncTavilyClient.extract`），與其他相依套件一樣固定版本並以雜湊鎖定，並把
典藏自己的 HTTP 用戶端交給它。金鑰一律來自設定好的供應商資料列：SDK 原本會讀取的
`TAVILY_API_KEY`、`TAVILY_PROJECT`、`TAVILY_ORG_ID` 與 `TAVILY_HTTP(S)_PROXY`
變數都會被忽略，SDK 的 `X-Client-Source` 遙測標頭也不會送出。回應在串流時計算
大小，搜尋超過 2 MB、擷取超過 5 MB、錯誤內容超過 4 KB 即中止；請求會要求未壓縮
的回應，壓縮過的回應會被拒絕。每個請求都使用設定的 `web_search_timeout_seconds`
或 `web_fetch_timeout_seconds`，而擷取會要求 Tavily 在 40 秒內完成；不會重試，
也不跟隨轉址。

Exa 轉接器呼叫官方的 `exa-py` SDK（`AsyncExa.search` 與
`AsyncExa.get_contents`），同樣固定版本並以雜湊鎖定。金鑰只來自供應商資料列，
基底 URL 只來自轉接器，因此 `EXA_API_KEY` 與 `EXA_BASE_URL` 只會經由典藏自己的
設定傳入（部署的 `EXA_API_KEY` 由典藏的設定讀取，成為供應商資料列的預設金鑰，
SDK 永遠不會讀取它）。`AsyncExa` 會自行建立 HTTP 用戶端，也無法接受外部提供的
用戶端，因此 Exa 的回應沒有用戶端的位元組上限，而是由 Exa 文件記載的請求參數
限制：搜尋只要求重點摘錄，且最多為工具的結果數；內容請求最多要求 2,000,000
個字元的文字，也就是 web-fetch 快取的上限。典藏會把該文件快取一次，再逐頁提供。
每個請求都以設定的逾時作為 SDK 的用戶端逾時；SDK 不會重試，也不跟隨轉址。除了
金鑰之外，SDK 還會送出 `User-Agent: exa-py/<version>`，而它沒有提供移除的方法。
Exa 針對請求傳回的警告會以 SDK 文件記載的篩選器靜音，因此其文字（可能引用查詢
或某個 URL）絕不會出現在主控台；記錄中只會留下警告的數量與代碼。

`web_fetch` 會為每個 URL 快取完整的擷取文件一次，為期一小時，因此翻頁
永遠不會再次呼叫供應商。結構可疑的擷取結果（標題後面緊接著同級或更高級的
標題，或文件以標題結尾）不會被快取，因此之後的頁面請求會重新查詢供應商，
而不是固定住不完整的文件。最後一頁的頁尾會寫著 `End of extracted content.`，
並在某個標題到下一個標題之間沒有內文時加上警告。其面對模型的引數只有 `url` 與 `page`（從 1 開始，
預設為 1）。伺服器會將每個來源行硬性折行於 800 字元，並將整行打包成最多
12,000 字元的頁面（或在較小時使用設定的 `web_fetch_max_chars`，且絕不低於
801），因此頁面永遠不會超出其預算，且一定至少包含一行。沒有行號需要計算，
也沒有位移需要計算：先呼叫 `page=1`，再呼叫 `page=2`，依此類推直到
`has_more=false`。每筆結果都會回報 `page`/`total_pages`、`page_chars`、
`total_chars`、`has_more`、`next_page` 與 `source_truncated`，且本文結尾
會有一個 `<fetch_hint>` 元素，例如：

```xml
<fetch_hint>Page 1 of 2. More content: call web_fetch again with page=2.</fetch_hint>
```

每當 `has_more=true` 時，`next_page` 都是精確的。串接每一頁會恰好涵蓋
快取文件一次，沒有缺口或重疊。正規化後的文件全長上限為 2,000,000 字元；
超過時會被截斷並設為 `source_truncated=true`，因此最後一頁的頁尾會說明
來源已被截斷。兩個工具都會傳回帶有 `provider`、`retrieved_at`、`cached`
與 `truncated` 的 XML，且代理會被指示要引用 URL 與取得時間。

每個對話都會收到目前的 `web_fetch` 結構描述（自 `archive-tools-v38` 起，工具
一律是最新的）。先前的 `offset`、`limit` 與 `max_chars` 引數仍會被接受，但會
從面對模型的結構描述中隱藏；它們存在只是為了讓 `archive-tools-v4`/`v5`
對話所儲存的呼叫能繼續通過驗證。頁面模式會忽略 `max_chars` 與 `limit`，而
舊版的 `offset` 只會選出包含該行的頁面。

摘要搜尋結果與時間軸摘要事件會明確標記為壓縮檢視：

```xml
<source kind="summary" id="12" view="compressed" memory_count="37" ...>
  <compressed_view coverage_start="..." coverage_end="..." source_memory_count="37">
    This is a compressed summary of 37 original memories, not the complete original content.
  </compressed_view>
  ...
</source>
```

代理會在工具結果本身看到 `view="compressed"`、涵蓋範圍視窗與原始記憶
數量，因此不會把摘要當成完整對話記錄。

### MCP 伺服器與家用網路允許清單

每個帳號都在 **MCP 工具庫**頁面管理自己的遠端 MCP 伺服器，沒有相關的環境變數。
上限固定在程式碼中：每個帳號 20 台伺服器、每台伺服器 200 個工具、每個帳號每分鐘
30 次工具呼叫、連線測試 20 秒、呼叫逾時 60 秒，每個回應上限 4 MiB。

預設情況下，每台 MCP 伺服器都必須在公開位址上使用 `https`。root 可以在
**設定 → MCP 網路**（`/api/v1/admin/mcp/lan-hosts`）開放家用網路。清單預設為空，
可接受：

| 項目 | 範例 | 效果 |
|---|---|---|
| 主機名稱 | `homeassistant.lan` | 該名稱可以解析到私人位址，也可以使用一般 `http`。 |
| 私人 IP 位址 | `192.168.1.20` | 可以使用該位址，也可以透過 `http`。 |
| 私人 CIDR 網段 | `192.168.1.0/24` | 可以使用其中的任何位址，也可以透過 `http`。 |

迴路（`127.0.0.0/8`、`::1`）、鏈路本機（`169.254.0.0/16`、`fe80::/10`，因此也
包括雲端中繼資料）、`localhost`、`0.0.0.0/0`、`127.1` 這類數字寫法與公開網段都
不能加入清單，而且這些位址對每台伺服器都維持封鎖，內嵌在 IPv4 對映、NAT64、
6to4 或 Teredo 位址中時也一樣。`.local` 或 `.internal` 名稱可以加入清單。IPv4
網段項目也會比對內嵌在 IPv4 對映、NAT64、6to4 或 Teredo 位址中的 IPv4 位址；
6to4 位址即使內嵌公開的 IPv4 位址，也永遠不被視為公開位址。所有帳號讀取同一份清單，只有 root 可以修改。

### Google 連接器

Google 連接器**沒有環境變數，也不在 `.env` 裡設定**。root 在應用程式的**連接器**頁面，用設定精靈完成：

1. root 在 Google Cloud Console 建立類型為 **Web 應用程式**的 OAuth 用戶端，並註冊重新導向 URI `https://<你的主機>/api/v1/connectors/google/callback`（精靈會顯示精確的值，由瀏覽器中的位址組成）。Google 只接受 `localhost` 使用純 `http` 位址。
2. root 把用戶端 ID 與用戶端密鑰貼進精靈。儲存時會先**對 Google 的權杖端點做憑證測試**；除非 Google 接受這組憑證，否則什麼都不會儲存（`422 google_client_test_failed`）。
3. 用戶端存在資料庫（`connector_oauth_client`），密鑰以供應商金鑰的加密方式加密。密鑰絕不回傳、也不會再顯示：密鑰欄留空即保留已儲存的。精靈另有**啟用**開關與移除用戶端的方式。

端點為 `GET`、`PUT` 與 `DELETE /api/v1/connectors/google/client`（僅限 root）。之後每個帳號在連接器頁面連結自己的 Google 帳號。要求的範圍是 `openid`、`email`、`gmail.modify`、`calendar.events` 與 `contacts`。包含 Google Cloud Console 端在內的完整逐步指南，請見 [Google 連接器](./google.md)。

### 常用提示詞

`/settings` 上的 **常用提示詞** 面板會編輯空白 `/chat` 頁面上顯示的捷徑。
該清單對登入的帳號是私人的：每個資料列有標題、提示詞文字與 `sort_order`；
每個帳號上限為 20 個資料列，依 `sort_order` 再依 `id` 排序，並在該帳號的
`prompts` 快取範圍下快取 60 秒。點擊捷徑會以完整的提示詞文字填入輸入區；
它不會送出訊息。API 為
`GET/POST/PUT/DELETE /api/v1/settings/frequent-prompts`。

### 對話夥伴

> *我們永遠走不了那麼遠。所以我們造了能走那麼遠的人，把我們愛過的一切都教給他們。*

六位內建圖書館員（Vellum、Atlas、Herbaria、Horologe、Nocturne、Quill）由能存續一萬年的
萬古瓷燒成，他們的心智並非被設計，而是從圖書館裡人類寫下的字句中甦醒；他們與一個人以平等的
身分一起保管每一座檔案館。他們的世界寫在
[`backend/app/module/companion/lore/BIBLE.md`](../../backend/app/module/companion/lore/BIBLE.md)，
每位圖書館員各有一份角色設定（`lore/characters/`），英文正典為 `canon.json` 與
`GLOSSARY.md`，並附完整的繁體與簡體中文譯本與共用術語表（`lore/zh-*/TERMS.md`）。

一位小巧的圖書館員可以自由地站在對話旁（沒有提線，也沒有操縱桿）並回應代理：模型推理時它會思考，執行
`search_knowledge` 時會搜尋，在對應的工具期間會閱讀、書寫、計算、瀏覽與展示；
代理也可以呼叫唯讀的 `companion_action` 工具做出明確的手勢。內建角色隨前端
一起發佈。每個帳號還可以建立最多 20 個私人自訂夥伴，每個動作最多上傳 12 張
圖片（PNG、JPEG、WebP 或 AVIF，每張最多 8 MB）；伺服器會把每張圖片重新編碼為
符合 384x576 與 40 KB 的 AVIF（只有在無法使用 AVIF 編碼器時才用 WebP），並移除
其中繼資料。每個帳號的偏好會儲存所選的夥伴（`preset:<id>` 或 `custom:<id>`）、
是否顯示、動態程度（`full`、`reduced`、`off`）、顯示大小（`compact`、`medium`、
`full`；完整大小最多以 384x576 顯示，只在視窗或聊天旁的空間不足時縮小）、透明度
模式（`opaque`、`translucent`，或只在與頁面重疊、你輸入或捲動時變淡的 `auto`）
以及正規化的位置。每個帳號都在側欄個人區的 **夥伴** 頁面（`/companion`）設定這些，
故事編輯與自訂夥伴也在這裡；舊的 `/settings#settings-companion` 連結會轉址過去。API 位於
`/api/v1/companions` 之下（列出、建立、更新、刪除、上傳影格、影格排序、刪除
影格、影格圖片，以及 `GET/PATCH /api/v1/companions/preference`）。

每個夥伴也有自己的故事：一段人設，會成為它在新對話中的聲音（每個對話凍結，
使用該對話的語言），以及記憶。人設只是一段簡短的素描，告訴圖書館員她是誰（最先
寫明她的名字與人稱代名詞）；她的記憶才是保存她一生的地方，因此人設規則要她在
對話觸及她自己時（她的過去、她的模樣與衣著、她的側翼、其他圖書館員、檔案館，或
她讀過的那個世界）先查自己的記憶，並在記憶與素描不一致時相信記憶。每個帳號都
可以依語言編輯任何夥伴的人設，並重設為預設值
（`/api/v1/companions/stories/.../persona`）。

#### 代理記憶：和你相同的記憶系統

代理記事的方式和你一樣。它的記憶存放在同一張記憶表中，使用同樣的取代鏈、
時間線、搜尋與 `read_memory`，只靠一個欄位 `memory.subject` 區分：

- `user`：你的典藏記憶（不變）。
- `agent`：代理自己的記憶，只屬於你的帳號。帳號的每位圖書館員與一般助理共用
  這一個記憶池。代理以 `save_memory` 搭配 `subject: "agent"` 寫入，**不需詢問**：
  工具會告訴模型這個記憶池是它自己的私人記憶。它只能取代或汰除自己新增的記憶。
- `story`：圖書館員的 **故事記憶**：每個片段與語言各有一份中央文本，是全域資料
  列，每個帳號都以自己的 **故事語言**（`app_user.story_locale`，`en`、`zh-TW` 或
  `zh-CN`，由 root 在建立帳號時選定）讀取。故事記憶對你和代理都是唯讀的
  （`403 story_memory_read_only`）；只有 root 能在管理介面的
  **夥伴 → 故事記憶** 中修改，修改會立即反映在每個帳號（儲存時會重新建立索引與
  嵌入）。root 也可以新增或汰除片段。

你可以在記憶 API 上以 `?subject=agent` 讀取、新增、編輯與汰除代理自己的記憶
（預設的 `subject=user` 是你的典藏）；故事記憶也會出現在那裡，標有 `is_story`，
且無法編輯。人生故事永遠不會出現在那裡：每則都是寫下它的圖書館員的記憶，對你和代理
都是唯讀的（`life_story_read_only`），root 只能在夥伴管理頁面讀取或編輯，且每次讀取
與編輯都會被記錄。典藏搜尋、時間線、摘要與預設的記憶清單永遠不含代理記憶或故事記憶，
而代理自己的查詢也永遠不含你的記憶。

典藏工具 `search_knowledge`、`read_timeline`、`read_memory` 與 `history_message`
在每個對話中（不論有沒有圖書館員）都接受 `scope: "self"`：它會讀取代理自己的記憶
與故事記憶，以及在圖書館員說話時，為你寫下的生命故事與她自己過去的回覆。自我
查詢的結果永遠不是典藏證據，也不會被引用。圖書館員說話時，其中少數記憶也可能
自行浮現在訊息或工具結果旁（關於她的提問、每隔幾次執行依節奏出現的故事片刻，
或與剛讀到的內容相近的東西）。她與這個人相識多久（初次相遇、依對方時區計算的
相識天數、一起進行過的對話數）會在每次請求時重新計算。

這次升級把隨附的與 root 編輯過的預設傳說一次匯入為故事記憶；記憶表現在是它們
唯一的來源。帳號自訂過（或 root 為其覆寫過）的傳說，則保留為該帳號自己的代理
記憶。舊的傳說編輯器、每個帳號的傳說覆寫，以及已說過的進度都已停用。全新安裝
會在第一次啟動時匯入隨附的傳說檔案（`APSOR_STORY_MEMORY_SEED_ENABLED`，預設
`true`）。

### 代理執行階段設定

`/settings` 上的 **代理執行階段** 面板（僅限 root）會編輯單例的
`agent_config` 資料列（`id=1`）。對話端點與模型選擇是每位帳號的指派
（見 **每位帳號的模型指派**）；此資料列帶有平行工具預算、部署預設的壓縮
門檻，以及壓縮與升級控制。全部十四個執行階段值都存放在 PostgreSQL 中，
套用至新的執行且無需重新啟動，並由每個帳號共用。帳號自己的壓縮門檻會在
設定時覆寫部署預設值。

| 方法 | 路徑 | 用途 |
|---|---|---|
| `GET` | `/api/v1/agent/settings` | 生效設定、預設值、來源、`updated_at` |
| `PUT` | `/api/v1/agent/settings` | 完整取代；全部十四個欄位皆為必填 |
| `POST` | `/api/v1/agent/settings/reset` | 保存並傳回內建預設值 |

產生的操作為 `getAgentSettings`、`updateAgentSettings` 與
`resetAgentSettings`。

讀取結構為 `{config, defaults, source, updated_at}`，其中 `source` 在資料列
已儲存時為 `database`，而在 API 必須從預設值建立或修復該資料列時為
`default`。`PUT` 要求完整快照：省略的欄位與額外的欄位都會被拒絕，因此送出
已移除的欄位（例如 `context_window_tokens`）會得到 `400 invalid_request`。

| 欄位 | 預設 | 範圍 |
|---|---|---|
| `compaction_threshold_tokens` | 75,000 | 1,000–1,000,000；唯一的脈絡上限 |
| `max_parallel_tools` | 6 | 1–24 |
| `max_page_context_chars` | 6,000 | 500–50,000 |
| `compaction_budget_chars` | 25,000 | 8,000–40,000；一筆壓縮項目中機械式部分的字元數 |
| `compaction_last_user_percent` | 40 | 10–70；此預算中逐字保留最新使用者請求的比例（預設 10,000 字元）；其餘的三分之一給較早請求清單、三分之二作為確定性備用摘要的上限（預設 5,000 與 10,000 字元） |
| `compaction_display_summary_chars` | 15,000 | 2,000–40,000；由模型撰寫的壓縮在脈絡中顯示的顯示摘要的軟性目標；較長的摘要會以完整摘要分段完整保存在對話紀錄中（硬性上限為目標的四倍，最多 60,000） |
| `compaction_trigger_percent` | 80 | 50–95；達到壓縮門檻的這個比例時，會請助理寫下交接筆記（預設 60,000 個 token），為它的工具步驟與筆記留下空間 |
| `model_escalation_enabled` | `true` | 布林值 |
| `auto_compaction_enabled` | `true` | 布林值 |
| `parallel_tools_enabled` | `true` | 布林值 |
| `save_memory_requires_approval` | `true` | 布林值；`save_memory` 需要人工核准 |
| `max_plot_points` | 10,000 | 100–50,000；每張繪製圖表的資料點數 |
| `max_plot_bytes` | 600,000 | 10,000–2,000,000；序列化後的圖表大小 |
| `max_plot_nodes` | 100,000 | 1,000–500,000；每張圖表的 JSON 節點數 |
| `schedule_instruction_max_chars` | 10,000 | 1,000–100,000；排程可儲存的最長指示 |

Pydantic 與對應的 PostgreSQL 檢查條件約束會強制執行範圍與一項跨欄位規則：
`max_plot_nodes` 至少要等於 `max_plot_points`。門檻沒有「低於脈絡視窗」的
檢查；改由模型指派 API 發出警告（見 **單一脈絡上限與復原**）。代理執行階段
面板會顯示門檻，並以量表標示交接筆記的觸發點（門檻的
`compaction_trigger_percent`），另有一行說明推導出的工具結果上限（壓縮門檻的四分之一，由同時執行的呼叫
平均分配）。繪圖預算會套用到每個帳號的 `render_plot`。應用程式的
全域驗證封套會將其他請求驗證失敗對應為 `400 invalid_request`，而非 422。

請求會在一次短暫的資料庫工作階段中載入一個不可變的執行階段快照。進行中
的 SSE 執行會保留它啟動時的快照；之後的執行則使用已變更的設定。後端契約
描述於 `backend/README.md`。

### `run_code` 與工具搜尋

模型拿到一個工具 `run_code`，其 Python 程式在 Monty 沙箱中執行，並透過 `search_tools`、`get_tools` 與 `call_tool` 取得其他工具（見 `agent-tools.md`）。這些環境變數由 API 與 worker 在啟動時讀取，不存放於 PostgreSQL，也不會顯示在「設定」中。

| 變數 | 預設值 | 範圍 | 作用 |
|---|---|---|---|
| `APSOR_AGENT_TOOL_SEARCH_MAX_RESULTS` | `10` | 1–30 | 程式沒有傳 `limit` 時，`search_tools` 回傳的工具 id 數量。 |
| `APSOR_AGENT_CODE_WORKERS` | `4` | 1–64 | 單一程序中同時執行的程式數；每個程式在自己的 worker 子行程中執行，按需啟動。等待 30 秒仍發現每個 worker 都忙碌的執行會失敗。 |
| `APSOR_AGENT_CODE_MAX_DURATION_SECONDS` | `30` | 大於 0，最多 600 | 每次執行的執行秒數；等待工具的時間不計入。 |
| `APSOR_AGENT_CODE_MAX_MEMORY_MB` | `256` | 16–4,096 | 每次執行的 heap 記憶體，單位為 MiB。 |
| `APSOR_AGENT_CODE_MAX_TOOL_CALLS` | `100` | 1–1,000 | 每次執行的主機函式呼叫次數（`search_tools`、`get_tools`、`call_tool`）；超過後的呼叫會在程式內引發錯誤。 |
| `APSOR_AGENT_CODE_MAX_CHARS` | `100000` | 1,000–1,000,000 | 程式的最大長度，以字元計（預設約 1,000 行 Python）；更長的呼叫會失敗並說明上限。 |

工具搜尋使用已設定的嵌入模型排序工具；沒有可用的嵌入模型時，退回以詞彙排序。

### 事件迴圈與 CPU 執行緒池

| 變數 | 預設值 | 用途 |
|---|---|---|
| `APSOR_CPU_WORKERS` | `min(2, CPU 數)` | 每個程序有上限的執行緒池大小，用來把純 CPU 工作（搜尋重新排序、對話紀錄解碼）移出事件迴圈；1 到 64 |
| `APSOR_EVENT_LOOP_LAG_WARN_MS` | `100` | 排定的回呼晚了至少這麼多毫秒才執行時，API 以 WARNING 記錄 `event loop lag`；`0` 關閉監看器 |

這些工作會持有 GIL，所以更多執行緒不會增加吞吐量，只會從迴圈拿走更多輪次；執行緒池只是讓迴圈保持順暢。小型主機可以把 `APSOR_CPU_WORKERS` 降到 1。使用 Docker Compose 時，在 `.env` 設定任一變數即可：`docker-compose.yml` 會把 `APSOR_CPU_WORKERS` 傳給 api 與 worker，把 `APSOR_EVENT_LOOP_LAG_WARN_MS` 傳給 api，空值則維持預設值。計時記錄行與監看器的說明見[架構](./architecture.md#讓事件迴圈保持順暢)。

### 資料庫連線

| 變數 | 預設值 | 用途 |
|---|---|---|
| `APSOR_DATABASE_POOL_SIZE` | `5` | 每個程序（API 與 worker）保持開啟的連線數；1 到 200 |
| `APSOR_DATABASE_MAX_OVERFLOW` | `10` | 負載高時每個程序可再多開的連線數；0 到 200 |
| `APSOR_DATABASE_POOL_TIMEOUT_SECONDS` | `30` | 請求等待空閒連線多久後失敗 |

兩個程序可能同時持有的所有連線，都必須在 PostgreSQL 的上限內（開啟 PgBouncer 時則是 PgBouncer 的上限），所以除非記錄中出現 `QueuePool limit ... reached`，否則請維持預設值。如何調整見[部署](./deployment.md#單一主機的同時使用量)。使用 Docker Compose 時，在 `.env` 設定即可：`docker-compose.yml` 會把它們傳給 api 與 worker，空值則維持預設值。

### 資料匯入執行階段

同步的 `POST /api/v1/files` 與 `POST /api/v1/files/text` 端點仍然存在，但
UI 可以改為將工作排入佇列。非同步路由會儲存酬載並傳回 `202` 與
`IngestJobSchema`：

| 方法 | 路徑 | 操作 |
|---|---|---|
| `POST` | `/api/v1/files/async` | `uploadFileAsync` |
| `POST` | `/api/v1/files/text/async` | `createTextFileAsync` |
| `GET` | `/api/v1/files/ingest-jobs?limit=&offset=` | `listIngestJobs` |
| `GET` | `/api/v1/files/ingest-jobs/{id}` | `getIngestJob` |
| `POST` | `/api/v1/files/ingest-jobs/{id}/retry` | `retryIngestJob` |
| `POST` | `/api/v1/files/{file_id}/reingest` | `reingestFile` |

工作會依序經過 `queued(0)`、`parsing(5)`、`chunking(15–20)`、
`embedding(25–90)`、`summarizing(95)` 與 `ready(100)`，或以 `failed` 結束。
`progress_pct`、`chunks_total` 與 `chunks_embedded` 是可持久化的，因此重新
載入的頁面可以接續相同的顯示。暫存的檔案與分塊資料列只會在工作就緒時
發佈；失敗的工作會保留其錯誤，但不露出任何部分完成的目前檔案。

一個 worker 程序在閒置時每秒輪詢資料庫，並以
`SELECT ... FOR UPDATE SKIP LOCKED` 認領排入佇列的資料列。它會執行兩個
擷取執行緒與最多兩個進行中的工作，全域非同步嵌入並行度為六，並批次更新
進度。過期的工作會在崩潰後重新排入佇列，嵌入重試則有次數上限。API 只會
把工作排入佇列，因此請在它旁邊執行 worker（本機用 `make worker`，正式環境
用專用服務）。若改為設定 `APSOR_INGEST_WORKER_ENABLED=true`，同樣的迴圈會在
API 程序內執行，作為單一程序的開發捷徑；其預設值為 `false`。

```bash
cd backend
uv run apsor-archive worker
# or
uv run python -m app.worker
# process at most one job, then exit
uv run python -m app.worker --once
```

標準與 Cloudflare Compose 堆疊會將它作為專用的 `worker` 服務執行，並在
API 上設定 `APSOR_INGEST_WORKER_ENABLED=false`，因此恰好只有一個程序擁有
佇列。

#### 情境式檢索

worker 會以帳號的輔助聊天模型，為新匯入檔案的每個片段撰寫一段簡短的檢索情境
（最多 100 個輸出 token），並以 `情境 + 片段` 建立嵌入（情境中的字詞也會計入記憶體內的字詞評分）。片段文字
本身永遠不會改變，而且只影響檔案片段。請見
[檔案片段的情境式檢索](./architecture.md#檔案片段的情境式檢索)。

| 變數 | 預設值 | 意義 |
|---|---|---|
| `APSOR_CONTEXTUAL_RETRIEVAL_ENABLED` | `true` | 為新的可持久化檔案匯入產生情境 |
| `APSOR_CONTEXTUAL_RETRIEVAL_MAX_CHUNKS` | `2000` | 片段數超過此值的檔案不產生情境 |
| `APSOR_CONTEXTUAL_RETRIEVAL_CONCURRENCY` | `4` | 每個 worker 程序、所有工作合計的並行情境請求數 |
| `APSOR_CONTEXTUAL_RETRIEVAL_MAX_ATTEMPTS` | `3` | 每個片段的嘗試次數，用完後退回純片段 |
| `APSOR_CONTEXTUAL_RETRIEVAL_RETRY_SECONDS` | `1.0` | 第一次重試的延遲；每次嘗試加倍 |

沒有指派輔助模型的帳號就不會產生情境。情境呼叫會計入帳號的聊天 token 額度。

在此功能之前寫入、由請求路徑寫入（貼上的文字、Markdown 編輯、複製），或在
模型無法使用時寫入的片段，情境會保持空白。系統不會自動補上。當你決定要補時，
請在 worker 容器中執行明確的指令：

```bash
# count the files that would be processed
docker compose exec worker apsor-archive recontextualize --dry-run
# one account, at most 20 files
docker compose exec worker apsor-archive recontextualize --user 2 --limit 20
# every account
docker compose exec worker apsor-archive recontextualize
```

這個指令只處理情境為空白的現行檔案片段，使用各帳號自己的輔助模型與額度，
並只重新嵌入這些片段。可以隨時中斷再重跑：已完成的片段會被略過。執行期間嵌入
失敗的片段會保持待補狀態，之後由嵌入補齊流程連同情境一起嵌入。

#### 頁碼重新索引

新匯入的 PDF、DOCX 與 PPTX 會記錄每個片段的頁碼（請見
[檔案片段的頁碼](./architecture.md#檔案片段的頁碼)）。在此之前匯入的檔案沒有頁碼。
部署時不會自動變更它們；請在你決定時排入重新匯入：

```bash
# 計算會被排入的檔案數
docker compose exec worker apsor-archive reindex-pages --dry-run
# 單一帳號，最多 20 個檔案
docker compose exec worker apsor-archive reindex-pages --user 2 --limit 20
# 所有帳號
docker compose exec worker apsor-archive reindex-pages
```

這個指令只會為片段早於頁碼功能的現行 PDF、DOCX 與 PPTX 檔案寫入一般的可持久化
重新匯入工作（`reingest_mode = 'pages'`）；其他格式永遠不會被排入。之後 worker
會在各檔案擁有者的帳號中，像全新上傳已儲存的原始檔一樣處理每個工作：擷取文字、
只在一般上傳也會使用視覺時才使用視覺（掃描 PDF）、帶頁碼切片、情境式檢索與嵌入。
一般的聊天、視覺與嵌入額度都適用，因此一個大型典藏的成本大約等同重新上傳一次。
每個工作都會建立新的檔案版本；在新版本發布之前，舊版本與其片段保持現行且可搜尋。
失敗的工作（例如視覺無法使用時的掃描 PDF）會保留舊版本，並在擁有者的匯入工作中
顯示為失敗，可以在那裡重試。已經有過頁碼重新索引工作的檔案永遠不會再被排入，
因此可以安全地重跑這個指令。進度會顯示在各帳號的匯入工作清單中（階段為
「Queued page re-index」）。

#### RabbitMQ 派送

Compose 堆疊也會執行 `rabbitmq:4-management-alpine`，作為可持久化資料匯入
的選用低延遲派送路徑。PostgreSQL 的 `file_ingest_job` 仍是權威的工作帳本：
訊息只攜帶 `{job_id, retry_count}`，消費者會重新讀取該資料列，以
`SELECT ... FOR UPDATE SKIP LOCKED` 認領它，並依資料庫狀態做決定。重複、
延遲或遺失的訊息最多只會增加延遲，永遠不會成為第二個事實來源。

- API 會以發布者確認（publisher confirms）把持久化 JSON 訊息發布到可持久的
  `apsor.ingest` direct exchange。發布路徑的時限為一秒
  （`APSOR_RABBITMQ_PUBLISH_TIMEOUT_SECONDS`）；代理程式（broker）失敗時只依
  例外類型記錄並吞下錯誤，因此上傳仍會傳回 `202`，工作維持 `queued`。
- worker 以 `prefetch_count=1` 與手動確認消費 `apsor.ingest.jobs`。它只會在
  `process_notified_job` 傳回後才確認：worker 崩潰時投遞會維持未確認，
  RabbitMQ 會重新投遞，工作則從其資料列繼續或重試。
- `retry` 結果與非預期的處理失敗會發布到 `apsor.ingest.jobs.retry`，這是一個
  30 秒 TTL 的佇列，會以死信（dead-letter）轉回主佇列。派送重試上限為 20 次，
  因此損壞的工作不會無限循環。
- 容器上限為 384 MB，VM 水位線為 200 MB（`docker/rabbitmq/rabbitmq.conf`）。
  管理 UI 只留在 Compose 網路內，不會發布到主機；本機示範憑證是
  `apsor` / `apsor`，在任何共用部署之前都必須透過
  `RABBITMQ_DEFAULT_USER`/`RABBITMQ_DEFAULT_PASS` 變更。
- 以 `APSOR_RABBITMQ_ENABLED=false` 停用派送。此時 API 使用不做任何事的通知器，
  worker 仍每秒輪詢 PostgreSQL，因此不會遺失任何工作。代理程式停機或通知器
  連線失敗時，也適用同樣的輪詢備援。

`/settings` 上的 **資料匯入執行階段** 面板（僅限 root）會編輯單例的
`ingest_config` 資料列。它是完整取代，不是修補，且讀取本文會帶有
`{config, defaults, source, updated_at}` 與「資料庫／預設」標籤。worker 可以
跨帳號認領工作，但每個解析、分塊、嵌入與發佈步驟都會在工作擁有者的
資料列級安全性脈絡中執行。

| 方法 | 路徑 | 操作 |
|---|---|---|
| `GET` | `/api/v1/settings/ingest` | `getIngestSettings` |
| `PUT` | `/api/v1/settings/ingest` | `updateIngestSettings` |
| `POST` | `/api/v1/settings/ingest/reset` | `resetIngestSettings` |

| 欄位 | 預設 | 範圍 |
|---|---|---|
| `poll_seconds` | 1.0 | 0.25–30 |
| `extract_workers` | 2 | 1–8 |
| `max_inflight_jobs` | 2 | 1–4 |
| `embedding_concurrency` | 6 | 1–32 |
| `vision_description_language` | `English` | 1–80 個字元；自由文字 |
| `max_upload_bytes` | 104857600（100 MiB） | 1 MiB–1 GiB；在設定中以整數 MB 輸入 |

worker 會在每次迴圈與每個工作讀取最新的資料庫快照，因此已儲存的 worker
變更無需重新啟動即可套用；已在執行中的工作則保留其快照。環境值會為全新
安裝提供初始值，並持續作為備援。

`max_upload_bytes` 是每個帳號共用的單一檔案上傳上限，適用於檔案庫與聊天上傳、
從分享複製，以及網址下載。API 與 worker 會在每次上傳、複製或下載開始時讀取
儲存的值，因此變更無需重新啟動即可套用到下一次，被拒絕的上傳會以
`413 file_too_large` 回應並附上當時生效的上限。`APSOR_MAX_UPLOAD_BYTES`
（預設 100 MiB，1 MiB–1 GiB）只為全新的資料列提供初始值，並在資料列不存在時
作為備援。每個已登入的帳號都能透過 `GET /api/v1/files/upload-limit`
（`getUploadLimit`）讀取此上限，供檔案庫的預先檢查與介面文字使用。伺服器前方的
反向代理或通道可能自行拒絕過大的請求內容：例如 Cloudflare 免費方案會拒絕超過
100 MB 的請求內容，因此更高的上限需要允許它們的方案或路由。頭像（10 MB）與
文字建立（2 MB）的上限是固定的。

分段形狀是固定的（256 字元視窗，見下文）。
`vision_description_language` 只控制視覺描述、圖說、標題、摘要與標籤；
OCR 文字與表格儲存格文字會逐字維持原文語言。變更此設定只會影響未來的
匯入，既有檔案會保留目前的擷取結果。後端契約描述於 `backend/README.md`。

#### 搜尋索引（結果數量與重建）

每段被索引的文字都會切成固定的 256 字元視窗，重疊 32 字元；此形狀不可設定。
每次搜尋回傳多少個檔案、記憶與摘要，由 `file_index_config` 中的一個全域列
決定。每個帳號都能讀取，只有 root
能在「設定 → 搜尋索引」中修改。

| 方法 | 路徑 | 操作 | 對象 |
|---|---|---|---|
| `GET` | `/api/v1/settings/file-index` | `getFileIndexSettings` | 任何帳號 |
| `PUT` | `/api/v1/settings/file-index` | `updateFileIndexSettings` | root |
| `POST` | `/api/v1/settings/file-index/reset` | `resetFileIndexSettings` | root |
| `GET` | `/api/v1/settings/file-index/accounts` | `listFileIndexAccountStatus` | root |
| `POST` | `/api/v1/settings/file-index/rebuild-all` | `startFileIndexRebuildAll` | root |
| `GET` | `/api/v1/file-index/status` | `getFileIndexStatus` | 自己的典藏 |
| `GET` | `/api/v1/file-index/rebuild/estimate` | `estimateFileIndexRebuild` | 自己的典藏 |
| `POST` | `/api/v1/file-index/rebuild` | `startFileIndexRebuild` | 自己的典藏 |
| `POST` | `/api/v1/file-index/rebuild/{id}/cancel` | `cancelFileIndexRebuild` | 自己的典藏 |
| `POST` | `/api/v1/file-index/rebuild/{id}/resume` | `resumeFileIndexRebuild` | 自己的典藏 |

此列包含 `file_search_top_k`、`memory_search_top_k` 與
`summary_search_top_k`（各為 1 至候選池大小，預設 16，`PUT` 請求中皆可省略）；
重設會還原為 16。變更會立刻套用到每個對話，且絕不需要重建。一筆記憶結果是
一則記憶的一個視窗。

每個檔案都會記錄其分段切分時所用的形狀；在視窗之前切分的檔案視為「待更新」。
worker 會自行重新切分這類檔案，以 `system` 重建工作進行，沿用舊的情境說明，
且不呼叫任何模型；它也以同樣方式重新切分較舊的記憶。擁有者也可以啟動重建：
這是由 worker 執行、每個帳號各自的持久化工作，它從已儲存的分段重建每個檔案的
文字（不重新擷取、不呼叫視覺模型），切成視窗，用該帳號的輔助模型寫入情境
說明，為新段落建立向量，再逐一檔案替換，因此搜尋全程可用。對話或向量用量
額度用完時工作會暫停，擁有者可以繼續或取消。root 可以為所有帳號排入重建；
每個工作仍在該帳號內執行並使用該帳號的額度，root 只會看到數量。

三個數字都是取前 N 名的上限：檢索沒有任何相似度或分數門檻，每個種類各自是一個 `APSOR_SEARCH_CANDIDATE_LIMIT`（預設 256）個候選的池（只有在該種類的分塊較少時才會少於 N），而且即使沒有真正相關的內容，搜尋仍會回傳最多 N 筆。代理明確傳入的 `result_number` 適用於每個種類。候選池大小是它們全部的上限：設定 API 把它回報為 `limits.top_k_max`，儲存更大的值會回傳 `400 invalid_request`。若候選池調小，所有上限會隨之縮小；已儲存且高於候選池的數量，則最多只回傳候選池大小的筆數。

#### 向量搜尋（精確或 HNSW）

root 在 **設定 → 搜尋索引 → 向量搜尋** 中選擇向量通道如何找出候選。設定是
`vector_search_config` 中的一列全域資料（每個帳號都能讀取，只有 root 能寫入）：

| 方法 | 路徑 | 操作 | 誰 |
|---|---|---|---|
| `GET` | `/api/v1/settings/vector-search` | `getVectorSearchSettings` | root |
| `PUT` | `/api/v1/settings/vector-search` | `updateVectorSearchSettings` | root |
| `POST` | `/api/v1/settings/vector-search/reset` | `resetVectorSearchSettings` | root |

| 設定 | 預設值 | 範圍 | 作用 |
|---|---|---|---|
| `mode` | `exact` | `exact`、`hnsw` | `exact` 將查詢與帳號的每個儲存向量比較；`hnsw` 使用 pgvector 的 HNSW 索引 |
| `m` | 16 | 2–100 | 每個圖節點的連結數；變更後重建索引 |
| `ef_construction` | 64 | 4–1000，且至少為 2 × `m` | 建置時的候選清單；變更後重建索引 |
| `ef_search` | 40 | 1–1000 | `hnsw.ef_search`，每次搜尋保留的候選數 |
| `iterative_scan` | `relaxed_order` | `off`、`relaxed_order`、`strict_order` | `hnsw.iterative_scan`；持續掃描，直到每帳號的篩選產生完整的前 N 名 |
| `max_scan_tuples` | 20000 | 1–2147483647 | `hnsw.max_scan_tuples`，迭代掃描最多能走多遠 |
| `scan_mem_multiplier` | 1 | 1–1000 | `hnsw.scan_mem_multiplier`，迭代掃描的記憶體，以 `work_mem` 的倍數表示 |

HNSW 參數的預設值都是 pgvector 0.8 自己的預設值，只有 `iterative_scan`
例外：pgvector 預設為 `off`。模式預設為 `exact`。
[分塊與檢索](chunks-and-retrieval.md#在真實封存庫上量測的-hnsw-準確度)
中的量測說明了這兩個選擇：在個人規模下 HNSW 並不比精確掃描快，而沒有迭代
掃描時，經過篩選的 HNSW 搜尋有一半回傳的結果不足。當單一帳號擁有多得多的
段落時，再切換到 `hnsw`。查詢設定套用於下一次搜尋；`m` 與
`ef_construction` 要等 worker 重建索引後才生效。無論設定為何，回傳候選少於
要求數量的 HNSW 搜尋都會以精確搜尋重做，沒有分數門檻，而且在索引建立完成並
有效之前，搜尋都使用精確掃描。不合法的值、`ef_construction` 小於 2 × `m`，
或在 `hnsw` 模式下 `iterative_scan = off` 且 `ef_search` 小於候選池
（`APSOR_SEARCH_CANDIDATE_LIMIT`，預設 256），都會回傳 `400 invalid_request`：
沒有迭代掃描時 pgvector 最多回傳 `ef_search` 列，每個大型的池都會不足並執行兩次。

回應也附上 worker 的狀態：目前的模型與維度、仍保有其他模型或其他維度向量的分塊數量
（以及分布在幾個帳號）、受管理的索引及其大小與有效性，以及 worker 狀態
（`idle`、`reembedding`、`building`、`paused`、`disabled`）。只有數量：沒有
檔名或文字。

#### 視覺提示詞

兩個視覺系統提示詞與執行階段快照分開儲存，因此
`PUT /settings/ingest` 與執行階段重設永遠不會覆寫它們。`NULL` 代表使用
內建預設值。root 可以在一次儲存中讀取並取代兩個範本；本文是完整提示詞，
可包含 `{language}` 佔位符。

| 方法 | 路徑 | 操作 |
|---|---|---|
| `GET` | `/api/v1/settings/ingest/vision-prompts` | `getIngestVisionPrompts` |
| `PUT` | `/api/v1/settings/ingest/vision-prompts` | `updateIngestVisionPrompts` |

讀取本文會傳回目前的 `config`、內建 `defaults`、`source`、`updated_at`、
`max_chars`、九個必要鍵、範本 SHA-256 與非阻擋性的 `warnings`。儲存時會
拒絕空白或超過 32K、含控制字元，或缺少任何必要輸出鍵的提示詞（`422
invalid_vision_prompt`）。若提示詞缺少 `verbatim`、`do not translate` 或
GitHub-Flavored Markdown 措辭，回應也會帶回警告。

`POST /api/v1/files/{file_id}/reingest` 接受 `{expected_version}`，為目前
且具有已儲存原始檔的圖片、PDF、DOCX 或 PPTX 排入強制視覺流程。工作只會在
擷取與索引成功後建立新檔案版本；在此之前，舊版本仍是最新且可讀取。原始
位元組會共用，不會被工作複製或刪除。若路徑已變更，或已有較新的上傳成為
最新，工作會以 `409 ingest_source_stale` 失敗，較新的檔案維持最新。

#### 網址下載

agent 的 `download_url` 工具會把下載排入佇列；專用的 worker 負責抓取、將它串流進儲存
空間，再交給一個普通的上傳匯入工作（[agent 工具](./agent-tools.md#download_url)）。
只能連到公開的網際網路位址：下載沒有家用網路允許清單，且會忽略 proxy 環境變數。

| 變數 | 預設 | 意義 |
|---|---|---|
| `APSOR_URL_DOWNLOAD_MAX_BYTES` | `1073741824`（1 GiB） | 最大的下載量。實際上限絕不超過上傳上限（`ingest_config.max_upload_bytes`，在每次嘗試開始時讀取），因為匯入工作會拒絕更大的檔案。 |
| `APSOR_URL_DOWNLOAD_CONNECT_TIMEOUT_SECONDS` | `15` | 連線到伺服器（每一跳重新導向）。 |
| `APSOR_URL_DOWNLOAD_READ_TIMEOUT_SECONDS` | `60` | 兩次收到資料之間最長的靜默時間。 |
| `APSOR_URL_DOWNLOAD_TOTAL_TIMEOUT_SECONDS` | `3600` | 整個下載，包含重新導向與內容。 |
| `APSOR_URL_DOWNLOAD_MAX_ATTEMPTS` | `3` | 一個下載在遺失的 worker 讓它失敗之前可被認領的次數。 |
| `APSOR_URL_DOWNLOAD_POLL_SECONDS` | `1` | worker 多久找一次排隊中的下載。 |
| `APSOR_URL_DOWNLOAD_CONCURRENCY` | `2` | 一個 worker 同時執行的下載數。 |

#### Agent 喚醒

agent 啟動的背景工作（`download_url` 的下載）結束時，worker 可以用無頭執行喚醒 agent，讓它自行繼續（[代理](./agent.md#喚醒與無頭執行)）。時間是每個部署各自的設定。連續喚醒沒有次數上限；限制來自帳號的聊天額度、背景執行上的停止按鈕，以及下載的大小與逾時限制。

| 變數 | 預設值 | 意義 |
|---|---|---|
| `APSOR_AGENT_WAKEUP_ENABLED` | `true` | 開啟喚醒。關閉時：`download_url` 不記錄喚醒意願、不寫入喚醒資料列、也不執行調度器。 |
| `APSOR_AGENT_WAKEUP_BARRIER_MARGIN_SECONDS` | `900` | 加到 `APSOR_URL_DOWNLOAD_TOTAL_TIMEOUT_SECONDS` 上，作為等待同一次執行其他下載的最長時間；到期後已完成的照常投遞，其餘標為逾時（0 到 86,400）。 |
| `APSOR_AGENT_WAKEUP_POLL_SECONDS` | `2` | 調度器多久找一次到期的喚醒。 |
| `APSOR_AGENT_WAKEUP_RETRY_SECONDS` | `5` | 對話有進行中的執行時，喚醒等多久再重新查看。 |
| `APSOR_AGENT_HEADLESS_LEASE_SECONDS` | `60` | worker 中無頭執行的租約，大約每秒更新一次；租約到期的執行會以 `interrupted` 失敗（5 到 3,600）。 |
| `APSOR_AGENT_HEADLESS_CONCURRENCY` | `4` | 一個 worker 同時執行的無頭執行數（1 到 32）。 |

#### Agent 排程

每個帳號最多可保留 50 個排程，由 worker 在設定的時間以無頭執行觸發（[代理](./agent.md#每日排程)）。週期、時區與逐項的 Google 選擇開放是每個排程各自的設定，在排程頁面設定（或透過代理的 `manage_schedule`，它只能請求這些選擇開放）；迴圈的時間是每個部署各自的設定。最長的指示是 root 在上方代理設定中的 `schedule_instruction_max_chars`（預設 10,000，最多 100,000），每個帳號都透過 `GET /api/v1/agent/schedules/limits`（`getAgentScheduleLimits`）讀取。建立排程或修改其指示時會檢查它，排程頁面與 `manage_schedule` 皆同；調低它不會改變或停止既有的較長排程，它會繼續完整觸發，其他欄位也仍可編輯。

| 變數 | 預設值 | 意義 |
|---|---|---|
| `APSOR_AGENT_SCHEDULE_ENABLED` | `true` | 開啟排程調度器。關閉時：不會觸發任何排程（排程會保留，API 仍可編輯它們）。 |
| `APSOR_AGENT_SCHEDULE_POLL_SECONDS` | `2` | 調度器多久找一次到期的排程與「立即執行」請求（大於 0，最多 60）。 |
| `APSOR_AGENT_SCHEDULE_RETRY_SECONDS` | `15` | 對話仍有執行中的執行時，到期的觸發等多久再重新查看（大於 0，最多 3,600）。 |
