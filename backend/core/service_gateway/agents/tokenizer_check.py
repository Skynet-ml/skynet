"""Check one downloaded ``tokenizer.json`` in a process of its own (SKY-1456).

Anyone can publish such a file, so ``tokenizer_job`` lets only this script open
it first: as ``python -I tokenizer_check.py <tokenizer.json> <tokenizer_config.json>``,
with no environment, and with limits that a hostile file cannot pass. It
imports nothing of the app. The exit code is the whole answer.

Some repositories of Mistral have only a ``tekken.json``. For such a file the
script first writes the same tokenizer beside it, as a ``tokenizer.json``.
"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from typing import Any

from tokenizers import Tokenizer

try:
    import resource
except ImportError:
    # Windows does not have this module. There, ``main`` stops before it opens the file, so no file passes.
    resource: Any = None

# Python's own failures use 1 and 2.
BAD_FORMAT = 3
TOO_HEAVY = 4

_CPU_SECONDS = 20
_MEMORY_BYTES = 2 << 30
_FILE_BYTES = 100 << 20
_MAX_TOKENS = 400_000
_MAX_REPLACE = 16
# What the tokenizers of the open models use. A part that is not here can change the texts in a way nobody checked.
_NORMALIZERS = frozenset({"NFC", "NFKC", "Replace", "Prepend", "Sequence"})
_PRE_TOKENIZERS = frozenset({"Split", "ByteLevel", "Metaspace", "Digits", "Punctuation", "Sequence"})

_TEXTS = (
    "The quick brown fox jumps over 13 lazy dogs.\n\ndef add(a: int, b: int) -> int:\n    return a + b  # 0x1F\n" * 20,
    "שלום עולם, זה טקסט בעברית עם מספרים 12345 וגם אימוג'י 🎉👩‍💻🇮🇱.\n" * 20,
    # A slow pattern needs time that grows with the square of such a run, or worse.
    "a" * 200_000,
)


def from_tekken(tekken: dict[str, Any]) -> dict[str, Any]:
    """Write a ``tekken.json`` in the ``tokenizer.json`` form, as ``scripts/pack_open_tokenizers.py`` does.

    Args:
        tekken: The content of the file.

    Returns:
        The content of a ``tokenizer.json`` that counts the same.
    """
    config = tekken["config"]
    first_id = config["default_num_special_tokens"]
    # The file lists more tokens than the model has, and Mistral's own code drops the rest. That code also reads a
    # control tag in the text of a message as ordinary text, so no control token goes in.
    listed = sorted(tekken["vocab"], key=lambda token: token["rank"])[: config["default_vocab_size"] - first_id]
    visible = [*range(33, 127), *range(161, 173), *range(174, 256)]
    hidden = [byte for byte in range(256) if byte not in visible]
    letters = {byte: chr(byte) for byte in visible} | {byte: chr(256 + index) for index, byte in enumerate(hidden)}
    tokens = ["".join(letters[byte] for byte in base64.b64decode(token["token_bytes"])) for token in listed]
    rank = {token: index for index, token in enumerate(tokens)}
    merges = []
    for token in tokens:
        pairs = ((token[:cut], token[cut:]) for cut in range(1, len(token)))
        known = [(left, right) for left, right in pairs if left in rank and right in rank]
        merges += sorted(known, key=lambda pair: (rank[pair[0]], rank[pair[1]]))
    split = {"type": "Split", "pattern": {"Regex": config["pattern"]}, "behavior": "Isolated", "invert": False}
    to_bytes = {"type": "ByteLevel", "add_prefix_space": False, "trim_offsets": True, "use_regex": False}
    return {
        "version": "1.0",
        "added_tokens": [],
        "pre_tokenizer": {"type": "Sequence", "pretokenizers": [split, to_bytes]},
        "model": {
            "type": "BPE",
            "vocab": {token: first_id + index for index, token in enumerate(tokens)},
            "merges": merges,
        },
    }


def _parts(part: Any, children: str) -> list[dict[str, Any]]:
    """List a normalizer or a pre-tokenizer and everything inside it.

    Args:
        part: The value from the file, or ``None``.
        children: The key that holds the parts of a ``Sequence``.

    Returns:
        The parts.
    """
    if part is None:
        return []
    return [part, *(inner for child in part.get(children, []) for inner in _parts(child, children))]


def is_known(content: dict[str, Any], config: dict[str, Any]) -> bool:
    """Tell whether a file has only parts that count as the vendor's own code does.

    Args:
        content: The ``tokenizer.json``.
        config: The ``tokenizer_config.json``, or an empty object.

    Returns:
        ``False`` for an unknown part, or for a control token that only the config has.
    """
    normalizers = _parts(content.get("normalizer"), "normalizers")
    pre_tokenizers = _parts(content.get("pre_tokenizer"), "pretokenizers")
    added = {token["content"] for token in content.get("added_tokens") or []}
    return (
        content["model"]["type"] == "BPE"
        and len(content["model"]["vocab"]) + len(added) <= _MAX_TOKENS
        and {part["type"] for part in normalizers} <= _NORMALIZERS
        and {part["type"] for part in pre_tokenizers} <= _PRE_TOKENIZERS
        and all(len(part["content"]) <= _MAX_REPLACE for part in normalizers if part["type"] == "Replace")
        and {token["content"] for token in (config.get("added_tokens_decoder") or {}).values()} <= added
    )


def counts_well(path: str) -> bool:
    """Load a file as the helper process does, and count some texts.

    Args:
        path: The ``tokenizer.json``.

    Returns:
        ``False`` when a count cannot be right.
    """
    tokenizer = Tokenizer.from_file(path)
    tokenizer.no_truncation()
    tokenizer.no_padding()
    for text in _TEXTS:
        tokens = len(tokenizer.encode_batch([text], add_special_tokens=False)[0].ids)
        if not 0 < tokens <= len(text.encode()) + 16:
            return False
    return True


def main(path: str, config_path: str) -> int:
    """Check one file.

    Args:
        path: The ``tokenizer.json`` or ``tekken.json``.
        config_path: The ``tokenizer_config.json``.

    Returns:
        ``0``, or the exit code for what is wrong.

    Raises:
        SystemExit: On Windows, which cannot limit this process.
    """
    if resource is None:
        sys.exit("This check needs the process limits of Linux or macOS. It does not run on Windows.")
    resource.setrlimit(resource.RLIMIT_CPU, (_CPU_SECONDS, _CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_FSIZE, (_FILE_BYTES, _FILE_BYTES))
    if sys.platform == "linux":
        # macOS refuses this limit.
        resource.setrlimit(resource.RLIMIT_AS, (_MEMORY_BYTES, _MEMORY_BYTES))
    try:
        content = json.loads(Path(path).read_bytes())
        if Path(path).name == "tekken.json":
            content = from_tekken(content)
            path = str(Path(path).with_name("tokenizer.json"))
            Path(path).write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
        config = json.loads(Path(config_path).read_bytes())
        return 0 if is_known(content, config) and counts_well(path) else BAD_FORMAT
    except MemoryError:
        return TOO_HEAVY
    except BaseException:  # a panic of the tokenizer library is not an ``Exception``
        return BAD_FORMAT


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
