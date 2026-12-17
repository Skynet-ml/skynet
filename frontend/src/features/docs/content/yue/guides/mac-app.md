[睇晒所有平台](/download)

Skynet Mac 應用程式喺你自己部電腦上面運行 Skynet。喺本機運行入面，模型呼叫嘅費用由你自己嘅供應商金鑰支付，Skynet 唔收模型費用。編程代理，例如提議器，可以喺你部 Mac 已登入嘅編程 CLI 上面運行，由你嘅 CLI 方案支付。你亦可以將應用程式連結到你嘅雲端 Skynet 帳戶。

## 要求

- 一部用 Apple silicon、裝咗 macOS 26 或者更新版本嘅 Mac。冇 Intel 版本。
- 唔使 Docker。App 已經包埋 Apple 嘅 `container` 執行環境。佢會將 Postgres 同每個工作嘅沙盒，各自放喺自己嘅輕量 Linux VM 入面運行。唔使管理員密碼。
- 第一次開嗰陣要有網絡連線。App 會下載一個 Linux 核心同 Postgres 映像。
- 一個已登入嘅編程 CLI：
  - Claude Code (`claude`) 2.1.226 或者更新版本，或者
  - Codex (`codex`) 0.160.0 或者更新版本。

> [!WARNING]
> Codex 一定要用 ChatGPT 登入。用 API key 登入唔計。保存喺 macOS 鑰匙圈嘅登入都唔計。

### 設定 Codex

Codex 一定要將憑證保存喺檔案入面。第一次啟動之前，做以下步驟：

1. 打開 `~/.codex/config.toml`，加入呢一行：

```toml
cli_auth_credentials_store = "file"
```

2. 用你嘅 ChatGPT 帳戶登入：

```bash
codex login
```

## 安裝應用程式

呢啲版本用 ad hoc 簽署，冇經過公證 (notarization)。喺你移除隔離標記之前，macOS 會封鎖佢哋。

1. 打開 `.dmg` 檔案。
2. 將 **Skynet** 拖去 **Applications**。
3. 喺 Terminal 運行呢個指令：

```bash
xattr -dr com.apple.quarantine /Applications/Skynet.app
```

4. 喺 **Applications** 打開 Skynet。

> [!NOTE]
> 第一次開要幾分鐘。App 會下載 Linux 核心同 Postgres 映像，載入沙盒映像，再安裝 Python 套件。

## 啟動時會發生乜事

應用程式會按次序做以下步驟：

1. 佢會由你嘅登入 shell 讀取 `PATH`，等佢搵到你嘅 CLI。
2. 佢會檢查 macOS，再啟動 App 入面嘅 Apple `container` 執行環境。之後佢會檢查你嘅編程 CLI。
3. 佢會喺自己嘅 Linux VM 入面啟動一個本地 Postgres 資料庫。
4. 佢會載入 App 入面嘅沙盒映像 `skynet-local-sandbox`。每個工作都喺自己嘅 Linux VM 入面運行。
5. 佢會更新數據庫結構 (schema)。
6. 佢會啟動本機 API 同網頁應用程式，再喺視窗入面顯示網頁應用程式。

### 初次設定檢查

應用程式會顯示一個檢查清單：**Container runtime**、**Coding CLI**、**Signed in**、**Usage limit**、**Local services** 同 **Account**。如果有一項檢查失敗，應用程式會顯示一個畫面，話你知要做乜：

| 畫面                             | 要做乜                                          |
| -------------------------------- | ----------------------------------------------- |
| **Update macOS**                 | 更新到 macOS 26 或者更新版本。                  |
| **Start the container runtime**  | 檢查你嘅網絡連線。第一次啟動會下載 Linux 核心。 |
| **The sandbox image is missing** | 安裝一個完整版本嘅 App。                        |
| **Install a coding CLI**         | 安裝 Claude Code 或者 Codex。                   |
| **Update your coding CLI**       | 將 CLI 更新到上面嘅最低版本。                   |
| **Sign in to your CLI**          | 喺 Terminal 登入 CLI。                          |
| **Usage limit reached**          | 等到重設時間。重設之後，新工作可以再開始。      |

修好問題之後，撳 **Check again**。撳 **Open logs** 睇記錄檔。喺 **Usage limit reached** 畫面，你可以撳 **Open Skynet anyway**。

## 由 Docker 搬你嘅資料

App 以前嘅版本將資料庫放喺 Docker 入面。新版本第一次開嗰陣，App 會將嗰啲資料複製一次。佢唔會改 Docker 入面嘅資料。

- 如果 Docker 運行緊，而且入面有你以前嘅資料庫，App 會將資料複製去佢新嘅資料庫。
- 如果 Docker 停咗或者冇安裝，App 會顯示一個通知。想複製資料，就啟動 Docker Desktop，然後撳 **Try again**。想用一個空資料庫開始，就保持 Docker 停咗，然後撳 **Try again**。
- 如果複製失敗，就修正問題再撳 **Try again**。或者撳 **Start without old data**。舊資料會留喺 Docker 入面。

如果你用咗一個空資料庫開始，之後喺 Docker 運行緊嘅時候再開 App，就會見到 **Choose your database** 畫面：

- **Keep the current database** 會保留你而家用緊嘅資料庫。
- **Replace with the earlier data** 會用 Docker 入面嘅資料取代佢。

