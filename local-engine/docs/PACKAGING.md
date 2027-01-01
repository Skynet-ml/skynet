# What the desktop app must ship for the engine

Measured on 2026-12-30, macOS arm64, T3 pin `3380463082c3`. Windows was not measured.

## The smallest set that starts

This set starts from an empty folder. It creates a chat, answers with a fake CLI, and opens a terminal.

| Part | Source | Size |
| --- | --- | --- |
| Node 26.15.1, only `bin/node` | `node/node-v26.15.1-darwin-arm64` | 141 MB |
| T3 server, `apps/server/dist` without `.map` files | `t3/pin` build | 18 MB |
| `undici`, `@ff-labs/fff-node`, `node-pty` and their dependencies | T3's install | 11 MB |
| The engine, `adapter/src/main.ts` as one file | esbuild | 1.5 MB |
| **Total** | | **172 MB, 54 MB as tar.gz** |

- Ship a separate Node. T3 needs `^24.24 || >=26.15`. Electron 45.0.0 has Node 24.22.0.
- Ship `dist` without the `.map` files. They are 65 MB.
- Do not ship T3's development `node_modules` (2.1 GB).
- Remove from `node-pty`: `third_party`, `src` and the `prebuilds` of other platforms. It goes from 28 MB to 0.3 MB.
- Keep the execute permission of `node` and of `node-pty/prebuilds/<platform>/spawn-helper`.
- `node_modules` must be next to `dist` or above it.
- The engine and T3 together use about 510 MB of memory with one chat (about 150 MB and 360 MB).

## What the app ships

`desktop/scripts/engine-bundle.mjs` makes the bundle. It adds the packages for T3's own speech models and voices,
`speech-rule-engine`, `playwright-core` and `@cursor/sdk`. Measured on 2027-01-01, macOS arm64, as the sum of the file sizes:

| Part | Size in the bundle |
| --- | --- |
| The bundle before these packages | 178 MB, 55 MB as tar.gz |
| `onnxruntime-node`, `onnxruntime-common` | 45.9 MB |
| `@cursor/sdk`, `@cursor/sdk-darwin-arm64`, `@statsig/*`, `zod` | 22.6 MB |
| `transcribe-cpp`, `@transcribe-cpp/darwin-arm64-metal` | 10.1 MB |
| `speech-rule-engine`, `@xmldom/xmldom`, `commander`, `wicked-good-xpath` | 5.2 MB |
| `playwright-core` | 7.5 MB |
| `koffi`, `@koromix/koffi-darwin-arm64` | 1.3 MB |
| `@breezystack/lamejs` | 0.5 MB |
| **Total** | **271 MB, 80 MB as tar.gz** |

- `playwright-core` came after the last full build. Its size is from a copy of this one package, and the total is a sum.
- Each package has the version that T3's lockfile has. `@cursor/sdk` has T3's patch in it.
- The script keeps only the native files of its own system. `UNUSED` in the script names the other parts that it removes.
- Models are not in the bundle. T3 downloads each model, and the library of some voices, when the user asks for it.
- The Windows names are in the script, but no Windows bundle was built with these packages.

## Optional packages

T3 loads these packages only when a feature needs them. The server starts without them.
Each size is what the package added to the smallest set, before a removal of files for other platforms.

| Package | Feature | Adds | Licence |
| --- | --- | --- | --- |
| `@cursor/sdk` | Cursor chats | 44 MB | Cursor's own, see below |
| `playwright-core` | T3's server browser preview | 15 MB | Apache-2.0 |
| `transcribe-cpp` | T3's local speech | 10 MB | MIT |
| `onnxruntime-node` | T3's local speech | 303 MB, most of it for other platforms | MIT |
| `speech-rule-engine` | T3 reads mathematics aloud | 9 MB | Apache-2.0 |
| `koffi` | System calls; `transcribe-cpp` needs it | 4 MB | MIT |
| `@breezystack/lamejs` | T3's voices, to make MP3 | 0.5 MB | LGPL-3.0 |
| `t3-resource-monitor` (Rust program) | T3's resource view | not built here | MIT |
| `t3-kde-snap-shot`, `t3-hyprland-snap-shot` (Rust programs, Linux only) | the capture of the window in front | not built here | MIT |

The feature column comes from T3's source. `playwright-core` has no browser in it: T3 downloads `chrome-headless-shell` at the first use.

T3's own recipe is `t3/pin/scripts/build-cli-archive.ts`. It uses these two files:

- `scripts/lib/cli-external-packages.ts` has the full package list. These names are in it and not in the table above:
  `@napi-rs/keyring`, `@clerk/electron-passkeys`, `@koromix/` (the programs of `koffi`),
  `node-gyp-build` and `bufferutil`.
- `scripts/build-desktop-artifact.ts` has the removal rules: `pruneOnnxBindings`, `pruneCursorSdkBuilds`, and
  `DESKTOP_FILE_EXCLUSIONS`, which leaves out `@cursor/sdk-*` and `@anthropic-ai/claude-agent-sdk-*`.

