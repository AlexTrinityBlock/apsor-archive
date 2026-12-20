# 記憶與對話上下文

本頁說明兩件相關的事：Apsor Archive 如何記住事情（使用者本人的記憶、代理人自己的記憶，以及館員們共享的故事），以及與代理人的長對話如何維持在 AI 模型一次能讀取的範圍內。這些內容帳號擁有者都看得到，這裡沒有任何秘密。

延伸閱讀：[架構](./architecture.md)、[功能](./features.md)、[安全](./security.md)。

## 1. 用白話說明

**三種記憶。** 想像三本筆記本。

- **你的筆記本**記錄你想留下的內容：「奶奶的食譜來自台南」、「我們在 2019 年 3 月搬家」。放什麼由你決定。只有在你明確要求並確認措辭時，代理人才會寫進這本。
- **代理人自己的筆記本**記錄助理或館員在工作中想記住的事：「這個人偏好簡短的回答」、「2019 年的照片在 /Trips」。代理人可以自由寫入，不必詢問。它僅屬於你的帳號，由該帳號的每位館員與一般助理共用，也永遠不會混進你的封存庫搜尋。
- **館員的故事**是一座共享、唯讀的背景設定資料庫，供館員角色使用。只有 root 帳號能編輯，每個帳號讀取的是自己故事語言（英文、繁體中文或簡體中文）的那一份。其他人都無法更改。

三者存放在同一張資料庫資料表（`memory`），以一個欄位 `subject` 區分。因為本質相同，代理人的記憶運作方式與你的完全一樣：標題、用新筆記取代舊筆記、讓不再正確的筆記退役，以及搜尋。

**為什麼對話需要壓縮（compaction）。** AI 模型一次只能讀取有限的文字量（稱為「上下文視窗」）。一段很長的對話，加上代理人讀過的工具結果與文件，最終會塞不下。Apsor Archive 不會默默砍掉最舊的部分，而是請代理人替自己寫一份簡短的交接筆記，就像換班時的交班紀錄，然後從這份筆記接著進行。完整的對話絕不會被刪除：先前的訊息仍然儲存且可搜尋，代理人也可以依編號重新打開任何一則。

範例：經過兩小時的研究，對話累積了 60,000 個「token」（token 大約等於三到四個英文字元，或約一個中文字）。代理人寫下筆記：目標、決定、附帶來源的結果、死路、下一步。接下來的請求看到的是這份筆記、你先前請求的清單，以及你最新請求的逐字內容，而不是整整兩小時的內容。

## 2. 記憶資料表

### 2.1 主體（subject）

`memory.subject` 是四個值之一（`backend/app/module/knowledge/model/memory_model.py`）。

| `subject` | 屬於誰 | `user_id` | `locale` | 寫入者 |
|---|---|---|---|---|
| `user` | 使用者本人的封存庫 | 擁有者 | `NULL` | 使用者本人（記憶頁面），或代理人在使用者明確要求並經核准後 |
| `agent` | 該帳號自己的代理人記憶 | 擁有者 | `NULL` | 代理人，透過 `save_memory` 並指定 `subject="agent"`，不需核准 |
| `story` | 館員們共享的故事 | `NULL`（全域） | `en`、`zh-TW` 或 `zh-CN` | 僅 root，透過中央故事編輯器 |
| `life_story` | 館員為此帳號寫下的人生故事 | 擁有者 | `en`、`zh-TW` 或 `zh-CN` | 人生故事 worker；root 可在夥伴管理範圍內編輯 |

資料庫約束確保這些規則：`subject_valid`、`story_global`（故事列沒有擁有者，其他列都有）與 `story_locale`（故事列與人生故事列有語系，其他列沒有）。一個部分唯一索引限制每個標題與語系只能有一筆有效的故事記憶。

