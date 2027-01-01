# Skynet for Mac

An Electron shell that runs the whole Skynet stack on your Mac. Jobs use the
coding CLIs you already sign in to (Claude Code, Codex CLI), not
API keys.

On launch the app:

1. Reads your login shell `PATH` so it finds Homebrew, nvm and `~/.local/bin` tools.
2. Checks macOS 26 or newer, starts the bundled Apple [`container`](https://github.com/apple/container) runtime, then looks for the coding CLIs. Startup needs no CLI.
   Each failed check shows an onboarding screen that says what failed, with a Check again icon button.
3. Stops any API or web server that a crashed earlier session left running (recorded in `stack.pids` by process group and start time),
   removes leftover `skynet.job` VMs, then starts Postgres (`pgvector/pgvector:pg16`, VM `skynet-local-postgres`, volume `skynet-local-pgdata`).
   Postgres and every job sandbox run in their own lightweight Linux VM. Docker is not used.
4. Loads the bundled job sandbox image `skynet-local-sandbox:<tag>` when its digest is not loaded yet, and removes the tags of older builds.
   CI builds this image from `backend/Dockerfile` for `linux/arm64`; the app never builds it.
5. Installs Python packages with the bundled `uv`, runs `alembic upgrade head`, and starts the API.
6. Starts the bundled Next.js server and opens it in the window.

All services listen on `127.0.0.1` only (API 48100-48119, web 48120-48139). Postgres publishes no TCP port on the Mac: the app publishes its Unix socket into the private folder `pg` in the app data folder (SKY-1135). If that path reaches the 104-byte Unix socket limit or contains `%`, `+`, `&`, `#` or `:`, the socket goes into the private folder `~/.skynet-pg-<hash>`.
Children inherit only an allow-list from the app's environment, so the CLIs run on your subscription and no child can bill a provider:
`PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `TMPDIR`, `LANG`, `TERM`, `TZ`,
`CLAUDE_CONFIG_DIR`, `CODEX_HOME`, the proxy variables (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY`, upper and lower case),
`SSL_CERT_FILE`, `SSL_CERT_DIR`, `NODE_EXTRA_CA_CERTS`, `CODEX_CA_CERTIFICATE`, the Docker daemon selectors
(`DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_CONFIG`, `DOCKER_CERT_PATH`, `DOCKER_TLS_VERIFY`, used only for the one-time database copy) and every `LC_*` and `XDG_*` variable.
All other variables (API keys, base URLs, profiles, `CLAUDE_CODE_USE_*`, `NODE_OPTIONS`, ...) are dropped.
The CLI checks add only `PATH`. The API, worker and web server get their settings (`APP_*`, the database URL, ports, secrets) as explicit values from the app, never from your shell.
The API gets `APP_LOCAL_SANDBOX_PROVIDER=apple_container`, `APP_CONTAINER_BIN` (the bundled CLI) and `APP_LOCAL_SANDBOX_IMAGE`.
The app bundles the Pi agent harness. It writes the launcher `bin/pi` in the app data folder, which runs Pi with the app's own Node.
The API gets `PI_BINARY` (that launcher) and finds the same `pi` first on its `PATH`, so chats need no `pi` of your own. Pi keeps its sign-in in `~/.pi`.
Without a bundled Pi (a dev run before `npm run bundle:pi`), the API looks up `pi` on `PATH`.
Quitting stops the web server, the API, Postgres and every `skynet.job` sandbox VM. The `container` system service keeps running, so the next launch is fast.

## Requirements

- macOS 26 or newer on Apple silicon. There is no Intel build.
- No Docker, and no admin password: the app bundles the `container` CLI and its plugins and registers its service as a user launch agent.
- A network connection on the first launch: `container system start` downloads its Linux kernel, and Postgres pulls its image.
- Optional: one or more coding CLIs (`claude` 2.1.226 or newer, `codex` 0.160.0 or newer). Startup does not need them. Install and sign in to them in the app's setup tour or in Settings → Usage.
- For `codex` runs: a ChatGPT sign-in that `codex login status` reports, kept in `~/.codex/auth.json` (or `$CODEX_HOME/auth.json`). Codex runs copy only that file, so a login kept only in the macOS Keychain does not count. Set `cli_auth_credentials_store = "file"` in `~/.codex/config.toml`, then run `codex login`. An API-key login does not count.

