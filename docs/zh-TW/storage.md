# 儲存：檔案、資料夾與位元組如何保存

[English](../storage.md) · **繁體中文** · [简体中文](../zh-CN/storage.md)

本文用白話說明：你在應用程式裡看到的檔案庫（資料夾、檔案、版本、紙簍）如何對應到 PostgreSQL 的資料列，以及儲存空間中的物件。這裡沒有任何祕密：這個對應刻意設計得很簡單，任何人都能自行檢查自己的資料放在哪裡。

相關文件：[系統架構](./architecture.md)、[安全性](./security.md)、[設定](./configuration.md)、[功能](./features.md)。

## 一分鐘看懂

檔案庫是「**目錄＋倉庫**」。

- **目錄**是 PostgreSQL。它記錄可見路徑（`/Trips/2024/kyoto.pdf`）、版本、大小、用於搜尋的 chunk，以及紙簍。移動或重新命名只會修改目錄。
- **倉庫**是物件儲存（本機磁碟上的資料夾、私有的 Cloudflare R2 儲存桶，或任何相容 S3 的儲存桶，例如內建的 RustFS）。它以**不透明的 key** 保存每個檔案的原始位元組，key 長得像 `users/42/files/ab/3f9c...e1.pdf`：包含帳號 id、隨機分片（`ab`）與隨機名稱，**絕不**包含可見路徑或檔名。

因為倉庫的 key 從不提及可見路徑，所以重新命名或移動檔案、甚至整個資料夾，都不會動到任何一個已儲存的位元組。

```text
 你看到的                  PostgreSQL（目錄）                       物件儲存（倉庫）
 ------------              ----------------------                 --------------------------
 /Trips/2024/kyoto.pdf --> file.raw_file_path = /Trips/2024/kyoto.pdf
                           file.storage_key   = users/42/files/ab/3f9c...e1.pdf  ---> users/42/files/ab/3f9c...e1.pdf
                           file.storage_backend = s3 | r2 | local                     （PDF 的原始位元組）
                           folder 資料列：/Trips（depth 1）、/Trips/2024（depth 2）
                           chunk 資料列、file_thumbnail 資料列、file_ingest_job 資料列
```

## 實例：一個檔案的一生

假設 42 號帳號把 `kyoto.pdf`（一份 12 頁的行程表）上傳到 `/Trips/2024/`。

### 1. 上傳

