# FPG 標售案件 / 政府財物變賣歸檔

以 **HTTP** 擷取資料並寫入 **Notion**（兩套獨立 database）；GitHub Actions 平日 08:00／16:00 執行。

## 功能

### 台塑 e-fpg

- HTTP 登入（本機 ddddocr 驗證碼）；網域只來自 `.env` 的 `LOGIN_URL`
- 依**公告日**搜尋標售公報 → 台灣案篩選
- 對「尚未選取」台灣案自動**轉報價**（`goSave`）→ 標案／競標才有報價單與附件
- 報價明細／ZIP 附件 → Notion upsert（SHA-256 去重）

### 政府電子採購網・財物變賣

- 免登入 HTTP（[web.pcc.gov.tw](https://web.pcc.gov.tw)）
- **日常節奏與台塑相同**：依**公告日**搜尋（預設今天）→ 詳情頁 → Notion
- 寫入獨立 database（`PCC_NOTION_DATABASE_ID`），以系統 `pk` 去重 upsert
- 排程用 `--catch-up`：每次回看近 14 天，只補尚未歸檔或公告日已更新的案件
- **備援**：PCC 連不上或封鎖時，改用 [openfun 標案 API](https://pcc-api.openfun.app/)（非官方，實測約涵蓋三分之二）。只新增、不覆蓋；Telegram 會標明「可能有缺案」並列出需自行查看的案件。PCC 恢復後自動補齊近 14 天
- 頁面 body 寫入**案情摘要**（來源短連結置頂、機關／財物／日期／底價／聯絡／資格等），side peek 不必點 View details
- 桌面表格依**公告日**排序；本月／下月 view 依**截止投標**（作業篩選用）
- 可選：`--deadline-from` 依截止投標做歷史回填（一次性）

## 環境需求

- Python 3.10+（GitHub Actions 用 3.12）
- 建議虛擬環境：`fpg_venv`

```bash
python3 -m venv fpg_venv
source fpg_venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # 再填入實際值
```

**不需要** Chrome／ChromeDriver。

## 環境變數（`.env`）

| 變數                                      | 用途                                                            |
| ----------------------------------------- | --------------------------------------------------------------- |
| `FPG_USERNAME` / `FPG_PASSWORD`           | e-fpg 帳密                                                      |
| `LOGIN_URL`                               | 完整登入頁 URL（網域只放這裡；其他 FPG 路徑由 `fpg_urls` 推導） |
| `NOTION_TOKEN`                            | Notion integration token（兩庫共用）                            |
| `NOTION_DATABASE_ID`                      | 台塑「FPG 標售案件」                                            |
| `PCC_NOTION_DATABASE_ID`                  | 政府「財物變賣」（獨立庫）                                      |
| `NOTION_VERSION`                          | 預設 `2022-06-28`                                               |
| `NOTION_FILE_UPLOAD_VERSION`              | 預設 `2026-03-11`                                               |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | 可選通知                                                        |
| `ENABLE_TELEGRAM_NOTIFY`                  | 是否啟用（本機腳本可關）                                        |

寄信用（只放 `.env` 或 GitHub Secrets）：`GMAIL_ADDRESS`、`GMAIL_APP_PASSWORD`（Gmail 應用程式密碼）、`MAIL_TO`；`MAIL_START_DATE`（台塑）與 `PCC_MAIL_START_DATE`（PCC）是啟用日（GitHub 上設為 repository **variable**，沒設定就不寄該來源）。

GitHub Actions Secrets 需含：帳密、Notion（含 `PCC_NOTION_DATABASE_ID`）、Telegram。`LOGIN_URL` 必填；不再需要 `BASE_URL`。

## 日常執行

```bash
# 台塑：今天公告 → 轉報價（尚未選取）→ 僅台灣案 → Notion
python -m app.scripts.run_archive
python -m app.scripts.run_archive --date 2026/07/22
python -m app.scripts.run_archive --limit 3
python -m app.scripts.run_archive --skip-claim   # 略過轉報價（除錯用）

# 台塑投標紀錄：歷史資料已報價案件 → 報價單截圖 + 報價時間存進 Notion 案件頁
# （需 pip install -r requirements-bid.txt；Actions 用內建 Chrome，本機無 Chrome 請先 playwright install chromium）
python -m app.scripts.run_bid_history --dry-run                       # 只列出會處理的案件
python -m app.scripts.run_bid_history --from 2026-11-23 --to 2026-11-25
python -m app.scripts.run_bid_history --force                        # 報價時間相同也重做

# 台塑買賣合約書存檔：合約／匯款通知單／提運安全告知單 PDF → Notion 案件頁
# （只讀台塑網，不執行簽章；沒有對應案件頁的舊合約會建「合約存檔」頁，沒有公告日所以網站與寄信不會撈到）
python -m app.scripts.run_contract_archive --dry-run                  # 只列出會處理的合約
python -m app.scripts.run_contract_archive --since 2026-11-30 --limit 1
python -m app.scripts.run_contract_archive                           # 全部（已存且台塑已簽章的略過）

# 歷史報價累積：台塑網歷史資料只留六個月，每天早班把報價資料存回 Notion（網站建置時併回去）；
# 報過價、Notion 卻沒有案件頁的案子會一併補建（案件類型標「歷史補建」，之後可跑 run_bid_history 存報價單截圖）
python -m app.scripts.run_history_ledger --dry-run

# 投標截止日曆：已投標未截止的案件 → Google 日曆（含投標金額）；截止時間被改或案件消失時發 Telegram
# Actions 的 bid-calendar.yml 平日每小時跑（cron-job.org 觸發）；需 GOOGLE_SA_KEY、GOOGLE_CALENDAR_ID 兩個 secret
python -m app.scripts.run_bid_calendar --dry-run
# 待投提醒：secret GOOGLE_PENDING_CALENDAR_ID（「台塑待投」日曆）、variable BID_CATEGORIES（類別代號）；
# Notion 案件頁勾「想投」加入、「不投」排除
# 政府財物變賣勾「想投」：截止投標排進投標日曆（含開標時間、地點）；需要 secret PCC_NOTION_DATABASE_ID
python -m app.scripts.demo_bid_calendar                              # 假資料示範，不連網

# 台塑公告信：寄出 Notion 裡還沒寄過的案件（附件解壓後夾帶）
python -m app.scripts.run_mail_digest --dry-run --out /tmp/mail   # 只組信，不寄、不改 Notion
python -m app.scripts.run_mail_digest
python -m app.scripts.run_mail_digest --date 2026/11/27           # 指定公告日重寄（含已寄過）
python -m app.scripts.run_mail_digest --source pcc                # PCC 財物變賣公告信

# 政府財物變賣：今天公告（對齊台塑節奏）
python -m app.scripts.run_pcc_archive
python -m app.scripts.run_pcc_archive --date 2026/07/22
python -m app.scripts.run_pcc_archive --start 2026/07/22 --end 2026/07/29
python -m app.scripts.run_pcc_archive --days 3 --limit 5

# 歷史回填：截止投標 ≥ 某日（迄日預設 2027/12/31；與公告日參數互斥）
python -m app.scripts.run_pcc_archive --deadline-from 2026/07/29
python -m app.scripts.run_pcc_archive --deadline-from 2026/07/29 --deadline-to 2026/12/31
```

### Notion 第一眼

- **台塑**：標售案號、案件類型、廠區聯絡人、品名規格／標售數量、提貨地點、公告日、報價截止日、有附件；詳情頁可展開 ZIP 附件內容。
- **政府財物變賣（表格）**：標案案號、機關名稱、財物名稱、公告日期、截止投標、開標時間、底價金額、變賣標的所在地、聯絡人。
- **政府財物變賣（side peek）**：案情摘要正文（來源連結 → 機關／財物／日期／底價／所在地／聯絡 → 資格／文件領取／附加說明）。

### 台塑公告信

- FPG 歸檔成功後寄出，只挑公告日不早於啟用日、`寄信時間` 為空的案件；每封寄出後才標記。沒有新案不寄。
- 附件取自 Notion「附件」欄的原 ZIP，解壓夾帶（TIF 轉 PNG）。任一附件取得失敗，該案本次不寄、不標記，並推 Telegram。
- 每封原始附件上限 17MB，超過就分信；單一案件超過則不夾帶，改附 Notion 連結。
- 已寄過的案件之後有更新不會重寄；需要時用 `--date`。

### PCC 公告信

- PCC 歸檔成功後寄出，與台塑分開寄、分開開關；挑件與標記規則相同。
- 版面：短總覽（截止日＋財物名稱，超過 30 字截短）＋一案一卡。不夾附件，附政府採購網與 Notion 連結；資格與附加說明不放信裡。
- 底價照欄位原文顯示，可能是單價。

### 每日標售網頁

把最近 14 天的台塑與政府變賣案件，整理成手機與筆電都能看的單一網頁，**用密碼加密後**發布到 Cloudflare（Workers 靜態資產，由 Cloudflare Access 保護）。

```bash
python -m app.scripts.build_site          # 需要 SITE_PASSWORD，輸出加密檔到 site/
python -m app.scripts.build_site --plain  # 不加密，只供本機預覽
```

- 版面範本 `app/site/index.template.html`、解鎖頁 `app/site/gate.template.html`；資料整理 `app/services/site_data.py`，加密 `app/services/site_crypto.py`
- 加密：PBKDF2-HMAC-SHA256（600,000 次）＋ AES-256-GCM，瀏覽器用內建 WebCrypto 解密，沒有外部程式庫
- 安全標頭（`app/site/_headers`）只允許網站自己的兩段 script，雜湊在每次建置時自動計算；範本每頁只能有一段 `<script>`，不可用 `onclick="…"` 這類 HTML 內嵌事件（會被瀏覽器擋下）
- 網頁本身先擋在 Cloudflare Access 後面，但萬一外流，**拿到密文的人能離線猜密碼**：密碼請用 4 個以上隨機詞或 20 字以上，最短強制 12 字元；不要重複使用其他地方的密碼，也不要放進對話或 commit
- 沒有加密的輸出（`--plain`）含聯絡人：`site/` 已加入 `.gitignore`，不可 commit、不可上傳
- 每日更新由 `.github/workflows/site.yml` 負責：歸檔 workflow 結束後自動重建並發布。**預設關閉**，要設定：
  - Secret：`SITE_PASSWORD`、`CLOUDFLARE_API_TOKEN`、`CLOUDFLARE_ACCOUNT_ID`；Repository variable：`SITE_ENABLED` = `true`
  - 部署設定在 `wrangler.jsonc`，網址是 `<name>.<帳號子網域>.workers.dev`
- 解鎖頁的「在這台裝置記住」會把由密碼算出的金鑰存在該瀏覽器；共用電腦請不要勾。改密碼後各裝置要重新輸入
- **附件**：建置時把最近 7 天台塑案件的附件下載、解壓，**逐檔用同一把金鑰加密**放在 `f/` 底下；網頁在你按下檔名時才於瀏覽器解密並開啟（PDF／圖片開新分頁，其他格式下載）。單檔上限 24 MB（Cloudflare 靜態資產單檔 25 MiB，超過會讓整個部署失敗）、全部 600 MB，超過的只列檔名並請到 Notion 看；更早的案件仍用「到 Notion 看附件」
- 收藏與已讀只存在各裝置的瀏覽器，不會同步
- **加到手機主畫面**：iPhone 用 Safari「分享 → 加入主畫面」，Android 用 Chrome「⋮ → 加到主畫面」。標籤在 `app/site/app_head.html`（解鎖頁與內層頁共用），設定檔 `app/site/manifest.webmanifest`，圖示原稿 `app/site/icons/icon.svg`（改圖後要重新輸出三個 PNG）
  - iPhone 抓主畫面圖示不帶 Cloudflare Access 的登入 cookie，所以圖示直接內嵌在網頁裡（iOS 26 起支援）；manifest 則靠 `crossorigin="use-credentials"` 帶 cookie，兩者都不需要在 Access 開例外
  - iPhone 主畫面版的儲存空間和 Safari 分開：第一次開要重新登入並輸入密碼，收藏與已讀也從頭開始
- **合約與匯款管理**（`#/contracts`，首頁右上「合約管理」）：每份合約一張卡片，依**履約期限**由近到遠排序，顯示剩餘天數／已逾期、履約期間、合約金額（含稅）、匯款銀行與帳號（可一鍵複製），並連到 Notion 案件頁看 PDF 原檔
  - 資料來源：`run_contract_archive` 存檔時用 `pdftotext` 讀合約書的「合約期限」迄日與匯款單的帳號／金額，記在 Notion 案件頁的「合約摘要」欄（`批號=起|迄|銀行|帳號|未稅|含稅|幣別`，讀不到記 `-` 不重抓）；既有合約下次執行時只補這個欄位，不重傳 PDF。一年前的舊合約要加 `--deep` 才撈得到
  - 「已匯款」「已結案」只記在各裝置的瀏覽器，不會同步；已結案的合約移到「已結案」分頁

## 專案結構（重點）

```
app/
  scripts/
    run_archive.py                 # 台塑歸檔
    run_pcc_archive.py             # 政府財物變賣歸檔
    run_mail_digest.py             # 台塑公告信
  services/
    fpg_urls.py                    # FPG 路徑／網域（來自 LOGIN_URL）
    fpg_http_client.py
    fpg_parser.py
    notion_archive_service.py      # 台塑 Notion
    pcc_http_client.py             # 採購網 HTTP（公告日／截止投標搜尋）
    pcc_openfun_client.py         # PCC 連不上時的備援（openfun API）
    pcc_parser.py
    pcc_notion_archive_service.py  # 財物變賣 Notion（含案情摘要 body）
    taiwan_case_filter.py
  utils/
    telegram_digest.py             # Telegram 當日速覽（短訊息）
  models/
    case_record.py
    pcc_asset_record.py
tests/
  test_*.py                        # 單元測試（不需網路）
```

## GitHub Actions

- Workflow：`.github/workflows/automation.yml`
- 排程：週一–五 台北 **08:00**（台塑＋PCC）、**09–12 整點**（僅台塑再跑）、**16:00**（僅 PCC）
- 08 點失敗就等下一整點再跑；不另外查 Actions API。Notion upsert 可重入
- Job 內台塑失敗仍會冷卻再試最多 3 輪
- 各 job 歸檔後發 **Telegram 當日速覽**（純文字短清單；repo 公開，Actions log 會遮蔽案號等案件資料，也不上傳 log 檔；要看完整 log 請在本機執行；通知失敗不影響歸檔成敗）
- PCC 速覽把追蹤品項（variable `BID_CATEGORIES` 的關鍵字，加上 `PCC_KEYWORDS` 裡以逗號或頓號分隔的詞）排最前面並標 ⭐；筆數以訊息字數上限為準
- Telegram action 鎖 **v1.1.1**（commit sha），以 `message_file` 發送
- PCC job 使用 `--skip-notion-view`（避免每次改 view）；本機完整跑可省略該旗標以調整桌面／月 view
- Secrets 需含 `PCC_NOTION_DATABASE_ID`、`LOGIN_URL`、`FPG_USERNAME`、`FPG_PASSWORD`（勿再依賴 `BASE_URL`／系統 `USERNAME`）

## 寄件備份清理

每封公告信都留在 Gmail 寄件備份（FPG 含附件，一年約 4–5 GB）。`mail-cleanup.yml` 每週一把超過天數、主旨以【FPG／【PCC 開頭、寄給 `MAIL_TO` 的信移到垃圾桶（30 天內可救回）。

- 預設關閉：設定 repository variable `MAIL_CLEANUP_DAYS`（例如 `90`）才會排程執行。
- 手動執行（Actions → 清理寄件備份舊公告信）預設只預覽，勾選 delete 才會動手。
- 本機：`python -m app.scripts.clean_sent_mail [--days 90] [--delete]`；不加 `--delete` 只印封數。

## 今日截止（台塑公報）

網頁的「今日截止」不使用歸檔時記下的截止日，而是每次建置時讀台塑公開的「公報查詢」頁，以公報上的報價截止日為準（避免截止日被提早或延後而漏看），並補上 Notion 視窗外的長期案件。只保留台灣案（沿用 `taiwan_case_filter` 的案號／電話判斷）。cron-job.org 週一到週五 08:30 與 14:30（台北）呼叫 `site.yml` 重建（不用 GitHub 排程，它常延後數小時）；公報頁抓不到時退回歸檔資料，不會讓部署失敗。
