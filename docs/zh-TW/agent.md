# 檔案庫代理

代理（agent）是 Apsor Archive 中你直接對話的部分。你輸入問題或請求，語言模型會閱讀它，到你的檔案庫查找資料（若你允許，也會上網查），然後寫出回答。它也能做出修改，例如編輯文字檔或移動資料夾，但只能透過一小組有名稱的工具，而且有風險的修改可以等待你核准。

本頁說明一輪對話如何執行、代理能做什麼、它如何稱呼檔案、核准如何運作，以及工具與提示詞版本如何處理。記憶與上下文壓縮請見 [memory-and-context.md](./memory-and-context.md)。每個工具的完整參數請見 [agent-tools.md](./agent-tools.md)；產品層級的功能列表請見 [features.md](./features.md)。

## 送出訊息後會發生什麼事

1. 你的訊息會被存成「只增不改」的對話紀錄中的新項目（紀錄中的內容永遠不會被修改或刪除）。
2. 後端組出模型的上下文：凍結的系統提示詞、工具清單、先前的項目，以及附上目前時間的新訊息。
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

- **平行工具。** 同一則回覆中彼此獨立的呼叫會一起執行（`asyncio.gather` 加上 semaphore）。執行期預設一次 6 個（`max_parallel_tools`，1 到 24，位於 `agent_config`），也可以關閉平行模式。無論完成順序為何，結果的保存與 `tool_end` 事件都依模型呼叫的順序。
- **唯一的上下文上限。** 壓縮門檻（帳號自己的值，否則為 `agent_config` 預設的 75,000 tokens）是唯一的上下文上限。當對話紀錄超過它的某個觸發百分比時，會請代理自己寫交接筆記；見 [memory-and-context.md](./memory-and-context.md)。
- **工具結果上限。** 單一工具結果最多只能把門檻的四分之一放進上下文，且不少於 4,000 字元；同一批平行呼叫平均分攤這份額度（各自至少 4,000）。較長的結果會被截斷並附上明顯的 `<truncated>` 標記。模型透過每次呼叫尾端的 `<agent_status>` 區塊得知這些上限（上限、被隱藏的工具，以及上下文預算數字），此區塊絕不會進入快取的前綴。
- **被隱藏的工具。** 本次執行無法使用的工具（沒有網路提供者、網路開關關閉或額度用完、沒有 MCP 伺服器）不會被提供，狀態區塊會說明原因，因此模型不會假裝用過它。
- **重試與復原。** 暫時性的提供者錯誤（限流、過載、5xx、逾時、網路）最多重試 3 次，每次間隔一秒，並遵守最多 5 秒的 `Retry-After`。上下文長度被拒絕，或輸出上限且沒有答案，會對該步驟觸發一次壓縮復原。被截斷的工具呼叫重試一次；被截斷的答案會續寫一次並標示為 `continued`。餘額、認證、權限、找不到模型與無效請求的錯誤不重試。每個提供者字串在儲存或送到瀏覽器之前都會先遮蔽敏感內容。
- **升級（escalation）。** 啟用 `model_escalation_enabled`（預設開啟）時，一次執行最多可以**一次**升級到同一端點上同一模型系列的下一個目錄層級，但僅限迴圈卡住時：連續三次工具引數無效、無法使用的補全，或拒絕回答。上下文視窗被拒絕、輸出上限、5xx、逾時、認證或餘額失敗都不會升級。目錄中不認識的模型永遠不升級。

### 串流（SSE）或 JSON

