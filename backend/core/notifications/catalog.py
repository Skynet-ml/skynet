"""The notification event types, the channels, and the default routing grid.

A leaf module (no imports from the rest of the package) so preferences,
routing, channels and the API can all share one definition.
"""

from __future__ import annotations

from typing import Final

INBOX: Final = "inbox"
EMAIL: Final = "email"
CHROME: Final = "chrome"
SLACK: Final = "slack"
IOS: Final = "ios"
MACOS: Final = "macos"

CHANNELS: Final[tuple[str, ...]] = (INBOX, EMAIL, CHROME, SLACK, IOS)
# The channels that send outside the app; the inbox row is written by ``notify`` itself.
DELIVERY_CHANNELS: Final[tuple[str, ...]] = (EMAIL, CHROME, SLACK, IOS)
# Channels only the Mac app (local mode) has. Hosted grids, routing and API
# answers never contain them, so hosted behavior stays exactly as it was.
LOCAL_CHANNELS: Final[tuple[str, ...]] = (MACOS,)

BUDGET_NEAR: Final = "budget_near"
FAILED: Final = "failed"
FINISHED: Final = "finished"
NEW_BEST: Final = "new_best"
STUCK: Final = "stuck"
SHARED: Final = "shared"
APPROVAL_NEEDED: Final = "approval_needed"
QUESTION: Final = "question"
ANSWER_READY: Final = "answer_ready"
PRODUCT_NEWS: Final = "product_news"
PHONE_PAIRED: Final = "phone_paired"

EVENT_TYPES: Final[tuple[str, ...]] = (
    BUDGET_NEAR,
    FAILED,
    FINISHED,
    NEW_BEST,
    STUCK,
    SHARED,
    APPROVAL_NEEDED,
    QUESTION,
    ANSWER_READY,
    PRODUCT_NEWS,
    PHONE_PAIRED,
)

# What a chat sends; :func:`core.notifications.dispatch.notify_chat` is their only sender. Their text is fixed.
CHAT_EVENTS: Final[frozenset[str]] = frozenset({APPROVAL_NEEDED, QUESTION, ANSWER_READY})
# The app path of a chat, before its id.
CHAT_PATH: Final = "/chat?chat="
# The inbox's Focused tab: what the user has to act on or wants to know at once.
FOCUSED_EVENTS: Final[frozenset[str]] = frozenset({BUDGET_NEAR, FAILED, FINISHED, PHONE_PAIRED}) | CHAT_EVENTS
# Urgent events skip the hold and go out at once on every enabled channel. An approval waits only 15 minutes.
URGENT_EVENTS: Final[frozenset[str]] = frozenset({BUDGET_NEAR, APPROVAL_NEEDED})
# Events that only ever land in the inbox, whatever the grid says.
INBOX_ONLY_EVENTS: Final[frozenset[str]] = frozenset({PRODUCT_NEWS})
# Security notices. They always land in the inbox and have no grid row, so no preference can hide them.
# The caller sends the security email itself.
SECURITY_EVENTS: Final[frozenset[str]] = frozenset({PHONE_PAIRED})
# The closed list of the events that a phone may get, with the message prefix of their
# fixed texts: ``.headline`` (with ``{title}`` for a name), ``.status`` without a name, and
# ``.button`` without a score. A chat event always shows ``.status`` over ``.headline``.
# A message must not hold a prompt, an answer or a chat title.
PUSH_TEXTS: Final[dict[str, str]] = {
    event: f"email.event.{event}"
    for event in (
        BUDGET_NEAR,
        FAILED,
        FINISHED,
        NEW_BEST,
        STUCK,
        SHARED,
        APPROVAL_NEEDED,
        QUESTION,
        ANSWER_READY,
    )
}

# What a chat on the user's own computer tells a phone (SKY-1738). These events have no row in the
# grid: ``notify_computer`` reads the switches of the chat events. Each has one fixed sentence with
# ``{computer}``, the name that the person gave to the computer.
COMPUTER_NEEDS_YOU: Final = "computer_needs_you"
COMPUTER_DONE: Final = "computer_done"
COMPUTER_FAILED: Final = "computer_failed"
COMPUTER_MORE: Final = "computer_more"
COMPUTER_PUSH_TEXTS: Final[dict[str, str]] = {
    COMPUTER_NEEDS_YOU: "notifier.computer.needs_you",
    COMPUTER_DONE: "notifier.computer.done",
    COMPUTER_FAILED: "notifier.computer.failed",
    COMPUTER_MORE: "notifier.computer.more",
}


def _row(inbox: bool, email: bool, chrome: bool, slack: bool, ios: bool) -> dict[str, bool]:
    """Build one event's channel switches.

    Args:
        inbox: Whether the event shows in the inbox.
        email: Whether it is emailed.
        chrome: Whether it is pushed to the browser.
        slack: Whether it is posted to Slack.
        ios: Whether it is pushed to the iPhone app.

    Returns:
        The channel -> enabled mapping.
    """
    return {INBOX: inbox, EMAIL: email, CHROME: chrome, SLACK: slack, IOS: ios}


# Finished and failed push to Chrome by default: there is no run-start opt-in,
# and a push only reaches browsers the user subscribed in Settings. A stored
# grid always overrides these cells, so a saved opt-out stays off. The iPhone
# follows Chrome: only a phone that the user signed in and allowed gets a push.
DEFAULT_GRID: Final[dict[str, dict[str, bool]]] = {
    BUDGET_NEAR: _row(True, True, True, False, True),
    FAILED: _row(True, True, True, False, True),
    FINISHED: _row(True, True, True, False, True),
    NEW_BEST: _row(True, False, False, False, False),
    STUCK: _row(True, False, False, False, False),
    SHARED: _row(True, False, False, False, False),
    APPROVAL_NEEDED: _row(True, False, True, False, True),
    QUESTION: _row(True, False, True, False, True),
    ANSWER_READY: _row(True, False, True, False, True),
    PRODUCT_NEWS: _row(True, False, False, False, False),
}

# A local-mode channel's default cells: the same events Chrome push gets by default.
LOCAL_DEFAULT_CELLS: Final[dict[str, dict[str, bool]]] = {
    event: {MACOS: row[CHROME]} for event, row in DEFAULT_GRID.items()
}

DEFAULT_HOLD_MINUTES: Final = 10
MIN_HOLD_MINUTES: Final = 0
MAX_HOLD_MINUTES: Final = 1440
DEFAULT_HELD_CHANNELS: Final[tuple[str, ...]] = (EMAIL,)
