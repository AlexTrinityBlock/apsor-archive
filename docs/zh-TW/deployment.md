# 部署

[English](../deployment.md) · **繁體中文** · [简体中文](../zh-CN/deployment.md)

## 快速開始

Apsor Archive 以 Docker Compose 在一台機器上執行。你需要
[Docker](https://docs.docker.com/get-docker/)（含 `docker compose` 指令），以及
大約 4 GB 的可用記憶體。你可以用下列兩種方式之一連進來：

- **只在家裡用**：從家用網路裡的電腦與手機開啟。不需要網域名稱，也不需要其他
  外部帳號。請見[家用網路](#家用網路不使用-tunnel)。
- **從任何地方用**：透過 Cloudflare Tunnel 放上網際網路。路由器維持關閉，
  不需要設定連接埠轉送。請見 [Cloudflare Tunnel](#cloudflare-tunnel)。

兩種方式的開頭步驟都一樣：

1. 下載程式碼並執行設定精靈。它會問你幾個問題，然後替你寫好設定與祕密檔案。

   ```bash
   git clone https://github.com/AlexTrinityBlock/apsor-archive.git
   cd apsor-archive
   ./start.sh setup        # or: make setup
   ```

2. 建立資料資料夾，並把它交給容器使用者：

   ```bash
   mkdir -p data && sudo chown -R 10001:10001 data
   ```

3. 啟動。在家使用：

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build
   ```

   使用 Cloudflare Tunnel：

   ```bash
   docker compose up -d --build
   ```

4. 顯示第一組 root 密碼，在瀏覽器開啟網址，並以 `root` 登入。你會立刻設定
   新密碼。之後由 root 從 **帳號** 加入其他人，並從 **設定** 加入 AI 供應商。

   ```bash
   docker compose exec api apsor-archive show-initial-root-password
   ```

   詳細說明與遺失 root 密碼時的重設方式，請見 [Root 帳號](#root-帳號)。

### 設定精靈做了什麼

整個堆疊是 **Caddy → API + 資料匯入 worker**，並在私人的 Compose 網路上執行
PostgreSQL、Valkey、RabbitMQ，以及（預設）隨附的 RustFS 物件儲存。使用 Tunnel
時，`cloudflared` 位於 Caddy 前方，不發布任何主機連接埠；家用網路覆寫檔只發布
Caddy 的 8080 埠。

精靈會詢問公開主機名稱、儲存後端（預設為隨附的 **RustFS**，也可選
Cloudflare R2、任何 S3 相容端點或本機磁碟）、工作階段時效、選用的 DeepSeek
金鑰，以及 Cloudflare Tunnel 權杖。它會寫出非祕密的 `.env`，產生 RustFS 與
RabbitMQ 憑證，把貼上的金鑰存進 `.secrets/*.env` 與 `secrets/*.txt` 且不回顯，
除非你確認覆寫，否則保留任何既有檔案，並印出容器讀取祕密檔案所需的
`sudo chgrp` 指令。`./setup.sh --defaults` 以非互動方式執行同一流程（正式環境
搭配 RustFS）；加上 `--dev` 則寫出開發用的 `.env`。

使用 Tunnel 時，將 Cloudflare Tunnel 的公開主機指向 **HTTP `caddy:80`**，再開啟
`https://$APSOR_PUBLIC_HOST`。請把 `APSOR_PUBLIC_HOST` 放進 `.env`，重啟後
才能保留主機比對設定。第一次啟動時會以隨機密碼建立 `root` 帳號（見
[Root 帳號](#root-帳號)）。root 接著可以從
**帳號** 建立一般帳號；每個新帳號會收到一組一次性臨時密碼，並且必須在第一次
登入時變更。新帳號也會繼承部署的主要對話端點與模型，因此對話與背景 AI 可
立即使用；若部署沒有任何使用中的對話端點，帳號會保持未指派，root 必須先
指派。PostgreSQL 使用具名磁碟區；本機的原始位元組與產生的祕密金鑰位於主機的
`./data` 目錄下。原始檔案位元組會寫入精靈所選的後端；請見
[物件儲存](#物件儲存rustfsr2s3-或本機)。

> 注意：`./data` 會綁定掛載到容器中，且容器程序以 uid `10001` 執行。請在
> 第一次開機前建立目錄並修正其擁有者，否則上傳與原始位元組寫入都會失敗。
> 若主機使用者已經是 uid `10001`，可以略過 `sudo chown`。

`postgres-data` 磁碟區固定使用明確的實體名稱：`docker-compose.yml` 為
`apsor-archive_postgres-data`，`docker-compose.dev.yml` 為
`apsor-archive-dev_postgres-data`，因此重新命名 Compose 專案不會讓資料庫成為
孤兒。在此次更名之前建立的堆疊使用了不同的實體磁碟區名稱，所以請在啟動前
將該磁碟區的內容複製到新的磁碟區（或在本機 Compose 檔案中保留舊名稱）。
否則 PostgreSQL 會初始化一個空資料庫。

`db` 服務由 `docker/postgres/Dockerfile` 建置：使用相同的 `postgres:17-alpine`
基底，並編入 pgvector 擴充（固定版本並驗證校驗和）。嵌入以 pgvector `vector`
儲存，第一個需要它的移轉會以 `apsor` 超級使用者執行 `CREATE EXTENSION vector`。
由於基底映像與主版本不變，既有的 `postgres-data` 磁碟區會照常啟動。若要把既有
安裝換到此映像，請先備份，然後在應用程式執行移轉之前，只重新建置並重建資料庫
容器：

```bash
docker compose exec db pg_dump -U apsor -Fc apsor_archive > apsor-archive.dump
docker compose build db
docker compose up -d --no-deps db
docker compose up -d --build
```

API 會在啟動時以一個移轉轉換已儲存的嵌入，完成後才開始服務請求：每個分塊約
2.3 毫秒，40,000 個分塊約 90 秒。

Docker 建置會在前端階段從 `frontend/` 編譯前端，因此變更前端程式碼後
直接執行 `docker compose up --build` 即可，不需要手動建置。只有在想在本機
預覽時才需執行 `cd frontend && bun run build`。

若要啟用 AI 回答與 AI 摘要：

```bash
mkdir -p .secrets
printf 'APSOR_DEEPSEEK_API_KEY=sk-your-key\n' > .secrets/deepseek.env
chmod 755 .secrets
sudo chgrp 10001 .secrets/deepseek.env
chmod 640 .secrets/deepseek.env
docker compose up -d --build
```

Compose 檔案會以唯讀方式掛載 `.secrets/`。應用程式自行讀取該環境檔，因此
金鑰永遠不會成為容器環境變數，也永遠不會出現在 `docker compose config`
中。API 容器以 uid `10001` 執行，因此該檔案必須能被這個 uid 讀取：群組
`10001` 搭配權限 `640`，或在單一使用者的主機上使用 `644`。金鑰已列入
gitignore，且 API 永遠不會傳回它。
沒有金鑰時，摘要會退回確定性的抽取式形式，圖片上傳會使用檔名圖說，代理
訊息則傳回 `503 agent_not_configured`。

### 物件儲存（RustFS、R2、S3 或本機）

`APSOR_STORAGE_BACKEND` 決定新原始位元組的預設寫入位置。設定精靈會設定它；
除了 `local` 之外，所有選項都使用同一個 S3 相容轉接器。

| 值 | 位元組寫入位置 | 憑證 |
|---|---|---|
| `rustfs` | 隨附的 RustFS 服務（以 `COMPOSE_PROFILES=rustfs` 啟動）。新安裝的預設值。 | 由精靈產生到 `.secrets/s3.env` 與 `secrets/rustfs_*_key.txt` |
| `r2` | 私人的 Cloudflare R2 儲存桶 | `.secrets/r2.env` |
| `s3` | 任何 S3 相容端點（AWS S3、MinIO、另一個 RustFS） | `.secrets/s3.env` |
| `local` | `APSOR_DATA_DIR`；開發與測試的預設值 | 無 |
| `auto` | `.secrets/r2.env` 完整時用 R2，否則用 S3，再否則用本機 | — |

`rustfs` 是 `s3` 的別名。未設定 `APSOR_STORAGE_BACKEND` 時，正式環境的 Compose
檔案會使用 `auto`，因此既有的 R2 部署不必修改 `.env` 就會繼續寫入 R2。每筆
資料列會記錄保存其位元組的後端（`local`、`r2` 或 `s3`），而設定完整的每個後端
都保持可讀，因此分階段移轉期間可以服務混合的典藏。

非祕密設定放在 `.env`：

- R2：`APSOR_R2_ENDPOINT_URL`（`https://<account-id>.r2.cloudflarestorage.com`，
  沒有預設值）、`APSOR_R2_BUCKET`（`apsor-archive`）、`APSOR_R2_REGION`
  （`auto`）、`APSOR_R2_PREFIX`。
- S3／RustFS：`APSOR_S3_ENDPOINT_URL`（Compose 預設 `http://rustfs:9000`）、
  `APSOR_S3_BUCKET`（`apsor-archive`）、`APSOR_S3_REGION`（`us-east-1`）、
  `APSOR_S3_PREFIX`、`APSOR_S3_ADDRESSING_STYLE`（`path` 或 `virtual`），以及
  `APSOR_S3_CREATE_BUCKET`（第一次寫入時建立缺少的儲存桶；隨附的 RustFS 需要它）。

存取金鑰絕不放進 `.env` 或容器環境變數。Compose 會以唯讀方式掛載
`.secrets/`，由應用程式自行讀取 `r2.env`／`s3.env`；RustFS 容器則以 Docker
secrets 讀取自己的金鑰組。它們都以 uid `10001` 執行，因此這些檔案需要群組
`10001` 與權限 `640`（精靈會印出 `sudo chgrp` 指令）。儲存桶保持私人：沒有
預先簽署 URL、沒有公開存取，且 `files/` 沒有生命週期到期設定。
`data/.secret_key` 是 Fernet 主金鑰，只留在本機；請與 PostgreSQL 分開備份。
若 `APSOR_SECRET_KEY` 是通關密語，請備份通關密語與 salt 檔案
`data/.secret_key_salt`。
請把 `apsor-archive_rustfs-data` 磁碟區（或外部儲存桶）與資料庫一起備份為
同一組備份。

若要將現有典藏從本機磁碟移至 R2，請停止 API 與 worker，並從 `backend/`
執行儲存 CLI：

```bash
uv run python -m script.migrate_storage_to_r2 --dry-run
uv run python -m script.migrate_storage_to_r2 --copy
uv run python -m script.migrate_storage_to_r2 --verify
# only after a verified backup and rollback window
uv run python -m script.migrate_storage_to_r2 --delete-local
```

`--copy` 會上傳並驗證大小與 SHA-256，然後將對應的 `file` 與可重試的
`file_ingest_job` 資料列標記為 `storage_backend='r2'`。請將 PostgreSQL
傾印、資料目錄備份與 R2 儲存桶內容一起保存為同一組備份。請以版本控制或
物件同步工作來備份儲存桶；紙簍裡的檔案在被永久刪除前仍保留其物件。

### Cloudflare Tunnel

正式 Compose 堆疊已包含 `cloudflared`、Caddy 與 API。請在 Cloudflare
儀表板新增一個公開主機：

- **Service type**：`HTTP`
- **URL**：`caddy:80`

`cloudflared` 主動向外連線，因此不需要路由器連接埠轉送。Caddy 只服務
`APSOR_PUBLIC_HOST` 指定的主機，並對其他所有主機回應 `404`；請勿在 tunnel
ingress 加入第二個公開主機名。權杖權限請見 `secrets/README.md`，完整的英文
部署、備份、安全性與疑難排解指南請見
[`docs/cloudflare-tunnel.md`](../../docs/cloudflare-tunnel.md)。

### 家用網路（不使用 Tunnel）

想在自己的電腦或家用網路上試用時，可以略過 Tunnel，讓 Caddy 直接開放 8080 埠：

```bash
./start.sh setup                     # 選擇 "production"；Tunnel 權杖留空即可
# 在 .env 把 APSOR_PUBLIC_HOST 設成你在瀏覽器輸入的名稱，
# 例如：APSOR_PUBLIC_HOST=localhost
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build
```

接著打開 `http://localhost:8080`（或 `http://<那個名稱>:8080`）。覆寫檔
`docker-compose.local.yml` 會關閉 Tunnel 連接器，並讓登入 Cookie 在一般 HTTP 下也能運作。
想換埠號，在 `.env` 設定 `APSOR_LOCAL_PORT`。它也會讓 Caddy 不信任任何轉送標頭，
因此登入節流看到的是每個瀏覽器自己的位址，網路上也沒有人能冒用別人的位址。
凡是會從網際網路連進來的部署，都請改用 Cloudflare Tunnel。

### Root 帳號

第一次啟動時，若還沒有 root 帳號，API 會建立一個名為 `root` 的帳號並設定隨機
密碼，然後把這組密碼寫入 `./data/initial-root-password`（容器內為
`/data/initial-root-password`，權限 `0600`）。記錄檔只會寫出檔案位置，絕不寫出
密碼。用以下指令顯示密碼：

```bash
docker compose exec api apsor-archive show-initial-root-password
# 或在主機上：sudo cat data/initial-root-password
```

以 `root` 和這組密碼登入。系統會先要求你設定新密碼，其他畫面才會開啟；root
一變更密碼，這個檔案就會被刪除。`APSOR_ROOT_USERNAME` 可替第一個 root 改用
其他名稱；`APSOR_ROOT_AUTO_INIT=false` 會關閉自動建立，改由瀏覽器的設定表單
要求建立 root 帳號。`docker compose exec api apsor-archive init-root` 會手動
執行同樣的初始化並只印出一次密碼；若 root 已存在則會拒絕。

如果忘了 root 密碼，從主機重設：

```bash
docker compose exec api apsor-archive reset-root-password
```

這個指令會在標準輸出印出一次新的隨機密碼（狀態訊息寫到標準錯誤，且不會進入
任何記錄檔），要求下次登入時變更密碼，讓 root 在所有瀏覽器登出，結束 root
啟動的所有模擬工作階段，並在 root 被停用時重新啟用。加上 `--username <名稱>`
可同時替 root 改名。若要自行指定密碼，請使用 `--password-stdin`（在終端機上會
詢問兩次，或從管線讀取一行）；自訂密碼至少需要 10 個字元，且不會被要求變更。
執行 `apsor-archive reset-root-password --help` 可查看完整選項。登入失敗次數
會依瀏覽器位址與使用者名稱在 Valkey 中節流（見[安全性](security.md)）；鎖定會
在五分鐘的登入時間窗結束後解除。由於時間窗依位址分開計算，陌生人從其他位址
造成的失敗永遠不會把你鎖在門外。

若要在時間窗結束前解除登入鎖定，請從 Valkey 刪除節流鍵（這只會移除所有節流
時間窗，不影響其他資料）。刪除在 Valkey 內部執行，因此鍵名中的惡意使用者名稱
無法讓它失敗：

```bash
docker compose exec cache valkey-cli EVAL "for _,k in ipairs(redis.call('KEYS',ARGV[1])) do redis.call('DEL',k) end return 1" 0 'apsor:login-throttle*'
```

若嘗試發生時 Valkey 正好停擺，時間窗會改存在 API 程序中；執行
`docker compose restart api` 即可清除。

### 記憶體上限

`docker-compose.yml` 將匯入用的 `worker` 限制在 2 GB（`mem_limit: 2g`），
讓單一惡意或超大的上傳無法耗盡整台機器的記憶體；RabbitMQ 與 RustFS 也各有
較小的上限。若 worker 在讀取非常大的文件時重新啟動，請在 `docker-compose.yml`
中調高這個值，再執行一次啟動指令。

Valkey `cache` 最多使用 256 MB（`--maxmemory 256mb`），滿了就淘汰最久未使用
的鍵（`allkeys-lru`）。除了搜尋結果，它也保存館員查看 SVG 檔案時繪製的圖
（每張保留一小時，超過 1.5 MB 的不保存），因此被淘汰的項目只是需要重新繪製。
在記憶體很小的機器上可以調低這個值；快取是空的，檔案庫照樣正常運作。

### 連線池（PgBouncer，選用）

不使用時，API 與 worker 各自保有一個小的 PostgreSQL 連線池，遠低於資料庫 50 條
連線的上限。若你執行更多程序或接近這個上限，可以啟用交易模式（transaction mode）
的 PgBouncer：它讓所有用戶端共用少數幾條伺服器連線，每條只在一筆交易期間被佔用。

1. 從資料庫已儲存的密碼祕密值產生 PgBouncer 的使用者清單。這個檔案不含明文
   密碼，也不會進入 git：

   ```bash
   docker compose exec -T db psql -U apsor -d apsor_archive -Atc \
     "SELECT format('\"%s\" \"%s\"', rolname, rolpassword) FROM pg_authid WHERE rolname = 'apsor'" \
     > secrets/pgbouncer_userlist.txt
   chmod 644 secrets/pgbouncer_userlist.txt
   ```

   變更資料庫密碼後請再執行一次。
2. 在 `.env` 的 `COMPOSE_FILE` 加上這個覆寫檔，放在你已使用的 embedding 覆寫檔
   之後：

   ```bash
   COMPOSE_FILE=docker-compose.yml:docker-compose.pgbouncer.yml
   ```

3. 執行 `docker compose up -d`。`pgbouncer` 服務會啟動，API 與 worker 會以兩個
   資料庫位址重新啟動：
   - `APSOR_DATABASE_URL` 指向 `pgbouncer:6432`，用於所有一般工作。
   - `APSOR_DATABASE_DIRECT_URL` 指向 `db:5432`。啟動時的資料庫遷移與 HNSW
     搜尋索引維護使用它，因為它們持有一把跟著單一連線存活的鎖，而 PgBouncer
     在交易模式下無法保留。維運腳本與 `alembic` 也使用它。它是空的時候（預設），
     直接位址就是 `APSOR_DATABASE_URL`，所以不使用 PgBouncer 時一切不變。

設定位於 `docker/pgbouncer/pgbouncer.ini`：`pool_mode = transaction`，最多
100 個用戶端，最多 30 條伺服器連線（`default_pool_size`，以
`max_db_connections` 為上限），在 50 條的上限下為直接連線與你自己的 `psql`
留出空間。連線池必須涵蓋 API 與 worker 同時可能持有的所有連線（各 15 條：`APSOR_DATABASE_POOL_SIZE` 加上 `APSOR_DATABASE_MAX_OVERFLOW`，見[單一主機的同時使用量](#單一主機的同時使用量)）：
一次搜尋會在請求交易仍開著時再開四個工作階段，因此較小的連線池可能讓每條伺服器
連線都在等待另一條，直到 PgBouncer 兩分鐘後放棄。每多一個 API 或 worker 程序，
請把這兩個值以及 PostgreSQL 的 `max_connections` 各加 15。API 與 worker 經由 PgBouncer 連線時，會關閉 psycopg 的自動預備陳述式
（prepared statement），因為下一個陳述式可能在另一條伺服器連線上執行。要關閉
PgBouncer，請從 `COMPOSE_FILE` 移除這個覆寫檔，再執行
`docker compose up -d --remove-orphans`。

在 PgBouncer 後方執行的程式碼的規則（見 `backend/AGENTS.md`）：所有資料庫狀態
都只在交易內有效。使用 `SET LOCAL` 與 `set_config(..., true)`，絕不使用單純的
`SET` 或 `set_config(..., false)`；使用 `pg_advisory_xact_lock`，絕不使用
`pg_advisory_lock`；不使用 `LISTEN`、暫存資料表或 `WITH HOLD` 游標。PgBouncer
會把伺服器連線原樣交給下一個用戶端，因此任何工作階段層級的設定，尤其是 RLS
角色，都會洩漏到另一個帳號的交易中。真正需要單一工作階段的工作使用直接引擎
（`Database.direct_engine`）。

### 單一主機的同時使用量

一台主機執行一個 API 程序與一個 worker。能同時使用的人數由三件事決定，通常依這個順序：

1. **模型供應商。** 一輪對話大部分時間都在等模型，供應商的速率限制與速度，通常比主機更早限制同時進行的對話數。
2. **CPU。** API 是一個程序、一個事件迴圈：組出每一輪的脈絡、串流回覆、搜尋都共用它。
3. **資料庫連線。** 每個程序有自己的連線池：保持 5 條開啟，負載高時最多再多開 10 條（`APSOR_DATABASE_POOL_SIZE`、`APSOR_DATABASE_MAX_OVERFLOW`）。一個請求一次只拿一條連線，做一段短交易；對話串流在等模型時不佔用任何連線。所有連線都忙時，請求最多等 `APSOR_DATABASE_POOL_TIMEOUT_SECONDS`（30 秒）然後失敗，記錄中會出現 `QueuePool limit ... reached`。

在一台主機上實測，API 限用 2 個 CPU 核心、連線池用預設值，並以本機替代模型在 1.5 秒內串流 30 個 token、不呼叫工具：

| 負載 | 結果（中位數） |
|---|---|
| 16 人不間斷地列出對話 | 沒有失敗；每次 0.47 秒（p95 0.95 秒） |
| 64 人不間斷地列出對話 | 沒有失敗；每次 1.7 秒（p95 3.2 秒） |
| 10 個對話在同一秒送出 | 全部完成；2.7 秒出現第一個字，4.3 秒完成 |
| 30 個對話在同一秒送出 | 全部完成；4.9 秒出現第一個字，6.3 秒完成 |
| 60 個對話在同一秒送出 | 全部完成；10.7 秒出現第一個字，14.2 秒完成 |

這些尖峰遠高於一個家庭的使用量：很少有人在同一秒按下送出。超過大約 30 個同時進行的對話後，決定速度的是 CPU 而不是連線池；連線池加倍（10 與 20）時對話時間相同。實際的一輪對話還會呼叫工具，每次工具呼叫在自己的短暫工作期間佔用一條連線（搜尋執行時會再多開幾條），所以除非記錄中出現連線池逾時，否則請維持預設值。

**調整連線池大小。** API 與 worker 同時可能持有的所有連線，都必須在資料庫的上限內：

- 不使用 PgBouncer：（連線池大小 + 額外連線）× 2 個程序 = 30，低於 PostgreSQL 的 `max_connections` 50，為遷移與你自己的 `psql` 留出空間。
- 使用 PgBouncer：它的 30 條伺服器連線必須涵蓋兩個程序的連線池（見上文）。如果調大連線池設定，請把 `docker/pgbouncer/pgbouncer.ini` 的 `default_pool_size` 與 `max_db_connections`，以及 `docker-compose.yml` 中 PostgreSQL 的 `max_connections`，加上相同的數量。
- 較短的 `APSOR_DATABASE_POOL_TIMEOUT_SECONDS` 會讓超載的請求更早失敗，而不是一直等待。

### 更新

請先備份（見英文指南的 [Backups](../cloudflare-tunnel.md#7-backups)）。接著拉下新的
程式碼，並執行你安裝時用的同一個啟動指令。Compose 會重新建置映像檔，API 啟動時
會自動套用資料庫變更：

```bash
git pull
docker compose up -d --build
# 在家使用時：docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build
```

想停止所有服務並保留資料，執行 `docker compose down`（在家使用時，加上同樣的兩個
`-f` 選項）。千萬不要加 `-v`：它會刪除資料庫磁碟區。
