# 安全性與隱私

[English](../security.md) · **繁體中文** · [简体中文](../zh-CN/security.md)

## 安全性與隱私

- 預設情況下，第一次啟動會以隨機密碼建立 `root`，因此公開的設定表單從一開始
  就是關閉的。這組密碼只會寫入權限為 `0600` 的檔案
  `data/initial-root-password`，絕不寫入記錄檔；第一次登入時必須變更，變更後
  該檔案即被刪除。若設定 `APSOR_ROOT_AUTO_INIT=false`，在沒有任何帳號時
  `/api/v1/auth/setup` 仍是公開的；請先完成設定，再讓這類執行個體透過 tunnel
  對外可達。
- 任何能執行 `docker compose exec api apsor-archive reset-root-password` 的人
  都能接管 root：這個指令會取代 root 的密碼，讓 root 的所有工作階段以及 root
  啟動的模擬工作階段登出，並只印出一次新密碼。因此能在主機上操作容器的權限
  等同於 root，就像取得資料庫憑證一樣。
- 一個 root 加上一般帳號可保護典藏。密碼會以 Argon2 雜湊；工作階段權杖
  只會以 SHA-256 雜湊存放於 `user_session`。cookie 為 HttpOnly、
  SameSite=Lax，並在 `APSOR_COOKIE_SECURE=true` 時為 Secure。臨時密碼
  只會傳回一次，永遠不會被記錄或快取，且帳號必須在載入內容之前變更它。
- 每個私人資料列都帶有 `user_id`；複合外鍵會將系譜留在同一個帳號內，
  且 `apsor_app` 上的 PostgreSQL 強制資料列級安全性即使少了服務篩選
  條件，也會拒絕跨帳號的讀取與寫入。僅限 root 的路由防護會保護帳號與
  全域設定，但 root 不是資料超級使用者，無法透過一般 API 查詢讀取另一個
  帳號的典藏。root 密碼重設與明確模擬是刻意保留的受信任復原能力，可能
  將登入存取權轉移給目標帳號；停止模擬需要 root 密碼、會刪除該
  工作階段，並發出全新的 root 工作階段。請將 root 視為最高信任憑證，且不要
  把 RLS 當成防禦惡意 root 的機制。
- **故事記憶是繼檔案共用之後的第二種共用讀取。** 圖書館員的中央故事以全域資料列
  存放在 `memory` 資料表中（`subject = 'story'`、`user_id IS NULL`）。
  `memory_story_read` 與 `chunk_story_read` 讓每個
  已登入的帳號都能 SELECT 恰好這些沒有擁有者的資料列（以及它們的分塊）；`*_story_root_write` 只允許 root 交易新增、更新或刪除它們。任何有擁有者
  的資料列（`user` 或 `agent` 記憶及其分塊）都不會對其他帳號可見，典藏查詢也仍會
  篩選擁有者與種類。使用者與代理都無法變更故事記憶（`story_memory_read_only`）。
- **生活故事是第三個例外：夥伴管理範圍，僅限 `subject='life_story'`，只能讀取與
  更新，並留下紀錄。** 圖書館員為某個帳號寫下的生活故事，是該帳號自己的
  `memory` 資料列（`subject = 'life_story'`，永遠有擁有者），和任何記憶一樣切成
  `life_story` 視窗；`companion_generated_story` 保留它的中繼資料與
  `memory_id`。兩條政策 `memory_life_story_admin_read`（SELECT）與
  `memory_life_story_admin_update`（UPDATE）只在交易身分為 root、帶有
  `app.admin_scope = 'companion'`，且資料列為 `subject = 'life_story'` 時生效。
  它們永遠不會比對到 `user`、`agent` 或 `story` 記憶，也永遠不能新增；root 的刪除
  是設定 `deleted_at` 的軟刪除。`chunk` 與嵌入向量沒有這類政策，因此 root 讀不到
  任何視窗。`memory` 上的兩個觸發器在每個工作階段都成立：`memory_identity_fixed`
  拒絕任何對記憶 `user_id` 或 `subject` 的變更；`memory_life_story_guard` 拒絕對
  生活故事的每一次新增、更新或刪除，只有夥伴流程的寫入者（交易範圍內的
  `app.life_story_writer = 'worker'`，僅由 `LifeStoryMemoryRepository` 在擁有者的
  工作階段中設定）例外，以及在夥伴管理範圍內只變更 `title`、`content`、
  `updated_at` 與 `deleted_at` 的更新。擁有者與主體的固定不依賴任何設定，在每個
  工作階段都成立。寫入者旗標是防範應用程式錯誤的縱深防禦，不是權限邊界：任何
  `apsor_app` 交易都能設定它，因此它只防止流程以外的程式路徑誤寫生活故事。
  移除軟刪除故事的記憶，以及編輯後重新切分
  視窗，都以 `sync` 背景工作在擁有者自己的工作階段中執行。
  使用者與代理都無法寫入生活故事（`life_story_read_only`）；代理只有在寫下它的
  圖書館員說話時才讀得到它，典藏搜尋永遠看不到它。
- **夥伴管理是明文規定的例外。** 在 `/api/v1/admin/companions` 底下，root
  的請求會另外設定交易範圍內的 `app.admin_scope = 'companion'`。資料庫政策
  因此允許 root 跨帳號讀取與管理夥伴相關資料：夥伴選擇與政策、故事進度
  （羈絆）、root 的人格覆寫、生活故事工作與中繼資料，以及
  **生活故事的全文**（透過上述生活故事政策）——這些故事取材自該帳號自己的記憶。
  此範圍永遠不會觸及典藏的其他部分（`file`、`chunk`、嵌入向量、對話，以及生活
  故事以外的所有 `memory` 資料列），除 root 之外的角色一律拒絕，
  在模擬工作階段中也不適用。每次閱讀生活故事全文、每次對帳號夥伴的變更，
  都會附加到 `companion_admin_access_log`（root 只能新增與讀取，任何人都
  無法修改或刪除），而故事清單永遠不含內文。帳號的夥伴頁面會明確告知
  管理員可以閱讀這些故事。
