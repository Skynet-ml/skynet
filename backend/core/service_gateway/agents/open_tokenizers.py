"""Count tokens with the original tokenizer that the vendor of an open-weight model published.

The files in ``tokenizer_data`` come from the vendors' own Hugging Face
repositories. ``scripts/pack_open_tokenizers.py`` pins each one to a commit and
a SHA-256, and packs them. A model that has no packed file can have a stored
one, which ``tokenizer_job`` downloaded and checked before any turn used it.
Nothing downloads while a turn counts.

A packed file holds one vocabulary. Many models share a vocabulary and differ
only in their control tokens or in how they cut a text into words, so it also
holds the small rest of each ``tokenizer.json`` that uses the vocabulary.
"""

from __future__ import annotations

import bz2
import json
import re
import threading
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

from tokenizers import Tokenizer

from .stored_tokenizers import ROUTE_ENDING, file_path, stored_source

DATA_DIR = Path(__file__).with_name("tokenizer_data")

# A loaded tokenizer can keep more than 200 MB. Two let a chat and its compaction use different models.
_LOADED_TOKENIZERS = 2

# ``lru_cache`` does not stop parallel first calls from each loading the file, which is slow and takes much memory.
_LOAD_LOCK = threading.Lock()

# (packed vocabulary, source repository on Hugging Face, the model names it counts for).
# A name is here only when the vendor's files for that model give the same vocabulary, word rules and control tokens as
# the source files.
_SOURCES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("o200k", "openai/gpt-oss-120b", ("gpt-oss-120b", "gpt-oss-20b", "gpt-oss-safeguard-20b")),
    ("o200k", "thinkingmachines/Inkling", ("inkling", "inkling-small")),
    ("inkling-2", "thinkingmachines/Inkling-2-Mini", ("inkling-2-mini", "inkling-2-small")),
    (
        "glm",
        "zai-org/GLM-5.3-Flash",
        ("glm-4.7-flash", "glm-5", "glm-5.1", "glm-5.2", "glm-5.3-flash", "glm-5.3", "glm-5.4"),
    ),
    ("glm", "zai-org/GLM-4.7", ("glm-4.5", "glm-4.5-air", "glm-4.5v", "glm-4.6", "glm-4.6v", "glm-4.7")),
    (
        "qwen3.5",
        "Qwen/Qwen3.6-35B-A3B",
        (
            "qwen3.5-0.8b",
            "qwen3.5-2b",
            "qwen3.5-4b",
            "qwen3.5-9b",
            "qwen3.5-27b",
            "qwen3.5-35b-a3b",
            "qwen3.5-122b-a10b",
            "qwen3.5-397b-a17b",
            "qwen3.6-27b",
            "qwen3.6-35b-a3b",
        ),
    ),
    ("qwen3.5", "Qwen/Qwen3.8-27B", ("qwen3.8-27b", "qwen3.8-2.4t-a95b", "daisyrose-27b")),
    ("qwen3.5", "Qwen/Qwen4-35B-A3B", ("qwen4-35b-a3b",)),
    (
        "qwen3",
        "Qwen/Qwen3-32B",
        (
            "qwen3-1.7b",
            "qwen3-4b",
            "qwen3-8b",
            "qwen3-14b",
            "qwen3-32b",
            "qwen3-30b-a3b",
            "qwen3-235b-a22b",
            "qwen3-next-80b-a3b",
            "qwen3-next-80b-a3b-thinking",
        ),
    ),
    (
        "qwen3",
        "Qwen/Qwen3-Coder-Next",
        (
            "qwen3-coder",
            "qwen3-coder-next",
            "qwen3-coder-30b-a3b",
            "qwen3-coder-480b-a35b",
            "qwen3-30b-a3b-thinking",
            "qwen3-235b-a22b-thinking",
            "qwq-32b",
        ),
    ),
    (
        "qwen3",
        "Qwen/Qwen3-VL-8B-Instruct",
        (
            "qwen3-vl-8b",
            "qwen3-vl-8b-thinking",
            "qwen3-vl-30b-a3b",
            "qwen3-vl-30b-a3b-thinking",
            "qwen3-vl-32b",
            "qwen3-vl-235b-a22b",
            "qwen3-vl-235b-a22b-thinking",
        ),
    ),
    (
        "qwen3",
        "Qwen/Qwen2.5-Coder-32B-Instruct",
        (
            "qwen2.5-7b",
            "qwen2.5-72b",
            "qwen2.5-vl-72b",
            "qwen2.5-coder-32b",
            "qwen-2.5-7b",
            "qwen-2.5-72b",
            "qwen-2.5-coder-32b",
        ),
    ),
    ("qwen3", "XiaomiMiMo/MiMo-V2.6-Pro-RL", ("mimo-v2.6-pro", "mimo-v2.6-flash", "mimo-v2.6-flash-mopd")),
    ("qwen3", "reflection/Beam-1.0-501B-A23B", ("beam-1.0-501b-a23b",)),
    (
        "deepseek",
        "deepseek-ai/DeepSeek-V4.1-Flash",
        ("deepseek-v4.1-flash", "deepseek-v4-flash-vision-exp", "nex-ic"),
    ),
    ("deepseek", "deepseek-ai/DeepSeek-V4-Pro", ("deepseek-v4-pro", "deepseek-v4-flash")),
    ("deepseek", "deepseek-ai/DeepSeek-V3.2", ("deepseek-v3.2",)),
    (
        "deepseek",
        "deepseek-ai/DeepSeek-V3.2-Exp",
        ("deepseek-v3.2-exp", "deepseek-v3.1", "deepseek-chat-v3.1", "deepseek-v3.1-terminus"),
    ),
    ("deepseek", "deepseek-ai/DeepSeek-R1-0528", ("deepseek-r1",)),
    ("deepseek", "deepseek-ai/DeepSeek-V3-0324", ("deepseek-v3", "deepseek-chat-v3", "deepseek-chat")),
    ("deepseek", "stepfun-ai/Step-3.7-Flash", ("step-3.7-flash",)),
    ("deepseek", "PrimeIntellect/INTELLECT-4", ("intellect-4",)),
    # Kimi's own code also cuts a run of more than 25,000 characters with no break, which can add a token per cut.
    # The chat code of Kimi K3 encodes the text of a message with no control tokens, so K3 uses a source without them.
    ("kimi", "moonshotai/Moonlight-16B-A3B-Instruct", ("kimi-k3", "kimi-k3.1-pro")),
    ("kimi", "moonshotai/Kimi-K2-Instruct", ("kimi-k2",)),
    ("kimi", "moonshotai/Kimi-K2-Thinking", ("kimi-k2-thinking",)),
    ("kimi", "moonshotai/Kimi-K2.7-Code", ("kimi-k2.5", "kimi-k2.6", "kimi-k2.7-code")),
    ("kimi", "moonshotai/Kimi-Linear-48B-A3B-Instruct", ("kimi-linear-48b-a3b",)),
    ("minimax", "MiniMaxAI/MiniMax-M1-80k", ("minimax-m1",)),
    ("minimax", "MiniMaxAI/MiniMax-M2", ("minimax-m2", "minimax-m2.1", "minimax-m2.5", "minimax-m2.7")),
    (
        "mistral",
        "mistralai/Mistral-Small-4-119B-2603",
        (
            "mistral-small-2603",
            "mistral-small-4-119b",
            "mistral-medium-3-5",
            "mistral-medium-3.5",
            "mistral-medium-3.5-128b",
        ),
    ),
    (
        "mistral",
        "mistralai/Ministral-3-14B-Instruct-2512",
        (
            "ministral-3b-2512",
            "ministral-8b-2512",
            "ministral-14b-2512",
            "ministral-3-3b",
            "ministral-3-8b",
            "ministral-3-14b",
            "devstral-2-123b",
            "devstral-small-2-24b",
        ),
    ),
    ("mistral", "mistralai/Mistral-Large-3-675B-Instruct-2512", ("mistral-large-2512", "mistral-large-3-675b")),
    (
        "mistral",
        "mistralai/Mistral-Small-3.1-24B-Instruct-2503",
        ("mistral-small-3.1-24b", "mistral-small-24b-instruct-2501"),
    ),
    ("mistral", "mistralai/Mistral-Small-3.2-24B-Instruct-2506", ("mistral-small-3.2-24b",)),
    ("mistral", "mistralai/Voxtral-Small-24B-2507", ("voxtral-small-24b",)),
    ("mistral", "mistralai/Mistral-Nemo-Instruct-2407", ("mistral-nemo", "open-mistral-nemo")),
    (
        "mistral",
        "nvidia/NVIDIA-Nemotron-3-Ultra-550B-A55B-BF16",
        ("nemotron-3-ultra-550b-a55b", "nemotron-3-super-120b-a12b", "nemotron-3.5-lightning"),
    ),
    ("mistral", "nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-BF16", ("nemotron-3.5-super-vl",)),
    ("muse", "meta-models/Muse-Glimmer-1.5-30B", ("muse-glimmer-1.5", "muse-glimmer-1.5-30b", "muse-glimmer-30b")),
    ("command-a-plus", "CohereLabs/command-a-plus-05-2026-bf16", ("command-a-plus", "command-a-plus-05-2026")),
    ("ling", "inclusionAI/Ling-3.2-air", ("ling-3.2-air", "ling-3.2-flash")),
    ("ling", "inclusionAI/Ling-3.1-flash", ("ling-3.1-flash",)),
    ("ling", "inclusionAI/LingSante-3.1-air-VL", ("lingsante-3.1-air-vl",)),
    ("cl100k", "ibm-granite/granite-4.2-8b", ("granite-4.2-8b",)),
    ("cl100k", "microsoft/phi-4", ("phi-4",)),
    ("ernie", "baidu/ERNIE-5.5-Flash-Preview", ("ernie-5.5-flash-preview",)),
    ("motif", "Motif-Technologies/Motif-3", ("motif-3",)),
)
_BY_NAME = {name: (vocabulary, repo) for vocabulary, repo, names in _SOURCES for name in names}