列級安全（RLS，資料庫針對每一列的權限過濾機制）照常適用。一般列僅限擁有者存取。故事列是本專案記載的第二種共享讀取：`memory_story_read` 讓每個已登入帳號只能 `SELECT` 無擁有者的故事列，而 `memory_story_root_write` 只允許 root 寫入。帳號讀取的是自己 `app_user.story_locale` 的故事列。人生故事是擁有者的列；第三個記載的例外——**夥伴管理範圍，僅限 `subject='life_story'`，只能讀取與更新，並留下紀錄**——讓 root 能讀取與編輯它們的文字（`memory_life_story_admin_read`、`memory_life_story_admin_update`），永遠碰不到它們的視窗，也永遠碰不到其他主體。完整的帳號邊界請見[安全](./security.md)。

### 2.2 誰能寫什麼

`save_memory` 工具（`backend/app/module/agent/domain/tool_catalog.py`，`tool_args.py` 中的 `SaveMemoryArgs`）接受 `content`（最多 8,000 字元）、`supersedes`（最多 50 個 id）、`reason`（最多 500 字元）、`occurred_at`，以及 `subject`（預設 `"user"`，或 `"agent"`）。

- **`subject="user"`** 需要使用者的明確要求與確認過的措辭。此工具需要確認：當 `save_memory_requires_approval` 開啟時，執行會暫停（`waiting`）並建立一筆 `agent_approval`；在使用者核准或拒絕之前不會寫入任何內容。模型自行提供的 `user_confirmed` 旗標永遠不能授權寫入。
- **`subject="agent"`** 不需核准。`AgentToolRegistry.requires_confirmation` 將它排除在外（`_writes_agent_memory`）。預設的 Instructions 告訴代理人，只要學到或決定了什麼就立刻存成自己的記憶，並透過取代或退役來保持記憶最新。
- **故事記憶**除了 root 之外，對所有人唯讀。使用者或代理人任何寫入或退役故事記憶的嘗試都會失敗，錯誤為 `story_memory_read_only`（`StoryMemoryReadOnlyError`）。root 透過 `StoryMemoryService` 編輯。
- **人生故事**對本人與代理人唯讀：寫入或退役都會失敗，錯誤為 `life_story_read_only`（`LifeStoryReadOnlyError`），記憶頁面也從不列出它們。worker 在擁有者的工作階段中寫入它們；root 在夥伴管理頁面編輯或刪除人生故事後，worker 會重新切分它的視窗（`sync` 工作）。

### 2.3 標題

每則記憶都有 1 到 120 字元的標題（`title_length`）。儲存時，服務會在單一插入之前，請帳號的輔助文字模型產生簡潔的標題（2 到 10 個詞，最多 80 字元），因此記憶不會在沒有標題的情況下被儲存。若未設定模型或呼叫失敗，則以內容的前 80 字元作為確定性的備援標題。編輯記憶時會重新產生標題，避免標題過時（`MemoryService._generate_title`，`backend/app/module/knowledge/service/memory_service.py`）。

### 2.4 取代與退役：取代鏈

記憶構成依 `memory_time`（所記事件發生的時間，預設為現在）排序的線性時間軸。事實改變時不會刪除任何東西。

- **取代（Supersede）。** 以 `supersedes=[3, 5]` 儲存記憶，會建立新列，其 `supersedes_ids = [3, 5]`。記憶 3 與 5 變成 `deprecated`，其 `superseded_by_id` 指向新列，它們的搜尋區塊（chunk）被標示為非現行（`is_current = false`）。舊列的文字仍可閱讀。
- **不取代的退役。** 呼叫 `save_memory` 時不給 `content`，只給 `supersedes`（可選擇附上 `reason`），會直接讓這些列失效：寫入 `deprecated_at` 與 `deprecated_reason`，不新增任何列。整批會先全部驗證，因此只要有一個 id 過期，所有列都維持有效。
- **來源規則。** 已失效的列必須有後繼者或 `deprecated_at`（`deprecated_has_provenance`）。
- **讀取歷史。** 帶 `trace_history` 的 `read_memory` 會雙向走訪取代鏈（最多 20 則記憶），`memory_walk` 另外加上時間上單側最多 10 則的鄰近記憶（負數較早、正數較新）。每則記憶每次最多讀 4,000 字元，要求的那則從 `offset` 開始。已失效的記憶不會出現在一般搜尋結果中，但永遠可以依 id 開啟。
- **就地編輯**（記憶頁面）會在同一個交易中取代內容、將每個舊視窗標示為非現行，並寫入新文字的視窗。已失效的記憶仍維持失效，也不在搜尋中。
- `source` 的其他值記錄記憶的來源：`manual`、`ai` 或 `import`。