- **儲存清理只讓 root 看到彙總，永遠看不到名稱。** 在
  `/api/v1/admin/storage-cleanup` 底下，root 只看到各帳號的數量與大小：紙簍
  項目、檔案與位元組數，以及非目前的舊版本與其位元組數。任何檔案名稱、路徑或
  內容都不會離開帳號。這裡沒有新增管理範圍或典藏政策：計數與刪除都在各擁有者
  自己的 RLS 工作階段中執行，而執行紀錄（`storage_cleanup_run`）只有 root
  交易能讀寫。執行時必須重複一份 24 小時內取得的預覽，必須再次輸入 root
  密碼；若會移除的項目比確認過的預覽更多就會被拒絕
  （`409 storage_cleanup_preview_changed`），而且只移除開始時清點的項目或檔案
  ID（紀錄中只保存 ID，永遠不存名稱）。它由背景工作程序以持久工作執行，並以
  嘗試次數作為隔離依據；背景工作程序消失三次的執行會被標記為失敗。它會保留為
  稽核紀錄（誰、何時、條件、各帳號的數量與位元組、狀態）。清除舊版本會保留每個目前版本與每個檔案最新的 K 個
  舊版本，永遠不會動到紙簍項目、故事記憶，或仍有匯入工作在處理的檔案。每個
  受影響的帳號每次執行都會收到一則僅擁有者可見的 `storage_cleanup_notice`，
  它與每批清除在同一個交易中寫入，所以當機也不會隱藏任何移除；通知顯示在其
  紙簍頁面上（「管理員於 <日期> 清除了 N 個項目」）。被清除的版本會留下僅擁有者
  可見的 `storage_cleanup_tombstone`，因此其舊連結會回應
  `file_version_cleaned_up`，其他找不到的情況仍是一般的 `file_not_found`。
- **唯讀共用是唯一由擁有者授予的例外。** 擁有者可以把一個檔案或一個資料夾
  與另一個帳號共用（`file_share`）。接收者可以列出發給自己的共用紀錄；而只有
  在專用的「與我共用」服務中——它只在自己的讀取前後設定交易範圍內的
  `app.share_scope = 'recipient'`——僅限 SELECT 的 `file_share_read` /
  `folder_share_read` 政策才會在共用檔案（或共用資料夾及其下所有內容）仍為
  目前版本且未刪除時開放讀取。服務也會在 SQL 中重複檢查擁有者與子樹邊界。
- **共用檔案可由其接收者搜尋（擁有者決定，2026-12-07）。** 再多一條僅限 SELECT
  的政策 `chunk_share_read`，讓接收者在同一範圍下只能讀取：有效共用所涵蓋、
  目前版本且未刪除之檔案的目前、非暫存 `source_kind = 'file'` chunk。嵌入向量存放
  在 `chunk` 上，因此不會開放其他資料表。`file_share_read` 與 `chunk_share_read`
  使用同一個判斷式，也就是 invoker 函式 `file_share_covers(owner, file_id, path)`，
  因此檔案與其 chunk 在完全相同的共用下可見。此範圍只由「與我共用」repository
  在共用搜尋的敘述前後設定，這些敘述與帳號自己的搜尋分開執行；它在一般查詢中
  永遠不會生效，沒有它，該政策就無法符合。搜尋結果會以擁有者的顯示名稱與共用
  標示共用命中，且只顯示相對於共用根的路徑；chunk 的脈絡式檢索脈絡永遠不會為
  接收者讀取。代理的 `read_file` 透過「與我共用」服務開啟共用命中（只有已索引的
  chunk 文字）。擁有者典藏的其他部分（其他檔案、記憶、摘要、對話歷史、其他 chunk
  種類、縮圖、對話）都沒有共用政策，因此時間軸、關聯記憶與其他所有讀取都維持
  私有。搜尋快取鍵包含可見的共用 id 與每位共用擁有者的索引版本，因此即使是快取
  的查詢，撤銷也會立即生效。該政策開放的是整筆 `chunk` 資料列；不讓接收者讀到
  chunk 的 `context` 與 `embedding` 是應用程式層級的規則，只在一處強制執行：
  「與我共用」repository 只選取 `_SHARED_CHUNK_COLUMNS`（文字與位置），向量比對
  在查詢內完成，不會回傳向量本身。
  接收者永遠無法更新、鎖定、移動或刪除擁有者的資料列；撤銷共用（或刪除
  項目、停用擁有者）會在下一次請求時結束存取，且接收者只會看到相對於共用
  資料夾的路徑。共用對象搜尋只回傳呼叫者以外的啟用中帳號，只含 id、使用者
  名稱與顯示名稱，至少需要兩個字元，每頁最多 20 筆。
- **移動永遠不會悄悄擴大或縮小共用範圍。** 資料夾共用涵蓋資料夾內的一切，因此把
  檔案或資料夾移進共用資料夾，會讓該共用的接收者取得讀取權限；移出則會取消他們的
  權限（被移動項目本身的共用依編號跟著它走）。館員的 `move_file_directory` 在這類
  移動之前一律先詢問本人，不論館員權限開關如何設定；核准卡片以顯示名稱（絕不使用
  電子郵件）列出取得或失去權限的帳號，若檔案或共用在執行前有所變動，已核准的移動
  會以 `approval_stale` 拒絕。本人在檔案庫中自行移動屬於本人的選擇，不會詢問。
