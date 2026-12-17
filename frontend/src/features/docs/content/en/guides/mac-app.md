[See all platforms](/download)

The Skynet Mac app runs Skynet on your own computer. In local runs, your own provider key pays for the model calls, and Skynet charges no model fee. A coding agent, such as the proposer, can run on a coding CLI that is signed in on your Mac, and your CLI plan pays for it. You can also link the app to your hosted Skynet account.

## Requirements

- A Mac with Apple silicon and macOS 26 or newer. There is no Intel build.
- No Docker. The app includes the Apple `container` runtime. It runs Postgres and each job sandbox in its own lightweight Linux VM. You do not need an admin password.
- A network connection on the first launch. The app downloads a Linux kernel and the Postgres image.
- One coding CLI, signed in:
  - Claude Code (`claude`) 2.1.226 or newer, or
  - Codex (`codex`) 0.160.0 or newer.

> [!WARNING]
> Codex must use a ChatGPT sign-in. A sign-in with an API key does not count. A login kept in the macOS Keychain does not count either.

### Set up Codex

Codex must keep its credentials in a file. Do these steps before the first launch:

1. Open `~/.codex/config.toml` and add this line:

```toml
cli_auth_credentials_store = "file"
```

2. Sign in with your ChatGPT account:

```bash
codex login
```

## Install the app

The builds are signed ad hoc and are not notarized. macOS blocks them until you remove the quarantine flag.

1. Open the `.dmg` file.
2. Drag **Skynet** to **Applications**.
3. Run this command in Terminal:

```bash
xattr -dr com.apple.quarantine /Applications/Skynet.app
```

4. Open Skynet from **Applications**.

> [!NOTE]
> The first launch takes several minutes. The app downloads the Linux kernel and the Postgres image, loads the sandbox image and installs Python packages.

## What happens at launch

The app does these steps in order:

1. It reads the `PATH` from your login shell, so it can find your CLI.
2. It checks macOS and starts the included Apple `container` runtime. Then it checks your coding CLI.
3. It starts a local Postgres database in its own Linux VM.
4. It loads the included sandbox image `skynet-local-sandbox`. Each job runs in its own Linux VM.
5. It updates the database schema.
6. It starts the local API and the web app, and shows the web app in the window.

### Onboarding checks

The app shows a list of checks: **Container runtime**, **Coding CLI**, **Signed in**, **Usage limit**, **Local services** and **Account**. If a check fails, the app shows a screen that tells you what to do:

| Screen                           | What to do                                                                 |
| -------------------------------- | -------------------------------------------------------------------------- |
| **Update macOS**                 | Update to macOS 26 or newer.                                               |
| **Start the container runtime**  | Check your network connection. The first start downloads the Linux kernel. |
| **The sandbox image is missing** | Install a complete build of the app.                                       |
| **Install a coding CLI**         | Install Claude Code or Codex.                                              |
| **Update your coding CLI**       | Update the CLI to the minimum version above.                               |
| **Sign in to your CLI**          | Sign in to the CLI in Terminal.                                            |
| **Usage limit reached**          | Wait for the reset time. New jobs can start again after the reset.         |

Click **Check again** after you fix the problem. Click **Open logs** to see the log files. On the **Usage limit reached** screen, you can click **Open Skynet anyway**.

## Move your data from Docker

Earlier builds of the app kept the database in Docker. On the first launch of a new build, the app copies that data one time. It does not change the data in Docker.

- If Docker runs and has your earlier database, the app copies the data into its new database.
- If Docker is stopped or not installed, the app shows a notice. To copy the data, start Docker Desktop, then click **Try again**. To start with an empty database, click **Try again** and leave Docker stopped.
- If the copy fails, fix the problem and click **Try again**. Or click **Start without old data**. The old data stays in Docker.

If you started with an empty database, a later launch with Docker running shows the screen **Choose your database**:

- **Keep the current database** keeps the database that you use now.
- **Replace with the earlier data** replaces it with the data from Docker.

