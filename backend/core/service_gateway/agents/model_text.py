"""Marks around the text in a message that the user did not write.

A stored or shown message is clean, and its ``model_parts`` say which text the
user did not write. Only a prompt for a host CLI, and a steer message on its
way to the turn, holds marks (:mod:`.cli_turn` turns them into escapes).
"""

import re
from collections.abc import Sequence

# These go around the text that a model wrote in a prompt, line by line. A stored message has none: its
# ``model_parts`` say which text the user did not write. The app composes with the same marks (model-marks.ts).
_MODEL_OPEN = "\u2063"
_MODEL_CLOSE = "\u2064"
_MODEL_PART = re.compile(f"([{_MODEL_OPEN}{_MODEL_CLOSE}\n])")


def read_marks(text: str) -> tuple[str, list[bool]]:
    """Read which characters of a message a model wrote.

    A mark with no partner covers its line up to the next mark, so an edit that deletes one mark frees no text.

    Args:
        text: A message, or a prompt that holds messages.

    Returns:
        The text with no marks, and for each of its characters whether a model wrote it.
    """
    # The split gives texts at the even places, and the mark or line break between them at the odd ones.
    parts = ["\n", *_MODEL_PART.split(text), "\n"]
    clean: list[str] = []
    written: list[bool] = []
    for at in range(1, len(parts) - 1, 2):
        model = parts[at - 1] == _MODEL_OPEN or parts[at + 1] == _MODEL_CLOSE
        line_break = "\n" if parts[at + 1] == "\n" and at + 2 < len(parts) else ""
        clean.append(parts[at] + line_break)
        written += [model] * len(parts[at]) + [False] * len(line_break)
    return "".join(clean), written


def model_text(text: str) -> str:
    """Put the app's marks around each line of a text that a model wrote.

    Args:
        text: The text. Marks that it holds go away, so a model cannot pass its text off as the user's.

    Returns:
        The marked text.
    """
    lines = read_marks(text)[0].split("\n")
    return "\n".join(f"{_MODEL_OPEN}{line}{_MODEL_CLOSE}" if line else line for line in lines)


def split_model_text(text: str) -> tuple[str, list[list[int]]]:
    """Take the marks off a message, and tell which parts of it the user did not write.

    Args:
        text: The message, with or without marks.

    Returns:
        The text with no marks, and the ``[start, end]`` places of the model's text in it, in code points.
    """
    clean, written = read_marks(text)
    parts: list[list[int]] = []
    for at, model in enumerate(written):
        if not model:
            continue
        # The marks go around each line, so only line breaks between two parts make them one part.
        if parts and not clean[parts[-1][1] : at].strip("\n"):
            parts[-1][1] = at + 1
        else:
            parts.append([at, at + 1])
    return clean, parts


def mark_model_text(text: str, parts: Sequence[Sequence[int]] | None) -> str:
    """Put the marks around the parts of a message that the user did not write.

    Args:
        text: The message with no marks.
        parts: The ``[start, end]`` places from :func:`split_model_text`. A place outside the text is cut to it.

    Returns:
        The marked text.
    """
    marked: list[str] = []
    done = 0
    for start, end in sorted((start, end) for start, end in parts or ()):
        start, end = max(start, done), min(end, len(text))
        if start < end:
            marked += [text[done:start], model_text(text[start:end])]
            done = end
    return "".join([*marked, text[done:]])