- **由同一套位址政策決定什麼是公開位址。** 網路研究與 MCP 共用
  `backend/app/shared/net/address_policy.py`，它建立在標準函式庫（`ipaddress`
  與 `socket`）之上。主機會先轉成瀏覽器會使用的 ASCII 形式：含有 `%` 的主機會
  被拒絕（擷取端可能把 `127%2e0%2e0%2e1` 解碼），非 ASCII 主機則透過 `idna`
  套件以 IDNA 2008 / UTS #46 處理，與瀏覽器使用的對映方式相同，因此全形或
  圓圈字元與 `。` 都無法藏住位址或保留名稱（`１２７.０.０.１` 就是 `127.0.0.1`，
  `ⓛocalhost` 就是 `localhost`），而 `faß.example` 會變成
  `xn--fa-hia.example`；HTTP 用戶端接著收到的就是這個已轉成 ASCII 的主機。`idna`
  拒絕的主機，或含有無效 `xn--` 標籤的主機，都會被拒絕。結果必須是 IP 字面值，或由
  字母、數字、`-` 與 `_` 組成的標籤，因此反斜線（擷取端會把它讀成 `/`，例如
  `127.0.0.1\x.example`）或引號都會被拒絕。所有檢查都在這個 ASCII 主機上進行，
  送出或儲存的也是它。MCP 檢查的正是其 HTTP 用戶端（httpx2）實際連線時使用的
  ASCII 主機名稱。位址必須不是私人、迴路、鏈路本機、多播、未指定、保留或 IPv6
  站台本機（`fec0::/10`）位址，而且可在全球路由，才算公開；後者也排除了電信級
  NAT（`100.64.0.0/10`）、文件範例與效能測試網段。IPv6 中內嵌的 IPv4 也會被
  判斷：IPv4 對映（`::ffff:0:0/96`）或 NAT64（`64:ff9b::/96`、`64:ff9b:1::/48`）
  位址以它所攜帶的 IPv4 位址判斷；6to4（`2002::/16`）或 Teredo（`2001::/32`）
  位址則同時以 IPv6 本身與內嵌的 IPv4 位址判斷，因此即使內嵌的 IPv4 位址是公開
  位址，也永遠不算公開（除非 root 把它加入允許清單，否則 MCP 會拒絕這種 6to4
  位址）。瀏覽器與 C
  函式庫仍接受的舊式 IPv4 寫法（`127.1`、`0x7f000001`、`2130706433`、
  `0177.0.0.1`）會以 `inet_aton` 讀成它所代表的點分位址，並以該位址判斷；最後
  一段是數字、卻不是有效位址的主機（`0x.1`、`1.2.3.4.5`）絕不會被當成名稱。
  `localhost`、`local`、`internal` 以及其下的所有名稱都是保留名稱。`web_fetch`
  只檢查 URL 文字，因為 URL 由 DeepSeek、Tavily 或 Exa 在自己那一端解析並擷取：
  它會拒絕保留名稱與非公開的位址字面值，並以點分形式送出舊式寫法。這是縱深
  防禦，而不是 DNS 檢查。
- **網址下載只連到公開網際網路。** agent 的 `download_url` 工具只排入一筆資料列；
  專用的 worker 以與 MCP 相同的釘選設計（`app/infrastructure/net/`）抓取網址：網址
  不可帶帳密，保留名稱與非公開的位址字面值會在任何查詢之前被拒絕，主機只解析一次
  且每個解析出的位址都必須是公開的（下載沒有家用網路允許清單），連線釘選在已審核的
  位址上，TLS 會驗證主機名稱，proxy 變數會被忽略，重新導向以手動跟隨（最多 5 次，
  每一跳都重新審核，絕不從 `https` 導向 `http`）。內容受 `APSOR_URL_DOWNLOAD_MAX_BYTES`
  與單一檔案上傳上限限制，下載停止時會刪除部分物件，日誌只記錄網址的協定與主機，絕不記錄
  其路徑或查詢字串。
- **MCP 伺服器是各帳號私有的資源。** 每個帳號的遠端 MCP 伺服器
  （`mcp_server`、`mcp_server_tool`）在 RLS 下只有擁有者可見，標頭值以與供應商
  金鑰相同的加密方式儲存，只會以標頭名稱與簡短提示傳回。這是「不提供每位使用者
  各自的供應商金鑰」的唯一一項經擁有者核可的例外：這些金鑰屬於該帳號自己選擇的
  服務，絕不與其他帳號共用，也絕不會用於典藏本身的模型。本典藏絕不安裝或執行
  MCP 套件，只接受遠端 Streamable HTTP 伺服器。通訊協定本身（版本協商、工作
  階段、JSON-RPC、SSE）由官方 MCP Python SDK（`mcp`）處理，版本以雜湊鎖定，因此
  會出現在 SBOM 與相依套件稽核中；本典藏只提供 SDK 所使用的 HTTP 用戶端，並由
  這個用戶端執行以下規則。對外連線會在 DNS 解析時檢查並釘選位址：每個解析出的
  位址都必須通過上述位址政策（迴路、私人、鏈路本機、站台本機、電信級 NAT、中繼
  資料位址，以及它們的 IPv4 對映、NAT64、6to4 或 Teredo 形式都會被拒絕）；
  `localhost`、`*.localhost`、`local`、`internal` 與 `metadata.google.internal`
  這些名稱，以及任何不是標準 IP 字面值的數字寫法，在查詢之前就會被拒絕；TLS 仍以
  主機名稱驗證，請求只送往儲存的 URL，絕不跟隨轉址（連 SDK 原本會接受的同源轉址
  也不例外），回應超過 4 MiB 即中止，絕不開啟由伺服器發起的 GET 串流，也會忽略
  `HTTP(S)_PROXY` 環境變數。root 可以在全域的 `mcp_lan_host` 資料表（所有帳號
  可讀、只有 root 可寫）中允許指定的家用網路主機（包括以 DNS 回應判斷的
  `.local` 與 `.internal` 名稱）或私人網段。允許清單中的 IPv4 網段也會比對內嵌
  在 IPv4 對映、NAT64、6to4 或 Teredo 位址中的 IPv4 位址。即使如此，迴路、鏈路
  本機、中繼資料、多播、未指定與保留位址，包括內嵌在對映、NAT64、6to4 或
  Teredo 位址中的這些位址，仍會被封鎖。工具定義會計算雜湊，變更過的工具在擁有者
  再次核准前不會讓模型看到。工具參數會以官方 `jsonschema` 驗證器，依結構描述宣告的
  方言（預設為 Draft 2020-12）對照已核准的輸入結構描述檢查。它的參照登錄沒有擷取
  函式，因此 `$ref` 只會在結構描述內部解析，結構描述永遠無法讓典藏去擷取某個 URL；
  無效或參照到自身之外的結構描述會拒絕呼叫。正規表示式關鍵字（`pattern`、
  `patternProperties`，以及依賴它們的 `unevaluatedProperties`）與 `format` 不會被
  強制檢查：Python 的正規表示式沒有時間上限，來自不可信伺服器的模式可能回溯好幾
  分鐘，讓典藏對每個帳號都停擺。只有在結構描述沒有 `patternProperties` 時，
  `additionalProperties` 才會只對照 `properties` 判斷；有 `patternProperties` 時
  則完全不判斷，因為決定哪些鍵可被接受的模式從不執行。檢查本身也有上限：含有
  超過 100 個項目之陣列的參數不會被檢查，而花費超過固定工作預算的檢查會被放棄。
  預算會計入每個被評估的關鍵字、關鍵字所列出的每個子結構描述或名稱、關鍵字套用子
  結構描述的每個項目或鍵、`$ref` 所需的每個 JSON 指標片段或整份結構描述的搜尋，以及
  每個找到的錯誤，再加上 `enum` 與 `const` 所比對之值的大小、`uniqueItems` 所比對之
  陣列的大小，以及錯誤所針對之值的大小；最多只會描述八個問題，每個只指名一個屬性。
  結構描述本身對照其 meta-schema 的有效性檢查，每個結構描述在每個程序中只執行一次，
  結果會被快取。含有超過 400 個 JSON 值或含有超過 300 個項目之陣列的結構描述會略過
  這項 meta-schema 檢查（因為這項檢查不計入預算），但它的參數仍會在預算內被檢查；
  如果這樣的結構描述含有無法評估的關鍵字值，參數會未經檢查地交給伺服器，而不會被
  拒絕；但 jsonschema 仍可評估的格式錯誤關鍵字可能會拒絕參數。含有大到無法比較之
  數字的參數也會交給伺服器判斷。我們在大小上限內找到最慢的結構描述與參數，在結構描述第一次檢查時約花費
  0.1 秒與數 MB 記憶體（大部分是 meta-schema 檢查），結果快取或略過之後約花費
  0.03 秒（中位數；在負載很重的主機上，單次執行曾達 0.25 秒）。被略過的參數會未經
  檢查地交給伺服器，伺服器仍會自行判斷自己的參數，而略過這件事只會以計數記錄在
  日誌中。檢查在
  載入工具的資料庫交易關閉之後才執行。結果會被包裝成不可信的第三方資料，二進位內容會被
  捨棄，連結絕不擷取，伺服器的說明也絕不會傳給模型。凡是擁有者沒有設為「允許」
  的工具，呼叫前都會等待核准並顯示每個參數。殘餘風險：擁有者信任的 MCP 伺服器
  仍可能傳回誤導的文字，而被允許的唯讀工具仍會收到模型選擇的任何參數；在意時
  請把工具設為「詢問」或「關閉」。
