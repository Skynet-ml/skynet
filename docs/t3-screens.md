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
| organise-chats (settings) | Built the T3 way, one layout. Rows in the Chat tab: mark quiet chats as done after 1 to 90 days or never, mark a chat as done when its pull request merges or closes, and the list of snooze choices (at most 8, each up to 30 days). | `frontend/src/features/organise-chats/` (`ChatListSettingsRows`, `SnoozeChoicesRow`, `SnoozeChoiceForm`, `settings.ts`, `snooze-choices.ts`) | Read and save `doneAfterDays` (null is never), `doneOnMerge` and `snoozeChoices` | Defaults: 7 days, on, and T3's five choices. The week starts on Sunday at 9:00, not on Monday. Not built: "keep chats with a pull request" and the limit on snoozed chats. |
| text-generation | Built the T3 way, one layout. One row in the Chat tab picks the model that writes chat titles, branch names and commit texts. It uses the model menu of the chat. | `frontend/src/features/text-generation/`: `TextGenerationRow` | Model and effort of the text writer; save them. The CLI model list with its state and retry. | Left out: a second model only for commit texts, and own instructions for titles. So the Code tab gets no new row. |
| keep-awake | Built the T3 way, one layout. One switch keeps the computer awake while chats work. | `frontend/src/features/keep-awake/`: `KeepAwakeRow` | Read and save on/off. The desktop app holds the computer awake. | Default: on, as in T3. |
| background-service | Built the T3 way, one layout. One switch installs or removes the program that runs chats after the app closes. The row shows its state and version. Running: a restart button. Broken: a Repair button and the log path. Stop and restart ask first when chats work. | `frontend/src/features/background-service/`: `BackgroundServiceRow` | State (off, running, broken, not available), version, update ready, log path, number of working chats; install, remove, restart, repair, read again. | T3's list of technical problems is left out: the row shows one sentence and the log path. The switch does the install and remove. A failed install, remove or restart must come back as a toast or as the broken state. |
| desktop-behaviour | Built the T3 way, one layout. Five rows in the Chat tab: quit shortcut (hold, press twice, at once), ask before a chat is deleted, ask before a terminal closes, stay in the menu bar, number on the app icon. The questions are there too: two dialogs and the short quit notice. | `frontend/src/features/desktop-behaviour/`: `DesktopRows`, `DeleteChatDialog`, `CloseTerminalDialog`, `QuitNotice` | Read and save five choices. The desktop app sends the quit shortcut press, and owns the menu bar item and the badge count. | Defaults as in T3: hold, ask, ask, menu bar off, badge on. T3 has no quit dialog, only the notice. Left out: questions before archive and unpin (off in T3). T3 shows the menu bar row only outside the Mac. |
| accessibility | Built the T3 way, one layout. Three rows in the Chat tab: what a screen reader says, contrast (50 to 200 percent, with a reset), and the chat state in the window title. | `frontend/src/features/accessibility/`: `AccessibilityRows` | Read and save three choices. The app must apply the contrast to its colours and send the announcements. | Defaults: state only, 100 percent, off. Reduced motion is not built again: the Account tab has it. The contrast slider only stores its value now; it changes no colours in the preview. |
| telemetry | Built the T3 way, one layout. One row in the Privacy tab with three levels: off, minimal, full. The text says what each level sends. A higher level asks first. | `frontend/src/features/telemetry/`: `TelemetryRow` | Read and save the level. | Default taken: off. OPEN: who receives the data. T3 sends it to its own servers; the dialog says Skynet. T3 also sends a scrambled account code; the text does not name it, so do not send it or add it to the text. Left out: the OpenTelemetry export and the list of levels per computer. |
| managed-policy | Built the T3 way, one layout. A wrapper for any settings row. It turns off every control in the row. A line with a lock says which organization locked it, why, and where to ask for a change. | `frontend/src/features/managed-policy/`: `ManagedSetting` | Per setting: organization, reason, support link. The locked value comes with the setting itself. | The preview shows it on text-generation, keep-awake and telemetry. In T3 an organization can only turn telemetry off; the engine keeps this rule. |
| custom-frontends | Built the T3 way, one layout. The Developer part of the Mods tab. The user writes the address of a dev server or a folder path. A dialog asks for trust and warns about plain HTTP. Then the row shows the source and a button back to the Skynet interface. | `frontend/src/features/custom-frontends/`: `CustomFrontendRow`, `read-source.ts` (with a test) | Saved source, whether it opened; use a source (the app reloads), go back, try again. | OPEN: Gilad did not yet say if they want this feature. Left out: more than one saved source. |
| broadcast-mode | Built the T3 way, one layout. One switch in the Privacy tab covers private text on the screen: emails, IP addresses, API keys and amounts of money. Fields show dots. What the user copies or sends does not change. The feature list called this `broadcast-chat` and described one message to several chats. T3 has no such feature, so it is not built. | `frontend/src/features/broadcast-mode/` (`BroadcastModeRow`, `coverPrivateText`) | Read and save the client setting `broadcastMode` | Default: off, as in T3. It can miss private text. T3 also hides the list of paired devices, blocks revoke while on, and shows only the app name in the title of the guest page. These parts are not built. |
| open-in-editor | Built the T3 way, one layout. A menu item opens a file, a diff or the folder of the chat in the last used editor. A submenu shows the other installed editors, and a last item shows the file in Finder. With no editor, the menu says so. The Code settings tab gets one row for the default editor. | `frontend/src/features/open-in-editor/components/OpenInEditorItems.tsx`, `frontend/src/features/open-in-editor/components/EditorSetting.tsx`, `frontend/src/features/open-in-editor/chosen-first.ts` | `EditorList` (`editors`, `chosen`) from `@/shared/lib/desktop-editors`. Actions: open a path in an editor, show it in Finder, save the default. | Default: the last used editor becomes the default. Left out: the T3 keyboard shortcut. |
| pop-out | Built the T3 way, one layout. A menu item opens a chat in its own window. The small window has the title, a button back to the main window, and the shared chat parts. The main window says where the chat is and offers to bring it back. | `frontend/src/features/pop-out/components/PopOut.tsx` (`PopOutItem`, `PopOutWindow`, `PoppedOutNotice`) | The chat title and its open state. Actions: open the window, bring the chat back, go to the window. | Default: the window closes when the user archives or deletes the chat. Left out: always on top, because T3 does not have it. Desktop app only. |
| prompt-links | Built the T3 way, one layout. The add menu of the composer copies a link with the text, or with the text, repository and model. A link opens a dialog that shows the text, says that it came from a link, and warns about hidden characters or an existing draft. The user accepts a draft; nothing sends itself. A note stays above the draft. | `frontend/src/features/prompt-links/components/CopyPromptLinkItems.tsx`, `frontend/src/features/prompt-links/components/PromptLinkDialog.tsx`, `frontend/src/features/prompt-links/components/PromptLinkNote.tsx`, `frontend/src/features/prompt-links/prompt-link.ts` | Data: draft text, repository, CLI and model. `makePromptLink` writes the link and `readPromptLink` reads it. No server call. | Defaults: address `/new?prompt=`, limit 8000 characters, hidden characters removed and counted. Open: what to do with a repository or model that the user does not have. |
| ask-for-help | Built the T3 way, one layout. The help menu and the command search have two entries: look into a problem, and send feedback. The dialog lists each attached item. The user opens an item to read it, or clears it to leave it out. A failed send keeps the text. | `frontend/src/features/ask-for-help/components/HelpItems.tsx`, `frontend/src/features/ask-for-help/components/HelpDialog.tsx`, `frontend/src/features/ask-for-help/help-entries.ts` | Data: app version and system, last lines of the error log, the conversation. Actions: start a chat with the problem, send the feedback and get a reference number. | Default: the conversation is not attached until the user selects it. Open: where the feedback goes. |
| snap-shot | Built the T3 way, one layout. The add menu of the composer opens a window choice, or an area capture. The picture goes into the draft and is not sent. The dialog explains a missing macOS permission and the restart after it. The Chat settings tab gets a switch, the shortcut, the sound and the permission. | `frontend/src/features/snap-shot/components/SnapShotItem.tsx`, `frontend/src/features/snap-shot/components/SnapShotDialog.tsx`, `frontend/src/features/snap-shot/components/SnapShotSettings.tsx`, `frontend/src/features/snap-shot/components/ShortcutKeys.tsx`, `frontend/src/features/snap-shot/shortcut.ts` | Data: window list with small pictures, permission state, settings. Actions: capture a window or area, open System Settings, restart, save settings. | Defaults: both Shift keys, sound Whoosh. Left out: the text of the captured app, the flash animation, and the command search entry. |
| read-aloud | Built the T3 way, one layout. A button below a reply starts, stops or resumes the reading. A bar above the composer has pause, speed, a jump to the reply, and stop. The Chat settings tab gets a switch, the voice with a test button, the speed, and skip code. | `frontend/src/features/read-aloud/components/ReadAloudButton.tsx`, `frontend/src/features/read-aloud/components/ReadAloudBar.tsx`, `frontend/src/features/read-aloud/components/ReadAloudSettings.tsx` | Data: voices of the operating system, reading state, settings. Actions: start, pause, resume, stop, change speed, test a voice. | Defaults: off, speed 1, skip code on, system voices. Left out: local voice models, cloud providers and their keys, and the sound wave. |
| devices | Built the T3 way, one layout. A tab beside the chat lists the devices, starts one and shows its screen. A settings section shows what this computer needs, with the next step, and the list. Built with settings rows and status pills. | `frontend/src/features/devices/components/{DeviceTab,DeviceList,DevicesSettings}.tsx` | Device list `{id, name, version, platform, physical, state}`; what is missing per platform (Xcode, iOS runtime, Android SDK, Android virtual device); agent access on or off; start, stop, refresh; live picture; tap and swipe (0 to 1); keys; home, back, recents; rotate; screenshot into the draft; take over from the agent | Default: the first start counts as 20 s until this computer has its own times. T3 parts left out: hosts over SSH, Expo and Simlock, 3D, fold and two-device views, device tools panel, text size, light and dark switch, float over the chat, setup wizard, tool updates, hub switch, Stop all |
| machine-handoff | Built the T3 way, one layout. The chat menu opens a dialog: choose a linked computer and see what goes and what stays. The move then shows in the chat, above the message box, as T3 does it. A failed move leaves the chat here. | `frontend/src/features/machine-handoff/components/{HandoffMenuItem,MoveChatDialog,HandoffStatus}.tsx` | Linked computers with the reason when one cannot take the chat; contents (messages, branch, files not committed, commits not pushed); move, cancel a waiting move, try again, open there; phase `waiting`, `moving`, `moved`, `failed` | Default for the open question: only the user's own linked computers, no guest links. Default: the first move counts as 30 s until this computer has its own times. T3 reports no size of the move, so the progress is an estimate; `measured` takes a real size later. T3 parts left out: a move that an agent asks for, the automatic jump to the other computer |
| home-widgets | Built the T3 way, one layout. A settings section lists the widgets, with the chosen one on a drawn phone beside the list (under its row on a narrow screen). New and Change ask an agent in a chat. | `frontend/src/features/home-widgets/components/{HomeWidgetsSettings,PhonePreview}.tsx` | Widget `{id, title, elements, chat, refreshedAt, busy, failure}`; element kinds and tones of T3 (text, gauge, list, row, button, counter); widgets that an agent makes now; ask, refresh, remove, dismiss, open the chat, reload | T3 has only `updatedAt`. The engine must add the last refresh, the refresh failure and "refresh now". Default: a widget that did not refresh keeps its last good data. Default: Change starts a new chat. T3 parts left out: tap actions in the preview (it is a picture), counter and list edits from the desktop |
| workflows | Built the T3 way, one layout. A page lists what waits for the user, all runs and the workflow files; a run opens beside the list. A run shows its steps on a line of round marks, with agent, state, time and output. A question or a pause sits at the foot of the run, and the same view fits the pane beside a chat. | `frontend/src/features/workflows/components/{Workflows,RunView,RunSteps,NeedsYou,FileView,parts}.tsx`, `lib/steps.ts` | Runs, questions and files with live updates; steps and links of the open run; answer `{runId, name, value, reason}`; resume; cancel; open the chat of an agent; save and delete a file, with the problems found and their lines; folder path and the text of a new file | Default for the open product question: workflows stay beside optimization runs and are a separate thing. The UI never calls them a run of an optimization. As in T3, a workflow is a TypeScript file and has no start button: an agent, the command line or a schedule starts it. Changed from T3: steps list and activity are one column, so it fits the pane; a question opens inside its run and the user stays there after the answer; file drafts stay while the user moves around, in place of the leave warning. T3 parts left out: live agent text inside the step (a link opens the chat), nested runs, version number |
| review-guides | Built the T3 way, one layout. A Guide tab in the open pull request, after Summary. A CLI writes an ordered tour: stops on one side, the open stop with its changed lines on the other. A note on a line goes to the review, or to an agent. | `frontend/src/features/review-guides/`: `ReviewGuide`, `ReviewGuideSettings`, `tour.ts` (with a test) | The guide and its state (none, being written with progress, failed, ready, out of date), the changed lines, the read stops; write, stop, rewrite, mark as read, ask an agent, add notes to the review; save the switch, model and instructions. | Defaults: the setting is off, as in T3. The agent puts mechanical changes last; the screen does not sort them. Notes about a line are under the code with "Line n", because the shared code view has no place in the margin. Notes only on lines that are not deleted. |
| issues | Built the T3 way, one layout. A page like Pull requests: the list alone, then the list and the issue. Read, search, filter, create, edit, comment, close, reopen, change labels and people, link chats, start a chat. Beside a chat, a button in the header opens the issue in a pane. | `frontend/src/features/issues/`: `Issues`, `IssueView`, `ChatIssueLinks`; shared parts in `frontend/src/shared/ui/repo-item.tsx` | Issue list, open issue (text, activity, pull requests, chats, states, what this account can change), chats to link; one action for each change, load more, load older comments. | Defaults: open issues, recently updated first. GitHub states use Skynet words; Linear states keep their own names. Search also finds labels and people, so they have no filter of their own. Title and description are edited together; T3 edits them apart. T3 has no form for a new issue; here it is a small dialog. The Hebrew word is "נושאים"; no term existed. |
| app-update | Built the T3 way, one layout. A small state sits at the bottom of the sidebar: available, downloading, ready to restart, failed. A row in the Account tab shows the version, "check now" and the update channel. Restart asks first. It lists the open chats that the restart stops: those that work and those that wait for an answer. | `frontend/src/features/app-update/components/{UpdateControl,UpdateSettings,RestartDialog,use-update-step}.tsx` | Data: version, channel, update state with percent, release notes, working chats. Actions: check, download, restart, change channel. | Default: T3's own update stays off; only Skynet's update shows and it updates the chat service too. Left out: "update everything" on other servers and CLIs. |
| diagnostics | Built the T3 way, one layout. A section of the CLIs tab with the version facts, the live processes, processor and memory over time, errors and the log. The user can stop a process and copy a report. The report leaves out commands, paths and log lines. | `frontend/src/features/diagnostics/components/{DiagnosticsPanel,ProcessTable,UsageHistory}.tsx`, `lib/report.ts` | Data: service facts, processes, resource samples, errors with counts, log lines. Actions: refresh, stop a process, change the period, open the log folder. | Default: the engine takes samples only while the tab is open, as in T3. The latest and the most common failures are one list with counts. Left out: slowest spans, top span names, trace parse errors. |
| wrapped | Built the T3 way, one layout. A row in the Usage tab opens a story of the period. It has up to 12 slides, and a slide without data does not show. The last slide has a card to copy as text or save as a picture. | `frontend/src/features/wrapped/components/{WrappedEntry,WrappedStory,Slide,Finale,visuals}.tsx`, `lib/{slides,share-picture}.ts` | Data: one report with counts, models, spend, hours, agents and the title. Actions: retry. The story, the copy and the picture need no engine call. | Default: below 20 prompts the row says how many are missing. The engine computes the title. The report has no prompt text, chat title or project name. Left out: ranking against other people, model families, machines, launches, "start anyway". |
| mcp-scope | Built with the rules of the T3 server, one layout. T3 has no screen for the chat level. A plug button in the composer bar opens the servers with a switch each, for "This chat" or "This folder". A server that differs says so in words, and the button shows how many differ in this chat. | `frontend/src/features/mcp-scope/components/McpScopeButton.tsx`, `lib/scope.ts` | Data: servers with their settings switch, overrides of the chat, overrides of the folder. Actions: save the overrides of one level, retry, open the MCP settings. | Default: chat wins over folder, folder wins over settings. A switch back to the level above removes the override. Changes start with the next message, as in T3. Without a folder there is only the chat level. |
| nested-commit | Skynet's own item, in the look of the Git card, one layout. The user first chooses the repository, then commits or pushes. When only one repository has changes, it is already chosen. After a commit in a submodule the card says that the main repository needs a commit too, with a link to it. | `frontend/src/features/nested-commit/components/{RepositoryCommitCard,CommitDialog}.tsx`, `lib/steps.ts` | Data: main and nested repositories with branch, remote, commits to push and changed files; state of the last action. Actions: run commit, commit and push, or push in one repository; retry. | Default: a repository without a branch offers only commit. A commit on the default branch goes to a new branch, and the user can turn that off. Left out: pull, create a repository and pull request; the Git card has them for the main repository. |