## Install a downloaded build

The builds are ad-hoc signed and not notarized, so macOS quarantines a downloaded copy.
Open the `.dmg`, drag Skynet to Applications, then run:

```sh
xattr -dr com.apple.quarantine /Applications/Skynet.app
```

The first launch takes several minutes: it downloads the VM kernel, pulls Postgres, loads the sandbox image and installs Python packages.

### Moving from a Docker build

Earlier builds kept Postgres in the Docker volume `skynet-local-pgdata`. On the first launch of a `container` build:

- When Docker runs and has that volume, Skynet copies the database (`pg_dump`, then `pg_restore`) into the new volume. The Docker volume stays as it is.
- When Docker is stopped or not installed, Skynet shows a notice once. Click Try again without Docker to start with an empty database. After that empty start, a launch without Docker starts that database with no notice.
- After such an empty start, a later launch with Docker running asks before any copy. Keep the current database, or replace it with the earlier data. The answer counts for one try only. A replace first saves the current database to `backups/` in the data folder and flushes it to disk. When the restore fails, Skynet puts that backup back.
- While a replace runs, the file `docker-migrate-replace-pending` holds the backup path. When Skynet quits or the Mac loses power half way, the next launch puts that backup back and names it, before it asks again. When that backup is missing or empty, the launch keeps the current database and deletes nothing.
- When `container volume inspect` fails with any answer other than "volume not found", Skynet starts nothing and deletes nothing. Click Try again.
- When a first copy fails, Skynet deletes the half-filled new volume, so the next try copies again.
- When Skynet cannot get an answer from Docker, it starts nothing and the copy stays open. Click Try again when Docker is ready.
- The file `docker-migrate-done` in the data folder closes the copy. A first install writes it at once, because it has no earlier data.

After the copy you can remove the old data with `docker volume rm skynet-local-pgdata` and uninstall Docker Desktop.

## Build from source

You need Node 22, git and Xcode 26 or later, which compiles the app icon. From the repository root:

```sh
cd desktop
npm ci
npm test
npm run build:mac
```

`build:mac` compiles the shell, builds the frontend (`next build`, standalone output) when
`frontend/.next/standalone` is missing, stages the tracked backend files, downloads the pinned
`uv` and `container` releases and checks their SHA-256, then writes
`dist/Skynet-<version>-mac-arm64.dmg` and `dist/mac-arm64/Skynet.app`. Set `SKYNET_DESKTOP_REBUILD_FRONTEND=1` to force a fresh frontend build.

The pinned Pi version is in `pi/package.json`. `npm ci` installs it into `Contents/Resources/pi/` from
`pi/package-lock.json`, which pins every package and its integrity hash. Install scripts do not run.
To move to a new Pi, change the version and run `npm install --package-lock-only --ignore-scripts` in `pi/`.
Move `backend/sandbox-runtime/package.json` to the same version.

The `container` installer package installs as root, so the build does not run it. It expands the
package with `pkgutil --expand-full` and bundles `container`, `container-apiserver` and the plugins
the app needs in `Contents/Resources/container/`. These binaries keep Apple's signature
(`mac.signIgnore` in `electron-builder.yml`), because the runtime needs Apple's virtualization entitlement.

The job sandbox image is a separate input. Build it on an arm64 host with Docker buildx (the
`docker-container` driver), then point the bundle step at it:

```sh
node scripts/build-sandbox-image.mjs /tmp/skynet-sandbox-image
SKYNET_SANDBOX_IMAGE_DIR=/tmp/skynet-sandbox-image npm run build:mac
```