- **模型撰寫的程式碼在沒有主機存取的沙箱中執行。** 代理唯一的工具 `run_code` 會在
  Monty（Pydantic 以 Rust 撰寫的直譯器，`pydantic-monty`，固定版本並鎖定雜湊）中、
  於 worker 子行程內執行模型的 Python。每次執行都使用全新的 worker；不掛載任何東西，
  程式沒有檔案系統、網路、環境、子行程或時鐘休眠：這類呼叫會在程式內被拒絕。它對外
  的唯一途徑是三個主機函式（`search_tools`、`get_tools`、`call_tool`），而
  `call_tool` 走的路徑與直接的工具呼叫完全相同：參數驗證、帳號開關、核准、MCP
  權限、配額，以及擁有者的 RLS 工作階段。每次執行在執行時間、heap、遞迴、主機呼叫
  與列印輸出上都有上限，每個程序同時最多執行 `APSOR_AGENT_CODE_WORKERS` 個程式；
  達到上限或當機的 worker 會被丟棄，該次執行回報錯誤。因核准而暫停的程式會以
  Monty 傾印儲存在僅擁有者的 `agent_approval` 列上；傾印未經驗證，因此絕不儲存在
  其他地方，會在核准被處理或過期時清除，且只還原到新的沙箱中，在那裡它擁有同樣的
  三個函式，別無其他。殘餘風險：這個沙箱是個年輕的專案；它只是一層防護，其後的
  工具路徑仍保有各自的檢查。
- **RLS 是應用程式邊界，不是主機邊界。** 部署登入是供移轉與維護使用的
  PostgreSQL 超級使用者；應用程式會為請求交易切換至 `apsor_app`。任何
  本機作業系統使用者、任何位於資料庫／快取網路上的容器，或任何能讀取
  `.secrets/`/`.env` 的人，都能繞過 API 與 RLS。請保持主機受信任、將
  資料庫與快取綁定至 localhost 或內部網路、使用不同的主機帳號、為任何
  共用主機設定高強度的資料庫／快取密碼，並在暴露後輪替憑證。未來的強化
  步驟是專用的非超級使用者執行階段登入，加上分開的維護憑證。
- **HNSW 索引不是存取途徑。** worker 以部署登入身分，在自己的 autocommit
  連線上建立與刪除向量索引，因為 `CREATE INDEX CONCURRENTLY` 不能在交易中
  執行。DDL 不會把任何資料列讀進應用程式，而它用來規劃的維護工作階段只回傳
  擁有者 ID 與數量。索引涵蓋同一模型下每個帳號的資料列，但搜尋只能在自己的
  `user_session` 中使用它：查詢會篩選 `user_id` 與目前的模型，而強制 RLS
  會在回傳之前移除其他帳號的資料列。root 的向量搜尋狀態只顯示數量與索引名稱，
  從不顯示內容。仍有一個殘餘的旁路：HNSW 走訪也會經過其他帳號的資料列，所以
  搜尋的延遲會些微受到其他帳號儲存量的影響。它不會洩漏內容；若連這點都在意，
  請使用 `exact` 模式。
- 正式 Compose 檔案不發佈任何主機連接埠；Cloudflare Tunnel 連到 Caddy，
  Caddy 再連到 API。
