"""The one contract a worker and its sandbox image share.

This module imports nothing, so the worker can read the image's own copy with a
bare ``python3 -c`` before it sends the image a request it might not understand.
"""

# The request and event shapes the worker and its sandbox exchange. The image
# carries the optimizer itself, so this is the only contract the two share; bump
# it whenever either shape changes, even by an added field: the image silently
# drops a field its models do not know (``test_sandbox_protocol`` pins the shapes).
SANDBOX_PROTOCOL = 45

# Only the current protocol is readable: every older image must be rebuilt. The
# notes below record what each older protocol added. Protocol 13 added
# ``conversation_id``, which the submit route clears before it stores the run.
# Protocol 14 added ``target.repo.draft_files`` and ``draft_base``: the parent
# writes the drafts into the staged tree and removes both fields before the
# guest request, for a run and for serving, so an older image never sees them.
# Protocol 15 (SKY-691) moves the stop score from ``budget.stop_at_score`` to the
# staged snapshot's ``outcome``. An image before 15 reads only the budget key,
# which a run stored before protocol 15 still carries.
# Protocol 16 (SKY-692) does not change the request shape. The image at 16
# writes the run end verdict of the ``[outcome]`` target and minimums into the
# result details. An image at 15 stops at the target but reports no verdict, so
# the worker refuses every image before 16 for a run whose snapshot ``outcome``
# sets a target or a minimum.
# Protocol 17 added ``target.repo.contract_source`` (SKY-693). Only the worker
# reads it, and an older image's models ignore a field they do not know, so an
# older image runs the request the same way.
# Protocol 18 (SKY-753) added a proposer flag for a CLI that local mode picked
# (SKY-1219 removed it), and the image runs the
# contract file's ``[proposer] entry`` and ``setup``. An older image ignores the
# staged snapshot's ``file_proposer`` and runs the entry as a plain custom
# command: it skips ``setup`` and ``ASCENT_TASK``. The worker refuses every image before 18 for
# a run with a file proposer.
# Protocol 19 (SKY-738) added ``scorer.command_metric`` and runs the contract
# file's ``[metric] entry``. A run with the default entry reads the same on an
# older image. A command entry sends no metric code, and an older image refuses
# that request at validation with an unclear error, so the worker refuses every
# image before 19 for a run with ``scorer.command_metric``.
# Protocol 20 (SKY-750) does not change the request shape. The image at 20
# reads the staged snapshot's ``outcome.direction`` and negates a minimize
# run's scores for the engines. An older image ignores the key and maximizes,
# so the worker refuses every image before 20 for a minimize run.
# Protocol 21 (SKY-775) does not change the request shape. The image at 21
# reads the staged snapshot's ``outcome.scores`` (``[metric.scores]``), judges
# a minimize named score's ``[outcome.require]`` limit as a maximum, and writes
# the verdict as ``requirements_passed`` and ``failed_requirements``. An older
# image judges every limit as a minimum and writes the old verdict keys, so the
# worker refuses every image before 21 for a run with an ``[outcome.require]``
# limit or a minimize named score.
# Protocol 22 (SKY-776) does not change the request shape. It renames the model
# variables of every box to ``ASCENT_MODEL_URL``, ``ASCENT_MODEL`` and
# ``ASCENT_MODEL_KEY``, and the task file variable to ``ASCENT_TASK``, with no
# transition period. A worker and an image with different names must never run
# together, so the worker reads no image before 22 (until 22, it read 12-21).
# The probe refuses every image before 22, so the worker sends no older protocol number.
# Protocol 23 (SKY-990) added ``target.repo.provider = "local"`` and
# ``target.repo.path``: a folder on this computer as the run's source. An image
# at 22 refuses the ``local`` provider when it validates the request, so the
# worker reads no image before 23.
# Protocol 24 (SKY-997) added ``target.repo.draft_deleted``: the folder files
# the setup agent's shell deleted. The new field changed the request shape.
# Staging removes the files from the staged tree and removes
# ``draft_deleted`` before the image gets the request, so an older image never
# sees it.
# Protocol 25 (SKY-1032) makes ``budget.max_scorer_runs`` and
# ``proposer.max_tool_calls`` optional: a run may set only a dollar cap, and no
# tool-call cap is the default. An image before 25 refuses a null cap at
# validation, so the worker reads no image before 25.
# Protocol 26 (SKY-1034) removes ``proposer.max_tool_calls``,
# ``proposer.max_no_eval_seconds`` and ``deadline_seconds`` from the request,
# and ``tool_cap_reached`` from the ShinkaEvolve editor reply. The request
# shape changed, and an image at 25 holds the engine code from before the
# removal, so the worker reads no image before 26.
# Protocol 27 (SKY-1035) added ``plan_shares``: a This Mac run's shares of the
# CLI plans' weekly limits. Only the submit route and the host CLI dispatch
# read it, and an image's models ignore a field they do not know, so an image
# at 26 runs the request the same way and stays readable.
# Protocol 28 (SKY-1060) added ``source_dataset_id``: a library dataset that a
# repository run takes by reference. The submit route loads its rows into
# ``cases`` and clears the field before it stores the run, so no image reads
# it, and an image at 26 or 27 runs the request the same way and stays readable.
# Protocol 29 (SKY-961) added ``provider_routing`` to each model config:
# OpenRouter's provider routing for that model. Only the worker's model gateway
# reads it and adds it to the upstream call, and an image's models ignore a
# field they do not know, so an image at 26 to 28 runs the request the same way
# and stays readable.
# Protocol 30 (SKY-1090) makes Pi the default ``proposer.harness`` and runs
# each candidate write as one harness step. Pi's launch files now live under
# ``APP_HARNESS_DIR``, which an image before 30 does not set, so the worker
# reads no image before 30.
# Protocol 31 (SKY-1113) removes the ShinkaEvolve patch settings
# ``patch_diff``, ``patch_full``, ``patch_cross`` and ``max_patch_attempts``.
# An image at 30 still carries the old settings model and patch mix, so the
# worker reads no image before 31.
# Protocol 32 (SKY-1121) removes the ShinkaEvolve ``editor`` setting. An image
# at 31 still carries the old settings model with ``editor``, so the worker
# reads no image before 32.
# Protocol 33 (SKY-1144) removes ``plan_shares``. A request without it
# validates on an image at 32, whose field defaults to no share and which no
# image reads, so an image at 32 runs the request the same way and stays
# readable.
# Protocol 34 (SKY-1145) adds ``antigravity`` to each model config's
# ``cli_provider`` and to the proposer's CLI field (SKY-1219 removed that field).
# An image at 33 refuses
# that value at validation, so the worker reads no image before 34.
# Protocol 35 changes the ``is_private`` default from False to True. No image
# reads ``is_private``, so an image at 34 would run the request the same way.
# The worker still reads only the current protocol, so it reads no image
# before 35.
# Protocol 36 (SKY-1196) added ``split``: the run's train, validation and test
# fractions. An image at 35 ignores it and splits every run 70/15/15, so the
# worker reads no image before 36.
# Protocol 37 (SKY-1208) removed the ``subscription`` token source and the model
# ``cli_provider``. An image at 36 still accepts them, so the worker reads no
# image before 37.
# Protocol 38 (SKY-1217) added ``subscription_cli`` to each model config and to
# the proposer, and ``task_subscription_cli`` to the request: a Mac app run's
# CLI login. An image at 37 silently drops the fields, so the worker reads no
# image before 38.
# Protocol 39 (SKY-1218) added the ``claude_code`` harness and the ``claude`` and
# ``codex`` values of ``subscription_cli``. An image at 38 refuses them, so the
# worker reads no image before 39.
# Protocol 40 (SKY-1219) removes the proposer's host CLI fields and refuses an
# unknown proposer field. An image at 39 would run the request the same way, but
# the worker reads only the current protocol, so it reads no image before 40.
# Protocol 41 (SKY-1247) removes ``subscription_cli`` from each model config and
# ``task_subscription_cli`` from the request: only the proposer uses a CLI.
# An image at 40 would still accept a task model on a subscription, so the worker
# reads no image before 41.
# Protocol 42 (SKY-1236) does not change the request shape. It adds
# ``connectors`` to the proposer's ``_skynet_mcp_route``: the account's MCP
# connectors that the guest writes into the harness's MCP config. An image at 41
# ignores the field and the run gets no connectors, so the worker reads no image
# before 42.
# Protocol 43 (SKY-1190) adds the proposer's ``subscription_model``, the CLI's own
# ``--model``. An image at 42 refuses the unknown field (extra=forbid), so the
# worker reads no image before 43.
# Protocol 44 (SKY-1322) removes ``bitbucket`` from ``target.repo.provider``.
# The worker sends no Bitbucket run, but an image at 43 still accepts one, so the
# worker reads no image before 44.
# Protocol 45 runs the proposer's CLI on the user's Mac: it adds the
# ``local_cli`` harness, ``subscription_effort``, ``cli_setup`` and
# ``metric_model``, and widens ``subscription_cli`` to every chat provider. An
# image at 44 refuses the new proposer fields, so the worker reads no image
# before 45.
READABLE_PROTOCOLS = frozenset({SANDBOX_PROTOCOL})

# The first protocol whose image writes the run end verdict of ``[outcome]``.
# A later bump that keeps the verdict must not refuse the images at this one.
OUTCOME_VERDICT_PROTOCOL = 16

# The first protocol whose image runs the contract file's ``[proposer] entry``.
FILE_PROPOSER_PROTOCOL = 18

# The first protocol whose image reads ``scorer.command_metric``.
COMMAND_METRIC_PROTOCOL = 19

# The first protocol whose image obeys ``[metric] direction = "minimize"``.
DIRECTION_PROTOCOL = 20

# The first protocol whose image obeys ``[metric.scores]``.
SCORE_DIRECTION_PROTOCOL = 21