Compare both files with this document on each T3 update.

## Build the engine file

```sh
esbuild adapter/src/main.ts --bundle --minify --platform=node --format=esm --target=node26 \
  --outfile=engine.mjs \
  --banner:js='import { createRequire as __cr } from "node:module"; const require = __cr(import.meta.url);'
```

esbuild 0.28.2 is in T3's install. The banner is necessary because bundled CommonJS code calls `require`.

## Start and stop

Run `node engine.mjs` without arguments. Write one line of JSON to stdin and keep the pipe open:

```json
{"token":"<at least 32 random characters>","t3":{"entry":"<dist/bin.mjs>","nodePath":"<node>","baseDir":"<data folder>","env":{}}}
```

- `SidecarOptions` in `adapter/src/sidecar.ts` explains the fields of `t3`.
- stdout gives one line: `{"event":"ready","port":N}`. The first start took 1.2 to 4 seconds.
- Stop the engine with SIGTERM, or close stdin. It exits with 0.
- Exit codes 76, 77 and 78 mean that T3 cannot run. Show the message from stderr and do not start it again.
- `ManagedProcess` in `desktop/src/main/supervisor.ts` sets stdin to `ignore` on macOS. The engine needs a pipe there.
- On Windows, T3 does not notice that its parent is gone. The app must stop the full process tree.

## Signing on macOS

`machO` in `desktop/engine/pin.json` lists each Mach-O file of the bundle. electron-builder signs them with the hardened
runtime, and `desktop/scripts/mac-gate.sh` checks each signature. These are the files of the smallest set:

- `node`
- `@yuuang/ffi-rs-darwin-arm64/ffi-rs.darwin-arm64.node`
- `@ff-labs/fff-bin-darwin-arm64/libfff_c.dylib`
- `node-pty/prebuilds/darwin-arm64/pty.node`
- `node-pty/prebuilds/darwin-arm64/spawn-helper`

The speech packages add 8 files: `koffi.node`, 5 libraries of `transcribe-cpp` and 2 files of `onnxruntime-node`.
They have only an ad-hoc signature from npm. `@cursor/sdk` adds 4 files: `rg`, `cursorsandbox` and 2 `tree-sitter` modules.
Cursor signed these, and our signature replaces that one.

The app's `desktop/build/entitlements.mac.plist` is enough. The smallest set ran, and each of these packages loaded, with an
ad-hoc signature, the hardened runtime and these entitlements. `cursorsandbox` was signed but not started. The entitlement
`disable-library-validation` must stay: T3 downloads the library of some voices, and our signature is not on it. T3's own `cli-entitlements.plist` has two more entitlements. They were not necessary here.
A Developer ID signature and notarization were not run. electron-builder signs files in `extraResources`;
check that with `codesign --verify --strict` on the finished app.

## Licence texts

- T3: `t3/pin/LICENSE` (MIT). `t3/pin/TRADEMARK.md` says that the licence gives no right to the T3 names and logos. Do not show them as Skynet's brand.
- Node: `LICENSE` from the Node download. It includes the texts of Node's own dependencies.
- `licenses/packages.txt` in the bundle has the licence text of each package. `licenses/OPEN-POINTS.txt` lists each package
  without a text, and each licence that a person must read. Add the missing texts from the repositories.
- `dbus-next` 0.10.2 (MIT) and the packages that it needs are inside the code of the app. `packages.txt` lists them too. `usocket` is
  not included: an npm override puts an empty package in its place. `map-stream`, `pause-stream`, `jsbi` and `@nornagon/put` name their licence in
  another form, so they are in the open points. Their licence files say MIT (the first two; `pause-stream` also Apache-2.0), Apache-2.0 and MIT/X11.
- The crates of T3's Rust programs are in the same list.
- The GNOME extension is T3's code with Skynet's names. T3's licence is in `desktop/gnome-extension/LICENSE`, and goes along with it.
- `@breezystack/lamejs`: LGPL-3.0. The bundle has it as separate, unchanged files. A person must check that this is enough.
- `@cursor/sdk`: its `LICENSE.md` reserves all rights and points to Cursor's terms of service. T3 also patches the SDK.

### The release check for `@cursor/sdk`

A local build includes the SDK and does not check the licence. A release build stops: `desktop/scripts/release-mac.mjs`
and the `engine` and `release` jobs of `.github/workflows/desktop.yml` need `SKYNET_CURSOR_SDK_LICENCE_ACCEPTED=1`.
Set it only after a person who may sign for Skynet accepts the terms for this SDK version, with T3's patch. Keep a record
of who accepted them and when. Never commit a file of the SDK.

## Tests

```sh
. ./env.sh
cd adapter && run_clean node --test test/headless.test.ts test/main.test.ts
cd ../python && run_clean PYTHONDONTWRITEBYTECODE=1 <backend>/.venv/bin/python -m pytest -c /dev/null --rootdir . -p no:cacheprovider -q .
```

`<backend>` is Skynet's `backend` folder. The Python tests start the real engine with a fake CLI.