1. API 驗證並正規化路徑（見[安全](#安全)），並把位元組以**串流**方式直接寫入儲存空間的新 key，例如 `users/42/files/ab/3f9c...e1.pdf`，過程中同時計算大小與 SHA-256。超過上限（`ingest_config.max_upload_bytes`，預設 100 MiB，由 root 在設定中設定，並在上傳開始時讀取）的上傳會在超出的第一個位元組就被中止，並回應 `413`。
2. 它新增一筆 `file_ingest_job` 資料列（持久化佇列），記住路徑、儲存 key 與後端。請求回應 `202`；此時還不能被搜尋。
3. 專用 worker 接手工作，把物件複製成私有暫存檔交給剖析器，並抽取文字。
4. worker 接著以**暫存（staged，尚不可見）**的版本寫入：
   - 一筆 `file` 資料列：`raw_file_path = /Trips/2024/kyoto.pdf`、`file_name`、`extension`、`mime_type`、`size_bytes`、`content_hash`（位元組的 SHA-256）、`storage_key`、`storage_backend`、`version = 1`，發布前 `is_current = false`；
   - 缺少的 **folder 資料列**：`/Trips`（depth 1，無上層）與 `/Trips/2024`（depth 2，上層為 `/Trips`）；已存在的資料夾則不動；
   - 一組 **chunk** 資料列（文字的 256 字元視窗，每個與前一個重疊 32 字元，見[分塊與檢索](./chunks-and-retrieval.md)）及其嵌入向量；它們的 `source_kind` 是 `file`，`source_id` 是該 file 資料列的 id；
   - 一筆 `file_thumbnail` 資料列，保存第 1 頁的微型 WebP 縮圖（它存放在 PostgreSQL，不在物件儲存）。
5. 全部成功後，worker 才**發布**：該資料列變成 `is_current = true`，它的 chunk 也在同一步變成目前版本。在這之前當機，不會有任何東西變得可見。上傳的物件**就是**這個檔案的原件：沿用同一個 key，位元組不會被複製。

### 2. 編輯

重新上傳到同一路徑、在應用程式中編輯 Markdown／文字檔，或館員執行 `text_edit`，都會產生**新版本**：

- 以新的 key 寫入一個新物件（舊物件保留）；
- 新增一筆 `file` 資料列，`version = 2`，`supersedes_file_id` 指向舊資料列；
- 舊資料列 `is_current = false`，它的 chunk 不再是目前版本，所以搜尋只會看到新文字；
- 新資料列有自己的 chunk 與縮圖。

每個路徑只能有一筆目前版本（`user_id, raw_file_path` 上的部分唯一索引，條件為 `is_current AND deleted_at IS NULL`）。舊版本會作為歷史保留，直到有人清除它們（見[root 儲存清理](#root-儲存清理)）。

### 3. 移動或重新命名

把 `/Trips/2024/kyoto.pdf` 移到 `/Archive/kyoto-itinerary.pdf`（或重新命名整個資料夾），只是**目錄層級**的變更：

- 同一筆資料列的 `file.raw_file_path` 與 `file.file_name` 被更新；缺少的上層 folder 資料列會被建立；移動或重新命名資料夾時，會改寫 folder 資料列的 `path`、`depth`、`name`，以及其下目前檔案的路徑；
- 檔案 id、版本、chunk、嵌入向量、縮圖、`storage_key` 與 `storage_backend` 都不變；
- **儲存空間中沒有任何物件被讀取、寫入或改名。**

被移動的檔案必須保留副檔名，且目標必須是空的（該處已有目前檔案或資料夾時回應 `409 tree_path_conflict`）。若有匯入工作正在舊路徑或新路徑寫入，移動會被拒絕。

### 4. 複製

複製是唯一會建立**新物件**的操作：原件以物件對物件的方式串流（每次一個 1 MiB 的區塊）到新的 key，過程中同時對位元組計算雜湊，並新增一筆有自己 `storage_key` 的 `file` 資料列（`version = 1`）。單一檔案的複製會重新切 chunk 並重新嵌入文字；資料夾複製則直接複製 chunk 資料列（含其嵌入向量），不重新嵌入。位元組完全相同的內容會重用縮圖，而不是重新繪製。

### 5. 刪除（移到紙簍）

刪除是**軟刪除**，不會動到任何位元組：

- 檔案資料列被設定 `deleted_at`、`is_current = false` 與 `trash_entry_id`；它的 chunk 不再是目前版本，因此從搜尋中消失；
- 一筆 `trash_entry` 資料列把這次刪除的內容歸成一組（`kind` 為 `file` 或 `folder`、`original_path`、數量、`size_bytes`，以及 `deleted_by` 是本人還是館員）。刪除資料夾是一個項目：folder 資料列被移除，項目在 `folder_paths` 中記住每個相對的子資料夾路徑，所以空資料夾也能重建；
- 物件仍留在儲存空間，並且仍計入已用空間。

### 6. 還原

還原是把同一筆資料列翻回來：清除 `deleted_at` 與 `trash_entry_id`、`is_current = true`、chunk 重新成為目前版本、重建缺少的上層資料夾。檔案保留原本的 id。若原路徑在這段期間被目前的檔案或資料夾佔用，檔案會以 `name (restored).pdf` 還原，之後是 `(restored 2)`，依此類推，位於同一資料夾（並縮短以符合路徑長度上限）。還原的資料夾會合併到該路徑上已存在的資料夾。同樣地，儲存空間沒有任何變化。

### 7. 永久刪除

只有本人能這麼做（館員沒有這個工具）：在紙簍中對單一項目選「永久刪除」，或選「清空」。在同一個資料庫交易中，服務會移除檔案的每個版本（整條 `supersedes_file_id` 鏈）、它們的 chunk、縮圖、分享、已結束的工作，以及 `trash_entry`。它會收集不再被任何剩餘資料列引用的儲存 key。**唯有在交易提交之後**，這些物件才會逐一從儲存空間刪除。若刪除某個物件失敗，只會記錄並略過：資料列已經不存在，遺留的物件無害（也沒有任何資料列能觸及它）。

## 對應關係詳解

### `file` 資料表：每個版本一筆資料列

| 欄位 | 意義 |
| --- | --- |
| `id` | 永不重複使用。代理工具與連結以此 id 指向檔案。 |
| `user_id` | 擁有者；每筆私有資料列都帶有它（列級安全 RLS 依它過濾）。 |
| `raw_file_path` | 可見路徑，例如 `/Trips/2024/kyoto.pdf`。已正規化（見下），最多 1,024 個字元。 |
| `file_name`、`extension`、`mime_type` | 由路徑與內容推導。 |
| `size_bytes`、`content_hash` | 已儲存原件的大小與 SHA-256。雜湊用於 ETag、縮圖重用與複製驗證，**不**用於去重：同樣的位元組上傳兩次會存成兩個物件。 |
| `storage_key` | 不透明的物件 key：`users/{user_id}/files/{2 hex}/{32 hex}{ext}`（`FileService.new_storage_key`）。絕不包含路徑。 |
| `storage_backend` | `local`、`r2` 或 `s3`。僅在 `storage_key` 為空時才為空（檢查約束 `storage_backend_key_pair`）；舊的純文字資料列可能沒有已儲存的原件。 |
| `version`、`supersedes_file_id`、`is_current` | 版本號（從 1 開始）、前一版本的 id，以及此資料列是否為現行版本。 |
| `deleted_at`、`trash_entry_id` | 紙簍狀態（`trash_entry_id` 需要 `deleted_at`）。 |
| `staging_token` | 僅在 worker 的版本處於暫存、尚未發布時才有值。 |
| `total_chunks`、`chunk_profile`、`page_index_version` | 此版本如何被切 chunk。 |

兩個值得知道的結果：

- 多筆 `file` 資料列可以合法地共用同一個 `storage_key`。**重新匯入**（擁有者要求的視覺重新匯入，或重建頁碼索引）會建立新的版本資料列並指向同一個已儲存的原件，而不是複製它。這就是為什麼永久刪除只會移除**沒有任何剩餘資料列引用**的物件。
- 路徑與 key 互相獨立。同一個物件明天可以顯示在不同的路徑下。

### `folder` 資料表：資料夾是真實的資料列

檔案是由 `raw_file_path` 識別的葉節點；資料夾則是明確的資料列（`folder`：`id`、`user_id`、`parent_id`、`path`、`name`、`depth`），每個帳號內以 `(user_id, path)` 唯一。這讓**空資料夾**得以存在，並讓資料夾的身分獨立於檔案。

- 建立是**冪等且遞迴**的。`ensure_folder_chain`（`backend/app/module/knowledge/service/folder_chain.py`）依序走過 `/Trips`、`/Trips/2024`，並補上每個缺少的層級（`add_if_absent`），所以建立已存在的資料夾會成功，建立很深的路徑會建立所有缺少的上層。館員把檔案寫進尚不存在的資料夾時，就是靠這個機制。
- 一個路徑不能同時是兩者：若某個資料夾路徑上已有目前檔案（或某個檔案路徑上已有資料夾），會回應 `409 tree_path_conflict`。
- 根目錄 `/` 沒有資料列；頂層資料夾的 `depth = 1` 且沒有上層。

### 路徑與 id

人用路徑思考；系統以 id 為鍵。路徑會變（移動、重新命名、加上「(restored)」的還原），id 不會。因此館員的工具以 **`file_id`** 指向單一檔案：列表會印出 `file:<id> <path>` 與 `folder:<id> <path>`，只有在要建立新東西時才用路徑。版本 id 永遠指向它自己的版本，所以讀取 `file:7` 一定得到該版本的文字。

### 正規化

每個路徑在使用前都會被正規化：Unicode NFC、必須以 `/` 開頭、最多 1,024 個字元、不得有反斜線、控制字元、空區段（`//`），也不得有 `.` 或 `..` 區段。檔案路徑不得以 `/` 結尾。這些規則（`backend/app/module/knowledge/domain/path_domain.py`）確保路徑不可能跳出檔案庫，而儲存 key（由系統產生，並非由輸入推導）則完全不受其影響。

## 儲存後端

轉接器位於 `backend/app/infrastructure/files/`，全都實作同一個小型協定：`save_stream`、`open_stream`、`size` 與 `delete`（另有整塊緩衝區的 `save` 與 `read`，僅供下列少數呼叫者使用）。

| 後端 | 位元組存放處 | 備註 |
| --- | --- | --- |
| `local` | 資料目錄（`APSOR_DATA_DIR`）下的檔案，以 key 作為相對路徑，例如 `<data dir>/users/42/files/ab/3f9c...e1.pdf`。 | 會跳出資料目錄的 key 會被拒絕。 |
| `r2` | 私有的 Cloudflare R2 儲存桶。 | 使用 S3 API 與 R2 預設值（`auto` 區域、path-style 定址、不建立儲存桶）。 |
| `s3` | 任何私有的相容 S3 儲存桶：內建的 RustFS 服務（Compose profile `rustfs`）、MinIO、AWS S3。設定中接受 `rustfs` 作為別名；資料列一律存 `s3`。 | 可在每個 key 前加上選用前綴（`APSOR_R2_PREFIX`／`APSOR_S3_PREFIX`）。 |

應用程式從不產生預先簽署或公開的 URL：每個位元組都在權限檢查之後經由 API 傳送。R2 的憑證是機密檔案，而非環境變數（[設定](./configuration.md)）。

### 選擇與混用後端

`APSOR_STORAGE_BACKEND`（`local`、`r2`、`s3` 或 `auto`）決定**新**寫入的去向。`auto` 在 R2 完整設定時選 R2，否則在 S3 完整設定時選 S3，否則選本機。讀取則跟著**資料列**：儲存路由器（`storage_router.py`）用 `file.storage_backend` 找到物件，只有空值才會退回設定的預設值。因此遷移期間封存庫可以混用，且每個設定完整的轉接器都會被建立，讓舊資料列仍可讀取。

### 寫入：串流、原子性、可中止

- **本機磁碟**：每次寫入先寫到目的資料夾中的暫存檔（`.<name>.<random>.part`），最後一個區塊寫完後 flush 並 `fsync`，再以重新命名（`os.replace`）放到定位。讀取者永遠看不到不完整的原件，失敗或被取消的上傳不會留下任何東西。
- **R2／S3**：轉接器緩衝一個分段。短於一個 8 MiB 分段的串流變成單一 `PUT`；較長的則變成使用 8 MiB 分段的 S3 **分段上傳（multipart upload）**。任何錯誤、超過大小上限而被拒，或請求被取消，都會**中止**該分段上傳，不留下孤立的分段。
- 上傳（`POST /files/async`、聊天上傳、夥伴影格）逐區塊讀取，並在串流過程中強制執行上限。
- 每次傳輸的尖峰記憶體：本機磁碟約一個區塊；物件儲存約一個分段加一個區塊，與檔案大小無關。

### 讀取：1 MiB 區塊與 Range 請求

下載、內嵌檢視、被分享檔案的下載與資料夾 ZIP，都以 1 MiB 區塊從儲存空間串流。物件在回應開始前就先開啟，所以缺少物件會乾淨地失敗，而不是傳到一半才出錯。HTTP `Range` 請求由後端自己的範圍讀取處理（磁碟上是 seek，物件儲存上是範圍 `GET`）；PDF 檢視器與媒體播放器就是靠這個跳著讀。儲存空間拒絕的範圍會回應 `416` 與 `Content-Range: bytes */size`，絕不會當成儲存服務故障。

### 哪些會整個讀入，以及原因

串流是原則。以下是例外，每一個都有上限：

- **需要隨機存取的剖析器**（PDF、DOCX、PPTX、試算表、縮圖、圖片解碼）絕不會拿到記憶體中的整個檔案。原件被串流到私有暫存檔，再把其路徑交給剖析器；用完即刪，失敗時也一樣。
- **純文字原件**會被解碼成單一字串（受上傳上限限制）；逐字的 chunk 讀取與 chunk 範圍回填，只有在已儲存物件不大於上傳上限時才會整個讀入。
- 傳給視覺供應商的**內嵌圖片**，以及**隨聊天訊息送出的圖片**的縮放版本，各需要一個完整緩衝區。

### 錯誤

儲存失敗會被轉成安全的錯誤（`StorageObjectMissingError`、`StorageRangeNotSatisfiableError`、`StorageUnavailableError`、`StorageConfigurationError`）；供應商的訊息會被丟棄，因此 API 回應不會包含端點細節或憑證。

### 在後端之間遷移

因為資料列記錄了自己的後端，遷移就是「複製、驗證、更新」的工作，須在停止 API 與 worker 後執行（`backend/script/`）：

- `migrate_storage_to_r2.py`：本機磁碟遷移到 R2（`--dry-run`、`--copy`、`--verify`，最後 `--delete-local`）。只有在遠端位元組與內容雜湊相符後才更新資料列，且除非明確要求，絕不刪除本機資料。
- `migrate_storage_user_prefix.py`：把早於 `users/{user_id}/` 前綴的舊 key 移到該前綴之下（讀取、寫入、驗證、更新每一筆共用該 key 的 `file` 與 `file_ingest_job` 資料列，再刪除舊物件）。

務必先備份並驗證 PostgreSQL 與儲存空間。儲存桶不得設定會刪除已儲存物件的生命週期到期規則。

## 其他被儲存的東西

| 東西 | 存放處 | 備註 |
| --- | --- | --- |
| 檔案庫原件 | 物件儲存，`users/{user_id}/files/{2 hex}/{32 hex}{ext}` | 如上所述。 |
| 縮圖 | PostgreSQL 資料表 `file_thumbnail`（微型 WebP，長邊 320 px，通常小於 12 KiB，存於 `bytea` 欄位） | 每個檔案版本一張，與檔案資料列在同一交易中寫入，並隨之連動刪除。`status` 為 `ready`、`none`（沒有可畫的內容）或 `failed`。SVG 在受嚴格限制的子行程中點陣化。**不在物件儲存中。** |
| 夥伴影格 | 物件儲存，`users/{user_id}/companions/{companion_id}/{token}.avif` 或 `.webp` | 僅限帳號自己的自訂夥伴；`companion_frame` 保存 `storage_key`、`storage_backend`、大小與 SHA-256。內建夥伴的圖片隨前端一起發行，不會依帳號儲存。 |

### 聊天上傳

隨聊天訊息送出的檔案是一般的檔案庫檔案。它透過一般路徑上傳（串流、暫存，然後是可持久化的匯入工作；相同的大小上限與接受的類型）到帳號的**聊天上傳資料夾**，因此它的原件和其他檔案一樣位於 `users/{user_id}/files/...` 之下。

- 這個資料夾是帶有 `system_role = 'chat_upload'` 的 `folder` 資料列（每個帳號一個，由部分唯一索引強制），固定位於根目錄路徑 `/Chat uploads`；介面會依讀者的語言顯示名稱。它是系統資料夾：無法重新命名、移動或刪除（`409 system_folder_locked`），但其中的內容可照常管理。它依角色按需建立；若該路徑已有一般資料夾，該資料夾會成為系統資料夾。`downloads` 角色標記 `download_url` 預設存入的 `/Downloads` 資料夾，規則相同。
- 每次上傳都是一個新檔案；已被使用的名稱會加上「 (2)」、「 (3)」等等。不會去重複，也不會就地建立版本。
- 匯入工作在排入佇列時就預留檔案 id，所以訊息可以在索引完成前指名該檔案。在輸入區移除一個檔案標籤或離開對話，會中止進行中的上傳，但絕不會刪除已儲存的檔案。
- 較早版本的暫存聊天圖片（`chat-temp/`、`chat-images/`）已由一次性的 worker 回填移入各擁有者的聊天上傳資料夾；見[背景工作](./background-work.md)。

### 哪些「不」在物件儲存中

chunk、嵌入向量、記憶、摘要、對話、縮圖、設定與匯入佇列都是 PostgreSQL 資料列。Valkey 只保存可丟棄的快取與進度資料。RabbitMQ 只保存喚醒提示。供應商 API 金鑰在 PostgreSQL 中加密保存。紙簍沒有獨立的儲存：紙簍中的檔案維持在原處。

## 生命週期與安全

### 紙簍規則

- 刪除一律先移到紙簍。館員的 `trash` 工具是同樣的軟刪除，可以還原；只有本人能永久刪除。
- 同一路徑刪除兩次會產生兩個項目。
- 還原規則見[還原](#6-還原)。從資料夾項目中只還原單一檔案，會降低該項目的數量，並在變空時移除該項目。
- 紙簍中的項目仍計入儲存用量。「清空」只會移除確認視窗開啟時就存在的項目；若之後又新增了，則什麼都不刪除，由本人重新檢視。
- 若項目中的檔案仍有進行中的匯入工作，永久刪除會被拒絕。

### root 儲存清理

root 可以釋放空間，卻無法窺看帳號內部。在 `/api/v1/admin/storage-cleanup` 之下：

- root 只看得到**每個帳號的彙總**：紙簍項目、檔案與位元組數，以及舊的非現行版本的數量與位元組。絕不包含名稱、路徑或內容。
- 兩種動作：`empty_basket`（早於截止時間的紙簍項目）與 `prune_versions`（超過最新 `keep_versions` 個之外、且在截止時間前被取代的歷史版本）。現行版本、紙簍項目與故事記憶絕不會被動到。
- 計數與刪除都在**每位擁有者自己的工作階段**（其 `user_id`）中執行，使用與本人「永久刪除」相同的清除程式碼。沒有放寬任何 RLS 政策。
- 一次執行需要新鮮的**預覽**（不超過 24 小時），重複該預覽的選項，只移除開始時所計數的 id，且需要再次輸入 root **密碼**。執行是一筆持久的 `storage_cleanup_run` 資料列（稽核紀錄），由 worker 認領；租約三度遺失的執行會被標為失敗。
- 每個受影響的帳號，每次執行會收到一則僅限擁有者的 `storage_cleanup_notice`（項目、檔案、位元組），可自行關閉；每個被清除的版本還會有一筆 `storage_cleanup_tombstone`，讓舊連結回應 `404 file_version_cleaned_up`，而不是單純的「找不到」。
- 與任何清除相同，位元組在資料庫提交之後才刪除，且僅當沒有任何剩餘資料列引用該 key。

### 唯讀分享

擁有者可以把**單一檔案或單一資料夾子樹**分享給指名的帳號（`file_share`：`item_kind` 為 file 或 folder、`file_id` 或 `folder_id` 加 `folder_path`、`recipient_user_id`、`permission = 'read'`；每個項目最多 100 筆分享，不能分享給自己）。沒有任何東西被複製：收件者的「與我共享」服務透過範圍很窄、僅能 SELECT 的政策讀取擁有者的資料列，並串流擁有者的物件。收件者可以搜尋被分享的檔案：在同一個收件者範圍下，另一條僅能 SELECT 的政策只公開分享所涵蓋檔案的目前檔案 chunk（以及它們的嵌入向量），搜尋會把這些結果標示為分享。記憶、摘要、對話歷史與對話沒有分享政策，所以擁有者的其他內容永遠看不到。

收件者可以把被分享的項目**複製**到自己的檔案庫。這會把位元組串流成**收件者自己前綴下的新物件**，並排入一般的匯入工作（每次複製最多 200 個檔案與 256 MiB），所以副本完全獨立。永久刪除檔案會一併移除指向它的分享。

### 安全

- **路徑正規化**讓每個路徑都留在檔案庫內（見[正規化](#正規化)）。儲存 key 由伺服器以帳號 id 與隨機值產生，本機轉接器也會拒絕任何解析後跳出資料目錄的 key。
- **帳號前綴**：每個 key 都以 `users/{user_id}/` 開頭，所以不同帳號的物件不會共用目錄，而且在開啟任何 key 之前，存取一律先由 PostgreSQL（RLS）決定。
- **應用程式來源（origin）上不執行任何東西。** 原件一律帶 `X-Content-Type-Options: nosniff`、`Content-Disposition` 標頭與嚴格的 Content-Security-Policy：除 PDF 外一律為 `default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox`，因此上傳的 HTML 或 SVG 檔案無法執行腳本，也碰不到應用程式的 cookie。PDF 使用 `default-src 'none'; frame-ancestors 'self'`，讓瀏覽器的 PDF 檢視器能開啟它們。縮圖以 `default-src 'none'; sandbox` 提供。SVG 檔案只在獨立、受沙箱限制的子行程中點陣化。
- **位元組路徑上沒有憑證**：R2 憑證以唯讀檔案掛載，儲存錯誤也從不帶有供應商訊息。

## 詞彙表

- **物件儲存（object storage）**：以 key 定址、名為物件（blob）的扁平儲存；沒有真正的資料夾。R2 與 S3 都是物件儲存。
- **Key**：物件的名稱，這裡是 `users/{user_id}/files/{2 hex}/{32 hex}{ext}`。
- **不透明（opaque）**：不含可被讀回的意義（key 完全不透露檔案的路徑或名稱）。
- **分段上傳（multipart upload）**：S3 把大物件分段上傳、最後組合的方式；可以中止。
- **Range 請求**：只請求檔案部分位元組的 HTTP 請求。
- **Chunk**：檔案文字中短而重疊的視窗，是搜尋的單位。
- **RLS**：PostgreSQL 的列級安全，把每個查詢限制在目前帳號的資料列。
- **軟刪除（soft delete）**：把資料列標記為已刪除，但不真正移除。
- **墓碑（tombstone）**：一筆小紀錄，表示某物被刻意移除。