```text
之前：  memory 3 (active)      memory 5 (active)
之後：  memory 3 (deprecated)  memory 5 (deprecated)   memory 9 (active)
        superseded_by_id = 9   superseded_by_id = 9    supersedes_ids = [3, 5]
```

### 2.5 各主體如何建立索引並在搜尋中分開

每則記憶都切成封存庫的 256 字元視窗（32 字元重疊，與檔案及對話歷史使用的同一條 `text_windows` 規則），並由與檔案相同的 `IndexerService` 產生嵌入（只寫入 `chunk` 資料列，沒有儲存的關鍵字索引）。不超過 256 字元的記憶就是一個視窗。`chunk.source_kind` 記錄視窗屬於哪個池：

| 記憶 subject | `chunk.source_kind` | 區塊擁有者 |
|---|---|---|
| `user` | `memory` | 擁有者 |
| `agent` | `agent_memory` | 擁有者 |
| `story` | `story_memory` | 無（無擁有者的視窗，每則故事記憶一組） |
| `life_story` | `life_story` | 擁有者（僅已發布的故事） |

共用此資料表的其他種類為 `file`、`summary` 與 `history`（`backend/app/module/knowledge/model/chunk_model.py`）。分離在 SQL 中完成，且在任何 limit 之前：

- 每一個封存庫讀取（搜尋、時間軸、摘要、統計、相關記憶）都過濾 `subject = 'user'`，且只列出封存庫的來源種類，因此代理人與故事記憶絕不會出現在使用者的封存庫搜尋中。
- 代理人的 `scope="self"` 讀取經由 `AgentMemoryPoolService`，它回傳該帳號的 `agent` 列，加上其故事語言的 `story` 列。當館員發言時，還包含她為此帳號寫下的已發布人生故事（`life_story` 記憶，`kind="life_story"`）與她自己過去的回覆。排序方式與封存庫搜尋相同：精確內積前 256 個候選視窗、對其在記憶體中計算 BM25、倒數排名融合，保留前 `limit` 個視窗，沒有相似度門檻（沒有獨立的詞彙 SQL 通道）。
- 搜尋命中（不論在封存庫或 `scope="self"` 中）是一個視窗：同一則記憶的多個視窗可能同時出現，各自標明其記憶與視窗編號。代理人以 `read_memory` 讀取整則記憶。館員的不自主回想則呈現整則記憶，各以其最佳視窗排序。
- 嵌入回填與供應商重建索引，把無擁有者的故事區塊視為多一位「擁有者」，在 root 系統工作階段中處理。

### 2.6 摘要、時間軸與相關記憶

- **摘要**（`memory_summary`）是針對一段使用者記憶產生的衍生檢視，並像其他文字一樣以 `summary` 視窗建立索引（搜尋命中是一個視窗；代理以 `read_summary` 讀取整份摘要）。當未摘要的記憶累積到足夠數量（預設門檻 10，即 `auto_summary_threshold` 設定）或依要求時，會建立摘要。它記錄期間、`memory_count`、`source_memory_ids`、`themes` 與 `generator`：`extractive`（確定性的，均勻取樣的節錄）或 AI 模型，以 extractive 作為備援。文字上限為 4,000 字元。只有 `subject="user"` 的儲存會觸發自動摘要。代理人看到摘要時，會以 `view="compressed"` 與 `<compressed_view>` 元素呈現，說明涵蓋範圍與壓縮了多少則記憶；預設的 Instructions 告訴模型不要把它當成原文引用，需要確切措辭時改用 `read_memory` 或 `read_timeline`。
- **時間軸**（`TimelineService`）合併記憶、摘要與目前的檔案更新。**稀疏**讀取（代理人的 `read_timeline` 工具在超過一天時，以及預設 API）每種類型最多取樣五個錨點，並回報略過多少項目。代理人的 `read_timeline` 在 `day_range=1` 時則完整讀取那一天，每頁 60 個事件。**完整**讀取（`complete=true`，供人類使用的時間軸頁面使用）回傳整個視窗，不做取樣。
- **相關記憶**（`RelatedMemoryService`）重用匯入時已儲存的資料，為某則記憶或檔案推薦相關記憶：對儲存的嵌入做向量相似度（「相似」通道：256 個向量候選中的前 40 名，不設相似度過濾），以及以來源最常見的 12 個詞項，對 256 個向量記憶候選在記憶體中計算 BM25（「關鍵字」通道），以倒數排名融合（reciprocal rank fusion）合併，若兩者出現在同一份摘要中還會加分。不會呼叫任何 AI 供應商，也不消耗嵌入額度。來源本身與其取代鏈會被排除。

