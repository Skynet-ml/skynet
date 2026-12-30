<!-- BEGIN:nextjs-agent-rules -->

## This is NOT the Next.js you know

This version has breaking changes — APIs, conventions, and file structure may all differ from your training data. Read the relevant guide in `node_modules/next/dist/docs/` (resolved from this file's directory; in monorepos the `next` package may not be visible from the repo root) before writing any code. Heed deprecation notices.

This block is written and re-added by `next dev` — verify at `node_modules/next/dist/server/lib/generate-agent-files.js`. Removing it from a diff only re-creates the uncommitted change; committing it with your work keeps the tree clean.

<!-- END:nextjs-agent-rules -->

<!-- BEGIN:nextjs-agent-upgrade -->

## Next.js upgrade reminders

Upgrade reminders emitted by this project's installed Next.js CLI during `next dev` or `next build` are part of the `experimental.agentUpgrade` workflow. Follow these reminders' instructions while respecting user instructions declining upgrades.

<!-- END:nextjs-agent-upgrade -->

## Loading rules

Decide what a wait shows from a forecast, at the moment the user can first see
the wait. The forecast is the usual time of that wait (learned on this device)
minus the time that passed before the user could see it. This holds for every
wait in the app. A hidden window, a closed view or a page under a full-screen
cover (the intro, the setup, the offline page) does not count as waiting time.
A new full-screen cover holds `<PageCover />` while it hides the page.

- **Forecast below 5 seconds, or no history: a skeleton.** Never a blank place,
  never a ring.
- **Forecast of 5 seconds or more: the progress at once** (`WaitProgress`).
- **A ring in a button or a row** needs a forecast of 3 seconds or more, and
  then shows at once. Below that, the icon or text stays, or a bone shows.
- Never write "wait N seconds, then show the ring". The only late change is for
  a forecast that was wrong: after 5 visible seconds the progress shows.
- A chat that loads always starts with `ChatThreadSkeleton` (`skeletonFirst`).
- A mark for work that runs (a tool, a run, an upload in a list) is a status,
  not a loader. It shows at once: `<Spinner now />`.

Use the shared parts; do not write a timer or a spinner of your own:

| Wait | Use |
| --- | --- |
| Content with a known layout | `useWait({ key, active })`, its skeleton, and `WaitProgress` |
| Content without a known layout | `<LoadingState name="…" />`, with `skeleton` when the shape is known |
| A whole page | `<PageLoading wait={…} skeleton={…} />` |
| An icon that becomes a ring | `<Spinner name="…" idle={<Icon />} />` |
| Text in a button | `<BusyLabel busy={…} name="…">` |

`name` and `key` say what the user waits for ("wallet-top-up"). Waits that take
different times need different names.

## Step timelines

The marks of a step timeline (wizard steps, run stages, to-do steps) are round.
Other corners stay soft or square.
