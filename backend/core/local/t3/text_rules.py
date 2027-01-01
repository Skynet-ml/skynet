"""Check of the rules for the texts that the chat engine writes, and of the user's own model APIs and dictation words."""

from typing import Any
from urllib.parse import urlsplit

from .client import T3EngineError
from .secret_sources import is_secret_reference

_LONGEST_ID = 200
_LONGEST_NAME = 64
_LONGEST_KEY = 4096
_LONGEST_ADDRESS = 2048
_KINDS = {"openaiCompatible", "anthropic"}


def _is_text(value: Any, longest: int) -> bool:
    """Tell whether the value is a text of a normal length.

    Args:
        value: The value from the request.
        longest: The most characters it may have.

    Returns:
        ``True`` when it fits.
    """
    return isinstance(value, str) and len(value) <= longest


def _is_id(value: Any) -> bool:
    """Tell whether the value can be an id of the engine.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    return _is_text(value, _LONGEST_ID) and bool(value.strip())


def _is_address(value: Any) -> bool:
    """Tell whether the value is the web address of an API, without a sign-in, a query or a fragment.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    if not _is_text(value, _LONGEST_ADDRESS):
        return False
    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return False
    return (
        parts.scheme in {"http", "https"}
        and bool(parts.hostname)
        and "@" not in parts.netloc
        and not parts.query
        and not parts.fragment
    )


def _is_generator(value: dict[str, Any]) -> bool:
    """Tell whether the value is the engine's ``TextGeneratorInput``.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    return (
        value.keys() <= {"id", "name", "kind", "url", "key"}
        and ("id" not in value or _is_id(value["id"]))
        and _is_text(value.get("name"), _LONGEST_NAME)
        and _is_text(value.get("kind"), _LONGEST_NAME)
        and value["kind"] in _KINDS
        and _is_address(value.get("url"))
        and (_is_text(value.get("key", ""), _LONGEST_KEY) or is_secret_reference(value["key"]))
    )


def _is_word(value: Any) -> bool:
    """Tell whether the value is the engine's ``VoiceWord``. The engine checks the lengths and the double spellings.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    return (
        isinstance(value, dict)
        and value.keys() == {"term", "aliases"}
        and _is_id(value["term"])
        and isinstance(value["aliases"], list)
        and all(_is_id(alias) for alias in value["aliases"])
    )


def _fits(group: str, method: str, args: list[Any]) -> bool:
    """Tell whether the arguments fit the method. The engine checks the value of each rule itself.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Returns:
        ``True`` when it fits.
    """
    match group, method, args:
        case "textGeneration", "get" | "rules" | "generators", []:
            return True
        case "textGeneration", "set" | "changeRules", [dict()]:
            return True
        case "textGeneration", "saveGenerator", [dict(generator)]:
            return _is_generator(generator)
        case "textGeneration", "setGeneratorEnabled", [generator, bool()]:
            return _is_id(generator)
        case "textGeneration", "removeGenerator" | "testGenerator", [generator]:
            return _is_id(generator)
        # The route checks the folders of the words itself.
        case "voiceWords", "list", [] | [str()]:
            return True
        case "voiceWords", "save", [list(words)] | [list(words), str()]:
            return all(_is_word(word) for word in words)
        case "projectRules", "get", [str()]:
            return True
        case "projectRules", "change", [str(), {**change}]:
            return (
                change.keys() <= {"set", "reset"}
                and isinstance(change.get("set", {}), dict)
                and isinstance(change.get("reset", []), list)
            )
    return False


def check_text_rules(group: str, method: str, args: list[Any]) -> None:
    """Refuse a call for text rules whose arguments do not fit. Other groups pass.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Raises:
        T3EngineError: ``invalid`` when the arguments do not fit. The message never repeats a value, because one is a key.
    """
    if group in {"textGeneration", "projectRules", "voiceWords"} and not _fits(group, method, args):
        raise T3EngineError("invalid", "The call for the text rules is not valid.")
