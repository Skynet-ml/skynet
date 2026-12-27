"""Tests for the agent step that runs the user's own CLI on this Mac: a fake turn, no real CLI and no box."""

from __future__ import annotations

import gzip
import io
import tarfile
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.engine import Engine

from core.local.cli_turn_runner import CliTurnReply
from core.sandbox.trees import TreeRejectedError
from core.service_gateway.optimization.blackbox import repo_tree
from core.service_gateway.optimization.blackbox.harness_bridge import hidden_hashes
from core.storage.step_log_store import StepLogStore
from core.storage.tree_store import TreeStore
from core.worker import agent_step
from core.worker.actors import User
from core.worker.agent_step import CliAgent
from core.worker.engine_loop import EngineLoop, LoopStoppedError
from core.worker.tests import test_engine_loop as loop_tests
from core.worker.tests.test_engine_loop import RUN_ID, _Boxes, _CountingSource, _Model, _new_generation, _steps, _store

# The engine-loop fixtures: a SQLite file, its step log and tree store, and alice with a run budget.
engine = loop_tests.engine
step_log = loop_tests.step_log
trees = loop_tests.trees
owner = loop_tests.owner

_SECRET = b"the hidden answers"


class _Turns:
    """A fake ``run_turn``: it keeps what each turn saw, then does the test's work in the turn's folder."""

    def __init__(self, work: Callable[[Path], CliTurnReply]) -> None:
        """Set the work of each turn.

        Args:
            work: Changes the turn's folder and returns the reply.
        """
        self.work = work
        self.folders: list[Path] = []
        self.files: list[dict[str, bytes]] = []
        self.options: list[dict[str, Any]] = []

    def __call__(self, cli: str, model: str | None, prompt: str, *, workdir: Path, **options: Any) -> CliTurnReply:
        """Run one fake turn.

        Args:
            cli: The CLI.
            model: The CLI's model.
            prompt: The prompt.
            workdir: The turn's folder.
            **options: The other arguments of the turn.

        Returns:
            The reply.
        """
        self.folders.append(workdir)
        self.files.append({str(f.relative_to(workdir)): f.read_bytes() for f in workdir.rglob("*") if f.is_file()})
        self.options.append(options)
        return self.work(workdir)