# What a provider adds to a model name with no change of its tokenizer: a release date, a number format, the chat
# version. Any other ending can be another model ("glm-5.3-prime", "qwen3-coder-plus"), so it does not match.
_SAME_MODEL_ENDING = re.compile(r"-(?:instruct|it|maas|fp8|fp16|bf16|nvfp4|\d{4}|\d{8})$")


class Source(NamedTuple):
    """Where the tokenizer of an open-weight model comes from.

    Attributes:
        kind: ``"packed"`` for a file of this package, ``"stored"`` for one that the job stored.
        name: The packed vocabulary, or the SHA-256 of the stored file.
        repo: The source repository on Hugging Face.
    """

    kind: str
    name: str
    repo: str


def source_for(model: str) -> Source | None:
    """Find the published tokenizer of a model. This loads nothing.

    Args:
        model: The model id, with or without its provider prefix.

    Returns:
        The packed tokenizer, else the stored one, else ``None``.
    """
    source = packed_source(model)
    if source is None and (stored := stored_source(model)):
        source = Source("stored", *stored)
    return source


def packed_source(model: str) -> Source | None:
    """Find the tokenizer of a model in this package.

    Args:
        model: The model id, with or without its provider prefix.

    Returns:
        The packed tokenizer, or ``None``.
    """
    name = ROUTE_ENDING.sub("", model.lower().rsplit("/", 1)[-1])
    # Ollama writes the size after a colon ("qwen3:14b"), and Fireworks writes a point as "p" ("glm-5p2").
    name = re.sub(r"(?<=\d)p(?=\d)", ".", name.replace(":", "-"))
    while name not in _BY_NAME:
        shorter = _SAME_MODEL_ENDING.sub("", name)
        if shorter == name:
            return None
        name = shorter
    return Source("packed", *_BY_NAME[name])


