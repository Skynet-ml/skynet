"""Tests for the agent chat compaction rules (Pi's threshold, cut and summary prompt)."""

from __future__ import annotations

from typing import Any

import pytest

from core.service_gateway.agents import compaction


def _turn(role: str, chars: int, tools: int = 0) -> dict[str, Any]:
    """Build one history entry of about ``chars`` characters.

    Args:
        role: ``"user"`` or ``"assistant"``.
        chars: The length of its text.
        tools: How many tool calls an assistant entry carries.

    Returns:
        A ``{role, content, tools?}`` entry.
    """
    entry: dict[str, Any] = {"role": role, "content": "x" * chars}
    if tools:
        entry["tools"] = [{"tool": f"t{i}", "status": "done", "result": "r" * 400} for i in range(tools)]
    return entry


class _FakeLM:
    """Record the messages of a summary call and answer with a fixed text."""

    def __init__(self, answer: Any = "## Goal\nShip it.") -> None:
        """Set the answer.

        Args:
            answer: What the call returns as its first output.
        """
        self.answer = answer
        self.calls: list[list[dict[str, str]]] = []

    def __call__(self, *, messages: list[dict[str, str]]) -> list[Any]:
        """Record ``messages`` and return the answer.

        Args:
            messages: The chat messages of the call.

        Returns:
            A one-item output list.
        """
        self.calls.append(messages)
        return [self.answer]


def test_threshold_is_the_window_minus_the_reply_room_and_the_buffer() -> None:
    """The reserve is the output limit, capped at 20,000, plus 13,000; compaction starts exactly at the threshold."""
    assert compaction.compact_reserve(8_192) == 21_192
    assert compaction.compact_reserve(64_000) == 33_000
    assert compaction.compact_reserve(None) == 33_000
    assert compaction.compact_threshold(200_000, 8_192) == 200_000 - 21_192
    for window, max_output in ((200_000, 8_192), (128_000, None), (1_000_000, 64_000)):
        threshold = compaction.compact_threshold(window, max_output)
        assert threshold is not None
        assert not compaction.should_compact(threshold - 1, window, max_output)
        assert compaction.should_compact(threshold, window, max_output)


def test_an_unknown_window_has_no_threshold() -> None:
    """A model with no known window never compacts, and its history is never cleared or cut."""
    history = _turn("user", 400_000), _turn("assistant", 400_000, tools=4)
    assert compaction.compact_threshold(None) is None
    assert not compaction.should_compact(10_000_000, None)
    assert compaction.clear_tool_results(list(history), "hi", None, None) == list(history)
    assert compaction.fit_history(list(history), "hi", None, None) == list(history)


def test_a_window_inside_the_reserve_compacts_at_half_the_window() -> None:
    """A window no larger than twice the reserve compacts at half the window, so a 16k model still trims."""
    assert compaction.compact_threshold(66_000, None) == 66_000 - 33_000
    assert compaction.compact_threshold(33_000, None) == 16_500
    assert compaction.compact_threshold(16_000, 8_192) == 8_000
    assert compaction.compact_threshold(21_193, 8_192) == 10_596
    history = []
    for _ in range(6):
        history += [_turn("user", 8_000), _turn("assistant", 8_000)]
    assert compaction.should_compact(compaction.context_tokens(history, "hi", None), 16_000, 8_192)
    fitted = compaction.fit_history(list(history), "hi", None, 16_000, max_output=8_192)
    assert 0 < len(fitted) < len(history)
    assert fitted[0]["role"] == "user"
    assert not compaction.should_compact(compaction.context_tokens(fitted, "hi", None), 16_000, 8_192)


def test_the_compared_total_starts_at_the_turn_and_adds_the_replayed_reply() -> None:
    """With a stored measure the check uses the turn's first input, the replayed reply and 4/3 of the new message."""
    history = [_turn("user", 400), _turn("assistant", 800)]
    sent = compaction.context_tokens(history[:-1], "", None)
    last = {"turn_start": 50_000, "total": 90_000, "output": 1_000, "messages_estimate": sent}
    tokens = compaction.compared_tokens(history, "x" * 300, None, overhead=9_000, last=last)
    assert compaction.tail_tokens("x" * 300) == 100
    assert tokens == 50_000 + 200 + 100
    # No measure, a measure with no turn start, or a history that does not end with the measured reply.
    assert compaction.compared_tokens(history, "hi", None, overhead=9_000, last=None) == compaction.context_tokens(
        history, "hi", None, 9_000
    )
    old = {"total": 50_000, "output": 1_000, "messages_estimate": sent}
    assert compaction.compared_tokens(history, "hi", None, overhead=9_000, last=old) == compaction.context_tokens(
        history, "hi", None, 9_000
    )
    assert compaction.compared_tokens(history[:1], "hi", None, last=last) == compaction.context_tokens(
        history[:1], "hi", None
    )