The script writes `image.tar` (an OCI archive) and `image.json` (reference, digest and tar SHA-256).
Without `SKYNET_SANDBOX_IMAGE_DIR` the build has no sandbox image, and the app shows the
"image not loaded" screen. In CI, an `ubuntu-24.04-arm` job builds the image and passes it to the Mac build.

Check the signature:

```sh
codesign -dv dist/mac-arm64/Skynet.app
```

A locally built app is not quarantined, so it opens without the `xattr` step.

To run without packaging:

```sh
npm run bundle:stack   # once, or after backend/frontend changes
npm start
```

For desktop work, `npm run dev` rebuilds on every save. The setup screen
reloads at once; a change in `src/main` or `src/preload` relaunches the app,
which stops and restarts the local stack. Quit an installed Skynet.app first:
both use the same data folder and ports.

`npm run dev` runs the checkout's `backend/` and `frontend/`, not the bundled
copy: the API with `uvicorn --reload` and the web app with `next dev`. A saved
backend or frontend change shows in the app window at once. Run `npm ci` in
`frontend/` first; `npm run bundle:stack` is still needed once for `uv`.
Dev mode stops when `backend/` or `frontend/` has a `.env` or `.env.*` file
other than `.env.example`, because such a file can load into the local stack.
Some limits:

- The sandbox image comes from the bundled copy. A change in
  `backend/Dockerfile` or `sandbox-runtime/` needs a new image build and `npm run bundle:stack`.
- A saved backend file restarts the API and its job worker, which stops the
  work of a running optimization. Its sandbox containers stop when their
  `sleep` lifetime ends, or when you quit the app.
- Do not run another `next dev` in the same `frontend/` at the same time.
- `alembic upgrade head` runs the checkout's migrations on the shared data
  folder. A branch migration can leave a database that the installed app does
  not know. Reset the local data in that case (see below).

## Windows

The Windows app is for x64 Windows 11. The installer is not signed, so Windows
SmartScreen shows a warning. The app updates itself (see Shipping an update).

- The installer `Skynet-<version>-win-x64.exe` installs for the current user, in
  `%LOCALAPPDATA%\Programs`. It does not ask for an admin.
- The app has its own Postgres 16, Git and `uv`. It opens without Docker. Only
  optimization runs need Docker.
- The first start needs a network connection to download Python and the packages.
- The database (`postgres`), the Python environment and the unpacked runtime are in
  `%LOCALAPPDATA%\Skynet`. The other user data is in `%APPDATA%\Skynet`. The uninstaller keeps both folders and
  shows where they are. With `/S` it shows no message. To delete the data too, delete them after the uninstall.
- The uninstaller removes the Task Scheduler task that starts the app at sign-in, when the task starts this copy of the app.
- The app uses the Git of the computer. When there is none, it uses the included Git.

Build the installer on an x64 Windows computer with Node 22 and git. The chat engine also needs Rust
(`docs/local-engine.md`, Build). Turn on
Developer Mode in the Windows settings first, because the build makes symbolic links:

```sh
cd desktop
npm ci
npm run build:win
```

The result is `dist/Skynet-<version>-win-x64.exe`. `build:win` downloads each Windows program at
a fixed version and checks its SHA-256 (`scripts/bundle-resources.mjs`). Without a sandbox
image, the app opens but cannot run optimizations. To include the image, build it on an
x64 Linux computer with `node scripts/build-sandbox-image.mjs <dir> --arch amd64`. This
writes `<dir>/amd64/image.tar` and `<dir>/amd64/image.json`. Set `SKYNET_SANDBOX_IMAGE_DIR`
to `<dir>` before `build:win`. `--arch arm64` writes `<dir>/arm64`, and `build:win` also
includes that folder when it exists. CI builds only amd64: the app is for x64
computers, and an NSIS installer has a limit of about 2 GB. One image is about 1.2 GB (an
estimate), so two images do not fit.

