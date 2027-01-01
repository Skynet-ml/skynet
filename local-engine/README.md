# Local chat engine

This package connects Skynet to T3 Code's server, which runs the local coding CLIs. Skynet does not change T3's files,
and this repository does not contain them.

**Pinned T3 commit:** `3380463082c370298ea2629be3094dc1de3733db` (orchestration protocol 2).
The build reads the same commit from `desktop/engine/pin.json`. Change both together.

`docs/local-engine.md` in the repository root says how to build, ship and update the engine.

## Folders

- `src/`: the adapter. The backend starts `src/main.ts`. The contract is `src/types.ts`.
- `parity/`: each T3 feature with Skynet's decision. `parity/check.ts` fails when T3 has a new or changed feature.
- `test/`, `fake/`: tests against the real T3 server with fake CLIs. They never start a real CLI.
- `python/`: the Python client and its tests. `backend/core/local/t3/client.py` is a copy of the client.
- `CONTRACT.md`: the rules and the traps that the types do not show.
- `docs/`: notes from the first version. There, `adapter/` means this folder and `t3/pin` the T3 checkout.

`frontend/src/features/local-engine/types.ts` and `chat-stream.ts` are copies of the files in `src/`.
Copy them again after a change here.

## Check

The checks need a workspace in your home folder: `t3/<checkout>` (a built T3), `node/<Node release>` and `home/`.
Run them with the Node of that workspace, with `HOME` in the workspace and without a CLI on `PATH`.

```sh
sh scripts/link-t3.sh <workspace>/t3/<checkout>   # links T3's own packages into node_modules/, installs nothing
npm run typecheck
npm test
node parity/check.ts
```

The tests run T3 in a macOS sandbox that closes your home folder.
They stop when the workspace or this folder is outside it.

`dagger check skynet-ci/local-engine` runs the same checks on Linux, with the T3 of `desktop/engine/pin.json`.
A test that needs macOS skips there. Give it a reason that starts with `needs macOS`.
The test that needs an older T3 skips too (`needs an older T3`). Any other skip fails.