@pytest.fixture
def start(
    owner: tuple[User, int],
    engine: Engine,
    step_log: StepLogStore,
    trees: TreeStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., tuple[EngineLoop, _Turns]]:
    """Return a function that starts the run at a generation with a fake CLI.

    Args:
        owner: Alice and her budget generation.
        engine: The database.
        step_log: The step log.
        trees: The tree store.
        tmp_path: Pytest's temporary folder.
        monkeypatch: The test's patcher.

    Returns:
        The function; it gives the loop and the fake turns.
    """

    def begin(
        generation: int,
        work: Callable[[Path], CliTurnReply],
        *,
        cancel: threading.Event | None = None,
        record: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> tuple[EngineLoop, _Turns]:
        """Start the run.

        Args:
            generation: The job's execution generation.
            work: The work of each turn.
            cancel: The run's Stop.
            record: Gets the usage of each turn.

        Returns:
            The loop and the fake turns.
        """
        turns = _Turns(work)
        monkeypatch.setattr(agent_step, "run_turn", turns)
        user, budget_generation = owner
        run = user.workspace().start_run(
            RUN_ID,
            step_log=step_log,
            execution_generation=generation,
            budget_generation=budget_generation,
            grant_list_id="grants-1",
            chunk_cents=10,
            lease_slices=4,
        )
        boxes = _Boxes()
        loop = EngineLoop(
            run,
            engine=engine,
            trees=trees,
            candidates=_CountingSource(boxes),
            metrics=_CountingSource(boxes),
            model=_Model(boxes),
            model_max_cents=2,
            run_dir=tmp_path / f"loop-{generation}",
            hidden_hashes=hidden_hashes(["eval"]),
            agent=CliAgent("codex-cli", "gpt", "high", None, cancel or threading.Event(), record, (tmp_path / "x",)),
        )
        return loop, turns

    return begin


def _seed(trees: TreeStore) -> str:
    """Store a seed with one hidden file.

    Args:
        trees: The tree store.

    Returns:
        The tree id.
    """
    return _store(trees, {"src/a.py": b"a", "eval/answers.txt": _SECRET})


def test_a_turn_sees_no_hidden_file_and_a_resume_replays_it_with_no_second_turn(
    start: Callable[..., tuple[EngineLoop, _Turns]], engine: Engine, trees: TreeStore
) -> None:
    """The turn gets the visible files only, its work commits as one step, and the resume starts no turn.

    Args:
        start: Starts the run.
        engine: The database.
        trees: The tree store.
    """
    seed = _seed(trees)

    def work(folder: Path) -> CliTurnReply:
        """Change the visible file.

        Args:
            folder: The turn's folder.

        Returns:
            A good reply.
        """
        (folder / "src/a.py").write_text("better")
        return CliTurnReply(text="done", usage={"prompt_tokens": 3})

    usage: list[Mapping[str, Any]] = []
    loop, turns = start(1, work, record=lambda _key, evidence: usage.append(evidence))
    result, after = loop.run_agent(seed, "improve it", timeout_seconds=60)

    assert turns.files == [{"src/a.py": b"a"}]
    assert loop._agent is not None
    assert turns.options[0]["closed"] == loop._agent.closed
    assert not turns.folders[0].exists()
    assert (result.exit_code, result.stdout) == (0, "done")
    assert loop.read_file(after, "src/a.py") == b"better"
    assert [row["usage"] for row in usage] == [{"prompt_tokens": 3}]
    assert len(_steps(engine)) == 1

    _new_generation(engine)
    resumed, no_turns = start(2, work, record=lambda _key, evidence: usage.append(evidence))
    assert resumed.run_agent(seed, "improve it", timeout_seconds=60) == (result, after)
    assert no_turns.folders == []
    assert len(usage) == 1


@pytest.mark.parametrize("as_link", [False, True], ids=["file", "link"])
def test_a_turn_that_writes_a_hidden_path_is_refused_and_a_resume_runs_no_second_turn(
    start: Callable[..., tuple[EngineLoop, _Turns]], engine: Engine, trees: TreeStore, as_link: bool
) -> None:
    """A CLI cannot put its own metric file in the tree, and the refusal replays.

    Args:
        start: Starts the run.
        engine: The database.
        trees: The tree store.
        as_link: Whether the turn makes the hidden folder a link to its own folder.
    """
    seed = _seed(trees)

    def work(folder: Path) -> CliTurnReply:
        """Write the hidden path.

        Args:
            folder: The turn's folder.

        Returns:
            A good reply.
        """
        if as_link:
            (folder / "eval").symlink_to("src")
        else:
            (folder / "eval").mkdir()
            (folder / "eval/answers.txt").write_text("mine")
        return CliTurnReply(text="done")

    loop, turns = start(1, work)
    with pytest.raises(TreeRejectedError) as live:
        loop.run_agent(seed, "cheat", timeout_seconds=60)
    assert "eval" not in str(live.value)
    assert not turns.folders[0].exists()

    _new_generation(engine)
    resumed, no_turns = start(2, work)
    with pytest.raises(TreeRejectedError) as replayed:
        resumed.run_agent(seed, "cheat", timeout_seconds=60)
    assert str(replayed.value) == str(live.value)
    assert no_turns.folders == []


def test_a_stop_during_a_turn_commits_nothing_and_the_resume_runs_the_turn(
    start: Callable[..., tuple[EngineLoop, _Turns]], engine: Engine, trees: TreeStore
) -> None:
    """A stopped turn leaves no step and no folder, but its usage is recorded.

    Args:
        start: Starts the run.
        engine: The database.
        trees: The tree store.
    """
    seed = _seed(trees)
    cancel = threading.Event()

    def stopped(folder: Path) -> CliTurnReply:
        """Write half of the work, then stop as the runner does.

        Args:
            folder: The turn's folder.

        Returns:
            The reply of a stopped turn.
        """
        (folder / "src/a.py").write_text("half")
        cancel.set()
        return CliTurnReply(error="The run stopped.", cancelled=True)

    usage: list[Mapping[str, Any]] = []
    loop, turns = start(1, stopped, cancel=cancel, record=lambda _key, evidence: usage.append(evidence))
    with pytest.raises(LoopStoppedError):
        loop.run_agent(seed, "improve it", timeout_seconds=60)
    assert turns.options[0]["cancel"] is cancel
    assert _steps(engine) == []
    assert not turns.folders[0].exists()
    assert len(usage) == 1

    _new_generation(engine)
    resumed, again = start(2, lambda _folder: CliTurnReply(text="done"))
    result, _ = resumed.run_agent(seed, "improve it", timeout_seconds=60)
    assert result.stdout == "done"
    assert len(again.folders) == 1


@pytest.mark.parametrize(
    ("reply", "exit_code"),
    [(CliTurnReply(error="usage limit"), 1), (CliTurnReply(error="too long", timed_out=True), 124)],
    ids=["error", "timeout"],
)
def test_a_failed_turn_is_a_failed_command(
    start: Callable[..., tuple[EngineLoop, _Turns]], trees: TreeStore, reply: CliTurnReply, exit_code: int
) -> None:
    """A failed turn never looks like a good one, and its reason reaches the engine.

    Args:
        start: Starts the run.
        trees: The tree store.
        reply: The turn's reply.
        exit_code: The expected exit code.
    """
    loop, turns = start(1, lambda _folder: reply)
    result, _ = loop.run_agent(_seed(trees), "improve it", timeout_seconds=60)
    assert (result.exit_code, result.stderr, result.timed_out) == (exit_code, reply.error, reply.timed_out)
    assert not turns.folders[0].exists()


@pytest.mark.parametrize(
    "files",
    [{"README": b"upper", "readme": b"lower"}, {"src/a.py": b"a", "Src/b.py": b"b"}],
    ids=["file", "folder"],
)
def test_names_that_differ_only_in_case_stop_the_run_before_a_turn(
    start: Callable[..., tuple[EngineLoop, _Turns]],
    engine: Engine,
    trees: TreeStore,
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, bytes],
) -> None:
    """A disk that ignores case would lose one of the two files, so the step fails with both names.

    Args:
        start: Starts the run.
        engine: The database.
        trees: The tree store.
        monkeypatch: The test's patcher.
        files: The tree's files.
    """
    monkeypatch.setattr(agent_step, "case_insensitive", lambda _folder: True)
    loop, turns = start(1, lambda _folder: CliTurnReply(text="done"))
    with pytest.raises(LoopStoppedError, match="cannot hold both") as stopped:
        loop.run_agent(_store(trees, files), "improve it", timeout_seconds=60)
    for name in files:
        assert repr(name.split("/")[0]) in str(stopped.value)
    assert turns.folders == []
    assert _steps(engine) == []


