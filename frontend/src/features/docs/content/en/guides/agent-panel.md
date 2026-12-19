The agent panel is a chat assistant inside Skynet. It can read your runs, datasets and balance, and it can act for you, such as rename or cancel a run. You control which actions need your approval.

## Open the panel

The panel opens at the side of the app. When you minimize it, a pill with the label **Open the agent** stays on the screen. Click the pill to open the panel again.

### Conversations

- Open **Chats** mode in the sidebar to see your chats. Click **New chat** there to start an empty chat.
- Each chat row has a three-dots menu with **Pin**, **Rename chat**, **Copy chat** and **Delete**.

### Send a message

Type your message and press Enter. You can also click **Dictate** and speak your message.

While the agent works, the composer stays available:

- **Enter** steers the current work where supported. The agent reads the message at its next step. **Tab** queues a new turn. Where steering is unavailable, Enter also queues.
- The **Pending messages** tray lets you edit, delete and drag messages to reorder them. **Steer**, when available, moves a queued message into the current work.
- A message marked **Not confirmed** may already have reached the agent. You can edit or delete it at any time. Other queued messages can continue first.
- **Stop** pauses the queue and stops the current turn. Unread steers return to the tray. Nothing starts automatically. **Esc** in the composer does the same. It first dismisses a composer suggestion or menu, and does not stop during IME composition.
- When the queue is paused and no turn runs, **Steer** sends that message. The queue then continues in order. A normal turn completion also starts the next queued message.
- When signed in, the docs assistant accepts **Enter** as steering after it announces a safe step boundary. It reads the message at the next existing model step. **Tab** always queues. Before that announcement and when signed out, Enter and Tab both queue. The docs assistant pauses remaining messages after a rate limit.

## What the agent can do

The agent can read:

- Your runs, their logs and their test results.
- Analytics and your wallet balance.
- Your library datasets and public search results.
- The sample datasets, the engine catalog and the optimizer catalog.

The agent can also act. Safe actions include:

- Rename and pin runs, and pin many runs at once.
- Pause a run.
- Edit and validate the code of a run.
- Profile a dataset and set its column roles.
- Find available models.
- Update the submit wizard and your preferences.
- Stage a sample dataset.

Destructive actions include:

- Delete one run or many runs.
- Submit, cancel, clone, retry, resume or restart a run, and cancel many runs.

> [!NOTE]
> The agent reads the web only through a web search MCP server that you connect in **Settings → Connectors**, for example Exa, Tavily, Parallel or Firecrawl. Without one, the agent asks you to paste the content.

## Permission modes

The permission mode sets which actions need your approval. Click the permissions icon in the composer and choose a mode from the **Permissions** menu.

| Mode                  | Description                                                 |
| --------------------- | ----------------------------------------------------------- |
| **Supervised**        | Asks before commands and file changes.                      |
| **Auto-accept edits** | Approves file edits, and asks before other actions.         |
| **Auto**              | Supported providers approve routine actions. Others ask.    |
| **Full access**       | Runs commands and edits with no prompts.                    |

The default mode is **Supervised**. For Skynet's own tools, **Auto-accept edits** asks before commands, changes to saved secrets, and actions that delete runs or artifacts, start or stop paid runs, create a repository, or change account settings. **Auto** asks before these delete, run, repository and settings actions, so it runs commands with no prompt. With your own model key or in the Mac app, **Auto** also asks before a command on your Mac or a change to a saved secret. Every mode, **Full access** too, asks before a change to sign-in or security settings, a request for a secret, access to a folder on your Mac, or before a saved secret goes to a new website. Skynet's read-only tools never need approval. A CLI can still ask before it reads a file. The mode you choose stays for your next chats.

> [!WARNING]
> In **Full access** mode, the agent can delete runs, submit paid runs or change files with no approval. Use this mode only when you trust the task.

### Approve an action

When an action needs approval, the panel shows an approval card. The card has a confirm button for the action, and **Cancel**. Click **Show technical details** to see the exact tool call.

If you do not answer within 15 minutes, the agent treats the action as declined.

When the chat runs on a CLI on your Mac, the card shows the command or the files, and the answers the CLI offers: **Approve**, **Always allow this session**, **Decline** or **Cancel turn**. Click an answer. When an answer has focus, you can also press its number key. When the CLI asks you a question, the panel shows a question card. Pick an option, or type your own answer in the composer.

When the chat runs on a CLI that has a plan mode, turn on **Plan mode** in the composer to get a plan first. When the plan is ready, click **Run this plan** to carry it out.

## Attach a file

You can attach files to a message. Each file can be up to 20 MB. You can attach one dataset at a time.

To upload a dataset through the agent:

1. Attach a CSV, JSON or Excel file.
2. While the file reads, a "Reading the file…" notice shows.
3. The file waits in your message as a file card. Send the message.

If the file cannot be read, a notice shows "Couldn't read the file. Use a CSV, JSON, or XLSX file."

For file rules, see [Prepare a dataset](/docs/guides/datasets).

## Choose a model

The model menu in the composer has these groups:

- **Auto** lets Skynet choose the model.
- **Skynet credits** uses a hosted model, paid from your balance.
- **Bring your own key** uses a model through your own provider key.

Some models let you set the reasoning effort. The levels are **None**, **Minimal**, **Low**, **Medium**, **High**, **Extra high** and **Max**. **Default** uses the model's default level.

To set a default model for new chats, open **Settings** > **Agent panel** > **Default model**.

### Cost

Agent chats on Skynet credits use your balance. If your available balance is too low, the panel shows "Your available balance is too low. Active runs can hold part of your balance." Select the wallet button (**Add funds**) to open the **Billing** settings. For prices, read [Billing](/docs/concepts/billing).

## Tips

> [!TIP]
> Ask the agent to explain a run before you change it. For example: "Why did run 42 score lower than run 41?"

> [!TIP]
> Use **Supervised** mode when you try a new kind of request. Change to **Auto** when you know what the agent will do.

## Other ways to use an agent

You can also connect your own AI client to Skynet through the MCP server. See [MCP](/docs/mcp). For scripts, use the [API](/docs/api).

## Next steps

- [Submit a run](/docs/guides/submit).
- [Read results](/docs/guides/results).
- Read [Security](/docs/security) for how Skynet protects your keys.