def test_a_large_artifact_turn_does_not_count_its_dropped_arguments() -> None:
    """A turn that wrote a 40k-character artifact replays only a short trace, so the check counts that trace."""
    history = [
        _turn("user", 400),
        {
            "role": "assistant",
            "content": "Done.",
            "tools": [{"tool": "create_artifact", "status": "done", "result": "artifact a1"}],
        },
    ]
    sent = compaction.context_tokens(history[:-1], "", None)
    # The last call held the 40k-character arguments (10k tokens) and the turn wrote them as output.
    last = {"turn_start": 15_000, "total": 25_100, "output": 10_200, "messages_estimate": sent}
    tokens = compaction.compared_tokens(history, "next", None, last=last)
    assert tokens == 15_000 + compaction.entry_tokens(history[-1]) + compaction.tail_tokens("next")
    assert tokens < 25_100 + 10_200 - 20_000


def test_the_compared_total_follows_messages_cleared_since_the_measure() -> None:
    """Older messages that got smaller since the last reply lower the measured total by the same estimate."""
    history = [_turn("user", 4_000), _turn("assistant", 800)]
    sent = compaction.context_tokens(history[:-1], "", None)
    last = {"turn_start": 50_000, "messages_estimate": sent}
    shorter = [_turn("user", 400), history[1]]
    assert compaction.compared_tokens(shorter, "", None, last=last) == 50_000 + 200 - 900


def _results_chat(results: int, chars: int = 4000) -> list[dict[str, Any]]:
    """Build one exchange whose assistant entry holds ``results`` tool results.

    Args:
        results: How many tool calls the assistant entry carries.
        chars: The length of each result.

    Returns:
        A user entry and an assistant entry, oldest first.
    """
    tools = [{"tool": f"t{i}", "status": "done", "result": f"{i}".ljust(chars, "r")} for i in range(results)]
    return [{"role": "user", "content": "go"}, {"role": "assistant", "content": "ok", "tools": tools}]


def _window_clearing_at(tokens: int) -> int:
    """Return a window whose clearing trigger sits just at or below ``tokens``.

    Args:
        tokens: The prompt estimate that must reach the trigger.

    Returns:
        The window.
    """
    return int(tokens / compaction.CLEAR_AT)


def _results(history: list[dict[str, Any]]) -> list[str]:
    """List every tool result in a history, oldest first.

    Args:
        history: History entries.

    Returns:
        The result texts.
    """
    return [call["result"] for entry in history for call in entry.get("tools") or []]


def test_clearing_starts_at_40_percent_or_60k_tokens_before_compaction() -> None:
    """Clearing starts long before compaction: at 40% of the window, capped at 60k tokens for a large window."""
    assert compaction.clear_at(100_000) == 40_000
    assert compaction.clear_at(1_000_000) == 60_000
    assert not compaction.should_compact(66_999, 100_000)
    assert compaction.should_compact(67_000, 100_000)


def test_clearing_leaves_a_history_below_the_trigger_as_it_is_across_turns() -> None:
    """Below the trigger no result is cleared, and the same list comes back each turn, so the cached prefix does not change."""
    history = _results_chat(12)
    window = _window_clearing_at(compaction.context_tokens(history, "hi", None)) + 100

    assert compaction.clear_tool_results(history, "hi", None, window) is history
    longer = [*history, {"role": "user", "content": "next"}]
    assert compaction.clear_tool_results(longer, "hi", None, window) is longer


