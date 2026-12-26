"""Test the original tokenizers of open-weight models."""

from __future__ import annotations

import pytest

from core.service_gateway.agents import open_tokenizers
from core.service_gateway.agents.open_tokenizers import Source, open_tokenizer, packed_source, source_for

HEBREW = "שלום עולם! הסוכן קורא את הקובץ, מתקן שלושה באגים ומריץ 25 בדיקות."
CODE = (
    'def total(rows: list[dict]) -> float:\n    """Sum the prices."""\n'
    '    return sum(r["price"] * 1.17 for r in rows if r.get("ok"))\n\n\n'
)
ENGLISH = "The agent's plan isn't final: it'll read 12,345 files (about 3.5 GB), then WRITE a short report..."

# The counts of the three texts, from the published files themselves: ``tokenizers`` read each ``tokenizer.json``,
# and ``tiktoken`` read each ``tiktoken.model`` and ``tekken.json``. The control tokens of ``tokenizer_config.json`` were
# added first, as the vendors' own code does.
REFERENCE = {
    "gpt-oss-120b": (26, 40, 28),
    "inkling": (26, 40, 28),
    "inkling-2-mini": (29, 52, 34),
    "glm-4.7-flash": (65, 40, 31),
    "glm-4.5": (65, 40, 31),
    "qwen3.5-0.8b": (34, 43, 33),
    "qwen3.8-27b": (34, 43, 33),
    "qwen4-35b-a3b": (34, 43, 33),
    "qwen3-1.7b": (33, 41, 33),
    "qwen3-coder": (33, 41, 33),
    "qwen3-vl-8b": (33, 41, 33),
    "qwen2.5-7b": (33, 41, 33),
    "mimo-v2.6-pro": (33, 41, 33),
    "beam-1.0-501b-a23b": (33, 41, 33),
    "deepseek-v4.1-flash": (33, 41, 31),
    "deepseek-v4-pro": (33, 41, 31),
    "deepseek-v3.2": (33, 41, 31),
    "deepseek-v3.2-exp": (33, 41, 31),
    "deepseek-r1": (33, 41, 31),
    "deepseek-v3": (33, 41, 31),
    "step-3.7-flash": (33, 41, 31),
    "intellect-4": (33, 41, 31),
    "kimi-k3": (38, 40, 28),
    "kimi-k2": (38, 40, 28),
    "kimi-k2-thinking": (38, 40, 28),
    "kimi-k2.7-code": (38, 40, 28),
    "kimi-linear-48b-a3b": (38, 40, 28),
    "minimax-m1": (53, 40, 28),
    "minimax-m2": (53, 40, 28),
    "mistral-small-2603": (35, 41, 33),
    "ministral-3b-2512": (35, 41, 33),
    "mistral-large-2512": (35, 41, 33),
    "mistral-small-3.1-24b": (35, 41, 33),
    "mistral-small-3.2-24b": (35, 41, 33),
    "voxtral-small-24b": (35, 41, 33),
    "mistral-nemo": (35, 41, 33),
    "nemotron-3-ultra-550b-a55b": (35, 41, 33),
    "nemotron-3.5-super-vl": (35, 41, 33),
    "muse-glimmer-1.5": (33, 40, 28),
    "command-a-plus": (24, 39, 27),
    "ling-3.2-air": (49, 46, 33),
    "ling-3.1-flash": (49, 46, 33),
    "lingsante-3.1-air-vl": (49, 46, 33),
    "granite-4.2-8b": (65, 45, 30),
    "phi-4": (65, 40, 30),
    "ernie-5.5-flash-preview": (36, 40, 30),
    "motif-3": (38, 44, 26),
}


def _source(model: str) -> Source:
    """Give the packed tokenizer of a model.

    Args:
        model: The model id.

    Returns:
        The source.
    """
    source = packed_source(model)
    assert source is not None
    return source


@pytest.fixture(autouse=True)
def _free_tokenizers():
    """Free the loaded tokenizers, which take much memory, after each test."""
    yield
    open_tokenizers._load.cache_clear()


