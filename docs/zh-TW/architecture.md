# 系統架構

[English](../architecture.md) · **繁體中文** · [简体中文](../zh-CN/architecture.md)

## Apsor Archive 是什麼

Apsor Archive 是為家庭或小型團隊打造的私人記憶之家。你放入檔案（照片、PDF、筆記、試算表）並寫下記憶。系統會讀取它們、切成小段可搜尋的段落，讓你用日常語言搜尋或提問。AI 圖書館員會根據你自己的資料回答，並指出用了哪些段落。它執行在你掌控的機器上，每個帳號都有自己的私人典藏，設計上沒有任何隱藏之處：[延伸閱讀](#延伸閱讀)中連結的文件會說明每個資料表、工作與工具。

本頁是整套系統的前門：呈現整體樣貌，追蹤一次請求與一次上傳在系統中的流程，說明各元件及其職責，介紹程式碼的組織方式，並簡述安全模型。每個較深入的主題都有各自的文件。

## 整體樣貌

```text
 瀏覽器（React 單頁應用程式）
        │  HTTPS
        ▼
 Cloudflare Tunnel ──▶ Caddy（反向代理）        （家用網路：瀏覽器 ──▶ Caddy／連接埠 8080）
                          │
                          ▼
              ┌──────────────────────┐        ┌────────────────────────┐
              │ api  (FastAPI)       │        │ worker                 │
              │  /api/v1  + SPA      │        │  匯入工作、補填迴圈、
              │  代理執行、搜尋      │        │  清理、歷史索引器
              └─┬──────┬──────┬────┬─┘        └─┬──────┬──────┬────┬───┘
                │      │      │    │            │      │      │    │
                ▼      ▼      ▼    ▼            ▼      ▼      ▼    ▼
         PostgreSQL  Valkey  RabbitMQ  物件儲存     （兩個程序共用這四者）
         （事實來源、 （快取、  （喚醒    （原始位元組：
          RLS、        進度匯流排） 提示）  RustFS / R2 / S3 / 本機磁碟）
          pgvector）

   api 與 worker ──▶ AI 供應商（聊天、嵌入、網路搜尋／擷取、MCP 伺服器）
```

- **PostgreSQL 是事實來源。** 帳號、中繼資料、擷取的文字、向量、記憶、對話與可持久化的工作佇列都在這裡。
- **Valkey 是可拋棄的。** 它負責快取並傳遞進度事件；遺失它不會失去任何永久資料。
- **RabbitMQ 只是提醒。** 它讓 worker 快速醒來；唯一的工作帳本是 PostgreSQL 中的工作資料表，所以訊息遺失也無妨。
- **物件儲存存放原始位元組**，絕不放在 PostgreSQL。
- **worker 是獨立的程序**，負責耗時的工作，讓請求保持快速。

詳情：[儲存](./storage.md)與[背景工作](./background-work.md)。

## 一次請求：提出問題

1. 瀏覽器帶著工作階段 cookie，把問題送到 `/api/v1`。
2. 驗證相依項查詢 cookie（`user_session` 中只存權杖的 SHA-256 雜湊），找出帳號及其角色。
3. 請求以不可登入的 `apsor_app` 角色開啟資料庫交易，並為該交易設定 `app.user_id` / `app.user_role`。從此刻起，PostgreSQL 本身只會顯示呼叫者自己的資料列。
4. 路由器驗證輸入並呼叫服務。服務決定該做什麼，並呼叫儲存庫執行 SQL。
5. 對於代理問題，API 會啟動一次**代理執行**：儲存問題，然後在帳號的聊天模型與工具（搜尋典藏、讀取檔案、儲存記憶……）之間循環。搜尋先依語意召回段落，再以關鍵字評分重新排序。執行過程不會在整個生命週期中持有請求範圍的資料庫工作階段。事件會即時串流回瀏覽器。
6. 回答會引用段落（`[file:id#chunk]`），並儲存在對話逐字稿中。

請見[代理](./agent.md)與[分塊與檢索](./chunks-and-retrieval.md)。

## 一次上傳：新增檔案

1. 瀏覽器把檔案 POST 到 `POST /api/v1/files/async`。內容以 1 MiB 為單位讀取，並在串流期間執行上傳上限。
2. API 以不透明的金鑰（`users/{user_id}/files/{2 hex}/{32 hex}{ext}`；可見的檔案庫路徑不在金鑰中）把位元組寫入物件儲存，並在 PostgreSQL 建立一筆可持久化的 `file_ingest_job` 資料列。接著向 RabbitMQ 發出喚醒提示並立即回應。
3. **worker** 領取工作（特權維護工作階段可以跨帳號領取工作，之後切換到工作擁有者的情境），擷取文字（PDF、DOCX、PPTX、試算表、帶視覺辨識的圖片等），切成分塊，可選擇請輔助模型為每個分塊寫一段簡短情境，計算嵌入，並寫入 `chunk` 資料列（文字與嵌入）。
4. 只有在工作發布時，新的檔案版本才會成為目前版本。進度透過 Valkey 事件顯示在瀏覽器中。
5. 若出錯（例如嵌入供應商額度用完），分塊文字仍會儲存，嵌入則維持待處理。等補填迴圈填入向量後，該段落才能被搜尋到。

請見[儲存](./storage.md)、[背景工作](./background-work.md)與[分塊與檢索](./chunks-and-retrieval.md)。

## 技術堆疊

| 層次 | 選擇 |
|---|---|
| API | Python 3.13、FastAPI、SQLAlchemy 2 async、Alembic、psycopg 3 |
| 儲存 | PostgreSQL 17 搭配 pgvector（fp16 `halfvec` 嵌入，由 root 選擇 HNSW 索引或精確掃描），並以 `pg_trgm` 進行路徑模糊搜尋；原始位元組位於 RustFS（預設）、Cloudflare R2、任何 S3 相容儲存桶或本機磁碟 |
| 快取 | Valkey／相容於 Redis，附記憶體內備援 |
| 佇列提示 | RabbitMQ（`apsor.ingest`），選用 |
| 檢索 | 精確的 pgvector 內積召回（本機嵌入模型或 OpenAI 相容的嵌入 API）、對 CJK 雙字組與拉丁詞做記憶體內 BM25、RRF |
| AI | DeepSeek `deepseek-flash`、Anthropic Claude、OpenAI GPT、Google Gemini，或任何 OpenAI 相容的聊天端點；DeepSeek、OpenAI 與 OpenAI 相容的聊天、視覺與嵌入呼叫使用官方的 `openai` Python SDK，Claude 使用官方的 `anthropic` SDK，Gemini 使用官方的 `google-genai` SDK（其無狀態的 Interactions API） |
| 前端 | React 19、TypeScript、Vite、React Router、React Query、Orval |
| 部署 | 搭配 Caddy 與 Cloudflare Tunnel 的 Docker Compose，或連接埠 8080 的家用網路模式 |

## 元件與各自的職責

| 元件 | 負責 |
|---|---|
| `frontend/` SPA | 英文、繁體中文與簡體中文介面；透過 React Query 與由 `frontend/openapi.json` 產生並提交的 Orval 用戶端處理伺服器狀態。在 Docker 映像檔內編譯。 |
| `api`（`backend/app/main.py`） | 驗證、帳號、`/api/v1` 路由、SPA 後備（API 路由優先）、檔案與記憶寫入、搜尋、持久化代理、設定。 |
| `worker`（`apsor-archive worker`、`backend/app/worker.py`） | 可持久化匯入工作的預設處理者，另外執行嵌入、縮圖、分塊範圍、索引重建、視窗重新索引、儲存清理、聊天上傳回填、歷史索引器與夥伴生平故事等迴圈。`APSOR_INGEST_WORKER_ENABLED=true` 會在 API 內執行相同的迴圈，供單一程序開發使用。 |
| PostgreSQL | 每一項持久的事實、列級安全性、向量、工作佇列。 |
| Valkey | 快取、進度事件、SVG 繪製快取。可拋棄。 |
| RabbitMQ | 低延遲的工作喚醒。絕不是第二本帳本。 |
| 物件儲存 | 原始位元組。 |
| Caddy + Cloudflare Tunnel | 終止 TLS 的入口，不需開放連接埠；Caddy 代理到 `api`。 |

兩個程序都在 `backend/app/bootstrap.py` 中建立共用資源（資料庫、快取、進度匯流排、儲存、密鑰加密器、AI 執行階段），並透過 `app.state` 提供。

## 程式碼配置：垂直切片

後端程式碼依功能分組，而不是依技術層次。`backend/app/module/` 下的每個切片（`knowledge`、`agent`、`auth`、`companion`、`mcp`、`prompt`、`web_research`）都有相同的資料夾：`router`、`schema`、`service`、`repository`、`model`、`domain`、`protocol`、`exception`，以及 `dependencies.py`。

```text
請求 ─▶ router ─▶ service ─▶ repository ─▶ PostgreSQL
        (HTTP)    (規則)      (SQL)
                   │
                   └─▶ domain（純函式）／ protocols（轉接器）
```

- **router** 只處理 HTTP。**service** 持有規則，絕不匯入 FastAPI。**repository** 負責 SQL。**domain** 模組是純邏輯。
- 每個切片自行組裝自己的相依項。跨切片的接線只發生在 `dependencies.py`（以及入口層的 `bootstrap.py`）。
- `backend/app/infrastructure/` 放轉接器（資料庫工作階段、快取、檔案、佇列、AI 供應商、安全性、MCP 用戶端）；`backend/app/shared/` 放小型純輔助函式。
- `uv run lint-imports` 會強制執行 `backend/pyproject.toml` 中的契約：服務、領域、協定與儲存庫不匯入網頁框架；領域是純的；服務透過協定存取持久層與轉接器；任何切片都不會深入另一個切片的內部。前端則由 `bun run check:boundaries` 強制執行工作區邊界。

完整的專案結構與檢查項目請見[開發](./development.md)。

## 安全模型簡述

簡單來說：一個 root 帳號管理人員與全域設定，每個帳號都有自己的私人典藏，而資料庫本身會拒絕把一個帳號的資料列顯示給另一個帳號。

- **一個 root，多個帳號。** 只存在一個 `root` 帳號（由部分唯一索引強制）；其他人都是一般 `user`。root 管理帳號與全域執行設定，但**不是**資料超級使用者，無法透過一般 API 查詢讀取其他帳號的典藏。
- **工作階段。** 密碼以 Argon2 雜湊。工作階段權杖只以 SHA-256 雜湊存在 `user_session`；cookie 為 HttpOnly、SameSite=Lax，並在 HTTPS 後方設為 Secure。
- **列級安全性（RLS）作為後盾。** 每個私有資料列都帶有 `user_id`，複合 `(id, user_id)` 外鍵讓關聯留在同一個帳號內，`apsor_app` 角色上強制的 RLS 即使在服務忘了加篩選時，也會拒絕跨帳號讀寫。驗證資料表不在 RLS 內（登入發生在使用者存在之前）；全域設定資料表為人人可讀、root 可寫。請見[資料模型](./data-model.md)。
- **加密的供應商金鑰。** 儲存在資料庫中的 API 金鑰會加密保存（Fernet），絕不記錄、絕不以明文回傳，也絕不放進 URL。R2 憑證以唯讀方式掛載，不會成為環境變數。
- **受信任的復原。** root 可以重設密碼，也可以明確地模擬某個帳號。模擬是可見的，使用有標記的目標工作階段，結束時需要 root 密碼。請把 root 視為最高信任的憑證；RLS 不是對抗惡意 root 的保護。
- **狹窄且有文件記載的例外。** 與指名帳號唯讀共享單一檔案或資料夾子樹（`file_share`，只在「與我共享」服務內讀取，該服務也讓收件者搜尋被分享檔案的目前片段）；圖書館員的全域故事記憶（每個已登入帳號可讀，只有 root 可寫）；帶有加密靜態標頭的每帳號 MCP 伺服器；夥伴管理（root 可看夥伴資料表，並有存取記錄，絕不包含典藏資料表）；以及儲存清理（root 只看到每帳號的計數）。其他典藏資料表都沒有共享或管理政策。
- **AI 端點是每帳號指派。** 帳號被指派 AI 端點（`chat_provider_config` 的資料列）；模型、推理強度與金鑰都在端點上，由 root 全域管理。

完整模型與威脅說明請見[安全性與隱私](./security.md)。

## 語言政策

英文為標準版本：程式碼、註解、文件、提交訊息與 pull request 都以英文撰寫。介面與每份文件都提供完整的繁體中文（zh-TW）與簡體中文（zh-CN）翻譯，並與英文來源一起更新。使用者的典藏內容、檔案名稱、引用與模型輸出絕不翻譯。

## 檢索簡述

搜尋以向量優先，分三個步驟找出段落。查詢只嵌入一次，並以 PostgreSQL 內的內積搜尋（預設為精確掃描，或 pgvector 的 HNSW 索引）為每個來源種類各自召回最接近的 256 個目前段落。接著只對這些段落，在記憶體內以 CJK 雙字組與拉丁單字計算 **BM25** 關鍵字評分（BM25 依段落的字詞與查詢的吻合程度排序）；資料庫中不儲存任何關鍵字索引。最後，**倒數排名融合**（RRF）合併向量順序與 BM25 順序，每種來源各自保留一份前段名單，讓摘要不會被檔案分塊擠掉。另一條通道以 256 字元視窗，對對話歷史做相同的處理。嵌入模型是必要的：沒有查詢向量時搜尋不會回傳任何結果，而嵌入失敗的分塊雖會立即儲存，卻要等 worker 的 `EmbeddingBackfill` 迴圈補上向量後才能被搜尋到。細節與設計理由：[分塊與檢索](./chunks-and-retrieval.md)。

### 檔案片段的情境式檢索

從文件中段切出的分塊，常缺少點明主題的字詞。僅針對檔案分塊，worker 可以請帳號的輔助聊天模型為每個分塊寫一段簡短情境（輸出最多 100 個 token），並存入 `chunk.context`。原始的 `chunk.content` 絕不改變；嵌入與 BM25 評分都使用情境加內容。它絕不會讓匯入失敗。完整說明請見[分塊與檢索](./chunks-and-retrieval.md)；補填指令請見[設定](./configuration.md#情境式檢索)。

### 檔案片段的頁碼

來自 PDF、PPTX 投影片與 DOCX 檔案的檔案分塊，可以記錄其文字所屬的頁碼（`chunk.page_start` / `chunk.page_end`，從 1 起算）。代理結果與引用標籤會顯示頁碼，開啟被引用的檔案時檢視器會從該頁開始。完整說明請見[分塊與檢索](./chunks-and-retrieval.md)；重新索引較舊檔案的說明請見[設定](./configuration.md#頁碼重新索引)。

## 嵌入常見問題

### 我需要嵌入模型嗎

需要。搜尋以向量優先，因此每個分塊都需要嵌入，沒有查詢向量的搜尋不會回傳任何結果。Compose 已經替你執行了一個。

**預設：內建的小型模型。** `docker-compose.yml` 會執行一個 `embedding` 服務，使用 `blink-multilingual-64M`
（MIT 授權、256 維，以官方 model2vec 函式庫執行，約 550 MiB 記憶體）。它不需要金鑰、不開放主機連接埠，映像檔建置後也不需要網路，
所以執行 `docker compose up -d --build` 就夠了。

**較強的本機模型。** 把 a8m 覆寫檔加入 `.env` 的 `COMPOSE_FILE`，即可換成 `bekko-embedding-v1-a8m`
（384 維、以官方 sentence-transformers 函式庫的 OpenVINO CPU 後端執行、閒置約 1 GiB 記憶體、處理長分塊後峰值約 2.5 GiB、重新嵌入時每秒約 10 個分塊）：

```bash
COMPOSE_FILE=docker-compose.yml:docker-compose.embedding-a8m.yml
docker compose up -d --build
```

**外部的 OpenAI 相容嵌入 API。** 把 `docker-compose.embedding-external.yml` 加入 `COMPOSE_FILE`，
即可停止本機服務並移除它的預設值，然後在設定 -> 供應商登錄 -> 嵌入中設定該 API（建議使用；金鑰會加密儲存），
或寫在以唯讀方式掛載的 `.secrets/openai.env`。根目錄 `.env` 中的 `APSOR_EMBEDDING_*` 不會傳進容器。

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

在設定好 API 之前，搜尋不會有任何結果，上傳的檔案也會等待嵌入。在設定頁選的供應商一律優先於 Compose 預設值。
細節請見[設定](./configuration.md#選擇嵌入模型)。

嵌入模型變更後，worker 會自行重新嵌入現有分塊，然後重建向量索引；期間搜尋持續可用，涵蓋已重新嵌入的分塊。見[背景工作](./background-work.md#411-向量維護)。

### 什麼是帶符號雜湊嵌入器

它是程式碼中離線的預設值，只作為薄弱的備援保留，**不建議使用**。它是一個確定性的特徵雜湊向量化器，不是訓練過的神經網路模型。每個詞元（CJK 雙字組、拉丁詞彙或拉丁三字元序列）都會以 BLAKE2b 雜湊到 384 個桶之一。雜湊摘要的一個位元會成為正負號，因此碰撞會部分抵消，而不是總是疊加在一起。桶值會累積，向量則會進行 L2 正規化。

```text
token -> BLAKE2b -> bucket 0..383 + sign(+1/-1) -> accumulate -> normalize
```

結果：

- **沒有模型下載、沒有 GPU、沒有金鑰。** 它在 CPU 上執行，每個分塊只需數微秒，且每個向量只需數 KB 的 RAM。
- **詞彙層面，而非語意。** `car` 與 `automobile` 是不同的詞元，因此召回效果僅略優於字詞重疊，向量優先的搜尋也會承襲這項弱點。想要好的結果，請使用真正的嵌入模型。
- **確定性。** 相同的文字永遠產生相同的向量，這讓匯入與測試可重現。

## 資料模型簡述

結構描述遵循三條規則：來源中繼資料放在其所屬資料表，統一的 chunk 資料表只存來源鍵，且每個私有資料列都恰好有一位擁有者。檔案、資料夾、記憶、摘要與代理歷史項目都餵入同一個 `chunk` 資料表（文字加嵌入，不儲存關鍵字索引）。應用程式共有 57 個資料表。私有資料表帶有 `user_id` 並強制列級安全性；全域設定資料表為人人可讀、root 可寫；驗證資料表（`app_user`、`user_session`）位於 RLS 之外，因為登入發生在使用者情境存在之前。唯一僅限 root 的資料表是 `storage_cleanup_run`。每個資料表及其存取類別都記載於[資料模型](./data-model.md)。

## 原始位元組簡述

原始位元組不會存放在 PostgreSQL 中。它們位於本機磁碟、私人 Cloudflare R2 儲存桶，或 S3 相容儲存桶（預設為 RustFS），由 `file.storage_backend` 依檔案選擇。儲存金鑰是不透明的，因此可見的檔案庫路徑可以改變而不動到位元組；擷取出的分塊則留在 PostgreSQL。包含版本、紙簍、清除與清理在內的細節，請見[儲存](./storage.md)。

### 串流與記憶體使用

上傳與下載以 1 MiB 的區塊串流原始位元組，而不是把整個檔案載入記憶體。
`POST /files/async`、已棄用的同步 `POST /files`、聊天上傳與夥伴影格都逐塊讀取
請求內容，並在串流期間執行各自的上傳上限：超過上限的上傳會在超出上限的第一個
位元組處停止，並回傳與先前相同的 `413` 錯誤。在本機磁碟上，每次寫入都先寫到目的資料夾中的暫存檔，
直到最後一個區塊完成後才以重新命名放到定位。在 R2 與 S3 相容儲存上，小於一個
8 MiB 分段的檔案以單一請求寫入；較大的檔案使用 8 MiB 分段的 S3 multipart
upload，任何失敗、拒絕或被取消的請求都會中止該 multipart upload，因此不會
留下不完整的物件或孤立的分段。內嵌內容、附件下載、共享檔案下載與資料夾 ZIP
都從儲存串流，HTTP `Range` 請求則以後端本身的範圍讀取提供（磁碟上的 seek、
物件儲存上的範圍 `GET`）；儲存端自行拒絕的範圍（S3 `InvalidRange`）會以 `416`
與 `Content-Range: bytes */size` 回應，而不會被當成儲存服務中斷。資料夾複製、
單一檔案複製與複製共享項目，都會從一個已儲存物件串流到
另一個，並在傳輸途中計算雜湊。

需要隨機存取完整檔案的解析器（PDF、DOCX、PPTX、試算表、縮圖與圖片解碼）
不會收到放在記憶體中的原始檔。擷取 worker 與同步 `POST /files` 會把原始檔串流到
私有暫存檔，再把它的路徑交給解析器，因此記憶體只放一個區塊加上解析器解碼的
內容；擷取結束時，不論成功或失敗，暫存檔都會被刪除。隨聊天訊息送出的圖片與夥伴影格同樣從
這種暫存檔解碼，因此記憶體中只有解碼後的圖片與小型的重新編碼結果。仍有三種
輸入會整份讀入，因為使用者需要單一緩衝區：純文字原始檔（解碼為單一字串，受
上傳上限約束）、以內嵌方式送給視覺供應商的圖片，以及隨聊天訊息送出的圖片
縮放版本。

### 讓事件迴圈保持順暢

API 用同一個 asyncio 事件迴圈處理所有請求、SSE 串流與代理執行，因此任何執行一段時間的同步函式都會拖慢它們全部。每個程序（API 與工作程序）因此保有一個有上限的執行緒池專門處理純 CPU 工作（`APSOR_CPU_WORKERS` 個執行緒，預設 `min(2, CPU 數)`），由 `bootstrap.py` 建立，以 `state.cpu_runner` 交給服務使用。每個搜尋池（檔案、記憶、摘要、歷史，以及代理自己的記憶池）在記憶體內的 BM25 重新排序都在那裡以純字串執行；資料列先在迴圈上讀出，資料庫工作階段或 ORM 物件從不進入執行緒。純 Python 函式執行時仍持有 GIL，所以執行緒池不會讓它變快；它讓迴圈每隔幾毫秒就能輪到一次，而不必等整個函式跑完。重新排序的文字正規化也改為每個字元只分類一次，之後以 C 的速度轉換整個字串，讓重新排序便宜約五分之一，產生的詞項完全相同。

另有兩項變更讓代理的一個步驟不再卡住迴圈。一個步驟只載入一次對話紀錄，並在壓縮檢查、上下文與狀態量測之間重複使用（過去會把整段對話載入三次；條目只會附加，中間也不會寫入任何東西）。這次載入以文字讀出條目的 JSON 欄位：查詢在迴圈上執行，把 JSON 解碼成對話紀錄條目則以純字串在 CPU 執行緒池上執行，讓長對話數十毫秒的解碼不佔用迴圈（歷史索引器與回填在工作程序中讀取條目，維持不變）。DeepSeek 的官方權杖計數改用分詞器會釋放 GIL 的批次呼叫，在工作執行緒上一次編碼一段 64,000 字元；原本的呼叫每段會持有 GIL 約 40 毫秒。兩種做法的結果、工具結果與送給模型的上下文都逐位元組相同（`tests/test_event_loop_offload.py`）。

三種 INFO 記錄行說明時間花在哪裡，沿用 `key=value` 格式，且從不包含使用者文字：`search phases`（快取鍵與查詢、查詢嵌入、各池的召回、分塊計數、重新排序、補齊資料、寫入快取）、`search_knowledge phases`（搜尋、產生工具結果、歷史標籤）與 `agent tool phases`（工具本身與一旁夥伴的回想），以及每次呼叫供應商前的 `agent step phases`（載入對話紀錄、補充內容、建立上下文、計數計畫與官方計數、壓縮檢查（包含它自己的載入與計數）、提供的工具、狀態區塊與請求）。同時進行的階段分別計時，所以一行的各項加總可能超過它的 `total_ms`。

API 也執行一個事件迴圈延遲監看器：一個每次睡 250 毫秒的計時器，醒來時若晚了至少 `APSOR_EVENT_LOOP_LAG_WARN_MS`（預設 100，`0` 關閉），就以 WARNING 記錄 `event loop lag lag_ms=... threshold_ms=...`。出現這一行代表有東西佔住了迴圈，當時進行中的每個請求都跟著等待。

## 延伸閱讀

| 文件 | 內容 |
|---|---|
| [資料模型](./data-model.md) | 每個資料表，分組並附上存取類別（RLS、驗證、全域設定、共享故事資料列、共享）。 |
| [分塊與檢索](./chunks-and-retrieval.md) | 文字如何變成帶有字元範圍與頁碼的分塊、情境式檢索、嵌入，以及向量優先、搭配記憶體內 BM25 與 RRF 的搜尋。 |
| [記憶與情境](./memory-and-context.md) | 統一的記憶資料表、摘要、時間軸、代理逐字稿、僅附加的情境與壓縮。 |
| [儲存](./storage.md) | 檔案庫路徑與儲存金鑰、後端、版本、資料夾、紙簍、清除、清理、共享與聊天上傳。 |
| [代理](./agent.md) | 執行迴圈、工具目錄、`file_id` 定址、核准與圖書館員權限、網路與 MCP。 |
| [代理工具](./agent-tools.md) | 每個代理工具的完整參考：參數、結果、錯誤碼、核准與範例。 |
| [背景工作](./background-work.md) | 匯入工作、worker 與每個背景迴圈、RabbitMQ、Valkey 快取與 SVG 沙箱。 |
| [功能詳解](./features.md) | 產品逐頁的功能。 |
| [設定](./configuration.md) | 供應商、每個帳號的模型、代理與匯入設定。 |
| [部署](./deployment.md) | 一步步安裝、家用網路、儲存、更新。 |
| [開發](./development.md) | 本機環境、檢查、專案結構。 |
| [安全性與隱私](./security.md) | 帳號隔離、金鑰與有文件記載的例外。 |
| [Cloudflare Tunnel](../cloudflare-tunnel.md) | 不開放連接埠即可發布典藏（英文）。 |
