# 背景作業與支援服務

[English](../background-work.md) · **繁體中文** · [简体中文](../zh-CN/background-work.md)

## 這是什麼、為什麼需要它

當你上傳一份 30 頁的 PDF，檔案庫有一大堆耗時的工作要做：讀取每一頁（有時要用視覺模型）、把文字切成小段、請嵌入（embedding）模型為每一段算出向量、畫一張小預覽圖，再把一切寫下來。這可能花上幾秒到好幾分鐘，而網頁請求不該等那麼久，所以網頁伺服器只做快的那一部分：存下原始位元組、寫入一列「請處理這個檔案」的資料，然後立刻回應。另一個程式，也就是 **worker**，會把這一列接過去，做慢的那一部分。

這一列稱為一個**工作（job）**。所有工作構成工作佇列，存放在 PostgreSQL（`file_ingest_job` 資料表）。PostgreSQL 是唯一記得「有哪些工作、做到哪裡」的地方。另有兩個輔助服務讓系統更快，但兩者都不是事實的來源：

- **RabbitMQ** 是選用的門鈴。工作一排入佇列就按鈴通知 worker，讓它不必等到下一次輪詢。門鈴壞了或根本沒有，worker 也只是每秒查一次資料庫。
- **Valkey**（與 Redis 相容的記憶體儲存）是用完即丟的筆記本，存放快取與即時進度訊息。它被清空或連不上時什麼都不會遺失，只是在重新填滿之前稍微慢一點。

除了匯入（ingestion），worker 還會執行幾個小型的內務迴圈（為對話歷史建立索引、替舊檔案補縮圖、補上缺少的嵌入向量等等）。下面逐一說明，並解釋每個迴圈如何留在單一帳號的隱私邊界內，以及 worker 在中途被終止時會發生什麼事。

相關文件：[architecture](./architecture.md)、[configuration](./configuration.md)、[features](./features.md)、[security](./security.md)、[chunks and retrieval](./chunks-and-retrieval.md)、[storage](./storage.md)。

## 目錄

