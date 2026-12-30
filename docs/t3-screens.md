# T3 screens: decisions and join notes

One row per T3 Code feature that had no Skynet screen. Texts are in
`.engine-i18n/<feature>.json`. From the pull request screen on, each screen has one
layout: the structure of T3, adapted to the parts and styles of Skynet. Gilad asked
for this, and asked to build them without a review of each one. Sample data and the preview page are in
`frontend/src/app/blog/t3-preview/`. Remove that folder at the join.

| Feature | Decision | Component files | Data and actions from the engine | Open points |
| --- | --- | --- | --- | --- |
| organise-chats | List approved. A right-click on the sidebar picks "Group by" (Your groups, Status, Date, Folder, None) and "Sort by". Each heading has an icon. No pin mark below a Pinned heading. Status marks are round and 1.25 times bigger. Sidebar texts and icons are about 1.2 times bigger. Each heading always shows its chevron. | `frontend/src/features/organise-chats/` | List state: loading, failed (with retry) or ready. Per chat: waiting, busy, unread, `settledAt`, `snoozedUntil`, `group`, `tags`. Actions: mark done or open, snooze or wake, set group, toggle tag, save the manual order. | Rows in the Chat settings tab (automatic done, snooze times). The "Woke" mark. A new empty group shows only when it has a chat. A chat that works can be marked as done. |
| projects | Postponed: Gilad decided to build no screen for now. No menu item, page or sidebar part. The engine still serves projects, for parity with T3. | None | T3's server has all project calls (`projects.*`, `projectClone.*`, `subscribeProjectClones`). The adapter uses only `projects.mutate`, to make a project for each chat folder (`local-engine/src/project.ts`). Keep that. | The adapter has no methods for clone, order, defaults or removal. In `features.ts`, mark the missing screen as Gilad's decision, not as a gap. |
| side-chats | Approved. A side chat looks the same as a subagent chat, and the user can send messages in it. The message box has the same model menu as the main chat: every CLI, account and key, and the effort. The user can move a side chat to another CLI. A side chat always has the same permissions, folder and environment as its main chat, so it shows no control for them. "Add to the main chat" is an icon in the header of a side chat that is done. | `frontend/src/features/side-chats/` and `frontend/src/shared/ui/agent/agent-chat-frame.tsx` | Per chat: name, state, waiting, times, messages, load state, error, model, effort. Start: `thread.fork` with `sideChat: true`. Model: `thread.model-selection.set`; `provider.switch` for a model of another CLI. Add to chat: `thread.merge_back`. `/side <question>` in the main chat starts one. | A side chat goes away with its main chat, so it has no delete button. A side chat with no message goes away when the user leaves it. Not designed: "Ask in side chat" for selected text, and T3's choice of where a side chat opens (`sideThreadOpenTarget`). |
| pull-request-review | Built the T3 way, one layout. A page in the sidebar shows the list. An open pull request shows beside the list, with the tabs Summary, Activity and Code. Below 1024 px only one of them shows. Each row says the one thing the pull request waits on. The same view also fits in the side pane of a chat. | `frontend/src/features/pull-requests/` (`PullRequests`, `ChatPullRequest`) | `types.ts` has all data and calls: list with checks, review and mergeability; detail with events, files and viewed marks; `PullActions` (merge, run, comment, reply, resolve, setViewed, submitReview, loadNewCommits, openInChat). Line comments stay local until the user sends the review. | Not in the screen: labels, reviewers, stacks, reactions, artifacts, saved views, merge queue, edit of a comment, watch a pull request. |

## Asked for later

The T3 engine work added these two items at the end of the list. Gilad decides
when, and if, to design them.

- MCP servers per chat and per project: switches that turn the user's own MCP
  servers on or off for one chat or one project. Today there are only global
  switches. There is no Projects screen, so the project part needs another place.
- Commit and push inside a nested repository or a submodule: the user first
  chooses the repository. The changes card already shows the uncommitted changes
  of nested repositories, but has no choice for the commit action.

Asked for on 2026-12-30, also by the T3 engine work. All are "missing": no design
yet, and Gilad did not choose an order. They belong to screens that exist.

- Account change sign near the message box, before a send. It says if the new
  account continues the same CLI session, or starts a new one with a hand-over
  note. The engine gives this as the `continuation` hint.
- Secret from the user in the message box (T3: `/secret`). The model gets only a
  reference to the secret, never its value.
- Quick file picker.
- Git action in the chat header.
- Merge a fork back into its chat.
- Side question (`/btw`).
- Formatted text in the composer.
- Thread details panel.
- Import of projects during onboarding.
- Usage cost.
- Change of keyboard shortcuts.
- View of delegated work: agents that start agents.
- MCP apps and saved visuals in a chat.
- Browser: recordings, profiles and annotations.
- Split terminals.
- Default model of a CLI. The engine supports it (`models.setDefault`), but
  Skynet has no control for it.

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
- `frontend/src/shared/ui/agent/agent-chat-frame.tsx` (new): the rows and the
  header of the subagents tab, now shared with the side chats.
  `subagents-tab.tsx` uses them and looks the same as before.
- `ListDetail.tsx` moved from the artifacts feature to
  `frontend/src/shared/ui/list-detail.tsx`. `JobsTab.tsx` has the new import.

## At the join

- Keep the view and the manual order in local storage, as the app's own chat list does.
- "Status" replaces the app's own "Status" choice. Keep the app's other menu
  items: environment, filters, schedules, archived chats, mark all as read.
- Side chats: `thread.fork` starts a side chat in the folder and the permission
  mode of the main chat. We found no T3 code that passes on a later change. When
  the main chat changes its permission or interaction mode, send the same
  `thread.runtime-mode.set` or `thread.interaction-mode.set` to its side chats.
- Side chats: give `modelMenu` the same values that `GeneralistPanel.tsx` gives its
  own `ComposerModelMenu`, with the accounts for the CLI of that side chat.
- Side chats: show approvals of a side chat with the approval cards of the main
  chat.