To let a user run the chat engine only in WSL, the app needs the Linux engine. On an x64 Linux computer, run
`npm run bundle:engine` and pack `stage/engine` as the `wsl-engine` job of `desktop.yml` does. Set `SKYNET_WSL_ENGINE_DIR`
to that folder before `build:win`. Without it the app builds, and the setting does not show.

`SKYNET_POSTGRES_BIN_DIR` names the folder of `initdb.exe`, `pg_ctl.exe` and `postgres.exe`.
The test with a real Postgres runs only when it is set. A development app uses it in place
of `stage\postgres\bin`, and the installed app ignores it.

## Linux

The Linux app is for x64 computers with glibc 2.39 or newer, for example Ubuntu 24.04. The app updates itself (see Shipping an update).

- `Skynet-<version>-linux-amd64.deb` installs the app in `/opt/Skynet`. `Skynet-<version>-linux-x86_64.AppImage` runs without an install.
- The app does not start without Chromium's sandbox. Some systems, for example Ubuntu 24.04, block it for an AppImage.
  Then the app shows a message and stops. Install the `.deb` there: it sets up the sandbox.
- The app has its own Postgres 16 and `uv`. It uses the Git of the system. Only optimization runs need Docker.
- The data is in `~/.config/Skynet`.
- **Run in the background** writes a systemd user unit that starts the app, with no window, at the next sign-in.
- Window capture needs Wayland. The shortcut takes the window in front, and its text, without a question:
  - through the portal, when it has version 3 of the Screenshot interface, and on niri;
  - on GNOME 45 to 51, after the user installs Skynet's extension (`gnome-extension/`) in Settings, signs out and in, and turns it on;
  - on KDE Plasma and Hyprland, after the user installs T3's helper program in Settings.

  In all other cases the desktop shows its own window to choose what to capture. The helper programs are part of the chat
  engine: an app without the engine does not have them. The portal and niri give no flash and no flight of the picture.
- Settings sets up the capture shortcut in the way of each desktop:
  - GNOME, KDE Plasma and others: the global shortcut portal asks the user. The desktop can give other keys.
  - niri 25.11 or newer, and Hyprland: Settings shows the change of the config file first. The app saves only that change,
    and only after the user accepts it. It keeps a backup beside the file. It knows its own
    line by the command that the line calls, and changes no other line.
- The app does not run sandboxed commands on Linux yet. It refuses them, and never runs them without the sandbox.

Build on an x64 Ubuntu 24.04 computer with Node 22, git, a C compiler, `make`, `perl`, `bzip2` and Rust:

```sh
cd desktop
npm ci
npm run build:linux
```

`build:linux` compiles Postgres from its official source, at a fixed version and SHA-256. Set `SKYNET_SANDBOX_IMAGE_DIR`
as for Windows.

## Where things live

| Path | Contents |
| --- | --- |
| `~/Library/Application Support/Skynet/secrets.json` | Postgres password and auth secrets for the local stack (mode 0600) |
| `~/Library/Application Support/Skynet/local/` | Local state for the backend |
| `~/Library/Application Support/Skynet/venv/` | Python environment |
| `~/Library/Application Support/Skynet/runtime/` | The backend and frontend copied out of the app bundle |
| `~/Library/Application Support/Skynet/stack.pids` | Process groups of the running API and web server; removed on a clean quit |
| `~/Library/Application Support/Skynet/logs/` | `desktop.log`, `api.log`, `frontend.log`, `migrate.log`, `sandbox-build.log` |

Skynet does not use the macOS keychain for these secrets. An ad-hoc app gets a new signature on every rebuild or update, so keychain access asked for the login password each time and blocked Quit while the prompt was open. The secrets protect only local services: the API and the web app on 127.0.0.1, and Postgres on TCP inside the VM network. Postgres trusts every connection on its published socket, so the 0700 socket folder protects the socket, not the password. Any process that runs as you can already read the Postgres volume, so a 0600 file is enough here. Skynet keeps the data folder at mode 0700. If `secrets.json` is damaged, Skynet stops with its path; remove the file and open Skynet again.