- **登入節流。** 密碼嘗試次數以 `limits` 函式庫的移動時間窗
  （`MovingWindowRateLimiter`）記在 Valkey 中，因此所有 API 程序共用同一份
  計數，每個鍵也會自行過期。每次嘗試都會在查詢帳號與 Argon2 驗證之前以原子
  操作（`hit`）計入，因此並行請求無法驗證超過上限的密碼次數。時間窗依用戶端
  位址與使用者名稱分開計算：在 `APSOR_LOGIN_WINDOW_MINUTES`（預設 5）分鐘內
  嘗試 `APSOR_LOGIN_ATTEMPT_LIMIT` 次（預設 10）後，之後的嘗試會回應
  `429 login_throttled`，直到時間窗移過為止；輸入正確密碼則會清除計數。IPv4
  位址（包括對應到 IPv4 的 IPv6 位址）各自一個時間窗；IPv6 位址則擴大到其
  /64，也就是一個用戶通常分配到的區塊，因此在其中輪換位址毫無幫助。結束模擬
  工作階段與確認儲存空間清理各自使用獨立的計數，上限相同。若無法連上
  Valkey，節流會改用程序內的記憶體時間窗，與快取的做法一致：Valkey 是可拋棄
  的，它停擺時既不會把所有帳號鎖在門外（fail closed），也不會停止節流
  （fail open）。失敗後 15 秒內不再嘗試 Valkey（每次呼叫 Valkey 最多等待
  0.5 秒），且每次停擺與每次恢復各記錄一次。停擺期間記在記憶體中的嘗試，不會
  在 Valkey 恢復時複製過去，因此每次停擺最多可能讓每個位址與使用者名稱多出一個
  時間窗的嘗試次數。Valkey 以 `allkeys-lru` 執行，
  記憶體吃緊時可能在時間窗結束前淘汰節流鍵；這些鍵相對於 256 MB 的上限非常
  小，但請把節流視為煞車，而非保證。我們刻意不設只看使用者名稱的上限：不論
  位址的計數器會讓任何人都能鎖住任何帳號（包括 root），而這正是依位址分開
  計算所要防止的阻斷服務。分散式猜測則由各位址的時間窗（每 5 分鐘 10 次猜測
  就需要另一個 IPv4 位址或另一個 IPv6 /64）、至少 10 個字元的密碼與 Argon2
  的運算成本來限制；若需要更多防護，可在 Tunnel 前加上 Cloudflare 的速率限制
  規則。[部署](deployment.md)說明如何提前解除鎖定。
- **未知的使用者名稱與錯誤密碼花費相同時間。** 每次登入都會執行一次 Argon2
  驗證：對帳號的雜湊，或在使用者名稱不存在時，對一個以相同參數只建立一次的
  固定假雜湊。兩者都回應 `401 invalid_credentials`，因此回應內容與耗時都不會
  透露哪些使用者名稱存在。
- **大量登入嘗試。** 每次 Argon2 雜湊與驗證都在專用的兩條執行緒上執行（每次約
  64 MiB），這限制了 Argon2 的記憶體用量，也不佔用其他工作共用的執行器。單靠
  執行緒池並不能限制排在它前面的佇列，而每個等待中的登入都佔著一條資料庫連線，
  因此另有兩道限制，避免大量嘗試拖垮 API：
  - 先檢查一個不分使用者名稱、依位址計算的時間窗，上限為每個使用者名稱上限的
    三倍（預設每 5 分鐘 30 次）。單一位址無法靠輪換捏造的使用者名稱塞滿佇列。
    它只會暫停來自該位址的登入，絕不會鎖住帳號，輸入正確密碼也不會清除它。若
    `FORWARDED_ALLOW_IPS` 沒有涵蓋 Caddy 的位址，所有訪客都會共用 Caddy 的位址，
    這個時間窗就會變成每 5 分鐘 30 次登入的全域上限；請見下方關於用戶端位址的
    說明。
  - 當已有 8 個密碼檢查在排隊或執行時，登入、變更密碼、結束模擬工作階段與 root
    密碼確認會立即回應 `429 login_throttled`，而不是等待。在動到任何時間窗之前
    會先做一次低成本的佇列檢查，因此因佇列過深而被拒的請求通常不會消耗該位址的
    額度（通過低成本檢查、但被執行緒池本身的檢查拒絕的請求，已經用掉了時間窗）。變更密碼另有依位址與帳號計算的時間窗（上限同每個使用者名稱），輸入
    正確的目前密碼後會清除。

  只有以下工作仍會排隊而不被拒絕：root 的主機指令（`init-root`、
  `reset-root-password`）、啟動時的工作（假雜湊與首次執行的 root 帳號）、root
  建立帳號與重設密碼，以及變更密碼在驗證目前密碼之後對新密碼的雜湊。除了首次執行的
  `/auth/setup` 表單（只在還沒有任何帳號時回應；請在對外開放前先建立 root），
  匿名訪客都碰不到這些工作。分散在許多位址的大量嘗試仍可能達到佇列上限，讓登入暫時
  被拒，但不會拖住其他請求；若這很重要，請在登入路徑上加一條 Cloudflare 速率
  限制規則。
- **用戶端位址只來自受信任的轉送點。** 節流依 uvicorn 回報的位址計算，這必須
  是訪客本人，而不是 Caddy，也不能是訪客自己寫進去的值。在 Tunnel 後方，
  鏈路是 Cloudflare → `cloudflared` → Caddy → uvicorn：
  1. Cloudflare 把 `CF-Connecting-IP` 設為連到其邊緣節點的位址。Cloudflare
     建議使用它而非 `X-Forwarded-For`；後者只會被附加，左側部分是用戶端自行
     送出的內容。
  2. 在這個堆疊中 Caddy 不發佈任何連接埠，只有 `cloudflared` 與同一網路的
     容器能連到它。Caddy 信任這些對端
     （`APSOR_CADDY_TRUSTED_PROXIES=private_ranges`），並只從
     `CF-Connecting-IP` 讀取訪客位址（`client_ip_headers`）。
  3. Caddy 以這一個位址取代 `X-Forwarded-For`
     （`header_up X-Forwarded-For {client_ip}`），而不是在後面附加，並移除
     api 從不讀取的 `CF-Connecting-IP`（`header_up -CF-Connecting-IP`）。
  4. Uvicorn 的 `ProxyHeadersMiddleware` 只接受 `FORWARDED_ALLOW_IPS` 中對端
     送來的 `X-Forwarded-For`。api 不發佈連接埠，只有 Compose 網路中的容器能
     連到它；因為 Caddy 容器的位址在啟動時才指派，清單使用私有位址範圍。
     絕對不要設成 `*`。

  在家用網路安裝（`docker-compose.local.yml`）中，瀏覽器以私有位址直接連到
  Caddy 的 8080 埠，因此 Caddy 只信任自己的迴路位址（`127.0.0.1/32 ::1/128`）：
  它忽略所有轉送標頭，改用連線本身的位址。因此用戶端送出的標頭永遠不會成為
  它的位址：Caddy 的值不是來自 Cloudflare 就是來自 TCP 連線，並且一定會覆寫
  送到 uvicorn 的標頭。Compose 網路上的程序仍可向 api 宣稱任意位址；該網路
  屬於下方所述受信任主機的範圍。若不透過 Compose 執行 API，uvicorn 維持預設，
  只信任迴路位址。

  信任這些轉送點的影響：
  - Caddy 的存取記錄（`caddy-logs` 磁碟區中的 `access.log`，每 100 MiB 輪替、
    保留五個檔案、最多七天）與 uvicorn 的存取記錄，現在記下的是每位訪客的
    真實位址，而不是 Tunnel 的位址。請把它們視為個人資料，並縮短保留期限。
  - Uvicorn 也會採用同一批對端送來的 `X-Forwarded-Proto`，因此透過 HTTPS 連到
    Cloudflare 的請求，在應用程式中會顯示為 `https`。
  - `FORWARDED_ALLOW_IPS` 假設 Docker 分配的是 RFC 1918 網段（其預設值）。若
    daemon 的 `default-address-pools` 使用其他範圍，api 就不再信任 Caddy，所有
    訪客又會共用 Caddy 的位址；請把該網段加入 `docker-compose.yml` 的
    `FORWARDED_ALLOW_IPS`。
