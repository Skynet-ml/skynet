# The local chat engine

The desktop app runs coding agents on the user's computer through T3 Code, an open source (MIT) chat server.
Skynet does not change T3's files. A small adapter in `local-engine/` talks to it.

## How it works

```text
desktop app -> Python backend -> node engine.mjs (adapter) -> T3 server -> claude, codex and other CLIs
```

- The desktop app only passes four paths to the backend: `SKYNET_ENGINE_NODE`, `SKYNET_ENGINE_ENTRY`,
  `SKYNET_ENGINE_T3_ENTRY` and `SKYNET_ENGINE_DATA_DIR`. When a file is missing, the engine is off.
  The user can also turn it off: Settings > "Chat engine on this computer". The app then passes no path and restarts.
- T3 Connect (a relay) is off. It needs three settings that are empty by default: `SKYNET_T3_CONNECT_RELAY_URL`,
  `SKYNET_T3_CONNECT_CLERK_KEY` and `SKYNET_T3_CONNECT_CLIENT_ID`. While one is empty, nothing goes to a relay.
  The start of the engine then also removes a link that T3 stored before, so a later setting needs a new link.
  A fourth setting, `SKYNET_T3_CONNECT_JWT_TEMPLATE`, has a default. How to run a relay: `local-engine/docs/OWN_RELAY.md`.
- The backend starts the engine and holds its stdin pipe open. When the pipe closes, the engine stops T3 and the CLIs.
- The engine has its own Node, because T3 needs a newer Node than Electron has.
- `desktop/engine/pin.json` holds the T3 commit, the Node version, the SHA-256 of each Node archive and the native Mac files to sign.

## Build

1. Get T3 at the commit in `pin.json`. Run `pnpm install --frozen-lockfile`, then `pnpm run build:bundle` in `apps/server`.
2. Unpack the official Node release of `pin.json` for your system. Also install Rust: the build makes T3's resource monitor.
3. In `local-engine/`, run `sh scripts/link-t3.sh <T3 checkout>`.
4. In `desktop/`, run:

```sh
SKYNET_ENGINE_BUILD_T3=<T3 checkout> SKYNET_ENGINE_BUILD_NODE=<Node folder> npm run bundle:engine
```

`npm run bundle:stack` does the same step. Without the two variables it makes an app with no engine and says so.
Build on the system that the app is for: Mac on a Mac, Windows on Windows, Linux on Linux.
In GitHub Actions, `.github/actions/chat-engine` does steps 1 to 3. It checks the Node archive against `nodeSha256` in `pin.json`. On Windows, step 3 needs Developer Mode or an admin, for its links.

The release of the Mac app does not run T3's build. The `engine` job of `desktop.yml` makes the bundle, with no secret and
no write permission. The release job checks its SHA-256 and gives the folder to the app build in `SKYNET_ENGINE_BUNDLE`.

The Windows app also contains the Linux bundle, as `wsl/wsl-runtime.tar.gz`. The `wsl-engine` job of `desktop.yml` makes it.
A user can run the engine only in WSL (Settings, Code, Computer links). Then the app unpacks it in the Linux system, into `~/.skynet/wsl-runtime`.
An optimization run can then use a folder of that Linux system. Linux itself lists and packs the files, and Skynet works on a checked copy. Apply and Undo do not write there.

For development, set `SKYNET_DESKTOP_ENGINE_DIR` to a bundle or to an engine workspace
(`node/`, `adapter/`, `t3/pin/`). A packaged app ignores this variable.

The bundle contains the page that a guest of a shared chat and a phone with a pairing link open
(`local-engine/guest/`). T3's web client is not in it.

A browser with a pairing link gets Skynet's own screens, not T3's:

- The adapter opens a second port beside T3's (`local-engine/src/web-access.ts`, T3's port plus 100).
  It follows the network access setting. With the setting off, there is no listener.
- T3 checks the pairing code and holds the session: its scopes, its end and its revocation.
  A revoked browser loses its open answers at once.