Earlier builds kept the secrets in a keychain-encrypted `secrets.bin`. Skynet does not decrypt it. On the first launch of a new build, Skynet creates `secrets.json`, deletes `secrets.bin`, and sets the new Postgres password on the existing volume, so your data stays. You sign in to the local web app once more. The old keychain item "Skynet Safe Storage" is no longer used. You can delete it in Keychain Access.

To reset all local data, quit Skynet and run:

```sh
Contents/Resources/container/bin/container volume delete skynet-local-pgdata   # run from /Applications/Skynet.app
rm -rf ~/Library/Application\ Support/Skynet
find ~ -maxdepth 1 -name '.skynet-pg-*' -exec rm -rf {} +
```

Skynet sets the Postgres password from `secrets.json` on every start, so removing only one of them also works.

## Testing onboarding

These variables are for development and tests:

| Variable | Effect |
| --- | --- |
| `SKYNET_DESKTOP_FAKE_CLI_DIR` | Look up `container`, `docker`, `claude` and `codex` only in this directory. Put small shell scripts there to trigger each onboarding screen. |
| `SKYNET_DESKTOP_DATA_DIR` | Use this directory instead of `~/Library/Application Support/Skynet`. |
| `SKYNET_DESKTOP_LANG` | `en` or `he`. Sets Chromium's language, so the web app gets that `Accept-Language`. The startup screens are always English |
| `SKYNET_DESKTOP_THEME` | `light` or `dark` |
| `SKYNET_DESKTOP_NO_UPDATE` | `1` turns off the update check |
| `SKYNET_DESKTOP_PG_VOLUME` | Use this `container` volume for Postgres instead of `skynet-local-pgdata`, so a test run does not touch your data. Only a plain volume name is accepted |
| `SKYNET_DESKTOP_ENGINE_DIR` | Not in a packaged app. Use the chat engine in this folder. See `docs/local-engine.md` |
| `SKYNET_DESKTOP_DEV_NAME` | Not in a packaged app. A short name, for example `two`, that makes a second copy beside another Skynet: app `Skynet two`, its own data folder, Postgres container, volume and database (`skynet_two`), and links `skynet-two://`. A hosted sign-in cannot return to this copy. An app version without the `skynet.app` label still removes the sandbox VMs of this copy |
| `SKYNET_DESKTOP_PORT_BASE` | The first of the 57 ports of the named copy. The default is 48200 |

## Releases

Every version is one GitHub release, and it holds the files of all platforms. The names are strict:

| Part | Rule | Example |
| --- | --- | --- |
| Version | `MAJOR.MINOR.PATCH`, the same for all platforms | `0.2.0` |
| Tag | `<app>-v<version>` | `desktop-v0.2.0` |
| Title | `Skynet <version>` | `Skynet 0.2.0` |
| File | `Skynet-<version>-<os>-<arch>.<ext>` | `Skynet-0.2.0-mac-arm64.dmg`, `Skynet-0.2.0-win-x64.exe`, `Skynet-0.2.0-linux-amd64.deb` |

`<os>` is `mac`, `win` or `linux`. `<arch>` is `arm64` or `x64`. The Linux files have the names of Linux
for `x64`: `x86_64` for the AppImage and `amd64` for the deb. `artifactName` in `electron-builder.yml` sets the
file names. A new platform or app uses the same rule.

The Downloads page reads the latest GitHub release and finds each file by the end of its name, for
example `-arm64.dmg`. A new release needs no change in the page. When a file is not in the latest
release, its button opens the releases page. So publish a release only when it has all the files.

Push a `desktop-v<version>` tag. `.github/workflows/desktop.yml` builds the files and creates a draft GitHub release.
It notarizes only when the `APPLE_ID`, `APPLE_APP_SPECIFIC_PASSWORD`, `APPLE_TEAM_ID` and `CSC_LINK`
(Developer ID certificate) secrets exist. Installed apps do not update from GitHub releases.

## Shipping an update