## 3. 代理人對話紀錄

### 3.1 資料表

對話是儲存下來的，而非只存在記憶體中（`backend/app/module/agent/model/agent_model.py`）。

- `agent_conversation` 是一個帳號的一段聊天。
- `agent_entry` 是**不可變、僅追加的條目日誌**。每列有 `kind`（`pi.system`、`pi.user`、`pi.assistant`、`pi.tool-result`、`pi.page-context`、`pi.compaction`、`pi.compaction-request`、`pi.full-summary`、`pi.reset`、`ui.notice`）、恰好是送給供應商內容的 `model` 負載，以及供介面與遙測使用、絕不送給供應商的 `data` 負載。條目永遠不會被更新或刪除；更正是以新的邊界條目或更換 `head_entry_id` 來完成。同一交易中一起寫入的條目共用一個 `agent_commit_seq`。
- `agent_run` 是單一回合的運作狀態（`running`、`waiting`、`completed`、`failed`、`cancelled`）。每段對話同一時間最多只能有一個 `running` 或 `waiting` 的執行，而請求 id 讓重試具有冪等性。執行不會在整個生命週期中持有資料庫工作階段。

### 3.2 凍結的系統條目

建立對話時，會收到恰好一筆 `pi.system` 條目（`backend/app/module/agent/domain/system_entry_domain.py`，`build_system_data`）。它依序凍結：

1. `system_prompt_section` 中依順序排列的列（預設為 Identity、Instructions、Examples 與 Context protocol；擁有者可以編輯、重新排序或刪除）。從 `archive-agent-v36` 起，預設的 Instructions 一開頭就要求代理在每個新任務先搜尋工具（在 `run_code` 中呼叫 `search_tools`），且每個上下文標記只說明一次。
2. 每次請求的 `<agent_status>` 區塊說明，由程式碼產生，因此一定與程式實際送出的內容一致。
3. 可選的**使用者檔案**區段，由帳號顯示名稱與其 `user_profile_card` 卡片（標題與內容成對）組成。
4. 館員對話中，**同伴人設（companion persona）**作為最後一個區段（人設，然後是優先於它的規則）。
5. 工具快照，以及 `prompt_version` 與 `tools_version` 字串。

**為什麼要凍結。** 模型供應商會快取每個請求的開頭（KV 快取，即已處理過文字的注意力狀態）。如果請求的開頭與上一次逐位元組相同，供應商就能跳過重新處理，既更快也更便宜。因此編輯提示區段只影響新的對話；既有對話保留其開始時的確切文字。

### 3.3 僅追加的上下文規則

送給模型的上下文只能在尾端增長。

