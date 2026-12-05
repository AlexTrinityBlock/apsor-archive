# 系統架構

[English](../architecture.md) · **繁體中文** · [简体中文](../zh-CN/architecture.md)

## 技術堆疊

| 層次 | 選擇 |
|---|---|
| API | Python 3.13、FastAPI、SQLAlchemy 2 async、Alembic、psycopg 3 |
| 儲存 | PostgreSQL 17 搭配 pgvector（`vector`/`halfvec` 嵌入，不使用近似索引），並以 `pg_trgm` 進行路徑模糊搜尋；原始位元組位於 RustFS（預設）、Cloudflare R2、任何 S3 相容儲存桶或本機磁碟 |
| 快取 | Valkey／相容於 Redis，附記憶體內備援 |
| 檢索 | CJK 雙字組 + 拉丁詞元 n-gram、BM25、精確的 pgvector 餘弦召回（帶符號雜湊或託管的嵌入模型）、RRF |
| AI | DeepSeek `deepseek-flash`、Anthropic Claude，或任何 OpenAI 相容的對話端點 |
| 前端 | React 19、TypeScript、Vite、React Router、React Query、Orval |
| 部署 | Docker Compose（Caddy + Cloudflare Tunnel），或使用 `uv` 的裸機部署 |

## 檢索如何運作

1. **正規化** 使用 NFKC 與小寫。標點會變成空白。
2. **建立索引** 重疊的 CJK 雙字組、拉丁詞彙與拉丁三字元序列。每個分塊會
   儲存一份唯一的 n-gram 清單與詞頻。
3. **BM25** 為候選項目評分（`k1=1.2`、`b=0.75`）。像 `automobile ford`
   這樣的聯集查詢會自然偏好同時包含兩個詞的分塊。
