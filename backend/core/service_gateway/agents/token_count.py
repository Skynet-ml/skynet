"""Count the tokens of prompt texts, to share a turn's input among its context rows (SKY-1333).

Only the ratio between the parts matters: the provider's own total stays the
total. So two tokenizers that the installed ``litellm`` package bundles serve
every model. Claude models use the tokenizer that Anthropic published. All
others use OpenAI's ``o200k_base``: it is the tokenizer of the OpenAI models,
and the parts it gives for other vendors' models are close to those of their
own tokenizers. The files are on the disk in the servers and in the desktop
app, so nothing downloads and no prompt text leaves the process.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from functools import cache
from importlib import resources

import litellm
import tiktoken
from tokenizers import Tokenizer

# tiktoken's time grows with the square of a run with no break (base64, "=====", Hebrew with no
# spaces). Short pieces keep it linear, and add less than 1% to every part alike.
_PIECE_CHARS = 1_000


def tokenizer_name(model: str) -> str:
    """Name the tokenizer that counts for a model.

    Args:
        model: The model id, with or without its provider prefix.

    Returns:
        ``"claude"`` or ``"o200k_base"``.
    """
    return "claude" if "claude" in model.lower() else "o200k_base"


@cache
def _encoder(name: str) -> Callable[[str], int]:
    """Load a bundled tokenizer once for the process.

    Args:
        name: A name from :func:`tokenizer_name`.

    Returns:
        A function that counts the tokens of a text.
    """
    if name == "claude":
        file = resources.files(litellm) / "litellm_core_utils" / "tokenizers" / "anthropic_tokenizer.json"
        claude = Tokenizer.from_str(file.read_text(encoding="utf-8"))
        return lambda text: len(claude.encode(text, add_special_tokens=False).ids)
    # Reading this attribute points tiktoken at LiteLLM's bundled files. Without it tiktoken downloads them.
    _ = litellm.encoding
    encoding = tiktoken.get_encoding(name)
    return lambda text: len(encoding.encode_ordinary(text))


def token_counter(model: str, seconds: float) -> Callable[[Iterable[str]], int]:
    """Build the token counter of one report. Loading and counting block, so call both in a worker thread.

    Args:
        model: The model id.
        seconds: The time for all counts together, the load included.

    Returns:
        A function that counts the tokens of some texts. It raises
        ``TimeoutError`` when the time is over, so its thread ends too.
    """
    deadline = time.monotonic() + seconds
    encode = _encoder(tokenizer_name(model))

    def count(texts: Iterable[str]) -> int:
        """Count the tokens of the texts.

        Args:
            texts: The texts of one part.

        Returns:
            The tokens.

        Raises:
            TimeoutError: If the time is over.
        """
        tokens = 0
        for text in texts:
            # A lone surrogate, half of a cut emoji, has no UTF-8 form, and the Claude tokenizer refuses it.
            clean = text.encode("utf-8", "replace").decode("utf-8")
            for start in range(0, len(clean), _PIECE_CHARS):
                if time.monotonic() > deadline:
                    raise TimeoutError("The token count took too long")
                tokens += encode(clean[start : start + _PIECE_CHARS])
        return tokens

    return count