- 路徑會拒絕穿越區段、反斜線、控制字元與過長的值。上傳上限為 root 在設定中
  設定的單一檔案上傳上限（`ingest_config.max_upload_bytes`，預設 100 MB，1 MB 到 1 GB），
  於串流時強制執行，且僅限於副檔名允許清單。
- 來自檔案與記憶的 HTML 會透過 React 以文字呈現。代理 Markdown 使用
  `skipHtml`；DOCX 預覽會在停用指令碼的沙箱中執行，PPTX 投影片則繪製到本機
canvas。UI 永遠不會使用
  `dangerouslySetInnerHTML`。
- **HTML 與 SVG 預覽**會執行檔案本身的標記（包括指令碼），並以各自獨立的
  多層防護隔離：
  1. iframe 只有 `sandbox="allow-scripts"`，因此頁面具有不透明來源：它無法
     讀取應用程式的 cookie、儲存空間、DOM 或 API，也無法提交表單、開啟彈出
     視窗或導覽頂層視窗；
  2. `srcdoc` 文件的第一個 `<head>` 元素是政策
     `default-src 'none'; script-src 'unsafe-inline'; style-src
     'unsafe-inline'; img-src data: blob:`（再加上 `data:` 字型與媒體），因此
     它無法從網路載入任何東西。檔案稍後加入的政策只能增加限制，因為請求必須
     通過每一條政策；
  3. 只有一個訊息通道：應用程式只接受來自該框架自身視窗的
     `{type: "apsor-frame-height", height: number}`，高度限制在 80–20,000 px，
     其他一律忽略；
  4. 應用程式文件附帶 `Content-Security-Policy: frame-src 'self'`，因此框架
     無法（透過指令碼、連結或 meta refresh）把自己導覽到其他網站並在 URL 中
     夾帶資料。
  殘餘風險：沙盒中的指令碼仍可消耗 CPU，且並非每個瀏覽器的 WebRTC 都受 CSP
  管制，因此惡意頁面可能嘗試藉此向外傳訊；它能洩漏的只有檔案本身的內容。
  未來可選擇從獨立的使用者內容網域（例如 `usercontent.archive.example.com`）
  提供預覽，讓即使沙盒被突破也只會落在另一個來源。HTML 檔案的索引分塊永遠
  不會被放進框架，瀏覽器也永遠不會把 HTML 或 SVG 原始檔載入成圖片：檔案庫卡片以
  文字顯示 HTML，SVG 則顯示下述由伺服器產生的縮圖。
- **SVG 縮圖**在伺服器上轉成點陣圖，但絕不在 API 或 worker 程序本身中進行。一個短暫的
  子程序（`python -I`、空的環境變數、空的工作目錄）從標準輸入接收最多 2 MiB，並在
  10 秒後被終止，且每個程序同一時間最多只執行一個這樣的子程序。它會限制自己的位址
  空間（512 MiB）、CPU 時間、開啟檔案數與檔案寫入。它也會嘗試進入空的網路命名空間，
  但這只是盡力而為：Docker 的預設設定會拒絕，因此在一般部署中子程序仍保有容器的網路；
  真正的防護是轉換器沒有網路客戶端，且所有外部參照都會先被移除。worker 容器的記憶體
  上限為 2 GB。SVG 以
  `defusedxml` 解析（不接受外部實體），所有不是同文件 `#fragment` 或 `data:` URL 的
  `href` 都會被移除，因為轉換器否則會從任何本機路徑讀取 `<image>` 或 `<feImage>`，
  例如其他帳號的原始檔；接著由 resvg 繪製：它不執行指令碼、沒有網路客戶端，也忽略
  `foreignObject`。逾時或無效的檔案會記錄為縮圖失敗，最多重試三次；幾 KB 卻展開成
  數百萬個圖形的繪圖，最多只耗用一個子程序十秒，絕不影響瀏覽器。單元測試檢查
  `<use>` 大量展開會逾時、本機檔案與遠端 URL 永遠不會被載入，以及指令碼不會執行。
  聊天中 HTML 或 SVG 檔案的卡片透過同一個框架元件呈現，沙盒、`srcdoc` 與訊息
  過濾都完全相同，沒有第二條呈現路徑。框架位於卡片開啟按鈕的旁邊，絕不放在
  按鈕或連結之內；在讀者點一下之前它是惰性的（不接受指標或鍵盤輸入），只在
  接近畫面時建立，且同時最多執行四個，藉此限制一段充滿頁面的長對話所能使用的
  CPU。超過 512 KiB、沒有儲存原始檔或載入失敗的檔案維持文字卡片。單元測試會
  檢查聊天路徑只呈現 `sandbox="allow-scripts"` 與 `buildSandboxedSrcdoc` 產生
  的文件，且沒有任何聊天模組自行建立框架。
- 原始檔永遠不會在應用程式來源上執行。`/content` 會送出 `nosniff`，並對 PDF
  以外的所有類型送出 `default-src 'none'; img-src data:; style-src
  'unsafe-inline'; sandbox`；`/download` 會送出附件 disposition、`nosniff` 與
  `default-src 'none'; sandbox`，因此直接開啟的 HTML 或 SVG 原始檔不會有作用。
