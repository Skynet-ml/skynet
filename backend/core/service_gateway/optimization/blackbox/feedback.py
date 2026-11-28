"""Stream what an engine learns — each scorer call and each scored version — as trajectory events.

The candidate tree drawer shows the scorer's feedback text through
:data:`PROGRESS_MINIBATCH` events and every accepted version through
:data:`PROGRESS_CANDIDATE` events. This module puts the scorer's side info
and the engine's own versions on the wire in those shapes, while the run is
still going.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from ....constants import PROGRESS_CANDIDATE, PROGRESS_CASE_SCORED, PROGRESS_MINIBATCH
from ..trajectory import (
    MINIBATCH_FEEDBACK_CHAR_CAP,
    MINIBATCH_IMAGES_BYTE_CAP,
    CandidateEvent,
    current_proposal_iteration,
)
from .protocol import METRIC_ERROR, RUN_FAILED_STATUS, SCORE_DIRECTION_KEY, STATUS_KEY, Candidate, SideInfo
from .repo_constraints import MINIMIZE
from .runner import side_info_json_default

logger = logging.getLogger(__name__)

# Scorers that follow the documented contract put their prose under this key.
FEEDBACK_KEY = "feedback"
# Named scores, ``{name: {"score", "feedback"}}``, live under this key.
SCORES_KEY = "scores"
# A feedback event keeps at most this many named scores, each name cut to this length,
# so a scorer's huge ``scores`` map cannot blow up every case's event (SKY-1022).
NAMED_SCORES_MAX = 64
SCORE_NAME_CHAR_CAP = 200
# A crashed metric or a failed ``[run]`` entry reports its text under this key.
ERROR_KEY = "error"
# The feedback event carries these statuses as a field; other values stay text.
EVENT_STATUSES = (METRIC_ERROR, RUN_FAILED_STATUS)
# GEPA reads ``scores`` as plain numbers for its objective frontier, so the
# named scores' feedback travels to its reflection under this key instead.
SCORE_FEEDBACK_KEY = "Feedback per score"
# Part name a text-only version travels under in candidate events; the
# frontend keys renders and diffs off it (BLACKBOX_STR_CANDIDATE_KEY).
STR_CANDIDATE_KEY = "current_candidate"
# GEPA's frontier treats every named score as higher-is-better, so a ``[metric.scores]`` minimize
# score reaches it negated; this key lists those names so its reflection can read them raw (SKY-775).
LOWER_IS_BETTER_KEY = "Lower is better"


def is_data_image(value: Any) -> bool:
    """Tell whether a side-info value is an inline image.

    Both the raw ``data:image/…`` URL a scorer returns and the ``Image`` the
    sandbox scorer revives it into for the reflection model count; the
    latter would otherwise be JSON-dumped back into a data URL.

    Args:
        value: Any side-info value.

    Returns:
        Whether it is an inline image.
    """
    if isinstance(value, str):
        return value.startswith("data:image/")
    return callable(getattr(value, "to_openai_content_part", None))


def image_src(value: Any) -> str:
    """Return the data URL behind an inline image, raw or revived.

    Args:
        value: A value :func:`is_data_image` accepted.

    Returns:
        Its ``data:image/…`` URL.
    """
    if isinstance(value, str):
        return value
    return value.to_openai_content_part()["image_url"]["url"]


def scorer_feedback_images(side_info: SideInfo) -> tuple[list[dict[str, str]], int]:
    """Collect the renders a scorer attached, whole, in side-info order.

    Renders travel next to the capped feedback text rather than inside it,
    so a PNG never gets cut mid-base64. A byte budget still bounds one
    event: the first renders are kept, the ones past it are counted.

    Args:
        side_info: What the scorer returned next to the score.

    Returns:
        The kept ``{"key", "src"}`` renders and how many did not fit.
    """
    images: list[dict[str, str]] = []
    dropped = 0
    used = 0
    for key, value in side_info.items():
        if isinstance(value, list):
            entries = [(f"{key}[{index}]", item) for index, item in enumerate(value)]
        else:
            entries = [(key, value)]
        for name, item in entries:
            if not is_data_image(item):
                continue
            src = image_src(item)
            if used + len(src) > MINIBATCH_IMAGES_BYTE_CAP:
                dropped += 1
                continue
            used += len(src)
            images.append({"key": name, "src": src})
    return images, dropped


def without_images(side_info: dict[str, Any]) -> dict[str, Any]:
    """Return ``side_info`` with its inline images (top-level or in lists) removed.

    Args:
        side_info: JSON-safe side info.

    Returns:
        The same mapping minus every data-URL image.
    """
    stripped: dict[str, Any] = {}
    for key, value in side_info.items():
        if is_data_image(value):
            continue
        if isinstance(value, list):
            value = [item for item in value if not is_data_image(item)]
        stripped[key] = value
    return stripped


def scorer_feedback_text(side_info: SideInfo) -> str:
    """Flatten the scorer's non-image side info into one feedback text.

    A ``feedback`` string leads verbatim; every other entry becomes a
    ``key: value`` line with non-strings JSON-encoded, so ad-hoc
    diagnostics reach the tree too. The contract keys ``scores`` and
    ``error``, and a ``status`` in :data:`EVENT_STATUSES`, travel as their
    own event fields instead; any other ``status`` stays a text line.

    Args:
        side_info: What the scorer returned next to the score.

    Returns:
        The feedback text, capped at :data:`MINIBATCH_FEEDBACK_CHAR_CAP`;
        empty when the scorer said nothing beyond images and contract fields.
    """
    notes = without_images(side_info)
    lines: list[str] = []
    feedback = notes.pop(FEEDBACK_KEY, None)
    if feedback is not None:
        lines.append(feedback if isinstance(feedback, str) else _dump(feedback))
    for key in (SCORES_KEY, ERROR_KEY):
        notes.pop(key, None)
    if notes.get(STATUS_KEY) in EVENT_STATUSES:
        notes.pop(STATUS_KEY)
    for key, value in notes.items():
        if value is None or (isinstance(value, (list, dict)) and not value):
            continue
        lines.append(f"{key}: {value if isinstance(value, str) else _dump(value)}")
    return "\n".join(line for line in lines if line.strip())[:MINIBATCH_FEEDBACK_CHAR_CAP]


def named_scores(side_info: SideInfo) -> dict[str, dict[str, Any]]:
    """Read the named scores a scorer returned, tolerating older plain-number shapes.

    Args:
        side_info: What the scorer returned next to the score.

    Returns:
        ``{name: {"score": float, "feedback": str}}``, plus ``"direction": "minimize"`` on a
        ``[metric.scores]`` minimize score; empty when there are none. Scores stay raw.
    """
    raw = side_info.get(SCORES_KEY)
    if not isinstance(raw, dict):
        return {}
    named: dict[str, dict[str, Any]] = {}
    for name, entry in raw.items():
        if isinstance(entry, dict) and isinstance(entry.get("score"), int | float):
            named[str(name)] = {"score": float(entry["score"]), "feedback": str(entry.get("feedback") or "")}
            if entry.get(SCORE_DIRECTION_KEY) == MINIMIZE:
                named[str(name)][SCORE_DIRECTION_KEY] = MINIMIZE
        elif isinstance(entry, int | float) and not isinstance(entry, bool):
            named[str(name)] = {"score": float(entry), "feedback": ""}
    return named


def gepa_side_info(side_info: SideInfo) -> SideInfo:
    """Shape side info for GEPA: numeric named scores for its frontier, their feedback for its reflection.

    Args:
        side_info: What the scorer returned next to the score.

    Returns:
        A copy whose ``scores`` maps each name to its number, with each
        named score's feedback under :data:`SCORE_FEEDBACK_KEY`. A minimize
        score's number is negated, so GEPA's frontier keeps its lowest value,
        and its name is listed under :data:`LOWER_IS_BETTER_KEY`.
    """
    named = named_scores(side_info)
    if not named:
        return side_info
    lower = [name for name, entry in named.items() if entry.get(SCORE_DIRECTION_KEY) == MINIMIZE]
    shaped = {
        **side_info,
        SCORES_KEY: {name: -entry["score"] if name in lower else entry["score"] for name, entry in named.items()},
    }
    shaped[SCORE_FEEDBACK_KEY] = {name: entry["feedback"] for name, entry in named.items() if entry["feedback"]}
    if lower:
        shaped[LOWER_IS_BETTER_KEY] = lower
    return shaped


def _dump(value: Any) -> str:
    """JSON-encode a side-info value for display.

    Args:
        value: Any JSON-safe (or image-bearing) side-info value.

    Returns:
        Its compact JSON form.
    """
    return json.dumps(value, ensure_ascii=False, default=side_info_json_default)


def emit_scorer_feedback(
    progress_callback: Callable[[str, dict[str, Any]], None] | None,
    *,
    example_id: str,
    score: float | None,
    side_info: SideInfo,
    iteration: int | None = None,
    candidate_id: str | None = None,
) -> None:
    """Forward one scorer call as a mini-batch feedback event, if it said anything.

    The event carries the proposal iteration the call belongs to, so the
    drawer can show a candidate the feedback that led to it. Renders ride
    along whole under ``images``. The scorer contract travels as fields:
    named scores under ``scores``, a ``metric_error`` or ``run_failed``
    status under ``status`` and a crash's text under ``error``; each key
    is left out when absent. Every text field is capped at
    :data:`MINIBATCH_FEEDBACK_CHAR_CAP`. Only the first :data:`NAMED_SCORES_MAX`
    named scores travel, each name cut to :data:`SCORE_NAME_CHAR_CAP`;
    ``scores_dropped`` counts the rest when there are any.

    Args:
        progress_callback: The lane's progress sink, if any.
        example_id: Display id of the case the scorer graded (``"?"`` when none).
        score: The score the scorer returned, ``None`` after a metric error.
        side_info: What the scorer returned next to the score.
        iteration: The version the call scores. Engines that score from
            worker threads pass it explicitly; unset, it is read from the
            proposal-iteration context GEPA maintains on the calling thread.
        candidate_id: The version the call scores, for engines that have no
            proposal iterations and so tie a note to its version by id.
    """
    if progress_callback is None:
        return
    feedback = scorer_feedback_text(side_info)
    images, images_dropped = scorer_feedback_images(side_info)
    named = list(named_scores(side_info).items())
    scores = {
        name[:SCORE_NAME_CHAR_CAP]: {**entry, "feedback": entry["feedback"][:MINIBATCH_FEEDBACK_CHAR_CAP]}
        for name, entry in named[:NAMED_SCORES_MAX]
    }
    # Two names that share their first SCORE_NAME_CHAR_CAP characters keep one entry.
    scores_dropped = len(named) - len(scores)
    status = side_info.get(STATUS_KEY)
    contract: dict[str, Any] = {
        **({SCORES_KEY: scores} if scores else {}),
        **({"scores_dropped": scores_dropped} if scores_dropped else {}),
        **({STATUS_KEY: status} if status in EVENT_STATUSES else {}),
        **({ERROR_KEY: str(side_info[ERROR_KEY])[:MINIBATCH_FEEDBACK_CHAR_CAP]} if side_info.get(ERROR_KEY) else {}),
    }
    if not feedback and not images and not contract:
        return
    if iteration is None:
        iteration = current_proposal_iteration()
    try:
        progress_callback(
            PROGRESS_MINIBATCH,
            {
                "example_id": example_id,
                "score": score,
                "feedback": feedback,
                **contract,
                "iteration": iteration,
                "images": images,
                "images_dropped": images_dropped,
                **({"candidate_id": candidate_id} if candidate_id is not None else {}),
            },
        )
    except Exception:
        logger.exception("progress_callback raised for scorer feedback (example=%s)", example_id)


def emit_case_scored(
    progress_callback: Callable[[str, dict[str, Any]], None] | None,
    *,
    trial: int,
    example_id: str,
    score: float,
    total: int,
) -> None:
    """Announce one scored case of a version that is scored on every case.

    Feedback events fire only when the scorer had something to say, so an
    engine that sweeps every case per version sends this alongside: the run
    view fills the version in case by case while the rest are still running.

    Args:
        progress_callback: The job's progress sink, if any.
        trial: Index of the version in the engine's history.
        example_id: Display id of the case.
        score: The score the scorer returned.
        total: How many cases the version is scored on.
    """
    if progress_callback is None:
        return
    try:
        progress_callback(
            PROGRESS_CASE_SCORED, {"trial": trial, "example_id": example_id, "score": score, "total": total}
        )
    except Exception:
        logger.exception("progress_callback raised for a scored case (trial=%s, example=%s)", trial, example_id)


def candidate_parts(candidate: Candidate) -> dict[str, str]:
    """Give a version the ``{part: text}`` shape candidate events carry.

    Args:
        candidate: Text or named parts.

    Returns:
        The parts, a text version under :data:`STR_CANDIDATE_KEY`.
    """
    if isinstance(candidate, str):
        return {STR_CANDIDATE_KEY: candidate}
    return dict(candidate)


def emit_candidate(
    progress_callback: Callable[[str, dict[str, Any]], None] | None,
    *,
    candidate_id: str,
    parent_id: str | None,
    generation: int,
    score: float | None,
    per_example: list[tuple[str, float]],
    candidate: Candidate,
    discovered_at_evals: int,
    iteration: int | None,
) -> None:
    """Announce a fully scored version as a node of the candidate tree.

    Emit each id once: the frontend keeps the first event per id.

    Args:
        progress_callback: The lane's progress sink, if any.
        candidate_id: The version's id within the lane.
        parent_id: The version it was proposed from; ``None`` for the first.
        generation: Depth in the tree — the parent's plus one, 0 for the first.
        score: Its mean score, or ``None`` for a version with a crashed case.
        per_example: ``(case id, score)`` per case scored.
        candidate: The version's text or parts.
        discovered_at_evals: Scorer runs the lane had spent when it was scored.
        iteration: The loop iteration that produced it; pairs the version
            with the scorer feedback emitted under the same value.
    """
    if progress_callback is None:
        return
    event = CandidateEvent(
        id=candidate_id,
        parent_id=parent_id,
        parents_extra=(),
        generation=generation,
        score=score,
        per_example=tuple(per_example),
        prompt=candidate_parts(candidate),
        discovered_at_evals=discovered_at_evals,
        iteration=iteration,
    )
    try:
        progress_callback(PROGRESS_CANDIDATE, event.to_metrics())
    except Exception:
        logger.exception("progress_callback raised for candidate %s", candidate_id)
