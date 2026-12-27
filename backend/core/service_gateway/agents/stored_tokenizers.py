"""Keep what this server knows about the tokenizers that ``tokenizer_job`` stored (SKY-1456).

The token count reads this for each turn, so it is only memory: the job's
thread fills it from the database, and writes the noted turns there. The helper
process of ``tokenizer_process`` imports this module too, so it imports nothing
of the app.
"""

from __future__ import annotations

import re
import tempfile
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

# What a provider adds to a model name to choose a route. It is still the same model.
ROUTE_ENDING = re.compile(r":(?:free|batch|tee|nitro|floor|exacto|extended|online|thinking)$")

# A difference above this share of the vendor's own count means that the tokenizer read the text in another way.
MAX_GAP = 0.01

_DIGEST = re.compile(r"[0-9a-f]{64}")

_lock = threading.Lock()


@dataclass
class Note:
    """The turns of one model since the last write to the database. It holds no text and no user.

    Attributes:
        turns: The turns that counted with the tokenizer.
        checks: The turns whose count was compared with the vendor's own count.
        bad: The checks with a gap above :data:`MAX_GAP`.
        last_gap: The gap of the last check.
    """

    turns: int = 0
    checks: int = 0
    bad: int = 0
    last_gap: float | None = None

    def add(self, other: Note) -> None:
        """Add newer turns.

        Args:
            other: The newer turns.
        """
        self.turns += other.turns
        self.checks += other.checks
        self.bad += other.bad
        self.last_gap = self.last_gap if other.last_gap is None else other.last_gap


# (model, method, tokenizer): the same key as the table ``token_count_checks``.
Notes = dict[tuple[str, str, str], Note]

_ready: dict[str, tuple[str, str]] = {}
_distrusted: frozenset[tuple[str, str]] = frozenset()
_catalog: frozenset[str] = frozenset()
_hidden: dict[str, str] = {}
_notes: Notes = {}


def catalog_name(model: str) -> str:
    """Write a model id as OpenRouter's public list writes it.

    Args:
        model: The model id, with or without a route's prefix and ending.

    Returns:
        The name, such as ``"qwen/qwen3-32b"``.
    """
    name = model.lower().removeprefix("litellm_proxy/").removeprefix("openrouter/")
    return ROUTE_ENDING.sub("", name)


def file_path(sha256: str) -> Path:
    """Find where this computer keeps a stored tokenizer.

    Args:
        sha256: The digest of the file.

    Returns:
        The path. The file is there only after the job read it from the store.

    Raises:
        ValueError: If the digest is not one, so it can never lead out of the folder.
    """
    if not _DIGEST.fullmatch(sha256):
        raise ValueError("Not a SHA-256 digest")
    return Path(tempfile.gettempdir()) / "skynet-tokenizers" / f"{sha256}.json"


def stored_source(model: str) -> tuple[str, str] | None:
    """Find the stored tokenizer of a model.

    Args:
        model: The model id.

    Returns:
        The digest of its file and its source repository, or ``None``.
    """
    return _ready.get(catalog_name(model))


def is_trusted(model: str, tokenizer: str) -> bool:
    """Tell whether a tokenizer agreed with the vendor's own counts of a model.

    Args:
        model: The model id.
        tokenizer: The name of the tokenizer.

    Returns:
        ``False`` only after enough bad checks.
    """
    return (catalog_name(model), tokenizer) not in _distrusted


def replace_state(ready: Mapping[str, tuple[str, str]], distrusted: Iterable[tuple[str, str]]) -> None:
    """Take over what the database says now.

    Args:
        ready: The digest and the repository of each model's stored tokenizer. Its file must be on the disk.
        distrusted: The pairs of a model and a tokenizer that lost their trust.
    """
    global _ready, _distrusted
    _ready, _distrusted = dict(ready), frozenset(distrusted)


def hide_models(repos: Mapping[str, str]) -> None:
    """Set the open models that the model list must not offer, because nothing can count their tokens (SKY-1458).

    Args:
        repos: The repository that gave no usable file, by the model's name.
    """
    global _hidden
    _hidden = dict(repos)


def hidden_models() -> Mapping[str, str]:
    """Read what :func:`hide_models` set.

    Returns:
        The repository by the model's name. Nothing is hidden before the first successful read of the table.
    """
    return _hidden


def set_catalog(names: Iterable[str]) -> None:
    """Set the models that can get a note.

    Args:
        names: The names in OpenRouter's public list.
    """
    global _catalog
    _catalog = frozenset(names)


def note_turn(model: str, method: str, tokenizer: str, gap: float | None) -> None:
    """Note how the tokens of one turn were counted.

    A model that is not in the public list gets no note, because its name can be a user's own.

    Args:
        model: The model id.
        method: How the turn's rows were counted.
        tokenizer: The name of the tokenizer.
        gap: The share by which the count missed the vendor's own count, or ``None`` with no check.
    """
    name = catalog_name(model)
    if name not in _catalog:
        return
    if not is_trusted(model, tokenizer):
        # The lost trust must stay, and small texts could win it back here.
        gap = None
    note = Note(1, int(gap is not None), int(gap is not None and gap > MAX_GAP), gap)
    with _lock:
        _notes.setdefault((name, method, tokenizer), Note()).add(note)


def take_notes() -> Notes:
    """Take the notes away, to write them to the database.

    Returns:
        The notes since the last call.
    """
    global _notes
    with _lock:
        taken, _notes = _notes, {}
    return taken


def give_back(notes: Notes) -> None:
    """Keep notes that the database did not take, for the next write.

    Args:
        notes: The notes from :func:`take_notes`.
    """
    with _lock:
        for key, newer in _notes.items():
            notes.setdefault(key, Note()).add(newer)
        _notes.clear()
        _notes.update(notes)