def rebuild(packed: dict[str, Any], repo: str) -> dict[str, Any]:
    """Rebuild the content of a published ``tokenizer.json`` from its packed form.

    Args:
        packed: The content of a packed vocabulary file.
        repo: The source repository of the tokenizer.

    Returns:
        The content, with each merge as a pair of tokens.
    """
    entry = packed["tokenizers"][repo]
    tokens = packed["tokens"].split("\n")[: entry["size"]]
    if entry["one_merge_per_token"]:
        # A merge makes one token, so the length of its left part is enough. "0" marks a token that no merge makes.
        lengths = (ord(mark) - ord("0") for mark in packed["left_lengths"])
        merges = [[token[:cut], token[cut:]] for token, cut in zip(tokens, lengths, strict=True) if cut]
    else:
        # These vendors list every pair of tokens that joins into a token, in the order of the ids.
        rank = {token: index for index, token in enumerate(tokens)}
        merges = []
        for token in tokens:
            pairs = ((token[:cut], token[cut:]) for cut in range(1, len(token)))
            known = [[left, right] for left, right in pairs if left in rank and right in rank]
            merges += sorted(known, key=lambda pair: (rank[pair[0]], rank[pair[1]]))
    content = entry["rest"]
    vocab = content["model"]["vocab"] | {token: entry["first_id"] + index for index, token in enumerate(tokens)}
    return content | {"model": content["model"] | {"vocab": vocab, "merges": merges}}


@lru_cache(maxsize=_LOADED_TOKENIZERS)
def _load(source: Source) -> Tokenizer:
    """Load a published tokenizer.

    Args:
        source: Where it comes from.

    Returns:
        The tokenizer.
    """
    if source.kind == "stored":
        tokenizer = Tokenizer.from_file(str(file_path(source.name)))
        # A published file can cut or fill every text to one length.
        tokenizer.no_truncation()
        tokenizer.no_padding()
        return tokenizer
    packed = json.loads(bz2.decompress((DATA_DIR / f"{source.name}.json.bz2").read_bytes()))
    return Tokenizer.from_str(json.dumps(rebuild(packed, source.repo), ensure_ascii=False))


def open_tokenizer(source: Source) -> Callable[[str], int]:
    """Get the exact token counter of an open-weight model.

    The first call for a source loads its file and blocks, so call this and the counter in a worker thread.

    Args:
        source: The result of :func:`source_for`.

    Returns:
        A function that counts the tokens of a text, without the tokens that a
        chat template adds.
    """
    with _LOAD_LOCK:
        tokenizer = _load(source)

    def count(text: str) -> int:
        """Count the tokens of a text.

        Args:
            text: The text.

        Returns:
            The tokens.
        """
        # A lone surrogate, half of a cut emoji, has no UTF-8 form, and the tokenizer refuses it.
        clean = text.encode("utf-8", "replace").decode("utf-8")
        # ``encode`` holds the interpreter lock while it counts, which stops the event loop. The batch call frees it.
        return len(tokenizer.encode_batch([clean], add_special_tokens=False)[0].ids)

    return count
