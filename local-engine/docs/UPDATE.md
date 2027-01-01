# Update T3 to a new version

The app ships one pinned T3 version, `t3/pin`. A new T3 version changes nothing for users until you do these steps.
The update fails until each new, removed or changed T3 entry has a decision. No entry is accepted by itself.

Use the shell with the clean environment for each command. `R` comes from `env.sh`.

```sh
cd /path/to/t3-engine && . ./env.sh
```

The check in step 4 ran with two real T3 commits. The tests cover step 6 without a change to the lists. A new install, the build, the data update and the way back with a backup also ran, for a step of 12 hours and one of 20 days. The fetch into an empty `t3/repo.git`, the folder moves of step 7 and the way back of step 11 ran in a separate workspace.

## 1. Get the new version next to the old one

```sh
git -C t3/repo.git fetch origin '+refs/heads/main:refs/remotes/origin/main' --tags
git -C t3/repo.git worktree add --detach "$R/t3/next" <commit or tag>
```

`t3/repo.git` does not hold all old files. A checkout of another commit needs the network.
Do not change `t3/pin` yet. It is the way back.

## 2. Check the Node version and the package list

1. Compare `engines.node` in `t3/next/apps/server/package.json` with the Node that the app ships. Change Node first if it is too old.
2. Compare the package lists with `docs/PACKAGING.md`, and correct that file. The lists are `scripts/lib/cli-external-packages.ts` (both lists) and `scripts/build-cli-archive.ts`.
3. Read the removal rules again. They are `pruneOnnxBindings` and `pruneCursorSdkBuilds` in `scripts/build-desktop-artifact.ts`.
4. Read the licence of each new package. For a new version of `@cursor/sdk`, a person must read its terms again before a release sets `SKYNET_CURSOR_SDK_LICENCE_ACCEPTED=1`.

The parity check also reports a change in these places.

## 3. Install and build

```sh
cd $R/t3/next && run_clean pnpm install --frozen-lockfile
cd apps/server && run_clean pnpm run build:bundle
```

The result is `apps/server/dist/bin.mjs`. The first install of the pin took only 40 of 60 packages; a full install also works, but is larger.

## 4. Run the parity check

```sh
cd $R/adapter && run_clean node parity/check.ts ../t3/next
```

The check prints NEW, REMOVED and CHANGED entries and exits with 1. For each entry it shows:

- the feature and the adapter file that use it;
- Skynet's own features that depend on it;
- the rows of the adapter's fixed tables that you must read again (`parity/tables.ts` has the T3 source of each row).

It also fails when T3 has a CLI without a row in the fixed tables, and when code that a table came from is gone.

## 5. Read what the check cannot see

```sh
OLD=$(git -C $R/t3/pin rev-parse HEAD); NEW=$(git -C $R/t3/next rev-parse HEAD)
git -C $R/t3/repo.git log --oneline $OLD..$NEW -- apps/web apps/desktop packages/client-runtime docs/user
git -C $R/t3/repo.git diff $OLD $NEW -- docs/user packages/client-runtime apps/web/src apps/desktop/src
```

Read the full log. Read the diff of each commit that changes what a user sees or does. Each such feature gets a line in `T3_FEATURES` in `parity/features.ts`.

The check reads schemas, settings, commands, shortcuts, slash commands, routes, English UI text and `docs/user`. It does not see:

- new behaviour behind an unchanged schema, text and document;
- limits inside a schema, for example a maximum length;
- layout, colours, animation and mouse gestures;
- server flags and environment variables that `docs/user/cli.md` does not name;
- the mobile apps.

## 6. Decide each entry

There is no "not wanted". Skynet gets every T3 feature. The decisions are:

| Decision | Use it when |
| --- | --- |
| `todo` | It belongs to a feature, and the adapter does not use it yet. This is the gap. |
| `supported` | The check calculates this. The entry names its adapter file, and the feature has a complete, connected Skynet screen. |
| `replaced` | The user decided that Skynet does this in its own way. Name the decision. |
| `internal` | It is not a feature for a user. Give the reason. |

