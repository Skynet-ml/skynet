[查看所有平台](/download)

Skynet Mac 应用在你自己的电脑上运行 Skynet。在本地运行中，模型调用的费用由你自己的提供商密钥支付，Skynet 不收取模型费用。编程代理（例如提议器）可以在你的 Mac 上已登录的编程 CLI 上运行，由你的 CLI 套餐支付。你也可以把应用关联到你的托管 Skynet 账户。

## 要求

- 搭载 Apple silicon 且运行 macOS 26 或更高版本的 Mac。没有 Intel 版本。
- 不需要 Docker。应用自带 Apple 的 `container` 运行时。它让 Postgres 和每个任务的沙盒各自运行在独立的轻量 Linux 虚拟机中。不需要管理员密码。
- 首次启动时需要网络连接。应用会下载 Linux 内核和 Postgres 镜像。
- 一个已登录的编程 CLI：
  - Claude Code（`claude`）2.1.226 或更新版本，或
  - Codex（`codex`）0.160.0 或更新版本。

> [!WARNING]
> Codex 必须使用 ChatGPT 账户登录。使用 API 密钥登录不算数。保存在 macOS 钥匙串中的登录也不算数。

### 设置 Codex

Codex 必须把凭据保存在文件中。请在首次启动前完成以下步骤：

1. 打开 `~/.codex/config.toml` 并添加这一行：

```toml
cli_auth_credentials_store = "file"
```

2. 用你的 ChatGPT 账户登录：

```bash
codex login
```

## 安装应用

这些构建使用临时（ad hoc）签名，并且没有经过公证。在你移除隔离标记之前，macOS 会阻止它们运行。

1. 打开 `.dmg` 文件。
2. 把 **Skynet** 拖到 **Applications**（应用程序）。
3. 在终端中运行以下命令：

```bash
xattr -dr com.apple.quarantine /Applications/Skynet.app
```

4. 从 **Applications**（应用程序）中打开 Skynet。

> [!NOTE]
> 首次启动需要几分钟。应用会下载 Linux 内核和 Postgres 镜像，加载沙盒镜像，并安装 Python 包。

## 启动时会发生什么

应用按顺序执行以下步骤：

1. 它从你的登录 shell 读取 `PATH`，以便找到你的 CLI。
2. 它检查 macOS，并启动自带的 Apple `container` 运行时。然后它检查你的编程 CLI。
3. 它在独立的 Linux 虚拟机中启动本地 Postgres 数据库。
4. 它加载自带的沙盒镜像 `skynet-local-sandbox`。每个任务都在独立的 Linux 虚拟机中运行。
5. 更新数据库模式（schema）。
6. 启动本地 API 和 Web 应用，并在窗口中显示 Web 应用。

### 初始检查

应用会显示一个检查列表：**Container runtime**、**Coding CLI**、**Signed in**、**Usage limit**、**Local services** 和 **Account**。如果某项检查失败，应用会显示一个页面，告诉你该怎么做：

| 页面                             | 处理方法                                  |
| -------------------------------- | ----------------------------------------- |
| **Update macOS**                 | 升级到 macOS 26 或更高版本。              |
| **Start the container runtime**  | 检查网络连接。首次启动会下载 Linux 内核。 |
| **The sandbox image is missing** | 安装完整版本的应用。                      |
| **Install a coding CLI**         | 安装 Claude Code 或 Codex。               |
| **Update your coding CLI**       | 把 CLI 更新到上面列出的最低版本。         |
| **Sign in to your CLI**          | 在终端中登录 CLI。                        |
| **Usage limit reached**          | 等到重置时间。重置后可以再次启动新作业。  |

修复问题后，点击 **Check again**。点击 **Open logs** 查看日志文件。在 **Usage limit reached** 页面上，你可以点击 **Open Skynet anyway**。

## 从 Docker 迁移数据

应用的早期版本把数据库保存在 Docker 中。新版本首次启动时，应用会把这些数据复制一次。它不会改动 Docker 中的数据。

- 如果 Docker 正在运行，并且存有你之前的数据库，应用会把数据复制到它的新数据库。
- 如果 Docker 已停止或未安装，应用会显示一条通知。要复制数据，请启动 Docker Desktop，然后点击 **Try again**。要从空数据库开始，请保持 Docker 停止，然后点击 **Try again**。
- 如果复制失败，请修复问题后点击 **Try again**。也可以点击 **Start without old data**。旧数据会保留在 Docker 中。

如果你从空数据库开始，之后在 Docker 运行时再次启动应用，会显示 **Choose your database** 页面：

- **Keep the current database** 保留你现在使用的数据库。
- **Replace with the earlier data** 用 Docker 中的数据替换它。