- 先前的上下文**絕不重新呈現**。寫入時產生的文字（工具結果、`<current_time>`、`<page_context>`、館員交接）儲存在條目中，只有新條目才可能不同。
- 新的指引是**附加**的。切換館員，或預設指引版本比對話的新時，會把一次性的 `companion_handoff` 區塊附加在下一則使用者訊息後，而不是編輯凍結的系統條目。
- 結尾的 `<agent_status>` 系統訊息攜帶會變動的數字（已用上下文、剩餘量、距離自動壓縮的 token 數）。它最後才加入，且絕不進入快取前綴。
- 工具定義永遠是最新的（`TOOLS_VERSION` `archive-tools-v38`），並透過工具搜尋取得：請求只帶著 `run_code`，其程式會呼叫 `search_tools`、`get_tools` 與 `call_tool`，因此快取的前綴不會隨工具目錄增長。程式自己的工具呼叫會儲存為提供者永遠不會收到的巢狀步驟。儲存的快照與每一筆已儲存的工具呼叫逐字重播；舊對話的前綴只會改變一次，之後保持穩定。

這個取捨是刻意接受的：某些文字（例如人設措辭）會在附加的區塊中重複出現。

## 4. 壓縮（Compaction）

### 4.1 上限

只有**一個**上下文上限，即**壓縮門檻**（`agent_config.compaction_threshold_tokens`，預設 75,000 個 token，範圍 1,000 到 1,000,000）。帳號可以用 `app_user.chat_compaction_threshold_tokens` 覆寫。root 也可以編輯**觸發百分比**（`compaction_trigger_percent`，50 到 95，預設 80）：當量得的上下文超過門檻的這個比例（預設為 60,000 token）時，會請代理人寫交接筆記，讓筆記有足夠的空間寫出來。模型本身的視窗來自模型目錄，只在狀態區塊中回報；門檻不會被默默調低。

上下文以供應商自己回報的數字來量（`backend/app/module/agent/service/context_token_meter.py`）：

- **基準。** 目前上下文區段中最新一次完成的模型呼叫，由供應商回報的輸入 token 數：該回覆 `data.usage` 中的 `prompt_tokens`；對 Anthropic 而言，它已經把快取讀取與快取建立的 token 加到未快取的輸入上。只有下一次由同一個端點、同一個模型回答時才使用它：每則回覆都記錄由哪個端點與模型回答，因此切換到備援端點、模型升級或重新指派之後，會改為計算整個請求。
- **增量。** 只有該次呼叫之後附加的內容（它自己的回覆、工具結果、新訊息）會另外計算，並使用供應商的官方計數器。Anthropic 端點透過官方 SDK 使用 Messages API 的 token 計數端點（`messages.count_tokens`，免費的呼叫，上限 5 秒，使用同一把金鑰、不跟隨重新導向、不送出 SDK 遙測標頭）。提供 `deepseek-*` 模型的 `deepseek` 端點則使用 DeepSeek 隨開放權重發布的 `tokenizer.json`，由 Hugging Face 官方的 `tokenizers` 函式庫在事件迴圈之外讀取（每 1,000 字元約 0.5 毫秒）。映像檔建置時會從固定的版本下載這個檔案並檢查其 SHA-256；它絕不提交進版本庫，也絕不在執行時下載。該次呼叫之後加入的每張圖片（隨訊息送出的圖片，或代理人開啟的圖片）都依像素大小計算。
- **沒有官方計數器。** OpenAI 相容閘道或未知模型只對增量沿用確定性的離線估算：非 CJK 文字使用模型的每 token 字元數比例，CJK 文字每 token 以 1.6 個字元計，圖片依像素大小計算，絕不使用其 base64 長度。這類閘道可能只回報未快取的輸入，因此這個總數絕不低於整個請求的估算。官方供應商回報的數字則照原樣採信。
- **尚無基準**（第一次呼叫、壓縮改寫上下文後的第一次呼叫，或上一次由其他端點或模型回答）：整個請求以官方計數器計算，沒有計數器時則以估算計算。

若計數器失敗（網路、逾時、主要端點無法使用，或在映像檔之外缺少 tokenizer 檔案），該次執行的其餘部分都改用估算，只記錄一則僅寫出錯誤類型的警告，回合照常繼續。計數絕不改變送出的內容，因此只追加的上下文與其快取都不受影響。再次壓縮前所需的增長（見 4.5）也以同樣方式計算，作為邊界之後加入內容的一個片段。單一工具結果的上限為門檻的四分之一（至少 4,000 字元）。