Before a replace, the app saves a backup of the current database in the `backups/` folder in `~/Library/Application Support/Skynet`. If the replace fails, the app puts the backup back. If the app stops during a replace, the next launch puts the backup back.

> [!NOTE]
> After the copy, you can remove the old data with `docker volume rm skynet-local-pgdata`. Then you can uninstall Docker Desktop.

## Local runs

In local runs, the optimization model uses your own provider key. The model menu lists the models of the keys that you saved and verified. The budget note says: "Your provider key pays for the model calls. A coding agent on your CLI plan uses that plan. Skynet charges nothing." With no verified key, the menu is empty, and the hint says: "Add a provider key to pick a model. Your key pays; Skynet charges nothing." To add a key, select the key button next to the hint (**Manage keys**).

The CLI names in the app are **Claude Code** and **Codex**.

> [!NOTE]
> The app removes API keys from the environment of the processes it starts. So the CLI uses your subscription, not an API key.

### Run the proposer on your CLI

The setting **Run the proposer on my CLI** controls where the proposer agent runs. The choices are **Agent engine (default)** and **Off (sandboxed proposer)**.

**Proposer access** sets what the CLI can touch:

- **Workspace only** is the default. It relies on each CLI's own sandbox.
- **Full access** runs the CLI with your user privileges.

> [!WARNING]
> With **Full access**, the CLI can read, change and delete any file you can, and reach the network. Claude's acceptEdits mode does not isolate the network, even with **Workspace only**.

## Link to your Skynet account

You need a Skynet account to use the app. When you sign in, the app links this Mac to your account.

### Sign in on this Mac

1. Click **Get started**.
2. At the **Sign in to Skynet** step, click **Continue with Google** or **Continue with GitHub**. Your default browser opens. Sign in there, then click **Continue to the Mac app**. The browser returns you to the app.
3. Or type your email address and click **Continue with email**. Type the code that Skynet sends you, and click **Verify code**. If your account uses an authenticator app, type its code too.

If the sign-in fails, the app shows the error. Try again.

When linked, the Mac can:

- See your name and email.
- See your balance.
- Sync your runs with your account.
- Use hosted models, paid from your balance.
- Use your connected data sources.
- Search and browse the web through Skynet.

The link uses a secure sign-in flow (OAuth with PKCE). The app stores its tokens encrypted on your Mac. When you unlink, Skynet revokes the tokens.

### Link limits

| Limit                        | Value                             |
| ---------------------------- | --------------------------------- |
| Linked Macs for each account | 10                                |
| Access token lifetime        | 1 hour, then the app refreshes it |
| Link idle timeout            | 30 days without use               |
| Link maximum age             | 365 days                          |

After the idle timeout or the maximum age, link the Mac again.

### Link status

The app shows one of these states: **Local mode**, **Sign in to sync**, your account email when the Mac is linked, or **Signed in (offline)**.

## Local services and data

All local services listen on `127.0.0.1` only:

| Service  | Port range     |
| -------- | -------------- |
| API      | 48100 to 48119 |
| Web app  | 48120 to 48139 |

The app keeps its data in `~/Library/Application Support/Skynet`. The `logs/` folder holds `desktop.log`, `api.log`, `frontend.log`, `migrate.log` and `sandbox-build.log`.

When you quit the app, it stops the web app, the API, Postgres and all job sandbox VMs.

### Reset the app

> [!WARNING]
> These commands delete all local data, including your local runs and datasets.

Quit the app first. Then run:

```bash
/Applications/Skynet.app/Contents/Resources/container/bin/container volume delete skynet-local-pgdata
rm -rf ~/Library/Application\ Support/Skynet
find ~ -maxdepth 1 -name '.skynet-pg-*' -exec rm -rf {} +
```

## Next steps

- [Submit a run](/docs/guides/submit).
- Read about [billing](/docs/concepts/billing) for hosted models.
- Read [Security](/docs/security).
