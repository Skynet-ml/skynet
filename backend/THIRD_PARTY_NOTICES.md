# Third-party notices for the Skynet backend

Skynet is licensed under the GNU Affero General Public License v3 (`LICENSE`).
This file lists third-party material that is copied into the source tree or
bundled into the backend and worker image. Python dependencies ship their own
license files in their `*.dist-info/` directories inside the image.

## Copied or adapted source

| Material | Location | Upstream | License |
| --- | --- | --- | --- |
| ShinkaEvolve runner wiring (EVOLVE-BLOCK program layout, evaluation contract, SEARCH/REPLACE edit format) | `core/service_gateway/optimization/blackbox/shinka_runner.py`, `shinka_bundle.py` | SakanaAI/ShinkaEvolve, `shinka-evolve==0.0.7` on PyPI | Apache-2.0 |
| Agent meta prompt: section ideas only (finish the task, tool use, plans, checks, answer style); the text is Skynet's own and copies no upstream wording | `core/service_gateway/agents/meta_prompt.py` | openai/codex prompt files (OpenAI Codex, Copyright 2025 OpenAI) | Apache-2.0 |
| GEPA sources sent to sandboxes | archived at run time with `gepa/LICENSE` | gepa-ai/gepa@0632cdb5, Copyright (c) 2025 Lakshya A Agrawal | MIT |
| Scalar API reference bundle | `core/api/static/scalar/` | scalar/scalar, Copyright (c) 2023-present Scalar | MIT, `LICENSE` beside it |
| Inter and JetBrains Mono web fonts | `core/api/static/scalar/fonts/` | rsms/inter, JetBrains/JetBrainsMono | OFL-1.1, `OFL.txt` beside them |
| Common password list | `core/api/data/common_passwords.txt` | danielmiessler/SecLists, Copyright (c) 2018 Daniel Miessler | MIT, `common_passwords.LICENSE` |
| Tokenizers of open-weight models, repacked | `core/service_gateway/agents/tokenizer_data/` | the vendor repositories on Hugging Face, listed with their commits in `LICENSES.txt` | MIT, Apache-2.0, OpenMDW-1.1, or the vendor's own license (Kimi K2, MiniMax M2), `LICENSES.txt` beside them |
| Text of the Codex `/init` command, unchanged | `core/local/chat_providers/codex.py` | openai/codex, `codex-rs/tui/assets/prompt_for_init_command.md`, Copyright 2025 OpenAI | Apache-2.0, `licenses/openai-codex.LICENSE`, `licenses/openai-codex.NOTICE` |
| File checkpoints of a chat's folder, adapted | `core/local/chat_checkpoints.py` | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `CheckpointStore.ts`, `GitVcsDriver.ts` | MIT, `licenses/t3code.LICENSE` |
| Worktrees of a chat, adapted | `core/local/worktrees.py`, `core/local/chat_worktrees.py` | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `ThreadLaunchService.ts`, `WorktreeSetupTracker.ts`, `ProjectSetupScriptRunner.ts`, `CheckpointRestoreSafety.ts`, `GitVcsDriverCore.ts`, `restoreMissingWorktree.ts`, `packages/shared/src/git.ts` | MIT, `licenses/t3code.LICENSE` |
| Read of the login shell's variables, adapted | `core/local/login_env.py` | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `DesktopShellEnvironment.ts`, `os-jank.ts` | MIT, `licenses/t3code.LICENSE` |
| Search for the Claude in Chrome extension, adapted | `core/local/claude_chrome.py` | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `ClaudeChrome.ts`, `ClaudeAdapter.ts` | MIT, `licenses/t3code.LICENSE` |
| Browser rules for the coding CLIs, adapted | `core/service_gateway/agents/generalist.py` | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `orchestrationInstructions.ts` | MIT, `licenses/t3code.LICENSE` |
| Browser deny rule for OpenCode 2, adapted | `core/local/chat_providers/opencode.py` | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `packages/provider-opencode/src/server/v2/adapter.ts` | MIT, `licenses/t3code.LICENSE` |
| Idle-tab rule of the agent browser, adapted | `desktop/src/main/agent-browser.ts` (from the repository root) | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `ServerBrowser.ts` | MIT, `licenses/t3code.LICENSE` |
| Find in a chat, adapted | `frontend/src/shared/ui/agent/chat-find.ts`, `frontend/src/shared/ui/agent/chat-find-bar.tsx` (from the repository root) | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `threadFind.ts`, `threadFindHighlights.ts`, `ThreadFindBar.tsx` | MIT, `licenses/t3code.LICENSE` |
| Quote and copy of selected chat text, adapted | `frontend/src/shared/ui/agent/selection-cite.tsx`, `frontend/src/shared/ui/agent/selection-markdown.ts` (from the repository root) | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `assistantTextSelection.ts`, `AssistantSelectionToolbar.tsx`, `markdownClipboard.ts` | MIT, `licenses/t3code.LICENSE` |
| Saved drafts of the composer, adapted | `frontend/src/shared/ui/agent/draft-stash.tsx`, `frontend/src/features/agent-panel/hooks/use-draft-stash.ts`, `frontend/src/features/agent-panel/lib/stored-stash.ts` (from the repository root) | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `useComposerStash.ts`, `promptStashStore.ts` | MIT, `licenses/t3code.LICENSE` |
| Kept message queue, adapted | `frontend/src/features/agent-panel/hooks/use-kept-queue.ts`, `frontend/src/features/agent-panel/lib/stored-queue.ts` (from the repository root) | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `QueuedRunsControl.tsx`, `queuedMessageEdit.ts`, `useQueuedRunEdit.ts` | MIT, `licenses/t3code.LICENSE` |
| Model order, favorites and typed model names of the CLIs, adapted | `frontend/src/shared/lib/cli-model-prefs.ts`, `backend/core/local/cli_model_rows.py` (from the repository root) | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `providerModels.ts`, `customModelEditor.ts` | MIT, `licenses/t3code.LICENSE` |
| Import of the CLIs' own sessions, adapted | `backend/core/local/session_import.py`, `frontend/src/features/agent-panel/components/SessionImportDialog.tsx` (from the repository root) | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `AgentSessionScanner.ts`, `AgentSessionImporter.ts` | MIT, `licenses/t3code.LICENSE` |
| Editor list of the Mac app, adapted | `desktop/src/main/editors.ts` (from the repository root) | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `editor.ts`, `externalLauncher.ts` | MIT, `licenses/t3code.LICENSE` |
| CLI versions, automatic updates and host limits, adapted | `backend/core/local/cli_compat.py`, `backend/core/local/cli_auto_update.py`, `backend/core/local/host_warnings.py`, `frontend/src/features/local-usage/lib/host-notice.ts` (from the repository root) | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `hostPressureDismissals.ts` | MIT, `licenses/t3code.LICENSE` |
| Project actions and the `t3.json` format, adapted | `frontend/src/features/artifacts/lib/project-actions.ts`, `backend/core/api/routers/local_project_actions.py` (from the repository root) | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `t3ProjectFile.ts`, `ProjectScriptsControl.tsx` | MIT, `licenses/t3code.LICENSE` |
| Model options and the compact chip, adapted | `frontend/src/shared/lib/model-options.ts`, `frontend/src/shared/ui/agent/model-options.tsx`, `frontend/src/features/agent-panel/components/IdleCompactChip.tsx` (from the repository root) | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `claudeModelOptions.ts` and the model option and compaction code of the web client | MIT, `licenses/t3code.LICENSE` |
| MCP server for CLI control and its tunnel, adapted | `backend/core/api/cli_mcp.py`, `backend/core/api/cli_mcp_tunnel.py`, `backend/core/api/mcp_relay.py`, `backend/core/api/routers/local_cli_mcp.py` (from the repository root) | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: the files in `apps/server/src/mcp/`, `McpOAuth.ts`, `mcpOAuthHttp.ts`, `mcpOAuthHtml.ts` | MIT, `licenses/t3code.LICENSE` |
| Reply suggestions, restart continuation, pull request watch, secret requests and scheduled prompts, adapted | `backend/core/local/cli_suggestion.py`, `backend/core/local/pasted_secrets.py`, `backend/core/local/github_reader.py`, `backend/core/worker/chat_restart.py`, `backend/core/api/routers/local_chat_secrets.py`, `frontend/src/features/agent-panel/components/PullRequestFollowUps.tsx`, `frontend/src/features/agent-panel/components/ScheduleStrip.tsx` (from the repository root) | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: `RestartBackgroundNote.ts`, `pullRequestWatch.ts`, `PullRequestWatchReactor.ts`, `PullRequestWatchService.ts`, `WatchedPullRequests.tsx`, `SecretRequests.ts`, `secretRequest.ts`, `ClaudeAdapter.ts` | MIT, `licenses/t3code.LICENSE` |
| Other CLI chat, sign-in, quota and token usage code, adapted | the files in `core/`, and in `frontend/src/` and `desktop/src/` from the repository root, that name T3 Code as their source | pingdotgg/t3code, Copyright (c) 2026 T3 Tools Inc.: the files that each one names | MIT, `licenses/t3code.LICENSE` |