The app updates itself the same way Claude for Mac does. Electron's `autoUpdater` (Squirrel.Mac)
asks `GET /api/desktop/darwin/<arch>/squirrel/update?version=<running version>` on the hosted API
at start and every hour. The API reads `darwin/<arch>/latest.json` from the private releases
bucket. It answers 204 when no newer build exists, or 200 with a short-lived signed link to the zip.
The user chooses the stable or the preview channel in the Account settings. The preview channel adds
`&channel=preview`, and the API then reads `darwin/<arch>/preview/latest.json`. Each channel offers
only its own builds. Without a choice, the app uses the channel of its own version.
When the user changes the channel, the app adds `&downgrade=1`, and the API then also offers an older
build. The app refuses a build of the other channel that does not know all migrations of its own
database, or whose `latest.json` has no `database` value, and the Account settings say why.
The app downloads the zip in the background, and the app menu shows Restart to Update. A downloaded
update also installs on the next quit. Check for Updates… is in the app menu. While an update
downloads, it says so and starts no second check. Your data in `~/Library/Application Support/Skynet`
stays.

There are two apps, and you can install both side by side:

| | Production | Staging |
| --- | --- | --- |
| App | Skynet | Skynet Staging |
| Bundle id | `com.skynetml.desktop` | `com.skynetml.desktop.staging` |
| URL scheme (sign-in and connector results) | `skynet://` | `skynet-staging://` |
| Hosted app and update feed | `skynetml.com`, `api.skynetml.com` | `staging.skynetml.com`, `api-staging.skynetml.com` |
| Data folder | `~/Library/Application Support/Skynet` | `~/Library/Application Support/Skynet Staging` |
| Postgres container and volume | `skynet-local-postgres`, `skynet-local-pgdata` | the same names with `-staging` |
| Keychain service (local MCP secrets) | `Skynet MCP` | `Skynet Staging MCP` |
| Releases bucket | `skynet-production-desktop-releases-<account>` | `skynet-staging-desktop-releases-<account>` |

The staging app has the `hosted_target.txt` stamp in its backend, so all of it uses staging. Each app
updates only from its own feed, and Squirrel refuses a build with another bundle id. Each app
registers only its own URL scheme and sends it with each sign-in, so the browser returns every
result to the app that asked for it. `release-mac.mjs` sets the scheme in the built app and checks it.
A dev copy (`npm run dev`) has no stamp, so it uses `skynet://`.

The updater stays off, and `desktop.log` says why, when the app is not packaged, when
`SKYNET_DESKTOP_NO_UPDATE=1`, or when the app has no Developer ID signature. Squirrel installs only a
build with the same Developer ID as the running app, so ad-hoc builds never update.
Before Squirrel gets the zip, the app extracts a copy with `ditto`, as Squirrel does, and checks that its `Info.plist` has the version that the feed names.

### Windows and Linux

These apps ask `GET /api/desktop/<package>/x64/update` in the same way. `<package>` is `win32`, `linux-appimage` or
`linux-deb`. The app downloads the file, checks its signature and its SHA-512, and installs it only when the user
chooses Restart to Update. A normal quit installs nothing. Windows runs the installer without a window, Linux replaces
the AppImage, and the `.deb` asks for the password of an administrator. The updater stays off for an unpacked copy.
The Windows installer has no certificate of its own.

#### The risk that remains

The app checks the SHA-512 again directly before it installs the file. A program that runs as the same user can still
change the file after that last check:

- Windows: between the check and the moment when Windows opens the installer. If Windows asks for the rights of an
  administrator, the changed installer gets these rights. The installer has no certificate, so the question of Windows
  shows an unknown publisher also for the correct file.
- AppImage: between the check and the rename, and at each later time. The AppImage is a file of the user, so the change
  gives the program no more rights than it has.
- `.deb`: this risk does not exist. Root makes its own copy, then checks and installs that copy.

#### The key of the updates

An Ed25519 signature proves that a build comes from this project. It covers the package, the version, the SHA-512 and
the database changes. The app checks it with the public key in `update-key.json`. An old build keeps a valid signature, so
the app also refuses a version that is not newer. Only a user who changes the channel can get an older build.

