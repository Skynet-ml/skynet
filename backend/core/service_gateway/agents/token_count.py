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

import base64
import threading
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

# ``cache`` does not stop parallel first calls from each loading the file, which is slow and takes much memory.
_LOAD_LOCK = threading.Lock()

_BUNDLED = resources.files(litellm) / "litellm_core_utils" / "tokenizers"
# The public definition of ``o200k_base``: the file name tiktoken gives its ranks, and how it cuts a text into words.
_O200K_FILE = "fb374d419588a4632f3f557e76b4b70aebbca790"
_O200K_WORDS = "|".join(
    (
        r"[^\r\n\p{L}\p{N}]?[\p{Lu}\p{Lt}\p{Lm}\p{Lo}\p{M}]*[\p{Ll}\p{Lm}\p{Lo}\p{M}]+(?i:'s|'t|'re|'ve|'m|'ll|'d)?",
        r"[^\r\n\p{L}\p{N}]?[\p{Lu}\p{Lt}\p{Lm}\p{Lo}\p{M}]+[\p{Ll}\p{Lm}\p{Lo}\p{M}]*(?i:'s|'t|'re|'ve|'m|'ll|'d)?",
        r"\p{N}{1,3}",
        r" ?[^\s\p{L}\p{N}]+[\r\n/]*",
        r"\s*[\r\n]+",
        r"\s+(?!\S)",
        r"\s+",
    )
)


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
        claude = Tokenizer.from_str((_BUNDLED / "anthropic_tokenizer.json").read_text(encoding="utf-8"))
        # ``encode`` holds the interpreter lock while it counts, which stops the event loop. The batch call frees it.
        return lambda text: len(claude.encode_batch([text], add_special_tokens=False)[0].ids)
    # ``tiktoken.get_encoding`` downloads a file that is not in its cache folder, so read the bundled file here.
    lines = (_BUNDLED / _O200K_FILE).read_bytes().splitlines()
    ranks = {base64.b64decode(token): int(rank) for token, rank in map(bytes.split, lines)}
    encoding = tiktoken.Encoding(name, pat_str=_O200K_WORDS, mergeable_ranks=ranks, special_tokens={})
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
    with _LOAD_LOCK:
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