取代之前，App 會將而家個資料庫嘅備份儲存喺 `~/Library/Application Support/Skynet` 入面嘅 `backups/` 資料夾。如果取代失敗，App 會將備份還原返。如果 App 喺取代途中停咗，下一次開嗰陣會將備份還原返。

> [!NOTE]
> 複製完之後，你可以用 `docker volume rm skynet-local-pgdata` 刪除舊資料。然後你可以解除安裝 Docker Desktop。

## 本機運行

喺本機運行入面，優化模型會用你自己嘅供應商金鑰。模型選單會顯示你儲存咗而且已驗證嘅金鑰嘅模型。預算說明會話：「模型呼叫嘅費用由你嘅供應商金鑰支付。CLI 方案上嘅編程代理會用嗰個方案。Skynet 唔收任何費用。」如果冇已驗證嘅金鑰，選單會係空嘅，提示會話：「加一條供應商金鑰先可以揀模型。由你嘅金鑰支付；Skynet 唔收任何費用。」要加金鑰，揀提示旁邊嘅金鑰按鈕（**管理金鑰**）。

應用程式入面嘅 CLI 名稱係 **Claude Code** 同 **Codex**。

> [!NOTE]
> 應用程式會喺佢啟動嘅程序嘅環境入面移除 API key。所以 CLI 會用你嘅訂閱，而唔係 API key。

### 喺你嘅 CLI 運行提議器

**喺我嘅 CLI 上運行提議器** 呢個設定控制提議器代理喺邊度運行。選擇有 **代理引擎（預設）** 同 **停用（沙盒提議器）**。

**提議器權限** 設定 CLI 可以接觸到乜嘢：

- **只限工作區** 係預設值。佢依賴每個 CLI 自己嘅沙盒。
- **完全存取** 會用你嘅用戶權限運行 CLI。

> [!WARNING]
> 用 **完全存取** 嘅時候，CLI 可以讀取、修改同刪除任何你可以處理嘅檔案，亦可以連上網絡。Claude 嘅 acceptEdits 模式唔會隔離網絡，就算用 **只限工作區** 都係。

## 連結到你嘅 Skynet 帳戶

你要有 Skynet 帳戶先可以用應用程式。你登入嗰陣，應用程式會將呢部 Mac 連結到你嘅帳戶。

### 喺呢部 Mac 登入

1. 撳 **Get started**。
2. 去到 **Sign in to Skynet** 呢一步，撳 **Continue with Google** 或者 **Continue with GitHub**。你嘅預設瀏覽器會打開。喺嗰度登入，再撳 **繼續去 Mac app**。瀏覽器就會帶你返去應用程式。
3. 或者輸入你嘅電郵地址，再撳 **Continue with email**。輸入 Skynet 寄俾你嘅驗證碼，再撳 **Verify code**。如果你嘅帳戶用驗證器 app，都要輸入佢嘅驗證碼。

如果登入失敗，應用程式會顯示錯誤。再試一次。

連結之後，呢部 Mac 可以：

- 睇到你嘅名同電郵。
- 睇到你嘅結餘。
- 將你嘅運行同你嘅帳戶同步。
- 用雲端模型，費用由你嘅結餘支付。
- 用你已連接嘅資料來源。
- 經 Skynet 搜尋同瀏覽網頁。

連結用一個安全嘅登入流程（OAuth 加 PKCE）。應用程式會將佢嘅 token 加密保存喺你部 Mac。當你解除連結，Skynet 會撤銷呢啲 token。

### 連結限制

| 限制                       | 數值                               |
| -------------------------- | ---------------------------------- |
| 每個帳戶可連結嘅 Mac       | 10                                 |
| 存取 token 有效期          | 1 小時，之後應用程式會更新佢       |
| 連結閒置逾時               | 30 日冇用                          |
| 連結最長期限               | 365 日                             |

閒置逾時或者到咗最長期限之後，要再連結一次部 Mac。

### 連結狀態

應用程式會顯示以下其中一個狀態：**本機模式**、**已喺呢部 Mac 登入**、**登入嚟同步** 或者 **已登入(離線)**。

## 本機服務同數據

所有本機服務都只係監聽 `127.0.0.1`：

| 服務           | 埠範圍         |
| -------------- | -------------- |
| API            | 48100 至 48119 |
| 網頁應用程式   | 48120 至 48139 |

應用程式將佢嘅數據保存喺 `~/Library/Application Support/Skynet`。`logs/` 資料夾裝住 `desktop.log`、`api.log`、`frontend.log`、`migrate.log` 同 `sandbox-build.log`。

你關閉 App 嗰陣，佢會停止網頁 App、API、Postgres 同所有工作沙盒 VM。

### 重設應用程式

> [!WARNING]
> 呢啲指令會刪除所有本機數據，包括你嘅本機運行同數據集。

先結束應用程式。然後運行：

```bash
/Applications/Skynet.app/Contents/Resources/container/bin/container volume delete skynet-local-pgdata
rm -rf ~/Library/Application\ Support/Skynet
find ~ -maxdepth 1 -name '.skynet-pg-*' -exec rm -rf {} +
```

## 下一步

- [提交運行](/docs/guides/submit)。
- 了解雲端模型嘅 [收費](/docs/concepts/billing)。
- 睇 [安全](/docs/security)。