4. **向量召回** 會把查詢向量與已儲存的分塊向量比對；這些向量以 pgvector 存放在
   PostgreSQL 中，召回是在資料庫內的精確掃描，不使用近似索引。預設的嵌入器是
   離線、384 維的帶符號特徵雜湊模型，不需要金鑰。託管的 OpenAI 相容模型，例如
   `text-embedding-3-small`（1536 維），能提供語意召回，因此搜尋 `car` 也會找到
   `automobile`。如果你有 API 金鑰，在家使用時建議選擇託管模型；雜湊則是不需要
   金鑰的選項。請見[我需要嵌入模型的金鑰嗎](#我需要嵌入模型的金鑰嗎)。
5. **融合** 使用倒數排名融合。每種典藏來源種類會保留自己的前
   `result_number` 名，因此摘要不會被檔案分塊擠掉。
6. **去重** 依分塊 ID，然後補齊檔案、記憶或摘要資料列。
7. **對話歷史** 走另一條扁平索引通道。每則超過 256 字元的使用者或助理訊息
   會切成 256 字元、32 字元重疊（步幅 224）的視窗。查詢嵌入會依餘弦相似度
   取前 128 個視窗；BM25 為每個召回的視窗評分；倒數排名融合會重新排序聯集，
   並保留前 15 名。無論典藏歷史開關為何，歷史視窗一律納入。每個命中結果都
   帶有穩定的 `agent_entry` ID，代理會以 `history_message` 展開它。
   `pi.compaction` 項目中由模型撰寫的 `<summary>`（助理自己的交接筆記） 也會切成視窗放進同一條通道，
   並標示為壓縮摘要及其涵蓋的項目範圍。若該顯示摘要被縮短，完整摘要會以
   `pi.full-summary` 分段保存在同一個對話中，每一段以自己的 ID 切成視窗放進
   這條通道，並標示其位置與前後分段的 ID。已刪除的對話會被標記為非目前，並從
   這條通道消失。

若向量召回無法使用，搜尋仍會傳回 BM25 結果。嵌入失敗絕不會遺失段落：
當供應商額度用完（例如 OpenAI 的 `insufficient_quota`）、拒絕金鑰、無法連線，
或帳號的嵌入用量額度已用完時，每一條匯入路徑（可持久化的 worker 工作、同步
文字、Markdown 編輯、記憶、摘要與對話歷史）仍會儲存分塊的文字與 n-gram，
讓關鍵字搜尋立刻找得到，並把向量標為*待補*（`embedding IS NULL`）。專屬
worker 的 `EmbeddingBackfill` 迴圈（`APSOR_EMBEDDING_BACKFILL_ENABLED`，預設
開啟）會自動補上待補的向量：

- 供應商錯誤（帳務、額度、驗證、速率限制、服務中斷）會讓迴圈以指數退避暫停，
  最長 30 分鐘，而且不會算到段落頭上。退避結束後會自動恢復；嵌入供應商設定
  變更時，或 root 在儲值後於系統通知按下**立即重試**時，會立刻恢復。
- 嵌入用量額度已用完的帳號會先略過，直到 root 提高額度或週期重置；補嵌入
  和其他嵌入一樣會記錄用量。
- 被供應商以輸入錯誤拒絕的段落（HTTP 400/413/422）會單獨重試，最多五次，
  之後只保留關鍵字搜尋。

root 可以在系統通知看到待補數量、worker 狀態與下次重試時間
（`GET /api/v1/system/embedding-backfill`；`POST
/api/v1/system/embedding-backfill/retry`）。只有在可持久化工作進行中，供應商
重新載入後會改變模型或維度時，該工作才會失敗，避免同一個檔案混用兩種向量空間。

### 檔案片段的情境式檢索

從文件中段切出的片段，常常缺少說明它在講什麼的字詞。情境式檢索（contextual
retrieval）**只針對檔案片段**解決這個問題：

1. 切分片段後，可持久化 worker 會請帳號的**輔助**聊天模型（與撰寫標題、摘要
   相同的指派；沒有全域或環境變數的備援）為每個片段產生一段簡短情境。提示詞
   包含檔案路徑、最多前兩個片段、片段本身，以及最多後兩個片段。只有一個片段
   的檔案則改為整份文件的簡短摘要。情境用來定位片段（哪份文件、哪個段落、
   「它」指的是誰或什麼、日期），而不是重述片段內容，並以文件本身的語言撰寫。
2. 每次請求的輸出上限為 **100 個 token**，並要求一到三句話。OpenAI 相容端點
   會以關閉推理的方式呼叫；Anthropic 端點使用最低的推理強度（`low`）。被上限
   截斷的回覆會修剪到最後一個完整句子。提示詞把固定指示與文件路徑放在最前面，
   讓支援前綴快取的供應商能在同一檔案的多個片段之間重複使用。
3. 情境存放在 `chunk.context`；`chunk.content` 永遠不會改變，因此顯示、引用、
   `read_file` 與 grep 看到的都是原始文字。嵌入、BM25 n-gram 與 BM25 文件長度
   都以 `context + "\n\n" + content` 建立，所以向量與關鍵字搜尋都能比對到只出現
   在情境中的字詞。嵌入補齊與嵌入重建索引也使用同樣的組合文字。
4. 呼叫以 worker 內所有工作共用的有限並行數執行，並以指數退避重試。若帳號沒有
   指派輔助模型、聊天額度已用盡、檔案片段數超過上限，或呼叫仍然失敗，該片段會
   保持 `context IS NULL`，並和以前完全一樣以純文字嵌入。產生情境永遠不會讓匯入
   失敗。用量會計入帳號的聊天 token 額度。
5. 進度會在嵌入之前以 `chunking` 狀態顯示為「Contextualizing chunks n/total」
   （60–80 %）。

請求路徑的寫入（貼上的文字、Markdown 編輯、複製）不會呼叫模型，因此不含情境。
既有片段不會在讀取或部署時被改寫。若要補上缺少的情境，請執行
[設定](./configuration.md#情境式檢索) 中說明的明確指令。

**成本。** 每個片段是一次請求，輸入大約是片段本身加上最多四個相鄰片段（約為
片段大小的五倍，再加上約 250 個 token 的指示），輸出最多 100 個 token。以預設
256 個詞元的段落來說，每個片段約 1,500 個輸入 token；由於段落小、呼叫次數
多很多，一個檔案的輸入 token 仍大約是其長度的五倍。worker 也會相應變慢；這是
刻意的取捨。

### 檔案片段的頁碼

每個檔案片段都可以記錄其文字來自原始文件的哪些頁，存放在
`chunk.page_start` / `chunk.page_end`（從 1 起算，含頭尾）：

| 格式 | 「頁」指的是 |
|---|---|
| PDF（文字層） | PDF 頁面；沒有文字的頁面仍保留其頁碼 |
| 掃描 PDF（視覺） | 產生該段視覺文字、表格或版面說明的那一個渲染頁面 |
| PPTX | 投影片編號 |
| DOCX | Word 上一次排版時的頁面（`w:lastRenderedPageBreak`）；檔案沒有排版分頁標記時，改用作者明確插入的分頁符號。這是近似值，因為其他渲染器的分頁可能不同 |
| 其他格式 | 沒有頁碼（`NULL`） |

擷取會傳回文字以及每一頁的字元範圍；擷取出的文字完全不變，因此片段邊界與嵌入
都和以前一樣。切片之後，系統會依序在該文字中定位每個片段（忽略空白，因為切片器
會重新接合句子），並記錄片段字元所涵蓋的頁面；跨越分頁的片段會記錄範圍。無法
定位的片段保持 `NULL`。兩種分頁標記都沒有的 DOCX 檔案也保持 `NULL`。檔案索引重建
與檔案複製會從已儲存的片段重新切片，因此會把舊片段的頁碼帶到新片段。

代理的結果會顯示頁碼：從 `archive-tools-v30` 起，`search_knowledge` 的檔案
`<source>`、`read_file` 的 `<chunk>`，以及 `read_file` grep 的 `<match>` 會帶有
`page="12"` 或 `pages="3-4"`（較早凍結的對話保持原本的結果格式）。引用標籤仍是
`[file:id#chunk]`；代理可以在標籤旁提及頁碼。在聊天中，檔案引用標籤與「引用」分頁
會顯示「第 12 頁」／「第 3–4 頁」，開啟被引用的 PDF、PPTX 或 DOCX 時，檢視器會從
該頁開始（DOCX 會捲動到檢視器排版出的對應頁面，盡力而為）。沒有頁碼時，檢視器
照舊開啟。

`file.page_index_version` 會標記每個以頁碼感知方式匯入的檔案版本。較早匯入的
檔案在重新匯入前沒有頁碼；明確的 `apsor-archive reindex-pages` 指令會排入這些
重新匯入（請見 [設定](./configuration.md#頁碼重新索引)）。

### 我需要嵌入模型的金鑰嗎

不需要。預設的帶符號特徵雜湊嵌入器可離線執行，並提供真正的詞彙向量
召回。CJK 雙字組上的 BM25 可處理精確詞彙與人名。若你想要語意或跨語言
召回，請將服務指向 OpenAI 相容的嵌入端點：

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

設定頁也可以將此設定存放在資料庫中。變更嵌入模型之後，請開啟設定並執行
**重新嵌入檔案庫**（或呼叫
`POST /api/v1/settings/providers/embedding/reindex`），讓現有分塊取得新
維度的向量。在那之前，文字搜尋仍可運作，而向量搜尋會略過不相容的分塊。

### 什麼是帶符號雜湊嵌入器

它是一個確定性的特徵雜湊向量化器，不是訓練過的神經網路模型。每個詞元
（CJK 雙字組、拉丁詞彙或拉丁三字元序列）都會以 BLAKE2b 雜湊到 384 個桶
之一。雜湊摘要的一個位元會成為正負號，因此碰撞會部分抵消，而不是總是在
一起累加。桶值會累積，向量則會進行 L2 正規化。

```text
token -> BLAKE2b -> bucket 0..383 + sign(+1/-1) -> accumulate -> normalize
```

結果：

- **沒有模型下載、沒有 GPU、沒有金鑰。** 它在 CPU 上執行，每個分塊只需
  數微秒，且每個向量只需數 KB 的 RAM。
- **詞彙層面，而非語意。** `car` 與 `automobile` 是不同的詞元。BM25 能
  處理精確詞彙，但查詢措辭會有影響。
- **確定性。** 相同的文字永遠產生相同的向量，這讓匯入與測試可重現。

### 向量搜尋如何儲存與掃描

以下適用於所有嵌入器，不論是雜湊或託管模型。

- **儲存在 pgvector。** 每個分塊的嵌入是 `chunk.embedding` 中的 pgvector
  `vector`（float32）。維度跟隨設定的模型：雜湊嵌入器為 384，
  `text-embedding-3-small` 為 1536。更換模型後，舊維度的資料列會被向量搜尋略過
  （文字搜尋仍找得到），直到 **重新嵌入檔案庫** 更新它們為止。
- **個人規模的精確掃描。** 召回會依 `id` 順序掃描擁有者最多 20,000 個向量
  （`APSOR_SEARCH_VECTOR_SCAN_LIMIT`），全程在單一 SQL 陳述式中完成，且不使用
  近似索引（HNSW 或 IVFFlat）。掃描先為觸發器維護的 fp16 副本
  （`chunk.embedding_half`，以 2 的冪次縮放）評分，並保留一份可證明涵蓋精確
  前幾名所有資料列的候選清單；只有這些資料列會以精確的 float32 餘弦（`<=>`）
  重新評分並排序，因此結果與精確的完整掃描相同。邊界的證明位於
  `backend/app/module/knowledge/domain/vector_recall_domain.py`。檔案庫與對話
  歷史的向量掃描會與 BM25 並行，各自使用帶有同一擁有者 RLS 情境的短期工作
  階段。在大得多的語料規模下，近似索引或託管的向量儲存會以精確度換取速度；
  `EmbedderProtocol` 邊界維持不變。


## 資料模型

結構描述遵循三項規則：來源中介資料留在其擁有的資料表中，統一的分塊資料表
只儲存來源鍵，且每個私人資料列恰好帶著一個擁有者。

```text
file ─────────────┐
folder ───────────┤
memory ───────────┼──> chunk ──> chunk_ngram
memory_summary ───┤
agent_entry ──────┘  (source_kind = history)
```

下列私人典藏資料表帶有 `user_id bigint NOT NULL`。例外是全域設定資料表
（`agent_config`、`ingest_config`、`system_prompt_section`、`mcp_lan_host` 與四張供應商
資料表），它們是共用的部署設定，以及驗證資料表（`app_user`、
`user_session`），它們保存的是身分而非典藏內容。私人資料表中的父／子
連結使用複合 `(id, user_id)` 外鍵，因此資料列無法指向另一個帳號的系譜。
`apsor_app` 角色上的強制 PostgreSQL 資料列級安全性是資料庫層的後盾；
請求交易會在一次交易期間設定 `app.user_id`。驗證資料表刻意留在 RLS
之外，因為登入與工作階段查詢發生在使用者脈絡存在之前；全域設定資料表
則是全體可讀／root 可寫。
`storage_cleanup_run` 是唯一僅限 root 的資料表（儲存清理的稽核紀錄，只有 root
交易能讀寫）；其各帳號計數與刪除都在各擁有者自己的 RLS 工作階段中執行，永遠
不透過放寬的政策，並留下僅擁有者可見的 `storage_cleanup_notice`（以及每個
被清除版本的 `storage_cleanup_tombstone`）。

- `file`：每個版本一列。`is_current` 與 `deleted_at` 是軟狀態；ID 永遠
  不會重複使用。檔案葉不會在資料夾資料表中重複：它們的位置是
  `raw_file_path`。`storage_backend` 會為原始位元組記錄 `local`、`r2` 或 `s3`，
  且只有在 `storage_key` 為 null 時才為 null。
- `folder`：明確的資料夾紀錄（`parent_id`、`path`、`name`、`depth`）。
  空資料夾與資料夾身分會獨立於檔案存活。唯一性是依帳號區分：
  `(user_id, path)`。
- `chunk`：`(source_kind, source_id, chunk_index)`，附帶可選的 pgvector
  `vector` 嵌入，以及由觸發器維護的 `halfvec` 副本。`source_kind` 是 `file`、`memory`、`summary` 或 `history`；歷史分塊的
  `source_id` 是不可變的 `agent_entry` ID，內容是一個原始的 256 字元視窗。
- `chunk_ngram`：BM25 使用的倒排索引。
- `memory`：線性時間軸，附自動產生的 `title`、`supersedes_ids`、
  `superseded_by_id`、`status=active|deprecated`，以及直接汰除的來源資訊
  `deprecated_at` / `deprecated_reason`。已汰除的資料列必須有後繼者或
  `deprecated_at` 時間戳記。
- `memory_summary`：期間、來源記憶 ID、主題、產生器與模型。
- `chat_provider_config` / `embedding_provider_config` /
  `web_search_provider_config` / `web_fetch_provider_config`：每個儲存的
  供應商一列，附加密的 API 金鑰、安全提示，以及模型／基礎 URL／維度。
  `chat_provider_config` 另外儲存選用的 `max_output_tokens`，並接受
  `anthropic`、`deepseek`、`openai-compatible` 與 `none`；對話資料列是
  帳號所指派的端點。`is_active` 上的部分唯一索引會強制每種能力只有一個
  使用中的資料列。`web_search` 與 `web_fetch` 是獨立的憑證。
- `app_user`：每個帳號一列。`role` 為 `root` 或 `user`；`is_active`、
  `must_change_password`、`disabled_at`、`created_by_user_id` 與密碼稽核
  時間戳記描述帳號生命週期。五個指派欄位是 AI 端點資料列 ID
  `chat_provider_config_id`、`aux_provider_config_id`、
  `chat_backup_provider_config_id` 與 `aux_backup_provider_config_id`，
  加上選用的 `chat_compaction_threshold_tokens`（帳號唯一的脈絡上限）；
  模型與推理強度一律來自端點資料列。部分
  唯一索引會強制恰好一個 root，且使用者名稱會維持全域唯一且不可變。
- `user_profile_card`：描述帳號的有序標題／內容卡片；整組卡片會作為
  `user_profile` 區段凍結到新對話中。
- `frequently_used_prompt`：供空白對話頁使用的私人、帳號可編輯捷徑，依
  `sort_order` 排序，每帳號上限為 20 列。
- `librarian_access`：帳號對館員變更檔案庫的選用「先詢問」開關
  （`ask_before_write`、`ask_before_move`、`ask_before_trash`）；僅擁有者可見，
  沒有資料列就代表每個開關都關閉。
- `agent_conversation` / `agent_entry` / `agent_run`：常駐代理的對話記錄
  範圍、不可變的項目記錄，以及每次提交的執行狀態。`agent_commit_seq` 會
  將同一交易中寫入的項目分組。頁面快照是同一份記錄中的
  `pi.page-context` 項目，而不是另一張資料表。
- `agent_approval`：針對需要確認的寫入，保存可持久化的待處理／已核准／
  已拒絕／已過期人工決定，附經驗證的引數、安全預覽，以及用來恢復等待中
  執行的迴圈快照。
- `mcp_server` / `mcp_server_tool`：帳號的遠端 MCP 伺服器及每台伺服器列出的
  工具。伺服器資料列保存網址、加密的標頭對照表、標頭名稱、金鑰提示、協商出的
  協定世代與版本、最近的測試結果，以及伺服器自己的 `instructions`（只顯示給
  擁有者，絕不傳給模型）。工具資料列保存定義、其 SHA-256 `definition_hash`、
  `approved_hash`、擁有者設定的 `permission`（`allow`/`ask`/`off`）與 `state`
  （`active` 或 `pending`），並透過複合鍵 `(server_id, user_id)` 參照所屬伺服器。
  兩者在 RLS 下都只有擁有者可見。`mcp_lan_host` 是全域、由 root 寫入的家用網路
  允許清單。
- `agent_config`：一列（`id=1`），帶有代理迴圈與設定 API 使用的十六個
  經驗證執行階段限制，包含壓縮門檻（唯一的脈絡上限）與升級開關。它不保存
  脈絡視窗、輸出上限或壓縮範本：模型的視窗與最大輸出來自模型目錄或端點
  資料列。
- `saved_question`：帳號的問答庫。`question` 由使用者撰寫；`answer`、
  `citations`、`conversation_id` 與執行狀態／錯誤欄位只會由提問寫入。
  `conversation_id` 使用 `ON DELETE SET NULL`，而 `last_asked_at` 會記錄
  最近一次嘗試。
- `file_ingest_job`：可持久化的匯入佇列。它儲存來源種類、路徑、酬載鍵與
  後端、狀態／階段、`progress_pct`、分塊計數、有上限的錯誤欄位，以及嘗試
  次數／時間戳記。每個帳號的每個路徑只能有一個使用中的工作。工作會指向
  其暫存檔案、在失敗時清除該連結，且檔案與分塊只會在工作發佈它們時才
  成為目前版本。
- `file_thumbnail`：每個檔案版本一張極小的 WebP，以 `file_id` 為鍵，帶有
  `status`（`ready`、`none` 或 `failed`）、像素尺寸、SHA-256、產生器版本與
  嘗試次數。它會隨其檔案一併串聯刪除。
- `companion` / `companion_frame` / `companion_preference`：帳號的自訂對話
  夥伴、每個動作經編碼的 AVIF（或 WebP）影格及其位置、大小與 SHA-256，以及
  帳號的夥伴選擇、是否顯示、動態程度與位置。
- `companion_story` / `companion_bond`：帳號依語言覆寫的夥伴人設，以及完成的
  執行與對話次數，和初次相遇的時間。
- `memory.subject` 把同一張記憶表分成三類：`user`（典藏）、`agent`（帳號自己的
  代理記憶，由該帳號所有圖書館員與一般助理共用），以及 `story`（圖書館員的中央
  故事：`user_id IS NULL` 並帶有 `locale` 的全域資料列，該故事語言的每個帳號都能
  讀取，只有 root 能寫入）。它們的分塊使用同樣的 `chunk` / `chunk_ngram` 資料表，
  `source_kind = 'agent_memory'` 或 `'story_memory'`；典藏搜尋會列出自己的種類並
  篩選擁有者，因此永遠看不到這兩類。代理的 `scope="self"` 查詢在每條通道上執行
  一個 SQL 陳述式，條件為 `(subject = 'agent' AND user_id = <account>) OR
  (subject = 'story' AND locale = <account's story_locale>)`，並在套用上限之前
  篩選。
- `ingest_config`：一列（`id=1`），帶有經驗證的 worker 輪詢、擷取、
  進行中工作、嵌入與分塊大小設定。它不是分塊來源；佇列會參照最終發佈
  的檔案。

原始位元組不會存放在 PostgreSQL 中。它們位於本機磁碟、私人 R2 儲存桶，或
S3 相容儲存桶（預設為 RustFS），由 `storage_backend` 依檔案選擇；擷取出的分塊及其 n-gram 則留在
PostgreSQL。

上傳與下載以 1 MiB 的區塊串流原始位元組，而不是把整個檔案載入記憶體。
`POST /files/async`、已棄用的同步 `POST /files`、對話圖片與夥伴影格都逐塊讀取
請求內容，並在串流期間執行各自的上傳上限：超過上限的上傳會在超出上限的第一個
位元組處停止，並回傳與先前相同的 `413` 錯誤。在本機磁碟上，每次寫入都先寫到目的資料夾中的暫存檔，
直到最後一個區塊完成後才以重新命名放到定位。在 R2 與 S3 相容儲存上，小於一個
8 MiB 分段的檔案以單一請求寫入；較大的檔案使用 8 MiB 分段的 S3 multipart
upload，任何失敗、拒絕或被取消的請求都會中止該 multipart upload，因此不會
留下不完整的物件或孤立的分段。內嵌內容、附件下載、共享檔案下載與資料夾 ZIP
都從儲存串流，HTTP `Range` 請求則以後端本身的範圍讀取提供（磁碟上的 seek、
物件儲存上的範圍 `GET`）；儲存端自行拒絕的範圍（S3 `InvalidRange`）會以 `416`
與 `Content-Range: bytes */size` 回應，而不會被當成儲存服務中斷。資料夾複製、
單一檔案複製、複製共享項目與對話圖片的長期保存，都會從一個已儲存物件串流到
另一個，並在傳輸途中計算雜湊。

需要隨機存取完整檔案的解析器（PDF、DOCX、PPTX、試算表、縮圖與圖片解碼）
不會收到放在記憶體中的原始檔。擷取 worker 與同步 `POST /files` 會把原始檔串流到
私有暫存檔，再把它的路徑交給解析器，因此記憶體只放一個區塊加上解析器解碼的
內容；擷取結束時，不論成功或失敗，暫存檔都會被刪除。對話圖片與夥伴影格同樣從
這種暫存檔解碼，因此記憶體中只有解碼後的圖片與小型的重新編碼結果。仍有三種
輸入會整份讀入，因為使用者需要單一緩衝區：純文字原始檔（解碼為單一字串，受
上傳上限約束）、以內嵌方式送給視覺供應商的圖片，以及附在 agent 回合中的對話
圖片。

程式碼、註解與文件以英文撰寫，英文為標準版本。介面與本 README 也提供完整的
繁體中文與簡體中文翻譯，並與英文來源一起更新。
