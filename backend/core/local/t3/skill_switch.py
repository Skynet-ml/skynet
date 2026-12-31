"""The skills switch of the settings page, for the agents that Skynet runs itself.

The engine keeps the names that are off and hides them from its own agents. The other readers of the
skill folders ask here, so one switch counts for every chat on this Mac.
"""

import logging
from collections.abc import Iterable

from ...service_gateway.agents.skills import Skill
from .client import T3EngineError
from .engine import get_engine

logger = logging.getLogger(__name__)


async def switched_on(skills: Iterable[Skill]) -> list[Skill]:
    """Leave out the skills that the user switched off.

    Args:
        skills: The skills that the folders have.

    Returns:
        The other skills, in the same order. All of them while the engine does not answer: a chat
        that needs no engine must not wait for it.
    """
    found = list(skills)
    if not found:
        return found
    try:
        names = await get_engine().client().call("skills", "disabled")
    except T3EngineError as error:
        logger.debug("The skills switch could not be read: %s", error.code)
        return found
    off = {name.casefold() for name in names}
    return [skill for skill in found if skill.name.casefold() not in off]
