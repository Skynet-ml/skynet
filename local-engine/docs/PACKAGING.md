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

## Optional packages

T3 loads these packages only when a feature needs them. The server starts without them.
Each size is what the package added to the set above, before a removal of files for other platforms.

| Package | Feature | Adds | Licence |
| --- | --- | --- | --- |
| `@cursor/sdk` | Cursor chats | 44 MB | Cursor's own, see below |
| `playwright-core` | T3's server browser preview | 15 MB | Apache-2.0 |
| `transcribe-cpp` | T3's local speech | 10 MB | MIT |
| `onnxruntime-node` | T3's local speech | 303 MB, most of it for other platforms | MIT |
| `speech-rule-engine` | T3 reads mathematics aloud | 9 MB | Apache-2.0 |
| `koffi` | System calls, mainly Windows | 4 MB | MIT |
| `t3-resource-monitor` (Rust program) | T3's resource view | not built here | MIT |

The feature column comes from T3's source. Only the start without these packages was tested.
For Skynet today, add only `@cursor/sdk`. T3 loads it for each Cursor chat, so Cursor chats cannot work without it.

T3's own recipe is `t3/pin/scripts/build-cli-archive.ts`. It uses these two files:

- `scripts/lib/cli-external-packages.ts` has the full package list. These names are in it and not in the table above:
  `@napi-rs/keyring`, `@clerk/electron-passkeys`, `@breezystack/lamejs`, `@koromix/` (the programs of `koffi`),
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

Sign these files with the hardened runtime. They are all Mach-O files of the smallest set:

- `node`
- `@yuuang/ffi-rs-darwin-arm64/ffi-rs.darwin-arm64.node`
- `@ff-labs/fff-bin-darwin-arm64/libfff_c.dylib`
- `node-pty/prebuilds/darwin-arm64/pty.node`
- `node-pty/prebuilds/darwin-arm64/spawn-helper`

`@cursor/sdk` adds at least `@cursor/sdk-darwin-arm64/bin/rg` and `bin/cursorsandbox`. List its Mach-O files when you add it.

The app's `desktop/build/entitlements.mac.plist` is enough. The set ran with an ad-hoc signature, the hardened
runtime and these entitlements. T3's own `cli-entitlements.plist` has two more entitlements. They were not necessary here.
A Developer ID signature and notarization were not run. electron-builder signs files in `extraResources`;
check that with `codesign --verify --strict` on the finished app.

## Licence texts

- T3: `t3/pin/LICENSE` (MIT). `t3/pin/TRADEMARK.md` says that the licence gives no right to the T3 names and logos. Do not show them as Skynet's brand.
- Node: `LICENSE` from the Node download. It includes the texts of Node's own dependencies.
- Packages next to `dist`: all MIT. `@ff-labs/fff-node`, `@ff-labs/fff-bin-*` and `@yuuang/ffi-rs-*` have no licence file, so add the text from their repositories.
- Packages inside `dist` and inside `engine.mjs`: the files have no full notice list. T3 makes one only in its web build
  (`thirdPartyLicensesPlugin` in `scripts/lib/third-party-licenses.ts`). Make a list for these two files before a release.
- `@cursor/sdk`: its `LICENSE.md` is not an open-source licence. A person must read the terms before Skynet ships it.

## Tests

```sh
. ./env.sh
cd adapter && run_clean node --test test/headless.test.ts test/main.test.ts
cd ../python && run_clean PYTHONDONTWRITEBYTECODE=1 <backend>/.venv/bin/python -m pytest -c /dev/null --rootdir . -p no:cacheprovider -q .
```

`<backend>` is Skynet's `backend` folder. The Python tests start the real engine with a fake CLI.
