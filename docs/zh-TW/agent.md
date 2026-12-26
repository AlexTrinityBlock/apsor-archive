# 檔案庫代理

代理（agent）是 Apsor Archive 中你直接對話的部分。你輸入問題或請求，語言模型會閱讀它，到你的檔案庫查找資料（若你允許，也會上網查），然後寫出回答。它也能做出修改，例如編輯文字檔或移動資料夾，但只能透過一小組有名稱的工具，而且有風險的修改可以等待你核准。

本頁說明一輪對話如何執行、代理能做什麼、它如何稱呼檔案、核准如何運作，以及工具與提示詞版本如何處理。記憶與上下文壓縮請見 [memory-and-context.md](./memory-and-context.md)。每個工具的完整參數請見 [agent-tools.md](./agent-tools.md)；產品層級的功能列表請見 [features.md](./features.md)。

## 送出訊息後會發生什麼事

1. 你的訊息會被存成「只增不改」的對話紀錄中的新項目（紀錄中的內容永遠不會被修改或刪除）。
2. 後端組出模型的上下文：凍結的系統提示詞、唯一的工具 `run_code`（它的簡短 Python 程式透過 `search_tools`、`get_tools` 與 `call_tool` 取得其他所有工具）、先前的項目，以及附上目前時間的新訊息。
3. 模型回覆一個答案，或是一個以上的**工具呼叫**（例如「在檔案庫搜尋『護照』」）。
4. 後端驗證每個呼叫，以你的身分執行（在你帳號的資料庫情境中，因此只看得到你自己的檔案庫），並附加**工具結果**。
5. 模型閱讀結果後，要不繼續呼叫工具，要不寫出最終答案，答案會串流到你的瀏覽器。

核心的安全概念是：**模型從不直接接觸你的資料。** 它只看得到工具呼叫與工具結果，每個呼叫都經過後端，由後端驗證、套用你帳號的規則，並在有風險的修改時等待人來核准。模型無法自行核准自己的修改：模型自行帶入的 `user_confirmed` 旗標會被忽略。

### 一般助理與館員

