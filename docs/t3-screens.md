# T3 screens: decisions and join notes

One row per T3 Code feature that had no Skynet screen. Texts are in
`.engine-i18n/<feature>.json`. Sample data and the preview page are in
`frontend/src/app/blog/t3-preview/`. Remove that folder at the join.

| Feature | Decision | Component files | Data and actions from the engine | Open points |
| --- | --- | --- | --- | --- |
| organise-chats | List approved. A right-click on the sidebar picks "Group by" (Your groups, Status, Date, Folder, None) and "Sort by". Each heading has an icon. No pin mark below a Pinned heading. Status marks are round and 1.25 times bigger. Sidebar texts and icons are about 1.2 times bigger. Each heading always shows its chevron. | `frontend/src/features/organise-chats/` | List state: loading, failed (with retry) or ready. Per chat: waiting, busy, unread, `settledAt`, `snoozedUntil`, `group`, `tags`. Actions: mark done or open, snooze or wake, set group, toggle tag, save the manual order. | Rows in the Chat settings tab (automatic done, snooze times). The "Woke" mark. A new empty group shows only when it has a chat. A chat that works can be marked as done. |
| projects | Postponed: Gilad decided to build no screen for now. No menu item, page or sidebar part. The engine still serves projects, for parity with T3. | None | T3's server has all project calls (`projects.*`, `projectClone.*`, `subscribeProjectClones`). The adapter uses only `projects.mutate`, to make a project for each chat folder (`local-engine/src/project.ts`). Keep that. | The adapter has no methods for clone, order, defaults or removal. In `features.ts`, mark the missing screen as Gilad's decision, not as a gap. |

## Asked for later

The T3 engine work added these two items at the end of the list. Gilad decides
when, and if, to design them.

- MCP servers per chat and per project: switches that turn the user's own MCP
  servers on or off for one chat or one project. Today there are only global
  switches. There is no Projects screen, so the project part needs another place.
- Commit and push inside a nested repository or a submodule: the user first
  chooses the repository. The changes card already shows the uncommitted changes
  of nested repositories, but has no choice for the commit action.

## Changes to existing files

- `frontend/src/features/agent-panel/components/ConversationDrawer.tsx`: new
  optional props `menuItems`, `detail` and `hidePin`. Without them the list
  does not change.
- `frontend/src/features/sidebar/index.ts`: more exports, no change in behavior.
- `frontend/src/shared/ui/sidebar-row-status-mark.tsx`: the marks are round
  again and 1.25 times bigger. This changes every list that shows them, also the
  subagents tab and the side pane.
- Sidebar texts are about 1.2 times bigger, for chats and optimizations. Rows,
  headings, heading icons, switcher icons and skeletons grow with them:
  `sidebar-row.ts`, `ConversationDrawer.tsx`, `ConversationDrawerSkeleton.tsx`,
  `Sidebar.tsx`, `SidebarMode.tsx`, `SidebarHeadingActions.tsx` and
  `WorkspaceGroupHeader.tsx`.

## At the join

- Keep the view and the manual order in local storage, as the app's own chat list does.
- "Status" replaces the app's own "Status" choice. Keep the app's other menu
  items: environment, filters, schedules, archived chats, mark all as read.