## Bundled runtimes and tools

| Component | Version | License | Notice |
| --- | --- | --- | --- |
| Node.js | 22.22.0 | MIT and bundled third-party licenses | `licenses/node.LICENSE` |
| Deno | 2.6.6 | MIT | `licenses/deno.LICENSE` |
| Pyodide (Deno npm cache) | 0.29.4 | MPL-2.0 | source: https://github.com/pyodide/pyodide/tree/0.29.4 |
| OpenAI Codex CLI | see `sandbox-runtime/package-lock.json` | Apache-2.0 | `licenses/openai-codex.LICENSE`, `licenses/openai-codex.NOTICE` |
| Pi coding agent | see `sandbox-runtime/package-lock.json` | MIT | `licenses/pi-coding-agent.LICENSE` |
| Prime Agent | see `sandbox-runtime/package-lock.json` | MIT | `licenses/prime-agent.LICENSE` |
| Prime Agent kernel Python packages | see `sandbox-runtime/prime-agent-kernel.txt` | MIT, BSD, Apache-2.0; certifi is MPL-2.0 | license texts in their `dist-info` folders |
| OpenCode | see `sandbox-runtime/package-lock.json` | MIT | `LICENSE` inside the package |
| TinyASR library (offline dictation of the Mac app) | commit `c2e03f26442ab2e4b9e14c3919a85eede2f86d84` | Apache-2.0 | `licenses/tinyasr.LICENSE` |
| TinyASR speech models (the Mac app downloads them on first use) | Hugging Face `TelegramMessenger/TinyASR` at `0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239` | Apache-2.0; trained mainly on YODAS v3 (ESPnet, CC BY 3.0) | `licenses/tinyasr.LICENSE` |
| Silero VAD model (downloaded with the speech models) | the file in the same TinyASR revision | MIT | `licenses/silero-vad.LICENSE` |