**一般助理**是預設角色：精確而安靜。**館員**（librarian）是一個伙伴角色（見 [features.md](./features.md)）：同一個代理、同樣的工具、同一個檔案庫，只是系統提示詞多了角色段落、一行關係狀態，以及她自己的傳說與記憶。對話會凍結成開始時啟用的角色；之後切換發言者，會隨下一則訊息一併記錄。館員對你的檔案沒有額外權力：館員能做什麼，由[核准與館員權限](#核准與館員權限)所述的同一組帳號開關決定。

```text
 你 ──訊息──▶ 後端 ──上下文──▶ 模型
                ▲                  │ 工具呼叫
                │                  ▼
            工具結果 ◀── 驗證 / 授權 / 以你的身分執行
                │                  │ 有風險？──▶ 等待你核准
                ▼
             回答（SSE 串流）
```

## 執行迴圈

### 紀錄

| 資料表 | 作用 |
|---|---|
| `agent_conversation` | 一個聊天：標題、封存狀態、凍結的角色參照。 |
| `agent_entry` | 不可變的對話紀錄列。`model` 正好是提供者看到的內容；`data` 是介面與遙測資料，絕不會送給提供者。種類：`pi.system`、`pi.user`、`pi.assistant`、`pi.tool-result`、`pi.page-context`、`pi.compaction`、`pi.full-summary`、`pi.reset`、`ui.notice`。 |
| `agent_run` | 一輪對話的一次執行。 |
| `agent_approval` | 待處理的人工決定（見下）。 |
| `chat_upload_backfill` | 把已退役的聊天圖片一次性移入典藏的帳本。 |
| `agent_config` | 由 root 編輯的執行期上限的單例列。 |

修正永遠是新增列（邊界項目、`edits` 清單，或新的 `head_entry_id`）；一個交易會保留一個 `agent_commit_seq`，由同時寫入的所有項目共用。細節：`backend/app/module/agent/AGENTS.md`。

### 執行狀態

`agent_run` 的狀態是 `running`、`waiting`、`completed`、`failed` 或 `cancelled`。每個對話同時只能有一個 `running` 或 `waiting` 的執行。請求 id 具冪等性，因此重送的 POST 不會建立第二輪。

```mermaid
stateDiagram-v2
    [*] --> running: begin_message
    running --> waiting: 工具需要核准
    waiting --> running: 核准或拒絕
    running --> completed: 最終答案
    running --> failed: 提供者或工具失敗
    running --> cancelled: 使用者停止
    failed --> running: 重試（新執行）
    cancelled --> running: 重試（新執行）
```

重試會為最新一個失敗或已取消的使用者項目建立新的執行；它不會重複你的訊息，已完成的執行不能重試。

### 模型與工具迴圈

`AgentService._run_loop`（`backend/app/module/agent/service/agent_service.py`）反覆進行：呼叫模型、保存它的回覆、執行它的工具呼叫、附加結果，直到模型不帶工具呼叫地作答。**沒有步數上限、沒有工具呼叫次數上限，也沒有每輪累計的 token 上限。** 一輪對話結束於最終答案、使用者取消，或復原機制無法修復的提供者失敗。

- **`run_code`。** 模型唯一的工具在 Monty 沙箱中執行 Python 程式（每次執行使用全新的 worker 子行程，沒有檔案系統、網路或環境）。程式所做的每個工具呼叫都走直接呼叫的路徑，並儲存為模型永遠不會收到的巢狀步驟；模型只看到 `run_code` 呼叫與它的一個結果。上限與錯誤請見 [agent-tools.md](./agent-tools.md#run_code-與工具搜尋)。
- **平行工具。** 同一則回覆中彼此獨立的呼叫會一起執行（`asyncio.gather` 加上 semaphore）。執行期預設一次 6 個（`max_parallel_tools`，1 到 24，位於 `agent_config`），也可以關閉平行模式。無論完成順序為何，結果的保存與 `tool_end` 事件都依模型呼叫的順序。
- **唯一的上下文上限。** 壓縮門檻（帳號自己的值，否則為 `agent_config` 預設的 75,000 tokens）是唯一的上下文上限。當對話紀錄超過它的某個觸發百分比時，會請代理自己寫交接筆記；見 [memory-and-context.md](./memory-and-context.md)。
- **工具結果上限。** 單一工具結果最多只能把門檻的四分之一放進上下文，且不少於 4,000 字元；同一批平行呼叫平均分攤這份額度（各自至少 4,000）。較長的結果會被截斷並附上明顯的 `<truncated>` 標記。模型透過每次呼叫尾端的 `<agent_status>` 區塊得知這些上限（上限、被隱藏的工具，以及上下文預算數字），此區塊絕不會進入快取的前綴。
- **被隱藏的工具。** 本次執行無法使用的工具（沒有網路提供者、網路開關關閉或額度用完、沒有 MCP 伺服器）不會被提供，狀態區塊會說明原因，因此模型不會假裝用過它。
- **重試與復原。** 暫時性的提供者錯誤（限流、過載、5xx、逾時、網路）最多重試 3 次，每次間隔一秒，並遵守最多 5 秒的 `Retry-After`。上下文長度被拒絕，或輸出上限且沒有答案，會對該步驟觸發一次壓縮復原。被截斷的工具呼叫重試一次；被截斷的答案會續寫一次並標示為 `continued`。餘額、認證、權限、找不到模型與無效請求的錯誤不重試。每個提供者字串在儲存或送到瀏覽器之前都會先遮蔽敏感內容。
- **升級（escalation）。** 啟用 `model_escalation_enabled`（預設開啟）時，一次執行最多可以**一次**升級到同一端點上同一模型系列的下一個目錄層級，但僅限迴圈卡住時：連續三次工具引數無效、無法使用的補全，或拒絕回答。上下文視窗被拒絕、輸出上限、5xx、逾時、認證或餘額失敗都不會升級。目錄中不認識的模型永遠不升級。

### 開啟對話

聊天頁面以一個請求開啟對話：`GET /api/v1/agent/conversations/{id}/view`（`getAgentConversationView`，可選的 `limit` 指定項目頁大小，預設 50）。各欄位與單一資源端點的回應完全相同：`conversation`（`GET /conversations/{id}`，含最新一頁項目的詳細資料）、`active_run`（`GET .../active-run`）、`pending_approvals` 與 `expired_approvals`（`GET .../approvals?status=pending` 與 `?status=expired`，後者是被排程較新的執行設為過期的核准），以及 `web_sources`（`GET .../web-sources`）。服務在同一個帳號範圍的讀取交易中組合這些端點所用的同一批讀取；其他帳號的對話回應 `404 agent_conversation_not_found`。頁面用回應填入各個資源的快取，單一資源端點則保留給針對性的重新整理：一個輪次之後、一次核准之後，以及閒置時對執行中工作的輪詢。瀏覽器剛建立的對話已知是空的，所以它的頁面在送出第一則訊息前不讀取任何東西：對話一建立，訊息請求就立刻送出，而在建立對話的期間，使用者的訊息已經顯示出來。

### 串流（SSE）或 JSON

`messages` 與 `retry` 端點預設回傳 `text/event-stream`；若請求帶有 `Accept: application/json`，用戶端則取得完成後的結果。事件：`run_start`、`message_start`、`message_delta`、`reasoning_delta`、`tool_call_delta`、`message_end`、`tool_start`、`tool_end`、`approval_required`、`step_retry`、`run_end`、`error`（壓縮回合另有 `compaction_start`、`compaction_progress` 與 `compaction_end`；見[記憶與對話上下文](memory-and-context.md#46-看著壓縮進行)）。助理的 delta 只用於傳輸：助理項目在 `message_end` 才存入。`reasoning_delta` 在提供者回傳思考文字時承載該文字；它只供顯示，以有上限的長度存在 `data`，絕不會送回給提供者。`tool_call_delta`（`call_index`、`name`、`arguments_delta`）在模型撰寫工具呼叫時串流其參數的一段原始 JSON 片段，所有提供者皆然（OpenAI 格式的 `tool_calls` delta、Anthropic 的 `input_json_delta`、Gemini Interactions 的 `arguments_delta`）；聊天用它在 `run_code` 程式撰寫時即顯示出來。`call_index` 與該呼叫其後的 `parallel_index` 相同，`name` 在呼叫的第一段片段上抵達，同一索引的片段串接起來就是參數。它只供顯示且永不儲存；呼叫只以完整且經過驗證的參數執行，`discarded: true` 的 `step_retry` 會捨棄它。每個提供者用戶端都把文字、推理與參數片段回報給同一個串流監聽者（觀察者模式）；片段算是已串流的輸出，因此出現片段後，插槽的備援端點就不再接手。回應會停用代理伺服器的緩衝。

### 中斷執行的復原

迴圈從不持有請求的資料庫 session；每次附加與每次工具呼叫都開短暫的 session，因此一次執行是持久的紀錄，而不是記憶體裡的聊天陣列。啟動時，過時的 `running` 執行會被標為 `interrupted` 失敗。`waiting` 的執行只有在存在有效的待處理核准時才能熬過重啟；否則會以 `approval_orphaned` 失敗，已結束的執行或已刪除對話上的待處理核准會被設為過期。

### 每個帳號的模型端點

帳號指定的是 AI **端點**，而不是模型。`app_user` 存六個欄位：主要、輔助、排程，以及各自的備援，各是一個 `chat_provider_config` 列 id。端點列擁有模型、推理強度與（加密的）金鑰；編輯端點會改變所有指派到它的帳號。解析依精確的列 id 進行，沒有隱藏的全域後備。唯一的後備是該欄位明確指定的備援，`FallbackTextGenerator` 會在串流輸出開始前遇到逾時、傳輸錯誤、非 2xx 狀態或格式錯誤的回應時立即切換過去（上下文視窗或輸出上限的錯誤則不切換）。空的輔助或排程欄位會繼承主要端點（繼承期間，空的備援會繼承主要備援）。對話也可以用建立或 PATCH 時的 `chat_endpoint_id`（排程則設在排程上，供它的對話使用）選擇一個**可選**端點（插槽已指定的端點，或 root 列在 `account_chat_endpoint_grant` 的端點）；不可選的端點會回應 `422 endpoint_not_selectable`。每個對話的解析順序：所選端點（可選且可用時），否則為排程插槽（當有排程擁有該對話時），否則為主要端點。這個選擇只取代端點，插槽的備援仍在，分支會保留選擇，被撤銷或不可用的選擇會靜默退回插槽。查詢以對話為索引，所以核准後恢復或重試時使用的端點與 worker 相同。步驟的標籤會顯示實際回應的端點所屬的供應商。指派與端點管理請見 [features.md](./features.md) 與 `backend/README.md`。

## 喚醒與無頭執行

一般的執行活在瀏覽器的請求裡：答案透過一條 SSE 連線串流。有些工作會在很久之後才結束，例如 `download_url` 的下載。**喚醒（wake-up）** 讓 agent 在那項工作結束時自行繼續對話，方式是由 worker 執行、沒有瀏覽器連著的**無頭執行（headless run）**。

### 喚醒如何發生

1. `download_url` 排入下載後立刻返回；下載會記住是哪一次執行要求的（`origin_run_id`）。工具結果會告訴模型：下載結束時會喚醒它，所以不需要輪詢。
2. 下載到達終止狀態（`ready` 只會在它的匯入工作完成之後，檔案才可搜尋；或 `failed`；或 `canceled`）時，資料庫觸發器會在同一個交易中記錄一筆 `agent_wakeup` 資料列。重複的狀態轉換不會插入任何東西（`UNIQUE (user_id, wakeup_key)`）。
3. worker 的**調度器**（[背景作業](./background-work.md#413-agent-喚醒與無頭執行)）取得該資料列並投遞。它會先在**屏障**處等待，直到同一次執行啟動的所有下載都結束，所以同一次執行的下載會一起、只投遞一次。TTL（下載的總逾時加上 `APSOR_AGENT_WAKEUP_BARRIER_MARGIN_SECONDS`）會結束等待：已完成的照常投遞，其餘標為 `timed_out`。
4. 接著它會**在對話有進行中的執行時等待**，不論是哪一種（每隔 `APSOR_AGENT_WAKEUP_RETRY_SECONDS` 重試，絕不空轉）。如果你在工作開始之後寫了訊息，該次投遞會標為 `merged`，並告訴 agent 你已經寫了新的訊息。
5. 然後檢查帳號的聊天額度（見下）。否則它會附加一筆通知項目，並以 `origin = wakeup` 啟動一個無頭執行。

通知是一筆新的 `pi.user` 項目，與其他項目一樣只附加；先前的上下文絕不改寫。它的 `model` 是提供者看到的 `<background_work_finished>` 區塊，每個下載一個 `<background_task_result>`（狀態、檔案 `ref`、路徑、大小，或錯誤），外加一行可信的指示：如果原本的請求還有剩下的部分就繼續，否則停止。它的 `data.wakeup` 標示這是通知而不是你寫的內容，所以聊天會顯示分隔列（「背景工作完成，館員繼續處理」）而不是訊息氣泡，「最後一則真正的使用者訊息」的規則也會忽略它。

### 無頭執行

無頭執行是 `headless = true` 的一般 `agent_run`。worker 的執行器只領取它一次，在任何 HTTP 請求之外建立該帳號的 agent，並驅動與瀏覽器輪次相同的迴圈：相同的工具、核准、用量額度、MCP、壓縮與只附加的對話紀錄。agent 以平常的方式停止，也就是不呼叫工具直接回覆；它也可以啟動新的背景工作，再次喚醒自己。

- **附加（attach）。** 執行期間，聊天頁面用 `GET /api/v1/agent/conversations/{id}/runs/{run_id}/events`（SSE）附加到它。第一個訊框是 `snapshot`（該執行、它到目前為止附加的項目、待處理的核准）；接著是即時事件（名稱與訊息輪次相同）、每 15 秒一次的 `: keepalive` 註解，最後是 `run_end`。執行器以盡力而為的方式把事件發佈到每個執行一個的 Valkey 頻道；重新連線會得到新的快照。若即時頻道無法使用，串流會送出 `live_unavailable`，頁面改為輪詢項目與 `GET /api/v1/agent/conversations/{id}/active-run`。對話的詳細資料也帶有 `active_run`。
- **停止。** 一般的停止按鈕呼叫 `POST /api/v1/agent/conversations/{id}/runs/{run_id}/cancel`。它會設定 `abort_requested`；執行器大約每秒檢查一次，並把執行結算為 `cancelled`。取消 `waiting` 的執行會立即生效，並使其核准過期。取消已結束的執行不會改變任何東西。
- **未讀。** 無頭執行結算或附加喚醒通知時，對話會得到 `background_activity_at`；你開啟它時則更新 `seen_at`（`POST /api/v1/agent/conversations/{id}/seen`）。活動比你上次看到的時間新時 `unread` 為 true，對話清單會顯示標記。

### 自動接續的限制

自動接續沒有次數上限：agent 會持續搜尋與下載，直到達成目標。限制來自帳號的聊天額度、背景執行上的停止按鈕，以及下載的大小與逾時限制。

用完聊天額度的帳號會得到原因為 `wakeup_failed`（`usage_limit_exceeded`）的 `ui.notice`，該喚醒變成 `failed`，不會啟動執行。

### 核准與 worker 遺失

- **核准。** 需要核准的無頭執行與瀏覽器執行一樣暫停：變成 `waiting`，附加串流以 `run_end` `waiting` 結束，核准卡片出現在聊天中。既有的核准與拒絕端點會把它當作一般綁定請求的執行繼續（`headless` 變為 `false`，`origin` 仍是 `wakeup`），並透過該請求串流，所以核准對喚醒沒有任何特殊之處。
- **Worker 遺失。** 執行器每隔幾秒更新一次租約（`APSOR_AGENT_HEADLESS_LEASE_SECONDS`），並以嘗試權杖防護。若 worker 當掉，租約會到期，該執行會以 `interrupted` 失敗，與任何中斷的執行規則相同。無頭執行絕不會重跑，因為某個步驟可能只做到一半。此時喚醒本身已經是 `delivered`；請傳送訊息或使用重試來繼續。
- **關閉。** 設定 `APSOR_AGENT_WAKEUP_ENABLED=false` 時，`download_url` 不記錄喚醒意願、不寫入喚醒資料列、也不執行調度器；工具結果不再承諾會被喚醒。

## 每日排程

**排程（schedule）** 是一項常駐指示，代理會在設定的時間自行執行，例如「每個工作日 08:00 摘要新郵件」。排程位於**排程**頁面（`/api/v1/agent/schedules`）；每個帳號最多保留 50 個。指示的長度上限是 root 的代理設定 `schedule_instruction_max_chars`（預設 10,000，最多 100,000；[設定](./configuration.md#agent-排程)）；調低它不會影響既有的排程，它會繼續完整觸發。排程透過相同的喚醒路徑以完整的工具組啟動代理：一筆通知項目與一個無頭執行。

### 排程何時觸發

只提供週期預設，絕不使用 cron 語法：`daily`（一個時間）、`weekdays`（週一至週五，一個時間）、`weekly`（一或多個星期幾與一個時間），`interval`（每 N 分鐘，至少 5、最多 1,440，從排程建立或上次修改時間設定時起算），以及 `once`（在某個當地日期與時間執行一次）。單次排程只有在日期與時間尚未到來時才能以開啟狀態儲存；執行後它會自動關閉，並連同對話與紀錄留在頁面上，選擇之後的日期即可再次開啟。每個排程儲存一個 IANA `time_zone`，它的時間是該時區的當地時間：日光節約時間切換時被跳過的時間會往後移動相同的間隔（春季調快那晚的 02:30 會在 03:30 觸發），重複出現的時間只觸發一次。

- **恰好一次。** worker 的排程調度器以 `FOR UPDATE SKIP LOCKED` 與受防護的租約領取到期的排程，並在同一個交易中附加通知、建立執行，以及推進 `next_run_at`。
- **錯過的觸發會合併。** 若 worker 曾停止，排程會為所有錯過的時間只觸發一次（`merged_count`），`next_run_at` 則跳到現在之後的下一個時間。
- **每個排程一個對話。** 第一次觸發會建立一個以排程名稱為標題的對話；之後每次觸發都附加到它，重新命名排程也會重新命名對話。若你刪除該對話，下一次觸發會開始新的對話。刪除排程會保留對話。
- **仍在進行的執行。** 對話的執行為 `running` 時，觸發會等待（每次 `APSOR_AGENT_SCHEDULE_RETRY_SECONDS`），然後觸發一次；時間表不會移動。正在 `waiting` 核准的執行會結算為 `cancelled`，其核准以原因 `newer_run` 過期：新的觸發優先。
- **立即執行**會在 worker 看到時讓排程觸發一次，即使排程已暫停也一樣，而且絕不移動下一次的定期執行。
- **未讀。** 每次觸發都會把對話標為未讀，即使代理沒有發現任何新東西；沒有靜默模式。
- **聊天額度。** 用完聊天額度的帳號會得到一則可見的 `ui.notice`（原因 `schedule_failed`、`usage_limit_exceeded`），且不會啟動執行。停用帳號的排程不會觸發；刪除帳號會一併刪除它們。
- 代理也能在任何對話中以 `manage_schedule` 管理排程（[見下文](#代理管理排程)）。

通知是一筆新的 `pi.user` 項目，與其他項目一樣只附加。它的 `model` 是一個嚴格的 `<scheduled_task name=... scheduled_for=... time_zone=...>` 區塊，內含（已跳脫的）指示，外加一行可信的指示：現在就執行任務，即使沒有任何變化也要回覆結果。它的時間上下文使用排程的時區。它的 `data.schedule`（`schedule_id`、`name`、`scheduled_for`、`time_zone`、`manual`、`merged_count`、`expired_run_id`、`expired_approval_ids`）標示這不是你寫的內容，所以聊天會顯示分隔列而不是訊息氣泡，每條「最後一則真正的使用者訊息」規則也會忽略它，與 `data.wakeup` 相同。

### 排程執行中的核准

預設情況下，所有核准規則都照常適用：需要決定的排程執行會帶著卡片等待。每個排程可逐一動作選擇開放，改變這點：**`auto_approve`**，一份清單，列出平常會詢問的五個 Google 動作（`gmail_send`、`gmail_trash`、`calendar_create_event`、`calendar_update_event`、`calendar_delete_event`）中的各項，預設為空。在該排程啟動的執行中（`origin = schedule`，帶有它的 `schedule_id`），以及你在該排程所擁有的對話中打字啟動的執行中（擁有者 2026-12-26 的決定），清單列出的動作不經卡片直接執行；其他動作仍會詢問。排程頁面在風險警告下方以每個動作一個核取方塊設定它們；代理只能請求它們（[見下文](#代理管理排程)）。後端依據執行列與排程列決定，絕不依據模型的引數；喚醒與其他所有對話仍會詢問，排程已被刪除的執行也一樣（已刪除的排程不授予任何權限）。每個這類呼叫儲存的結果都帶有 `auto_approved: "schedule"`，讓對話紀錄顯示它未經詢問就執行。其他核准（檔案庫修改、`save_memory`、MCP）不受影響。

刪除排程會讓其等待中執行的待處理核准以原因 `schedule_deleted` 過期。過期的核准帶有 `expired_reason`（`newer_run` 或 `schedule_deleted`），讓卡片能說明原因。

### 代理管理排程

`manage_schedule` 工具（[參考](./agent-tools.md#manage_schedule)）以 id 列出、讀取、建立、修改、暫停、恢復與刪除帳號的排程，使用與 `/api/v1/agent/schedules` 相同的 `AgentScheduleService` 與 schema，因此預設、時區、限制與每個帳號 50 個的上限都完全相同。沒有 `time_zone` 的新排程會採用本輪訊息上儲存的瀏覽器時區（`data.client_timezone`），否則採用 `APSOR_TIMEZONE`。結果會顯示每個排程的 id、名稱、白話的時間表、時區、狀態，以及以其自身時區表示的下一次執行，並附上它的 `/schedules/<id>` 位址。有兩條規則：

- **模型絕不授予郵件與日曆動作。** 工具沒有 `auto_approve` 引數。`request_mail_calendar_writes: true` 會讓整個建立或修改等待一張核准卡片：卡片顯示排程將呈現的樣子（修改會把每個變更的欄位以修改前與修改後並列）以及預先勾選的五個動作。使用者取消勾選不想要的動作，並核准一次；後端以恰好被勾選的動作套用排程，這些動作以 `grants` 放在 `POST /api/v1/agent/approvals/{id}/approve` 的請求本文中送出，且只有這種核准接受它（否則為 `400 invalid_request`）。拒絕則什麼都不套用（`schedule_request_rejected`）。`request_mail_calendar_writes: false` 會一次清除所有動作，不需卡片。
- **排程自己的執行只能列出與讀取。** 在 `origin = 'schedule'` 的執行中（依執行列判斷），`create`、`update` 與 `delete` 會以 `agent_schedule_run_write_error` 失敗且不做任何修改，因此排程永遠無法自行建立或修改排程。

其他呼叫都會立即執行，不需卡片。執行過這個工具的聊天會重新整理排程頁面。

## 工具目錄

代理透過 `run_code` 取得這些工具（目錄位於 `backend/app/module/agent/domain/tool_catalog.py`）。每個一行；參數、結果與錯誤碼請見 [agent-tools.md](./agent-tools.md)。

**讀取檔案庫**

- `search_knowledge` - 對檔案、記憶、摘要與過去對話片段做向量優先的混合搜尋（語意，再以關鍵字重新排序）；`scope="self"` 搜尋代理自己的記憶。
- `read_path` - 列出一個檔案庫資料夾；每個項目都顯示 id。
- `read_file` - 以 `file_id` 讀取一個檔案：chunk 視窗、`grep`、頁碼、`show_user_file`（檢視卡片），以及 `read_image`（附上圖片；見 [SVG 渲染](#read_image-的-svg-渲染)）。
- `read_timeline` - 依時間範圍讀取記憶與檔案事件。
- `read_memory` - 依編號開啟一則記憶，或以卡片顯示（`show_user_memory`）。
- `read_summary` - 依 id 開啟一整份定期摘要（壓縮檢視）。
- `history_message` - 讀取或 grep 先前的對話訊息。

**寫入與整理**（三個由開關控制的工具見[核准](#核准與館員權限)）

- `save_memory` - 寫入記憶，或讓記憶退場。`subject="agent"` 是代理自己的記憶（不需核准）；`subject="user"` 寫入個人的檔案庫，預設需要核准。
- `text_edit` - 編輯或建立純文字檔。
- `move_file_directory` - 移動或重新命名檔案或資料夾子樹。
- `trash` - 把檔案或資料夾放進紙簍，並可列出、搜尋與還原。它永遠無法永久刪除或清空紙簍。
- `manage_schedule` - 以 id 列出、建立、修改與刪除使用者的[排程](#代理管理排程)；請求郵件與日曆權限時會等待一張核准卡片。

**計算與呈現**

- `calculate` - 精確的算術（運算式最多 2,000 字元）。
- `render_plot` - 對話中的 Plotly 圖表，點數、位元組與節點數皆有上限。
- `companion_action` - 螢幕上伙伴的一個可見動作；不讀也不寫任何資料。

**檔案庫之外**

- `web_search`、`web_fetch` - 公開網路研究，需已設定提供者且帳號允許。
- `mcp` - 帳號所連接的遠端 MCP 伺服器上的工具。

已退役的名稱（`present_resource`、`recall_my_memories`、`mcp_tools`、`mcp_call`，以及先前的提供者工具 `search_tools`、`get_tools` 與 `call_tool`）不再提供給任何人，但對它們的呼叫仍會執行，因此舊歷史與待處理的核准繼續有效。

## 檔案定址

每個對單一既有檔案動作的工具都使用它的 `file_id`：`read_file(file_id)`、`text_edit(file_id)`、`trash` delete（`file_id`），以及 `move_file_directory(from_file_id)`。id 是模型從列表中複製的數字，絕不是猜的。

- **列表以 id 稱呼項目。** `read_path`、`search_knowledge` 的來源、`read_file`、`read_timeline` 的檔案事件、`trash` 列表與移動結果，檔案一律印成 `ref="file:<id> <path>"`，資料夾則是 `ref="folder:<id> <path>"`。
- **路徑只用來建立。** `text_edit` 只在建立新檔案（`old_str` 為空）時使用 `path`；缺少的資料夾會遞迴建立。已有檔案的 `path` 會被拒絕並附上該檔案的 id（`text_edit_path_exists_error`）。`trash` 只在資料夾時使用 `path`；指向檔案的路徑會被拒絕並附上它的 id（`trash_path_is_file_error`）。
- **過期的版本 id 會被拒絕。** 編輯檔案會存成帶新 id 的新版本，並保留舊版本。使用較舊版本的 id 會被 `file_version_replaced_error` 拒絕，並指出目前的 id（`FileService.require_current_file` 沿著 `supersedes_file_id` 找到它）。在 id 解析之後才被移動的檔案會被追蹤到新位置。
- **預留 id。** 代理剛寫入的文字檔由背景工作建立索引。該工作會預留它將發布的 `file.id`（`file_ingest_job.target_file_id`），因此 `text_edit` 能立刻回傳新 id，`read_file` 也能馬上讀取（`indexed="false"`，當場以索引之後會存的編號切成 chunk）。若工作失敗，該 id 會回應 `file_not_found`。
- **`text_edit` 的比對錯誤只定位，不代寫。** `old_str` 必須在檔案中恰好出現一次。若比對到多處或找不到，錯誤會提供**指向原始文字的字元位移**與周圍文字，以及忽略空白差異的比對或最相近的視窗。它絕不會替模型編造 `old_str`。對純文字檔，`read_file` 回傳原樣儲存的文字（`verbatim="true"`，在 CDATA 內不轉義），因此複製的文字可直接當作 `old_str`。檔案最多 `TEXT_EDIT_MAX_BYTES` 位元組的 UTF-8；二進位檔案不能編輯。

## 核准與館員權限

### 核准流程

當呼叫需要人來決定時，後端會建立一筆 `agent_approval` 列（`status`：`pending`、`approved`、`rejected`、`expired`；帶有驗證過的 `arguments`、安全的 `preview` 卡片，以及繼續迴圈所需的 `resume_state`），把執行改為 `waiting`，送出 `approval_required` 事件，並以 `run_end {status: "waiting"}` 結束串流。此時還沒有任何工具結果。

- **核准**（`POST /api/v1/agent/approvals/{id}/approve`）只認領該列一次，以後端授權執行呼叫，附加真實結果，並在下一個模型步驟恢復迴圈。
- **拒絕**會附加拒絕結果（`memory_rejected`、`declined_by_user`、`mcp_call_rejected`、`google_action_rejected`、`schedule_request_rejected`），不做任何修改就恢復；模型會看到被拒絕並繼續。
- 核准依最早者優先處理（`409 agent_approval_out_of_order`）；重複、已過期或孤立的處理回應 `409 agent_approval_not_pending`。
- **過期的核准。** 每個檔案修改預覽都帶有 `fingerprint`，記錄試跑時看到的狀態。核准時，後端在執行前於同一交易中重新計算；若期間檔案或目錄樹已改變，呼叫會以 `approval_stale` 被拒絕，且不寫入任何東西。

哪些呼叫會詢問：

| 呼叫 | 何時詢問 |
|---|---|
| `save_memory`，`subject="user"` | `save_memory_requires_approval` 開啟時（預設） |
| `save_memory`，`subject="agent"` | 從不 |
| `text_edit` | 帳號的 `ask_before_write` 開啟 |
| `move_file_directory` | `ask_before_move` 開啟，或這次移動會改變誰能看到已分享的檔案（一律詢問） |
| `trash` 的 `delete` / `restore` | `ask_before_trash` 開啟（`list` 與 `search` 從不詢問） |
| `mcp` 呼叫 | MCP 資料庫未把該工具設為 Allow |
| `gmail_send`、`gmail_trash`、`calendar_create_event`、`calendar_update_event`、`calendar_delete_event` | 一律詢問，除非是由 `auto_approve` 列出該動作的排程所啟動的執行（[每日排程](#排程執行中的核准)） |
| `contacts_create`、`contacts_update`、`contacts_delete` | 一律詢問，在每一次執行中都是（排程永遠無法授予它們） |
| `manage_schedule` | 只在 `request_mail_calendar_writes: true` 時（整個請求一張卡片；使用者勾選要授予的動作） |

**在 `run_code` 之內。** 程式中需要核准的呼叫會暫停整個程式。它的直譯器傾印儲存在核准列上（`sandbox_snapshot`，僅擁有者，核准被處理或過期時清除），卡片會以平常的預覽顯示該巢狀呼叫。核准時會執行該呼叫，並帶著結果在新的沙箱中還原程式；拒絕時會在程式內以平常的拒絕文字引發 `PermissionError`。接著程式繼續執行，直到結束（這會儲存它的 `run_code` 結果），或在另一個呼叫上暫停（該呼叫會在同一處成為下一個核准）。暫停能撐過重新啟動。

在為檔案修改建立核准列之前，呼叫會先試跑（會回滾的 SAVEPOINT）。會失敗的呼叫會直接回傳它的錯誤，不會向你詢問。

### 館員權限開關

`librarian_access` 中的三個個人開關（`GET`/`PUT /api/v1/agent/librarian-access`，僅限擁有者）：`ask_before_write`、`ask_before_move`、`ask_before_trash`。每個開關在**詢問本人**（上述核准流程）與**自動**之間選擇。預設（包括沒有列時）是自動。**館員永遠能做這三件事**：工具一律會提供，開關只決定是否先問你。紙簍的任何操作都不是不可逆的，所以 trash 除非你開啟它的開關，否則不需核准。若讀取開關失敗，後端會詢問。

### 移動與誰能看到檔案

會改變存取權的移動一律詢問，不論開關如何。`FileMoveService` 規劃移動並回報 `access_gained` 與 `access_lost`（來源或目的地周圍資料夾分享的接收者顯示名稱）。沒有任何東西被複製：檔案 id、版本、chunk 與檔案分享都保持附著；資料夾分享的路徑透過觸發器跟隨；合併掉已分享的資料夾會被拒絕。

移動的安全措施：

- 每個拒絕都有穩定的代碼，並發生在任何列被改變之前（`move_root`、`move_same_path`、`move_into_itself`、`move_onto_ancestor`、`move_destination_is_file`、`move_destination_is_folder`、`move_extension_change`、`move_name_taken`（附所有衝突）、`move_source_missing`、`move_shared_folder_merge`、`move_too_large`）。
- **每帳號的目錄樹鎖。** 移動在碰任何列之前，會先以獨佔方式取得擁有者的檔案樹 advisory lock（整個交易期間持有的 PostgreSQL 鎖）；每次上傳、重試與重建索引則以共享方式持有它。若未能及時取得，結果是 `move_busy`。
- **發布柵欄（publish fence）。** 當有已排隊或執行中的匯入工作正在寫入被移動的檔案、來源子樹或目的地時，移動會被拒絕（`move_busy`）。上傳與文字工作在排入佇列時記錄當時的現行檔案（`base_file_id`），若發布前該路徑已換成另一個現行檔案，則以 `ingest_target_changed` 失敗。
- 已核准的移動會在樹鎖之下、鎖定預覽所讀取的列之前，重新檢查它的 fingerprint。

## 工具版本與系統提示詞

### 工具永遠是最新的

`TOOLS_VERSION` 是 `archive-tools-v38`。**沒有針對各對話的工具閘控**：每個送出的請求都能搜尋完整的目前工具集，不論對話是在哪個版本建立的。儲存的 `pi.system` 項目與每個已存的呼叫與結果都原樣重播（上下文必須只增不改，提供者的前綴快取，即 KV cache，才會持續有效；見 [memory-and-context.md](./memory-and-context.md)）。對舊對話而言，快取的前綴只會改變一次，之後維持只增不改。已退役的舊呼叫重播仍然有效。

### 提示詞版本與指引更新

`PROMPT_VERSION` 是 `archive-agent-v36`。新對話會凍結一個 `pi.system` 項目，依序包含：root 可編輯的段落（`system_prompt_section`：Identity、Instructions、Examples、Context protocol）、由程式碼定義的 `<agent_status>` 指南、有內容時的帳號個人資料卡，以及最後的伙伴角色段落。編輯段落只影響新對話。若對話已有館員發言，且記錄的指引版本比 `PROMPT_VERSION` 舊，它會在下一則訊息後以 `guidance_refresh` 區塊附上一次目前的角色與規則；凍結的系統項目本身絕不會被改寫。

預設的 Instructions 包含一行可選的**日記**：代理可以在自己的筆記資料夾（`diary/YYYY-MM-DD.md`）寫日記，當天寫、保持原始與未結論：記憶存放結論，日記存放它當時還不知道的事。

從 `archive-agent-v36` 起，預設的 Instructions 以一條規則開頭：每個新任務，代理都先在 `run_code` 中呼叫 `search_tools`，因為對方很可能期待用某個工具完成目標。同一版本在不刪除任何規則的前提下精簡了四個預設段落、`<agent_status>` 指南與館員角色規則：重複的敘述合併（每個上下文標記，例如 `<compaction>` 或 `<current_time>`，只在 Instructions 說明一次；Context protocol 保留格式說明），用字也更精簡。預設系統訊息從約 11,900 字元縮短到約 9,400 字元（約 2,600 降到 2,100 個 DeepSeek token）。遷移 `c4d7e2a9f1b3` 只在已儲存段落的內容仍等於較早的預設文字（v35 的預設，或從零開始遷移的資料庫所持有的 Instructions 與 Context protocol 文字）時才替換，因此 root 編輯過或改名的段落保持不變；降級會把持有新文字的列還原為 v35 的預設。角色規則是伙伴範本，因此伙伴種子程式會在下次啟動時更新未編輯的副本，並將已編輯的副本標記為待檢視。既有對話保留其凍結的提示詞；有館員的對話會透過指引更新收到一次新的角色規則。

## `read_image` 的 SVG 渲染

SVG 是文字，所以 `read_file` 原樣回傳它的原始碼。加上 `read_image=true` 時，它還會把圖畫以圖片附上，讓模型檢查它的樣子。由於 SVG 可能參照外部檔案、腳本與巨大的圖，渲染是在沙盒中進行：

- 它以獨立的子行程，用 `resvg` 渲染檔案的**原始位元組**（絕不是 chunk 文字），長邊最多 1,568 px（小圖會放大到 768 px，最多 4 倍），白色背景。
- 外部參照（`href`）會被移除並計入 `skipped_external`；不會抓取任何東西。
- 套用大小限制（超過 1.5 MB 的輸入與結果不快取；超過圖片位元組上限的 PNG 會重新編碼為 JPEG）。渲染器只有一個名額；等待超過 15 秒會得到 `busy`。
- 結果附帶 `<render_note>`，內含狀態（`ok`、附行列的 `parse_error`、`render_error`、`timeout`、`too_large_input`、`busy`）、尺寸、`skipped_external`、`unsupported` 元素、圖片是否 `blank`，以及 `cached`。它與瀏覽器略有差異（沒有 CSS 動畫、部分濾鏡）。
- 成功的渲染在 Valkey 快取**一小時**（另有記憶體後備），失敗十分鐘，`busy` 不快取。快取鍵包含渲染版本、使用者 id、檔案 id 與內容雜湊，重播時會先重新檢查所有權。渲染在任何資料庫 session 之外進行。
- 沒有視覺能力的模型只得到文字與一則說明，沒有圖片。失敗絕不會讓工具失敗。

## 網路研究與 MCP 伺服器

### 網路研究

`web_search` 與 `web_fetch` 使用由 root 設定的提供者。只有在提供者存在且帳號額度允許時才會提供。搜尋結果是有上限的摘錄，結尾附有 `<search_hint>`；`web_fetch` 一次回傳公開網址的一頁（最多 12,000 字元），附 `page`/`total_pages`/`has_more`。每個結果都有短 id `w1`、`w2`……，存在 `agent_web_source`，以 `[web:wN]` 引用；網路 id 絕不是檔案庫引用。提示詞要求模型絕不把檔案庫的私密內容放進查詢或網址。

### MCP 伺服器

MCP（Model Context Protocol）讓帳號連接它自己選擇的遠端工具伺服器。它們是每帳號的（`mcp_server`、`mcp_server_tool`），在列級安全（RLS）下僅限擁有者，只支援遠端 Streamable HTTP：**沒有 stdio、沒有本機指令、不安裝套件**，不跟隨重新導向，並在 DNS 解析時檢查位址（家用網路主機需要由 root 管理的 `mcp_lan_host` 允許清單）。標頭憑證以提供者金鑰的密碼器加密，只以標頭名稱與提示的形式回傳。

- 工具只有在它已核准的定義雜湊與伺服器目前的定義相符時才能使用；新的或變動的工具會在 MCP 資料庫等待本人核准。
- 每個工具是 **Allow**（立即執行）、**Ask**（核准流程顯示完整引數）或 **Off**。列出工具從不詢問。
- 結果以 `<mcp_result trust="untrusted">` 回來：是資料，不是指令也不是檔案庫證據；圖片、音訊與二進位內容會被省略，資源連結只列出但絕不抓取，伺服器自己的 `instructions` 絕不會到達模型。

## 詞彙表

- **工具呼叫 / 工具結果**：模型要求執行某個具名函式，以及後端的回應。
- **SSE（server-sent events）**：透過 HTTP 的單向事件串流，用來邊寫邊顯示答案。
- **KV cache**：提供者對已處理過的提示詞前綴的快取；只有在先前的上下文從不改變時才有用。
- **Advisory lock**：程式碼以名稱取得、用來協調工作的 PostgreSQL 鎖，這裡指每帳號的檔案樹鎖。
- **RLS（列級安全）**：把每個查詢限制在已登入帳號的列上的 PostgreSQL 規則。
- **Fingerprint**：試跑時所見狀態的雜湊，用來在已核准的寫入前偵測變動。
- **端點（endpoint）**：帳號被指派到的具名模型連線（模型、強度、金鑰）。
