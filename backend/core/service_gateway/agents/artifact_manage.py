"""The chat tool that deletes many of the user's artifacts at the same time.

``delete_artifacts`` runs one delete for each id on its own thread, all at the
same time, and reports each id's result. A single delete uses the
``delete_artifact`` route. Both delete for good, so the approval gate treats
them as destructive: Ask and Auto-review ask, and Yolo runs them.
"""

from __future__ import annotations

import asyncio
from typing import Any

import dspy

from ...storage.artifacts import ArtifactNotFoundError, ArtifactStore

DELETE_ARTIFACTS_TOOL = "delete_artifacts"
# One call stays small enough for the user to check in one approval prompt.
MAX_BATCH_DELETE = 50


def delete_artifacts_tool(store: ArtifactStore, username: str) -> dspy.Tool:
    """Build the batch delete tool for one user.

    Args:
        store: The artifact store.
        username: The chat's user; only this user's artifacts are deleted.

    Returns:
        The tool, unwrapped.
    """

    def delete_one(artifact_id: str) -> dict[str, str]:
        """Delete one artifact of the user.

        Args:
            artifact_id: The artifact.

        Returns:
            The id and ``deleted`` or ``not_found``.
        """
        try:
            store.delete(username, artifact_id)
        except ArtifactNotFoundError:
            return {"id": artifact_id, "status": "not_found"}
        return {"id": artifact_id, "status": "deleted"}

    async def delete_artifacts(artifact_ids: list[str]) -> Any:
        """Delete many artifacts at the same time.

        Args:
            artifact_ids: The artifacts.

        Returns:
            One result for each distinct id, in the order given, or what to fix.
        """
        ids = list(dict.fromkeys(str(item).strip() for item in artifact_ids if str(item).strip()))
        if not ids:
            return "Error: nothing deleted. Give at least one artifact id."
        if len(ids) > MAX_BATCH_DELETE:
            return f"Error: nothing deleted. Give at most {MAX_BATCH_DELETE} ids in one call."
        return list(await asyncio.gather(*(asyncio.to_thread(delete_one, item) for item in ids)))

    return dspy.Tool(
        delete_artifacts,
        name=DELETE_ARTIFACTS_TOOL,
        desc=(
            "Delete many of the user's artifacts at the same time, each with all its versions and jobs. "
            f"At most {MAX_BATCH_DELETE} ids. Returns one {{id, status}} for each id: 'deleted' or 'not_found'. "
            "A delete cannot be undone."
        ),
        arg_desc={"artifact_ids": "The artifact ids, as list_artifacts shows them."},
    )