- The port passes the pages from the local Next.js server and the calls to the local backend. The
  backend lets through only the routes and methods in `backend/core/local/paired_access.py`, each
  with its T3 scopes. It refuses what is not in the table.
- When you add a route or an engine method that the chat screens need, add it to that table.
- Over an SSH link, forward both ports. While the engine runs only in WSL, the second port is not there.

The bundle contains the packages for T3's own speech models and voices, and `speech-rule-engine`, which reads
mathematics aloud. The models are not in it: T3 downloads a model
when the user asks for it. The bundle also contains `@cursor/sdk`, for Cursor chats. Its licence reserves all rights, so a
release stops until `SKYNET_CURSOR_SDK_LICENCE_ACCEPTED` is `1`. Set it only after a person accepts the licence.

The bundle contains `playwright-core`, which drives the browser of the server for a web page, a phone or another computer.
The browser itself is not in the bundle. T3 downloads `chrome-headless-shell` (106 to 132 MB) from Google at the first use,
and the screen says so before. An agent that uses the browser with no desktop app also starts this download.

## Update every 2 to 4 weeks

```sh
cd desktop && npm run update:engine -- --workspace <folder> --commit <new T3 commit>
```

The workspace holds `t3/repo.git` (a T3 clone), `node/` (Node, and pnpm in `tools/bin/`) and an empty `home/`.
The command puts the new T3 in its own folder, builds it, and runs the feature check, the types and the adapter tests.
It does not change the version that the app ships.

- **It stops:** read the list. For each NEW, CHANGED or REMOVED feature, decide what Skynet does and record it
  with `parity/accept.ts`. Fix the adapter. Run the command again.
- **It passes:** put the commit in `pin.json`. If T3 needs a newer Node, change `nodeVersion` and `nodeSha256` too. Take the values from
  `SHASUMS256.txt` of that Node release, and check its signature with the keys in `nodejs/release-keys`. Build and test the app.

T3 changes its database, and an older T3 does not always refuse the changed one. So the backend compares the T3 version of
the bundle (`engine.json`) with the version in the data folder (`skynet-version.json`) before each start:

- The bundle is newer: the backend copies the data folder to `engine-backup` beside it, then starts. It keeps one copy,
  without `worktrees/` and `caches/`.
- The data is newer: the engine does not start, and its status says so. To go back to the old app, quit the app and put
  `engine-backup` in the place of `engine`. Keep the old `engine` folder until the chats are correct.

The order is the date of the T3 commit. Never ship a T3 commit that is older than the one users have.
A development workspace has no `engine.json`, so this check is off there.

## What stops an update on purpose

- T3 has a new, changed or removed feature without a decision.
- The adapter does not match T3's types, or an adapter test fails.
- The checkout is not at the pinned commit or has local changes, or Node has another version.
- The bundle contains a native file for another system.
- The list of native Mac files changed. Update `machO` in `pin.json`, so that `mac-gate.sh` checks each signature.

`licenses/OPEN-POINTS.txt` in the bundle lists each package whose licence a person must still settle. It does not stop the build.

## Your own interface

In the Mac app, **Settings > Mods** can show a page that you build in place of the app.
The page gets `window.skynetInterface`. It has no token, and the app's own servers refuse it.

- `call(group, method, ...args)`: one method of the engine, for example `call("threads", "list")`.
- `watch(group, method, args, onValue, onError)`: a stream. The result stops it.
- `startTurn(input)` and `fork(input)`: a message in a chat, and a copy of a chat.
- `session(group, method, args, onEvent)`: a terminal or a sign-in.
- `restore()`: back to the Skynet interface.

`watch("connect", "watch", [], ...)` gives the T3 Connect state. Its `connectConfig` has the public settings, or null when it is off.

The groups, methods and inputs are in `frontend/src/features/local-engine/types.ts`.
A refused request rejects with `{ code, message, reason }`.
