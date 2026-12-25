"""Turn an MCP server's elicitation into questions for the user, and the answers into its result.

Claude Code and Codex both pass on MCP elicitations. A form shows its fields as questions. A form
with no fields and a link show one question that the user accepts or declines.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any
from urllib.parse import urlsplit

from core.local.chat_providers.acp import InputForm, elicitation_form
from core.local.chat_providers.base import InputQuestion

# The answer id of the card's own buttons; its value is ``accept`` or ``decline``.
ACTION = "$action"
# MCP keeps ``decline`` for a user who said no. Nobody said no when no answer came.
CANCEL: dict[str, Any] = {"action": "cancel"}


def _first(request: dict[str, Any], *keys: str) -> Any:
    """Return the first of some keys that has a value.

    Args:
        request: The CLI's request.
        *keys: The names that the CLIs use for one field.

    Returns:
        The value, or ``None``.
    """
    return next((request[key] for key in keys if request.get(key)), None)


def _web_link(value: Any) -> str:
    """Return a link that is safe to show with an open button.

    Args:
        value: The server's ``url``.

    Returns:
        The link, or an empty string when it is no plain http or https address.
    """
    link = value.strip() if isinstance(value, str) else ""
    if not link.isprintable() or any(char.isspace() for char in link):
        return ""
    try:
        parts = urlsplit(link)
        return link if parts.scheme in ("http", "https") and parts.hostname else ""
    except ValueError:
        return ""


def _confirm_form(question: InputQuestion, accepted: dict[str, Any]) -> InputForm:
    """Build a form that the user only accepts or declines.

    Args:
        question: The question to show.
        accepted: The result when the user accepts.

    Returns:
        The form.
    """

    def respond(answers: dict[str, list[str]]) -> dict[str, Any]:
        """Build the elicitation result.

        Args:
            answers: The pressed button under ``ACTION``.

        Returns:
            The accepted result, ``decline``, or ``cancel`` when no button was pressed.
        """
        pressed = answers.get(ACTION)
        if pressed == ["accept"]:
            return accepted
        return {"action": "decline"} if pressed == ["decline"] else CANCEL

    return InputForm((question,), respond)


def _skippable(
    respond: Callable[[dict[str, list[str]]], dict[str, Any]], optional: set[str], all_optional: bool
) -> Callable[..., Any]:
    """Add the skip button and empty fields to a form's answer function.

    Args:
        respond: The form's own answer function.
        optional: The ids of the fields that the user may leave empty.
        all_optional: Whether the form has no other field.

    Returns:
        The answer function.
    """

    def answer(answers: dict[str, list[str]]) -> dict[str, Any]:
        """Build the elicitation result.

        Args:
            answers: Question id to the picked labels or the typed text; none when nobody answered.

        Returns:
            ``accept`` with the content, ``decline`` or ``cancel``.
        """
        if answers.get(ACTION) == ["decline"]:
            return {"action": "decline"}
        # Without this a form with only optional fields would accept when the user never saw it.
        if not answers:
            return CANCEL
        # The user sent the form with every field empty, which the form's own function reads as no answer.
        if all_optional and not any(value.strip() for values in answers.values() for value in values):
            return {"action": "accept", "content": {}}
        result = respond(answers)
        if result.get("action") != "accept":
            return result
        empty = {key for key in optional if not any(value.strip() for value in answers.get(key, []))}
        return {**result, "content": {key: value for key, value in result["content"].items() if key not in empty}}

    return answer


def elicitation_input(request: dict[str, Any]) -> InputForm | None:
    """Read an MCP elicitation, with the field names of Claude Code or of Codex.

    Args:
        request: The CLI's elicitation request.

    Returns:
        The questions and their answer function, or ``None`` when the chat cannot show the
        request. The caller then answers ``CANCEL``.
    """
    message = str(request.get("message") or "").strip()
    server = str(_first(request, "display_name", "displayName", "mcp_server_name", "serverName") or "").strip()
    ask = InputQuestion(ACTION, message, server, skippable=True, confirm=True)
    if request.get("mode") == "url":
        link = _web_link(request.get("url"))
        return _confirm_form(replace(ask, link=link), {"action": "accept"}) if link else None
    raw_schema = _first(request, "requested_schema", "requestedSchema")
    schema: dict[str, Any] = raw_schema if isinstance(raw_schema, dict) else {}
    if request.get("mode") in (None, "form") and not schema.get("properties"):
        return _confirm_form(ask, {"action": "accept", "content": {}}) if message else None
    form = elicitation_form({**request, "requestedSchema": schema})
    if form is None:
        return None
    required = schema.get("required") or []
    questions = [
        replace(
            question,
            header=" · ".join(filter(None, (server, question.header))),
            optional=question.id not in required,
            skippable=True,
        )
        for question in form.questions
    ]
    # A field's own description replaces the message, which says why the server asks.
    if message and questions[0].question != message:
        questions[0] = replace(questions[0], question=f"{message}\n\n{questions[0].question}".strip())
    optional = {question.id for question in questions if question.optional}
    return InputForm(tuple(questions), _skippable(form.respond, optional, len(optional) == len(questions)))