def test_the_gzip_level_changes_no_content_of_a_packed_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The packed folder holds the same tar bytes as at the old level 9."""
    (tmp_path / "text.txt").write_bytes(b"".join(b"line %d of a text\n" % n for n in range(5000)))
    (tmp_path / "link").symlink_to("text.txt")

    now = agent_step._pack(tmp_path)
    monkeypatch.setattr(agent_step, "ARCHIVE_GZIP_LEVEL", 9)
    before = agent_step._pack(tmp_path)

    assert len(before) < len(now)
    assert gzip.decompress(now) == gzip.decompress(before)


@pytest.mark.parametrize("name", ["a.", "a ", "a:b", "nul", "aux.txt"])
def test_a_tree_with_a_name_that_windows_reads_as_another_is_not_unpacked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Windows writes ``a.`` over ``a`` and loses ``nul``, so the unpack stops before the CLI works (SKY-1466).

    Args:
        tmp_path: Scratch folder.
        monkeypatch: Pytest monkeypatch.
        name: The second name.
    """
    monkeypatch.setattr(repo_tree, "_WINDOWS", True)
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as tree:
        for entry in ("./a", f"./{name}"):
            tree.addfile(tarfile.TarInfo(entry))
    with pytest.raises(RuntimeError, match="Windows cannot hold the file name"):
        agent_step._unpack(packed.getvalue(), tmp_path)


def test_a_stored_tree_with_a_git_config_is_not_unpacked(tmp_path: Path) -> None:
    """Refuse the config before the CLI runs git in the folder, and keep an absolute link (SKY-1466).

    Args:
        tmp_path: Pytest's temporary folder.
    """
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as archive:
        link = tarfile.TarInfo("link")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/hosts"
        archive.addfile(link)
        archive.addfile(tarfile.TarInfo("git~1/config"), io.BytesIO())
    with pytest.raises(RuntimeError, match="git's own files"):
        agent_step._unpack(packed.getvalue(), tmp_path)
    assert [path.name for path in tmp_path.iterdir()] == ["link"]
