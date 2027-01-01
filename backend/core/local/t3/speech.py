"""Check of the calls for speech: dictation and reading aloud through the chat engine."""

from typing import Any

from .client import T3EngineError

_COMPANIES = {"openai", "xai", "openrouter", "elevenlabs"}
_VOICE_SOURCES = {"engine", "xai", "openrouter", "elevenlabs"}
_LONGEST_ID = 200
_LONGEST_PATH = 4096
_LONGEST_KEY = 4096
_LONGEST_TEXT = 100_000
_LONGEST_WORD = 50
_MOST_FORMULAS = 1000
_OPTIONS = {"language": str, "removeHesitation": bool, "skipSilence": bool, "toEnglish": bool, "correctionWord": str}


def _is_text(value: Any, longest: int = _LONGEST_ID) -> bool:
    """Tell whether the value is a text with something in it, and not too long."""
    return isinstance(value, str) and bool(value.strip()) and len(value) <= longest


def _is_link(value: Any) -> bool:
    """Tell whether the value is a path that the engine reads as it is.

    The engine cuts the spaces at the ends of a missing path, so it could open another path than the checked one.
    JavaScript also cuts U+FEFF there, and ``str.strip`` does not.
    """
    return _is_text(value, _LONGEST_PATH) and value == value.strip() == value.strip("\ufeff")


def _is_options(value: Any) -> bool:
    """Tell whether the value is the engine's ``SpeechOptions``."""
    return (
        isinstance(value, dict)
        and value.keys() == _OPTIONS.keys()
        and all(isinstance(value[name], kind) for name, kind in _OPTIONS.items())
        and len(value["correctionWord"]) <= _LONGEST_WORD
    )


def _is_place(value: Any) -> bool:
    """Tell whether the value is a place in a text or in a list."""
    return type(value) is int and value >= 0


def _speech_fits(method: str, args: list[Any]) -> bool:
    """Tell whether the arguments fit a method of ``speech``. The engine checks the sound and the model itself."""
    match method, args:
        case (
            "engine" | "prepare" | "unload" | "keys" | "startSignIn" | "openRouterModels" | "cleanUpModel",
            [],
        ):
            return True
        case "downloadModel" | "cancelDownload" | "removeModel" | "useModel" | "finishLive" | "stopLive", [name]:
            return _is_text(name)
        case "setKeepLoaded", [name]:
            return _is_text(name)
        case "setAcceleration", [name]:
            return _is_text(name, 500)
        case "linkModels", [path]:
            return _is_link(path)
        case "saveKey", [str(company), key]:
            return company in _COMPANIES and _is_text(key, _LONGEST_KEY)
        case "removeKey", [str(company)]:
            return company in _COMPANIES
        case "startSignIn", [bool()]:
            return True
        case "signInStatus", [state]:
            return _is_text(state, 128)
        case "finishSignIn", [{"state": state, "code": code, **more}]:
            return not more and _is_text(state, 512) and _is_text(code, _LONGEST_KEY)
        case "transcribe", [{"by": str(by), "options": options, "data": str(), **more}]:
            return (
                (by == "engine" or by in _COMPANIES)
                and _is_options(options)
                and more.keys() <= {"model"}
                and _is_text(more.get("model", "-"))
            )
        case "startLive", [options]:
            return _is_options(options)
        case "sendLive", [{"id": take, "data": str(), **more}]:
            return not more and _is_text(take)
        case "setCleanUpModel", [] | [dict()]:
            return True
        case "cleanUp", [
            {
                "text": text,
                "draft": str(draft),
                "at": at,
                "instructions": str(instructions),
                "correctionWord": str(word),
                **more,
            }
        ]:
            return (
                not more
                and _is_text(text, _LONGEST_TEXT)
                and len(draft) <= _LONGEST_TEXT
                and _is_place(at)
                and len(instructions) <= 10_000
                and len(word) <= _LONGEST_WORD
            )
    return False


def _read_aloud_fits(method: str, args: list[Any]) -> bool:
    """Tell whether the arguments fit a method of ``readAloud``. The engine checks the speed and the lengths itself."""
    match method, args:
        case "voices", [str(source)]:
            return source in _VOICE_SOURCES
        case "downloadModel" | "cancelDownload" | "removeModel" | "prepare", [name]:
            return _is_text(name)
        case "linkModels", [path]:
            return _is_link(path)
        case "audio" | "stop", [reading]:
            return _is_text(reading, _LONGEST_KEY)
        case "math", [{"formulas": list(formulas), "language": language, **more}]:
            return not more and len(formulas) <= _MOST_FORMULAS and _is_text(language, 16)
        case "timings", [{"id": reading, "after": after, **more}]:
            return not more and _is_text(reading, _LONGEST_KEY) and _is_place(after)
        case "start", [
            {
                "source": str(source),
                "text": text,
                "model": model,
                "voice": voice,
                "speed": speed,
                "language": language,
                **more,
            }
        ]:
            return (
                source in _VOICE_SOURCES
                and _is_text(text, 32_000)
                and _is_text(model)
                and _is_text(voice)
                and type(speed) in {int, float}
                and _is_text(language, 16)
                and more.keys() <= {"from"}
                and _is_place(more.get("from", 0))
            )
    return False


def check_speech(group: str, method: str, args: list[Any]) -> None:
    """Refuse a call for speech that does not fit the engine's contract.

    Args:
        group: The group of the engine's API.
        method: The method of the group.
        args: The arguments from the page.

    Raises:
        T3EngineError: ``invalid`` when the arguments do not fit. The message never repeats a value, because one is a key.
    """
    fits = {"speech": _speech_fits, "readAloud": _read_aloud_fits}.get(group)
    if fits and not fits(method, args):
        raise T3EngineError("invalid", "The call for speech is not valid.")
