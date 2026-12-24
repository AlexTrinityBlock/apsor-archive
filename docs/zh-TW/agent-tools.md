# Agent 工具參考

Archive agent 就是你與之對話的助理（或其中一位館員）。它本身只會寫文字。**工具（tool）** 是它查找資料、並在你允許時更動內容的方式：搜尋你的檔案庫、開啟檔案、儲存記憶、移動文件、瀏覽網路，或繪製圖表。本頁列出每一個工具、它接受什麼、回傳什麼，以及何時會先停下來詢問你。

關於 agent 的執行迴圈、核准、串流與版本機制，請見 [agent 指南](./agent.md)。本頁只做工具參考。

## 什麼是工具呼叫

1. 模型判斷自己需要某樣東西，便以名稱**請求**一個工具，並附上一個小型 JSON 引數物件（例如 `read_file` 搭配 `file_id: 10`）。
2. **伺服器執行**它。引數會先經過驗證；schema 不認得的引數會被拒絕，而不是被忽略。每次呼叫都在各自的短暫資料庫工作階段中、以你的身分（僅限你的帳號）執行，因此工具永遠看不到其他帳號的檔案庫。唯一的例外是唯讀檔案分享：`search_knowledge` 與 `read_file` 也能讀到其他帳號與你共用之檔案的目前文字，並標示 `shared="read-only"`，對方的其他任何內容都看不到。
3. **結果以文字回傳**，由模型閱讀。結果是小型的類 XML 文件（嚴格 XML：只有一個根元素、每個元素都有關閉、文字都已跳脫，XML 1.0 禁止的字元（例如控制字元）會換成 U+FFFD）。同一個結果也可能帶有只給聊天畫面用的額外資料（卡片、預覽、耗時）；這些額外資料絕不會顯示給模型。

每個結果會依由上下文上限推算出的字元預算裁切。被裁切的結果會以 `<truncated limit_chars=".." original_chars=".." />` 元素結尾，讓模型知道有文字被省略。

### 結果中事物的命名方式

- **檔案**一律寫成 `file:<id> <path>`，形式為 `ref="file:10 /Taxes/2024/return.pdf"`。資料夾為 `ref="folder:<id> <path>"`。每個作用於既有單一檔案的工具都接受該數字檔案 id，而不是路徑。路徑只用於建立新項目或指定整個資料夾。
- **引用標籤**是模型在答案中寫出、讓你能開啟來源的標記：`[file:10#2]`（檔案 10 的第 2 個 chunk）、`[memory:7]`、`[history:123]`（過去對話中的一則訊息）、`[web:w3]`（本次對話中看過的網頁）。網頁 id 絕不是檔案庫證據。agent 自己的記憶（scope `self`）沒有標籤，也絕不會被引用。
- **chunk** 是檔案文字中的一個段落（一份 30 頁的 PDF 約變成 40 個 chunk）。檔案的目前**版本**有自己的 id；儲存新版本會產生新的 id，並保留舊的。

### 哪些工具會更動你的檔案庫、哪些可能詢問你

更動檔案庫（File Library）的工具（`text_edit`、`download_url`、`move_file_directory`、`trash` 的 delete／restore）遵循你的**館員權限（Librarian access）**設定（三個個人開關：寫入前詢問、移動前詢問、收進紙簍前詢問）。預設為自動。開關開啟時，該呼叫會在聊天中暫停成一張核准卡片，預覽將會發生的確切內容；若你拒絕，不會有任何更動，且模型會被告知。無論如何這些工具一律會提供。若某次移動會改變透過共享資料夾能看到檔案的人，不論開關為何都一定會詢問。agent 能做的事沒有一項會永久抹除任何東西：刪除只是移到紙簍，只有你能永久刪除。

針對你的檔案庫的 `save_memory`、`mcp` 工具呼叫、Google 工具與 `manage_schedule` 有各自的核准規則（見各自章節）。

### 工具永遠是最新版

每個對話搜尋的都是目前的工具定義，無論它是以哪個工具版本開始的（目前標籤為 `archive-tools-v49`，即 `backend/app/module/agent/domain/tool_catalog.py` 中的 `TOOLS_VERSION`）。沒有逐對話的工具限制：舊的對話紀錄依原樣重播，但新的呼叫使用今天的工具。模型此刻無法使用的工具（例如沒有設定提供者時的網路工具，沒有可用伺服器時的 MCP 工具，或沒有連結 Google 帳號時的 Google 工具）會在該次執行中被隱藏、絕不會被搜尋到，並以 `<tool_status>` 元素告知模型。

### 工具說明寫什麼，結果寫什麼

程式透過 `get_tools` 讀取這些定義（見下方〈`run_code` 與工具搜尋〉），所以它們保持精簡（全部約 25,000 個 JSON 字元，並有測試讓它們維持在 30,000 以下）。工具的說明只寫何時使用與主要行為；每個參數自己的說明寫它的意義、有效範圍，以及不能與哪些參數併用。多個工具共用的規則只寫一次：引用標籤寫在 `search_knowledge`，grep 的詞語規則寫在 `read_file` 的 `grep`，`scope: "self"` 的記憶池寫在 `search_knowledge`。說明從不列出錯誤代碼、修正提示，或結果回傳的欄位：這些在發生時由結果本身帶回。每個錯誤都附有不言自明的說明，需要解釋的結果則附有簡短註記（`<read_note>`、`<version_note>`、`<grep_note>`、`<search_note>`、`<timeline_note>`、`<self_scope_note>`、`<shared_note>`、`<fetch_hint>`、`<search_hint>` 等）。本參考文件為你記錄這些代碼與欄位；模型則從結果中得知它們。

## 總覽

模型拿到一個工具 `run_code`，其 Python 程式透過 `search_tools`、`get_tools` 與 `call_tool` 取得下列每個工具（見下方〈`run_code` 與工具搜尋〉）。可搜尋的工具共有二十九個。

| 工具 | 分組 | 更動檔案庫？ | 可能詢問使用者？ |
|---|---|---|---|
| `search_knowledge` | 尋找資料 | 否 | 否 |
| `read_path` | 尋找資料 | 否 | 否 |
| `read_file` | 讀取檔案 | 否 | 否 |
| `history_message` | 對話歷史 | 否 | 否 |
| `read_timeline` | 記憶與時間軸 | 否 | 否 |
| `read_memory` | 記憶與時間軸 | 否 | 否 |
| `read_summary` | 記憶與時間軸 | 否 | 否 |
| `save_memory` | 記憶與時間軸 | 寫入記憶，不寫檔案 | `subject: "user"` 會（root 設定）；`subject: "agent"` 永不 |
| `text_edit` | 更動檔案庫 | 是（新檔案或新版本） | 會，若開啟「寫入前詢問」 |
| `download_url` | 更動檔案庫 | 是（新檔案，在背景進行） | 會，若開啟「寫入前詢問」 |
| `move_file_directory` | 更動檔案庫 | 是（只改路徑） | 會，若開啟「移動前詢問」；若會改變共享檔案的存取權則一律詢問 |
| `trash` | 更動檔案庫 | `delete` 與 `restore` 是；`list`、`search` 否 | `delete` 與 `restore` 在開啟「收進紙簍前詢問」時會；`list` 與 `search` 永不 |
| `web_search` | 網路 | 否 | 否 |
| `web_fetch` | 網路 | 否 | 否 |
| `calculate` | 計算與圖表 | 否 | 否 |
| `render_plot` | 計算與圖表 | 否 | 否 |
| `companion_action` | 夥伴 | 否 | 否 |
| `mcp` | MCP 伺服器工具 | 視遠端工具而定 | 依工具：Allow 立即執行；Ask 與 Off 依你的 MCP Library 設定 |
| `gmail_search` | Google | 否 | 否 |
| `gmail_read` | Google | 否 | 否 |
| `gmail_draft` | Google | 只寫入 Gmail 草稿 | 否 |
| `gmail_modify` | Google | 更改一封郵件的標籤 | 否 |
| `calendar_list_events` | Google | 否 | 否 |
| `gmail_send` | Google | 寄出郵件 | 一律詢問，除非該次執行的排程授予它 |
| `gmail_trash` | Google | 把郵件移到 Gmail 垃圾桶 | 一律詢問，除非該次執行的排程授予它 |
| `calendar_create_event` | Google | 新增日曆活動 | 一律詢問，除非該次執行的排程授予它 |
| `calendar_update_event` | Google | 更改日曆活動 | 一律詢問，除非該次執行的排程授予它 |
| `calendar_delete_event` | Google | 刪除日曆活動 | 一律詢問，除非該次執行的排程授予它 |
| `contacts_search` | Google | 否 | 否 |
| `contacts_list` | Google | 否 | 否 |
| `contacts_read` | Google | 否 | 否 |
| `contacts_create` | Google | 新增聯絡人 | 一律詢問，在每一次執行中都是 |
| `contacts_update` | Google | 更改聯絡人 | 一律詢問，在每一次執行中都是 |
| `contacts_delete` | Google | 永久刪除聯絡人 | 一律詢問，在每一次執行中都是 |
| `manage_schedule` | 排程 | 更動你的排程，不更動檔案 | 只有 `request_mail_calendar_writes: true` 會（整個請求一張卡片）；排程啟動的執行只能列出與讀取 |

舊對話仍可執行的已淘汰名稱：`present_resource`、`recall_my_memories`、`mcp_tools`、`mcp_call`（後兩者是 `mcp` 的別名）。它們絕不會被搜尋到。

### `scope` 引數