### 4.2 代理人自己寫交接筆記（自我壓縮）

壓縮由主代理人在自己的模型上親自完成，絕不使用另一個摘要模型（`backend/app/module/agent/domain/self_compaction_domain.py`，`AgentService._self_compaction`）。在供應商步驟之前，當量得的上下文超過觸發點時，執行會：

1. 附加一筆 `pi.compaction-request` 條目，這是系統撰寫、使用者角色的訊息，讀起來就像對話中一個普通的回合。它與代理人看到的其他系統撰寫訊息形狀相同（一個 `<compaction_request>` 元素包著一段平實的第二人稱內文），開頭先說明為什麼現在要寫筆記：「Before we go on: this conversation has nearly filled your context, so please pause here and write yourself a handoff note.」手動壓縮會說是使用者要求的，復原則會說上一步放不下。它會說明這則訊息來自系統、不是來自使用者；如果使用者的訊息正在等待，會請代理人先不要回答。
2. 讓代理人最多使用四個步驟的工具（`SELF_COMPACTION_MAX_TOOL_STEPS`），例如以 `save_memory` 與 `subject="agent"` 保存持久的事實、以 `history_message` 找出確切的條目編號，或用 `text_edit` 處理已存在於使用者檔案中的工作。超過上限後不再提供工具。
3. 將代理人最後的純文字回覆（一則普通的助理回覆）當作筆記。

這段措辭是一個請求修訂版（`self-compaction-v2`，記錄在請求的 `data.prompt_version` 與邊界的 `data.summary_prompt_version`）。它只改變說法，從不改變指示，而且只有在它之後寫入的請求才會使用：依照只附加規則，已儲存的請求會完全照儲存時的樣子重播。

筆記有六個固定的英文標題：Goal and completion criteria、Decisions and constraints、Progress and results（每個結果結尾附上確切的引用標籤，例如 `[file:12#3]`、`[memory:7]`、`[history:88]`）、Dead ends、Open questions 與 Next steps。代理人以顯示大小為目標（預設 15,000 字元，最多為觸發點的四分之一）；較長的筆記會完整保存在相連的 `pi.full-summary` 部分中，而顯示版本保留四個受保護的區段，以及放得下的前幾項結果。

如果第一次嘗試沒有產生可用的筆記，會重複請求一次。若仍失敗，或回合逾時（300 秒）、額度用盡、或供應商拒絕該上下文，則會在不呼叫任何模型的情況下儲存**確定性備援摘要**：先前的摘要加上最近幾個回合，標記為 `compaction_status = "fallback"` 並附上原因。按下停止不會寫入邊界，也不會改變任何東西。

### 4.3 `<compaction>` 訊息

筆記之後的一切都由程式碼組裝，從儲存的對話紀錄複製而來：

```text
<compaction>
  <user_requests count="N">
    <request n="1" entry_id="..">first earlier request</request>
    <request n="2" entry_id="..">...</request>
  </user_requests>
  <summary>the agent's handoff note</summary>
  <last_user_input label="Latest user request (verbatim)" entry_id="..">
    the person's latest message, word for word
  </last_user_input>
</compaction>
```

共用的字元預算（`compaction_budget_chars`，預設 25,000，其中 `compaction_last_user_percent` 預設 40% 保留給最新請求）決定請求日誌與逐字副本的大小。被截斷的請求帶有 `truncated="true"` 與其 `entry_id`，Instructions 告訴模型在意思不清楚時用 `history_message` 打開原文。壓縮會開啟新的上下文區段；先前的列不會被改寫。

### 4.4 上下文適配（Context-fit）

供應商拒絕（「上下文太長」）之後的壓縮，不能在同一個過大的上下文上送出。`context_fit_domain.py` 只對外送的請求建立縮短的副本：最長的文字（工具結果優先）被修剪到共同長度，保留頭尾並在中間加註說明，直到請求符合預算（最多為供應商所拒絕內容的四分之三）。儲存的對話紀錄絕不改變。在一般對話中沒有逐步修剪的機制；先前的上下文絕不會為了讓請求塞得下而被裁切。