`update-key.json` has no key yet. Until it has one, the Windows and Linux apps install nothing by themselves, and Help
opens the download page. The maintainer makes the key one time, on a trusted computer:

```sh
# First create the environment "desktop-update-signing" in the repository settings (see below).
openssl genpkey -algorithm ed25519 -out update-key.pem
openssl pkey -in update-key.pem -pubout -outform DER | base64   # the value of ed25519PublicKey in update-key.json
gh secret set SKYNET_UPDATE_SIGNING_KEY --env desktop-update-signing < update-key.pem
```

Use an OpenSSL that knows Ed25519 (the `openssl` of macOS does not). Keep one offline copy of `update-key.pem`, then delete
the file. Never commit it. The private key lives only in the secret `SKYNET_UPDATE_SIGNING_KEY` of the GitHub environment
`desktop-update-signing`. Do not make it a repository secret: each job could read that.

The maintainer creates the environment before the first release tag, with a required reviewer and with `desktop-v*` as its
only deployment tag. GitHub makes a missing environment by itself, without a reviewer.

Only the step "Sign the update feeds" of the job `sign` reads the key. The job runs only for `desktop-v*` tags, after all
build jobs and after the approval. It installs no package and builds nothing. It first compares the SHA-256 of each
installer with the value that its build job gave, and stops on a difference (`scripts/check-installers.sh`). The signing step fails when the secret is not
the key of `update-key.json`. Apps with the old public key refuse builds of a new key, so their users must download the app again.

The job `mac` builds the Mac files. Only its signing step has the Apple secrets. The job runs npm packages, so it cannot write to the repository. Only
the last job, `release`, can write. It installs no package and builds nothing. It compares the SHA-256 of all eight files,
also the Mac files and the signed feeds, with the values that their jobs gave. On a difference it publishes nothing.

The release job adds the signed `latest-win32-x64.json`, `latest-linux-appimage-x64.json` and `latest-linux-deb-x64.json` to the draft
release. It does not upload to the releases bucket. A person ships each file, the installer first:

```sh
aws s3 cp <file> s3://<bucket>/<key in the JSON file>
aws s3 cp latest-<package>-x64.json s3://<bucket>/<package>/x64/latest.json          # a stable version
aws s3 cp latest-<package>-x64.json s3://<bucket>/<package>/x64/preview/latest.json  # a preview version
```

### Mac

To ship a build, run from the repository root:

```sh
just desktop-release 0.2.0 --env staging --notes "What changed"
just desktop-release 0.2.0 --notes "What changed"      # production, the default
```

The command needs:

- A "Developer ID Application" certificate in the keychain. With more than one, set `SKYNET_DEVELOPER_ID`.
- `APPLE_KEYCHAIN_PROFILE`: a notary profile from `xcrun notarytool store-credentials <name>`.
- `SKYNET_SANDBOX_IMAGE_DIR`: the job sandbox image (see Build from source).
- `SKYNET_ENGINE_BUILD_T3` and `SKYNET_ENGINE_BUILD_NODE`: the build of the chat engine. A release stops
  without them; a development build only warns.
- `SKYNET_CURSOR_SDK_LICENCE_ACCEPTED=1`: a person read and accepted the licence of `@cursor/sdk`, which the chat engine
  contains. A release stops without it; a local build does not check it. See `local-engine/docs/PACKAGING.md`.
- The AWS CLI profile `skynet`. `DESKTOP_RELEASES_BUCKET` overrides the bucket name.

It builds the app of the environment, signs it with the Developer ID, notarizes and staples it, and
checks the bundle id, the version, the stamp and the signature. Then it uploads the zip, and only
after that writes `latest.json`. The version goes only into the built app, not into `package.json`.
Each environment has its own version line: the version must be newer than that environment's
released one. A version such as `1.3.0-preview.20270101.1` goes to the preview feed, which has its
own version line. Without a Developer ID the command stops before it builds anything.