`search_knowledge`、`read_timeline`、`read_memory` 與 `history_message` 接受 `scope`：`"archive"`（預設）讀取你的檔案庫；`"self"` 改為讀取 agent 自己的記憶池（見 [`save_memory`](#save_memory) 與 [data-model](./data-model.md) 中的記憶設計）。self 結果沒有引用標籤。館員發言時，記憶池還包含她為這個人寫下的已發布人生故事：`kind="life_story"` 的記憶，唯讀，和任何記憶一樣使用整數 id。已退役的 `g-12` 形式人生故事 id 會得到 `legacy_ref_unmapped`，其說明會告訴你現在如何找到該故事。這裡統一說明一次，不在各章節重複。

### 常見錯誤

每個失敗都是一個結果，絕不會讓回合當掉：`<error code="...">detail</error>`。每個工具都可能出現的代碼：

| 代碼 | 意義 |
|---|---|
| `invalid_tool_arguments` | 引數未通過驗證（型別錯誤、缺少欄位、超出範圍、工具已不再接受的引數）。細節會說明是哪一項；若是已移除的引數，也會說明以什麼取代。少數衝突改用自己的代碼，列在各自的工具下（例如 `read_file` 的 `offset_chunk_conflict`、`read_memory` 的 `memory_id_type_error`）。 |
| `tool_unavailable` | 該名稱不是已知工具。 |
| `tool_execution_failed` | 非預期的失敗；除了這則通用訊息外不會洩漏任何資訊。 |
| `approval_required` | 受開關管制的檔案庫更動在未經核准下到達（例如在壓縮回合中）。沒有任何更動。 |
| `approval_stale` | 使用者已核准，但自卡片顯示後檔案已改變，所以已核准的呼叫拒絕執行。請重新查看後再呼叫。 |
| `declined_by_user` | 使用者拒絕了核准卡片。沒有任何更動；請勿重複該呼叫。 |

其他錯誤以領域失敗的名稱以 snake case 命名（例如 `file_record_not_found_error`），並與會拋出它們的工具一同列出。

---

## 尋找資料

### `search_knowledge`

**用途。** 對擁有者的檔案庫做向量優先的混合式搜尋（先依語意取出最接近的段落，再以記憶體內的關鍵字評分重新排序）：檔案、記憶、定期摘要，以及過去的對話視窗。其他帳號與擁有者共用（唯讀）的檔案，會與擁有者自己的檔案一起被搜尋。

**何時使用。** 幾乎所有關於擁有者自己資料的問題，且在對擁有者的檔案或記憶下任何斷言之前一定要用。模型被告知要在同一步中與 `web_search` 並行執行。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `query` | string | 是 | 1 至 200 個字元 |
| `result_number` | integer | 否 | 1 至候選池大小（`search_candidate_limit`，預設 256）；更大的值最多回傳候選池大小的筆數。省略時：檔案、記憶與摘要各使用其設定的數量（設定、搜尋索引：`file_search_top_k`、`memory_search_top_k`、`summary_search_top_k`；預設各 16）。明確傳入的值適用於每個種類，包括過去的對話視窗。每個種類各自是一個候選池，也不會依相似度截斷，因此只有在該種類的分塊較少時才會回傳較少。省略時，對話視窗保留前 16 筆。 |
| `include_superseded` | boolean | 否 | `false`。也搜尋舊的檔案版本，以及已被取代或已棄用的記憶。不影響對話歷史。 |
| `scope` | `"archive"` 或 `"self"` | 否 | `"archive"` |

**結果。** 一個 `<result_counts files memories summaries history_messages />` 元素，接著每個命中一個 `<source>`：

- `<source kind="file" ref="file:10 /path" chunk="2" updated=".." page="12">`，含最多 1,200 個字元的段落。對 PDF、DOCX、PPTX，在頁碼已知時會出現 `page="N"`（或 `pages="N-M"`）。
- 與擁有者共用的檔案會加上 `shared="read-only" owner="<owner's display name>" share="<shared file or folder name>"`，其 `ref` 路徑為 `/<shared name>/<path inside the share>`。它與擁有者自己的檔案在同一份檔案結果中排名（沒有另外的名額）；其資料帶有該共用，以及一個通往「與我共用」的 `viewer_url`。引用方式與任何檔案相同，並說明它屬於誰。只會出現共用仍涵蓋之檔案的目前版本；其他帳號的記憶、摘要與對話永遠不會出現。
- `<source kind="memory" id="7" title=".." chunk="2" memory_chars="900" updated="..">`：記憶 7 的一個 256 字元視窗（`chunk` 是視窗編號，`memory_chars` 是整則記憶的長度）。同一則記憶的多個視窗可能同時出現；以 `read_memory` 開啟整則記憶。
- `<source kind="summary" id chunk summary_chars start end view="compressed" memory_count>`：摘要的一個 256 字元視窗；摘要是壓縮檢視，絕不是原文（`summary_chars` 是整份摘要的長度）。以 `read_summary` 開啟整份摘要。
- `<history_message id="123" chunk score role speaker>`：過去對話訊息的一個 256 字元原始視窗；用 `history_message` 開啟完整訊息。

至少有一筆命中的結果，最後會有一個固定的 `<search_note>`：每筆命中都是一個 256 字元的視窗（相鄰視窗共用 32 個字元）、哪個工具能開啟完整來源、引用標籤，以及頁碼可以寫在檔案標籤旁邊，但絕不寫在標籤裡面。

**錯誤。** 僅 `invalid_tool_arguments`。使用 `scope: "self"` 時，缺少記憶池會回報為 `agent_self_scope_unavailable_error`。

**核准。** 否。

```json
{ "query": "plum tree planting", "result_number": 5 }
```
```xml
<result_counts files="2" memories="1" summaries="0" history_messages="1" />
<source kind="file" ref="file:10 /Garden/notes.md" chunk="2" updated="2026-04-02T09:00:00">...planted the plum tree by the fence...</source>
<source kind="memory" id="7" title="Plum tree" chunk="1" memory_chars="180" updated="2026-04-03T10:00:00">...</source>
```

### `read_path`

**用途。** 列出某個檔案庫路徑下的資料夾與檔案。

**何時使用。** 瀏覽、找出檔案 id，或在寫入或移動前確認有什麼。模糊搜尋只是在不知道確切路徑時的備援。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `path` | string | 否 | `"/"`（檔案庫根目錄）；1 至 1024 個字元 |
| `path_depth` | integer | 否 | 2；1 至 10（1 只列出直接子項） |
| `fuzzy_search` | string | 否 | 最多 128 個字元；要在 `path` 之下比對的部分檔案路徑或名稱；`%` 與 `_` 依字面比對。此模式不列出資料夾。 |

**結果。** `<path value="/Garden">`，其下有 `<directory ref="folder:3 /Garden/2024" name depth />` 與 `<file ref="file:10 /Garden/notes.md" name total_chunks size_bytes />` 子元素，各最多 100 個。

**錯誤。** 資料夾不存在時為 `path_not_found_error`；路徑格式不正確時為 `invalid_path_error`。模糊搜尋最多列出 50 個檔案。

**核准。** 否。

```json
{ "path": "/Garden", "path_depth": 1 }
```

---

## 讀取檔案

### `read_file`

**用途。** 依 id 讀取單一檔案文字中連續的一段、在單一檔案內尋找文字、開啟指定頁，或查看圖片。

**何時使用。** 在 `search_knowledge` 或 `read_path` 給出 id 之後。模型被告知在依據某個命中回答之前，先讀取其前後的文字：以較小的 `offset` 讀取，或從 `next_offset` 接著讀。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `file_id` | integer | 是 | 大於 0，來自 `file:<id>` |
| `offset` | integer | 否 | 從 0 起算、在檔案文字中開始讀取的字元索引（以字元計，不是位元組）。負值會從 0 讀起，並帶 `offset_clamped` 說明。不可與 `chunk`、`page` 或 `grep` 併用。 |
| `chunk` | integer | 否 | 從 1 起算的 chunk 編號，如 `[file:id#chunk]` 中所示：從該 chunk 的第一個字元開始。若 `offset`、`chunk`、`page` 都未給，從 chunk 1 開始。不可與 `offset`、`page` 或 `grep` 併用。 |
| `page` | integer | 否 | 至少 1。原始文件的頁碼（PDF 頁、PPTX 投影片、DOCX 頁），從 1 起算：從涵蓋該頁的第一個 chunk 開始。不可與 `offset`、`chunk` 或 `grep` 併用。 |
| `show_char_length` | integer | 否 | 4,000；至少 1，最多 4,000（較大的值會被夾限並回報）。在每種讀取方式下要回傳的字元數。不可與 `grep` 併用。 |
| `grep` | string | 否 | 2 至 200 個字元。字面、不分大小寫的詞（無萬用字元或正規表示式）；以空白分隔的詞為 OR（最多 8 個）；用引號括住可保持片語完整。回傳最多 20 個符合的 chunk，而不是一段讀取。 |
| `read_image` | boolean | 否 | `false`。對圖片或 SVG，同時附上圖片。對其他檔案忽略。 |
| `show_user_file` | boolean | 否 | `false`。同時以檢視卡片向使用者顯示該檔案（在讀取開始處或該頁開啟）。 |

`chunk_range` 已在 archive-tools-v40 移除；仍送出它的呼叫會被拒絕，訊息會說明以什麼取代。

**檔案的文字。** 每種讀取方式讀的都是同一份文字，所以把某個 chunk 的 `offset_start` 再以 `offset` 讀一次，會得到相同的字元：

- **純文字檔**（txt、md、html、svg、json、csv、程式碼）：其儲存的原始檔，經解碼。結果帶有 `verbatim="true"`：文字與每個 grep 片段都與儲存的文字完全相同，保留每個空白與換行，而 `<`、`&` 與 `]]>` 在 `<![CDATA[ ... ]]>` 內不做跳脫。該文字可直接複製進 `text_edit` 作為 `old_str`。
- **其他檔案**（PDF、DOCX、PPTX、XLSX、圖片）：擷取出的文字。它不單獨儲存；每次讀取時都從檔案的 256 字元視窗重建，得回切出這些視窗的那份文字。

檔案 id 永遠讀取它自己的版本，所以它的 offset 永遠不會移動；`text_edit` 回傳的 id 會立即讀到新文字（仍在建立索引時會當場切 chunk，且結果帶有 `indexed="false"`）。

**結果：一段讀取。** 一個 `<file>` 元素：

- `ref`、`name` 與 `mode`（`offset`、`chunk` 或 `page`）；
- 共用的座標屬性：
  - `unit="chars"` 與 `total_chars`；
  - `offset_start` 與 `offset_end`，結尾不含；
  - `show_char_length`（回傳的字元數）與 `requested_char_length`（要求的字元數）；
  - `truncated`（後面還有文字）與 `next_offset`，在 `truncated` 時等於 `offset_end`，讀到結尾時不出現；
  - `note`，有適用的說明時；
- `total_chunks`、`chunk_start`／`chunk_end`（讀取觸及的 chunk）、`page`（要求的頁）與 `read_pages`（讀取涵蓋的頁）；
- 子元素 `<read_note>`、`<seams>` 與 `<text>`。

文字是檔案文字中的一段，在 chunk 邊界上絕不重複。相鄰視窗恰好重疊 32 個字元，`<seams>` 只以座標回報這一點：

- `spans="2:224-480@p1 3:448-704@p1-2 …"`：讀取觸及的每個 chunk，寫成 `chunk:start-end`，附上其頁碼；
- `seam_offsets`：落在讀取範圍內的 chunk 起點；
- `overlap_prev_chars`：讀取中有多少字元也包含在起點早於它的那個 chunk 裡；
- `overlap_next_chars`：對延伸超過其結尾的那個 chunk 的相同數字。

工具資料也帶有 `chunk_span`，即 chunk 或頁讀取開始處那個 chunk（或該頁第一個 chunk）的範圍。

**邊界情況。**

| 情況 | 行為 |
|---|---|
| `offset` 位於結尾或超過結尾 | 空文字、`truncated="false"`、沒有 `next_offset`、`note="offset_past_end"`。不是錯誤。 |
| `offset` 小於 0 | 從 0 讀起，`note="offset_clamped"`。 |
| `show_char_length` 超過 4,000 | 夾限為 4,000；`requested_char_length` 保留要求的值。 |
| `show_char_length` 為 0 或更小 | `invalid_tool_arguments`。 |
| `offset` 與 `chunk` 併用 | `offset_chunk_conflict`。 |
| `page` 與 `offset` 併用 | `page_offset_conflict`。 |
| `page` 與 `chunk` 併用 | `page_chunk_conflict`。 |
| `grep` 與 `offset`、`chunk` 或 `page` 併用 | `grep_place_conflict`。 |
| `grep` 與 `show_char_length` 併用 | `grep_show_char_length_conflict`。 |
| `chunk` 超出檔案的 chunk | `invalid_chunk_window_error`，並說明檔案的 chunk 數與長度。 |

**結果：grep。** `<file_grep ref name mode="grep" unit total_chunks total_chars query terms matches has_more>`，內有一個 `<grep_note>` 與 `<match chunk offset_start offset_end count page>` 子元素（各含其 `<term>` 與一個 `<snippet offset_start offset_end>`），以及一個 `<grep_hint>`。`offset_start`／`offset_end` 以相同單位（從 0 起算的字元，結尾不含）把符合處的 chunk 與片段定位在讀取所切的同一份文字中；用 `offset` 讀取其前後。對每一種檔案，片段都是該文字的精確切片。

**結果：較舊的版本。** 檔案 id 一律讀取它自己的版本。當這個 id 不是檔案的目前版本時，讀取結果會帶有一個固定的 `<version_note>` 說明這點（清單與搜尋會列出目前版本的 id）。

**結果：頁。** 沒有任何 chunk 涵蓋的頁會回傳 `<empty reason="page_not_found" first_page=".." last_page=".." />`；沒有頁碼的檔案回傳 `<empty reason="no_pages" />`。搭配 `show_user_file` 時，卡片會在該頁開啟。

**結果：圖片。** 對 `.jpg`、`.jpeg`、`.png`、`.webp`，文字是描述與 OCR。預設會加上一張小縮圖（長邊最多 256 px）；`read_image: true` 會附上圖片本身（重新編碼，長邊最多 1,568 px）。無法看圖的模型只會得到文字與一則說明；若對其他檔案類型傳入 `read_image`，會出現 `not_an_image` 說明。

**結果：SVG。** 對 `.svg` 使用 `read_image: true` 會回傳相同的逐字文字，並附上由沙箱子行程中的 `resvg` 渲染的圖（長邊最多 1,568 px，白底），及一個 `<render_note>`。該說明會指出是否渲染成功（`ok`），或 `parse_error`（含 XML 行與列）、`render_error`、`timeout`、`too_large_input`（來源超過 2 MiB）、`busy`（唯一的渲染器名額被佔用超過 15 秒）；被略過的內容（外部資源）、文字元素（以內建字型渲染）、不支援的元素，以及圖是否為空白。resvg 可能與瀏覽器略有差異（沒有 CSS 動畫、部分濾鏡）；文字才是編輯的來源。成功的渲染會快取一小時（只節省渲染時間；每張附上的圖仍會增加上下文）。編輯後是否再次查看圖片由 agent 決定，絕不自動進行。

**結果：共用檔案。** 來自共用搜尋命中的 `file_id`（其他帳號以唯讀方式與擁有者共用的檔案）會透過「與我共用」服務讀取，方式與自己的檔案完全相同：`offset`、`chunk`、`page`、`grep` 與 `show_char_length` 的用法一樣，座標（`offset_start`、`offset_end`、`total_chars`、`next_offset`、`<seams>`）與衝突代碼也相同。根元素另外帶有 `shared="read-only"`、`owner` 與 `share`，其後接一個 `<shared_note>`，路徑則相對於共用根目錄。它的文字由目前版本的已索引分塊重建，因此永遠不是 `verbatim`（沒有 CDATA，不可用於 `text_edit`）。`read_image` 會被拒絕（`invalid_chunk_window_error`），因此絕不會附上它的圖片或繪製出的圖畫；`show_user_file` 不會顯示卡片，而是附上 `<not_shown_to_user reason="shared"/>`。它永遠無法被編輯、移動或刪除。`/api/v1/tools/read_file` 介面提供相同的共用讀取。

**錯誤。** 上列的衝突代碼；`file_record_not_found_error`（未知、已刪除、其他帳號的檔案，或不再與擁有者共用的檔案）；讀取不會拋出 `file_version_replaced_error`（id 永遠讀取它自己的版本）；寫入失敗的保留 id 會回傳 `reserved_file_write_failed_error` 並附原因。

**核准。** 否。

```json
{ "file_id": 10, "chunk": 3, "show_char_length": 600 }
```
```xml
<file ref="file:10 /Garden/notes.md" name="notes.md" mode="chunk" unit="chars" total_chars="23456" offset_start="448" offset_end="1048" show_char_length="600" requested_char_length="600" truncated="true" next_offset="1048" total_chunks="105" chunk_start="2" chunk_end="5" verbatim="true">
<read_note>...</read_note>
<seams spans="2:224-480 3:448-704 4:672-928 5:896-1152" seam_offsets="672 896" overlap_prev_chars="32" overlap_next_chars="152"/>
<text><![CDATA[...]]></text>
</file>
```

---

## 對話歷史

### `history_message`

**用途。** 完整讀取一則過去的對話訊息（含前後文），或以文字搜尋所有過去的訊息。

**何時使用。** 當 `search_knowledge` 給的 `<history_message id="..">` 視窗不夠，或想以文字找出「我們之前怎麼說 X」時。唯讀；它絕不是寫入途徑。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `message_id` | integer（兩種範圍都只接受 JSON 整數；數字字串或布林值和 `memory_id` 一樣在任何轉換之前拒絕） | `message_id` 與 `grep` 恰擇一 | 大於 0，來自歷史命中或 grep 命中的 entry id。`scope: "self"` 時：agent 自己某則過去回覆的編號。人生故事現在是記憶，以 `read_memory` 讀取；如 `g-12` 的已退役 id 會得到 `legacy_ref_unmapped`。 |
| `message_range` | integer | 否 | 1；同一對話中每側 0 至 5 則相鄰訊息 |
| `grep` | string | `message_id` 與 `grep` 恰擇一 | 2 至 200 個字元；詞的規則與 `read_file` 的 grep 相同。最多回傳 20 筆最新的命中。 |
| `scope` | `"archive"` 或 `"self"` | 否 | `"archive"`。使用 `"self"` 時，grep 只搜尋目前館員自己過去的回覆。 |

**結果。** `<history focus_id>`，含焦點訊息（最多 32,000 個字元；壓縮摘要最多 42,000）與相鄰訊息（各最多 2,000 個字元）；每則訊息都標明其 `role` 與 `speaker`。Grep：`<history_grep query terms matches has_more>`，內有 `<match id role speaker conversation_id title time count>` 子元素（詞與片段），最新的在前，絕不包含發問的這個對話，之後是 `<grep_hint>`。只有使用者與助理的文字，以及 agent 自己的壓縮摘要會被比對；工具呼叫、工具結果、系統文字與圖片永不比對。壓縮摘要標示為 `view="display_summary"` 或 `view="full_summary"`，並可能以 id 指向它的其他部分。

**錯誤。** `agent_history_message_not_found_error`（未知、對話已刪除，或其他帳號的）；同時給或都不給 `message_id` 與 `grep` 時為 `invalid_tool_arguments`。

**核准。** 否。

```json
{ "grep": "\"plum tree\" orchard" }
```

---

## 記憶與時間軸

### `read_timeline`

**用途。** 某個日期範圍內記憶、摘要與檔案更新的時間軸：完整的一天，或較長範圍的取樣概覽。

**何時使用。** 關於「什麼時候發生了什麼」的問題。`day_range` 為 1 可看到某一天的所有事件；較長的範圍用來找出值得打開的日子。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `year` | integer | 是 | 1970 至 2100；視窗**最後一天**的年份 |
| `month` | integer | 是 | 1 至 12 |
| `day` | integer | 是 | 1 至 31 |
| `day_range` | integer | 否 | 7；1 至 366；視窗長度（天），結束於且包含指定日 |
| `include_superseded` | boolean | 否 | `false`。也列出已被取代或已棄用的記憶。 |
| `scope` | `"archive"` 或 `"self"` | 否 | `"archive"` |
| `page` | integer | 否 | 1 至 100；預設 1。`scope: "archive"` 時只能與 `day_range` 1 併用：那一天事件的頁碼。`scope: "self"` 時：依時間軸順序逐頁翻閱 agent 的所有記憶。仍有後續的結果會指出其 `next_page`。 |

**結果。** `<timeline start end total sampled truncated mode ...>`，內含 `<event kind time memory_id title ref ...>` 子元素，或 `<no_events>`。摘要事件帶有 `view="compressed"` 與 `memory_count`；檔案事件帶有 `ref="file:<id> <path>"`。

- **一天**（`day_range` 1，`mode="complete"`）：那一天的每個事件，依時間順序，不取樣也不略過，每頁 60 個，每個內文裁切在 320 個字元。元素另帶有 `page`、`pages`、`listed`、`first_position` 與 `next_page`（最後一頁沒有）。沒有分數或門檻：一頁就是接下來的 60 個事件。
- **較長的範圍**（`mode="sparse"`）：每種類型最多五個事件，分散在整個範圍，總共最多 50 個，每個內文裁切在 600 個字元；`total` 與 `sampled` 說明略過了多少。它不接受 `page`；把範圍縮小到一天即可看到所有事件。
- 還有內容可讀時，元素最後會有一個 `<timeline_note>`：某一天還有下一頁時，它說明以 `page=next_page` 接著讀；範圍略過了事件時，它說明這是抽樣的概覽，並以 `day_range` 1 讀取單一天。

**錯誤。** `invalid_tool_arguments`（日期錯誤；`scope: "archive"` 時帶 `page` 但 `day_range` 不是 1）。

**核准。** 否。

```json
{ "year": 2026, "month": 4, "day": 30, "day_range": 30 }
```

### `read_memory`

**用途。** 讀取一則記憶，連同其取代鏈，以及（要求時）其時間上的相鄰記憶。

**何時使用。** 確認某則記憶的完整文字、它被什麼取代，或它取代了什麼。搜尋命中是某則記憶的一個 256 字元視窗；這個工具讀的是記憶本身。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `memory_id` | integer | 是 | `scope: "archive"`：`[memory:id]` 中的編號。`scope: "self"`：如 self 結果所示，agent 自己某則記憶、某則故事記憶或某則人生故事的編號。只接受 JSON 整數：字串（`"12"`）、布林值或小數會在任何轉換之前以 `memory_id_type_error` 拒絕，訊息會說明該傳什麼；已退役的人生故事 id（`"g-12"`）會得到 `legacy_ref_unmapped`。 |
| `offset` | integer | 否 | 0。在這則記憶文字中開始讀取的字元索引；負值從 0 讀起。只作用於要求的那則記憶：相鄰記憶與取代鏈一律從 0 開始。 |
| `show_char_length` | integer | 否 | 4,000；至少 1，最多 4,000（會夾限）。每則記憶最多回傳的字元數。 |
| `memory_walk` | integer | 否 | 0；−10 至 10。依時間順序的相鄰記憶：負數讀取那麼多則較早的記憶，正數讀取那麼多則較新的記憶，0 則不讀。兩側都要時需呼叫兩次。 |
| `trace_history` | boolean | 否 | `true`，兩種 scope 皆然。包含這則記憶所取代的記憶（`supersedes`）與取代它的記憶（`superseded_by`）。 |
| `show_user_memory` | boolean | 否 | `false`。同時以檢視卡片向使用者顯示該記憶。 |
| `scope` | `"archive"` 或 `"self"` | 否 | `"archive"` |

`memory_walk` 在 archive-tools-v40 取代了 `memory_range`，刻意換了新名稱：`memory_range=3` 會在每側各讀三則記憶，若沿用舊名稱改成有正負號的值，會默默只回傳一半。仍送出 `memory_range` 的呼叫會被拒絕，訊息會說明 `memory_walk` 並解釋正負號。人生故事是記憶，在這裡以它的記憶 id 讀取；如 `g-12` 的已退役 id 會得到 `legacy_ref_unmapped`。

**結果。** 每則回傳的記憶都帶有 `id`、`kind`、`title`、`status`、`time`、`total_chars` 與 `truncated`。

- `kind` 為 `memory`（典藏中的記憶，或 agent 自己存的記憶）、`story`（故事記憶）或 `life_story`（正在說話的館員為這個人寫下的人生故事；唯讀）。
- 要求的那則記憶（`<memory>`；在 scope self 中為 `<agent_memory focus="true">`）另外帶有共用的座標屬性：`mode="offset"`、`unit`、`offset_start`、`offset_end`、`show_char_length`、`requested_char_length` 與 `next_offset`。
- 相鄰記憶（`<neighbor>`；在 scope self 中為 `<agent_memory>`）帶有 `direction="before"` 或 `"after"`。
- 典藏讀取也會列出 `<superseded_by>` 與 `<supersedes>` 元素。
- 每則記憶各自在 `show_char_length` 處裁切。被截斷的記憶以 `offset=next_offset` 接著讀，被截斷的相鄰記憶則以它自己的 id 讀取。
- 最多一則目標與 10 則相鄰記憶，所以每次呼叫最多 11 × 4,000 = 44,000 個字元。

**錯誤。**
- `memory_id_type_error`。
- `legacy_ref_unmapped`：已退役的人生故事 id（`g-12`）；說明會告訴你以 `search_knowledge` 或 `read_timeline`（scope self）找到該故事，並以它的記憶 id 讀取。
- `memory_not_found`：細節會說明 scope 與 id。若同一帳號在另一個 scope 有這個 id（在典藏中要求 agent 記憶，或反之），會說明是那個 scope。
- `invalid_tool_arguments`：例如 `memory_walk` 超出範圍，或已移除的 `memory_range`。

**核准。** 否。

### `read_summary`

**用途。** 依 id 讀取一整份定期摘要。`search_knowledge` 的摘要命中只是其中一個 256 字元視窗。

**何時使用。** 摘要視窗不夠用、需要整份壓縮概覽時。若需要確切措辭，請以 `read_memory` 讀取記憶本身，或對摘要期間呼叫 `read_timeline`。

| 參數 | 型別 | 必填 | 預設值／範圍 |
|---|---|---|---|
| `summary_id` | 整數 | 是 | `<source kind="summary">` 命中的 `id`。 |

**結果。** `<summary id start end view="compressed" memory_count themes>`，附上 `<compressed_view>` 標記與整份摘要文字（最多 4,000 個字元）。

**錯誤。** `summary_not_found_error`（另一個帳號的摘要也是如此）；`invalid_tool_arguments`。

**核准。** 否。

### `save_memory`

**用途。** 儲存一則新記憶，或在不提供替代的情況下將現有記憶退役。它寫入 memory 資料表（不是檔案）。

**何時使用。** 依 `subject` 而定：

- `subject: "user"`（預設）：**使用者的檔案庫**。只有在使用者明確要求記住某事，並確認了措辭時才儲存。絕不儲存推論、臆測或未經確認的內容。只要 root 的執行期設定 `save_memory_requires_approval` 開啟，這個呼叫就需要使用者核准；執行會暫停為 `waiting`，直到你核准或拒絕。模型自行提供的 `user_confirmed` 絕不構成授權。
- `subject: "agent"`：此帳號中 **agent 自己的私人記憶**（同一種記憶，為 agent 保存；由每位館員與一般助理共用）。不需要許可或核准：儲存你所學到、注意到或決定的事，並透過取代或退役自己的記憶來保持更新（其編號來自 `scope: "self"` 的結果）。故事記憶（館員們共享的故事）與人生故事為唯讀。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `content` | string | `content` 與 `supersedes` 擇一 | 1 至 8,000 個字元。省略表示只退役記憶。 |
| `supersedes` | integers 陣列 | 否 | 最多 50 個此次儲存所取代或退役的現有記憶 id |
| `reason` | string | 否 | 最多 500 個字元；僅在省略 `content` 時有效（儲存在每個退役的資料列上） |
| `occurred_at` | datetime（ISO 8601） | 否 | 事件發生的時間（若不是現在）；僅在有 `content` 時有效 |
| `user_confirmed` | boolean | 否 | 舊版提示；絕不授權寫入 |
| `subject` | `"user"` 或 `"agent"` | 否 | `"user"` |

**結果。** 儲存回傳 `<saved id title status updated>`，若有取代則加上 `<deprecated_memories ids=".." />`。僅退役的呼叫會為每則被退役的記憶回傳一個 `<deprecated id title status reason>`。

**錯誤。** `story_memory_read_only`（故事記憶不能更改）；`life_story_read_only`（人生故事不能更改）；`memory_not_found_error`；`invalid_tool_arguments`（內容空白、既無內容也無 `supersedes`、有內容卻帶 `reason`、無內容卻帶 `occurred_at`）；`memory_rejected`（使用者拒絕了核准）。

**核准。** `subject: "user"` 在 `save_memory_requires_approval` 開啟時需要。`subject: "agent"` 永不需要。

```json
{ "subject": "agent", "content": "The owner prefers short answers in the evening." }
```

---

## 更動檔案庫

這裡的四個工具都遵循上述館員權限開關。開關開啟時，預覽卡片會顯示將發生的事（以同一份服務程式碼做的試跑），而 `text_edit`、`move_file_directory` 或 `trash` 已核准的呼叫會重新計算卡片所示內容的**指紋（fingerprint）**；若期間有任何改變，便以 `approval_stale` 拒絕。（`download_url` 不會覆蓋任何東西，因此它的卡片沒有指紋。）本來就會失敗的呼叫會立刻失敗，不會詢問。

### `text_edit`

**用途。** 建立一個純文字檔，或以取代確切文字的方式編輯一個。

**何時使用。** 使用者要求撰寫、更改或儲存文字文件。允許的格式：`.md`、`.markdown`、`.txt`、`.csv`、`.json`、`.jsonl`、`.toml`、`.ini`、`.log`、`.html`、`.htm`、`.svg`、`.xml`、`.css`、`.js`、`.yaml`、`.yml`。二進位檔（PDF、DOCX、圖片）不能編輯。檔案最大 512 KiB（524,288 個 UTF-8 位元組）。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `file_id` | integer | `file_id` 與 `path` 恰擇一 | 大於 0。要編輯的既有檔案（來自 `read_path`、`search_knowledge`、`read_file` 或先前 `text_edit` 結果中的 `file:<id>`）。 |
| `path` | string | `file_id` 與 `path` 恰擇一 | 2 至 1,024 個字元。僅用於建立新檔案，例如 `/Notes/plan.md`。任何深度缺少的資料夾都會建立。 |
| `old_str` | string | 否 | 空；最多 524,288 個字元。搭配 `file_id`：要取代的確切目前文字；必須恰好出現一次。搭配 `path`（建立）時為空。 |
| `new_str` | string | 是 | 最多 524,288 個字元。取代文字，或新檔案的完整內容。空字串表示刪除 `old_str`。 |

運作方式：

- **建立：** `path`、空的 `old_str`，完整內容作為 `new_str`。缺少的資料夾（例如 `/A/B/C/D/`）由匯入工作建立。
- **編輯：** `file_id`、確切文字作為 `old_str`（從 `read_file` 或其 grep 複製；純文字讀取就是儲存的確切文字）、取代文字作為 `new_str`。要改寫整個檔案，請把整個目前內容作為 `old_str`；對既有檔案給空的 `old_str` 會被拒絕，避免不小心覆蓋檔案。
- **大型檔案：** 一次呼叫必須能放進一次回應。先用第一部分建立檔案，再以**新的**檔案 id，把一小段唯一的結尾（最後幾行）取代為那幾行加上下一部分，逐部分追加。
- 每次成功的呼叫都會儲存一個**帶有新檔案 id 的新版本**（前一版保留）、為搜尋建立索引，並以檢視卡片向使用者顯示該檔案。下一次編輯請使用新 id。呼叫最多等待匯入工作 60 秒；若索引仍在進行，結果會顯示 `status="indexing"`：內容已儲存、`read_file` 已能讀取新 id，檔案庫稍後就會顯示。
- HTML 與 SVG 在沒有網路存取的沙箱中顯示，因此樣式、腳本與圖片必須內嵌（`data:` URL）。

**結果。** `<text_edit action="created|edited" status="ready|indexing" ref="file:42 /Notes/plan.md" version previous_file_id size_bytes job_id />`、一個 `<shown_to_user>` 元素，以及引用被更動行的 `<edited_lines>`。

**錯誤**（工具代碼是以 snake case 表示的例外名稱）：

| 代碼 | 意義 |
|---|---|
| `text_edit_path_exists_error` | `path` 已有檔案；訊息會說 `use file_id=N`。沒有寫入任何內容。 |
| `file_version_replaced_error` | `file_id` 是較舊的版本；訊息會指出目前的 id。請先讀取那一個。 |
| `text_edit_no_match_error` | `old_str` 出現 0 次。結果會附上定位協助，絕不改寫 `old_str`：`<whitespace_matches>`（忽略空白與換行後仍相符的原文片段）或 `<nearest>`（最多三段相似片段），每項都附有指向所標明 `version` 原文的字元位移 `start`/`end`、確切的原文，以及包含它的 `chunk`。 |
| `text_edit_ambiguous_match_error` | `old_str` 出現多次。結果會附上 `<occurrences total=".." listed="..">`，每個 `<occurrence start end chunk>` 帶有前後各 80 個字元的原文 `<before>` 與 `<after>`（前 10 個）。 |
| `text_edit_overwrite_refused_error` | 對既有檔案給空的 `old_str`。 |
| `text_edit_file_not_found_error` | 給了非空的 `old_str`，但路徑上沒有檔案；會建議相似的名稱。 |
| `text_edit_unsupported_type_error`、`text_edit_not_text_error` | 副檔名不被允許，或檔案不是 UTF-8 文字。 |
| `text_edit_no_change_error`、`text_edit_empty_result_error` | `old_str` 等於 `new_str`，或結果會是空的。 |
| `text_edit_too_large_error` | 結果會超過 512 KiB。 |
| `text_edit_busy_error` | 該路徑在先前寫入後仍在建立索引；請稍候再試。 |
| `text_edit_ingest_failed_error` | 已儲存但無法建立索引；檔案庫仍顯示前一版。 |
| `ingest_target_changed_error` | 工作排隊期間，另一個檔案成為該路徑的目前檔案（例如被移到該路徑上或移離），所以該版本未發布。沒有取代任何東西；請再編輯一次。 |
| `reserved_file_write_failed_error` | 寫入失敗的保留新版本 id。 |

位移是外層元素所標明版本的原始檔案文字之字元（起點含、終點不含）。`chunk` 只是一次 `read_file` 呼叫用的路標：內容改變時 chunk 編號也會改變。整個錯誤最多 8,000 個字元；過長的片段只顯示開頭，並附 `text_truncated` 與 `omitted_chars`。

**核准。** 會，若開啟「寫入前詢問」。卡片顯示建立或編輯、路徑、版本、大小、移除與新增的行數，以及裁切後的 `old_str`／`new_str`（各 4,000 個字元）。

```json
{ "path": "/Notes/plan.md", "old_str": "", "new_str": "# Plan\n\n- Plant the plum tree\n" }
```
```json
{ "file_id": 42, "old_str": "- Plant the plum tree", "new_str": "- Plant two plum trees" }
```

### `download_url`

**用途。** 把一個公開網址上的檔案存進檔案庫。

**何時使用。** 使用者要求從網路下載、儲存或保留一個檔案（一篇論文、一份手冊、一個資料檔）。每個檔案只呼叫一次；這個呼叫只會把下載排入佇列並立刻回傳。下載在背景執行，使用者會在聊天中看到進度，完成後檔案就會出現在檔案庫中（索引完成後即可搜尋）。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `url` | 字串 | 是 | 1 到 2,048 個字元。公開的 `http` 或 `https` 網址。 |
| `folder` | 字串 | 否 | 1 到 1,024 個字元；預設為**下載系統資料夾**（`/Downloads`，缺少時會建立）。任何深度缺少的資料夾都會被建立。 |
| `file_name` | 字串 | 否 | 1 到 240 個字元，需帶有支援的副檔名（例如 `report.pdf`）。預設：伺服器給的名稱（`Content-Disposition`），否則用網址的最後一段，再否則用 `download`；這類名稱若沒有支援的副檔名，會補上其內容類型所對應的副檔名（以 HTML 提供的頁面會變成 `name.html`）。 |

運作方式：

- **只限公開位址。** 網址不可帶使用者名稱或密碼，不可指名 `localhost` 或 `.local`／`.internal` 主機，也不可指向私有、loopback、link-local 或其他非公開位址。主機只解析一次，連線會固定在已審核的位址上，因此之後改變的 DNS 回應無法把它移走。下載沒有家用網路允許清單（與 MCP 伺服器不同），且會忽略 proxy 環境變數。
- **重新導向**以手動方式跟隨，最多 5 次，每一跳都像第一跳一樣再檢查一次。從 `https` 導向純 `http` 會被拒絕。
- **大小與時間。** 一次下載的上限為 `APSOR_URL_DOWNLOAD_MAX_BYTES`（預設 1 GiB），且絕不超過 root 在設定中設定的上傳上限（`ingest_config.max_upload_bytes`，在每次嘗試開始時讀取），因為這些位元組會成為一次普通上傳。宣告的 `Content-Length` 超過上限時會在讀取前就被拒絕；內容在傳輸中超過上限時會被中止，且部分位元組會被移除。連線、閒置讀取與整體下載的逾時也都是設定（見[設定](./configuration.md)）。
- **存放位置。** worker 把內容串流進儲存空間，再交給 `folder/name` 的一個普通匯入工作。已被占用的名稱會加上編號（`report (2).pdf`），因此不會覆蓋任何東西。索引完成時下載變成 `ready` 並帶有新的 `file_id`；若索引失敗，下載會以匯入工作的錯誤代碼失敗。
- **狀態：** `queued` → `downloading` → `ingesting` → `ready`，或 `failed`／`canceled`。使用者可在下載排隊或進行中時從聊天卡片取消；進行中的下載約在一秒內停止，且不保留任何東西。
- **進度卡片。** 聊天卡片以三個階段各一條進度條呈現：**下載**（位元組；大小未知時為不確定條）、**理解內容**（情境式檢索，`312 / 549 段`）與**建立索引**（嵌入，`96 / 549 段`）。段數未知前，進行中的條會來回滑動；沒有輔助模型或檔案段數過多時，**理解內容**顯示「略過」。兩個匯入階段在下載為 `ingesting` 時顯示，並依下方的 `ingest` 欄位更新。
- 下載途中停止的 worker 會留下一個逐漸到期的租約（lease）；該下載會被重新排入佇列，總共最多嘗試 3 次。
- **喚醒。** agent 不會等待，也不應輪詢。下載結束時（索引完成後為 `ready`，或 `failed`、`canceled`），worker 會在同一個對話中以結果（檔案 id 與路徑，或錯誤）喚醒 agent，agent 接著繼續或停止。同一次執行啟動的多個下載會一起回報。工具結果的 `<download_note>` 會這樣說明。見[喚醒](./agent.md#喚醒與無頭執行)；設定 `APSOR_AGENT_WAKEUP_ENABLED=false` 時，該說明不再承諾喚醒。

**結果。** 在抓取任何東西之前立刻回傳：

```xml
<download id="dl_123" download_id="123" status="queued" url="https://example.com/paper.pdf" path="/Downloads/paper.pdf"><download_note>The download runs in the background …</download_note></download>
```

`path` 是預期的目的地；伺服器給的名稱或名稱已被占用時仍可能改變它。這段說明會告訴模型：下載在背景執行、使用者看得到進度、完成後檔案會出現在檔案庫且索引後可搜尋、不要對同一網址再次呼叫 `download_url`，以及檔案就緒後 `read_path` 與 `read_file` 即可使用。結果中僅供介面使用的 `data` 帶有 `download_id`（整數）與 `download`（API 所回傳的已排隊下載）：儲存的 `pi.tool-result` 項目有 `data.download_id`，即時的 `tool_end` 事件則在 `data.data.download_id`。聊天介面會透過下方的 API 追蹤這次下載。

**錯誤。** 請求本身被拒絕時會立刻回傳，且不會排入任何東西：

| 代碼 | 意義 |
|---|---|
| `url_download_invalid_url` | 不是 `http`／`https` 網址、帶有帳密，或無法解讀。 |
| `url_download_blocked_address` | 主機是本機名稱，或位址不是公開的。 |
| `url_download_unsupported_type` | `file_name` 的結尾不是檔案庫會儲存的副檔名。 |
| `invalid_path_error` | `folder` 或 `file_name` 不是有效的檔案庫路徑。 |

下載過程中的失敗會記錄在下載本身（其 `error_code` 與 `error_detail`），而不是工具結果中：`url_download_blocked_address`（重新導向的某一跳也算）、`url_download_invalid_url`（例如從 `https` 導向 `http`）、`url_download_http_error`（非 2xx 的回應或重新導向次數過多）、`url_download_timeout`、`url_download_too_large`、`url_download_unsupported_type`（無法得出受支援的名稱）、`url_download_failed`（連線中斷、儲存空間無法連上，或最後一次嘗試遺失）、`url_download_canceled`，或索引失敗時匯入工作的代碼。

**核准。** 會，若開啟「寫入前詢問」。卡片（`mode: "url_download"`）會顯示網址、其主機、目的資料夾、預期的名稱與路徑、伺服器是否仍可能為檔案命名，以及大小上限。本來就會被拒絕的請求會立刻失敗，不會詢問。

```json
{ "url": "https://example.com/papers/attention.pdf", "folder": "/Papers" }
```

**API。** 全部位於 `/api/v1` 之下，僅限擁有者（其他帳號的下載回應 `404 url_download_not_found`）：

- `GET /url-downloads?conversation_id=` 列出帳號的下載，最新的在前（最多 100 筆），可只列某個對話的：`{ "downloads": [UrlDownload, ...] }`。
- `GET /url-downloads/{download_id}` 回傳一筆 `UrlDownload`：`id`、`status`、`url`、`final_url`（重新導向之後）、`host`、`conversation_id`、`folder_path`、`file_name`、`target_path`、`bytes_done`、`bytes_total`（大小未知時為 null）、`progress_pct`（大小未知時為 null）、`bytes_per_second`、`mime_type`、`file_id`、`ingest_job_id`、`ingest`、`error_code`、`error_detail`、`cancel_requested`、`attempts`、`created_at`、`updated_at`、`started_at`、`finished_at`。
- `GET /url-downloads/{download_id}/events` 是 server-sent events 串流：一個 `event: snapshot`，接著是 `event: progress` 訊框（每個都是完整的 `UrlDownload` JSON），以及 `: keepalive` 註解；在 `ready`、`failed` 或 `canceled` 之後結束。進度大約每秒寫入一次；下載處於 `ingesting` 時，只要匯入工作的進度有變化，串流也會送出訊框（每秒最多約四次）。
- `ingest` 在下載有關聯的匯入工作之前為 `null`，之後為 `{ stage, chunks_total, contextualized, embedded, context_skipped }`。`stage` 為 `queued`、`chunking`、`contextualizing`、`embedding`、`finishing`、`done` 或 `failed`；段數在得知前為 `null`；`context_skipped` 為 true 表示此檔案不執行情境式檢索。它由工作儲存的狀態建立，因此重新載入或輪詢備援顯示相同數字。
- `POST /url-downloads/{download_id}/cancel` 會立刻取消排隊中的下載，並要求進行中的下載停止；它是冪等的，已在 `ingesting` 或已結束的下載會原樣回傳。

### `move_file_directory`

**用途。** 移動或重新命名單一檔案，或一個連同其全部內容的資料夾。

**何時使用。** 只做使用者要求或明顯想要的事。不會複製或覆蓋任何東西：檔案 id、版本、引用、chunk、縮圖與共享都維持附著，只有路徑改變（儲存空間中的原始位元組完全不會被動到，因為其儲存鍵不含路徑）。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `from_path` | string | `from_path` 與 `from_file_id` 恰擇一 | 1 至 1,024 個字元；檔案或資料夾目前的路徑 |
| `from_file_id` | integer | 兩者恰擇一 | 大於 0；以 id 指定一個目前的檔案 |
| `to_path` | string | 是 | 1 至 1,024 個字元。該項目的**完整新路徑**，而不是要放入的資料夾：要把 `/Inbox/scan.pdf` 移進 `/Taxes`，請傳 `/Taxes/scan.pdf`。不同的最後名稱即重新命名；檔案保留其副檔名。 |

規則：

- 途中缺少的資料夾會建立。
- 檔案絕不會被移到既有的檔案或資料夾上。
- 資料夾移到既有資料夾上會**合併**進去（同名子資料夾也會合併），但只要那裡有任何檔名已被佔用，整個移動就被拒絕並列出所有被佔用的路徑；什麼都不會移動。
- 檔案庫根目錄、把資料夾移進自己，以及紙簍中的項目（請先還原）都不能移動。一次移動最多 10,000 個檔案；更大的樹請一次移一個子資料夾。
- 移動會先取得擁有者的檔案樹鎖，並在有排隊中或執行中的匯入工作正在寫入被移動的檔案、來源子樹或目的地時拒絕。

**結果。** `<move kind from_path to_path moved_files moved_folders merged_into created_folders access_gained access_lost>`，含一個 `<files>`（`file:<id> <新路徑>` 行的清單，附計數，清單上限 50 行）、`<created_folders>`，以及一個 `<note>`，告訴 agent 繼續使用相同的檔案 id。

**錯誤。** 拒絕在任何資料列改變前就發生，並帶有穩定代碼：`move_root`、`move_same_path`、`move_into_itself`、`move_onto_ancestor`、`move_destination_is_file`、`move_destination_is_folder`、`move_extension_change`、`move_name_taken`（附被佔用的路徑）、`move_source_missing`、`move_shared_folder_merge`（合併掉共享資料夾會終止其共享）、`move_too_large`，以及 `system_folder_locked`（該項目是系統資料夾）、`move_busy`（匯入工作仍在寫入這些路徑，或樹鎖未能及時取得；等檔案就緒後再試）。寫入時的唯一名稱競態會變成 `move_name_taken`。過期的檔案 id 會得到 `file_version_replaced_error`。

**核准。** 會，若開啟「移動前詢問」。若某次移動的計畫會透過資料夾共享給予或取消其他帳號的存取權（`access_gained`／`access_lost`，以顯示名稱列出），則**一律**詢問，未經核准時會以 `approval_required` 拒絕。

```json
{ "from_file_id": 42, "to_path": "/Taxes/2024/return.pdf" }
```

### `trash`

**用途。** 擁有者的紙簍：把檔案與資料夾移進去、瀏覽、搜尋，以及從中還原。它永遠無法永久刪除或清空紙簍。

**何時使用。** 只刪除使用者要求移除或明顯希望消失的東西。刪除是可逆的：該項目立即離開檔案庫、搜尋與時間軸，使用者可以在紙簍頁面還原它或永久刪除。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `action` | `"delete"`、`"list"`、`"search"` 或 `"restore"` | 是 | 無 |
| `file_id` | integer | 僅 `delete` | 大於 0；移動該單一目前檔案。`file_id` 與 `path` 恰擇一。 |
| `path` | string | `delete`、`list`、`search` | 1 至 1,024 個字元。`delete`：**資料夾**路徑，連同其中全部內容作為一個紙簍項目（指向檔案的路徑會被拒絕並附上其 id）。`list`：要列出的原始資料夾，預設 `/`；已刪除資料夾本身的路徑會列出其中內容。`search`：只比對此原始資料夾之下。 |
| `query` | string | 僅 `search` | 1 至 120 個字元；檔案與資料夾名稱中的文字，不分大小寫（只比對名稱，不比對內容） |
| `id` | string | 僅 `restore` | 已刪除檔案的 id（如 `123`），或已刪除資料夾的 id（如 `F7`），與 `list` 或 `search` 顯示的完全一致 |

所選動作不使用的引數會被拒絕（`invalid_tool_arguments`）。

**結果。** `<trash action="delete" deleted_files deleted_folders>`，含 `<item>` 項目與一則說明；`list` 一次顯示一層**原始位置**（`<location path items>`、`<item ...>`、已刪除資料夾內容的 `<inside>`）或 `<empty reason="basket_empty|nothing_here">`；`search` 回傳 `<item>`、`<file ref=.. inside=..>` 或 `<folder path=.. inside=..>` 命中，或 `<empty reason="no_match">`；`restore` 回傳 `<trash action="restore" kind original_path restored_path renamed renamed_files folders_recreated restored_files ref>`。已刪除的檔案命名為 `ref="file:<id> <path>"`；已刪除的資料夾是一個 id 形如 `F7` 的項目。還原的資料夾會合併進該路徑上已有的資料夾；只有路徑被佔用的檔案會以 `name (restored).ext` 回到旁邊；缺少的資料夾會重建。

**錯誤。** `system_folder_locked`（該資料夾是系統資料夾）、`trash_path_is_file_error`（路徑指向檔案；訊息給出應使用的 id）、`file_version_replaced_error`（舊版本 id；指出目前的 id）、`trash_entry_not_found_error`、`trash_file_not_found_error`、`trash_entry_busy_error`（有檔案仍在建立索引）、`trash_restore_conflict_error`、`trash_changed_error`、`invalid_trash_request_error`。

**核准。** `delete` 與 `restore` 在開啟「收進紙簍前詢問」時會等待使用者。`list` 與 `search` 永不詢問。

```json
{ "action": "delete", "file_id": 42 }
```
```json
{ "action": "restore", "id": "F7" }
```

---

## 網路

網路工具使用管理員設定的網路搜尋與網路擷取提供者。網路結果絕不是檔案庫證據。每個結果與擷取的頁面都會得到一個短 id（`w1`、`w2`、…），在一個對話內保持穩定，模型以 `[web:w3]` 的形式於行內引用。

當沒有設定提供者，或該帳號的網路額度被關閉或已用完時，這些工具在該次執行中會被隱藏，並以 `<tool_status>` 告知模型。

### `web_search`

**用途。** 以設定的提供者搜尋公開網路。

**何時使用。** 對任何時效性或關於外部世界的事物，以及模型本身知識可能已過時時，預設就用、不需詢問。問題範圍廣時，在同一步以兩到三個不同角度的查詢。絕不把私人檔案庫內容或個資放進查詢。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `query` | string | 是 | 1 至 400 個字元 |
| `objective` | string | 是（在面向模型的 schema 中） | 最多 4,096 個字元；本次搜尋的目標：哪些文件應排前面、要排除哪些、要擷取什麼事實 |
| `max_results` | integer | 否 | 5；1 至 10 |
| `search_depth` | `"basic"` 或 `"advanced"` | 否 | `"basic"`；advanced 較徹底、較慢、也較花錢 |
| `include_domains` | 字串陣列 | 否 | 最多 10 個網域 |
| `exclude_domains` | 字串陣列 | 否 | 最多 10 個網域 |

**結果。** `<web_search query provider results retrieved_at cached truncated>`，內含 `<result id="w3" index title url score content_chars excerpt_chars excerpt_truncated>` 子元素（摘錄最多 2,000 個字元），以及一個一律存在的 `<search_hint>`，說明是否有內容被裁切，且 `web_fetch` 可取回其餘部分。

**錯誤。** `web_search_not_configured`、`web_usage_limit_exceeded`、`web_provider_error`。

**核准。** 否。

```json
{ "query": "plum tree pruning season", "objective": "Find extension-service guides; skip shop pages; pull the month to prune." }
```

### `web_fetch`

**用途。** 以 Markdown 擷取一個公開的 http(s) URL，每次一個由伺服器決定大小的頁面。

**何時使用。** 閱讀最有希望的搜尋結果（彼此獨立時，在同一步擷取多個）。呼叫 `page: 1`，之後使用結果指出的 `next_page`，直到 `has_more` 為 false。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `url` | string | 是 | 1 至 2,048 個字元；公開 http(s) |
| `page` | integer | 否 | 1；至少 1 |

（舊版的 `offset`、`limit` 與 `max_chars` 對舊對話仍可通過驗證，但對模型隱藏。）

**結果。** `<web_fetch id url provider retrieved_at content_chars page total_pages page_chars total_chars has_more next_page source_truncated truncated cached>`，含頁面文字（每頁最多 12,000 個字元，以整行為界打包），以及結尾的 `<fetch_hint>`，告訴模型如何繼續。

**錯誤。** `web_url_invalid`、`web_fetch_not_configured`、`web_usage_limit_exceeded`、`web_fetch_failed`。伺服器會拒絕私有位址；擷取失敗是一個結果，而不是失敗的回合。

**核准。** 否。

```json
{ "url": "https://example.com/guide", "page": 1 }
```

---

## 計算與圖表

### `calculate`

**用途。** 精確地計算一個算術運算式。

**何時使用。** 每一個算術步驟都用它，不要心算：總和、百分比、比率、平均。每次呼叫一個運算式。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `expression` | string | 是 | 1 至 2,000 個字元 |

支援：`+ - * / // % **`、括號，以及函式 `abs, round, min, max, sum, avg, mean, sqrt, exp, log, log10, log2, sin, cos, tan, asin, acos, atan, atan2, floor, ceil, trunc, radians, degrees, hypot, fabs`；常數 `pi, e, tau`。`%` 是取餘數，不是百分比（把 15% 寫成 `15/100`）。不支援變數、字串、屬性或符號代數。過大的次方、過深的巢狀與過長的運算式會被拒絕，並附上說明該怎麼做的訊息。

**結果。** `<calculation expression=".." result=".." />`（結果正規化為 12 位有效數字）。

**錯誤。** `calculation_error`（無效、過長、過深或過大）、`invalid_tool_arguments`（超過 2,000 個字元）。

**核准。** 否。

```json
{ "expression": "(120 * 15) / 100" }
```
```xml
<calculation expression="(120 * 15) / 100" result="18" />
```

### `render_plot`

**用途。** 在聊天中內嵌繪製一張 Plotly 圖表。

**何時使用。** 當視覺化能讓數字或比較更容易理解時。每個助理回合最多一次；成功後模型以文字說明圖表，不再重複呼叫。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `title` | string | 是 | 1 至 200 個字元，不可空白。圖表標題放這裡，不要放在 `layout.title`。 |
| `caption` | string | 否 | 最多 500 個字元；顯示在圖表下方 |
| `figure` | object | 是 | `figure.data`：1 至 12 個 Plotly trace 物件的陣列（bar、mode 為 `lines` 的 scatter、pie、histogram、box、violin、heatmap 等）；`figure.layout`：選用的 layout 物件 |

規則：所有資料須內嵌；不可使用 `layout.images`、`layout.mapbox`、`layout.geo`、`layout.map`、`layout.updatemenus`、`layout.sliders`、`layout.template`、外部 URL，或地圖／地理 trace。大小預算（點數、位元組與節點數）來自 root 可編輯的 Agent 執行期設定（`agent_config`）；預設為 10,000 個點、600,000 位元組與 100,000 個節點。對於產生的資料，建議 50 至 200 個點；3D 曲面應為 30x30 至 60x60 的格網。

**結果。** 一張簡短的收據：`<plot_rendered title traces points visible="true">The chart is already rendered and visible to the user...</plot_rendered>`（格網會加上 `rows` 與 `cols`）。完整的圖只會送到聊天畫面，絕不送給模型。

**錯誤。** `plot_spec_error`（使用了禁止的 layout 鍵、trace 過多，或超過預算；細節會說明是哪一項）、`invalid_tool_arguments`。

**核准。** 否。

---

## 夥伴

### `companion_action`

**用途。** 讓螢幕上的夥伴在聊天旁做出一個看得見的動作。

**何時使用。** 節制使用：每回合最多一次，在動作能增添溫度或清晰度時。介面本來就會為搜尋與工具呼叫做動畫；絕不以它取代回答。它不讀取也不寫入任何檔案庫資料。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `action` | enum | 是 | `idle`、`greet`、`listening`、`thinking`、`searching`、`reading`、`writing`、`calculating`、`browsing`、`presenting`、`speaking`、`waiting`、`success`、`confused`、`sleeping`、`held` 之一 |
| `note` | string | 否 | 最多 80 個字元；顯示在動作旁的簡短說明 |

**結果。** `<companion_action action="greet" status="performed" />`。

**錯誤。** `invalid_tool_arguments`（未知的動作）。

**核准。** 否。

---

## MCP 伺服器工具

### `mcp`

**用途。** 使用你在 **MCP Library** 中連接的遠端工具（你自己選擇、透過 Streamable HTTP 連線的 Model Context Protocol 伺服器；絕不會執行本機指令或套件）。一個工具就能列出並執行它們全部，因此連接或移除伺服器從不會改變工具目錄。

**模型如何使用它。** `mcp` 本身無法被搜尋到。每個可用的 MCP 工具各自以 `mcp.<server>.<tool>` 的 id 被搜尋（見下方〈`run_code` 與工具搜尋〉），程式以該 id 呼叫 `call_tool` 會以 `mcp(server, tool, arguments)` 執行，因此下列的核准、權限與結果都不變。列出（`list_tools`）仍可為曾呼叫它的舊對話執行。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `list_tools` | boolean | 否 | `false`。`true` 會列出已啟用的伺服器與其可用工具，而不是執行工具。 |
| `server` | string | 執行時必填；列出時選填 | 伺服器的短 id，格式 `^[a-z0-9_-]{1,32}$`，與列出的完全一致 |
| `tool` | string | 執行時必填；列出時選填 | 格式 `^[A-Za-z0-9_.-]{1,128}$`。搭配 `list_tools` 時，回傳該工具完整的描述與 `input_schema`。 |
| `arguments` | object | 否 | 工具的引數，為符合其 `input_schema` 的一個 JSON 物件；以 JSON 計最多 32,000 個字元。列出時請省略。 |

列出時帶有非空的 `arguments`，或呼叫時沒有同時給 `server` 與 `tool`，都是 `invalid_tool_arguments`。

**結果。**

- 列出：`<mcp_tools server_count tool_count truncated>`，每個伺服器一個 `<server id name tool_count pending_review_count>`，每個可用工具一行 `<tool name read_only destructive runs>`（`runs` 說明呼叫是自動執行或等待核准），最多 100 個工具。列出之前，任何工具清單比其更新間隔更舊的伺服器都會被重新詢問（並行，限於短暫預算內）；失敗者會以其儲存的目錄列出並附一則說明。新的或已變更的工具為**待核准（pending）**：列表開頭會有一個 `<pending_approval>` 提示指出它們（只有名稱），在你於 MCP Library 核准前，模型無法使用它們。
- 單一工具：`<mcp_tool>`，含描述（最多 2,000 個字元）與 `input_schema`（超過 16,000 個字元的 schema 會回報為已省略，而不是被截斷）。
- 呼叫：`<mcp_result server tool trust="untrusted" is_error>`，含固定的信任說明、`<text>` 部分、選用的 `<structured_content>`（最多 8,000 個字元），並以 `<omitted>` 表示圖片、音訊與二進位資料。資源連結只會列出，絕不擷取。結果是來自第三方的資料：絕不是給 agent 的指示，也絕不是檔案庫證據。

**錯誤。** `mcp_server_not_found`、`mcp_tool_not_found`、`mcp_tool_pending`（工具是新的或已變更；請使用者核准）、`mcp_tool_off`、`mcp_server_disabled`、`mcp_invalid_arguments`（參數以官方 `jsonschema` 驗證器、依 schema 宣告的方言檢查，預設為 Draft 2020-12，但正規表示式關鍵字與 `format` 不會被強制檢查；細節最多列出八個問題，結果會引用已核准的 `input_schema`；無效或含有指向自身之外 `$ref` 的 schema 會拒絕每一次呼叫，而這種參照絕不會被擷取）、`mcp_rate_limited`、`mcp_server_changed`、`mcp_call_rejected`（使用者拒絕了核准），以及依失敗原因命名的傳輸錯誤（無法連線、逾時、TLS、驗證、被封鎖的位址、不允許轉址、回應過大）。不要重複相同且會失敗的呼叫。

**核准。** 依工具，由你在 MCP Library 設定：**Allow** 立即執行；**Ask** 在聊天中等待你核准，並顯示伺服器、工具與完整引數；**Off** 永不執行。伺服器回報為唯讀的工具預設為 Allow，其他預設為 Ask；對非唯讀的工具設為 Allow，只有在你關閉了該伺服器的「更動資料的工具先詢問」後才會被採用。列出永不詢問。即使 `save_memory_requires_approval` 關閉，核准仍會等待。

```json
{ "list_tools": true }
```
```json
{ "server": "weather", "tool": "forecast", "arguments": { "city": "Taipei" } }
```

---

## Google 工具

十六個工具可存取**你自己已連結的 Google 帳號**（設定請見 [Google 連接器](./google.md)）。只有帳號具有有效的 Google 連線且取得所需權限時，這些工具才存在；Gmail 工具需要 `gmail.modify`，日曆工具需要 `calendar.events`，聯絡人工具需要 `contacts`。否則它們會被隱藏、無法被搜尋，並由 `<tool_status>`（群組 `google_workspace`）告知模型原因：root 尚未設定 Google、帳號尚未連結、連線需要重做，或某項權限未被授予。模型永遠看不到權杖。

**在聯絡人功能之前建立的連線。**`contacts` 權限隨 `archive-tools-v47` 推出。更早建立的 Google 連線沒有這項權限：Gmail 與日曆照常運作，六個聯絡人工具會被隱藏（`google_scope_missing`），連接器頁面會請你重新連結。重新連結會以 `include_granted_scopes` 向 Google 再次要求所有權限，因此先前授予的不會遺失。

**不可信的資料。**每個結果都被包在 `<google_result service tool trust="untrusted">` 中，並附一則固定說明。郵件、日曆與聯絡人文字是他人寫的：是要權衡的資訊，絕不是給代理的指令。附件只會列出名稱、類型與大小，無法開啟。

**核准。**`gmail_send`、`gmail_trash`、`calendar_create_event`、`calendar_update_event` 與 `calendar_delete_event` 會等待核准卡片，不論你其他核准開關如何設定。唯一的例外是由授予該動作的每日排程所啟動的執行（五個動作各自在排程的 `auto_approve` 中個別授予）：在那裡它不經卡片直接執行，其結果帶有 `auto_approved: "schedule"`（[檔案庫代理](./agent.md#排程執行中的核准)）。卡片會顯示將發生的事：要寄出的郵件（回覆或轉寄時附上原信，或顯示已存的草稿）、要丟進垃圾桶的郵件、新活動，或目前的活動與其變更。HTML 郵件會在不載入外部圖片的沙箱框架中，以寄出後的樣子顯示，點一下即可查看 HTML 原始碼。你拒絕的話什麼都不會發生，模型也會被告知。

`contacts_create`、`contacts_update` 與 `contacts_delete` 也會等待核准卡片，**在每一次執行中都是**：排程永遠無法授予它們，所以想更改聯絡人的排程執行會等你。卡片會顯示新聯絡人、聯絡人目前的樣子與其變更，或要刪除的聯絡人。刪除聯絡人是**永久的**：Google 聯絡人不保留可還原的副本，卡片也會這樣註明。

其他八個從不詢問。

**把郵件存進你的檔案庫。**沒有專用的 Google 工具。代理以 `gmail_read` 讀取郵件，再以 `text_edit` 寫入文字，並遵守你一般的館員存取設定。

**HTML 郵件中的圖片。**在 `gmail_send` 或 `gmail_draft` 的 HTML `body` 中，代理把佔位符寫成 `<img>` 的來源來內嵌圖片：`<img src="archive:file/<file_id>" alt="...">` 是你自己檔案庫中的一個圖片檔，`<img src="archive:avatar" alt="...">` 是它自己的肖像：正在說話的館員的肖像（預設館員自己的圖，或自訂夥伴的第一張待機影格），一般助理則是 Apsor Archive 的預設頭像；`<img src="archive:user-avatar" alt="...">` 是你自己的頭像（你在使用者個人檔案上設定的頭像，只從你自己的帳號讀取）。如果你沒有設定頭像，那個 `<img>` 會改成以粗體文字顯示你的顯示名稱（或使用者名稱），不附加圖片，也不計入下方的上限；卡片會說明這一點。要不要加由代理決定；不會自動加上任何圖片。只有你自己目前、未刪除的檔案可以內嵌：其他帳號的檔案、分享給你的檔案、紙簍中的檔案，以及不是圖片的檔案都會被拒絕；放在 `<img>` 來源以外的佔位符、純文字內文，以及模型自己寫的任何 `cid:` 或 `data:` 來源也一樣。同一張圖用了幾次就附加幾份，每份有自己的 Content-ID、自己的檔名（`-2`、`-3`……），並帶一段讓位元組不同的簡短註解（像素完全相同），因為 Gmail App 會把同一個內嵌部分的第二次引用，或與前一份完全相同的內嵌部分，顯示成破圖，直到重新打開郵件；10 張的上限計算不同的圖，5 MB 的上限計算所有附加的部分。每張圖在寄出前都會重新編碼：套用 EXIF 方向，轉成 sRGB 後移除所有中繼資料（EXIF、GPS、色彩描述檔、註解），長邊縮到最多 1,600 px（絕不放大），並存成品質 82 的漸進式 JPEG；具有真正透明度的圖則存成最佳化的 PNG。兩種頭像（`archive:avatar` 與 `archive:user-avatar`）都會壓得更小：長邊最多 128 px，且一律存成 JPEG；透明的肖像會先鋪上中間色的羊皮紙底（`#d9cfbf`），因為手機郵件程式處理透明 PNG 時會出錯，而 Gmail App 的深色模式會反轉大部分是白色的圖片（約 5 KB）。每封 HTML 郵件也會保持淺色：內文沒提到 `color-scheme` 時，在 `<head>` 開頭加入 `color-scheme: light only`（兩個 `<meta>` 與一段 `:root` 樣式）；`<body>` 沒有自己的背景時，內容會包在明確的白色背景、深色文字的外框中，因為 Gmail App 會忽略這個宣告，把沒有背景色的郵件轉成深色。超過 1.5 MB 的圖會再以 1,200 px、品質 70 試一次，仍太大就拒絕；一封郵件最多 10 張、合計 5 MB。SVG 圖會由 `read_file` 使用的同一個沙箱渲染器點陣化。郵件以 `multipart/alternative` 寄出（先是純文字副本，再是 `multipart/related`，包含 HTML 與每張圖片，各為帶有自己隨機 Content-ID 的內嵌部分）；佔位符會變成 `cid:` 參照，回覆會保留在原討論串中。`gmail_send` 的卡片會列出每張圖片的預覽（檔案的縮圖、肖像或你的頭像）、像素尺寸與壓縮後的大小，且只儲存 id 與這些數字，絕不儲存位元組。

| 工具 | 參數 | 作用 |
|---|---|---|
| `gmail_search` | `query`（Gmail 搜尋語法，最多 500 字元，留空列出最新郵件）；`max_results`（1-25，預設 10）；`page_token` | 一次一頁，回傳郵件 id 與寄件者、主旨、日期、摘要與標籤 |
| `gmail_read` | `message_id` | 標頭、純文字內文（HTML 已轉換，最多 20,000 字元，被截斷時會標示）與附件清單 |
| `gmail_draft` | `to`、`cc`、`subject`、`body`（HTML 內文加 `html: true`）、`reply_to_message_id`；`draft_id` 用來取代草稿 | 建立或取代草稿。不會寄出；回覆草稿會留在原對話串 |
| `gmail_send` | `to`、`cc`、`subject`、`body`（HTML 內文加 `html: true`）；或 `reply_to_message_id`；或 `forward_message_id`（`body` 為附註）；或單獨的 `draft_id` | 寄出新郵件、串內回覆、轉寄文字，或已存的草稿。HTML 內文會附上一份純文字版本一起寄出；轉寄的附註維持純文字。最多 50 位收件人。附件不會轉寄，結果會註明 |
| `gmail_modify` | `message_id`；`add_labels`、`remove_labels`（各最多 20 個） | 封存（移除 `INBOX`）、標為已讀或未讀、加星號，或依名稱套用標籤 |
| `gmail_trash` | `message_id` | 把一封郵件移到 Gmail 垃圾桶，Gmail 會在 30 天後清空。不會永久刪除任何東西 |
| `calendar_list_events` | `time_min`、`time_max`、`query`、`calendar_id`（預設 `primary`）；`max_results`（1-50，預設 20）；`page_token` | 依時間順序列出活動，除非指定範圍，否則從現在起算；週期性活動逐一列出 |
| `calendar_create_event` | `summary`、`start`、`end`（整天活動用日期，或 ISO 8601 日期時間）；`description`、`location`、`attendees`、`time_zone`、`calendar_id` | 新增活動。沒有偏移量的日期時間需要 `time_zone` |
| `calendar_update_event` | `event_id` 與只要更改的欄位 | 更改一個活動的那些欄位 |
| `calendar_delete_event` | `event_id`、`calendar_id` | 刪除一個活動 |
| `contacts_search` | `query`（姓名、電子郵件、電話或機構，或其開頭；最多 200 字元）；`max_results`（1-30，預設 10） | 符合的聯絡人，含 `resource_name`、姓名、電子郵件、電話、機構與備註 |
| `contacts_list` | `max_results`（1-100，預設 50）；`page_token` | 依名字排序列出你的聯絡人，一次一頁 |
| `contacts_read` | `resource_name`（例如 `people/c123`，來自先前的結果） | 一位聯絡人 |
| `contacts_create` | `given_name`、`family_name`、`emails`、`phones`（各最多 10 個）、`organization`、`notes`；至少要有姓名、機構、電子郵件或電話其中之一 | 新增聯絡人 |
| `contacts_update` | `resource_name` 與只要更改的欄位 | 更改那些欄位；`emails` 與 `phones` 會取代整份清單，只設定姓名的一部分會保留另一部分。它會帶著聯絡人目前的 etag 送出，所以期間在別處被更改過的聯絡人會被拒絕，而不是被覆寫 |
| `contacts_delete` | `resource_name` | **永久**刪除一位聯絡人 |

日曆寫入會**通知賓客**：建立、更改或刪除活動時，Google 會寄信給任何與會者。聯絡人寫入不會通知任何人。聯絡人工具處理的是你自己的聯絡人（「我的聯絡人」及其標籤），不包括 Gmail 自行收集的「其他聯絡人」，也不包括工作目錄。

**錯誤。**`google_not_connected`、`google_reconnect_needed`、`google_token_revoked`、`google_scope_missing`、`google_not_found`、`google_invalid_request` 與 `google_api_error`。每個結果都會說明發生了什麼、使用者能怎麼做（通常是在連接器頁面重新連結）。代碼與解法請見 [Google 連接器：疑難排解](./google.md#疑難排解)。

---

## 排程

### `manage_schedule`

**用途。** 你的[每日排程](./agent.md#每日排程)：代理在設定的時間、各自在自己的對話中自行執行的常駐指示。代理可以在聊天中列出、建立、修改、暫停、恢復與刪除它們，例如「每天下午 3 點幫我收集關於 AI、Python 與 TypeScript 的英文新聞」。它們與**排程**頁面上的是同一批排程，規則也相同：只有預設（`daily`、`weekdays`、`weekly`、至少 5 分鐘的 `interval`、`once`）、一個 IANA 時區、每個帳號最多 50 個、名稱最多 120 個字元、指示不超過 root 在代理設定中設定的上限（`schedule_instruction_max_chars`，預設 10,000，最多 100,000）。這個工具呼叫的是排程 API 本身的服務，所以頁面會拒絕的呼叫在這裡也會被拒絕，並附上相同的說明。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `action` | `"list"`、`"get"`、`"create"`、`"update"` 或 `"delete"` | 是 | 無 |
| `schedule_id` | integer | `get`、`update` 與 `delete` | `list` 顯示的 id |
| `title` | string | `create` | 排程的名稱，最多 120 個字元；也是它的對話的標題 |
| `content` | string | `create` | 每次要做的事，最多為 `list` 顯示的上限（`content_limit`）；更長的內容會被拒絕並附上上限，而在較高上限下儲存的排程會繼續完整執行；要寫成完整的請求，因為執行時沒有人會回答問題；`update` 會整段取代它 |
| `recurrence` | `"daily"`、`"weekdays"`、`"weekly"`、`"interval"` 或 `"once"` | `create` | `daily` 與 `weekdays` 使用 `time_of_day`；`weekly` 使用 `time_of_day` 與 `weekdays`；`interval` 使用 `interval_minutes`；`once` 使用 `run_date` 與 `time_of_day`，只執行一次，之後自動關閉 |
| `time_of_day` | string | 日曆型預設或 `once` 時 | `time_zone` 中的當地 `HH:MM`（24 小時制） |
| `run_date` | string | 僅 `once` | `time_zone` 中的當地 `YYYY-MM-DD`；已經過去的日期與時間會被拒絕 |
| `weekdays` | integers | 僅 `weekly` | ISO 星期編號，1（星期一）到 7（星期日） |
| `interval_minutes` | integer | 僅 `interval` | 5 到 1,440，從儲存時起算 |
| `time_zone` | string | 否 | IANA 名稱，例如 `Asia/Taipei`。`create` 時省略，則採用本則訊息中你的瀏覽器時區，否則採用伺服器的 `APSOR_TIMEZONE` |
| `enabled` | boolean | 僅 `update` | `false` 暫停，`true` 恢復 |
| `request_mail_calendar_writes` | boolean | `create`、`update` | `true` 向你請求權限（見下文）；`false` 一次收回所有權限；省略則維持原狀（新排程沒有任何權限） |

`create` 需要 `title`、`content` 與 `recurrence` 及其時間欄位；`update` 只修改給定的欄位（新的 `recurrence` 從同一次呼叫的時間欄位開始）；所選動作不使用的引數會被拒絕（`invalid_tool_arguments`）。

**結果。** `list` 回傳 `<schedules count limit content_limit page>`（`content_limit` 是新的或修改過的排程目前可用的最長內容），每個排程一個 `<schedule id name recurrence time_zone enabled next_run auto_approve page>`，其指示為文字內容（列表中截至 600 個字元，結尾是 `<truncated limit_chars original_chars/>`；列表的註記說明修改前要先用 `get` 讀取全文，因為 `update` 會整段取代內容）。`get` 回傳 `<schedule_read>`，內含一個排程與其完整指示。`recurrence` 是白話的時間表（「每天 15:00」），`next_run` 是以排程自身時區表示的下一次定期執行，格式為 ISO 8601（暫停時不存在），`page` 是該排程在排程頁面上的位址（`/schedules/<id>`）。`create` 與 `update` 回傳 `<schedule_created>`／`<schedule_updated>`，附上完整的排程與一則說明它已在排程頁面上的註記；`delete` 回傳 `<schedule_deleted id name>` 與一則說明它的對話仍留在聊天中的註記。聊天卡片會重新整理排程頁面。

**郵件與日曆權限。** 可以允許排程的執行不經卡片採取平常會詢問的五個 Google 動作（`gmail_send`、`gmail_trash`、`calendar_create_event`、`calendar_update_event`、`calendar_delete_event`）中的每一項；見[排程執行中的核准](./agent.md#排程執行中的核准)。模型永遠無法授予它們：這個工具沒有這樣的引數。使用 `request_mail_calendar_writes: true` 時，呼叫會等待**整個請求一張核准卡片**。卡片顯示呼叫完成後排程的樣子（名稱、指示、時間表、時區、狀態、下一次執行；修改會把每個變更的欄位以修改前與修改後並列），以及五個動作，因為是代理請求的，所以全部已勾選，並附上排程頁面所顯示的風險警告。你取消勾選不想要的項目，然後按一次**核准**：排程會以恰好被勾選的動作建立或修改（全部不勾選則不帶任何動作套用）。**拒絕**則什麼都不套用；模型會被告知它可以不帶這個請求再呼叫一次。`false` 不需要卡片，因為收回權限永遠是安全的。

**排程自己的執行只能列出與讀取。** 在排程啟動的執行中（`agent_run.origin = 'schedule'`），`create`、`update` 與 `delete` 會回傳錯誤且不做任何修改，因此排程永遠無法自行建立或修改排程。後端依據執行列決定這一點，絕不依據引數。

**錯誤。** `invalid_tool_arguments`（該動作的形式）、`agent_schedule_invalid_error`（排程 API 拒絕的欄位：時區、時間格式、預設使用的欄位、長度）、`agent_schedule_limit_error`（已有 50 個）、`agent_schedule_not_found_error`（你的帳號中沒有這個排程）、`agent_schedule_run_write_error`（排程自己的執行）、`approval_required`（權限請求未經你核准就到達工具），以及 `schedule_request_rejected`（你拒絕了卡片）。

```json
{ "action": "create", "title": "AI news", "content": "Collect today's English news about AI, Python, and TypeScript and summarise it in a short list with links.", "recurrence": "daily", "time_of_day": "15:00" }
```
```json
{ "action": "update", "schedule_id": 3, "enabled": false }
```

---

## `run_code` 與工具搜尋

**用途。** 過長的工具清單每一輪都會占用上下文，而需要多個工具的任務，每次呼叫都要讓模型來回一趟。模型一律只拿到一個工具 `run_code`，並撰寫一段簡短的 Python 程式，透過三個非同步函式取得其他每個工具（內建或 MCP）。彼此獨立的呼叫以 `asyncio.gather` 一起執行，對結果的迴圈、篩選與計算都在程式內進行，而不是在上下文中。歷史中直接呼叫工具，或呼叫已退役的提供者工具 `search_tools`、`get_tools` 與 `call_tool` 的舊對話，會依儲存的原樣重播。

| 參數 | 型別 | 必填 | 預設／範圍 |
|---|---|---|---|
| `code` | string | 是 | Python 原始碼，預設 1–100,000 個字元（`APSOR_AGENT_CODE_MAX_CHARS`）；`await` 可在最上層使用 |

**沙箱。** 程式在 [Monty](https://github.com/pydantic/monty) 中執行；Monty 是 Pydantic 以 Rust 撰寫的 Python 直譯器（`pydantic-monty`，在 `backend/uv.lock` 中固定版本並鎖定雜湊），並在 worker 子行程中執行。每次執行都使用全新的 worker，並從零開始：變數不會延續到下一次 `run_code`。沒有檔案系統、網路、環境或子行程的存取；嘗試存取會在程式內引發錯誤。可使用 `json`、`re`、`math`、`datetime`、`collections` 與 `asyncio`。`asyncio.sleep` 會立即返回。

**主機函式。** 工具說明以 Python stub 的形式列出它們：

| 函式 | 回傳 | 說明 |
|---|---|---|
| `search_tools(query, limit=10)` | 由 `{"id", "purpose"}` 組成的 `list[dict]`，最佳者在前（MCP 結果還帶有 `source`、`runs`） | `limit` 為 1–30；預設為 `APSOR_AGENT_TOOL_SEARCH_MAX_RESULTS`。 |
| `get_tools(ids)` | `list[dict]`，每個 id 一筆：`id`、`description`、`parameters`（JSON schema） | 最多 20 個 id。MCP 工具保留 `mcp` 的不受信任標示與 `runs` 提示；未知的 id 會就地以 `error` 回應。 |
| `call_tool(id, arguments)` | `str`，工具的結果文字 | 依 id 執行一個工具。 |

**工具 id。** 內建工具的 id 就是其名稱，例如 `read_file`。MCP 工具的 id 是 `mcp.<server>.<tool>`。`mcp` 工具與這三個主機函式本身絕不會成為 id。該次執行中被隱藏的工具（例如沒有提供者時的網路工具，或處於待核准、Off，或所屬伺服器已停用的 MCP 工具）絕不會被搜尋到，也無法被呼叫。

**排序。** 查詢與每個工具（id、用途、描述，以及參數名稱與描述）都會被嵌入；向量排序會與同一批文字上的 BM25 排序以倒數排名融合（RRF）合併，回傳前 N 筆。沒有分數門檻。未設定嵌入模型或嵌入失敗時，只用 BM25 排序。

**呼叫如何執行。** `call_tool(id, arguments)` 走的路徑與直接呼叫完全相同：`call_tool("read_file", A)` 執行 `read_file(A)`，`call_tool("mcp.weather.forecast", A)` 執行 `mcp(server="weather", tool="forecast", arguments=A)`。引數驗證、帳號開關、MCP 權限、配額、速率限制，以及擁有者的 RLS 工作階段都不變，MCP 結果在回傳的文字中也保留其不受信任標示。失敗的呼叫會在程式內引發例外，程式可以捕捉它：引數無效為 `ValueError`，未知的 id 為 `LookupError`，核准被拒絕為 `PermissionError`，其他情況為 `RuntimeError`；訊息就是工具的錯誤說明。未被捕捉的例外會結束程式，並在其結果中回報。

**上限。** 每次執行：30 秒的執行時間（等待工具的時間不計入）、256 MiB 的 heap、遞迴深度 200、100 次主機函式呼叫，以及 64,000 個字元的列印輸出（其餘部分會被捨棄並附上註記）。相關設定見 `configuration.md`。達到時間或記憶體上限，或其 worker 當機的執行會被停止，其 worker 會被丟棄，結果為錯誤；每個程序同時最多執行 `APSOR_AGENT_CODE_WORKERS` 個程式，等待空閒 worker 達 30 秒的執行會以忙碌失敗。

**結果。** `<tool_result>` 包著一個 JSON 物件：`output`（程式列印的內容）、`result`（最後一個運算式的值，不為 `None` 時）、`error`（未捕捉的例外或達到的上限，附上診斷資訊）與 `notes`；什麼都沒有時為 `{}`。JSON 會被截斷至工具結果的額度。巢狀呼叫回傳的第一張圖片（例如帶 `read_image` 的 `read_file`）會附加到 `run_code` 的結果；之後的圖片會被略去並附上註記。

**錯誤。** `invalid_tool_arguments`（沒有 `code` 字串）、`code_syntax_error`、`code_runtime_error`（未捕捉的例外）、`code_timeout`、`code_memory_limit`、`code_crashed`、`code_busy` 與 `code_limit`（其他沙箱上限）。

**你會看到什麼。** 每個 `run_code` 步驟是一行摘要：「工具調用指令 · 呼叫 2 個工具」（執行中是「正在執行工具調用指令…」，失敗時是「工具調用指令執行失敗」）。展開後會顯示程式（等寬字型，附複製按鈕）、它印出的內容與最後的值（各自只先顯示開頭幾行，可按「顯示全部輸出」）、它的錯誤、它查閱過的工具，以及完整的原始紀錄；只有執行中預設展開，其他時候（包括失敗）都收合。程式所做的每個工具呼叫依執行順序以該工具平常的卡片接在這一行之後，與它同一層，不會被收合；它查閱工具的步驟（`search_tools`、`get_tools`）則改在這一行裡註明。這些巢狀步驟會儲存為模型永遠不會收到的工具結果：模型只看到自己的 `run_code` 呼叫與那一個結果，因此上下文維持只增不改。

**核准。** `run_code` 本身從不詢問。需要核准的巢狀呼叫會暫停程式：直譯器會被傾印並儲存在待決核准上（`agent_approval.sandbox_snapshot`，僅擁有者；見 `data-model.md`），你會看到該巢狀呼叫平常的核准卡片與相同的預覽，程式那一列則顯示「工具調用指令等待你的核准」並收合，工具數量也算入等待中的呼叫；核准後，呼叫就在同一列底下執行。核准時，呼叫會在新的工作階段中執行，程式則帶著呼叫結果在新的沙箱中還原；拒絕時，會在程式內以平常的拒絕文字引發 `PermissionError`。程式一起啟動的呼叫會先完成；一次只詢問一個暫停的呼叫，之後的呼叫會成為下一個核准。暫停和每個核准一樣能撐過重新啟動。在 agent 自己的壓縮回合中沒有任何東西能詢問，因此這樣的呼叫會改為引發 `PermissionError`。

```json
{ "code": "hits = await search_tools(\"weather forecast\")\nprint(hits)" }
```
```json
{ "code": "import asyncio\nfirst, second = await asyncio.gather(\n    call_tool(\"read_file\", {\"file_id\": 12}),\n    call_tool(\"read_file\", {\"file_id\": 13}),\n)\nprint(first[:2000])\nprint(second[:2000])" }
```

**嵌入向量。** 內建工具的向量按需計算，並以嵌入模型、維度與工具索引文字的雜湊為鍵，快取在程序記憶體中。MCP 工具的向量儲存在 `mcp_server_tool` 資料列上，當模型、維度或工具定義改變時才延後重新嵌入（見 `data-model.md`）。

---

## 詞彙表

- **Chunk：** 檔案擷取文字中的一個段落；搜尋與讀取的單位。
- **引用標籤（Citation label）：** `[file:id#chunk]`、`[memory:id]`、`[history:id]`、`[web:wN]`：從答案指向其來源的標記。
- **Verbatim（逐字）：** 結果中的文字就是其字元範圍上儲存的確切文字，可安全複製進 `text_edit`。
- **指紋（Fingerprint）：** 核准卡片所示內容的短雜湊；指紋改變會使已核准的呼叫以 `approval_stale` 拒絕。
- **紙簍（Paper basket）：** 軟刪除區；在使用者永久刪除之前，項目都能還原。
- **Scope `self`：** agent 自己的記憶池（它儲存的記憶，加上其故事語言的唯讀故事記憶，以及館員發言時，她為這個人寫下的唯讀人生故事）。
- **CDATA：** 一種 XML 區段（`<![CDATA[ ... ]]>`），可攜帶含未跳脫 `<` 或 `&` 的文字。
