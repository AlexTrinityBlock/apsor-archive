# 資料模型

本頁說明 Apsor Archive 的 PostgreSQL 資料庫中的每一張資料表：它存放什麼、誰可以讀寫、與其他資料表如何連結。內容同時寫給好奇的讀者與開發者，因此每個章節都先講概念，再列出精確名稱。資料表由 `backend/app/module/*/model/` 中的 SQLAlchemy 模型定義，並由 `backend/alembic/versions/` 中的 Alembic 版本（revision）建立。

延伸閱讀：[系統架構](./architecture.md)（各元件如何配合）、[安全性](./security.md)（威脅模型）、[功能](./features.md)（產品能做什麼）。

## 目錄

1. [概觀](#概觀)
2. [存取類別](#存取類別)
3. [結構變更如何進行](#結構變更如何進行)
4. [1. 身分與設定](#1-身分與設定)
5. [2. 檔案庫的檔案與資料夾](#2-檔案庫的檔案與資料夾)
6. [3. 檢索索引](#3-檢索索引)
7. [4. 記憶與摘要](#4-記憶與摘要)
8. [5. 匯入與維護工作](#5-匯入與維護工作)
9. [6. 紙簍、分享與清理](#6-紙簍分享與清理)
10. [7. 代理人對話](#7-代理人對話)
11. [8. 代理人工具與整合](#8-代理人工具與整合)
12. [9. 夥伴與圖書館員](#9-夥伴與圖書館員)
13. [10. 供應商與全域設定](#10-供應商與全域設定)
14. [詞彙表](#詞彙表)

## 概觀

**資料庫裡有什麼。** PostgreSQL 17 是系統所知一切事物的唯一真實來源：帳號、檔案與資料夾清單、從檔案切出的可搜尋文字片段、記憶、代理人（agent）的對話、背景工作狀態，以及各項設定。它**不**存放你的原始檔案。你上傳的 PDF、照片或試算表，其位元組會存放在本機磁碟、私有的 Cloudflare R2 儲存貯體，或相容 S3 的儲存貯體（每個檔案由 `file.storage_backend` 決定）。資料庫只保存指向這些位元組的指標（`file.storage_key`），以及由它們衍生出的所有內容。PostgreSQL 中僅有的二進位資料都很小：檔案縮圖（每張最多 32 KiB，存於 `file_thumbnail.data`）與加密後的供應商金鑰。Valkey（快取與進度匯流排）和 RabbitMQ（選用的 worker 喚醒提示）都是可拋棄的，不保存任何真實資料；請見[系統架構](./architecture.md)。

**每筆私有資料列只有一位擁有者。** Apsor Archive 是為家庭或小型團隊設計，每個人都有私有的檔案庫。因此幾乎每張資料表都有 `user_id` 欄位，標明該資料列屬於哪一個帳號。這道界線由 PostgreSQL 本身以資料列層級安全性（RLS，下文說明）強制執行，而不只靠應用程式程式碼。

**範例。** 你上傳 `/Trips/Italy/itinerary.pdf`（30 頁）。原始位元組會存放到物件儲存的不透明金鑰下，例如 `users/<user_id>/files/ab/<32 個十六進位字元>.pdf`。資料庫則會得到：

- 一筆 `file` 資料列（版本、路徑、大小、雜湊與儲存金鑰），
- 在 worker 讀取並建立索引期間，一筆 `file_ingest_job` 資料列，
- 約 40 筆 `chunk` 資料列（可搜尋的片段，各自帶有向量嵌入），
- 一筆 `file_thumbnail` 資料列（小預覽圖）。

這一切都標有你的 `user_id`，因此其他帳號完全看不到。

**資料表如何分組。** 61 張應用程式資料表分成十組，即下方的編號章節。第 62 張資料表 `alembic_version` 屬於遷移工具。

| # | 群組 | 資料表 |
|---|------|--------|
| 1 | 身分與設定 | `app_user`、`user_session`、`user_profile_card`、`frequently_used_prompt`、`librarian_access` |
| 2 | 檔案庫的檔案與資料夾 | `file`、`folder`、`file_thumbnail` |
| 3 | 檢索索引 | `chunk` |
| 4 | 記憶與摘要 | `memory`、`memory_summary` |
| 5 | 匯入與維護工作 | `file_ingest_job`、`file_index_rebuild_job`、`url_download` |
| 6 | 紙簍、分享與清理 | `trash_entry`、`file_share`、`storage_cleanup_run`、`storage_cleanup_notice`、`storage_cleanup_tombstone` |
| 7 | 代理人對話 | `account_chat_endpoint_grant`、`agent_conversation`、`agent_entry`、`agent_run`、`agent_approval`、`chat_upload_backfill`、`agent_web_source`、`saved_question`、`agent_schedule` |
| 8 | 代理人工具與整合 | `mcp_server`、`mcp_server_tool`、`mcp_lan_host`、`connector_oauth_client`、`connector_connection`、`auth_identity`、`connector_oauth_state` |
| 9 | 夥伴與圖書館員 | 19 張 `companion*` 資料表 |
| 10 | 供應商與全域設定 | `chat_provider_config`、`embedding_provider_config`、`web_search_provider_config`、`web_fetch_provider_config`、`provider_error_notice`、`agent_config`、`ingest_config`、`file_index_config`、`vector_search_config`、`system_prompt_section` |

整體概況，以一張圖表示：

```text
                         app_user（身分，不受 RLS 管轄）
                              |  下列幾乎每筆資料列都有 user_id
   +--------------+-----------+-------------+------------------+
   |              |                         |                  |
 file/folder   memory/summary        agent_conversation    companion*
   |              |                         |
   +----> chunk <-+----- 對話歷史視窗 ------+   （唯一的檢索資料表，
            |                                     依 source_kind 多型）

 全域設定（所有人可讀，僅 root 可寫）：供應商、限制值、
 提示詞區段、夥伴世界內容、MCP 區域網路允許清單。
```

## 存取類別

每張資料表都恰好屬於一個存取類別，類別決定誰能讀寫它。每次執行測試時，`backend/tests/conftest.py` 中的結構 fixture 都會檢查這個分類（`PRIVATE_TABLES`、`GLOBAL_TABLES` 與其他清單），所以新資料表不可能在沒有刻意選擇類別的情況下上線。

**白話說明資料列層級安全性。** 資料列層級安全性（RLS）是 PostgreSQL 的功能，會在資料表上掛一道篩選條件：不論應用程式送出什麼 SQL，查詢都只能看到（或修改）篩選條件允許的資料列。此處的篩選條件會比對資料列的 `user_id` 與應用程式在每個資料庫交易開頭設定的 `app.user_id`。請求與限定範圍的 worker 工作都以低權限、不可登入的資料庫角色 `apsor_app` 執行，私有資料表使用 `FORCE ROW LEVEL SECURITY`，並採預設拒絕：沒有符合的政策就看不到任何資料列。交易區域設定會在 commit 或 rollback 時消失，因此連線池中的連線不會把某位使用者的身分帶進下一個請求。工作階段輔助函式位於 `backend/app/infrastructure/database/session.py`。

| 類別 | 資料表 | 誰能讀 | 誰能寫 |
|------|--------|--------|--------|
| **私有，僅擁有者** | 大多數檔案庫、記憶、工作、代理人、MCP、Google 連線（`connector_connection`）與夥伴資料表 | 擁有的帳號 | 擁有的帳號 |
| **身分驗證** | `app_user`、`user_session`、`auth_identity`、`connector_oauth_state` | 不受 RLS 管轄（見下文） | 驗證服務與 root 的帳號管理 |
| **擁有者可讀、root 可寫** | `account_chat_endpoint_grant` | 擁有的帳號 | 僅 root |
| **全域設定** | 供應商資料表、`agent_config`、`ingest_config`、`file_index_config`、`vector_search_config`、`system_prompt_section`、`provider_error_notice`、`mcp_lan_host`、`connector_oauth_client`，以及夥伴世界資料表 | 每個已登入的請求 | 僅 root |
| **僅限 root** | `storage_cleanup_run` | 僅 root | 僅 root |
| **管理員代管的私有資料** | `companion_account_policy`、`companion_user_config`、`companion_admin_story_override` | 擁有的帳號（唯讀） | root，須在夥伴管理範圍內 |
| **稽核** | `companion_admin_access_log` | root，須在夥伴管理範圍內 | 僅限由 root 在夥伴管理範圍內附加寫入 |

### 私有的僅擁有者資料表

每個資料列都有 `user_id bigint NOT NULL`（唯一例外是下文的故事記憶）。名為 `<table>_owner` 的政策只在 `user_id` 等於交易的 `app.user_id` 時才允許 `ALL` 指令，`USING` 與 `WITH CHECK` 子句皆然，因此帳號既看不到、也無法替別人建立資料列。

父子資料列以**複合 `(id, user_id)` 外鍵**連結。例如 `chunk.rebuild_job_id` 搭配 `user_id` 指向 `file_index_rebuild_job(id, user_id)`，而 `file.supersedes_file_id` 搭配 `user_id` 指向 `file(id, user_id)`。由於擁有者是鍵的一部分，即使不依賴 RLS，資料列也無法參照屬於其他帳號的父資料列。因此每個父資料表都宣告唯一約束，例如 `uq_file_id_user_id`。只該清除連結的刪除行為使用 PostgreSQL 的欄位清單語法，例如 `ON DELETE SET NULL (supersedes_file_id)`，所以擁有者欄位永遠不會被設為空值。

帳號會先被停用（`app_user.disabled_at`）。之後根帳號可以永久刪除已停用的一般帳號（`POST /api/v1/accounts/{user_id}/delete`，需再次輸入該帳號的使用者名稱與根帳號密碼）。帳號私人資料列指向 `app_user` 的每個外鍵都是 `ON DELETE CASCADE`，因此刪除 `app_user` 那一列會在同一筆交易中移除整個典藏；儲存的物件（檔案位元組、夥伴畫格、頭像）會在該交易中列出，並在提交後刪除。只要背景工作者仍持有該帳號的工作，刪除就會被拒絕。指向根帳號的兩個外鍵（`app_user.created_by_user_id` 與 `companion_admin_access_log.actor_user_id`）維持 `ON DELETE RESTRICT`，根帳號本身無法刪除。

### 不受 RLS 管轄的身分驗證資料表

`app_user`、`user_session`、`auth_identity` 與 `connector_oauth_state` 刻意不使用 RLS。登入時必須先查詢使用者名稱，再查詢 session cookie，此時還沒有任何使用者上下文，資料庫無從知道「是誰在問」。這些資料表保存的是身分而非檔案庫內容。session 只儲存 cookie 權杖的 SHA-256 雜湊，待處理的 Google 登入也只儲存其 `state` 的雜湊。接觸這些資料表的程式路徑很小，位於 auth 模組中。

### 全域設定資料表

整個部署共用的設定（供應商端點、執行期限制、提示詞區段、夥伴世界文字）不屬於任何帳號。每張這類資料表有兩條政策：`<table>_read` 讓任何請求都能讀取，`<table>_root_write` 只讓 `app.user_role` 為 `root` 的交易寫入。因此一般帳號可以讀取塑造自己體驗的設定，卻無法更改。這些資料表中的 API 金鑰一律加密儲存，絕不以明文傳回。

### 僅限 root 的資料表

`storage_cleanup_run` 只有一條 `storage_cleanup_run_root` 政策，所有指令都要求 `app.user_role = 'root'`。它是管理員儲存空間清理的稽核帳本，只存各帳號的計數，絕不存檔名、路徑或內容。請見[第 6 節](#6-紙簍分享與清理)。

### 共用的故事記憶資料列（`user_id IS NULL`）

圖書館員有一份所有帳號都能讀的共用故事。這些資料列放在同樣的 `memory` 與 `chunk` 資料表中，但**沒有擁有者**：`user_id IS NULL`。檢查約束把這兩項事實綁在一起（`memory.story_global`：`(subject = 'story') = (user_id IS NULL)`，`chunk` 對 `source_kind = 'story_memory'` 也有相同規則）。額外的政策（`memory_story_read`、`chunk_story_read`）讓任何已登入帳號只能 `SELECT` 無擁有者的資料列，而 `*_story_root_write` 只讓 root 寫入。擁有者政策仍涵蓋其他一切，所以帳號自己的資料列不會變成無擁有者，一般帳號也永遠無法寫入故事資料列。

### 人生故事與夥伴管理範圍（`subject = 'life_story'`）

圖書館員為某個帳號寫下的人生故事，是該帳號自己的 `memory` 資料列，`subject = 'life_story'`：它永遠有擁有者，因此和任何私有資料列一樣受擁有者政策涵蓋。這是繼 `file_share` 與故事記憶之後，第三個經擁有者核准的共用例外：**夥伴管理範圍，僅限 `subject='life_story'`，只能讀取與更新，並留下紀錄**。`memory` 上的兩條額外政策 `memory_life_story_admin_read`（`SELECT`）與 `memory_life_story_admin_update`（`UPDATE`，`USING` 與 `WITH CHECK` 使用同一條件）只在 `app.user_role = 'root'`、`app.admin_scope = 'companion'` 且 `subject = 'life_story'` 時生效。它們永遠不會比對到 `user`、`agent` 或 `story` 資料列，沒有新增或刪除政策（root 的刪除是設定 `deleted_at` 的軟刪除），`chunk` 上也沒有：root 能讀取與編輯人生故事的文字，但永遠碰不到它的視窗或嵌入。兩個資料列觸發器在每個工作階段都成立，遷移角色也不例外。`memory_identity_fixed`（BEFORE UPDATE）拒絕任何對 `user_id` 或 `subject` 的變更，因此沒有記憶能移到其他擁有者或主體。`memory_life_story_guard`（BEFORE INSERT、UPDATE、DELETE）拒絕對人生故事的每一次寫入，只有夥伴流程的寫入者例外（它設定交易範圍內的 `app.life_story_writer = 'worker'`，僅有 `LifeStoryMemoryRepository` 在擁有者的工作階段中這麼做），以及在夥伴管理範圍內只變更 `title`、`content`、`updated_at` 與 `deleted_at` 的更新。擁有者、代理人，以及該範圍外的 root 都會被拒絕（`life_story_read_only`）。移除軟刪除故事的記憶，以及編輯後重新切分視窗，都以 `companion_story_job` 中的 `sync` 工作進行，由 worker 在擁有者自己的工作階段中執行。每一次全文讀取與每一次編輯都會附加記錄到 `companion_admin_access_log`。

### 唯讀檔案分享（`file_share` 與收件者範圍）

擁有者可以把單一檔案或單一資料夾子樹以唯讀方式分享給指定帳號。這項授權就是一筆 `file_share` 資料列。收件者只能透過「與我分享」服務讀取被分享的資料列，該服務會在自己的陳述式期間設定交易設定 `app.share_scope = 'recipient'`（`session.py` 中的 `share_recipient_scope`）。只有此時，三條僅限 `SELECT` 的政策才會生效：`file` 上的 `file_share_read`、`folder` 上的 `folder_share_read`，以及 `chunk` 上的 `chunk_share_read`。最後一條（擁有者的決定，2026-12-07）讓收件者可以搜尋被分享的檔案：它只放行一個目前、未刪除、且有有效分享涵蓋的檔案的目前、非暫存 `source_kind = 'file'` 片段，並與 `file_share_read` 共用同一個述詞函式 `file_share_covers(owner, file_id, path)`。嵌入存放在 `chunk` 上，所以不牽涉其他資料表。其他資料表都沒有分享政策，所以時間軸、記憶、摘要、對話歷史與對話都不會暴露其他帳號的資料列。`file_share` 本身有擁有者政策，並加上 `file_share_recipient_read`，讓收件者看得到寄給自己的授權。

### 夥伴管理範圍

root 可以為每個帳號設定夥伴功能，這需要接觸屬於這些帳號的資料列。在 `/api/v1/admin/companions` 之下，root 的交易還會帶有 `app.admin_scope = 'companion'`（`apply_admin_scope`；除非角色已經是 `root`，否則它會拒絕，因此被代理登入的工作階段永遠無法開啟它）。該範圍只會開啟夥伴資料表上名為 `<table>_companion_admin` 的額外政策：`companion_bond`、`companion_story`、`companion_story_job`、`companion_generated_story`（所有指令）、`companion` 與 `companion_preference`（唯讀，讓 root 能看到自訂夥伴名稱），以及管理員代管的資料表。在 `memory` 上它只開啟人生故事資料列（讀取與更新，見上文）；它不開啟任何其他檔案庫資料表，也不開啟任何片段。root 每一次讀取人生故事全文、每一次對個別帳號夥伴設定的變更，都會附加記錄到 `companion_admin_access_log`，帳號的夥伴頁面也會明說這件事。

### 代理登入（impersonation）

root 可以刻意以另一個帳號的身分登入以協助排除問題。這是受信任的復原功能，而不是 RLS 的例外：root 啟動一個*有標記*的工作階段（`user_session.impersonator_user_id` 設為 root 的 id），此後每項授權決定都由**目標帳號的角色與 `user_id`** 驅動，因此該工作階段看到的恰是該帳號所見，也無法開啟管理範圍。回到 root 需要再次輸入 root 密碼。代理登入對使用者是看得見的。root 是整個部署中信任度最高的憑證；RLS 描述的是一般運作時帳號之間如何分隔，不應被理解為防範惡意 root 的保護。

### Worker 工作階段

背景 worker 需要跨所有帳號尋找工作（下一個排隊的工作、租約過期的工作）。它們用具特權的維護工作階段完成這件事，該工作階段只回傳 id，接著切換到工作擁有者的限定範圍工作階段去做真正的事。維護工作階段從不讀取或更動其他擁有者的私有內容。請見 `session.py` 中的 `maintenance_session`。

## 結構變更如何進行

結構以 **Alembic** 做版本管理。遷移工具會多建一張資料表 `alembic_version`，只有一列，記錄最新已套用版本的 id；它是記帳用途，不是應用程式資料。模型的變更要在 `backend/alembic/versions/` 中有對應的版本做出同樣變更才算完成（目前約有 90 個版本，串成單一鏈）。版本除了欄位與索引，也包含資料列層級安全性的角色、授權與政策。新的私有資料表需要 `user_id`、擁有者安全的複合外鍵、RLS 政策、給 `apsor_app` 的授權，以及測試 fixture 資料表分類中的一個項目；新的全域設定資料表需要「所有人可讀、root 可寫」的政策。測試套件會對可拋棄的資料庫執行整條 Alembic 鏈並驗證政策，但升級與降級仍應在開發資料庫上試一次。請見[開發指南](./development.md)。

---

## 1. 身分與設定

*帳號是誰、如何登入，以及每個人自己的偏好。*

```text
app_user 1 ---- * user_session          （cookie 工作階段，可含代理登入者）
   |  1 ---- * user_profile_card
   |  1 ---- * frequently_used_prompt
   |  1 ---- 0..1 librarian_access
   *----> chat_provider_config           （四個端點欄位，見第 10 節）
```

### `app_user`

- **用途：** 每個帳號一列；同時保存該帳號的配額、用量計數、AI 端點指派與頭像參照。
- **存取：** 身分驗證資料表，不受 RLS 管轄。root 透過 API 管理帳號。
- **重要欄位：**
  - `username`（唯一，最多 64 字元，不可變）、`display_name`（1 到 80 字元）、`password_hash`、`role`（`root` 或 `user`）。
  - 生命週期：`is_active`、`disabled_at`（有檢查約束把兩者綁在一起：啟用就不能有 `disabled_at`）、`must_change_password`、`password_changed_at`、`created_by_user_id`、`last_login_at`。
  - `story_locale`（`en`、`zh-TW` 或 `zh-CN`）：此帳號所讀的圖書館員故事所用語言。
  - 用量計數：`prompt_tokens`、`completion_tokens`、`total_tokens`、`cached_tokens`、`api_calls`、`agent_turns`、`embedding_characters`、`web_search_calls`、`web_fetch_calls`、`last_agent_activity_at`（皆為非負數）。
  - 各類別配額（`chat`、`embedding`、`web_search`、`web_fetch`）：`*_enabled`、`*_granted`（NULL 代表無限制），以及 `*_used_before_reset`，即上次管理員重設時記下的終身計數，因此目前週期用量為終身計數減去此值。
  - AI 端點欄位：`chat_provider_config_id`（主要）、`aux_provider_config_id`（輔助）、`chat_backup_provider_config_id`、`aux_backup_provider_config_id`、`schedule_provider_config_id`（排程插槽）與 `schedule_backup_provider_config_id`，另有 `chat_compaction_threshold_tokens`（1,000 到 1,000,000）。帳號只儲存端點 id，絕不儲存模型、推理強度或金鑰。輔助或排程欄位為 NULL 時繼承主要端點（排程備援為 NULL 時，只有在排程插槽繼承時才繼承主要備援）；刪除端點會把指名它的欄位設為 NULL（`ON DELETE SET NULL`）。
  - 頭像：`avatar_storage_backend`、`avatar_storage_key`、`avatar_sha256`、`avatar_updated_at`，必須全部設定或全部為 NULL。
- **不變式：** 恰好一個 root，由部分唯一索引 `uq_app_user_single_root`（`role` 且 `role = 'root'`）強制。帳號只會停用，不會刪除。
- **連結：** 透過 `user_id` 成為幾乎所有其他資料表的父表；它參照 `chat_provider_config`（身分驗證切片通往知識切片的唯一結構連結）以及自身（`created_by_user_id`）。

### `user_session`

- **用途：** 一次瀏覽器登入。
- **存取：** 身分驗證資料表，不受 RLS 管轄。
- **欄位：** `token_hash`（cookie 權杖的 SHA-256，唯一；權杖本身絕不儲存）、`user_id`、`impersonator_user_id`（僅在有標記的代理登入工作階段設定）、`created_at`、`expires_at`、`last_seen_at`。
- **連結：** `user_id` 與 `impersonator_user_id` 都參照 `app_user`（`ON DELETE CASCADE`）。

### `user_profile_card`

- **用途：** 簡短、有順序的卡片（「關於我」、「我喜歡的回答方式」），向代理人描述這個帳號。整組卡片會在新對話建立時，以 `user_profile` 區段凍結進去。
- **存取：** 僅擁有者。
- **欄位：** `title`（1 到 120 字元）、`content`（1 到 2000）、`sort_order`（非負數）。
- **連結：** `user_id` 參照 `app_user`（`CASCADE`）。

### `frequently_used_prompt`

- **用途：** 帳號在空白聊天頁看到的快捷提示。
- **存取：** 僅擁有者。
- **欄位：** `title`（1 到 80）、`prompt_text`（1 到 4000）、`sort_order`。服務層限制每個帳號最多 20 列（`MAX_FREQUENT_PROMPTS`）。id 是 `GENERATED BY DEFAULT AS IDENTITY` 值，PostgreSQL 永不重複使用，因此過期的瀏覽器分頁不會不小心編輯到剛建立的提示。

### `librarian_access`

- **用途：** 帳號針對圖書館員更動檔案庫時「先問我」的開關。
- **存取：** 僅擁有者；root 沒有跨帳號檢視。
- **欄位：** `user_id`（主鍵，所以每個帳號至多一列）、`ask_before_write`、`ask_before_move`、`ask_before_trash`（預設皆為 false）。沒有這一列代表所有開關都關閉。開關只決定圖書館員是先問人還是自動執行；無論哪一種，圖書館員都能做這三種變更。

---

## 2. 檔案庫的檔案與資料夾

*檔案庫：有哪些檔案、放在哪裡、位元組在哪裡。*

```text
folder（樹狀，parent_id）         file（每個版本一列）
   path "/Trips/Italy"   ...     raw_file_path "/Trips/Italy/itinerary.pdf"
                                    |  supersedes_file_id -> 較舊版本
                                    |  1 ---- 0..1 file_thumbnail
                                    |  trash_entry_id -> trash_entry（第 6 節）
```

### `file`

- **用途：** 檔案庫中每個已儲存**版本**一列。
- **存取：** 僅擁有者，另有給分享收件者的唯讀 `file_share_read` 政策（在收件者範圍下，僅限目前且未刪除的被分享資料列）。
- **重要欄位：**
  - 身分與位置：`raw_file_path`（可見路徑）、`file_name`、`extension`、`mime_type`、`size_bytes`、`content_hash`（SHA-256 十六進位）。
  - 位元組：`storage_key` 與 `storage_backend`（`local`、`r2` 或 `s3`）。金鑰是不透明的（`users/<user_id>/files/<2 個十六進位>/<32 個十六進位><副檔名>`，由 `FileService.new_storage_key` 產生），所以移動或重新命名檔案只會改變 `raw_file_path`，不會動到位元組。檢查約束要求 `storage_key` 與 `storage_backend` 必須同時設定或同時為 NULL。
  - 版本管理：`version`（至少 1）、`supersedes_file_id`（前一版本）、`is_current`、`deleted_at`（軟刪除）、`trash_entry_id`。
  - 衍生內容：`ai_summary`、`ai_tags`、`document_type`、`extraction_method`、`total_chunks`。
  - 索引狀態：`chunk_profile`（目前片段切分時所用的形狀：`windows:256:32:w1`；任何其他值代表該檔案在視窗之前切分，在重建重新切分之前都視為過期）、`page_index_version`（NULL 代表片段早於頁碼功能）、`staging_token`（worker 尚未發布的版本等待期間設定；用來隔離重試與過期的 worker）。
  - 視覺：`vision_prompt_sha256`、`vision_prompt_mode`（`image` 或 `document`）、`vision_description_language`，記錄圖片或掃描文件是如何被描述的。
- **不變式：** 部分唯一索引 `uq_file_current_path` 讓每個 `(user_id, raw_file_path)` **只能有一個目前且未刪除的版本**。重新上傳同一路徑會插入新資料列並把舊資料列標為非目前；id 永不重複使用，軟刪除之後也一樣。`trash_entry_id` 只有在設定了 `deleted_at` 時才能設定。`raw_file_path` 上的 trigram 索引支援路徑搜尋。
- **連結：** `supersedes_file_id` 指向另一筆 `file`（`SET NULL`）；`trash_entry_id` 指向 `trash_entry`；子表為 `file_thumbnail`、`chunk`（以 `source_kind = 'file'`）、`file_ingest_job` 與 `file_share`。

### `folder`

- **用途：** 明確的資料夾紀錄，讓空資料夾、資料夾身分與資料夾移動不必依賴檔案存在。檔案葉節點不存在這裡；它們的位置是 `file.raw_file_path`。
- **存取：** 僅擁有者，另有給資料夾分享收件者的 `folder_share_read`。
- **欄位：** `parent_id`、`path`、`name`、`depth`（至少 1）、`system_role`（NULL、代表帳號聊天上傳資料夾的 `chat_upload`，或代表其下載資料夾的 `downloads`）。
- **不變式：** `(user_id, path)` 唯一。父連結是複合的 `(parent_id, user_id)`，刪除時連鎖刪除。每個帳號具有特定 `system_role` 的資料夾至多一個（部分唯一索引）；系統資料夾依其角色尋找，絕不依名稱。兩者都位於根目錄，具有固定的標準 `path`（`/Chat uploads`、`/Downloads`），無法重新命名、移動或刪除（`409 system_folder_locked`）；介面以讀者的語言顯示其名稱。

### `file_thumbnail`

- **用途：** 每個檔案版本一張小預覽圖。
- **存取：** 僅擁有者。
- **欄位：** `file_id`（主鍵）、`status`（`ready`、`none` 或 `failed`）、`data`（WebP 位元組，最多 32,768，僅在需要時載入）、`width` 與 `height`（1 到 512）、`sha256`、`generator_version`、`error_code`、`attempts`。檢查約束要求資料、雜湊與尺寸恰在狀態為 `ready` 時才存在。
- **連結：** 複合 `(file_id, user_id)` 指向 `file`，`ON DELETE CASCADE`，所以捨棄暫存檔案時縮圖會一併移除。

---

## 3. 檢索索引

*系統如何找到正確的片段：一張文字片段資料表，每個片段都帶一個向量。*

**片段（chunk）** 是從來源切出的短篇文字（一份 30 頁的 PDF 大約變成 40 個片段），並連同**向量嵌入**（以一串數字捕捉其語意）一起儲存，用於相似度搜尋。**BM25** 是經典的關鍵字排序公式；它不會被儲存起來：搜尋先以向量取出最接近的片段，再只對這些候選片段在記憶體中計算 BM25，並融合兩種排序。運作機制請見[系統架構](./architecture.md)。

```text
file ------------\
memory ----------+--> chunk (source_kind, source_id, chunk_index)
memory_summary --/        ^
agent_entry（對話歷史）---+     無擁有者資料列（user_id NULL）= 故事記憶
```

### `chunk`

- **用途：** 所有可搜尋內容的單一多型資料表。來源細節留在來源自己的資料表，並以 `(source_kind, source_id)` 連接。
- **存取：** 僅擁有者；無擁有者的 `story_memory` 資料列可由每個已登入帳號讀取，僅 root 可寫。任何管理範圍都不會開啟片段；在收件者分享範圍下，`chunk_share_read` 讓分享收件者讀取（絕不寫入）分享給他們的檔案的目前檔案片段。
- **重要欄位：**
  - `source_kind`：`file`、`memory`、`summary`、`history`（過去的對話訊息；`source_id` 是不可變的 `agent_entry` id，內容是一個 256 字元視窗）、`agent_memory`、`story_memory` 或 `life_story`（已發布人生故事的視窗，由 worker 在擁有者的工作階段中寫入）。檔案庫搜尋會列出自己的類型並過濾擁有者，所以代理人自己的資料池不會洩漏到檔案庫結果中。
  - `chunk_index`（至少 1）、`content`（絕不改寫）、`context`（僅限檔案片段：模型撰寫的簡短說明，把這個片段放進其文件脈絡；嵌入與索引詞項由 context 加 content 建立）、`char_count`、`token_count`（索引詞項數；不再是 BM25 統計值，因為 BM25 是在記憶體中對向量候選片段計算）。
  - `char_start` 與 `char_end`：片段涵蓋的檔案正規化文字的半開區間，用於逐字讀取。在記錄範圍功能之前寫入的片段兩者皆為 NULL；回填作業（`chunk_range_backfill`）會補上。
  - `page_start` 與 `page_end`：從 1 起算的頁碼範圍（PDF 頁、投影片或 DOCX 頁），或兩者皆為 NULL。
  - `embedding`（pgvector `halfvec`，未指定維度，因為更換供應商可能留下多種大小的資料列；它是唯一的向量欄位，存放經 L2 正規化的嵌入，並由 `UnitHalfVector` 欄位型別在每次寫入時捨入為 fp16，每維度約 2 位元組）、`embedding_model`、`embedding_failures`（僅計單一片段的失敗；低於重試上限而 embedding 為 NULL 的仍視為待處理）。
  - `is_current`（舊版本的片段為非目前）、`rebuild_job_id`（僅在檔案索引重建暫存此資料列期間設定）。
- **不變式：** 在目前的資料列中，`(user_id, source_kind, source_id, chunk_index)` 唯一；`context` 只能出現在檔案片段；`(source_kind = 'story_memory') = (user_id IS NULL)`；重建暫存的資料列必須是非目前的檔案片段。向量讀取只比較目前 `embedding_model` 及其維度的資料列。
- **連結：** `rebuild_job_id`（連同 `user_id`）指向 `file_index_rebuild_job`（`CASCADE`）。
- **索引：** `ix_chunk_user_current_kind_cover` 用於計算擁有者目前的 chunk 數量。先前的 `chunk_ngram` 倒排資料表（BM25 詞頻）已由遷移 `f3a8c1e6b2d9` 移除；其降級會重建一張空表。在 `hnsw` 模式下，worker 維護一個部分運算式 HNSW 索引 `ix_chunk_embedding_hnsw_<維度>_<雜湊>`，建在 `(embedding::halfvec(N)) halfvec_ip_ops` 上，條件為 `WHERE embedding_model = '<model>' AND vector_dims(embedding) = N`；名稱雜湊了模型、維度、`m` 與 `ef_construction`。它只由 worker 建立與刪除，從不由遷移建立（`bff9e9e9f736` 的降級會刪除現存的這類索引）。

---

## 4. 記憶與摘要

*人（以及圖書館員）所記得的事，依時間軸排列。*

**記憶（memory）** 是關於發生過或重要之事的簡短筆記，帶有時間。記憶不會被悄悄覆寫：修改會建立一筆新記憶來*取代*舊的，舊的被標為棄用但仍保留。

```text
memory (subject = user | agent | story | life_story)
   |  supersedes_ids[] / superseded_by_id  （線性歷史）
   +--> chunk (source_kind = memory | agent_memory | story_memory | life_story)
memory_summary --source_memory_ids[]--> memory ... --> chunk (source_kind = summary)
```

### `memory`

- **用途：** 唯一的記憶資料表。`subject` 指出資料列是誰的記憶：`user`（本人的檔案庫記憶）、`agent`（帳號自己的代理人記憶，私有，由該帳號的所有圖書館員與一般助理共用），以及 `story`（圖書館員的中央故事：帶有 `locale` 的全域資料列，由該故事語言的每個帳號讀取，僅 root 可寫），以及 `life_story`（圖書館員為此帳號寫下的人生故事：帶有 `locale` 的擁有者資料列，中繼資料在 `companion_generated_story`）。
- **存取：** `user`、`agent` 與 `life_story` 資料列僅擁有者。`story` 資料列無擁有者（`user_id IS NULL`）：每個已登入帳號可讀（`memory_story_read`），僅 root 可寫（`memory_story_root_write`）。root 在夥伴管理範圍內也可以讀取與更新 `life_story` 資料列（`memory_life_story_admin_read`、`memory_life_story_admin_update`）。使用者與代理人永遠無法更改故事記憶或人生故事（`story_memory_read_only`、`life_story_read_only`）；代理人只有在寫下人生故事的圖書館員說話時，且僅在它已發布時，才讀得到它。
- **欄位：** `title`（1 到 120）、`content`、`memory_time`（事情發生的時間）、`source`（`manual`、`ai` 或 `import`）、`status`（`active` 或 `deprecated`）、`supersedes_ids`（陣列）、`superseded_by_id`、`deprecated_at`、`deprecated_reason`（最多 500 字元）、`subject`、`locale`（僅故事與人生故事資料列）、`deleted_at`（軟刪除）。
- **不變式：** 棄用的資料列需要後繼者或 `deprecated_at`（`deprecated_has_provenance`）；`locale` 恰好在故事與人生故事資料列設定；故事資料列沒有擁有者；每個 `(locale, title)` 只能有一筆有效的故事記憶。被棄用記憶只有它的搜尋片段會變成非目前，資料列與文字都保留，因此整條鏈仍可讀取。
- **連結：** `(superseded_by_id, user_id)` 指向 `memory`（`SET NULL (superseded_by_id)`）；其文字以 `memory`、`agent_memory`、`story_memory` 或 `life_story` 的 `source_kind` 索引在 `chunk` 中。部分索引 `ix_memory_life_story_user` 服務帳號仍有效的人生故事。

### `memory_summary`

- **用途：** 對記憶時間軸某一段期間的敘事摘要。
- **存取：** 僅擁有者。
- **欄位：** `content`、`period_start`、`period_end`、`memory_count`、`source_memory_ids`（陣列）、`themes`（陣列）、`generator`（預設 `extractive`）、`model`。
- **連結：** 其文字以 `source_kind = 'summary'` 索引在 `chunk` 中。`source_memory_ids` 是單純的陣列（有 GIN 索引），不是外鍵。

---

## 5. 匯入與維護工作

*持久、可重新啟動的背景工作，讓當機永遠不會遺失上傳。*

一筆工作資料列同時是佇列項目、進度帳本與當機復原紀錄。RabbitMQ 可能提醒 worker 醒來，但這些資料表才是唯一的帳本。大型內容絕不存放在其中：上傳的位元組留在物件儲存，重新匯入工作則指向既有檔案。

```text
file_ingest_job --file_id--> file（暫存／已發布版本）
              \--source_file_id--> file（重新匯入的來源）
file_index_rebuild_job <--rebuild_job_id-- chunk（暫存片段，非目前）
```

### `file_ingest_job`

- **用途：** 針對一個路徑的一次持久匯入嘗試：解析、切片、嵌入、摘要、發布。
- **存取：** 僅擁有者。
- **重要欄位：**
  - `source_kind`：`upload`、`text`（由代理人或 API 直接寫入的文字）或 `reingest`（重新擷取既有檔案）；`reingest_mode`（`vision` 或 `pages`，僅限重新匯入工作；NULL 視為 `vision`）。
  - `path`、`file_name`、`mime_type`、`size_bytes`、`storage_key` 與 `storage_backend`（重新匯入時皆為 NULL）、`occurred_at`。
  - `status`：`queued`、`parsing`、`chunking`、`embedding`、`summarizing`、`ready` 或 `failed`；`stage`（顯示在進度列旁的句子）、`progress_pct`（0 到 100）、`stage_done`/`stage_total`/`stage_unit`、`chunks_total`、`chunks_contextualized`（脈絡檢索未執行時為 NULL）、`chunks_embedded`、有長度限制的 `error_code`/`error_detail`。
  - `attempts`（每次被認領就加一，所以重試次數有上限）、`started_at`、`finished_at`。
  - 隔離機制：`attempt_token`（每次認領產生的新值；執行中嘗試的每一次寫入都必須仍帶有它，因此失去租約的 worker 無法更動工作或其檔案）、`base_file_id` 與 `base_known`（工作排入佇列時該路徑的目前檔案；只有它仍然成立時，工作才會發布）、`target_file_id`（文字工作預留的檔案 id，讓代理人在 worker 建立資料列之前就能讀取新檔案）。
- **不變式：** 每個 `(user_id, path)` 只能有**一個進行中的工作**（針對五種進行中狀態的部分唯一索引）；每個來源檔案至多一個進行中的重新匯入；重新匯入工作必須有來源檔案且沒有儲存金鑰。
- **連結：** `(file_id, user_id)` 指向 `file`（`CASCADE`）；`(source_file_id, user_id)` 指向 `file`（`RESTRICT`）。只有當工作發布時，檔案與其片段才成為目前版本。

### `file_index_rebuild_job`

- **用途：** 把帳號的目前檔案重新切分成封存庫的視窗，由 worker 執行，例如針對在視窗出現之前切分的檔案。
- **存取：** 僅擁有者（請求可由擁有者提出、由 root 代為提出，或由 worker 的自動重新索引提出，記錄在 `requested_by`：`self`、`root` 或 `system`；`system` 工作沿用舊的脈絡，且不呼叫任何模型）。
- **欄位：** `status`（`queued`、`running`、`paused`、`cancelling`、`cancelled`、`completed`、`failed`）、`scope`（`outdated` 或 `all`）、`cancel_requested`、`cursor_file_id`（續行位置）、計數器（`files_total`、`files_done`、`files_skipped`、`chunks_written`、`contexts_generated`、`contexts_missing`）、`estimate`（JSON）、`error_code`、`attempts`、`lease_until` 與時間戳記。
- **不變式：** 每個帳號只能有一個進行中的重建（`queued`、`running`、`paused` 或 `cancelling`）。執行期間，新片段以 `is_current = false` 與此工作的 id 暫存，讓搜尋忽略它們。
- **連結：** 透過 `(rebuild_job_id, user_id)` 成為暫存 `chunk` 資料列的父表。

### `url_download`

- **用途：** agent 的 `download_url` 工具排入的一次下載：worker 抓取一個公開網址、
  將它串流進儲存空間，再交給一個普通的上傳匯入工作。
- **存取：** 僅限擁有者（`url_download_owner`）。worker 在維護工作階段中認領與
  回收資料列（只有 id 與一個防護權杖），其餘工作都在擁有者的工作階段中進行。
- **欄位：** `url`（原本要求的網址，最多 2,048 個字元）、`final_url`（重新導向之後）、
  `folder_path`、`requested_file_name`、`file_name`、`target_path`、`status`
  （`queued`、`downloading`、`ingesting`、`ready`、`failed`、`canceled`）、
  `bytes_done`、`bytes_total`（大小未知時為 NULL）、`bytes_per_second`、
  `mime_type`、`storage_key`／`storage_backend`（一起設定，只在有部分物件時存在；
  匯入工作接手位元組後清除）、`ingest_job_id` 與 `file_id`（匯入工作與保留檔案的
  單純 id，沒有外鍵，所以之後的刪除不會被擋住）、`error_code`／`error_detail`、
  `cancel_requested`、`attempts`、`attempt_token` 與 `lease_expires_at`
  （進行中嘗試的防護）、`wake_agent` 與 `origin_run_id`（工具呼叫排入它的 agent 執行，單純的 id、沒有外鍵；只在喚醒開啟時設定），以及時間戳記。
- **不變式：** 進行中嘗試的每次寫入都帶著它的 `attempt_token`；租約到期會重新排入
  佇列，總共最多認領三次，之後即失敗。失敗或已取消的下載不保留任何儲存物件。
- **關聯：** `user_id` 指向 `app_user`，`(conversation_id, user_id)` 指向
  `agent_conversation`，兩者都是 `ON DELETE CASCADE`。刪除帳號時會把 `storage_key`
  與其他儲存物件一起列出，並在某個下載仍持有有效租約時等待。

---

## 6. 紙簍、分享與清理

*安全的刪除、唯讀分享，以及管理員的儲存空間整理。*

從檔案庫刪除是**軟刪除**：檔案保留位元組、片段與歷史，並進入紙簍（`trash_entry`），因此可以還原。管理員之後可以清空紙簍或修剪舊版本，但只能透過嚴格受限、並會留下通知的流程。

```text
file.trash_entry_id --> trash_entry
file_share（擁有者 -> 收件者）--> file | folder
storage_cleanup_run（僅 root）--run_id--> storage_cleanup_notice, storage_cleanup_tombstone
```

### `trash_entry`

- **用途：** 紙簍中的一個項目：被刪除的檔案，或被刪除的資料夾連同其中所有內容。同一路徑刪除兩次會產生兩個項目。
- **存取：** 僅擁有者。
- **欄位：** `kind`（`file` 或 `folder`）、`name`、`original_path`、`parent_path`、`folder_paths`（僅資料夾項目：根目錄之下的每個子資料夾，包括空的，讓還原時能重建）、`file_count`、`folder_count`、`size_bytes`（項目目前仍包含的量；從資料夾項目還原單一檔案會使這些值減少）、`deleted_by`（`user` 或 `agent`）、`conversation_id`（由其代理人搬移的對話，僅限代理人刪除）、`deleted_at`、`modified_at`（必填：刪除前檔案庫顯示的「修改日期」，即檔案的 `updated_at`，資料夾則為其檔案中最新的 `updated_at`；此欄出現之前就存在的資料列帶有回填的近似值，絕不晚於 `deleted_at`）。
- **索引：** `(user_id, deleted_at, id)` 與 `(user_id, lower(name), id)` 配合鍵集游標，支援紙簍表格的預設排序與名稱排序。
- **連結：** 項目內的檔案透過 `file.trash_entry_id` 指回；`(conversation_id, user_id)` 指向 `agent_conversation`（`SET NULL`，由遷移新增，讓知識模型不必依賴代理人切片）。

### `file_share`

- **用途：** 擁有者把單一檔案或單一資料夾子樹，以唯讀方式授權給另一個帳號。
- **存取：** 擁有者管理（`file_share_owner`）；收件者可讀取寄給自己的資料列（`file_share_recipient_read`）。收件者讀取被分享的檔案與資料夾本身，僅能透過上述收件者範圍。
- **欄位：** `user_id`（擁有者）、`recipient_user_id`、`item_kind`（`file` 或 `folder`）、`file_id` 或 `folder_id`（恰好是與類型相符的那一個）、`folder_path`（鏡射被分享資料夾的路徑，由 `trg_folder_share_path` 觸發器保持最新，讓資料夾政策不必讀取 `folder` 本身）、`permission`（唯一值為 `read`）。檔案分享會透過 `trg_file_share_version` 觸發器跟隨該檔案到最新版本。
- **不變式：** 帳號不能分享給自己；每個擁有者、項目與收件者的組合唯一。
- **連結：** `(file_id, user_id)` 指向 `file`，`(folder_id, user_id)` 指向 `folder`（`CASCADE`）；`recipient_user_id` 指向 `app_user`。

### `storage_cleanup_run`

- **用途：** 由 root 請求的清理工作及其稽核紀錄：清空紙簍，或修剪舊的非目前檔案版本，對象為單一帳號或全部帳號。
- **存取：** 僅 root。worker 在 root 的系統工作階段中認領它。
- **欄位：** `requested_by_user_id`、`requested_by_username`、`action`（`empty_basket` 或 `prune_versions`）、`target_user_id`（NULL 代表所有帳號）、`older_than_days`（0 到 36,500）、`keep_versions`（0 到 1,000，僅限修剪）、`as_of`、`cutoff_at`、`status`（`queued`、`running`、`completed`、`failed`）、`preview` 與 `results`（只含各帳號計數的 JSON 清單）、`targets`（執行開始時所計的項目或檔案 id，以帳號為鍵；worker 只會移除這些，因此一次執行絕不會移除超過它所預覽的內容）、進度計數器、`error_code`、`attempts`、`lease_until`。
- **不變式：** 同一時間只能有一個排隊中或執行中的清理。worker 消失三次的執行會被標為失敗，不再重新排隊。它絕不儲存檔名、路徑或內容。
- **連結：** `requested_by_user_id` 與 `target_user_id` 指向 `app_user`（`SET NULL`）；被通知與墓碑資料表參照。

### `storage_cleanup_notice`

- **用途：** 告訴帳號管理員的清理從它的檔案庫移除了什麼（「管理員於某日清除了 N 個項目」）。
- **存取：** 僅擁有者。
- **欄位：** `run_id`、`action`、`items`、`files`、`bytes`、`dismissed_at`。
- **不變式：** 每次執行與每個帳號一則通知，與每個清除批次在同一個交易中累計；`(run_id, user_id)` 唯一。
- **連結：** `run_id` 指向 `storage_cleanup_run`（`SET NULL`）。

### `storage_cleanup_tombstone`

- **用途：** 每個被修剪移除的檔案版本一列，讓舊連結回應「此版本已被清理」（`file_version_cleaned_up`），而不是單純的找不到。
- **存取：** 僅擁有者。
- **欄位：** `(user_id, file_id)` 主鍵、`run_id`、`created_at`。與移除動作在同一個交易中寫入。
- **連結：** `run_id` 指向 `storage_cleanup_run`（`SET NULL`）。修剪絕不會動到目前版本、紙簍項目或故事記憶。

---

## 7. 代理人對話

*常駐代理人的逐字紀錄、執行，以及它等待的核准。*

對話是**僅附加的日誌**：條目從不被編輯。更正是一筆指回被更正條目的新條目。這讓歷史可稽核，也讓模型的上下文保持穩定（關於 KV cache，請見[系統架構](./architecture.md)）。*執行（run）* 是一次使用者訊息的提交，以及回答它的模型工作。它與請求分開儲存，所以關閉瀏覽器分頁或程序重新啟動後執行仍然存在。

```text
agent_conversation 1 --- * agent_entry（不可變日誌）
        |  1 --- * agent_run  --user_entry_id--> agent_entry
        |  1 --- * agent_approval（待決定項，用來讓等待中的執行繼續）
        |  1 --- * agent_web_source（被引用的網頁）
        *<-- saved_question.conversation_id
        *<-- agent_schedule.conversation_id（一個排程的對話）
agent_schedule 1 --- * agent_run.schedule_id（該排程啟動的執行）
```

### `agent_conversation`

- **用途：** 一場對話的範圍，加上可編輯的中繼資料。提示詞與工具存在條目中，不在此處。
- **存取：** 僅擁有者。
- **欄位：** `title`、`provider` 與 `model`（回答者）、`provider_session_id`（UUID，每個帳號唯一）、`status`（`active` 或 `archived`）、`parent_conversation_id` 與 `fork_at_entry_id`（對話從另一場分岔時設定）、`last_entry_at`、`archived_at`、`deleted_at`（軟刪除）、`seen_at`（使用者上次開啟的時間）與 `background_activity_at`（無頭執行結算或附加了喚醒通知；API 的 `unread` 在它比 `seen_at` 新時為 true），以及 `chat_provider_config_id`（所選的 AI 端點，可為 NULL；NULL 表示跟隨插槽；排程的對話從 `agent_schedule` 讀取它的選擇；隨端點刪除而 `ON DELETE SET NULL` 清除）。
- **連結：** 父連結與分岔條目連結都是使用 `SET NULL (欄位)` 的複合 `(id, user_id)` 參照。

### `agent_entry`

- **用途：** 一筆不可變的逐字紀錄事件。
- **存取：** 僅擁有者。
- **欄位：** `conversation_id`、`kind`（`pi.user`、`pi.assistant`、`pi.tool-result`、`pi.page-context`、`pi.system`、`pi.reset`、`pi.compaction`、`pi.full-summary`、`pi.compaction-request`、`ui.notice` 之一）、`model`（JSON：供應商所見的原樣內容；訊息類型必填）、`data`（給介面與診斷用的 JSON，絕不傳給供應商）、`head_entry_id` 與 `edits`（更正如何指向被更正之處）、`by_run_id`，以及 `commit_seq`（來自 `agent_commit_seq` 序列；同一交易寫入的條目共用一個值）。頁面快照是同一份日誌中的 `pi.page-context` 條目，不是獨立資料表。
- **不變式：** `pi.tool-result` 必須帶有 `tool_call_id`，但 `run_code` 程式的步驟例外：它的 `model` 是空的（提供者永遠不會收到它），而它的 `data` 指出所屬的 `run_code` 呼叫（`parent_call_id`）與它自己的 id（`call_id`，`<parent>#<n>`）。
- **連結：** 複合 `(conversation_id, user_id)` 指向 `agent_conversation`（`CASCADE`）；`by_run_id` 指向 `agent_run`（`SET NULL`）。`source_kind = 'history'` 的 `chunk` 資料列為其文字建立索引。

### `agent_run`

- **用途：** 一次提交的持久執行狀態。
- **存取：** 僅擁有者。
- **欄位：** `conversation_id`、`request_id`（每場對話的冪等鍵）、`user_entry_id`、`purpose`（`message` 或 `compaction`）、`status`（`running`、`waiting`、`completed`、`failed` 或 `cancelled`）、`abort_requested`、`last_entry_id`、`error_code`、`error_detail`、token 用量計數器（`prompt_tokens`、`completion_tokens`、`total_tokens`、`cached_tokens`、`api_calls`）、`origin`（`user`、`wakeup` 或 `schedule`）、`schedule_id`（啟動 `schedule` 執行的排程；排程刪除後為 NULL）、`headless`（由 worker 執行、沒有瀏覽器連著；核准後繼續會讓它變回 `false`）、`attempt_token` 與 `lease_expires_at`（無頭執行器的防護與租約），以及時間戳記。
- **不變式：** 一場對話至多一個 `running` 的執行（`uq_agent_run_running`），且請求 id 在其中唯一。
- **不變式（續）：** 只有 `origin` 為 `schedule` 的執行才會設定 `schedule_id`（`ck_agent_run_schedule_origin`）。
- **連結：** 複合鍵指向 `agent_conversation`（`CASCADE`）與 `agent_entry`；`(schedule_id, user_id)` 指向 `agent_schedule`（`SET NULL (schedule_id)`）。

### `agent_approval`

- **用途：** 需要確認的工具呼叫所對應的持久人工決定（例如帳號要求「先問我」時的寫入）。執行會等待；核准或拒絕後才繼續。
- **存取：** 僅擁有者。
- **欄位：** `conversation_id`、`run_id`、`tool_call_id`、`tool_name`、`status`（`pending`、`approved`、`rejected` 或 `expired`）、`arguments`（已驗證的 JSON）、`preview`（可安全顯示）、`resume_state`（繼續同一個執行所需的迴圈快照）、`resolved_by_entry_id`、`requested_at`、`resolved_at`，以及 `sandbox_snapshot`（bytea，可為空）。當呼叫在 `run_code` 程式內等待時，`tool_call_id` 是 `run_code` 呼叫，`tool_name`、`arguments` 與 `preview` 描述巢狀呼叫，`resume_state.run_code` 保存程式的狀態（程式碼、目前為止的輸出、等待中的呼叫、尚待詢問的呼叫），`sandbox_snapshot` 則是 Monty 直譯器傾印（最多 16 MiB）。傾印會在核准被處理或過期時清除（遷移 `d4b8e1f6a2c3`）。當核准因排程而過期時，`expired_reason` 說明原因：`newer_run`（排程再次觸發）或 `schedule_deleted`；其他情況為 NULL。
- **不變式：** 每個 `(run_id, tool_call_id)` 至多一筆待決核准。逐字紀錄維持僅附加：助理的工具呼叫已儲存，真正的工具結果只在核准被處理時才附加。暫停中程式的核准依其在步驟中的位置排序（`resume_state.parallel_index`），因此再次暫停的程式會保有它的順位。傾印未經驗證，因此只存在於這個僅擁有者的資料列中，且只載入新的沙箱；該沙箱除了三個主機函式之外，沒有任何主機存取。

### `chat_upload_backfill`

- **用途：** 遷移 `e3c9a7d1f5b8` 的帳本，該遷移讓暫存聊天圖片（`agent_chat_attachment`）退役。每一列是一張當時仍有儲存的圖片；worker 的回填會把它以一般檔案的形式移入擁有者的聊天上傳資料夾，並保留該列作為附件 id 到檔案 id 的對應。
- **存取：** 僅擁有者。
- **欄位：** `id`（舊的附件 id）、`conversation_id`、`entry_id`、舊的 `storage_key` 與 `storage_backend`、`file_name`、`mime_type`、`size_bytes`、`width`、`height`、`content_hash`、`created_at`、`status`（`pending`、`moved`、`done`、`missing`、`failed`）、`file_id`（新檔案）、`attempts`、`error_code`、`updated_at`。
- **連結：** 複合鍵指向 `agent_conversation` 與 `agent_entry`（`SET NULL` 只作用於 id 欄位）。

使用者條目在 `data.attachments` 中指名隨它送出的檔案：每個檔案一個 `{file_id, file_name, mime_type, size_bytes, image_ref?}`，其中 `image_ref` 描述模型看到的圖片縮放版本。無法移動的已退役圖片，其項目保留舊的 `{id, ...}` 形式。

### `agent_wakeup`

- **用途：** 應該喚醒 agent 的背景工作帳本。每個完成的工作一筆資料列，由觸發器 `trg_url_download_wakeup` 在下載終止狀態轉換（`ready` 只會在它的匯入工作完成之後，或 `failed`、`canceled`）的同一個交易中寫入；由 worker 中的調度器投遞（[代理](./agent.md#喚醒與無頭執行)）。
- **存取：** 僅擁有者（`agent_wakeup_owner`，強制 RLS）。調度器在維護工作階段中認領資料列（只有 id 與一個防護權杖），其餘工作都在擁有者的工作階段中進行。
- **欄位：** `conversation_id`、`origin_run_id`（工具呼叫啟動該工作的執行；共用它的資料列會一起投遞）、`source_kind`（`url_download`）、`source_id`、`wakeup_key`（`url_download:<id>`）、`status`（`pending`、`waiting_barrier`、`delivered`、`merged`、`canceled` 或 `failed`）、`payload`（JSON：告訴 agent 的終止狀態、檔案 id、路徑、大小與錯誤）、`reason`（資料列為何沒有啟動執行就結束）、`created_at`、`deliver_after`（調度器何時再看一次）、`delivered_at`、`delivered_run_id`、`attempt_token` 與 `lease_expires_at`。
- **不變式：** `UNIQUE (user_id, wakeup_key)` 讓重複的終止轉換不會插入任何東西（冪等）。觸發器也會把該執行處於 `waiting_barrier` 的資料列的 `deliver_after` 移到現在，讓屏障在下一個下載結束時重新查看。
- **連結：** `user_id` 指向 `app_user`（`ON DELETE CASCADE`，所以帳號硬刪除會一併移除），並以擁有者安全的複合鍵指向 `agent_conversation`（`CASCADE`）與 `agent_run`（`origin_run_id` 為 `CASCADE`；`delivered_run_id` 為 `SET NULL`）。

### `agent_schedule`

- **用途：** 一個帳號的每日排程：代理在設定的時間、於排程自己的對話中執行的常駐指示（[代理](./agent.md#每日排程)）。每個帳號最多 50 個。
- **存取：** 僅擁有者（`agent_schedule_owner`，強制 RLS）。worker 的排程調度器在維護工作階段中認領到期的資料列（只有 id 與一個防護權杖），並在擁有者的工作階段中觸發它們。
- **欄位：** `name`（1 到 120 個字元，也是對話的標題）、`instruction`（資料庫中為 1 到 100,000 個字元；新的或修改過的指示必須符合 `agent_config.schedule_instruction_max_chars`）、`recurrence`（`daily`、`weekdays`、`weekly`、`interval` 或 `once`）、`time_of_day`（當地時間，日曆型預設與 `once` 使用）、`run_date`（僅 `once`：當地日期；觸發後排程自動關閉）、`weekdays`（僅 `weekly`：位元遮罩，位元 0 為星期一）、`interval_minutes`（僅 `interval`，5 到 1,440）、`time_zone`（IANA 名稱）、`locale`（新對話使用的介面語言）、`enabled`、`auto_approve`（文字陣列：此排程的執行不經卡片即可採取的 Google 動作，以工具名稱表示；預設為空）、`chat_provider_config_id`（所選的 AI 端點，可為 NULL，會對應到排程的對話，因為對話在第一次觸發前可能還不存在）、`conversation_id`、`next_run_at`（下一次定期時間；暫停時為 NULL）、`anchor_at`（間隔的起算點）、`run_now_requested_at`（待處理的「立即執行」）、`retry_after`（被延後的觸發在此時再查看）、`history`（JSON：最近 10 次觸發，`{at, scheduled_for, manual, merged_count, entry_id, conversation_id, run_id, error_code}`）、`attempt_token`、`lease_expires_at`、`created_at`、`updated_at`。
- **不變式：** CHECK 約束固定週期的值、每個預設使用哪些欄位、文字長度、`enabled = (next_run_at IS NOT NULL)`，以及 `auto_approve` 只能列出 `gmail_send`、`gmail_trash`、`calendar_create_event`、`calendar_update_event` 或 `calendar_delete_event`（migration `c3f7a2e9d5b1` 取代了單一的 `allow_mail_calendar_writes` 開關：true 變成全部五個）。部分索引 `ix_agent_schedule_due`（`next_run_at WHERE enabled`）與 `ix_agent_schedule_run_now` 供認領使用。
- **連結：** `user_id` 指向 `app_user`（`ON DELETE CASCADE`，所以帳號硬刪除會一併移除）；`(conversation_id, user_id)` 指向 `agent_conversation`（`SET NULL (conversation_id)`）。刪除排程會保留它的對話與執行。

觸發附加的通知是一筆 `pi.user` 條目，它的 `data.schedule`（`schedule_id`、`name`、`scheduled_for`、`time_zone`、`manual`、`merged_count`、`expired_run_id`、`expired_approval_ids`）標示這不是本人寫的內容。排程的 `auto_approve` 讓 Google 工具不經卡片執行時，其結果帶有 `data.auto_approved = "schedule"`。只有本人能設定 `auto_approve`：在排程頁面上，或在核准代理的 `manage_schedule` 請求卡片時於卡片上勾選動作。

### `agent_web_source`

- **用途：** 為代理人看過的每個公開網頁指定簡短而穩定的編號，讓 `[web:w3]` 這樣的引用在整場對話中都指向同一個網頁。
- **存取：** 僅擁有者。
- **欄位：** `conversation_id`、`ref_no`（`wN` 中的 N，依首次出現順序指派，相同 URL 重複使用）、`url`（1 到 2048 字元）、`title`。
- **不變式：** `(user_id, conversation_id, url)` 唯一，且 `(user_id, conversation_id, ref_no)` 唯一。

### `saved_question`

- **用途：** 帳號的問答庫：一個問題、它最新的答案，以及產生答案的對話。
- **存取：** 僅擁有者。
- **欄位：** `question`（1 到 32,000 字元，由使用者撰寫）、`answer`、`citations`（JSON 陣列，內容如 `file:12#1` 的記號）、`conversation_id`、`run_status`（最近一次詢問的結果）、`error_code`、`error_detail`、`last_asked_at`。失敗的嘗試會保持可見，而不會重設問題。
- **連結：** 複合 `(conversation_id, user_id)` 指向 `agent_conversation`（`SET NULL (conversation_id)`）。

---

## 8. 代理人工具與整合

*帳號為其代理人連接的遠端工具伺服器（MCP）。*

**MCP**（Model Context Protocol，模型上下文協定）是讓助理呼叫外部伺服器上工具的標準方式。每個帳號可以連接自己選擇的遠端 Streamable HTTP MCP 伺服器。系統絕不安裝或執行 MCP 套件，也絕不啟動本機指令。

```text
mcp_server 1 --- * mcp_server_tool        mcp_lan_host（全域允許清單）
  （每個帳號各自擁有，複合 (server_id, user_id) 鍵）
```

### `mcp_server`

- **用途：** 帳號連接的一個遠端 MCP 伺服器，連同其憑證。
- **存取：** 僅擁有者。憑證加密儲存，絕不共用，也絕不用於檔案庫自己的模型呼叫。
- **欄位：** `slug`（`^[a-z0-9_-]{1,32}$`，每個帳號唯一）、`display_name`、`url`、`transport`（僅 `streamable_http`）、`auth_kind`（`none`、`bearer`、`api_key_header`、`custom`）、`headers_encrypted`（整份標頭對照表，以供應商金鑰密碼器加密）、`header_names` 與 `key_hint`（唯一會被傳回的部分）、`enabled`、`ask_before_changes`、`protocol_era`（`modern` 或 `legacy`）與 `protocol_version`、`server_info`、`instructions`（伺服器對自己的說明；顯示給擁有者，絕不傳給模型）、最近一次測試結果（`last_tested_at`、`last_test_status`、`last_error_code`）、`tools_refreshed_at`、`ttl_seconds`。
- **連結：** 是 `mcp_server_tool` 的父表。

### `mcp_server_tool`

- **用途：** 伺服器列出的一個工具，連同帳號的核准與權限。
- **存取：** 僅擁有者。
- **欄位：** `server_id`、`name`、`title`、`description`、`input_schema`、`output_schema`、`annotations`、`position`、`definition_hash`（最近看到的標準化定義的 SHA-256）、`approved_hash`（帳號所核准的那個）、`permission`（`allow`、`ask` 或 `off`）、`state`（`active` 或 `pending`）。
- **不變式：** `(server_id, name)` 唯一。新出現或雜湊改變的工具為 `pending`：模型看不到它，`mcp_call` 也會拒絕它，直到帳號再次核准，所以伺服器無法悄悄改變工具的行為。
- **連結：** 複合 `(server_id, user_id)` 指向 `mcp_server`。
- **工具搜尋欄位：** `embedding`（halfvec 單位向量，可為空）、`embedding_model`（可為空）與 `embedding_hash`（可為空；計算該向量時所用的 `definition_hash`）。僅供代理人的工具搜尋使用，並延後填入：當向量缺少，或其模型、維度、雜湊與目前的嵌入模型及 `definition_hash` 不符時，視為過期並重新嵌入。若定義在期間改變，該次寫入會被略過。

### `mcp_lan_host`

- **用途：** 家用網路允許清單：即使解析為私有位址或使用純 `http`，MCP 伺服器仍可使用的主機。
- **存取：** 全域；所有人可讀，root 可寫。迴路（loopback）、連結本地（link-local）與中繼資料位址無論如何都維持封鎖。
- **欄位：** `pattern`（主機名稱、IP 位址或 CIDR 網路，唯一，最多 253 字元）、`note`（最多 200）。

### Google 連接器資料表

四張資料表支撐 [Google 連接器](./google.md)：root 的 OAuth 用戶端、各帳號已連結的 Google 帳號、登入身分，以及待處理的授權請求。

```text
connector_oauth_client（全域，一筆）
app_user 1 --- 0..1 connector_connection   （僅限擁有者，更新權杖已加密）
app_user 1 --- 0..1 auth_identity          （不受 RLS 管轄，Google 登入查詢用）
app_user 1 --- * connector_oauth_state     （不受 RLS 管轄，十分鐘的待處理請求）
```

### `connector_oauth_client`

- **用途：** 部署的 Google OAuth 用戶端，由 root 在精靈中設定。
- **存取：** 全域；所有人可讀（登入頁需要知道是否提供 Google），僅 root 可寫（`connector_oauth_client_read`、`connector_oauth_client_root_write`）。
- **欄位：** `provider`（`google`，唯一）、`client_id`、`client_secret_encrypted`（供應商金鑰加密方式；絕不回傳）、`redirect_uri`（最多 2048 字元）、`enabled`、`verified_at`（憑證測試上次通過的時間）。

### `connector_connection`

- **用途：** 一個帳號已連結的 Google 帳號。
- **存取：** 僅限擁有者，強制 RLS（`connector_connection_owner`）。
- **欄位：** `provider`（`google`）、`external_account_id`（Google subject）、`account_label`（位址）、`scopes`（文字陣列）、`refresh_token_encrypted`（絕不回傳或記錄）、`status`（`active`、`revoked` 或 `error`）、`last_error_code`、`connected_at`。
- **不變式：** `(user_id, provider)` 唯一。`user_id` 以 `ON DELETE CASCADE` 參照 `app_user`，所以刪除帳號就會刪除權杖。

### `auth_identity`

- **用途：** 把 Google subject 綁定到一個帳號，讓登入能在還沒有使用者上下文時找到帳號。
- **存取：** 不受 RLS 管轄，與 `app_user` 和 `user_session` 相同；只有連接器與 auth 的程式路徑會接觸。
- **欄位：** `user_id`（`ON DELETE CASCADE`）、`provider`、`subject`。
- **不變式：** `(provider, subject)` 唯一，且 `(user_id, provider)` 唯一：一個 Google 帳號最多屬於一個 archive 帳號，一個帳號最多一個。

### `connector_oauth_state`

- **用途：** 連結或登入時待處理的授權請求。
- **存取：** 不受 RLS 管轄，與 `user_session` 相同，因為登入在任何使用者上下文存在之前就已開始。
- **欄位：** `state_hash`（state 的 SHA-256，唯一；state 本身絕不儲存）、`provider`、`purpose`（`link` 或 `login`）、`user_id`（`link` 必填，`ON DELETE CASCADE`）、`code_verifier_encrypted`（PKCE verifier）、`nonce`、`expires_at`（建立後十分鐘）、`consumed_at`。
- **不變式：** 每筆只能使用一次。已消耗或已過期超過一小時的資料列會被順手清除。

---

## 9. 夥伴與圖書館員

*會動的圖書館員、他們的個性，以及他們說的故事。*

**夥伴（companion）** 是顯示在聊天旁的角色。預設夥伴（圖書館員）隨產品提供；帳號也可以建立自訂夥伴。每個夥伴都有人設，並能回想共用世界故事的片段。root 可以全域設定這項功能，也可以針對個別帳號設定。這是最大的一組（19 張資料表），因此分成四個部分。

```text
全域內容（root 可寫）：
  companion_preset 1-* companion_preset_text            companion_config
  companion_world_doc 1-* companion_world_doc_revision  companion_canon_entity
  companion_prompt_template   companion_seed_state

每個帳號私有：
  companion 1-* companion_frame     companion_preference（一列）
  companion_story   companion_bond
  companion_story_job 1-* companion_generated_story 1-1 memory (subject = life_story)
  life_story_ref_map   life_story_ref_rewrite   (migration ledgers)

root 為每個帳號代管（帳號僅能讀取）：
  companion_account_policy   companion_user_config
  companion_admin_story_override    + companion_admin_access_log（稽核）
```

### 9a. 帳號自己的夥伴

#### `companion`

- **用途：** 帳號建立的自訂夥伴。
- **存取：** 僅擁有者；root 也可在夥伴管理範圍內讀取（`companion_companion_admin_read`）以查看自訂名稱。
- **欄位：** `name`（1 到 40）、`gender`（`female`、`male`、`other` 或 NULL）。
- **連結：** 是 `companion_frame` 與自訂 `companion_story` 資料列的父表。

#### `companion_frame`

- **用途：** 夥伴某個動作動畫的一張編碼影格。位元組在物件儲存中；資料列保存中繼資料。
- **存取：** 僅擁有者。
- **欄位：** `companion_id`、`action`（`idle`、`greet`、`listening`、`thinking`、`searching`、`reading`、`writing`、`calculating`、`browsing`、`presenting`、`speaking`、`waiting`、`success`、`confused`、`sleeping`、`held` 之一）、`position`（動作內的影格順序）、`storage_backend`、`storage_key`（唯一）、`mime_type`（`image/avif` 或 `image/webp`）、`width`（1 到 384）、`height`（1 到 576）、`size_bytes`、`sha256`（同時是 ETag 與快取版本；影格上傳後永不改變）。
- **連結：** 複合 `(companion_id, user_id)` 指向 `companion`。

#### `companion_preference`

- **用途：** 一個帳號的夥伴選擇與外觀。
- **存取：** 僅擁有者，另加 root 在夥伴管理範圍內的唯讀。
- **欄位：** `user_id`（主鍵）、`selected`（夥伴參照；NULL 代表沒有）、`enabled`、`motion`（`full`、`reduced`、`off`）、`size`（`compact`、`medium`、`full`）、`opacity_mode`（`opaque`、`translucent`、`auto`）、`scale`（0 到 1，NULL 代表使用 `size`）、`position_x` 與 `position_y`（同為 NULL，或同在 0 到 1 之間）。

### 9b. 帳號的故事狀態

#### `companion_story`

- **用途：** 帳號針對某個夥伴與某個語言的寫入時複製（copy-on-write）人設覆寫。
- **存取：** 僅擁有者，另加 root 在夥伴管理範圍內。
- **欄位：** `preset_id` **或** `companion_id`（恰好設定其一：預設夥伴的故事或自訂夥伴的故事）、`locale`（`en`、`zh-TW`、`zh-CN`）、`persona`（1 到 4000 字元，或 NULL）。
- **連結：** `(companion_id, user_id)` 指向 `companion`（自訂夥伴的故事隨它連鎖刪除）。每個帳號、夥伴或預設夥伴、與語言的組合唯一。

#### `companion_bond`

- **用途：** 帳號認識某個夥伴多久：完成的執行數、不同的對話數，以及初次相遇的時間。它決定故事時刻或人生故事出現的頻率。
- **存取：** 僅擁有者，另加 root 在夥伴管理範圍內。
- **欄位：** `(user_id, companion_ref)` 主鍵（參照是字串，所以與語言無關；刪除自訂夥伴時由服務清除）、`completed_runs`、`first_met_at`、`last_story_run`、`conversations`、`last_conversation_id`、`last_life_story_conversations`、`admin_adjusted_at`。

#### `companion_story_job`

- **用途：** 撰寫*人生故事*（依帳號記憶建立的簡短、符合角色的回憶）的一個持久工作。
- **存取：** 僅擁有者，另加 root 在夥伴管理範圍內。
- **欄位：** `companion_ref`、`locale`、`trigger` 與 `trigger_key`（觸發原因，以及每個帳號唯一的鍵，所以同一個觸發不會排入兩次；`sync` 會在 root 變更人生故事後重新切分該帳號的人生故事視窗，或移除已刪除故事的記憶，且永遠不計為故事工作）、`replaces_story_id`、`status`（從 `queued` 開始，接著 `running`，然後是終止狀態）、`skip_reason`、`attempts`、`not_before`、`lease_until`、`error_code`、`finished_at`。

#### `companion_generated_story`

- **用途：** 一個工作為某個帳號與夥伴寫出的人生故事的中繼資料。它的文字是 `memory` 資料列 `memory_id`（`subject = 'life_story'`），因此在她說話時，能像她的任何記憶一樣被讀取、搜尋與開啟。草稿也是記憶；只有已發布的故事對代理人可見。
- **存取：** 僅擁有者，另加 root 在夥伴管理範圍內；root 的每次全文讀取都會被記錄。
- **欄位：** `companion_ref`、`locale`、`fragment_key`（內部使用）、`title`（最多 120）、`memory_id`、`weight`（`everyday`、`past` 或 `heart`）、`themes`、`status`（預設 `published`）、`source_refs`（含記憶與檔案 id 及計數的 JSON，絕不含內容）、`job_id`、`model`、`provider_config_id`、token 計數、`template_version`、`admin_edited_at`。
- **連結：** 複合 `(job_id, user_id)` 指向 `companion_story_job`；複合 `(memory_id, user_id)` 指向 `memory`（`fk_companion_generated_story_memory_user`），`memory_id` 唯一。

#### `life_story_ref_map` 與 `life_story_ref_rewrite`

- **用途：** 把人生故事移入 `memory` 的遷移 `a7d3e9c1f5b2` 的帳本。`life_story_ref_map` 把每個已退役的 `g-<id>` 參照對應到它的記憶 id；`life_story_ref_rewrite` 保存遷移改寫過的每個對話紀錄值的改寫前內容，讓降級能逐位元組還原。代理人若仍傳入已退役的參照，會得到 `legacy_ref_unmapped`。
- **存取：** 僅擁有者。
- **欄位：** 對應表：`user_id`、`story_id`、`old_ref`、`memory_id`、`created_at`（主鍵 `(user_id, old_ref)`）；改寫表：`user_id`、`table_name`、`row_id`、`column_name`、`before_value`、`created_at`（主鍵 `(table_name, row_id, column_name)`）。

### 9c. root 代管的個別帳號設定

帳號可以讀取這些資料列（`<table>_owner_read`），讓它的夥伴頁面能解析 root 設定了什麼，但只有 root 在夥伴管理範圍內（`<table>_companion_admin`）才能寫入。因此資料庫保證帳號無法更改 root 為它設定的內容。

#### `companion_account_policy`

- **用途：** root 對某個帳號的夥伴政策。
- **欄位：** `user_id`（主鍵）、`default_ref`、`allowed_refs`（JSON 清單；NULL 代表所有已啟用的預設夥伴，加上帳號自己的夥伴）、`allow_custom`、`pinned_ref`、`pin_enabled`。

#### `companion_user_config`

- **用途：** 對全域故事調整參數的個別帳號覆寫。欄位為 NULL 時繼承 `companion_config` 中的值。
- **欄位：** `user_id`（主鍵）、`max_recalled_fragments`、`topical_min_similarity`、`untold_bonus`、`told_penalty`、`told_penalty_cap`、`story_moment_every_runs`、`self_query_window`、`max_contributions_per_run`，以及人生故事覆寫 `life_story_enabled`、`life_story_every_conversations`、`life_story_weight`、`life_story_max_per_30d`、`life_story_require_review`。

#### `companion_admin_story_override`

- **用途：** root 為某個帳號、夥伴與語言設定的人設。它位於帳號自己的編輯之下。
- **欄位：** `(user_id, companion_ref, locale)` 主鍵、`persona`。

#### `companion_admin_access_log`

- **用途：** 僅附加的稽核紀錄，記下 root 讀取或更改某人的夥伴故事，並顯示在該人的夥伴頁面。
- **存取：** root 在夥伴管理範圍內讀取與插入（`companion_admin_access_log_root_read`、`..._root_insert`）；沒有更新或刪除政策。
- **欄位：** `actor_user_id`、`target_user_id`、`story_id`、`companion_ref`、`action`、`at`。

### 9d. 全域夥伴世界內容

這些資料表保存圖書館員世界的現行版本。隨產品附帶、位於 `backend/app/module/companion/lore/` 的檔案是種子資料；root 可以編輯現行資料列，適用「所有人可讀、root 可寫」的政策。種子資料列會記錄 `seed_hash`（隨產品附帶的文字）、`upstream_seed_hash`（在 root 已編輯該資料列時，等待審閱的較新隨附文字）、`admin_modified` 與 `updated_by_user_id`。

#### `companion_preset`

- **用途：** 預設圖書館員：`id`（字串鍵）、`position`、`enabled` 與 `is_global_default`。

#### `companion_preset_text`

- **用途：** 預設夥伴在各語言的 `name` 與 `persona`，以 `(preset_id, locale)` 為鍵。

#### `companion_canon_entity`

- **用途：** 正典實體在各語言的 `name` 與 `summary`，以 `(entity_id, locale)` 為鍵。

#### `companion_world_doc` 與 `companion_world_doc_revision`

- **用途：** 某語言的世界文件（聖經、詞彙表、世界、用語或角色）（`doc_key`、`locale`、`kind`、`title`、`body_md`、`version`），以及其內文的先前版本（`doc_key`、`locale`、`version`、`body_md`、`created_by_user_id`），讓編輯可被檢視。
- **連結：** 每個修訂以 `(doc_key, locale)` 參照其文件。

#### `companion_config`

- **用途：** 所有夥伴故事調整參數的單例（`id = 1`），以及個別帳號資料表所覆寫的預設值：召回（`max_recalled_fragments`、`topical_min_similarity`）、已說／未說加權、故事時刻出現頻率（`story_moment_every_runs`）、詞表（`self_query_phrases`、`self_canon_terms`、`banned_address_terms`）、全部人生故事限制（`life_story_enabled`、`life_story_every_conversations`、`life_story_weight`、`life_story_max_per_30d`、記憶與正典字元限制、輸出 token、最大字元數、是否需審閱、輪詢秒數、嘗試次數）、`said_memory_since` 與 `version`。

#### `companion_prompt_template`

- **用途：** 某語言的引導字串或提示詞範本（`template_key`、`locale`、`body`、`required_placeholders`、`version`）。

#### `companion_seed_state`

- **用途：** 已套用哪個種子套件以及現行內容版本（`bundle`、`seed_version`、`content_hash`、`content_version`、`applied_at`），讓啟動時知道隨附內容是否改變。

---

## 10. 供應商與全域設定

*部署可以呼叫哪些 AI 服務，以及共用的執行期限制。*

這裡所有資料表都是全域的：任何請求都可讀，只有 root 可寫。四張資料表共用同一種欄位配置，每種能力一張：聊天、嵌入、網路搜尋與網頁擷取。刻意沒有第五張共用資料表。

```text
chat_provider_config <--6 個欄位-- app_user        （帳號只指名端點）
chat_provider_config <-- account_chat_endpoint_grant, agent_conversation, agent_schedule
embedding_provider_config, web_search_provider_config, web_fetch_provider_config
          各自是有序的鏈；priority 0 為主要，1.. 為備援
agent_config, ingest_config, file_index_config, vector_search_config,
system_prompt_section：設定
provider_error_notice：營運中斷紀錄
```

### `account_chat_endpoint_grant`

- **用途：** root 讓某個帳號可為單一對話選擇的額外對話端點。已指派給帳號任一插槽的端點不需要資料列就可選。
- **存取：** 擁有者可讀自己的資料列（`account_chat_endpoint_grant_owner_read`）；只有 root 可寫（`account_chat_endpoint_grant_root_write`），root 自己的交易可讀每一列。
- **欄位：** `user_id`、`chat_provider_config_id`、`created_at`；主鍵為 `(user_id, chat_provider_config_id)`。
- **連結：** `user_id` 指向 `app_user`，`chat_provider_config_id` 指向 `chat_provider_config`，兩者皆為 `ON DELETE CASCADE`（遷移 `b6d2e8f4a1c9`）。

### 四張供應商資料表

`chat_provider_config`、`embedding_provider_config`、`web_search_provider_config` 與 `web_fetch_provider_config` 每列儲存一個已儲存的供應商。

- **共用欄位：** `provider`、`label`（最多 80 字元）、`model`、`base_url`、`api_key_ciphertext`（金鑰，加密儲存，絕不以明文傳回）、`api_key_hint`（簡短而安全的提示）、`dimension`、`is_active`、`priority`（0 以上）。
- **允許的 `provider` 值：** 聊天：`anthropic`、`deepseek`、`gemini`、`openai`、`openai-compatible`、`openai-responses`、`none`；嵌入：`hashing`、`openai`、`openai-compatible`、`none`；網路搜尋與網頁擷取：`tavily`、`exa`、`deepseek`、`none`。`web_search` 與 `web_fetch` 各自保有獨立的憑證。
- **有序的鏈，每個位置一列：** 對 `priority`、條件為 `is_active` 的部分唯一索引，保證同一能力中兩個啟用的資料列永不佔用同一位置。`is_active` 的意思是「在這條鏈中」；priority 0 是主要，其餘為備援；未啟用的資料列保留已儲存的設定但永不被呼叫。沒有獨立的「enabled」旗標或指向啟用項的指標資料表。
- **各能力的規則：** 嵌入的 `model` 必填，`dimension` 為 16 到 4096；網路資料列沒有 `model` 與 `dimension`；聊天資料列必須有 `model`，沒有 `dimension`。
- **聊天資料列就是「AI 端點」。** 聊天資料列另外儲存 `max_output_tokens`（256 到 131,072，NULL 代表部署預設值）、`supports_vision`（NULL 代表自動）、`reasoning_effort`（NULL 代表省略該欄位；在 `deepseek` 端點上會關閉思考）、`model_version`（自由文字備註，絕不傳給供應商）與 `verified_at`（最近一次通過的連線測試；每次儲存都會用該資料列自己的模型、強度與金鑰執行簡短測試（最多 1,024 個輸出權杖；訊息為一句自然的問候或不會儲存的 `test_prompt`））。聊天資料列必須有非空白的 `label`。帳號透過 `app_user` 的四個欄位指向聊天資料列；模型與強度一律來自端點，因此編輯端點會改變所有指派到它的帳號。唯一的備援是欄位明確指定的備援資料列。

### `provider_error_notice`

- **用途：** 整條供應商鏈失敗的去重紀錄，顯示給 root 於帳號頁面。
- **欄位：** `capability`（`chat`、`embedding`、`web_search`、`web_fetch`）、`operation`、`error_code`、`status_code`、`detail`（已淨化）、`attempts`（依序嘗試的 JSON 清單）、`count`、`first_seen_at`、`last_seen_at`、`resolved_at`、`resolved_by_user_id`。

### `agent_config`

- **用途：** 代理人執行期限制的單例（`id = 1`）。它不含模型、上下文視窗或輸出上限；這些來自模型目錄或端點資料列。
- **欄位：** `compaction_threshold_tokens`（1,000 到 1,000,000）、`compaction_trigger_percent`（50 到 95；達到門檻的這個比例時，會要求代理人撰寫自己的交接筆記）、`compaction_budget_chars`、`compaction_last_user_percent`、`compaction_display_summary_chars`、`max_parallel_tools`（1 到 24）、`max_page_context_chars`、繪圖限制（`max_plot_points`、`max_plot_bytes`、`max_plot_nodes`）、`schedule_instruction_max_chars`（1,000 到 100,000，預設 10,000；排程可儲存的最長指示），以及開關 `model_escalation_enabled`、`auto_compaction_enabled`、`parallel_tools_enabled` 與 `save_memory_requires_approval`。

### `ingest_config`

- **用途：** worker 設定的單例（`id = 1`）：`poll_seconds`（0.25 到 30）、`extract_workers`（1 到 8）、`max_inflight_jobs`（1 到 4）、`embedding_concurrency`（1 到 32）、`vision_description_language`、`max_upload_bytes`（單一檔案上傳上限，1 MiB 到 1 GiB，預設 100 MiB；每次上傳、分享複製與網址下載都在開始時讀取它），以及選用的 `vision_image_prompt` 與 `vision_document_prompt` 範本（NULL 代表使用內建預設）。

### `file_index_config`

- **用途：** 決定搜尋回傳各種類多少筆結果的單例（`id = 1`）：`file_search_top_k`、`memory_search_top_k` 與 `summary_search_top_k`（各為 1 至候選池大小，預設 16）；檢查約束只要求值至少為 1，上限（候選池，`search_candidate_limit`，預設 256）由 API 強制執行。分塊形狀不儲存在這裡：每段文字都切成相同的 256 字元視窗。

### `vector_search_config`

- **用途：** 決定向量通道如何召回的單例（`id = 1`）：`mode`（`exact` 或 `hnsw`）、HNSW 建置參數 `m` 與 `ef_construction`，以及查詢設定 `ef_search`、`iterative_scan`、`max_scan_tuples` 與 `scan_mem_multiplier`。檢查約束保持 pgvector 的範圍與 `ef_construction >= 2 * m`。每個已登入的請求與 worker 都會讀取；只有 root 能寫入。

### `system_prompt_section`

- **用途：** 系統提示詞的有序區段，在每場新對話建立時凍結進去。預設種子與編輯過的區段是同一種資料列；全都可編輯、刪除與重新排序。
- **欄位：** `title`（1 到 200）、`body`（1 到 32,000）、`sort_order`。id 是永不重複使用的 identity，所以過期的頁面不會打到新區段。

---

## 詞彙表

- **Alembic：** 為資料庫結構變更做版本管理並套用的工具。
- **BM25：** 關鍵字排序公式，在一次搜尋中對向量候選片段於記憶體內計算；不儲存任何東西。
- **片段（chunk）：** 從檔案、記憶、摘要或對話訊息切出的簡短可搜尋段落。
- **複合外鍵：** 以兩個欄位建立的連結，這裡是 `(id, user_id)`，使跨帳號的參照成為不可能。
- **嵌入（embedding）：** 捕捉文字語意的一串數字，用於相似度搜尋（以 pgvector 儲存）。
- **MCP：** Model Context Protocol，讓助理呼叫外部伺服器上工具的標準。
- **RLS（資料列層級安全性）：** 篩選查詢可看到或修改哪些資料列的 PostgreSQL 功能。
- **軟刪除：** 把資料列標記為已刪除（`deleted_at`）而不是移除它。
- **故事記憶：** 圖書館員共用故事中，全域、無擁有者的 `memory` 資料列。