```sh
run_clean node parity/accept.ts <id>... --checkout ../t3/next --feature <feature> [--adapter src/<file>.ts [--through '<text>']]
run_clean node parity/accept.ts <id>... --checkout ../t3/next --internal '<reason>'
run_clean node parity/accept.ts <id>... --checkout ../t3/next --replaced '<decision of the user>'
run_clean node parity/accept.ts <id>... --checkout ../t3/next     # changed or removed: the decision stays
```

- For a new feature, first add it to `T3_FEATURES` in `parity/features.ts`: name, size, screen or the place for one, and the shared Skynet components.
- The adapter file must use the name of the entry. When T3's own code handles it there under another name, name that in `--through`: for example `applyThreadStreamItem` for a kind of event. The check fails when the file does not use it.
- When T3 gives the same data through another call that the adapter uses, do not add a second call. Name that call in `from` and the place in T3 in `proof`, by hand in `parity/decisions.json`.
- Correct the adapter before you accept a changed entry that it uses.
- Read T3's code again before you accept a changed `part:` entry. Then correct the table row.
- Ask the user when a feature is in conflict with a Skynet rule. Keep it `todo` until the user answers.
- Do not write a loop that accepts everything. Then a new feature passes without a person.

Repeat step 4 until it exits with 0. Then write the build plan again:

```sh
run_clean node parity/gaps.ts     # writes docs/PARITY_GAPS.md
```

## 7. Typecheck and adapter tests

```sh
run_clean sh scripts/link-t3.sh ../t3/next
run_clean npm run -s typecheck    # must print "adapter: 0 errors"
```

The typecheck fails on a new item kind or event kind, because `unknownKind` in `src/ids.ts` accepts only a kind that cannot exist. Handle the kind; do not cast it away.

Then make the new version the pin, and run all tests against it:

```sh
git -C $R/t3/repo.git worktree move $R/t3/pin $R/t3/before
git -C $R/t3/repo.git worktree move $R/t3/next $R/t3/pin
run_clean sh scripts/link-t3.sh ../t3/pin    # the links name real folders, so link again after each move
run_clean npm test
```

`test/parity.test.ts` runs the parity check again, so a change without a decision also fails here.

## 8. Build the screens

`docs/PARITY_GAPS.md` lists the features without a screen and with a screen that is not connected. Build each one in Skynet's own UI with Skynet's shared components. Do not copy T3's components, styles or logos.
In `parity/features.ts`, give a screen the state `connected` only when it works with the engine.

You can ship before all screens are ready. The gap stays in the list, and the feature does not count as supported.

## 9. Back up T3's data folder

T3 changes its database when a new version starts. A recent T3 refuses a newer database (exit code 76).
T3 of 2026-12-09 does not refuse: it opens the newer database. So the app must block this itself.

1. Stop the engine. A copy of a running database can be damaged.
2. Copy the full data folder, which is the `baseDir` of the sidecar: `cp -Rc "<baseDir>" "<baseDir>.before-<new commit>"`.
3. Keep the copy until users work with the new version without problems.

The app must do the same on each user's computer before the first start of a new T3 version.

## 10. Check by hand with the real CLIs

The tests use fake CLIs. Use a copy of the data folder and your own accounts. For each CLI that you use:

1. Open an old chat. Send a message. Stop a reply.
2. Approve one command and refuse one command. Answer one question.
3. Send a message during a reply. Change the model and the permission mode.
4. Rewind a chat, and look at the files.
5. Sign in and sign out in the terminal. Look at the usage limits.
6. Use each new feature from step 6 one time.

## 11. Way back

1. Stop the engine.
2. Move the data folder away, and put the copy from step 9 in its place. Chats after the copy are lost.
3. Put the old version back:

```sh
git -C $R/t3/repo.git worktree move $R/t3/pin $R/t3/next
git -C $R/t3/repo.git worktree move $R/t3/before $R/t3/pin
cd $R/adapter && run_clean sh scripts/link-t3.sh ../t3/pin
```

4. Restore the full `adapter/` folder of the old version, with its `parity/` lists. Run `npm test`.

Never start the old T3 on the new data folder.