`messages` 與 `retry` 端點預設回傳 `text/event-stream`；若請求帶有 `Accept: application/json`，用戶端則取得完成後的結果。事件：`run_start`、`message_start`、`message_delta`、`reasoning_delta`、`message_end`、`tool_start`、`tool_end`、`approval_required`、`step_retry`、`run_end`、`error`（壓縮回合另有 `compaction_start`、`compaction_progress` 與 `compaction_end`；見[記憶與對話上下文](memory-and-context.md#46-看著壓縮進行)）。助理的 delta 只用於傳輸：助理項目在 `message_end` 才存入。`reasoning_delta` 在提供者回傳思考文字時承載該文字；它只供顯示，以有上限的長度存在 `data`，絕不會送回給提供者。回應會停用代理伺服器的緩衝。

### 中斷執行的復原

迴圈從不持有請求的資料庫 session；每次附加與每次工具呼叫都開短暫的 session，因此一次執行是持久的紀錄，而不是記憶體裡的聊天陣列。啟動時，過時的 `running` 執行會被標為 `interrupted` 失敗。`waiting` 的執行只有在存在有效的待處理核准時才能熬過重啟；否則會以 `approval_orphaned` 失敗，已結束的執行或已刪除對話上的待處理核准會被設為過期。

### 每個帳號的模型端點

帳號指定的是 AI **端點**，而不是模型。`app_user` 存四個欄位：主要、輔助、主要備援、輔助備援，各是一個 `chat_provider_config` 列 id。端點列擁有模型、推理強度與（加密的）金鑰；編輯端點會改變所有指派到它的帳號。解析依精確的列 id 進行，沒有隱藏的全域後備。唯一的後備是該欄位明確指定的備援，`FallbackTextGenerator` 會在串流輸出開始前遇到逾時、傳輸錯誤、非 2xx 狀態或格式錯誤的回應時立即切換過去（上下文視窗或輸出上限的錯誤則不切換）。空的輔助欄位會繼承主要端點。指派與端點管理請見 [features.md](./features.md) 與 `backend/README.md`。

## 工具目錄

代理被提供十七個工具（`backend/app/module/agent/domain/tool_catalog.py`）。每個一行；參數、結果與錯誤碼請見 [agent-tools.md](./agent-tools.md)。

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

**計算與呈現**

- `calculate` - 精確的算術（運算式最多 2,000 字元）。
- `render_plot` - 對話中的 Plotly 圖表，點數、位元組與節點數皆有上限。
- `companion_action` - 螢幕上伙伴的一個可見動作；不讀也不寫任何資料。

**檔案庫之外**

- `web_search`、`web_fetch` - 公開網路研究，需已設定提供者且帳號允許。
- `mcp` - 帳號所連接的遠端 MCP 伺服器上的工具。

已退役的名稱（`present_resource`、`recall_my_memories`、`mcp_tools`、`mcp_call`）不再提供給任何人，但對它們的呼叫仍會執行，因此舊歷史與待處理的核准繼續有效。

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
- **拒絕**會附加拒絕結果（`memory_rejected`、`declined_by_user`、`mcp_call_rejected`），不做任何修改就恢復；模型會看到被拒絕並繼續。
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

`TOOLS_VERSION` 是 `archive-tools-v38`。**沒有針對各對話的工具閘控**：每個送出的請求都提供完整的目前工具清單，不論對話是在哪個版本建立的。儲存的 `pi.system` 項目與每個已存的呼叫與結果都原樣重播（上下文必須只增不改，提供者的前綴快取，即 KV cache，才會持續有效；見 [memory-and-context.md](./memory-and-context.md)）。對舊對話而言，快取的前綴只會改變一次，之後維持只增不改。已退役的舊呼叫重播仍然有效。

### 提示詞版本與指引更新

`PROMPT_VERSION` 是 `archive-agent-v35`。新對話會凍結一個 `pi.system` 項目，依序包含：root 可編輯的段落（`system_prompt_section`：Identity、Instructions、Examples、Context protocol）、由程式碼定義的 `<agent_status>` 指南、有內容時的帳號個人資料卡，以及最後的伙伴角色段落。編輯段落只影響新對話。若對話已有館員發言，且記錄的指引版本比 `PROMPT_VERSION` 舊，它會在下一則訊息後以 `guidance_refresh` 區塊附上一次目前的角色與規則；凍結的系統項目本身絕不會被改寫。

預設的 Instructions 包含一行可選的**日記**：代理可以在自己的筆記資料夾（`diary/YYYY-MM-DD.md`）寫日記，當天寫、保持原始與未結論：記憶存放結論，日記存放它當時還不知道的事。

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
