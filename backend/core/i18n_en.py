"""English message templates for backend error envelopes (Phase 2 of PER-83).

The canonical user-facing copy lives in ``i18n/locales/he.json`` and is rendered
on the frontend via the ``code`` + ``params`` pair carried on every error
response. The backend, however, still needs a human-readable ``detail`` string
for API consumers without an i18n layer (curl, server logs, OpenAPI examples,
3rd-party clients). These English templates provide that.

Keys mirror :class:`core.i18n_keys.I18nKey` exactly. Placeholders use the same
``{name}`` slots as the Hebrew templates so callers can pass identical params
without translation. ``{term.X}`` references in the Hebrew templates are
flattened here to plain English nouns since the API consumer does not need the
shared term layer.

This module is intentionally a flat literal — no codegen, no I/O, no lookups —
so missing-key drift surfaces immediately at import time. The app's name is the
one exception: it comes from the generated :mod:`core.brand`.
"""

from __future__ import annotations

from .brand import APP_NAME

ENGLISH_MESSAGES: dict[str, str] = {
    "local.wsl_silent": "The Linux system did not answer. Check that it starts, then try again.",
    "local.wsl_folder_changed": "The folder in the Linux system changed during the read, or a file in it cannot be read. Try again.",
    "local.wsl_folder_too_large": "The folder in the Linux system is too large. Leave files out with a .gitignore file.",
    "local.wsl_rules_too_large": (
        "The .gitignore files in the folder of the Linux system are too large. Make them smaller than 1 MB in total."
    ),
    "local.wsl_folder_slow": (
        "Linux took too long to read the folder. Try again. "
        "If it happens again, leave large files out with a .gitignore file."
    ),
    "local.wsl_name_refused": "Windows cannot use the name {name}. Rename it, or leave it out with a .gitignore file.",
    "local.wsl_names_equal": "Windows cannot tell {other} from {name}. Rename one of them.",
    "local.wsl_copy_failed": f"{APP_NAME} could not copy the folder to this computer. Check the free disk space and try again.",
    "local.wsl_folder_read_only": (
        f"This folder is in a Linux system of WSL, and {APP_NAME} cannot change it from Windows. "
        "Download the version, then copy its files there."
    ),
    "submit.preflight.scorer_model": "Set the model with llm(model=...) in the metric code.",
    "agent.approval.unknown_call_id": "No pending approval for the given call_id.",
    "agent.own_key.failed": (
        "Your {provider} key failed. No credit paid for the model. Check the key in Settings, or pick another model. "
        "Details: {reason}"
    ),
    "agent.cli.rollback_unavailable": (
        "This provider does not support reverting conversation history. Start a new chat instead."
    ),
    "agent.environment.not_found": "This environment does not exist.",
    "agent.environment.limit": "You can have at most {limit} environments. Archive one first.",
    "agent.environment.default_stays": "The default environment cannot be archived.",
    "agent.environment.variables_invalid": "Line {line} of the environment variables cannot be read. Write NAME=value.",
    "agent.environment.name_invalid": "Give the environment a name of 1 to {limit} characters.",
    "agent.environment.script_too_long": "The setup script is too long. It can have at most {limit} KB.",
    "agent.environment.variables_too_long": "The environment variables are too long. They can have at most {limit} KB.",
    "agent.environment.dockerfile_too_long": "The Dockerfile is too long. It can have at most {limit} KB.",
    "agent.environment.hosts_limit": "You can allow at most {limit} hosts.",
    "agent.environment.host_invalid": "“{host}” is not a valid host. Write a name such as pypi.org or *.npmjs.org.",
    "agent.environment.image_too_long": "The image reference is too long. It can have at most {limit} characters.",
    "agent.environment.image_or_dockerfile": "Use an image or a Dockerfile, not both.",
    "agent.environment.character_invalid": "The settings contain a character that cannot be saved. Delete it and try again.",
    "agent.environment.setup_running": "The setup of this environment is running now. Wait until it ends.",
    "agent.environment.setup_empty": "This environment has no setup script to run.",
    "agent.media.changed": "A file changed while the chat was saving. Try again.",
    "agent.steer_pending_full": "The pending message limit is full. Queue this message instead.",
    "agent.status.tool_end": "Tool finished.",
    "agent.status.tool_start": "Agent invoking tool…",
    "agent_settings.hosted_only": (
        "The {tab} settings are not available in this app. Link a hosted account to use billing; security settings are on the web only."
    ),
    "agent_settings.invalid_page": "This page does not exist in the app.",
    "agent_settings.missing_page": "Give an in-app path such as /optimizations, or a settings tab.",
    "agent_settings.invalid_value": "The value for {field} is not valid.",
    "agent_settings.missing_target": "The {action} action needs a target.",
    "agent_settings.not_writable": "The chat cannot change {key}. Change it on the {tab} tab.",
    "accounts.deletion_image_active": (
        "An image for a chat sandbox is being prepared now. Wait until it ends, then delete your account."
    ),
    "accounts.deletion_storage_unavailable": (
        "Your account was not deleted: its stored run data could not be removed right now. Try again in a few minutes."
    ),
    "accounts.email_delivery_unavailable": "Email delivery isn't configured on this server.",
    "accounts.email_not_verified": "Please verify your email before signing in.",
    "accounts.email_send_failed": "Couldn't send the verification email. Try again.",
    "accounts.invalid_reset_code": "That reset code is incorrect or has expired.",
    "accounts.invalid_second_factor": "That verification code is incorrect or has expired.",
    "accounts.invalid_verification_code": "That confirmation code is incorrect or has expired.",
    "accounts.password_common": "That password is too common and easy to guess. Pick a different one.",
    "accounts.password_contains_email": "The password can't contain your email address.",
    "accounts.password_too_long": "The password can be at most 128 characters.",
    "accounts.session_required": "Sign in with a browser to do this. An API token cannot do it.",
    "accounts.signups_closed": "New sign-ups are paused right now. Please check back soon.",
    "accounts.too_many_attempts": "Too many failed sign-in attempts. Try again later.",
    "accounts.totp_setup_required": "Start authenticator setup before verifying a code.",
    "accounts.two_factor_required": "Enter a verification code to finish signing in.",
    "accounts.two_factor_unavailable": "Two-factor authentication isn't available for this account.",
    "accounts.weak_password": "Password must be at least 8 characters.",
    "admin.forbidden": "Admin privileges are required for this operation.",
    "admin.invalid_username": "Username must not be blank.",
    "admin.quota_save_failed": "Failed to save quota override.",
    "admin.user_not_found": "No account found for '{email}'.",
    "analytics.other_bucket": "Other",
    "auth.account_not_found": "This account no longer exists. Sign in again.",
    "auth.invalid_token": "Authentication token is invalid or expired.",
    "auth.missing_token": "Authentication token is required.",
    "auth.not_configured": "Backend authentication is not configured.",
    "auth.desktop_token_not_allowed": f"The desktop app link cannot do this action. Do it on the {APP_NAME} website.",
    "desktop.scope_missing": "The desktop app link does not have the {scope} permission. Link the desktop app again.",
    "billing.insufficient_funds": "Your balance is empty. Add funds to start an optimization.",
    "billing.byok_not_configured": "The BYOK key vault is not configured on this deployment, so provider keys can't be saved.",
    "billing.byok_invalid_endpoint": "The custom provider endpoint is unsafe or invalid.",
    "submission.byok_novelty_unsupported": "Novelty checking requires a BYOK provider that supports embeddings.",
    "submission.byok_provider_unsupported": "The BYOK provider does not support this model or endpoint.",
    "submission.byok_route_unsupported": "This model route does not support the request.",
    "submission.byok_embeddings_unsupported": "The provider does not support embeddings on this route.",
    "billing.byok_unknown_provider": "Unknown provider '{provider}'.",
    "billing.byok_empty_secret": "A provider key can't be empty.",
    "billing.byok_endpoint_needs_secret": "A new endpoint needs a new key to go with it.",
    "billing.byok_too_many_keys": "You can keep at most {limit} provider keys. Remove one to add another.",
    "billing.byok_key_not_found": "No saved key matches '{provider}'.",
    "billing.byok_key_undecryptable": "The stored key for '{provider}' can't be decrypted; re-enter it.",
    "billing.byok_key_rejected": "The provider rejected this key. Check it and try again.",
    "billing.byok_key_unverifiable": f"{APP_NAME} could not reach the provider to check this key. Try again.",
    "billing.byok_missing_connection": "No saved key for {provider}. Add a connection in Settings → Bring your own key to run with your own key.",
    "billing.openrouter_oauth_failed": "OpenRouter sign-in didn't complete. Try again.",
    "billing.openrouter_oauth_state_invalid": "The OpenRouter sign-in link is invalid or expired. Start again.",
    "billing.openrouter_unreachable": "OpenRouter could not be reached. Try again in a moment.",
    "billing.byok_model_not_served": "{model} is not served through your saved {provider} key. Pick a model listed under that provider.",
    "billing.already_subscribed": f"You're already on {APP_NAME} Pro. Manage your plan from Billing.",
    "billing.not_configured": "Billing is not configured on this deployment.",
    "billing.plan_unavailable": f"{APP_NAME} Pro isn't available on this deployment yet.",
    "billing.unknown_pack": "Unknown top-up pack '{pack_id}'.",
    "billing.webhook_invalid": "Stripe webhook signature verification failed.",
    "budget.conflict": "This budget changed in another tab. Refresh its balance before updating it.",
    "budget.insufficient": "The available budget or account balance cannot cover the next operation.",
    "budget.invalid": "Enter a spending limit that covers usage already spent or reserved.",
    "budget.below_minimum": "The spending limit is below the minimum this run needs. Enter a higher limit.",
    "budget.not_found": "This budget is unavailable for your account. Start a new setup budget.",
    "budget.pending": "Usage is still being settled. Wait for work in progress to finish before continuing.",
    "dataset.column_roles_invalid": "Invalid role values (must be 'input', 'output', or 'ignore'): {bad}",
    "dataset.column_roles_need_input": "At least one column must have role 'input'.",
    "dataset.column_roles_need_output": "At least one column must have role 'output'.",
    "dataset.column_roles_unknown": "column_roles references columns not present in dataset_columns: {unknown}",
    "dataset.library.forbidden": "You don't have permission to perform this action on this dataset.",
    "dataset.library.not_found": "Dataset not found in your library.",
    "continuous.not_found": "That continuous plan was not found.",
    "continuous.unavailable": "Continuous optimization is not available on this server.",
    "continuous.not_eligible": "You can turn on continuous optimization only for a run that finished successfully.",
    "continuous.already_enabled": "This run already has a continuous plan.",
    "continuous.not_permitted": "The plan does not permit a change to this input.",
    "continuous.not_reviewable": "This check has no candidate that waits for review.",
    "continuous.skip_unchanged": "No better model came out, so no run started and nothing was charged.",
    "continuous.skip_paused": "The plan is paused, so this check was skipped.",
    "continuous.skip_busy": "An earlier run is still going, so this check was skipped.",
    "continuous.skip_review_pending": "An earlier candidate waits for your review, so this check was skipped.",
    "continuous.source_unavailable": "We could not read the source on {provider}: {reason}. Check the connection in Settings.",
    "continuous.source_invalid_cases": "The source does not match the run's case format: {reason}. The last setup stays in place.",
    "continuous.paused_allowance": "The monthly limit is spent. The plan continues next month.",
    "continuous.paused_funds": "The wallet balance is too low for a run. Add credit to continue.",
    "continuous.run_rejected": "The run did not start: {reason}",
    "continuous.run_started": "A better model came out, and a run started with it.",
    "continuous.run_failed": "The run did not finish successfully ({reason}). The current version stays.",
    "continuous.review_unscored": "The run has no comparison score. The current version stays.",
    "continuous.review_not_held_out": "The comparison did not use separate test cases. The current version stays.",
    "continuous.no_test_split": "A scheduled run needs separate test cases. Run again with a test split, then set up the schedule.",
    "continuous.review_regressed": "The new candidate did not beat the current version on the same cases. The current version stays.",
    "continuous.review_within_margin": "The new candidate scored higher, but by less than 1 point. The current version stays.",
    "continuous.check_stuck": "The check stopped {attempts} times before it finished, so it was closed. Later checks run as usual.",
    "continuous.review_ready": "The new candidate beat the current version on the same cases. It waits for your approval.",
    "continuous.review_approved": "You approved the new candidate. It is now the current version.",
    "continuous.review_rejected": "You rejected the new candidate. The earlier version stays.",
    "connectors.expired": "Your {provider} session expired. Connect again from Settings.",
    "connectors.file_unsupported": "That file can't be read as a table. Supported formats: CSV, TSV, JSON, JSONL and Parquet.",
    "connectors.import_changed": "This item in {provider} changed during the import, or it has no fixed row order. Try again, or give it a fixed order.",
    "connectors.import_too_large": "That file is too large to import (the limit is {max_mb} MB).",
    "connectors.import_too_many_rows": "This item has more than {max_rows} rows. Import a smaller part of it.",
    "connectors.import_too_slow": "Reading this item from {provider} took more than {max_seconds} seconds. Import a smaller part of it.",
    "connectors.invalid_credentials": "Those credentials were rejected. Check them and try again.",
    "connectors.invalid_ref": "That location isn't valid. Pick a file from the list.",
    "connectors.mac_private_repo": "That repository wasn't found on {provider}, or it is private. The desktop app shows files only from public repositories.",
    "connectors.mac_uses_git": "The desktop app does not use a {provider} token. It reads repositories with this computer's own git, or reads public repositories with no sign-in.",
    "connectors.not_connected": "Connect your {provider} account first.",
    "connectors.not_found": "That item wasn't found on {provider}, or your account can't access it.",
    "connectors.oauth_failed": "{provider} sign-in didn't complete. Try again.",
    "connectors.oauth_not_configured": "Sign-in with {provider} isn't set up on this deployment. Paste credentials instead.",
    "connectors.oauth_state_invalid": "The sign-in link is invalid or expired. Start again.",
    "connectors.other_repo_host": "{host} is not {expected}. Skynet connects gitlab.com only, not self-managed servers. Use the repository's {expected} address, or move the repository to {expected}.",
    "connectors.provider_error": "{provider} returned an unexpected error (HTTP {status_code}). Try again in a moment.",
    "connectors.query_failed": "{provider} could not run the query: {reason}",
    "connectors.rate_limited": "{provider}'s rate limit is reached. Try again later.",
    "connectors.rejected": "{provider} refused the request. Your credentials may not have access to this item.",
    "connectors.row_too_wide": "A row in this {provider} item has more than {max_chars} characters, and a tool answer cannot carry it. Import it on skynetml.com, or connect {provider} on this computer.",
    "connectors.tool_not_auto": "This computer reads {provider} only when its connection runs the dataset tools automatically. Change the tool settings in Connectors.",
    "connectors.unknown_provider": "Unknown connector: {provider}.",
    "connectors.unreachable": "{provider} could not be reached. Try again in a moment.",
    "connectors.vault_not_configured": "The credential vault is not configured on this deployment, so connectors can't be linked.",
    "connectors.reconnect_required": "Your {provider} link can no longer be read. Disconnect and connect again.",
    "connectors.hf_oauth_not_configured": "Sign-in with Hugging Face isn't set up on this deployment. Paste an access token instead.",
    "connectors.hf_not_connected": "Connect your Hugging Face account first.",
    "connectors.hf_invalid_token": "Hugging Face rejected that token. Check it and try again.",
    "connectors.hf_unreachable": "Hugging Face could not be reached. Try again in a moment.",
    "connectors.hf_dataset_not_found": "Dataset {repo_id} wasn't found on Hugging Face, or your account can't access it.",
    "connectors.hf_dataset_unsupported": "Hugging Face can't serve {repo_id} yet (no viewer data or parquet conversion).",
    "connectors.hf_expired": "Your Hugging Face session expired. Connect again from Settings.",
    "connectors.hf_oauth_failed": "Hugging Face sign-in didn't complete. Try again.",
    "mcp_connection.invalid_name": "Use 1 to 40 lowercase letters, digits, '-' or '_', starting with a letter.",
    "mcp_connection.name_reserved": f"The name {{name}} belongs to a {APP_NAME} connector. Use a different name.",
    "mcp_connection.invalid_url": "The MCP server URL must be an HTTPS URL without a query.",
    "mcp_connection.blocked_address": "This MCP server address is not allowed.",
    "mcp_connection.discovery_failed": "The OAuth setup of this MCP server could not be read. Check the URL. If the server uses an access key, add it with that key.",
    "mcp_connection.oauth_unsupported": "This address did not answer like an MCP server. Check the URL.",
    "mcp_connection.key_refused": "The server did not accept this access key. Check the key and try again.",
    "mcp_connection.issuer_mismatch": "The OAuth server metadata names a different issuer.",
    "mcp_connection.pkce_unsupported": "This MCP server does not support PKCE with S256.",
    "mcp_connection.registration_required": f"This server needs {APP_NAME} to register first. Its owner must allow dynamic client registration. If the server uses an access key, add it with that key.",
    "mcp_connection.exchange_failed": "The MCP server did not complete the sign-in. Try again.",
    "mcp_connection.state_invalid": "The sign-in link is not valid. Start again.",
    "mcp_connection.state_expired": "The sign-in link is too old. Start again.",
    "mcp_connection.declined": "The sign-in did not complete. Connect again to retry.",
    "mcp_connection.request_refused": f"This MCP server did not accept the sign-in request from {APP_NAME}. Try again. If it happens again, contact the server's owner.",
    "mcp_connection.reauth_required": "Sign in to the MCP server {name} again.",
    "mcp_connection.vault_key_changed": "The saved sign-in can no longer be read. Sign in to this MCP server again.",
    "mcp_connection.not_connected": "There is no MCP server connection named {name}.",
    "mcp_connection.unknown_connector": "Unknown connector: {name}. Connect it as an MCP server first.",
    "mcp_connection.invalid_preset": "This MCP server is not in the list.",
    "mcp_connection.invalid_request": "Give a preset, or a name and an MCP server URL.",
    "mcp_connection.invalid_tool_approval": "Give a tool name of 1 to 128 characters and a valid approval mode.",
    "mcp_connection.disabled": "The connection {name} is turned off. Turn it on in Connectors.",
    "mcp_connection.not_found": "This MCP server connection does not exist.",
    "mcp_connection.needs_auth": "Sign in to the MCP server {name} to see its tools.",
    "mcp_connection.issuer_missing": "The OAuth server did not name its issuer in the sign-in answer.",
    "mcp_connection.tools_unavailable": "The MCP server {name} did not send its list of tools. Try again.",
    "connectors.hf_oauth_state_invalid": "The Hugging Face sign-in link is invalid or expired. Start again.",
    "notifications.slack_not_configured": "Slack isn't set up on this server yet.",
    "notifications.slack_not_connected": f"Slack isn't connected. Add {APP_NAME} to Slack first.",
    "notifications.slack_state_invalid": "The Slack sign-in link is invalid or expired. Start again.",
    "notifications.slack_not_in_channel": f"{APP_NAME} isn't in that channel. In Slack, type /invite @Skynet in the channel, then pick it again.",
    "notifications.slack_reconnect": "The Slack connection stopped working. Reconnect Slack.",
    "notifications.slack_failed": "Slack didn't answer. Try again in a moment.",
    "connectors.hf_import_too_large": "That split is too large to import (the compressed-file limit is {max_mb} MB).",
    "dataset.library.too_large": "Dataset is too large to save to your library (limit is {max_mb}MB compressed).",
    "dataset.profile.empty": "Dataset must contain at least one row.",
    "dataset.sample_unknown": "Unknown dataset sample '{sample_id}'. Call GET /datasets/samples for the list of valid ids.",
    "chat.share.cannot_grant_self": "You cannot invite yourself to a chat you already own.",
    "chat.share.cannot_modify_self": "You cannot change or remove your own access.",
    "chat.share.member_not_found": "No member grant for '{username}' on this chat.",
    "chat.share.not_found": "Shared chat not found or the link was revoked.",
    "chat.share.transfer_busy": "The chat is running a turn. Wait for it to finish or stop it, then transfer ownership again.",
    "dataset.share.cannot_grant_self": "You cannot invite yourself to a dataset you already own.",
    "dataset.share.cannot_modify_self": "You cannot change or remove your own access.",
    "dataset.share.member_not_found": "No member grant for '{username}' on this dataset.",
    "dataset.share.not_found": "Shared dataset not found or the link was revoked.",
    "sharing.grant_not_found": "You do not have your own access to this item.",
    "sharing.role_raise_forbidden": "You can only lower your own permission. Ask the owner for more access.",
    "dataset.split.rationale.best_of_n.capped": "This is a large dataset ({total} examples). Best-of-N scores every proposal on the val set, so it is capped at {val_count} examples to keep each proposal affordable; {test_count} are held out as test, and the remaining {train_count} stay in train, which Best-of-N doesn't use.",
    "dataset.split.rationale.best_of_n.holdout": "Best-of-N never trains — it scores every proposal on the val set — so {val_count} examples go to val and {test_count} are held out as test to check the winner.",
    "dataset.split.rationale.best_of_n.pooled": "This dataset is very small ({total} examples). Best-of-N never trains — it scores every proposal on a single set — so all examples go into that set, which also serves as the holdout.",
    "dataset.split.rationale.large": "Dataset is large ({total} examples). Capped val at {val_count} and test at {test_count} examples — enough for stable scores without wasting optimization time.",
    "dataset.split.rationale.medium": "Dataset is medium-sized ({total} examples). Using a 60/20/20 split — enough examples for each of the three sets.",
    "dataset.split.rationale.small": "Dataset is small ({total} examples). Allocated 80% to train and 20% to val so GEPA gets a stable score per candidate; not enough examples for a separate test set.",
    "dataset.split.rationale.tiny": "Dataset is very small ({total} examples). Not enough for separate val/test sets — GEPA will train on all examples and reuse them as judges during optimization.",
    "filter.invalid_optimization_type": "Invalid optimization-type filter '{value}'. Allowed values: {allowed}",
    "filter.invalid_status": "Invalid status filter '{value}'. Allowed values: {allowed}",
    "hardening.job_not_found": "Hardening job not found.",
    "hardening.exploit_not_found": "That exploit is not in this hardening job.",
    "hardening.wrong_state": "The hardening job cannot do this now. Refresh it and try again.",
    "hardening.job_active": "This setup already has a hardening job that is not finished.",
    "hardening.fix_checks_failed": "The fix did not pass every automatic check. Reject it or retry the round.",
    "health.workers_dead": "Worker threads are not running.",
    "health.workers_stuck": "Worker threads have been stuck for {seconds} seconds.",
    "hosted_link.not_configured": f"This desktop app build has no hosted {APP_NAME} address, so it cannot link an account.",
    "hosted_link.state_invalid": "This link request is not valid or is too old. Start the link again in the desktop app.",
    "hosted_link.failed": f"The hosted {APP_NAME} site did not accept the link. Start the link again.",
    "hosted_link.unreachable": f"The desktop app cannot reach the hosted {APP_NAME} site. Check your connection and try again.",
    "hosted_link.revoked": f"This computer is no longer linked to your {APP_NAME} account. Link it again to continue.",
    "hosted_link.not_linked": f"Link your {APP_NAME} account in Settings first.",
    "notifier.body.stuck": "No improvement over the last {percent}% of the optimization's evaluation budget.",
    "optimization.already_terminal": "Optimization is already in terminal state '{status}'.",
    "optimization.cancel_conflict": (
        "The optimization changed its state during the cancel. It is now in '{status}'. Try to cancel it again."
    ),
    "optimization.cannot_delete": "Cannot delete an optimization in state '{status}'. Cancel it first.",
    "optimization.cannot_resubmit_payload": "Cannot resubmit the saved payload: {error}",
    "optimization.clone_no_payload": "Source optimization has no saved payload to clone.",
    "optimization.dataset_unavailable": "Optimization's dataset is unavailable.",
    "optimization.deletion_storage_unavailable": (
        "The optimization was not deleted: its stored run data could not be removed right now. "
        "Try again in a few minutes."
    ),
    "optimization.insufficient_role": "Your access level ('{role}') is not high enough for this action — '{required}' or higher is required.",
    "optimization.no_result_pending": "Optimization has no result yet.",
    "optimization.not_found": "Optimization not found: '{optimization_id}'.",
    "repo_gate.unenforced_local": "ascent.toml sets {key}. The local Docker sandbox cannot enforce this setting yet. Remove it to run.",
    "repo_gate.unenforced_cloud": "ascent.toml sets {key}. The cloud sandbox cannot enforce this setting yet. Remove it to run.",
    "repo_gate.missing_secret": "The service {service} in ascent.toml needs the secret {secret}, but this run has no secret with that name. Add the secret to the run or remove the name from the file.",
    "repo_gate.draft_base_moved": "The setup agent changed files on commit {base}, but the run would start from commit {commit}. The branch moved, and the changed files would undo its new commits. Set up the run again so the agent changes the files on the new commit.",
    "repo_gate.draft_folder_changed": "The setup agent changed files in an older state of the folder. The folder changed after that, and the changed files would undo its new changes. Set up the run again so the agent changes the files in the current folder.",
    "repo_gate.missing_mcp_secret": "The MCP server {server} in {path} needs the secret {secret}, but this run has no secret with that name. Add the secret to the run.",
    "repo_gate.secret_host_not_allowed": "The secret {secret} may go only to {allowed}, but the repository sends it to {host}. Add {host} to the allowed hosts of {secret} in the run, or change the url.",
    "repo_gate.secret_host_unlisted": "The secret {secret} has no allowed hosts, but the repository sends it to {host}. Add {host} to the allowed hosts of {secret} in the run.",
    "repo_gate.managed_secret_unavailable": f"The secret {{secret}} is bound to a {APP_NAME} key, but {APP_NAME} has no key for {{host}}. Bind the secret to user, or use one of these hosts, which have a {APP_NAME} key: {{known}}.",
    "optimization.pairs_label": "{count} pairs",
    "optimization.payload_unavailable": "Optimization payload is unavailable.",
    "optimization.retry_no_payload": "Source optimization has no saved payload to retry.",
    "optimization.retry_wrong_status": "Only optimizations in 'failed' or 'cancelled' state can be retried — this one is in '{status}'. Clone it instead.",
    "optimization.resume_wrong_status": "Only optimizations that stopped partway through can be resumed — this one is in '{status}'.",
    "optimization.resume_not_resumable": "This optimization has no saved resume point — run it again instead.",
    "optimization.resume_target_retired": "Every run now optimizes a repository. This text or agent run stays in your history, but it cannot resume.",
    "optimization.restart_target_retired": "Every run now optimizes a repository. This text or agent run stays in your history, but it cannot restart.",
    "optimization.resume_exhausted": "This optimization reached its maximum attempts ({attempts}) — run it again instead.",
    "optimization.resume_budget_projected": "The optimization is on track to cost about {projected}, above its {limit} limit. Raise the spending limit above {projected} to continue.",
    "optimization.pause_wrong_status": "Only running optimizations can be paused — this one is in '{status}'.",
    "optimization.pause_not_pausable": "An optimization can be paused only after its first checkpoint is saved — try again in a moment.",
    "optimization.pair_not_rerunnable": "Cannot re-run a pair while the optimization is in state '{status}'.",
    "optimization.pair_not_resumable": "This pair has no saved checkpoint to resume — restart it instead.",
    "quota.concurrent_reached": "You already have {limit} optimizations in progress. Wait for one to finish before starting another.",
    "quota.reached": "Per-user limit of {quota} optimizations reached. Delete old optimizations to create new ones.",
    "rate_limit.exceeded": "Too many requests. Please wait {retry_after} seconds and try again.",
    "serve.missing_inputs": "Missing required input fields: {missing}. Expected: {input_fields}",
    "share.cannot_grant_self": "You cannot invite yourself to an optimization you own.",
    "share.cannot_modify_self": "You cannot change or remove your own access.",
    "share.invalid_general_access": "general_access must be one of: {allowed}.",
    "share.invalid_role": "Invalid share role '{role}'. Allowed roles: {allowed}.",
    "share.member_not_found": "No member grant for '{username}' on this optimization.",
    "share.not_found": "Shared optimization not found or the link was revoked.",
    "submission.capacity_reached": f"{APP_NAME} is at capacity right now. Please try again shortly.",
    "submission.staged_dataset_not_found": "staged_dataset_id '{staged_dataset_id}' not found for this user — re-upload the dataset and retry.",
    "submission.validation_failed": "The setup check failed. Check the run settings, then try again.",
    "submission.vision_required": "Dataset contains image columns ({fields}) but the selected model ('{model}') does not support image inputs. Pick a vision-capable model.",
    "submit.no_models_available": "No models available in the catalog — configure a provider API key first.",
    "submit.unified.optimizer_not_allowed": "The optimizer '{optimizer}' does not fit this setup. Choose one of: {allowed}.",
    "submit.unified.contract_budget": "The spending limit is too low to run the code on samples: {error} Raise the limit and check again.",
    "contract.metric_model_declaration": 'llm() calls must name at most one model as a string literal, like model="openai/gpt-4.1-mini". Without model=, the reflection model is used. Call llm() directly. Pass settings as named arguments, not **kwargs.',
    "contract.metric_model_empty": "The model= value in llm() must not be empty or contain only whitespace.",
    "contract.metric_model_conflict": "The stored metric model conflicts with model= in the metric code. Remove the stored model or change the code to match it.",
    "transcription.failed": "Transcription failed on every configured provider.",
    "transcription.live_unconfigured": "Live dictation is not configured. Set SONIOX_API_KEY.",
    "transcription.too_large": "Audio clip exceeds the {max_mb}MB transcription limit.",
    "transcription.unconfigured": "No transcription provider configured. Set TRANSCRIPTION_API_KEY.",
    "user.storage.quota_exceeded": "Storage quota exceeded ({used_mb}MB of {quota_mb}MB used). Free up space and try again.",
    "wizard.column_roles_not_object": "column_roles must be an object.",
    "wizard.setup_draft.too_large": "The setup draft is too large to save, even without its chat.",
    "wizard.setup_draft.locked": "Another window is editing this setup. Take over to edit it here.",
    "wizard.field_must_be_list": "{field} must be a list.",
    "wizard.field_non_empty_string": "{field} must be a non-empty string.",
    "wizard.invalid_role_values": "Invalid role values (must be one of {allowed}): {bad}",
    "wizard.model_base_url_not_string": "{field}.base_url must be a string.",
    "wizard.model_extra_not_object": "{field}.extra must be an object.",
    "wizard.model_unknown_key": (
        "{field} has no key '{key}'. Allowed keys: {allowed}. "
        "Put the reasoning level in {field}.extra.reasoning_effort, not at the top level."
    ),
    "wizard.model_field_not_string": "{field}.{key} must be a string.",
    "wizard.model_field_not_allowed": "{field}.{key} '{value}' is not allowed. Allowed values: {allowed}.",
    "wizard.model_subscription_needs_cli": "{field}.token_source 'subscription' needs {field}.cli_provider (codex or claude).",
    "wizard.model_subscription_local_only": (
        "{field}.token_source 'subscription' runs only in the desktop app. Use 'managed' or 'byok'."
    ),
    "wizard.model_reasoning_effort_unsupported": (
        "{field}.extra.reasoning_effort '{effort}' is not a level that {name} supports. Supported levels: {levels}."
    ),
    "wizard.model_max_tokens_int": "{field}.max_tokens must be an integer.",
    "wizard.model_name_missing_prefix": (
        "{field}.name '{name}' is missing a provider prefix. dspy.LM requires "
        "fully-qualified ids like 'openai/gpt-4o-mini'. Call list_models_for_agent "
        "and copy the entry's ``name`` field verbatim."
    ),
    "wizard.model_name_non_empty_string": "{field}.name must be a non-empty string.",
    "wizard.model_not_json_object": "{field} must be a JSON object.",
    "wizard.model_number_required": "{field}.{key} must be a number.",
    "wizard.optimizer_kwargs_not_object": "optimizer_kwargs must be an object.",
    "webauthn.challenge_expired": "The passkey request expired — try again.",
    "webauthn.invalid_credential": "This passkey couldn't be verified.",
    "webauthn.not_found": "Passkey not found.",
    "wizard.optimizer_unknown": (
        "'{name}' is not a recognized optimizer. Call get_registry_snapshot for "
        "registered names, or use the alias 'gepa' or a fully qualified dotted "
        "path like 'dspy.teleprompt.GEPA'."
    ),
    "wizard.module_unknown": (
        "'{name}' is not a recognized DSPy module. Use the aliases 'predict', "
        "'cot', 'flex', or 'workflow', or a fully qualified dotted path like "
        "'dspy.Predict'."
    ),
    "wizard.split_fractions_negative": "split_fractions must be non-negative.",
    "wizard.split_fractions_not_number": "split_fractions values must be numbers: {error}",
    "wizard.split_fractions_not_object": "split_fractions must be an object with train/val/test keys.",
    "wizard.split_fractions_sum": "split_fractions must sum to 1.0, got {total}",
    "workflow.validation_failed": "The setup check failed: {error}",
    "optimization.dspy_run_retired": (
        "Skynet now optimizes repositories only. DSPy program runs can no longer be started, resumed, cloned, "
        "served or scheduled. Start a new repository optimization instead."
    ),
    "artifacts.not_found": "This artifact does not exist or is not yours.",
    "artifacts.forbidden": "You don't have permission to perform this action on this UI.",
    "artifacts.share.cannot_grant_self": "You cannot invite yourself to a UI you already own.",
    "artifacts.share.cannot_modify_self": "You cannot change or remove your own access.",
    "artifacts.share.member_not_found": "No member grant for '{username}' on this UI.",
    "artifacts.share.not_found": "Shared UI not found or the link was revoked.",
    "artifacts.content_too_large": "The artifact content is above the 1 MB limit.",
    "artifacts.text_unstorable": "The text holds a character that cannot be stored.",
    "artifacts.update.no_match": "The text to replace is not in the artifact.",
    "artifacts.update.multiple_matches": (
        "The text to replace occurs {count} times in the artifact. Give a longer, unique text."
    ),
    "artifacts.bridge.no_dataset": (
        "This artifact has no dataset. Choose a dataset in the chat, then use the artifact again."
    ),
    "artifacts.bridge.busy": "The dataset is busy with another change. Try again.",
    "artifacts.bridge.too_many_columns": "The change adds too many new columns. The limit is {max}.",
    "artifacts.bridge.conflict": "Row {row_id} changed after the artifact read it. Read it again, then retry.",
    "artifacts.bridge.storage_key_too_large": "The storage value is above the limit for one key.",
    "artifacts.bridge.storage_full": "The artifact storage is full.",
    "artifacts.bridge.model_unavailable": "Model calls are not available on this server.",
    "artifacts.bridge.budget_needed": (
        "This artifact has no budget. Set a cap in the chat, then use the artifact again."
    ),
    "artifacts.bridge.cap_reached": (
        "This artifact spent {spent_cents} cents of its {cap_cents}-cent cap. "
        "Raise the cap in the chat, then use the artifact again."
    ),
    "artifacts.bridge.model_unpriced": "This model has no price, so the artifact cannot call it.",
    "artifacts.bridge.model_failed": "The model call failed. Try again.",
    "artifacts.bridge.model_pending": "The cost of an earlier model call is not settled yet. Try again in a moment.",
    "artifacts.bridge.model_refused": "The model provider refused the call.",
    "artifacts.bridge.connector_grant_needed": (
        "Allow this artifact to use {connector_name} in the chat, then use the artifact again."
    ),
    "artifacts.bridge.connector_bad_args": "The arguments do not fit the {tool} tool.",
    "artifacts.jobs.not_found": "The job does not exist.",
    "artifacts.jobs.max_runtime": "A job can run for {max} seconds at most.",
    "artifacts.jobs.bad_request": "A script job needs a command. An agent job needs a prompt and a model.",
    "artifacts.jobs.bad_files": "The job files are not valid. Use relative paths and text content.",
    "artifacts.jobs.limit_artifact": "This artifact already has {max} active jobs. Stop one, or wait for one to end.",
    "artifacts.jobs.limit_user": "You already have {max} active jobs. Stop one, or wait for one to end.",
    "artifacts.jobs.not_messageable": "Only a running agent job can get messages.",
    "artifacts.jobs.token_invalid": "The job token is not valid, or the job ended.",
    "artifacts.jobs.token_scope": "The job token is for a different artifact.",
    "artifacts.runtime.not_app": "This artifact is not an app.",
    "artifacts.runtime.invalid_manifest": "The app manifest is not valid: {reason}",
    "artifacts.runtime.budget_needed": "This app has no budget. Set a cap, then open the app again.",
    "artifacts.runtime.cap_reached": (
        "This app spent {spent_cents} cents of its {cap_cents}-cent cap. Raise the cap in the chat, then open the app again."
    ),
    "artifacts.runtime.unavailable": "The app is not available now. Try again.",
    "artifacts.runtime.ticket": "The app link expired. Open the app again.",
    "artifacts.runtime.build_failed": "The app build failed. Send the log to the agent to fix it.",
    "artifacts.runtime.image_build_failed": "The app image build failed. Send the log to the agent to fix it.",
    "artifacts.runtime.image_unsupported": "This server cannot build a custom image for the app.",
    "artifacts.runtime.network_unsupported": "This server cannot give the app network access.",
}


def t_en(key: str, /, **params: object) -> str:
    """Render an English template by stable semantic key.

    Mirrors the ``str.format`` contract of :func:`core.i18n.t` so a caller can
    swap one for the other without touching params. Returns the key itself when
    no template exists, surfacing drift as an obvious development artifact.

    Args:
        key: Catalog identifier for the message template.
        **params: Optional placeholder values substituted via ``str.format``.

    Returns:
        The rendered English string (or ``key`` when no template exists).
    """
    template = ENGLISH_MESSAGES.get(key, key)
    if not params:
        return template
    try:
        return template.format(**params)
    except (KeyError, IndexError, ValueError):
        return template