def test_clearing_clears_the_oldest_batch_and_keeps_the_newest_three() -> None:
    """Above the trigger the oldest five results go as one batch, each placeholder names its tool, and the input is not changed."""
    history = _results_chat(12)
    window = _window_clearing_at(compaction.context_tokens(history, "hi", None))

    cleared = compaction.clear_tool_results(history, "hi", None, window)

    results = _results(cleared)
    assert results[:5] == [compaction.cleared_tool_result(f"t{i}") for i in range(5)]
    assert "t3" in results[3]
    assert results[5:] == _results(history)[5:]
    assert _results(history) == [call["result"] for call in _results_chat(12)[1]["tools"]]
    assert compaction.context_tokens(cleared, "hi", None) < compaction.clear_at(window)


def test_next_turn_just_above_the_trigger_keeps_the_cleared_prefix() -> None:
    """A second turn with one more small result clears the same batch, so the cached prefix stays as it was."""
    history = _results_chat(12)
    window = _window_clearing_at(compaction.context_tokens(history, "hi", None))
    first = compaction.clear_tool_results(history, "hi", None, window)
    next_turn = [
        *history,
        {"role": "user", "content": "more"},
        {"role": "assistant", "content": "ok", "tools": [{"tool": "t12", "status": "done", "result": "small"}]},
    ]

    second = compaction.clear_tool_results(next_turn, "hi", None, window)

    assert second[:2] == first
    assert _results(second)[5:] == _results(next_turn)[5:]


def test_clearing_waits_for_a_full_batch() -> None:
    """Fewer old results than one batch stay in full below the compaction threshold, so each turn does not change the prefix."""
    history = _results_chat(7, chars=40_000)
    window = _window_clearing_at(compaction.context_tokens(history, "hi", None))
    assert not compaction.should_compact(compaction.context_tokens(history, "hi", None), window)

    assert compaction.clear_tool_results(history, "hi", None, window) is history


def test_clearing_never_clears_the_newest_three_results() -> None:
    """When the full batches cannot get below 80%, every older result clears but the newest three stay; compaction comes next."""
    history = _results_chat(12, chars=40_000)

    cleared = compaction.clear_tool_results(history, "hi", None, 40_000, max_output=4_096)

    results = _results(cleared)
    assert results[:9] == [compaction.cleared_tool_result(f"t{i}") for i in range(9)]
    assert results[9:] == _results(history)[9:]
    assert compaction.should_compact(compaction.context_tokens(cleared, "hi", None), 40_000, 4_096)


def test_context_tokens_counts_overhead_summary_and_history() -> None:
    """The estimate adds the measured prompt overhead, the summary turn and each entry."""
    history = [_turn("user", 400), _turn("assistant", 800)]
    base = compaction.context_tokens(history, "", None)
    assert base == 100 + 200
    assert compaction.context_tokens(history, "", None, 9_000) == base + 9_000
    assert compaction.context_tokens(history, "y" * 40, "s" * 400) > base + 10 + 100


def test_find_cut_keeps_recent_tokens_and_cuts_at_a_user_turn() -> None:
    """The cut keeps about the newest 20000 tokens and always starts at a user entry."""
    history = []
    for _ in range(20):
        history += [_turn("user", 400), _turn("assistant", 3600, tools=8)]

    cut = compaction.find_cut(history)

    assert 0 < cut < len(history)
    assert history[cut]["role"] == "user"
    kept = sum(compaction.entry_tokens(e) for e in history[cut:])
    assert kept >= compaction.KEEP_RECENT_TOKENS - compaction.entry_tokens(history[cut - 1]) - 2000


def test_find_cut_never_splits_a_tool_call_from_its_result() -> None:
    """An assistant entry with tool calls stays whole: the cut lands on the next user entry."""
    history = [_turn("user", 40), _turn("assistant", 200, tools=8), _turn("user", 40), _turn("assistant", 40)]
    # The walk back passes the keep budget inside the tool-call entry (index 1).
    keep = compaction.entry_tokens(history[3]) + compaction.entry_tokens(history[2]) + 5

    cut = compaction.find_cut(history, keep)

    assert cut == 2
    assert history[cut - 1]["tools"]


def test_find_cut_is_zero_when_everything_fits() -> None:
    """A short chat has nothing to summarize."""
    assert compaction.find_cut([_turn("user", 40), _turn("assistant", 40)]) == 0