## Asked for later

The T3 engine work added two items at the end of the list. Both are built, see the
table: MCP servers per chat and per folder (`mcp-scope`), and commit and push in a
nested repository (`nested-commit`).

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
- organise-chats-settings: `frontend/src/features/organise-chats/index.ts` exports the rows, the settings type and `sortSnoozeChoices`.
- The settings rows `PrefSelect` and `PrefSwitch` moved to
  `frontend/src/shared/ui/pref-rows.tsx`. `PrefRows.tsx` in the settings feature exports
  them again. New: a value can be `null` while it loads, and the icon and the
  description are optional.
- review-guides: `types.ts`, `PullRequests.tsx`, `PullView.tsx`: an optional `guide` slot. Without it there is no Guide tab.
- review-guides: `parts.tsx`, `PullActivity.tsx`, `PullCode.tsx`, `ReviewButton.tsx`: shared parts moved to the new `frontend/src/shared/ui/repo-item.tsx`. Pull requests and issues use it.
- review-guides: `.engine-i18n/pull-requests.json`: the tab name.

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
- organise-chats-settings: the Snooze menu reads this list with `sortSnoozeChoices` in place of its four fixed choices (`SnoozePreset`, `snoozeTimes`), and leaves out the ones that are over for today.
- text-generation: Put the row in the Chat tab.
- keep-awake: The clean-up part (`UpkeepSettings`) shows in the Code tab today, not in the CLIs tab. The preview has it in the CLIs tab, as the task says. Choose one place at the join.
- background-service: Put the row next to keep-awake.
- desktop-behaviour: Show these rows only in the installed app.
- telemetry: The tab already has a row for anonymous usage data of the web app. The new row is only for local chats. Decide if one row is enough.
- managed-policy: Put `ManagedSetting` around each row that a policy can lock.
- custom-frontends: Always keep a way back to the Skynet interface outside the custom page, for example in the app menu.
- broadcast-mode: Call `coverPrivateText(window.document)` in each window, also in a popped-out chat, before the first paint. Treat a setting that is not loaded yet as on, as T3 does.
- broadcast-mode: It needs the CSS Custom Highlight API. Electron has it; check the oldest browser that Skynet supports.
- open-in-editor: put `OpenInEditorItems` in the file menu (`frontend/src/shared/ui/agent/file-actions.tsx`), the diff menu, and the chat row menu (`frontend/src/features/agent-panel/components/ConversationDrawer.tsx`). It replaces the current single `openInEditor` action.
- open-in-editor: put `EditorSetting` in the Code settings tab.
- open-in-editor: the desktop app needs a call that saves the default without opening a file, and a call that shows a path in Finder.
- pop-out: put `PopOutItem` in the chat row menu and the chat header menu. Show a toast when the window does not open.
- pop-out: the frame needs room for the macOS window buttons and a drag area.
- prompt-links: `Composer` has no add menu; its plus button opens the file picker. It needs a slot for a menu: attach files, capture the screen, copy prompt link.
- prompt-links: the route `/new` must read the link and open `PromptLinkDialog`. Put `PromptLinkNote` above the composer.
- prompt-links: The link text goes into the address, so the server log can hold it. Check this before the join.
- ask-for-help: the app has no help menu. Add `helpEntries()` to the `actions` group of `frontend/src/shared/layout/global-search.tsx`, and choose a place for the menu.
- ask-for-help: remove secrets from the log before the dialog shows it.
- snap-shot: the desktop app does the capture, the area overlay, the window list and the global shortcut. The picture uses the `media` prop of `Composer`.
- snap-shot: `Composer` needs the add menu slot that `prompt-links` also needs.
- read-aloud: `MessageActions` needs a slot beside Copy. The sample shows the button in its own row above Copy.
- read-aloud: show a toast when the reading fails. The preview plays no sound; timers change its states.
- read-aloud: The offline dictation of Skynet did not change.
- devices: add the tab beside `BrowserTab` in the side pane, and pass the live picture as the `screen` prop.
- devices: add a "Devices" section to the settings.
- devices: `onPicture` adds the screenshot to the pictures of the message box.
- machine-handoff: put `HandoffMenuItem` in the chat menu of `Sidebar.tsx`, in a `PopoverPrimitive.Close asChild`.
- machine-handoff: show `HandoffStatus` above the message box. Hide the message box in the phases `moving` and `moved`.
- machine-handoff: `onLinkComputer` opens the linked computers in the settings (`LinkedMacsSection`).
- machine-handoff: Check with the engine: files that Git ignores, terminals and servers stay on the first computer. The dialog says so.
- home-widgets: add a "Home screen widgets" section to the settings.
- home-widgets: `ask` starts a chat with the request. The agent needs the tools to write, list and delete widgets, and it deletes only when the user asks.
- home-widgets: The phone app needs (out of scope): an iOS WidgetKit extension, an Android AppWidget provider, a drawer for each element kind, the widget picker, and a tap that opens the chat that made the widget. The hint "touch and hold the home screen" is true only after that.
- workflows: add "Workflows" to the sidebar with the count of runs that wait for the user.
- workflows: add `ChatWorkflow` as a tab of the side pane, for a chat that started a run.
- workflows: the files use a global name. The samples show `Skynet`; the T3 name is `T3`. The code that loads the files must accept the new name.
- workflows: times of running steps change only when new data arrives.
- review-guides: The engine must read the pull request in a temporary read-only copy and delete it after.
- review-guides: Put `ReviewGuideSettings` next to the other text and model settings.
- issues: Add the page to the sidebar next to Pull requests.
- issues: Put `ChatIssueLinks` in the chat header, and `IssueView` in the pane beside the chat.
- issues: Open the new issue after `create`.
- issues: Filters work on the loaded issues. With many pages, send them to the engine.
- app-update: `UpdateControl` replaces `UpdateButton` (`frontend/src/shared/layout/update-button.tsx`) in the sidebar. Keep its "remind me in one hour" action. Put `UpdateSettings` in the Account tab.
- app-update: the `window.skynetDesktop` bridge has only `none`, `downloading`, `ready` and `installing`. It needs available, failed, check, download, channel, release notes and the working chats.
- diagnostics: put `DiagnosticsPanel` at the end of the CLIs tab.
- diagnostics: the "stop" column of the process table shows a sort arrow and goes into the export. `SortableTable` has no option for a column without sort.
- wrapped: put `WrappedEntry` in the Usage tab (`SettingsModal.tsx`, beside `LocalCliUsagePanel`).
- wrapped: The picture is drawn on a canvas. `share-dialog.tsx` only shares server objects, so it does not fit.
- mcp-scope: put the button in `barStart` of the composer, beside `WorkspaceChip` (`GeneralistPanel.tsx`).
- mcp-scope: the chat level is `ThreadToolOverrides.mcpServers`. The folder level is `McpServerProjectOverride.enabled`.
- mcp-scope: `McpServers.tsx` shows only Skynet's own servers now. The user's own servers must come from the engine.
- nested-commit: `WorkspaceChangesCard` in this worktree has no commit action. The action is in the Git card of the engine branch. Join this part with that card and its commit dialog, so there is one of each.
- nested-commit: `changes.repositories(chatId)` gives the paths. `git.run` and `git.watchStatus` take only a chat now; they need a `repository` argument. The engine must also say which paths are submodules.
- All screens: `screenText` (`screen-texts.ts`) becomes `msg`, and the texts of
  `.engine-i18n/` go into the catalogs. `screen-texts.ts`, `load-texts.ts` and
  `preview-frame.tsx` go away.
- `app-pages.test.ts` fails on this branch, on purpose: it asks to add the preview
  pages to the search. It passes again when the preview folder goes away.
- diagnostics: the copied report cleans the error texts with patterns. Patterns can
  miss a private value. If the engine can send an error code, use the code.