### 4.5 接續、手動壓縮與清除

- **接續。** 壓縮在供應商步驟之前、使用者訊息儲存之後進行，因此同一次執行會在壓縮後的上下文上繼續。等待中的訊息不會被折疊；它的副本接在邊界之後，然後是最新的頁面上下文。下一次壓縮需要先累積約觸發點四分之一的新上下文。
- **復原。** 供應商的上下文視窗拒絕，或輸出上限卻沒有答案，由同一個壓縮回合復原，然後附上重試通知將該步驟重試一次。失敗會留下永久的 `ui.notice` 紀錄。
- **手動壓縮。** `POST /api/v1/agent/conversations/{id}/compact` 執行相同的回合（串流，或在 80 秒內以 JSON 回傳）。
- **清除。** `.../clear` 附加一個 `pi.reset` 邊界。兩種邊界都保留完整的對話紀錄。
- **分岔（Fork）** 將截至選定位置的條目複製到新的對話。

### 4.6 看著壓縮進行

壓縮可能要花一些時間：模型要讀一份快滿的上下文，可能會思考、可能會使用工具，
然後寫出最多 15,000 個字元的筆記。對話會透過與使用者訊息相同的串流即時顯示整個回合，
所以畫面永遠不會看起來像是卡住了。

串流在 `compaction_start` 與 `compaction_end` 之間承載這個回合。其中每個步驟都像一般
回覆一樣串流（`message_start`、`reasoning_delta`、`message_delta`、`tool_start`、
`tool_end`、`message_end`），另外還有一個只用於傳輸的事件說明回合進行到哪裡。這些都不會被儲存。

| 事件 | 欄位 |
| --- | --- |
| `compaction_start` | `compaction_run_id`、`reason`、`auto`，以及回合的上限：`max_attempts`（2）、`max_tool_steps`（4）、`timeout_s`（300）、`estimated_tokens`、`trigger_tokens` |
| `compaction_progress` | `compaction_run_id`、`phase`、`attempt`、`max_attempts`、`step`（在該次嘗試中從 1 起算，儲存時為 `null`）、`max_tool_steps`、`tools_offered`、`remaining_s`、`retry_reason`（上一次嘗試為何無法使用，出現在第二次嘗試的第一步）、`fallback`、`fallback_reason` |
| `compaction_end` | `compaction_run_id`、`entry_id`、`status`（`agent_summary`、`fallback`、`stopped` 或 `ended`）、`fallback_reason` |

`compaction_progress` 會在每個步驟的 `message_start` 之前送出，並在寫入邊界之前再送一次。
它的 `phase` 是 `working`（仍可使用工具，或直接寫筆記的步驟）、`writing_note`（不提供工具、
必須寫出筆記的步驟），或 `saving`（正在寫入邊界：筆記，或在 `fallback` 為 true 時由程式建立的
備援內容）。只由程式建立的邊界（沒有可用的模型，或沒有新內容）只會送出 `compaction_start`
與 `compaction_end`，且回合 id 為 null。較舊的用戶端會忽略這個事件。

在對話中，這個回合是回覆裡的一張卡片，採用與已儲存壓縮相同的安靜邊界樣式：

- **進行中**時卡片是展開的。標題為「正在摘要這段對話…」並附上小小的脈動點，狀態列說明代理人
  正在做什麼（閱讀對話、思考、存記憶、回顧對話、寫交接筆記、儲存筆記）、提供工具時相對於
  上限的步驟（「第 2 步，共 4 步」）、重新要求筆記時的嘗試次數（「第 2 次嘗試，共 2 次」）、
  筆記已寫了多少字元，以及經過的時間。下方依序是以一般工具步驟卡片呈現的步驟、以一般思考
  面板呈現的目前思考，以及正在串流的筆記本身；筆記放在可捲動的框中，會帶著即時游標跟隨到
  結尾，除非讀者在框中往上捲。