def test_manual_cut_summarizes_all_but_the_last_exchange_of_a_short_chat() -> None:
    """``/compact`` on a short chat keeps only the latest user turn and its reply."""
    history = [_turn("user", 40), _turn("assistant", 40), _turn("user", 40), _turn("assistant", 40)]
    assert compaction.manual_cut(history) == 2
    assert compaction.manual_cut(history[:2]) == 0


def test_manual_cut_keeps_the_last_exchange_when_one_reply_fills_the_budget() -> None:
    """One huge last reply leaves no user entry in the keep budget; the cut still keeps that exchange."""
    history = [_turn("user", 40), _turn("assistant", 40), _turn("user", 40), _turn("assistant", 90000)]
    assert compaction.find_cut(history) == len(history)
    assert compaction.manual_cut(history) == 2


def test_serialize_conversation_labels_turns_and_truncates_tool_results() -> None:
    """Turns become [User]/[Assistant] blocks; a tool result is cut to 2000 characters."""
    text = compaction.serialize_conversation(
        [
            {"role": "user", "content": "fix the bug"},
            {
                "role": "assistant",
                "content": "Done.",
                "tool_calls": [
                    {"tool": "read_file", "status": "done", "result": "a" * 3000},
                    {"tool": "run", "status": "error", "result": "boom"},
                ],
            },
        ]
    )

    assert text.startswith("[User]: fix the bug\n\n[Assistant tool calls]: read_file(); run()")
    assert "[Tool result]: " + "a" * 2000 + "\n[... truncated]" in text
    assert "a" * 2001 not in text
    assert "[Tool result (error)]: boom" in text
    assert text.endswith("[Assistant]: Done.")


def test_summary_is_iterative_and_follows_instructions() -> None:
    """A previous summary switches to the update prompt; /compact instructions add a focus line."""
    lm = _FakeLM()
    turns = [{"role": "user", "content": "next step"}]

    first = compaction.summarize(lm, turns, previous_summary=None, instructions=None, window=128_000)
    compaction.summarize(lm, turns, previous_summary=first, instructions="keep the metric code", window=128_000)

    fresh, update = lm.calls[0][1]["content"], lm.calls[1][1]["content"]
    assert lm.calls[0][0]["content"] == compaction.SUMMARIZATION_SYSTEM_PROMPT
    assert fresh.endswith(compaction.SUMMARIZATION_PROMPT)
    assert "<previous-summary>" not in fresh
    assert f"<previous-summary>\n{first}\n</previous-summary>" in update
    assert compaction.UPDATE_SUMMARIZATION_PROMPT in update
    assert update.endswith("Additional focus: keep the metric code")


def test_summary_call_on_the_managed_gateway_marks_its_prompt_cache() -> None:
    """The summary call goes through the dispatcher's prompt-cache marks, like the agent's own calls."""
    lm = _FakeLM()
    lm.model = "litellm_proxy/anthropic/claude-test"

    compaction.summarize(
        lm, [{"role": "user", "content": "hi"}], previous_summary=None, instructions=None, window=128_000
    )

    system = lm.calls[0][0]["content"]
    assert system == [
        {"type": "text", "text": compaction.SUMMARIZATION_SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}
    ]


def test_summarize_reads_dict_outputs_and_rejects_empty_text() -> None:
    """A dict output gives its text; an empty answer raises CompactionError."""
    turns = [{"role": "user", "content": "hi"}]
    assert (
        compaction.summarize(_FakeLM({"text": " S "}), turns, previous_summary=None, instructions=None, window=128_000)
        == "S"
    )
    with pytest.raises(compaction.CompactionError):
        compaction.summarize(_FakeLM(""), turns, previous_summary=None, instructions=None, window=128_000)


def test_summarize_trims_the_oldest_text_to_fit_the_window() -> None:
    """A conversation larger than the window loses its oldest text, never its newest."""
    lm = _FakeLM()
    turns = [{"role": "user", "content": "old" + "x" * 200_000}, {"role": "user", "content": "newest"}]

    compaction.summarize(lm, turns, previous_summary=None, instructions=None, window=40_000)

    prompt = lm.calls[0][1]["content"]
    assert "newest" in prompt
    assert "[User]: old" not in prompt
    assert compaction.estimate_tokens(prompt) <= 40_000 - compaction.reserve_tokens(40_000)


