# T3 screens: decisions and join notes

One row per T3 Code feature that had no Skynet screen. Texts are in
`.engine-i18n/<feature>.json`. Sample data and the preview page are in
`frontend/src/app/blog/t3-preview/`. Remove that folder at the join.

| Feature | Decision | Component files | Data and actions from the engine | Open points |
| --- | --- | --- | --- | --- |
| organise-chats | List approved. A right-click on the sidebar picks "Group by" (Your groups, Status, Date, Folder, None) and "Sort by". Each heading has an icon. No pin mark below a Pinned heading. Status marks are round and 1.25 times bigger. Sidebar texts and icons are about 1.2 times bigger. Each heading always shows its chevron. | `frontend/src/features/organise-chats/` | List state: loading, failed (with retry) or ready. Per chat: waiting, busy, unread, `settledAt`, `snoozedUntil`, `group`, `tags`. Actions: mark done or open, snooze or wake, set group, toggle tag, save the manual order. | Rows in the Chat settings tab (automatic done, snooze times). The "Woke" mark. A new empty group shows only when it has a chat. A chat that works can be marked as done. |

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