1. [各個程序與分工](#1-各個程序與分工)
2. [匯入管線](#2-匯入管線)
3. [重新匯入與文字工作](#3-重新匯入與文字工作)
4. [worker 執行的每個迴圈](#4-worker-執行的每個迴圈)
5. [明確的維護指令](#5-明確的維護指令)
6. [Valkey](#6-valkey)
7. [RabbitMQ](#7-rabbitmq)
8. [SVG 沙箱](#8-svg-沙箱)
9. [供應商故障絕不讓匯入失敗](#9-供應商故障絕不讓匯入失敗)
10. [名詞表](#10-名詞表)

## 1. 各個程序與分工

```text
 browser ──► API process (FastAPI) ──► PostgreSQL  (the ledger: jobs, files, chunks)
                │      │                   ▲
                │      └─ wake-up ──► RabbitMQ ─┐   (optional hint)
                │                               ▼
                └─ progress events ◄── Valkey ◄── worker process
                                (cache + pub/sub, disposable)
```

| 程序 | 職責 |
| --- | --- |
| API（`api` 服務） | 驗證請求、儲存原始位元組、寫入工作列、發出 RabbitMQ 喚醒訊息、透過 SSE 轉送進度。預設不會去消化佇列。 |
| Worker（`worker` 服務、`apsor-archive worker`、`make worker`；程式碼在 `backend/app/worker.py`） | 領取並執行工作，並執行第 4 節的每個迴圈。 |

`backend/app/bootstrap.py` 為兩個程序建立相同的資源（資料庫、快取、進度匯流排、儲存、密鑰加密器、AI 執行階段）。worker 再加上 `BackgroundServices`，也就是那組迴圈。

**單一程序開發模式。** 設定 `APSOR_INGEST_WORKER_ENABLED=true`（預設 `false`）時，API 會在自己的程序內一併執行匯入迴圈、RabbitMQ 消費者、聊天上傳回填、歷史索引器與儲存空間清理 worker（`backend/app/main.py`）。縮圖、嵌入、人生故事、檔案索引重建、視窗重新索引、chunk 範圍與向量維護的迴圈只由專用 worker 啟動。兩種模式使用同一個 PostgreSQL 佇列與同一套租約，所以任何一方都能接手另一方留下的佇列。

`apsor-archive worker --once` 讓每個迴圈各跑一次（有 drain 的迴圈就排空）然後結束，用於測試與除錯。

### 迴圈如何留在單一帳號的隱私邊界內

每個私有資料表都啟用強制的列級安全（RLS：當連線不是以擁有者身分行事時，PostgreSQL 本身就拒絕讓它看到該列；見 [security](./security.md)）。因此 worker 處處遵循同一個模式：

1. **維護連線（maintenance session）** 只用來找出 *id*（工作 id、檔案 id、擁有者 id），絕不讀取名稱、路徑或內容。
2. 所有對帳號資料的實際工作，都在該擁有者的 `user_session(user_id, role)` 內進行，它會在交易內設定 `app.user_id` / `app.user_role`。
3. 工作途中的提交使用 `commit_and_reapply`，因為單純的 `commit()` 會悄悄把連線還給擁有者登入角色並丟失 RLS 情境。
4. 在呼叫緩慢的模型、嵌入供應商或儲存時，不會讓資料庫交易一直開著。

只有 root 專用的儲存空間清理 worker 在作法上是例外：它用 root 的 `system_session` 處理自己的帳本，但仍在各帳號自己的 `user_session` 內清除資料（見 [4.8](#48-儲存空間清理-worker)）。

## 2. 匯入管線

### 2.1 工作狀態

```text
queued ─► parsing ─► chunking ─► embedding ─► summarizing ─► ready
   ▲          │          │            │            │
   │          └──────────┴────────────┴────────────┴──► failed
   └─────────────── retry (failed jobs, bounded) / stale-lease requeue
```

`file_ingest_job.status` 為 `queued`、`parsing`、`chunking`、`embedding`、`summarizing`、`ready`、`failed` 之一（`backend/app/module/knowledge/model/ingest_job_model.py`）。`summarizing` 是最後的「發布」步驟。另有一句給人看的 `stage` 文字顯示在進度條旁。

主要欄位：`source_kind`（`upload`、`text` 或 `reingest`）、`path`、`storage_key` / `storage_backend`（內容；重新匯入時為 NULL）、`attempts`、`attempt_token`、`target_file_id`、`base_file_id` / `base_known`、`source_file_id`、`reingest_mode`、`chunk_profile`、`error_code`、`error_detail`，以及下列進度欄位。一個部分唯一索引限制每個 `(user_id, path)` 只能有一個進行中的工作，所以同一路徑的兩次上傳不會同時執行。

### 2.2 領取與租約

worker 用 `SELECT ... FOR UPDATE SKIP LOCKED` 領取最舊的排隊工作：已被其他 worker 鎖住的列會被略過而不是等待，所以兩個 worker 絕不會拿到同一個工作。領取時會設定 `status = parsing`、`attempts` 加一，並寫入新的隨機 `attempt_token`。

- **租約就是心跳。** 工作執行期間，回報器大約每秒寫入一次進度，每次寫入都會更新 `updated_at`。處理中的工作若 `updated_at` 比 `APSOR_INGEST_JOB_STALE_SECONDS`（預設 300 秒）還舊，就視為已被遺棄。
- **權杖就是柵欄。** 每次進度寫入、檢查點提交與發布，都以工作仍帶有該次嘗試的 `attempt_token` 為條件（`owns_attempt` 會鎖住該列）。失去租約的嘗試（例如凍結了十分鐘的 worker）什麼都改不了：它會回復自己以該權杖暫存的內容並停止（`IngestLeaseLostError`）。
- **過期恢復。** worker 啟動時（`IngestWorker.startup`），以及 RabbitMQ 訊息指向已過期租約時，`requeue_stale` / `requeue_one` 會把被遺棄的工作放回 `queued` 並清除權杖。恢復不會多消耗一次嘗試。`attempts` 已達 `APSOR_INGEST_JOB_MAX_ATTEMPTS`（預設 3）的工作會變成 `failed`，`error_code = ingest_worker_lost`，其暫存內容也會被刪除。被中斷那次嘗試留下的半成品檔案版本，會先在擁有者的連線內丟棄。
- **重試。** 擁有者可透過 API 重試失敗的工作；嘗試次數不會歸零，所以重試是有上限的。以 `ingest_target_changed` 失敗的工作永遠不能重試（見第 3 節）。

由環境變數提供初始值、並可在執行期於 `ingest_config` 修改的限制：輪詢間隔（`APSOR_INGEST_POLL_SECONDS`，1 秒）、同時執行的工作數（`APSOR_INGEST_MAX_INFLIGHT_JOBS`，2）、擷取執行緒（`APSOR_INGEST_EXTRACT_WORKERS`，2，供解析與切塊共用的 `ThreadPoolExecutor`）、嵌入並行數（`APSOR_INGEST_EMBEDDING_CONCURRENCY`，6，共用的 semaphore）、嵌入批次大小（16），以及單一檔案上傳上限（`APSOR_MAX_UPLOAD_BYTES`，100 MiB，在每次上傳開始時讀取）。見 [configuration](./configuration.md)。

迴圈（`IngestWorker.run_forever`）在佇列有工作時不休眠地持續領取，只在佇列為空時等待 `poll_seconds`。收到 SIGINT/SIGTERM 時停止領取，並讓已領取的工作做完。供應商設定只在批次之間重新載入，所以修改金鑰絕不會在執行中的工作底下更換用戶端。

### 2.3 暫存列與原子發布

新版本的檔案絕不能以半成品的樣子出現。所以 worker 把新版本的一切都寫成**暫存（staged）**列：帶有 `staging_token` 的 `file` 列，以及 `is_current = false` 的 `chunk` 列。搜尋、檔案庫與 agent 全都忽略暫存列。檢查點會定期提交暫存列（以權杖為柵欄），讓當機後能清理乾淨。

最後由一個短交易 `FileService.publish_pending` 一次完成切換：把前一版標為非目前、把新檔案與其 chunk 標為目前、必要時建立父資料夾、遞增搜尋快取版本，並把工作設為 `ready`。若更早的步驟失敗，暫存列會被刪除（`discard_pending`，只針對仍帶暫存權杖的列，絕不碰已發布的版本）。*重新匯入*所用的原始檔與現行檔案共用，所以失敗與恢復都不會刪掉它。

### 2.4 進度與 SSE 即時更新

處於 `parsing` 或 `chunking` 時，可為 NULL 的 `stage_done`、`stage_total`、`stage_unit` 說明目前在做什麼（「第 7 頁，共 30 頁」「第 12 個 chunk，共 40 個」、DOCX 的段落或列、PPTX 的投影片、已繪製的 PDF 頁）。它們在進入嵌入、發布與終止狀態時清除。試算表的進度較粗略（以工作表為單位）。`chunks_total` / `chunks_embedded` 追蹤嵌入進度。

即時進度只是一種最佳化：

1. 每次提交的更新，都會在 Valkey 頻道 `apsor:ingest:progress:{job_id}` 發布一則精簡事件。發布有一秒逾時；匯流排故障只代表少一次畫面更新，絕不會拖慢擷取時間。
2. `GET /api/v1/files/ingest-jobs/{id}/events` 以 Server-Sent Events（SSE）串流事件，每 15 秒送出一次 keep-alive。
3. 若 Valkey 無法使用，同一個端點會退回以一秒為間隔、限定擁有者的資料庫輪詢，直到工作進入終止狀態。JSON 工作端點則是這個退路的退路，具持久性。

## 3. 重新匯入與文字工作

三種 `source_kind` 都走同一條 worker 管線、遵守同樣的暫存與發布規則；差別只在位元組從哪裡來。

| `source_kind` | 由誰建立 | 內容 |
| --- | --- | --- |
| `upload` | `uploadFileAsync`（以及複製進檔案庫） | 原始位元組已存放在工作的 `storage_key` 之下 |
| `text` | 直接傳入文字，以及 agent 的 `text_edit` 工具 | 完整的 UTF-8 文字，存成小型暫存內容，worker 事後會刪除 |
| `reingest` | 擁有者的「重新匯入」動作，以及 `apsor-archive reindex-pages` | 無：透過限定擁有者的檔案服務讀取現行檔案的原始檔（`source_file_id`） |

**重新匯入模式**（`reingest_mode`，只設定在重新匯入的列）。`vision` 是擁有者明確要求的重新匯入，會以目前的提示詞強制執行視覺步驟（舊列的 NULL 視為 `vision`）。`pages` 是頁碼重新索引：檔案像新上傳一樣擷取（只在一般規則要求時才用視覺，不需要視覺供應商），讓它的 chunk 取得頁碼。無論哪種，新版本都以 `expected_current_file_id` 暫存並發布：若期間有較新的上傳成為目前版本，發布會以 `ingest_source_stale` 失敗，較新的檔案維持不變。

**來自 `text_edit` 的文字工作。** agent 自己從不寫入位元組或資料列；它只排入一個普通的文字工作，所以儲存、切塊、嵌入、版本管理與 RLS 都是一般的那一套。讓這件事安全的細節：

- **預留檔案 id。** 排入佇列時，工作會預留它即將發布的版本 id（`target_file_id`，每位擁有者唯一）。因此 agent 在該列存在之前就能指名新檔案，worker 暫存版本時也使用這個 id。若先前某次嘗試已發布預留 id、卻在把工作標為完成前當掉，重試會直接視為完成（`ReservedFileAlreadyPublishedError`），絕不會把同樣的文字再發布到較新的版本之上。
- **每次嘗試各自的暫存權杖。** 每次嘗試以自己的 `attempt_token` 暫存，所以第二次嘗試只能丟棄或發布屬於自己的那一列。
- **發布柵欄 `ingest_target_changed`。** 上傳或文字工作會記下排入佇列時該路徑上的現行檔案（`base_file_id`，路徑原本空著則為 NULL；`base_known` 標示有記錄的工作）。發布時，若該路徑現在是另一個檔案（有東西被移到這個路徑），或預期的那個檔案不見了（被移走），工作就以 `ingest_target_changed`（HTTP 409 代碼）失敗且無法重試：否則它會蓋住被移動的檔案，或悄悄遺失一次編輯。
- **每個帳號一把樹狀結構 advisory lock。** *Advisory lock（諮詢鎖）* 是 PostgreSQL 在一個交易內持有的具名鎖，不鎖任何資料列。每個帳號有一把樹鎖。每次排入佇列（以及每次重試）以**共享**方式取得；移動或重新命名則以**獨佔**方式取得（嘗試幾秒，之後回報忙碌，而不是排在一次長時間複製之後）。因此移動會看見在它之前排入的每個工作，而且移動做決定時不會有新工作排入。
- **每個路徑一把鎖。** `text_edit` 另外對 `(user_id, path)` 取得交易層級的 advisory lock，並在該路徑仍有進行中的工作時拒絕，所以兩次編輯不會從同一個版本同時出發。

## 4. worker 執行的每個迴圈

`backend/app/worker.py` 的 `run_worker` 以並行任務啟動以下迴圈（第二欄是 `bootstrap.py` 中的 asyncio 任務名稱）。間隔為預設值。

| 迴圈 | 任務名稱 | 節奏 | 可在何處執行 |
| --- | --- | --- | --- |
| 匯入 | `ingest-worker` | 持續執行；閒置時每 `poll_seconds`（1 秒）一次 | worker；API 開發模式 |
| RabbitMQ 消費者 | `ingest-rabbitmq-consumer` | 事件驅動 | worker；API 開發模式 |
| 聊天上傳回填 | `chat-upload-backfill` | 啟動時執行；只在仍有列等待時每 300 秒重試，之後停止 | worker；API 開發模式 |
| 對話歷史索引器 | `conversation-history-indexer` | 每批 100 筆連續處理；閒置時 30 秒 | worker；API 開發模式 |
| 縮圖補齊 | `file-thumbnail-backfill` | 每批 50 個連續處理；閒置時 60 秒 | 僅 worker |
| 嵌入補齊 | `embedding-backfill` | 每批 32 個連續處理；閒置或斷路器開啟時 30 秒 | 僅 worker |
| 檔案索引重建 | `file-index-rebuild` | 有下一個工作就立即接著做；閒置時每 5 秒輪詢 | 僅 worker |
| 視窗重新索引 | `window-reindex` | 每 300 秒；檔案重建在啟動時排入，之後最多每天一次 | 僅 worker |
| 儲存空間清理 | `storage-cleanup` | 有下一個工作就立即接著做；閒置時每 5 秒輪詢 | worker；API 開發模式 |
| 人生故事 | `companion-life-stories` | 依設定輪詢，至少 5 秒 | 僅 worker |
| Chunk 範圍補齊 | `chunk-range-backfill` | 每批 20 個連續處理；閒置時 300 秒 | 僅 worker |
| 向量維護 | `vector-maintenance` | 重新嵌入時連續處理；閒置或暫停時 30 秒 | 僅 worker |
| 網址下載 | `url-downloads` | 每 1 秒輪詢；同時最多 2 個下載 | worker；API 開發模式 |
| Agent 喚醒 | `agent-wakeups` | `APSOR_AGENT_WAKEUP_POLL_SECONDS`（2 秒）；下載結束時會立即催促 | worker；API 開發模式 |
| Agent 排程 | `agent-schedules` | `APSOR_AGENT_SCHEDULE_POLL_SECONDS`（2 秒） | worker；API 開發模式 |
| 無頭 agent 執行 | `agent-headless-runs` | 每 1 秒輪詢，調度器建立執行時立即催促；同時最多 4 個 | worker；API 開發模式 |

某個週期失敗時會記錄日誌（只含 id 與數量，絕不含內容），迴圈繼續；一個壞項目絕不會讓迴圈停下。

### 4.1 匯入 worker

見第 2 節。當機後：租約過期，啟動恢復把工作重新排入佇列，暫存殘留物被丟棄。

### 4.2 RabbitMQ 消費者

見[第 7 節](#7-rabbitmq)。當機後，未確認的訊息會被重新投遞；無論如何，工作都會從資料庫重新讀取。

### 4.3 聊天上傳回填

*做什麼。* 較早的版本把貼上的聊天圖片放在暫存區（`agent_chat_attachment`）。遷移 `e3c9a7d1f5b8` 把每張仍有儲存的圖片複製到 `chat_upload_backfill` 帳本，並移除那張資料表；這個迴圈把每張圖片以一般檔案的形式移入其擁有者的聊天上傳資料夾。對每一列，它讀取舊物件（物件不存在時該列標為 `missing`，對話紀錄保留一則「已不再可用」的說明），透過一般的聊天上傳路徑上傳位元組（暫存原始檔、可持久化的匯入工作、預留的檔案 id），把對話紀錄中每個指名該圖片的項目改寫為指名該檔案，並把該列標為 `moved`，全部在同一個交易中完成。提交之後才刪除舊物件，並把該列標為 `done`。*節奏。* 啟動時執行一次；只在仍有列為 `pending` 或 `moved` 時每 300 秒重複，帳本處理完畢後即停止（全新安裝沒有任何事要做）。*RLS。* 維護連線只回傳列 id 與擁有者 id；每次讀取、上傳與改寫都在擁有者的連線內進行。*當機。* 冪等：提交前當機會讓該列維持 `pending`（最壞情況是儲存中多一份未被參照的副本）；提交後當機，該列為 `moved`，只會重做刪除。讀取或上傳失敗五次的列會標為 `failed`；已是 `moved`、但舊物件嘗試刪除五次仍失敗的列也會標為 `failed`（列一旦移入，嘗試次數就重新計算，並保留其檔案 id）。兩種情況都會留在帳本中作為紀錄。

### 4.4 對話歷史索引器

*做什麼。* agent 可以搜尋過去的對話。這個迴圈把每則使用者訊息、助理訊息與模型撰寫的壓縮摘要，切成原始的 256 字元視窗（32 字元重疊），寫成 `history` chunk，讓一般的搜尋機制找得到。*節奏。* 只要還有候選項目，就每批 100 筆不休眠地處理，之後每 30 秒一次。*RLS。* 維護連線只回傳項目 id；文字在各擁有者的連線內讀取並建立索引。它也會把已刪除對話的視窗標為非目前。*當機。* 游標存在記憶體中，程序啟動時從 id 0 開始；已建立索引的項目會被略過，所以重啟是安全的，而第一次部署會補齊所有過去的對話。

### 4.5 縮圖補齊

*做什麼。* 每個可匯入的檔案版本在 `file_thumbnail` 都有一張小小的 WebP 縮圖（長邊 320 px）。這個迴圈為縮圖出現前的舊檔案補畫缺少的縮圖、重試先前的失敗，並重畫舊版產生器所產生的列。*節奏。* 只要還有候選項目，就每批 50 個檔案連續處理；一次掃描沒找到東西時休眠 60 秒。*規則*（`backend/app/module/knowledge/domain/thumbnail_domain.py`）：`GENERATOR_VERSION` 為 7；低於目前版本的 `none`/`failed` 列會重做；低於 `MIN_READY_GENERATOR_VERSION`（2）的 `ready` 列會重畫，文字類快照（4）、SVG（5）與從解碼後文字開頭繪製的快照，即文字、`.env`、Markdown 與 CSV（7，共用文字解碼與 `.env` 遮蔽修正之後）有較高的門檻，所以只改動快照時只會重畫那些檔案。失敗的繪製最多重試 `MAX_THUMBNAIL_ATTEMPTS`（3）次。版本 7 的發行說明：除了重畫已就緒的文字開頭快照之外，這次升版也會讓每種格式的每個 `none` 與 `failed` 列重新排入一次，因為這些列只要版本低於 `GENERATOR_VERSION` 就會重做。位元組完全相同的內容（複製、重新上傳、資料夾複製）會重用現有縮圖而不再重畫。繪製失敗會被記錄，但絕不讓匯入失敗。*RLS。* id 由維護連線找出；每個檔案在其擁有者的連線內透過 `FileService` 繪製。*當機。* 游標存在記憶體中，掃描到尾端後再從 id 0 重新開始；缺少或過時的列就是待辦清單，所以重啟永遠安全。可用 `APSOR_THUMBNAIL_BACKFILL_ENABLED=false` 關閉（它會把每個原始檔讀一遍）。SVG 會經過[第 8 節](#8-svg-沙箱)的沙箱。

### 4.6 嵌入補齊

*做什麼。* 嵌入供應商當機、額度用盡、拒絕金鑰，或帳號額度已花完時，匯入仍會成功：chunk 保留文字，`embedding` 為 NULL。由於檢索以向量優先，待處理的 chunk 在這個迴圈嵌入它之前無法被搜尋；迴圈會在供應商與帳號允許時立刻補上向量，讓東西不會悄悄遺失。*節奏。* 每批 32 個；有進展時連續處理，閒置或斷路器開啟時休眠 30 秒。*失敗處理*（`backend/app/module/knowledge/domain/embedding_backfill_domain.py`）：系統性錯誤（帳務、配額、驗證、速率限制、當機、網路）會開啟**全域斷路器**，以指數退避 30 秒、60 秒、120 秒……最長 30 分鐘，且絕不記到某一列頭上。歸咎於文字本身的錯誤（HTTP 400、413、422）會逐個 chunk 重試，並累計在 `chunk.embedding_failures`；累計到 5 次就不再重試。嵌入供應商設定變更時，或 root 按下重試時（`POST /system/embedding-backfill/retry`；提示透過 Valkey 傳遞，所以 API 能通知 worker），斷路器會立刻關閉。迴圈會在 Valkey 發布一筆小型狀態紀錄（TTL 24 小時），供 `GET /system/embedding-backfill` 使用。含脈絡的 chunk 以與匯入時相同的組合文字嵌入。重建用的暫存列會被排除。*RLS。* 維護連線只回傳擁有者 id（無擁有者的故事記憶 chunk 算作多一位「擁有者」，在 root 系統連線內處理）；chunk 的讀寫在各擁有者的連線內，以短的、各自提交的批次進行。*當機。* `embedding IS NULL` 就是待辦清單。關閉開關：`APSOR_EMBEDDING_BACKFILL_ENABLED`。

### 4.7 檔案索引重建 worker 與視窗重新索引

*做什麼。* 每個檔案版本都記錄了它被切塊時使用的 `chunk_profile`；在 256 字元視窗之前切塊的檔案即為過時。重建（`file_index_rebuild_job`）由擁有者提出、由 root 為所有帳號提出，或由下方的視窗重新索引提出（`requested_by = 'system'`）。這個 worker 逐檔執行：規劃（短的擁有者連線）→ 切成視窗並為每個視窗提供脈絡：系統工作沿用舊 chunk 的脈絡，其他工作則請帳號的輔助模型產生（不開連線）→ 以 `is_current = false` 與工作 id 暫存新 chunk，分批嵌入 → 交換（一個短交易：鎖住檔案，若它仍是目前版本就取代其 chunk，否則丟棄暫存列）。搜尋全程持續運作，因為每個檔案不是完全舊的就是完全新的。聊天或嵌入額度用盡時，會在碰下一個檔案之前暫停工作；由擁有者之後再繼續，而下方的視窗重新索引會在下一次每日處理時，把因嵌入額度而暫停的 `system` 工作重新排入佇列（若額度仍不足，它會再次暫停）。*節奏。* 每 5 秒輪詢，每個週期最多領取一個排隊中的工作；執行中的工作每 60 秒更新租約，租約為 10 分鐘。每個週期一開始會先處理沒人持有的取消請求，並把過期租約重新排入佇列。*RLS。* 維護連線找 id；每個檔案都在擁有者的連線內執行。*當機。* 租約過期、工作重新排入佇列，被中斷的那個檔案的暫存列從未對搜尋可見；只有完成的交換才會改變目前版本。

*視窗重新索引*（`backend/app/module/knowledge/service/window_reindex_worker.py`）。把所有在 256 字元視窗之前切出的索引轉成視窗形狀。它在啟動時，之後最多每天一次，為每個仍有過時檔案的帳號排入一個 `requested_by = 'system'` 的 `outdated` 重建（已有進行中工作的帳號則不動）。每 300 秒，它會重新切分仍有長於一個視窗之目前 chunk 的記憶，每次交易一則：鎖住該記憶列，把其舊 chunk 標記為非目前版本，並在提交前寫入其視窗，因此搜尋看到的要嘛是舊 chunk，要嘛是新視窗。只有仍在使用中（active、未刪除）的記憶會被重新切分，且狀態條件會在鎖住的列上重新檢查，因此期間被淘汰的記憶會保留其已淘汰的 chunk。若該帳號的嵌入額度不足以涵蓋這則記憶，或任何新視窗沒有取得嵌入向量（嵌入服務停擺），交易便會回滾，舊 chunk 仍可被搜尋，該帳號等到下一個週期再處理。*RLS。* 維護連線找帳號 id；每個帳號的記憶在該帳號自己的連線內處理；無擁有者的故事記憶在 root 系統連線內處理。*當機。* 無害：舊形狀的 chunk 就是待辦清單。

### 4.8 儲存空間清理 worker

*做什麼。* root 可以永久移除舊的紙簍項目與舊的非目前版本以釋放磁碟空間。root 只看得到每個帳號的數量與位元組數，看不到名稱或內容，並且必須重新輸入 root 密碼才能開始一次執行。這個 worker 負責執行。*節奏。* 每 5 秒輪詢。*作法。* 執行帳本 `storage_cleanup_run` 僅限 root，並在 root 的 `system_session` 內領取。領取時 `attempts` 加一，這個**嘗試編號會作為柵欄**，擋住之後每一次進度寫入與租約更新，所以失去租約的 worker 無法覆蓋接手者的執行（租約 10 分鐘）。失去 worker 三次（`CLEANUP_MAX_ATTEMPTS`）的執行會被標為失敗。每個帳號在該擁有者自己的 `user_session` 內以小批次清除（一次一個紙簍項目，或一次 100 個版本）；擁有者的 `storage_cleanup_notice` 總數與 `storage_cleanup_tombstone` 列，與每個批次在同一個交易內更新，儲存的位元組在提交後才刪除。一次執行只移除它開始時計數過的那些 id。*當機。* 租約過期後，下一次嘗試從通知總數與每帳號游標繼續。詳見 [features](./features.md) 與 [security](./security.md)。

### 4.9 人生故事 worker

*做什麼。* 依據該帳號自己的記憶與檔案，使用該帳號的輔助模型與聊天額度，為每位夥伴（companion）撰寫該帳號專屬的人生故事。*階段。* 準備（擁有者連線：檢查、角色設定、有界的素材挑選、額度）→ 撰寫（不開連線；一次有輸出上限的模型呼叫）→ 儲存（擁有者連線：取消檢查、評斷輸出、將故事存為擁有者的 `life_story` 記憶並寫入其中繼資料列、切分視窗、更新羈絆）。*同步工作。* root 編輯或刪除人生故事後，管理服務會排入一個 `sync` 工作（永遠不計為故事工作）；worker 會優先在擁有者的連線中執行它：重新切分已發布故事的視窗、移除草稿與已退役故事的視窗，並刪除已刪除故事的記憶。缺少必要條件時，工作以帶有固定代碼的 `skipped` 結束。*節奏。* 依設定的 `life_story.poll_seconds` 輪詢（絕不低於 5 秒），一次一個工作；每個週期開始時恢復過期租約（600 秒），超過設定的最大嘗試次數即讓工作失敗。*RLS。* 維護連線找 id；每個工作在其擁有者的連線內執行。日誌只含 id 與代碼。

### 4.10 Chunk 範圍補齊

*做什麼。* 較新的 chunk 會記錄 `char_start` / `char_end`，也就是該 chunk 在原始檔中的字元範圍，讓 `read_file` 能顯示逐字摘錄。在範圍欄位出現之前寫入的 chunk（以及由重建或複製重新切出的 chunk）維持 NULL。這個迴圈一次處理一個檔案來補上，不會在請求路徑上重新讀取任何東西。純文字檔的 chunk 會在其儲存的原始檔中定位，所以範圍與新 chunk 一樣精確對應原始檔；其他檔案的 chunk 則放進由它們重組出的文字中。紙簍中的檔案也會補（其原始檔保留到永久刪除為止）。只寫入仍為 NULL 的列，所以是冪等的。*節奏。* 只要還有候選項目，就每批 20 個檔案連續處理，閒置時休眠 300 秒。*游標與略過集合。* 游標存在記憶體中。chunk 無法定位的檔案會加入記憶體中的略過集合，直到程序重啟前不再理會，所以一次掃描一定會結束，壞檔案也不會每個週期被重讀。*RLS。* id 來自維護連線；每個檔案在擁有者的連線內透過 `FileService.backfill_chunk_ranges` 處理。*當機。* 無害：NULL 的範圍就是待辦清單。

### 4.11 向量維護

*做什麼*（`backend/app/module/knowledge/service/vector_maintenance_worker.py`）。讓儲存的向量與 HNSW 索引跟上目前的嵌入模型與 root 的向量搜尋設定。每個週期都會重新整理供應商快照，所以設定頁的變更或改用另一個 Compose 嵌入服務（blink 256、a8m 384 或外部 API）不需重新啟動就會被察覺。**重新嵌入。** `embedding_model` 與目前模型不同、或向量維度不同的 chunk 都是過時的；迴圈透過 `EmbeddingReindexer` 重新嵌入它們，這與 root 的 **重新嵌入檔案庫** 是同一條批次路徑：每批 64 個 chunk，每個帳號每週期最多 8 批，讓每個帳號都有進度；批次在擁有者的工作階段中讀取，呼叫供應商時不持有任何工作階段，而每列只有在 `updated_at` 未變時才寫入（期間被編輯的 chunk 保留較新的狀態）。供應商拒絕的文字（HTTP 400、413、422）或回傳格式錯誤向量的文字會逐一重試；仍被拒絕的 chunk 變成待處理（NULL 嵌入，`embedding_failures` 加一），交給嵌入補齊，所以單一壞文字永遠不會卡住整個流程。向量維度與嵌入器回報的不同代表模型設定錯誤：迴圈會暫停，而不是無止境地重新嵌入。**索引。** 沒有過時列且模式為 `hnsw` 時，它在 autocommit 連線上以 `CREATE INDEX CONCURRENTLY` 為目前模型與維度建立 pgvector 的 HNSW 索引（`maintenance_work_mem = 512MB`，不使用平行建置程序，因為 Docker 預設 64 MB 的 `/dev/shm` 放不下平行建置的共享記憶體），並以 PostgreSQL advisory lock 保護，兩個 worker 永遠不會同時建置。接著刪除其他所有受管理的索引（舊模型的、舊 `m` / `ef_construction` 的，或在 `exact` 模式下全部）。模型變更會立刻刪除舊索引，並在重新嵌入完成後建立新索引。*期間的搜尋。* 召回只為目前模型的列評分，因為舊模型的查詢向量已無法產生；重新嵌入期間，搜尋涵蓋已重新嵌入的列，並隨迴圈推進而擴大。規劃器在索引有效之前會忽略它，所以建置完成前搜尋以精確掃描執行，永遠不必等待。*失敗處理。* 供應商失敗會開啟嵌入補齊的斷路器（30 秒起倍增至 30 分鐘）並暫停迴圈；模型變更會立刻關閉它。建置失敗會刪除無效索引，並在相同的退避後重試；建置途中被終止的 worker 會留下無效索引，下一個週期會刪除並重建。*狀態。* 迴圈將其狀態（`idle`、`reembedding`、`building`、`paused`、`disabled`）、最後的錯誤代碼與最後一次建置時間發佈到 Valkey（24 小時 TTL）；`GET /api/v1/settings/vector-search`（root）再從 PostgreSQL 加上過時與目前 chunk 的數量以及索引清單。*RLS。* 擁有者 ID 與數量來自維護工作階段；每次 chunk 讀寫都在擁有者的工作階段中（無擁有者的故事 chunk 在 root 系統工作階段中）。DDL 不碰觸任何列內容。*當機。* 無害：過時的列就是重新嵌入的待辦清單，系統目錄就是索引的待辦清單。`apsor-archive worker --once` 會把它處理完。

### 4.12 網址下載

*做什麼*（`backend/app/module/knowledge/service/url_download_service.py`）。執行 agent 的 `download_url` 工具排入的下載。工具只插入一筆 `url_download` 資料列；HTTP 連線由這個迴圈持有。*節奏。* 每 `APSOR_URL_DOWNLOAD_POLL_SECONDS`（1 秒）輪詢一次，同時最多執行 `APSOR_URL_DOWNLOAD_CONCURRENCY`（2）個下載；沒有 RabbitMQ 訊息。*方式。* 在維護工作階段中認領時只回傳 id 與新的 `attempt_token`（`FOR UPDATE SKIP LOCKED`）；其餘一切都在擁有者的 `user_session` 中執行。跨越網路 I/O 時不會開著任何資料庫交易：受防護的抓取器（只限公開位址、固定連線、手動重新導向且每一跳都重新審核）開啟網址，內容在位元組上限內串流進儲存空間，進度則以簡短的擁有者交易寫入，大約每秒最多一次。每次進度寫入都會更新租約、讀取 `cancel_requested`，並發佈到 Valkey（`apsor:url-download:progress:<id>`）供聊天的 SSE 串流使用。儲存好的位元組接著交給一個位於可用路徑的普通上傳匯入工作（已被占用的名稱會加上編號），資料列變成 `ingesting`；每個週期都會結算匯入工作已結束的資料列（`ready` 並帶檔案 id，或以該工作的錯誤代碼 `failed`）。被拒絕、失敗或已取消的下載會刪除其部分物件。*當機。* 租約到期（至少 120 秒，且為閒置讀取逾時的兩倍加 30 秒）的下載會重新排入佇列並重設位元組，總共最多認領 `APSOR_URL_DOWNLOAD_MAX_ATTEMPTS`（3）次；之後以 `url_download_failed` 失敗。`apsor-archive worker --once` 會在匯入處理之前先把佇列處理完。細節：[agent 工具](./agent-tools.md#download_url)。

### 4.13 Agent 喚醒與無頭執行

*做什麼*（`backend/app/module/agent/service/wakeup_dispatcher.py`、`headless_run_executor.py`）。兩個迴圈一起啟動（`start_agent_wakeups`），把完成的背景工作變成一個 agent 輪次。worker 不認識模型，調度器也不知道工作是怎麼做的：下載結束時（`ready` 只會在它的匯入工作完成之後，或 `failed`、`canceled`），`url_download` 上的資料庫觸發器會在同一個交易中寫入一筆 `agent_wakeup` 資料列，重複的轉換不會插入任何東西。設定 `APSOR_AGENT_WAKEUP_ENABLED=false` 時不會建立調度器，`download_url` 也不記錄喚醒意願；無頭執行器仍會執行已存在的任何無頭執行。

*調度器的節奏。* 每 `APSOR_AGENT_WAKEUP_POLL_SECONDS`（2 秒）尋找一次到期的資料列，同一程序內的下載一結束就立即尋找；輪詢是 API 端取消或其他程序的保底。*方式。* 在維護工作階段中認領時只回傳 id：同一次來源執行的所有未結資料列在一個租約之下（嘗試權杖、`FOR UPDATE SKIP LOCKED`，每個週期最多 20 次執行）。其餘工作都在擁有者自己的工作階段中進行。對一次來源執行，它會：

1. **屏障。** 只要該次執行的另一個下載仍在進行，資料列就保持 `waiting_barrier`，下一個下載一結束，生產者觸發器就會立即釋放它們。TTL 為 `APSOR_URL_DOWNLOAD_TOTAL_TIMEOUT_SECONDS` 加上 `APSOR_AGENT_WAKEUP_BARRIER_MARGIN_SECONDS`（900 秒），到期即結束等待：已完成的照常投遞，每個缺少的下載標為 `timed_out`。
2. **進行中的執行。** 只要對話有 `running` 或 `waiting` 的執行（不論綁定請求或無頭），資料列就等待 `APSOR_AGENT_WAKEUP_RETRY_SECONDS`（5 秒）後再試。期間若使用者傳了訊息，該次投遞會標為 `merged`。
3. **額度。** 用完聊天額度的帳號會得到 `wakeup_failed` 通知，資料列變成 `failed`。對話已刪除或帳號已停用時資料列同樣會結束（`reason` 說明原因）。
4. 否則它會附加一筆通知項目（只附加），並在同一個交易中建立一個無頭 `agent_run`（`origin = wakeup`）；資料列變成 `delivered` 並帶有 `delivered_run_id`。

連續喚醒沒有次數上限。剩餘的限制是帳號的聊天額度、背景執行上的停止按鈕，以及下載的大小與逾時限制。

*無頭執行器。* 它輪詢沒有嘗試權杖的 `headless` 執行（`ix_agent_run_headless_running`），每 1 秒一次，調度器建立執行時立即進行，同時最多執行 `APSOR_AGENT_HEADLESS_CONCURRENCY`（4）個。在維護工作階段中認領時回傳執行 id 與新的 `attempt_token`，租約為 `APSOR_AGENT_HEADLESS_LEASE_SECONDS`（60 秒）。接著在任何請求之外建立擁有者的 `AgentService`，驅動一般的輪次迴圈；每個 `AgentStreamEvent` 都以盡力而為的方式發佈到每個執行一個的 Valkey 頻道，供附加端點使用。心跳大約每秒一次，更新租約（以權杖防護）並讀取 `abort_requested`；收到停止請求就取消迴圈，執行結算為 `cancelled`。暫停等待核准的執行在此以 `waiting` 結束；由核准端點以綁定請求的方式繼續。租約到期（worker 當掉）的執行會以 `interrupted` 失敗，絕不重跑。執行結算後會設定對話的 `background_activity_at`。

*失敗。* 失敗的週期會被記錄（只有 id 與數量），迴圈繼續。若無法連到模型（未指派端點、端點停用、額度），執行會以對應的代碼失敗，使用者在聊天中看到失敗。喚醒資料列與執行都是擁有者典藏中的私有資料列，會隨帳號一起移除。產品行為見 [代理](./agent.md#喚醒與無頭執行)。

### 4.14 Agent 排程

*做什麼*（`backend/app/module/agent/service/schedule_dispatcher.py`）。把每個帳號到期的排程（[代理](./agent.md#每日排程)）觸發到排程自己的對話中，沿用喚醒路徑：一筆通知項目與一個無頭 `agent_run`（`origin = schedule`、`schedule_id`），由上述的無頭執行器執行。它與喚醒迴圈一起啟動（`start_agent_wakeups`）；設定 `APSOR_AGENT_SCHEDULE_ENABLED=false` 時不會建立它，也不會觸發任何排程（資料列會保留）。API 絕不執行它，`APSOR_INGEST_WORKER_ENABLED` 開發模式除外。

*節奏。* 每 `APSOR_AGENT_SCHEDULE_POLL_SECONDS`（2 秒）尋找一次到期的排程。排程在啟用且 `next_run_at` 已到，或有等待中的「立即執行」請求（`run_now_requested_at`）時到期；被延後的排程會等到 `retry_after`。*方式。* 在維護工作階段中認領時回傳 id、擁有者的角色、帳號是否啟用，以及新的嘗試權杖（`FOR UPDATE SKIP LOCKED`，租約為 `APSOR_AGENT_HEADLESS_LEASE_SECONDS`，至少 30 秒）。其餘一切都在擁有者自己的工作階段中執行：

1. **對話。** 若排程的對話已不存在（已刪除或封存），會先以排程名稱為標題建立新的對話，在它自己的簡短工作階段中、於觸發交易之前完成。
2. **觸發交易。** 排程被鎖定，並與認領的權杖比對（遺失租約時不觸發任何東西）。對話中有 `running` 的執行時，觸發會延後 `APSOR_AGENT_SCHEDULE_RETRY_SECONDS`（15 秒）；`next_run_at` 不變。`waiting` 的執行會被取消，其核准過期（`expired_reason = newer_run`）。
3. **合併。** 定期觸發會計算它錯過的次數（`merged_count`），並把 `next_run_at` 移到現在之後的下一個時間。「立即執行」的觸發則保持 `next_run_at` 不變。
4. **額度。** 用完聊天額度的帳號會得到 `schedule_failed` 通知，不會啟動執行。
5. 否則它會附加一筆通知項目並建立無頭執行；項目、執行、推進後的排程，以及觸發在 `history` 中的那一行（最近 10 次觸發）一起提交，所以排程恰好觸發一次。

停用帳號的到期時間會被略過（`next_run_at` 繼續前進，對話紀錄不寫入任何東西）。

*失敗。* 失敗的週期會被記錄（只有 id 與數量），迴圈繼續；租約到期後，之後的週期會再次認領該排程。排程是私有資料列（`agent_schedule`，僅擁有者的 RLS），會隨帳號一起移除。刪除排程會保留它的對話與執行（`schedule_id` 變為 NULL）。

## 5. 明確的維護指令

這些指令不會自己啟動，由維運人員執行。在 Docker 內，請在 `worker`（或 `api`）容器中執行，例如 `docker compose exec worker apsor-archive recontextualize --dry-run`。

| 指令 | 作用 |
| --- | --- |
| `apsor-archive worker [--once]` | worker 程序（`backend/app/cli.py` 轉交給 `backend/app/worker.py`）。 |
| `apsor-archive recontextualize [--user ID] [--limit N] [--dry-run]` | 為 `context` 為 NULL 的現行檔案 chunk 補上**脈絡檢索（contextual retrieval）**的脈絡，並只重新嵌入那些 chunk。它使用各帳號的輔助聊天模型與嵌入額度，套用前會重新讀取 chunk，且絕不碰記憶、摘要或歷史。`--dry-run` 會印出 `recontextualize_candidate_files=N`。 |
| `apsor-archive reindex-pages [--user ID] [--limit N] [--dry-run]` | 為每個 `file.page_index_version` 為 NULL 的現行 PDF、DOCX、PPTX 檔案排入一個 `reingest_mode = 'pages'` 的 `reingest` 工作，讓其 chunk 取得頁碼。擁有者 id 來自維護連線；候選與工作寫入發生在各擁有者的連線內。曾經有過頁碼重新索引工作（任何狀態）的檔案絕不會被排兩次。實際工作由 worker 在帳號一般的額度下完成。 |
| `apsor-archive reset-root-password`、`init-root`、`show-initial-root-password` | 主機端的 root 帳號復原（`backend/app/root_cli.py`）。 |
| `python -m script.backfill_thumbnails --dry-run` 或 `--apply [--user-id N] [--regenerate]` | 縮圖迴圈的一次性版本，用來立即完成工作，或在繪製器改版後重畫。輸出只有數量。 |
| `script/migrate_storage_to_r2.py`、`migrate_storage_user_prefix.py` | 一次性的儲存遷移（`--dry-run` / `--apply`）：把原始檔搬到 R2，以及把金鑰搬到 `users/{user_id}/...` 之下。 |
| `script/export_openapi.py`、`script/ingest_wikipedia.py` | 開發工具：匯出 OpenAPI 文件；透過 API 載入維基百科範例文章。 |

## 6. Valkey

Valkey 是與 Redis 相容的記憶體儲存（`docker-compose.yml` 中的 `valkey/valkey:8-alpine`，以 `--maxmemory 256mb --maxmemory-policy allkeys-lru` 啟動）。它滿了就靜靜地忘掉最久沒用到的鍵；這正是快取該有的行為。

**裡面有什麼**

| 用途 | 說明 |
| --- | --- |
| 搜尋與讀取快取 | 私有資料的鍵形如 `apsor:u:{user_id}:{version}:{namespace}:{hash}`。`version` 是同一個儲存中的計數器（`apsor:u:{user_id}:{scope}:version`）。對檔案、記憶、摘要或資料夾的任何變更都會**遞增版本**，舊的項目因此不會再被讀取，只會自然過期：不需刪除任何東西就完成失效。預設項目存活時間 `APSOR_CACHE_TTL_SECONDS` = 120 秒。私有資料的快取鍵一律包含 `user_id`。 |
| 網路研究快取 | 搜尋結果 900 秒，擷取的網頁 3600 秒（`web_search_cache_ttl_seconds`、`web_fetch_cache_ttl_seconds`）。 |
| 小型設定快取 | 系統提示詞（30 秒）、常用提示詞（60 秒）、供應商登錄表（30 秒）。 |
| `read_image` 的 SVG 繪製結果 | 繪圖的繪製結果快取 1 小時（超過 1,500,000 位元組不快取）；失敗的繪製（解析錯誤、逾時、過大）記住 10 分鐘，免得有問題的檔案每次讀取都要花一次繪製。重播提示（重播的繪圖當初顯示了什麼）保留 24 小時，佔位圖保留 7 天。 |
| 嵌入補齊的狀態與提示 | `apsor:embedding-backfill:status` 與 `:nudge`，24 小時。 |
| 匯入進度 pub/sub | 頻道 `apsor:ingest:progress:{job_id}`；不儲存任何東西。 |

**為什麼遺失它是無害的。** Valkey 裡沒有任何東西是某件事的紀錄。每個快取值都能從 PostgreSQL 重新算出，每則進度訊息都能從工作列重新讀取。`ResilientCache`（`backend/app/infrastructure/cache/resilient_cache.py`）包住 Valkey 用戶端，遇到任何錯誤就記錄一次警告，並退回到每個程序各自的記憶體快取（`memory_cache.py`）；版本遞增會套用到兩層，所以 Valkey 恢復後不會讀到過時的版本。如果整個儲存以空白狀態重啟，搜尋只會重新計算一次。進度匯流排會退回資料庫輪詢。你唯一會察覺的是速度。

## 7. RabbitMQ

RabbitMQ（`rabbitmq:4-management-alpine`，記憶體上限 384 MB，只在 Compose 網路內）是選用的；隨附的 Compose 檔中，worker 的 `APSOR_RABBITMQ_ENABLED` 為 `true`。拓樸（`backend/app/infrastructure/queue/rabbitmq.py`）：持久的 direct exchange `apsor.ingest`；持久的佇列 `apsor.ingest.jobs`（routing key `job`）；重試佇列 `apsor.ingest.jobs.retry`（routing key `retry`），訊息 TTL 為 30 秒（`rabbitmq_retry_ttl_ms`），到期後以 dead-letter 方式回到主佇列。

- API 在工作列提交之後，發布一則持久訊息 `{job_id, retry_count}`。訊息不含內容也不含狀態。發布有一秒逾時，所以代理程式的問題絕不會拖慢上傳的回應。
- 消費者使用**手動確認（manual ack）**與 **prefetch 1**：處理函式回傳之後才確認訊息，所以程序當機時訊息保持未確認，RabbitMQ 會重新投遞。
- 處理函式從 `file_ingest_job` 重新讀取工作並在那裡領取。若工作尚未可領取（租約仍新，或狀態正在變動），消費者會把 `retry_count + 1` 的延遲副本發布到重試佇列，並確認原訊息。超過 `rabbitmq_max_dispatch_retries`（20）次後就放棄並確認；輪詢的 worker 反正會找到那個工作。
- 消費者以有上限的指數退避（1 秒到 30 秒）重新連線。

重複、遲到或遺失的訊息最多只會增加延遲，因為一切都由資料庫的領取決定。

## 8. SVG 沙箱

SVG 檔是 XML，原則上可以參照其他檔案或執行腳本，繪製器也曾出過漏洞。因此檔案庫絕不在 API 或 worker 程序內繪製 SVG（`backend/app/module/knowledge/service/svg_rasterizer.py`、`svg_raster_child.py`）。同一個沙箱負責繪製 SVG 縮圖，以及 agent 的 `read_file(read_image=true)` 圖片。

- **子程序。** 每次繪製都啟動 `python -I`（隔離模式：沒有使用者 site、沒有 `PYTHON*` 變數），使用**空的環境變數**與空的工作目錄，10 秒後強制終止（`SVG_RENDER_TIMEOUT`）。
- **資源限制**在子程序內設定：位址空間 512 MiB（`RLIMIT_AS`）、CPU 15 秒、64 個開啟檔案、檔案寫入 0 位元組、不產生 core dump。它也會嘗試使用空的網路命名空間，但僅是盡力而為（Docker 會拒絕，所以設計上絕不依賴它）。
- **安全解析。** XML 以 `defusedxml` 解析（沒有外部實體）。每個不是 `#fragment` 或 `data:` 的 `href` 都會在繪製前移除，並在白色背景上繪製；否則繪製器（resvg）可能會從任何本機路徑讀取 `<image>` 或 `<feImage>` 的來源。`script` 與 `foreignObject` 元素只被計數，不會被執行。
- **只有一個繪製名額。** 每個程序同一時間只執行一個子程序（有界 semaphore）。agent 的讀取最多等待該名額 15 秒，否則回報 `busy`。
- **大小上限。** 超過 2 MiB 的 SVG 改以文字快照繪製；子程序的輸出上限為 16 MiB。讀取時繪製的長邊最多 1,568 px。
- **失敗是資料，不是例外。** 子程序寫出一行 JSON 報告（被移除的參照、元素計數、繪製器版本，或拒絕原因）；父程序把任何失敗轉成狀態（`svg_timeout`、`svg_invalid`、`svg_render_failed`、`busy`、`blank`），並附上已遮蔽的訊息。縮圖失敗絕不讓匯入失敗，且最多重試 3 次。
- **容器是第二道牆。** `docker-compose.yml` 中的 worker 服務設有 `mem_limit: 2g`，所以即使是惡意的 PDF、Office 檔或 SVG，也無法耗盡整台主機的記憶體。

## 9. 供應商故障絕不讓匯入失敗

供應商（聊天、視覺、嵌入）是別人的伺服器，會以很無聊的方式出問題：額度用完、速率限制、當機、金鑰錯誤。設計原則是：**供應商的問題只會延遲聰明的部分，絕不會遺失檔案。**

- **嵌入。** 嵌入失敗會讓 chunk 保留文字，向量為 NULL；檔案是 `ready`，但其 chunk 要等嵌入補齊（4.6）補上向量後才能被搜尋。唯一會讓嚴格 worker 工作失敗的嵌入錯誤，是工作途中嵌入模型或維度被更換（`EmbeddingConfigurationChangedError`），因為那會讓 chunk 混在一起。
- **脈絡檢索。** 若沒有輔助模型、額度已用盡、供應商在有限次重試後仍持續失敗，或檔案的 chunk 數超過 `APSOR_CONTEXTUAL_RETRIEVAL_MAX_CHUNKS`（2,000），chunk 就在沒有脈絡的情況下建立索引。它絕不會讓工作失敗。
- **給維運者的通知。** 整條供應商鏈都失敗時，`ProviderErrorNoticeService`（`backend/app/module/knowledge/service/provider_error_notice_service.py`）會在自己的短系統連線內，把一列經過清理的資料寫入 `provider_error_notice`，所以呼叫端絕不佔用連線。通知在未解決且 15 分鐘內看到的情況下，以 `(capability, operation, error_code)` 去重；憑證與授權標頭會被遮蔽；這個資料表絕不儲存提示詞、文件或檔案庫內容。root 在系統通知面板看得到它們，並可從那裡重試嵌入補齊。
- **聊天端點**在逾時、傳輸錯誤、非 2xx 回應或格式錯誤的回應發生於任何串流輸出之前時，會切換到各自明確指定的備援端點（見 [architecture](./architecture.md)）。

## 10. 名詞表

- **工作（Job）**：`file_ingest_job` 中的一列持久資料，意思是「處理這個檔案」。
- **Worker**：領取並執行工作與內務迴圈的獨立程序。
- **帳本（Ledger）**：唯一可信的狀態紀錄；在這裡就是 PostgreSQL。
- **租約／心跳（Lease / heartbeat）**：被 worker 領取的工作會被「租用」一段時間；頻繁的進度寫入會續租，租約過期則讓別的 worker 接手。
- **`SKIP LOCKED`**：PostgreSQL 的選項，讓查詢略過被其他交易鎖住的列，所以 worker 不會爭搶同一個工作。
- **Advisory lock（諮詢鎖）**：具名、限於交易的鎖，守護的是一條規則（例如「正在排入工作時不得移動」），而不是某一列資料。
- **暫存列（Staged row）**：已寫入但標為非目前的列，在發布之前對所有讀取者都不可見。
- **RLS（列級安全）**：PostgreSQL 的逐列存取規則，這裡以擁有者帳號為依據。
- **SSE（Server-Sent Events）**：透過一般 HTTP 從伺服器單向串流到瀏覽器。
- **Pub/sub**：發布／訂閱訊息；訊息只送給當下正在聽的人，之後就消失。
- **斷路器（Circuit breaker）**：連續失敗後，以逐漸拉長的間隔暫停嘗試，而不是不斷衝撞一個壞掉的服務。
- **嵌入／chunk／BM25**：見 [features](./features.md) 與 [architecture](./architecture.md)。
- **KV cache**（語言模型的快取，與 Valkey 無關）：見 [architecture](./architecture.md)。