def test_history_is_summary_pair_then_kept_turns() -> None:
    """The agent gets the summary as a user/assistant pair, then the kept entries."""
    kept = [_turn("user", 10), _turn("assistant", 10)]

    history = compaction.history_with_summary("## Goal\nShip it.", kept)

    summary = compaction.SUMMARY_PREFIX + "## Goal\nShip it." + compaction.SUMMARY_SUFFIX
    assert history[0] == {"role": "user", "content": summary, "model_parts": [[0, len(summary)]]}
    assert history[1] == {"role": "assistant", "content": compaction.SUMMARY_ACK}
    assert history[2:] == kept
    assert compaction.history_with_summary(None, kept) == kept


def test_fit_history_drops_the_oldest_turns_at_user_boundaries() -> None:
    """The fallback keeps the newest turns that fit, starting at a user entry."""
    history = []
    for _ in range(10):
        history += [_turn("user", 4000), _turn("assistant", 4000)]

    fitted = compaction.fit_history(history, "hi", None, 40_000)

    assert fitted
    assert fitted[0]["role"] == "user"
    assert fitted == history[len(history) - len(fitted) :]
    assert not compaction.should_compact(compaction.context_tokens(fitted, "hi", None), 40_000)


def test_each_non_ascii_character_counts_as_one_token() -> None:
    """Hebrew and CJK text costs about one token for each character, not one for four."""
    assert compaction.estimate_tokens("abcd") == 1
    assert compaction.estimate_tokens("שלום") == 4
    assert compaction.estimate_tokens("你好ab") == 3
    hebrew = [{"role": "user", "content": "ש" * 40000}]
    assert compaction.should_compact(compaction.context_tokens(hebrew, "", None), 60_000)


def test_summary_trim_counts_non_ascii_text_by_its_tokens() -> None:
    """The trimmed conversation of a Hebrew chat fits the window by the same estimate."""
    calls: list[list[dict[str, str]]] = []

    def lm(*, messages: list[dict[str, str]]) -> list[str]:
        """Record the call and return a summary.

        Args:
            messages: The summary call's messages.

        Returns:
            One summary.
        """
        calls.append(messages)
        return ["## Goal\nok"]

    compaction.summarize(
        lm, [{"role": "user", "content": "ש" * 80000}], previous_summary=None, instructions=None, window=40_000
    )
    prompt = calls[0][1]["content"]
    assert compaction.estimate_tokens(prompt) <= 40_000 - compaction.reserve_tokens(40_000)
    assert prompt.count("ש") > 20_000


def test_large_windows_keep_pi_budgets() -> None:
    """A window of 80k tokens or more uses Pi's reserve and kept budget unchanged."""
    assert compaction.reserve_tokens(128_000) == compaction.RESERVE_TOKENS
    assert compaction.keep_tokens(128_000) == compaction.KEEP_RECENT_TOKENS


def test_small_window_compaction_frees_room_for_the_next_turn() -> None:
    """At a 32k window the kept turns and the summary fit, so the next turn does not compact again."""
    window, max_output = 32_000, 4_096
    history = []
    for _ in range(8):
        history += [_turn("user", 4000), _turn("assistant", 4000)]
    assert compaction.should_compact(compaction.context_tokens(history, "hi", None), window, max_output)

    cut = compaction.manual_cut(history, compaction.keep_tokens(window))

    assert 0 < cut < len(history)
    assert compaction.shrinks_prompt(history, cut)
    summary = "s" * 4000
    assert not compaction.should_compact(compaction.context_tokens(history[cut:], "hi", summary), window, max_output)


def test_folding_a_short_exchange_does_not_shrink_the_prompt() -> None:
    """A cut that folds fewer tokens than a summary takes is skipped."""
    history = [_turn("user", 400), _turn("assistant", 400), _turn("user", 40_000)]

    assert not compaction.shrinks_prompt(history, 2)
    assert compaction.shrinks_prompt(history, 3)


def test_summary_is_cut_to_the_request_limit() -> None:
    """A summary longer than the request fields allow is cut, so the next turn can send it back."""
    summary = compaction.summarize(
        _FakeLM("x" * (compaction.SUMMARY_MAX_CHARS + 50)),
        [{"role": "user", "content": "hi"}],
        previous_summary=None,
        instructions=None,
        window=128_000,
    )

    assert len(summary) == compaction.SUMMARY_MAX_CHARS