ShinkaEvolve (`shinka-evolve==0.0.7`, Apache-2.0, Copyright Sakana AI) is
installed unmodified from PyPI, with the pinned dependencies in
`core/service_gateway/optimization/blackbox/shinka_requirements.txt`, into its
own virtual environment at `/opt/shinka/venv` only in images built with
`--build-arg INCLUDE_SHINKA_EVOLVE=1`. The switch is off by default. The
sandbox image and the deployed backend image, which the API and the worker
share, turn it on, because the worker runs the engine (SKY-728). A local
image built without the switch does not contain it, and a ShinkaEvolve run
on such a worker fails.
When bundled, each package's license text is in its `dist-info` folder. Most are MIT, BSD or
Apache-2.0; certifi and tqdm are MPL-2.0, and `Levenshtein` and
`python-Levenshtein` 0.27.5 are GPL-2.0-or-later
(https://github.com/rapidfuzz/Levenshtein/tree/v0.27.5).

## LGPL Python dependencies

These are installed unmodified as separate packages and may be replaced with
any compatible version. Their license texts are in their `dist-info` folders.

| Package | License | Source |
| --- | --- | --- |
| ldap3 2.9.1 | LGPL-3.0 | https://github.com/cannatag/ldap3/tree/v2.9.1 |
| psycopg2-binary 2.9.11 | LGPL-3.0 with OpenSSL exception | https://github.com/psycopg/psycopg2/tree/2.9.11 |