- **完成**時卡片會收合成一般的壓縮卡片（「已摘要這段對話」，附上步驟數與耗時），回覆接著在
  下方繼續。讀者自己展開或收合過卡片時，會保留該選擇，串流結束、由已儲存的卡片接手後也一樣。
- **備援**會顯示「這段對話沒能摘要完成」與「已改用備案」徽章，說明沿用先前的摘要與最近的
  回合，以及原因（例如「原因：時間不夠了」）。**停止**會顯示「已停止摘要」並說明沒有任何
  變更。在寫入邊界前就結束的回合也會以同樣方式說明。

讀者要求減少動態效果時，脈動點與游標會停止閃動；筆記框會直接跳到結尾，而不是平滑捲動。

## 5. 先前上下文的歷史與檢索

邊界會讓先前的條目不在作用中的上下文內，因此 Apsor Archive 讓它們重新可被搜尋。

- **索引器**（`backend/app/module/agent/service/history_indexer.py`）在 worker 中執行。每 30 秒取一批最多 100 筆新條目，以只回傳 id 的特權工作階段找出擁有者，再於各擁有者自己的情境中讀取其條目。
- 它透過同一個 `IndexerService`，將原始文字切成 **256 字元的視窗**（32 字元重疊，步幅 224），以 `source_kind = 'history'` 寫入 `chunk`。id 是不可變的 `agent_entry` id；XML 外封只在檢索時加上，絕不儲存。
- 它為使用者與助理的文字，以及模型撰寫之壓縮的 `<summary>` 建立索引。絕不索引工具結果、頁面上下文、系統提示、隨訊息送出之檔案的位元組、複製的請求日誌或備援摘要。已軟刪除對話的視窗會被標示為非現行。
- **搜尋。** `search_knowledge` 最多回傳 16 個歷史視窗（向量召回共用候選池（預設 256 個）、記憶體內 BM25、倒數排名融合，沒有相似度門檻），每個都以 `<history_message id="...">` 呈現；明確傳入的 `result_number` 也會像其他種類一樣限制它們。
- **讀取。** 唯讀的 `history_message` 工具可完整開啟一個條目（附幾則鄰近訊息），或以 `grep` 在各條目中尋找字面文字。介面中也可以打開 `[history:id]` 引用。

因此作用中的上下文很小，但什麼都不會遺失：筆記以編號指向條目，代理人可以讀取原始訊息或先前長摘要的任何部分。

## 6. 可選的館員日記

預設的 Instructions 包含一行可選的內容（由遷移 `e7c2a9d4f1b6` 加入；`PROMPT_VERSION` 沒有提升，所以館員對話不會多出一次指引更新）：代理人可以在自己的筆記資料夾中寫日記（`diary/YYYY-MM-DD.md`），當天寫、保持原始且未解決的狀態，並讀取最新一篇來接續線索。它是以 `text_edit` 寫入的一般文字檔，因此遵循一般的檔案規則與館員存取開關。

與記憶的關係：**記憶存放結論，日記存放當時還不知道的事。** 記憶是可以被取代或退役的定論。日記條目則是工作筆記，例如未解的問題或尚未成形的想法。遷移只會把這一行加到未被 root 編輯過的預設 Instructions 列；已編輯的列不受影響。新對話會凍結新的文字，既有對話則保留原本的。

## 詞彙表

- **Token**：模型讀取的單位，約三到四個英文字元，或約一個中文字。
- **上下文視窗（Context window）**：模型一次請求中可以讀取多少 token。
- **KV 快取**：供應商對請求開頭已處理文字的快取，只有在開頭逐位元組相同時才會重用。
- **RLS（列級安全）**：PostgreSQL 的過濾機制，決定資料庫角色可以看到哪些列。
- **BM25**：一種關鍵字排名公式，評估文字與搜尋詞的符合程度；在這裡是在一次搜尋中對向量候選於記憶體內計算。
- **RRF（倒數排名融合）**：合併多份排名清單的方法。
- **取代（Supersede）**：以較新的記憶取代舊記憶，同時讓舊記憶仍可閱讀。
- **交接筆記（Handoff note）**：代理人在壓縮時替自己寫的摘要。