- DeepSeek 金鑰位於 `.secrets/deepseek.env` 或環境中。它永遠不會被
  記錄、傳回或提交。從設定頁儲存的金鑰會在 PostgreSQL 中加密，且只會
  以四字元提示傳回。
- 物件儲存憑證位於已列入 gitignore 的 `.secrets/r2.env` 或 `.secrets/s3.env`
  （隨附的 RustFS 另有 `secrets/` 下的 Docker secret 檔案），以唯讀方式掛載，
  且永遠不會成為容器環境變數。儲存桶是私人的，沒有預先簽署或公開 URL。
- AI 呼叫會發生在摘要與代理回合。若供應商失敗，API 會傳回穩定的錯誤，
  而不是編造答案。

## Google 連接器

擁有者核准了對「禁止每位使用者各自持有供應商金鑰」的第二個狹窄例外：**每個帳號的 Google 連線**。使用者指南是 [Google 連接器](./google.md)；本節說明儲存了什麼、如何保護。

- **root 的 OAuth 用戶端**是一筆全域資料列（`connector_oauth_client`）：用戶端 ID、以供應商金鑰加密方式加密的用戶端密鑰、重新導向 URI、啟用開關，以及憑證測試上次通過的時間。它與其他全域設定一樣，所有人可讀、僅 root 可寫。密鑰絕不回傳、記錄，也不會放進 URL 或環境變數，而且只在對 Google 權杖端點的憑證測試通過後才會儲存。
- **每個帳號的連線**（`connector_connection`）是一筆僅限擁有者、強制 RLS 的資料列：Google 帳號的 subject id、作為標籤的位址、已授予的範圍、以同一種加密方式加密的**更新權杖**，以及狀態。每個帳號最多一筆。權杖絕不回傳、記錄或共用，隨帳號刪除（`ON DELETE CASCADE`），而且只用於該帳號自己的 Gmail、日曆與聯絡人工具，絕不用於 archive 的 AI 模型呼叫。短效的存取權杖不會儲存。模型永遠看不到權杖。root 無法透過一般 API 查詢讀取其他帳號的連線，連線端點也不帶任何密鑰。
- **登入身分**（`auth_identity`）把 Google subject id 綁定到一個帳號，讓登入能在還沒有使用者上下文時找到帳號，因此與 `user_session` 一樣不受 RLS 管轄。一個 subject 最多屬於一個帳號，一個帳號最多一個身分。它只會讓已連結、啟用中的帳號登入，root 也包含在內（root 密碼照樣可用）：**沒有自動註冊**。模擬期間禁止連結，登入與密碼登入使用同一種節流。
- **OAuth 流程**使用官方的 `google-auth`、`google-auth-oauthlib` 與 `google-api-python-client` 函式庫，絕不自己手寫 OAuth 或 REST。它使用 **PKCE**、一次性的 **`state`**，以及在驗證過的 ID 權杖中檢查的 OpenID **`nonce`**。待處理的請求（`connector_oauth_state`，不受 RLS 管轄）只儲存 state 的 SHA-256、加密的 PKCE verifier、nonce、用途與十分鐘的到期時間；第一次使用即被消耗。流程以短效的 `HttpOnly`、`SameSite=Lax` cookie 綁定到發起它的瀏覽器，且該 cookie 必須與 state 相符。回呼只會以重新導向到固定的內部頁面作答，錯誤代碼來自允許清單，因此不可能成為開放重新導向，也不會反映來自 Google 的文字。失敗的流程所取得的更新權杖會立即撤銷。登入只要求 `openid` 與 `email`；連結則另外要求 Gmail、日曆與聯絡人範圍，並帶上 `include_granted_scopes`，因此重新連結會保留先前的授權。
- **重新導向 URI** 必須是 `https`（純 `http` 只限 `localhost`），以 `/api/v1/connectors/google/callback` 精確結尾，且不得帶有查詢字串、片段或帳密。
- **代理工具。**範圍是 `gmail.modify`（讀取、整理、起草、寄出、丟垃圾桶；**郵件永遠不會被永久刪除**，「刪除」就是 Gmail 垃圾桶）、`calendar.events` 與 `contacts`（People API；**刪除的聯絡人會永遠消失**，Google 不保留副本）。`gmail_send`、`gmail_trash`、三項日曆寫入與三項聯絡人寫入會等待使用者的核准卡片，不受任何其他核准設定影響，卡片會顯示郵件、活動，或聯絡人目前的樣子。聯絡人寫入一律會詢問：沒有任何排程能授予它們。其他動作唯一的例外是每日排程的逐一動作選擇開放（`agent_schedule.auto_approve`，預設為空）：在該排程啟動的執行中，它列出的每項動作都不經卡片直接執行。後端依據執行的 `origin = schedule` 與 `schedule_id` 以及排程列決定，絕不依據模型的引數；使用者啟動的執行一律會詢問，每個這類結果都以 `auto_approved = "schedule"` 儲存。代理的 `manage_schedule` 工具沒有任何方式設定它們：它只能在一張核准卡片上請求，由使用者勾選動作，而排程啟動的執行只能列出與讀取排程，因此排程永遠無法自行建立排程或擴大排程的權限。由於排程執行會在無人看顧時讀取不可信的郵件，每項選擇開放都是擁有者刻意的選擇，並附有明顯的警告（[代理](./agent.md#排程執行中的核准)）。轉寄只送文字，日曆寫入會通知賓客。日曆、郵件與聯絡人內容被包成不可信的第三方資料（`<google_result ... trust="untrusted">`），所以惡意郵件無法對代理下命令；就算模型仍被誤導，核准關卡也會限制損害。附件只列出、絕不開啟。除非帳號有具備所需範圍的有效連線，否則工具會被隱藏。
- **中斷連結**會在同一個交易中刪除連線與身分，然後請 Google 撤銷權杖（盡力而為；不論如何權杖都已從 archive 消失）。Google 回報已撤銷或過期的權杖，會把連線標記為需要重新連結並停止工具。root 移除用戶端會停止登入與工具，但不會在 Google 端撤銷權杖。
- **不儲存：**郵件、活動與聯絡人。它們依需求擷取，只出現在對話中，除非使用者請代理儲存。

殘餘風險與 MCP 相同：使用者若核准了模型依據惡意郵件所寫的郵件或活動，仍可能被誘騙，所以接受核准卡片之前請先閱讀。

## 供應商金鑰加密

供應商與端點金鑰、MCP 標頭值、Google 用戶端密鑰與 Google 更新權杖，都以 Fernet 權杖（PyCA `cryptography`）
儲存。主金鑰來自以下三種來源之一：

- **產生的金鑰檔案（預設）。** 未設定 `APSOR_SECRET_KEY` 時，第一次啟動會把
  隨機的 Fernet 金鑰寫入 `data/.secret_key`（Docker 中為 `/data/.secret_key`，
  權限 `0600`），之後每次啟動都讀取它。
- **Fernet 金鑰。** `APSOR_SECRET_KEY` 中的有效 Fernet 金鑰（32 位元組的
  url-safe base64）會原樣使用，不經任何推導。
- **通關密語。** `APSOR_SECRET_KEY` 的其他任何值，都以 `cryptography` 的
  Argon2id 延展，這是其 Fernet 指南為密碼規定的作法
  （[Using passwords with Fernet](https://cryptography.io/en/latest/fernet/#using-passwords-with-fernet)）：
  輸出 32 位元組、3 次迭代與 64 MiB 記憶體（該頁引用 RFC 9106 給記憶體受限
  應用程式的數值）、4 條 lane，以及 16 位元組的隨機 salt
  （[Argon2id 參考文件](https://cryptography.io/en/latest/hazmat/primitives/key-derivation-functions/#argon2id)
  要求 16 位元組以上的隨機 salt）。第一次啟動會把 salt 以 base64 編碼寫入
  `data/.secret_key_salt`（權限 `0600`）；API 與 worker 共用它，每次啟動都會
  從相同的通關密語與 salt 推導出相同的金鑰。

需要備份的內容：PostgreSQL 只保存密文。預設路徑請保存 `data/.secret_key`；
通關密語路徑請一起保存通關密語與 `data/.secret_key_salt`。兩者都放在同一組
備份中，但與資料庫傾印分開存放。salt 不是祕密，但沒有它就無法以通關密語重建
金鑰。salt 檔案遺失時，啟動會寫入新的 salt 並記錄警告，接著在改動任何祕密之前
先清點已儲存的祕密。若至少儲存了一個祕密，且沒有任何一個能以任何金鑰解密，
就代表 salt 已遺失：該次啟動會移除自己剛寫入的 salt 檔案，並以指出通關密語與
salt 檔案的錯誤停止。由於新的 salt 已被移除，每次重新啟動（Compose 會自動
重新啟動服務）都會以同樣方式停止，直到還原原本的 `data/.secret_key_salt`、
更正通關密語，或清除已儲存的金鑰為止（見下方「若 salt 永久遺失」）。API 與 worker 會依序做出這個判斷，因此兩者都不會在對方
已移除的 salt 上繼續執行。若部分祕密可以解密、部分不行（例如以較早的
`APSOR_SECRET_KEY` 儲存的資料列），啟動會繼續：舊金鑰的資料列會被輪替，其餘
保持不動，只以 ERROR 記錄其數量；請重新輸入那些金鑰。

較早的版本以單次、無 salt 的 SHA-256 把通關密語轉成金鑰。在通關密語路徑上，
這把舊金鑰會留在 `MultiFernet` 中作為只供解密的備援，因此舊密文與還原的較舊
備份仍可解密。接著每次 API 與 worker 啟動都會以 `MultiFernet.rotate` 改寫
每個未使用 Argon2id 金鑰的密文：四個供應商資料表在 root 的 `system_session`
中處理；`mcp_server` 資料列則先由 `maintenance_session` 只列出擁有者 id，再在
各擁有者自己的 `user_session` 中處理。每次更新都是針對舊密文的比較後設定，
因此不會覆蓋同時發生的變更，日誌也只記錄數量。已使用 Argon2id 金鑰的資料列
不會再被改動，所以每列只會輪替一次。Fernet 金鑰與金鑰檔案路徑沒有舊金鑰，
永遠不需要輪替。

輪替是單向的：若要回退到較早的版本，請還原升級前取得的資料庫傾印，或重新
輸入供應商金鑰。升級前取得的資料庫傾印仍保存舊的無 salt 密文；升級穩定後
請汰除它們，若通關密語可能外洩，請更換通關密語（並依下方步驟清除後重新輸入金鑰）。

### 若 salt 永久遺失

salt 停止會擋下整個典藏，而不只是 AI 功能。無法還原原本的
`data/.secret_key_salt` 時，請改為放棄已儲存的金鑰：沒有它就無法解密這些
金鑰。刻意更換通關密語時也適用相同步驟，因為新的通關密語同樣無法解密舊金鑰。

1. 停止使用金鑰的服務，讓資料庫繼續執行：`docker compose stop api worker`。
2. 以資料庫擁有者登入（隨附的 Compose 檔案中為 `apsor`）清除每個已儲存的
   金鑰。此登入是超級使用者（或具有 BYPASSRLS），這些啟用 FORCE ROW LEVEL
   SECURITY 的資料表需要如此；僅是擁有者的話，更新不會影響任何資料列：

   ```bash
   docker compose exec -T db psql -U apsor -d apsor_archive <<'SQL'
   UPDATE chat_provider_config SET api_key_ciphertext = NULL, api_key_hint = NULL;
   UPDATE embedding_provider_config SET api_key_ciphertext = NULL, api_key_hint = NULL;
   UPDATE web_search_provider_config SET api_key_ciphertext = NULL, api_key_hint = NULL;
   UPDATE web_fetch_provider_config SET api_key_ciphertext = NULL, api_key_hint = NULL;
   UPDATE mcp_server SET headers_encrypted = NULL, key_hint = NULL;
   DELETE FROM connector_oauth_state;
   DELETE FROM connector_oauth_client;
   UPDATE connector_connection SET refresh_token_encrypted = NULL, status = 'revoked',
     last_error_code = 'google_token_revoked';
   SQL
   ```

3. 正常啟動（`docker compose up -d`）。沒有已儲存的金鑰後，啟動會寫入新的
   salt 並繼續。
4. root 在設定中重新輸入供應商與端點金鑰，各帳號重新輸入自己 MCP 伺服器的
   標頭。root 重新設定 Google 用戶端，各帳號重新連結 Google。