替换之前，应用会把当前数据库的备份保存到 `~/Library/Application Support/Skynet` 中的 `backups/` 文件夹。如果替换失败，应用会恢复备份。如果应用在替换过程中停止，下次启动时会恢复备份。

> [!NOTE]
> 复制完成后，你可以用 `docker volume rm skynet-local-pgdata` 删除旧数据。然后你可以卸载 Docker Desktop。

## 本地运行

在本地运行中，优化模型使用你自己的提供商密钥。模型菜单显示你已保存并已验证的密钥对应的模型。预算说明为：“模型调用的费用由你的提供商密钥支付。CLI 套餐上的编程代理使用该套餐。Skynet 不收取任何费用。”如果没有已验证的密钥，菜单为空，提示文字为：“添加提供商密钥即可选择模型。由你的密钥支付；Skynet 不收取任何费用。”要添加密钥，请选择提示旁边的密钥按钮（**管理密钥**）。

应用中的 CLI 名称是 **Claude Code** 和 **Codex**。

> [!NOTE]
> 应用会从它启动的进程的环境中移除 API 密钥。因此 CLI 使用的是你的订阅，而不是 API 密钥。

### 在你的 CLI 上运行提议器

**在我的 CLI 上运行提议器** 设置控制提议器（proposer）智能体在哪里运行。选项为 **代理引擎（默认）** 和 **关闭（沙盒提议器）**。

**提议器权限** 设置 CLI 可以访问的范围：

- **仅限工作区** 是默认值。它依赖每个 CLI 自己的沙箱。
- **完全访问** 以你的用户权限运行 CLI。

> [!WARNING]
> 使用 **完全访问** 时，CLI 可以读取、更改和删除你有权访问的任何文件，并且可以访问网络。即使使用 **仅限工作区**，Claude 的 acceptEdits 模式也不会隔离网络。

## 关联到你的 Skynet 账户

你需要 Skynet 账户才能使用应用。登录后，应用会将此 Mac 关联到你的账户。

### 在此 Mac 上登录

1. 点击 **Get started**。
2. 在 **Sign in to Skynet** 步骤，点击 **Continue with Google** 或 **Continue with GitHub**。你的默认浏览器会打开。在浏览器中登录，然后点击 **继续前往 Mac 应用**。浏览器会让你返回应用。
3. 或者输入你的电子邮件地址，然后点击 **Continue with email**。输入 Skynet 发给你的验证码，然后点击 **Verify code**。如果你的账户使用身份验证器应用，也请输入它的验证码。

如果登录失败，应用会显示错误。请重试。

关联后，这台 Mac 可以：

- 查看你的姓名和电子邮件。
- 查看你的余额。
- 将你的运行与账户同步。
- 使用托管模型，费用从你的余额中支付。
- 使用你已连接的数据源。
- 通过 Skynet 搜索和浏览网页。

关联使用安全的登录流程（带 PKCE 的 OAuth）。应用把令牌加密保存在你的 Mac 上。当你取消关联时，Skynet 会吊销这些令牌。

### 关联限制

| 限制                     | 值                                 |
| ------------------------ | ---------------------------------- |
| 每个账户可关联的 Mac 数  | 10                                 |
| 访问令牌有效期           | 1 小时，之后应用会刷新它           |
| 关联空闲超时             | 30 天未使用                        |
| 关联最长有效期           | 365 天                             |

达到空闲超时或最长有效期后，请重新关联这台 Mac。

### 关联状态

应用会显示以下状态之一：**本地模式**、**已在此 Mac 登录**、**登录以同步** 或 **已登录(离线)**。

## 本地服务与数据

所有本地服务只监听 `127.0.0.1`：

| 服务     | 端口范围       |
| -------- | -------------- |
| API      | 48100 到 48119 |
| Web 应用 | 48120 到 48139 |

应用把数据保存在 `~/Library/Application Support/Skynet` 中。`logs/` 文件夹包含 `desktop.log`、`api.log`、`frontend.log`、`migrate.log` 和 `sandbox-build.log`。

退出应用时，它会停止网页应用、API、Postgres 和所有任务沙盒虚拟机。

### 重置应用

> [!WARNING]
> 这些命令会删除所有本地数据，包括你的本地运行和数据集。

先退出应用，然后运行：

```bash
/Applications/Skynet.app/Contents/Resources/container/bin/container volume delete skynet-local-pgdata
rm -rf ~/Library/Application\ Support/Skynet
find ~ -maxdepth 1 -name '.skynet-pg-*' -exec rm -rf {} +
```

## 后续步骤

- [提交运行](/docs/guides/submit)。
- 关于托管模型，请阅读[计费](/docs/concepts/billing)。
- 阅读[安全](/docs/security)。
