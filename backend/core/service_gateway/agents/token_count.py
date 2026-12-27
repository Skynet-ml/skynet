"""Count the tokens of prompt texts, to share a turn's input among its context rows (SKY-1333).

The provider's own total stays the total. An open-weight model counts with its
own tokenizer, from ``open_tokenizers``, in the helper process of
``tokenizer_process``. Two tokenizers that the installed
``litellm`` package bundles serve every other model. Claude models use the
tokenizer that Anthropic published for its old models. All others use OpenAI's
``o200k_base``. :func:`exact_tokenizer` names the models that read their text
with the tokenizer they get here, and their rows show the counted tokens. For
the rest only the ratio between the parts matters. The files are on the disk
before a count starts, so a count downloads nothing and no prompt text leaves
the machine.
"""

from __future__ import annotations

import base64
import re
import threading
import time
from collections.abc import Callable, Iterable
from functools import cache
from importlib import resources

import litellm
import tiktoken
from tokenizers import Tokenizer

from .open_tokenizers import Source, source_for
from .stored_tokenizers import is_trusted
from .tokenizer_process import tokenizer_process

# tiktoken's time grows with the square of a run with no break (base64, "=====", Hebrew with no
# spaces). Short pieces keep it linear. No ``o200k_base`` word goes on from a visible character
# into a space, so a cut there changes no count. Only 1,000 characters with no such place get a
# cut inside a word, which can add a few tokens.
_PIECES = re.compile(r".{1,1000}(?<=\S)(?= )|.{1,1000}", re.DOTALL)

# OpenAI's own list of the models that use ``o200k_base``: ``tiktoken/model.py`` of tiktoken 0.14.
# The installed version is older and does not know all of them. OpenAI names no tokenizer for GPT-6.
_O200K_MODELS = frozenset({"o1", "o3", "o4-mini", "gpt-4.1", "gpt-4o"})
_O200K_PREFIXES = ("gpt-5", "o1-", "o3-", "o4-mini-", "gpt-4.5-", "gpt-4.1-", "gpt-4o-", "chatgpt-4o-")

# How the rows are split. It changes when the models get other tokenizers, so a stored chat measures its rows again.
SPLIT_VERSION = "items open_tokenizers"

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


def is_open_weight(model: str) -> bool:
    """Tell whether a model counts with its own tokenizer in the helper process. This loads nothing.

    Args:
        model: The model id, with or without its provider prefix.

    Returns:
        ``True`` when this server has the tokenizer that the model's vendor published.
    """
    return source_for(model) is not None


def counter_name(model: str, source: Source | None) -> str:
    """Name the exact files that count for a model.

    Args:
        model: The model id.
        source: The model's own tokenizer, from ``source_for``, or ``None``.

    Returns:
        Such as ``"packed:glm"``, ``"stored:<sha256>"`` or ``"o200k_base"``.
    """
    return f"{source.kind}:{source.name}" if source else tokenizer_name(model)


def _own_tokenizer(model: str, source: Source | None) -> bool:
    """Tell whether the vendor of a model published the tokenizer that counts for it here.

    Args:
        model: The model id with its provider prefix.
        source: The model's own tokenizer, or ``None``.

    Returns:
        ``True`` only for an open-weight model with its own tokenizer here, and
        for the models that OpenAI's published list gives ``o200k_base``.
    """
    if source is not None:
        return True
    maker, _, name = model.removeprefix("litellm_proxy/").removeprefix("openrouter/").partition("/")
    name = name.partition(":")[0]
    return maker == "openai" and (name in _O200K_MODELS or name.startswith(_O200K_PREFIXES))


def exact_tokenizer(model: str, source: Source | None) -> bool:
    """Tell whether :func:`count_parts` counts a model's text as the model itself reads it.

    Args:
        model: The model id with its provider prefix.
        source: The model's own tokenizer, from ``source_for``, or ``None``.

    Returns:
        ``True`` for the vendor's own tokenizer, until its counts miss the
        vendor's counts too often.
    """
    return _own_tokenizer(model, source) and is_trusted(model, counter_name(model, source))


def split_name(model: str, source: Source | None) -> str:
    """Name how the rows of a model are split. A stored chat measures its rows again when this changes.

    A packed file adds nothing, so the chats from before the stored files keep their rows.

    Args:
        model: The model id with its provider prefix.
        source: The model's own tokenizer, from ``source_for``, or ``None``.

    Returns:
        The name.
    """
    name = f"{tokenizer_name(model)} {SPLIT_VERSION}"
    if source is not None and source.kind == "stored":
        name += f" {counter_name(model, source)}"
    if _own_tokenizer(model, source) and not exact_tokenizer(model, source):
        name += " distrusted"
    return name


def text_in_prompt(system: str, text: str) -> str | None:
    """Find a text in the system prompt, as the prompt holds it.

    DSPy dedents the instructions and indents them again, so the text's lines
    are there with other white space, which has its own tokens.

    Args:
        system: The system prompt.
        text: The text that a part of the prompt came from.

    Returns:
        That part of the prompt, or ``None`` when the prompt does not hold the text.
    """
    lines = [re.escape(line.strip()) for line in text.splitlines() if line.strip()]
    found = re.search(r"\s+".join(lines), system)
    return found[0] if found else None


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


def count_parts(
    model: str,
    parts: list[list[str]],
    seconds: float,
    ready: threading.Event | None = None,
    source: Source | None = None,
) -> list[int]:
    """Count the tokens of each part of one report. This blocks, so call it in a worker thread.

    Args:
        model: The model id.
        parts: The texts of each part.
        seconds: The time for all counts together, the load included.
        ready: Set when an open-weight model's tokenizer starts the count at once.
        source: The model's own tokenizer, from ``source_for``. ``None`` counts with a bundled one.

    Returns:
        The tokens of each part.

    Raises:
        TimeoutError: If the time is over.
    """
    if source is not None:
        return tokenizer_process.count(source, parts, seconds, ready)
    count = token_counter(model, seconds)
    return [count(texts) for texts in parts]


def token_counter(model: str, seconds: float) -> Callable[[Iterable[str]], int]:
    """Build the counter of a bundled tokenizer. Loading and counting block, so call both in a worker thread.

    Args:
        model: The model id. An open-weight model counts only in :func:`count_parts`.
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
            for piece in _PIECES.finditer(clean):
                if time.monotonic() > deadline:
                    raise TimeoutError("The token count took too long")
                tokens += encode(piece[0])
        return tokens

    return count