def test_every_packed_tokenizer_has_a_reference() -> None:
    """Every source repository has reference counts in this file."""
    covered = {packed_source(model) for model in REFERENCE}
    assert covered == {Source("packed", vocabulary, repo) for vocabulary, repo, _ in open_tokenizers._SOURCES}


@pytest.mark.parametrize("model", REFERENCE)
def test_counts_equal_the_published_tokenizer(model: str) -> None:
    """The packed tokenizer gives the counts of the published file."""
    count = open_tokenizer(_source(model))
    assert (count(HEBREW), count(CODE), count(ENGLISH)) == REFERENCE[model]


@pytest.mark.parametrize(
    ("model", "text", "expected"),
    [
        ("minimax-m2.5", "<think>\nplan\n</think> ok", 6),
        ("minimax-m2.5", "<filepath>src/a.py</filepath>", 7),
        ("minimax-m2.5", "<image> or <video>", 7),
        ("kimi-k2", "<|tool_call_begin|>f:0<|tool_call_end|>", 5),
        ("kimi-k2", "<|reserved_token_163700|>", 1),
        ("kimi-k2-thinking", "<think>\nplan\n</think> ok", 6),
        ("kimi-k2.7-code", "<|media_pad|>", 1),
        ("kimi-linear-48b-a3b", "<|reserved_token_163841|>", 1),
        ("qwen3.5-0.8b", "<|audio_start|>x<|audio_end|>", 3),
        # Mistral's own code reads a control tag in message text as ordinary text.
        ("mistral-small-2603", "[INST] hi [/INST]", 10),
    ],
)
def test_control_tokens_count_as_in_the_published_tokenizer(model: str, text: str, expected: int) -> None:
    """A model counts its own control tokens, not those of another version with the same vocabulary."""
    count = open_tokenizer(_source(model))
    assert count(text) == expected


@pytest.mark.parametrize(
    ("model", "same_as"),
    [
        ("openrouter/z-ai/glm-5.3-flash", "glm-5.3-flash"),
        ("fireworks_ai/accounts/fireworks/models/glm-5p2", "glm-5.2"),
        ("ollama/qwen3:14b", "qwen3-14b"),
        ("openrouter/openai/gpt-oss-120b:free", "gpt-oss-120b"),
        ("Qwen/Qwen3-235B-A22B-Instruct-2507", "qwen3-235b-a22b"),
        ("deepseek/deepseek-v4-pro-0813", "deepseek-v4-pro"),
        ("MiniMaxAI/MiniMax-M2.5", "minimax-m2.5"),
    ],
)
def test_provider_spellings_find_the_model(model: str, same_as: str) -> None:
    """A provider prefix, route or release date does not change the tokenizer."""
    assert packed_source(model) == _source(same_as)


@pytest.mark.parametrize(
    "model",
    [
        "",
        "unknown-model",
        "openai/gpt-5.5",
        "anthropic/claude-sonnet-5",
        # The vendor did not publish the weights of these.
        "qwen/qwen3.8-max-0902",
        "qwen/qwen3-coder-plus",
        "z-ai/glm-5v-turbo",
        # A new version can have a new tokenizer.
        "minimax/minimax-m4",
        "z-ai/glm-5.3-prime",
        # Ollama serves other models, trained on answers of DeepSeek R1, under this name.
        "ollama/deepseek-r1:8b",
        "ollama/deepseek-r1:latest",
        # The license of these does not allow a copy in this package.
        "meta-llama/llama-3.3-70b-instruct",
        "mistralai/mistral-large-4-0",
        "minimax/minimax-m3",
        "minimax/minimax-m3.1-flash",
    ],
)
def test_a_model_without_a_published_tokenizer_has_no_counter(model: str) -> None:
    """The caller must learn that no exact count exists."""
    assert source_for(model) is None


def test_a_cut_emoji_does_not_stop_the_count() -> None:
    """Half of an emoji, which a cut JSON text can hold, still counts."""
    count = open_tokenizer(_source("deepseek-v4-pro"))
    assert count("ok \ud83d") > 0
