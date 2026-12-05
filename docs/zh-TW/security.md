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
- **故事記憶是檔案共用之外唯一的共用讀取。** 圖書館員的中央故事以全域資料列
  存放在 `memory` 資料表中（`subject = 'story'`、`user_id IS NULL`）。
  `memory_story_read`、`chunk_story_read` 與 `chunk_ngram_story_read` 讓每個
  已登入的帳號都能 SELECT 恰好這些沒有擁有者的資料列（以及它們的分塊與字元
  組）；`*_story_root_write` 只允許 root 交易新增、更新或刪除它們。任何有擁有者
  的資料列（`user` 或 `agent` 記憶及其分塊）都不會對其他帳號可見，典藏查詢也仍會
  篩選擁有者與種類。使用者與代理都無法變更故事記憶（`story_memory_read_only`）。
- **夥伴管理是明文規定的例外。** 在 `/api/v1/admin/companions` 底下，root
  的請求會另外設定交易範圍內的 `app.admin_scope = 'companion'`。資料庫政策
  因此允許 root 跨帳號讀取與管理夥伴相關資料：夥伴選擇與政策、故事進度
  （羈絆）、root 的人格覆寫、生活故事工作，以及
  **生活故事的全文**——這些故事取材自該帳號自己的記憶。此範圍永遠不會觸及
  典藏本身（`file`、`memory`、`chunk`、對話），除 root 之外的角色一律拒絕，
  在模擬工作階段中也不適用。每次閱讀生活故事全文、每次對帳號夥伴的變更，
  都會附加到 `companion_admin_access_log`（root 只能新增與讀取，任何人都
  無法修改或刪除），而故事清單永遠不含內文。帳號的夥伴頁面會明確告知
  管理員可以閱讀這些故事。
- **唯讀共用是唯一由擁有者授予的例外。** 擁有者可以把一個檔案或一個資料夾
  與另一個帳號共用（`file_share`）。接收者可以列出發給自己的共用紀錄；而只有
  在專用的「與我共用」服務中——它只在自己的讀取前後設定交易範圍內的
  `app.share_scope = 'recipient'`——僅限 SELECT 的 `file_share_read` /
  `folder_share_read` 政策才會在共用檔案（或共用資料夾及其下所有內容）仍為
  目前版本且未刪除時開放讀取。擁有者典藏的其他部分（其他檔案、chunk、
  嵌入向量、記憶、摘要、縮圖、對話）都沒有共用政策，因此搜尋、時間軸、關聯
  記憶與代理永遠看不到共用的資料列；服務也會在 SQL 中重複檢查擁有者與子樹
  邊界。接收者永遠無法更新、鎖定、移動或刪除擁有者的資料列；撤銷共用（或刪除
  項目、停用擁有者）會在下一次請求時結束存取，且接收者只會看到相對於共用
  資料夾的路徑。共用對象搜尋只回傳呼叫者以外的啟用中帳號，只含 id、使用者
  名稱與顯示名稱，至少需要兩個字元，每頁最多 20 筆。
- **MCP 伺服器是各帳號私有的資源。** 每個帳號的遠端 MCP 伺服器
  （`mcp_server`、`mcp_server_tool`）在 RLS 下只有擁有者可見，標頭值以與供應商
  金鑰相同的加密方式儲存，只會以標頭名稱與簡短提示傳回。這是「不提供每位使用者
  各自的供應商金鑰」的唯一一項經擁有者核可的例外：這些金鑰屬於該帳號自己選擇的
  服務，絕不與其他帳號共用，也絕不會用於典藏本身的模型。本典藏絕不安裝或執行
  MCP 套件，只接受遠端 Streamable HTTP 伺服器。對外連線會在 DNS 解析時檢查並
  釘選位址：迴路、私人、鏈路本機、電信級 NAT、中繼資料位址，以及它們的 IPv4
  對映、NAT64 或 6to4 形式都會被拒絕；TLS 仍以主機名稱驗證，絕不跟隨轉址，也會
  忽略 `HTTP(S)_PROXY` 環境變數。root 可以在全域的 `mcp_lan_host` 資料表（所有
  帳號可讀、只有 root 可寫）中允許指定的家用網路主機或私人網段；即使如此，迴路、
  鏈路本機與中繼資料位址仍會被封鎖。工具定義會計算雜湊，變更過的工具在擁有者
  再次核准前不會讓模型看到。結果會被包裝成不可信的第三方資料，二進位內容會被
  捨棄，連結絕不擷取，伺服器的說明也絕不會傳給模型。凡是擁有者沒有設為「允許」
  的工具，呼叫前都會等待核准並顯示每個參數。殘餘風險：擁有者信任的 MCP 伺服器
  仍可能傳回誤導的文字，而被允許的唯讀工具仍會收到模型選擇的任何參數；在意時
  請把工具設為「詢問」或「關閉」。
- **RLS 是應用程式邊界，不是主機邊界。** 部署登入是供移轉與維護使用的
  PostgreSQL 超級使用者；應用程式會為請求交易切換至 `apsor_app`。任何
  本機作業系統使用者、任何位於資料庫／快取網路上的容器，或任何能讀取
  `.secrets/`/`.env` 的人，都能繞過 API 與 RLS。請保持主機受信任、將
  資料庫與快取綁定至 localhost 或內部網路、使用不同的主機帳號、為任何
  共用主機設定高強度的資料庫／快取密碼，並在暴露後輪替憑證。未來的強化
  步驟是專用的非超級使用者執行階段登入，加上分開的維護憑證。
- 正式 Compose 檔案不發佈任何主機連接埠；Cloudflare Tunnel 連到 Caddy，
  Caddy 再連到 API。登入節流是記憶體內實作，因此僅限單一程序；請執行一個
  API 程序，或在擴充前將節流移至 Valkey。
- 路徑會拒絕穿越區段、反斜線、控制字元與過長的值。上傳上限為 10 MB，
  且僅限於副檔名允許清單。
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
  不會被放進框架，檔案庫卡片、縮圖與聊天卡片只以文字顯示 HTML 與 SVG。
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
