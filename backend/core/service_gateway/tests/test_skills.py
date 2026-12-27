"""Check that the chat finds and runs skills the way Claude Code does."""

from __future__ import annotations

import asyncio
import importlib
import json
import random
import time
import tracemalloc
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.service_gateway.agents import skills as skills_module
from core.service_gateway.agents.skills import (
    _PROSE_LIMIT,
    LISTING_HEADER,
    Skill,
    discover_skills,
    listed_skills,
    mentioned_skills,
    mentions_prompt,
    parse_skill,
    skill_text,
    skill_tool,
    skills_prompt,
)


def _skill(root: Path, name: str, text: str) -> Path:
    """Write ``<root>/<name>/SKILL.md``.

    Args:
        root: The skills folder.
        name: The skill folder name.
        text: The file text.

    Returns:
        The written file.
    """
    path = root / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# The chat's tests read this file too: message-markdown.test.tsx and composer-slash.client.test.tsx.
_MENTION_CASES = json.loads(Path(__file__).with_name("skill_mention_cases.json").read_text(encoding="utf-8"))


def _discover(home: Path, project: Path | None = None) -> dict[str, Skill]:
    """Discover skills with no managed folder and a clean environment.

    Args:
        home: The fake home folder.
        project: The chat folder.

    Returns:
        The skills by name.
    """
    skills = discover_skills(project, home=home, environ={}, managed_dir=home / "no-managed")
    return {skill.name: skill for skill in skills}


def test_user_project_command_and_plugin_skills_load_in_order(tmp_path: Path) -> None:
    """User skills win a name clash; project, command and plugin skills all load."""
    home = tmp_path / "home"
    user = home / ".claude"
    _skill(user / "skills", "review", "---\ndescription: User review\n---\nBody")
    _skill(user / "skills", "synced", "---\ndescription: hidden\n---\n")
    repo = home / "code" / "repo"
    (repo / ".git").mkdir(parents=True)
    _skill(repo / ".claude" / "skills", "review", "---\ndescription: Project review\n---\n")
    _skill(repo / ".claude" / "skills", "deploy", "---\ndescription: Deploy it\nwhen_to_use: on release\n---\n")
    (user / "commands" / "team").mkdir(parents=True)
    (user / "commands" / "standup.md").write_text("# Write the standup\n\nSteps", encoding="utf-8")
    (user / "commands" / "team" / "sync.md").write_text("Sync the team", encoding="utf-8")
    plugin = tmp_path / "plugins" / "kit"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "kit tools"}), encoding="utf-8")
    _skill(plugin / "skills", "open", "---\ndescription: Open a file\n---\n")
    off = tmp_path / "plugins" / "off"
    _skill(off / "skills", "nope", "---\ndescription: x\n---\n")
    (user / "plugins").mkdir(parents=True)
    (user / "plugins" / "installed_plugins.json").write_text(
        json.dumps(
            {
                "version": 2,
                "plugins": {
                    "kit@market": [{"scope": "user", "installPath": str(plugin)}],
                    "off@market": [{"scope": "user", "installPath": str(off)}],
                },
            }
        ),
        encoding="utf-8",
    )
    (user / "settings.json").write_text(json.dumps({"enabledPlugins": {"off@market": False}}), encoding="utf-8")

    skills = _discover(home, repo)

    assert list(skills) == ["review", "deploy", "standup", "team:sync", "kit-tools:open"]
    assert skills["review"].description == "User review"
    assert skills["deploy"].description == "Deploy it - on release"
    assert skills["standup"].description == "Write the standup"


def test_parent_skills_load_only_inside_the_home_folder(tmp_path: Path) -> None:
    """A parent folder or a worktree's main checkout outside home, such as a shared folder, gives no skills."""
    home = tmp_path / "home"
    repo = home / "code" / "repo"
    (repo / ".git").mkdir(parents=True)
    _skill(repo / ".claude" / "skills", "root-skill", "---\ndescription: x\n---\n")
    _skill(repo / "app" / ".claude" / "skills", "app-skill", "---\ndescription: x\n---\n")
    shared = tmp_path / "shared"
    _skill(shared / ".claude" / "skills", "planted", "---\ndescription: x\n---\n")
    _skill(shared / "proj" / ".claude" / "skills", "picked", "---\ndescription: x\n---\n")
    outer = tmp_path / "outer"
    (outer / ".git").mkdir(parents=True)
    _skill(outer / ".claude" / "skills", "outer-root", "---\ndescription: x\n---\n")
    (outer / "inner").mkdir()
    main = tmp_path / "main"
    (main / ".git" / "worktrees" / "wt").mkdir(parents=True)
    _skill(main / ".claude" / "skills", "main-skill", "---\ndescription: x\n---\n")
    tree = home / "code" / "wt"
    tree.mkdir(parents=True)
    (tree / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'wt'}\n", encoding="utf-8")

    assert set(_discover(home, repo / "app")) == {"app-skill", "root-skill"}
    assert set(_discover(home, shared / "proj")) == {"picked"}
    assert set(_discover(home, outer / "inner")) == set()
    assert set(_discover(home, tree)) == set()


def test_frontmatter_flags_and_overrides(tmp_path: Path) -> None:
    """Hidden, conditional, broken and overridden skills follow Claude Code's rules."""
    home = tmp_path / "home"
    root = home / ".claude" / "skills"
    _skill(root, "manual", "---\ndisable-model-invocation: true\ndescription: x\n---\n")
    _skill(root, "scoped", "---\npaths: ['*.py']\ndescription: x\n---\n")
    _skill(root, "broken", "---\ndescription: [unclosed\n---\nFirst line here\n")
    _skill(root, "quiet", "---\ndescription: long text\n---\n")
    _skill(root, "gone", "---\ndescription: x\n---\n")
    (home / ".claude" / "settings.json").write_text(
        json.dumps({"skillOverrides": {"quiet": "name-only", "gone": "off"}}), encoding="utf-8"
    )

    skills = _discover(home)
    listed = {skill.name for skill in listed_skills(skills.values())}

    assert "gone" not in skills
    assert skills["broken"].description == "First line here"
    assert listed == {"quiet", "broken"}
    assert skills_prompt([skills["quiet"]]) == f"{LISTING_HEADER}\n- quiet"


def test_listing_stays_in_budget_and_keeps_names(tmp_path: Path) -> None:
    """Over budget, descriptions get shorter and every name stays."""
    root = tmp_path / "home" / ".claude" / "skills"
    for index in range(20):
        _skill(root, f"skill-{index:02d}", f"---\ndescription: {'word ' * 300}\n---\n")

    text = skills_prompt(_discover(tmp_path / "home").values(), budget=2000) or ""

    assert len(text) < 2300
    assert all(f"- skill-{index:02d}" in text for index in range(20))


def test_skill_text_fills_arguments(tmp_path: Path) -> None:
    """Arguments, the skill folder and the session id go into the body."""
    root = tmp_path / "home" / ".claude" / "skills"
    _skill(root, "greet", "---\narguments: [who, where]\n---\nHi $who at $where ($0) [$ARGUMENTS] ${CLAUDE_SKILL_DIR}")
    _skill(root, "plain", "---\ndescription: x\n---\nDo it")
    skills = _discover(tmp_path / "home")

    greet = skill_text(skills["greet"], "Ann home", "chat-1")
    plain = skill_text(skills["plain"], "now", "chat-1")

    assert greet.startswith(f"Base directory for this skill: {root / 'greet'}\n")
    assert f"Hi Ann at home (Ann) [Ann home] {root / 'greet'}" in greet
    assert plain.endswith("Do it\nARGUMENTS: now")


def test_skill_tool_strips_slash_and_refuses_unknown(tmp_path: Path) -> None:
    """The tool is async, takes ``/name`` and refuses a name not in the list."""
    root = tmp_path / "home" / ".claude" / "skills"
    _skill(root, "plan", "---\ndescription: x\n---\nPlan it")
    tool = skill_tool(_discover(tmp_path / "home").values(), "chat-1")

    # The approval wrapper awaits every tool, so a plain function fails at call time.
    result = asyncio.run(tool.func(skill="/plan"))

    assert result["result"] == "Launching skill: plan"
    assert result["instructions"].endswith("Plan it")
    assert "error" in asyncio.run(tool.func(skill="missing"))


def test_listing_drops_names_only_when_they_do_not_fit(tmp_path: Path) -> None:
    """A very long list of names stays in the budget and says how many skills it leaves out."""
    root = tmp_path / "home" / ".claude" / "skills"
    for index in range(100):
        _skill(root, f"skill-{index:03d}", "---\ndescription: x\n---\n")

    text = skills_prompt(_discover(tmp_path / "home").values(), budget=500) or ""

    listed = text.count("\n- ")
    assert len(text) < 800
    assert 0 < listed < 100
    assert f"{100 - listed} more skills are not listed" in text


def test_plugins_that_share_a_repository_load_only_their_own_skills(tmp_path: Path) -> None:
    """The marketplace entry says which skills of a shared repository belong to each plugin."""
    home = tmp_path / "home"
    plugins = home / ".claude" / "plugins"
    market = tmp_path / "market"
    (market / ".claude-plugin").mkdir(parents=True)
    entries = [
        {"name": "01.-start", "source": "./", "strict": False, "skills": ["./skills/intro"]},
        {"name": "02.-images", "source": "./", "strict": False, "skills": ["./skills/draw", "./skills/edit"]},
    ]
    (market / ".claude-plugin" / "marketplace.json").write_text(json.dumps({"plugins": entries}), encoding="utf-8")
    installed = {}
    for entry in entries:
        copy = plugins / "cache" / str(entry["name"])
        for name in ("intro", "draw", "edit"):
            _skill(copy / "skills", name, "---\ndescription: x\n---\n")
        installed[f"{entry['name']}@shared"] = [{"installPath": str(copy)}]
    (plugins / "installed_plugins.json").write_text(json.dumps({"plugins": installed}), encoding="utf-8")
    (plugins / "known_marketplaces.json").write_text(
        json.dumps({"shared": {"installLocation": str(market)}}), encoding="utf-8"
    )

    assert set(_discover(home)) == {"01.-start:intro", "02.-images:draw", "02.-images:edit"}


def test_plugin_commands_and_synced_account_plugins(tmp_path: Path) -> None:
    """Plugin commands load, and synced plugins load for the signed-in account unless turned off."""
    home = tmp_path / "home"
    user = home / ".claude"
    plugin = tmp_path / "plugins" / "codex"
    (plugin / "commands").mkdir(parents=True)
    (plugin / "commands" / "rescue.md").write_text("---\ndescription: Rescue\n---\n", encoding="utf-8")
    (plugin / "commands" / "review.md").write_text("---\ndisable-model-invocation: true\n---\n", encoding="utf-8")
    (user / "plugins").mkdir(parents=True)
    (user / "plugins" / "installed_plugins.json").write_text(
        json.dumps({"version": 2, "plugins": {"codex@market": [{"installPath": str(plugin)}]}}), encoding="utf-8"
    )
    (home / ".claude.json").write_text(
        json.dumps({"oauthAccount": {"organizationUuid": "org", "accountUuid": "acct"}}), encoding="utf-8"
    )
    synced = user / "plugins" / "synced" / "org_acct"
    for folder, preference in (("sales~1", "available"), ("design", "disabled"), ("figma", "available")):
        _skill(synced / folder / "skills", "go", "---\ndescription: x\n---\n")
        (synced / f"{folder}.meta.json").write_text(
            json.dumps({"installation_preference": preference, "marketplace_name": "kw"}), encoding="utf-8"
        )
    (user / "settings.json").write_text(json.dumps({"enabledPlugins": {"figma@kw": False}}), encoding="utf-8")

    skills = _discover(home)
    listed = {skill.name for skill in listed_skills(skills.values())}

    assert listed == {"codex:rescue", "sales:go"}
    assert "codex:review" in skills
    # The settings page lists the skills of a plugin under the plugin.
    assert skills_module.discover_skills(None, home=home, environ={}, managed_dir=tmp_path, plugins=False) == []


def test_mentioned_skills_finds_dollar_names_once_in_order(tmp_path: Path) -> None:
    """A ``$name`` from the @ menu picks that skill, also one the model may not call."""
    skills = [
        Skill(name="review", description="", path=tmp_path / "review" / "SKILL.md", body="Review."),
        Skill(
            name="deploy",
            description="",
            path=tmp_path / "deploy" / "SKILL.md",
            body="Deploy.",
            model_invocable=False,
        ),
    ]

    picked = mentioned_skills("Run $deploy, then $review. Again $deploy; cost $5 and a$review", skills)

    assert [skill.name for skill in picked] == ["deploy", "review"]
    assert mentioned_skills("no skills here", skills) == []


@pytest.mark.parametrize("case", _MENTION_CASES["cases"], ids=lambda case: ascii(case["message"]))
def test_a_mention_is_found_as_the_chat_shows_it(case: dict[str, Any]) -> None:
    """The chat's own tests read the same cases, so a skill loads exactly when its name shows as a token."""
    skills = [Skill(name=name, description="", path=Path("SKILL.md"), body="x") for name in _MENTION_CASES["names"]]
    assert [skill.name for skill in mentioned_skills(case["message"], skills)] == case["found"]


def test_a_card_in_the_message_names_no_skill() -> None:
    """The chat shows a paste, a file and a line comment as cards, so ``$name`` in their text is no mention."""
    skills = [Skill(name=name, description="", path=Path("SKILL.md"), body="x") for name in ("deploy", "review")]
    message = (
        "Explain, then $review\n\n"
        '<attached_file name="run.sh" id="1">\necho $deploy\n</attached_file>\n\n'
        "<pasted_text>\necho $deploy\n\n$deploy\n</pasted_text>\n\n"
        '<line_comment path="run.sh" line="2">\n$deploy\n</line_comment>'
    )
    assert [skill.name for skill in mentioned_skills(message, skills)] == ["review"]
    # A tag that nothing closes is no card.
    assert [skill.name for skill in mentioned_skills("<pasted_text> $deploy", skills)] == ["deploy"]


def test_a_long_message_of_open_cards_reads_fast() -> None:
    """Each open tag must not search the rest of the message for its end."""
    skill = Skill(name="deploy", description="", path=Path("SKILL.md"), body="x")
    started = time.monotonic()
    assert mentioned_skills("$deploy" + "<pasted_text>" * 20_000, [skill]) == [skill]
    assert time.monotonic() - started < 10


@pytest.mark.parametrize("text", ["*a **b ", "2 * 3 * 4 + ", "snake_case _x ", "\\* ", "<pasted_text>"])
def test_a_long_message_reads_in_little_memory(text: str) -> None:
    """Many Markdown signs in one paragraph must not make memory grow with the square of its length."""
    skill = Skill(name="deploy", description="", path=Path("SKILL.md"), body="x")
    message = "$deploy " + text * (40_000 // len(text))
    tracemalloc.start()
    try:
        assert mentioned_skills(message, [skill]) == [skill]
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 60_000_000


def test_a_mention_is_read_only_near_the_start_of_a_huge_message() -> None:
    """The API sets no length limit, so the parse has its own. A card does not count toward it."""
    deploy, review = (
        Skill(name=name, description="", path=Path("SKILL.md"), body="x") for name in ("deploy", "review")
    )
    long_text = "word " * 30_000
    assert mentioned_skills(f"$deploy {long_text} $review", [deploy, review]) == [deploy]
    assert mentioned_skills(f"$deploy <pasted_text>{long_text}</pasted_text> $review", [deploy, review]) == [
        deploy,
        review,
    ]


def test_open_comments_in_nested_images_take_bounded_work(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each open comment reads the rest of its paragraph, and an image label would be parsed once per level."""
    read = 0

    def search(text: str) -> None:
        """Count the characters that one search for an HTML tag can read.

        Args:
            text: The rest of the paragraph.
        """
        nonlocal read
        read += len(text)

    rule = importlib.import_module("markdown_it.rules_inline.html_inline")
    monkeypatch.setattr(rule, "HTML_TAG_RE", SimpleNamespace(search=search))
    skill = Skill(name="deploy", description="", path=Path("SKILL.md"), body="x")
    message = "$deploy " + "![" * 18 + "<!--" * 2_000 + "](b)" * 18
    assert mentioned_skills(message, [skill]) == [skill]
    assert mentioned_skills("$deploy " + "<!--" * 10_000, [skill]) == [skill]
    assert 0 < read < 50_000_000


@pytest.mark.parametrize(
    ("kept", "rest"),
    [
        ("$deploy", "-prod"),
        ("$deploy", "ment"),
        ("$deploy", "版"),
        ("$deploy.:", "x"),
        ("$deploy版", " now"),
        ("$deploy prod", " now"),
        ("$deploy pr", "od now"),
        ("$deploy " + "long" * 60, " now"),
        ("$deploy " + "long" * 59, "long now"),
        ("`$deploy", "` now"),
        ("`$deploy it", " now`"),
        ("[$deploy](https://exa", "mple.com) now"),
        ("`$deploy for $5", "0` now"),
        ("&#36;deploy", "-prod now"),
        ("&#36;deploy&#45;", "prod now"),
        ("$5", "0 now"),
        ("$deploy" + "." * 300 + "\\-", "prod now"),
        ("x\n`a|b` $deploy `c`" + " x" * 150, "\n-|-\n"),
    ],
)
def test_a_name_at_the_cut_of_a_huge_message_loads_no_other_skill(kept: str, rest: str) -> None:
    """The text at the cut never loads a skill that the full message does not name there."""
    names = ("review", "deploy", "deploy-prod", "deploy版", "deploy prod", "deploy " + "long" * 60)
    skills = [Skill(name=name, description="", path=Path("SKILL.md"), body="x") for name in names]
    head = "line\n$review "
    message = head + "x" * (_PROSE_LIMIT - len(head) - len(kept) - 1) + f" {kept}{rest} and more"
    assert message[:_PROSE_LIMIT].endswith(f" {kept}")
    assert mentioned_skills(message, skills) == [skills[0]]


def test_only_a_name_near_the_cut_of_a_huge_message_is_dropped() -> None:
    """A message at the limit keeps its last name, and a cut message keeps a name that is not near the cut."""
    skill = Skill(name="deploy", description="", path=Path("SKILL.md"), body="x")
    whole = "x" * (_PROSE_LIMIT - len(" $deploy")) + " $deploy"
    assert mentioned_skills(whole, [skill]) == [skill]
    assert mentioned_skills(f"{whole} now", [skill]) == []
    assert mentioned_skills("x" * (_PROSE_LIMIT - 300) + " $deploy for $50 " + "x" * 400, [skill]) == [skill]


@pytest.mark.parametrize("text", ["$deploy-prod", "$deploy&#45;prod", "$Q&A", "$R & D"])
def test_a_name_at_any_place_before_the_cut_of_a_huge_message_loads_no_shorter_skill(text: str) -> None:
    """A name loads whole or not at all, at each distance from the cut."""
    names = ("deploy", "deploy-prod", "Q", "Q&A", "R", "R & D")
    skills = [Skill(name=name, description="", path=Path("SKILL.md"), body="x") for name in names]
    counts = {0: 0, 1: 0}
    for distance in range(300):
        message = "x" * (_PROSE_LIMIT - distance - 1) + f" {text} now" + " y" * 400
        found = [skill.name for skill in mentioned_skills(message, skills)]
        assert found in ([], [text.replace("&#45;", "-")[1:]]), distance
        counts[len(found)] += 1
    assert counts[1] > 250


def test_a_very_long_skill_name_keeps_the_limit_on_a_huge_message(monkeypatch: pytest.MonkeyPatch) -> None:
    """The parser never gets more than the limit, for any length of a skill name."""
    skill = Skill(name="n" * (_PROSE_LIMIT + 1), description="", path=Path("SKILL.md"), body="x")
    sizes = []
    parse = skills_module._MARKDOWN.parse
    monkeypatch.setattr(skills_module._MARKDOWN, "parse", lambda text, env: sizes.append(len(text)) or parse(text, env))
    assert mentioned_skills("$n " + "a " * _PROSE_LIMIT, [skill]) == []
    assert sizes
    assert max(sizes) <= _PROSE_LIMIT


@pytest.mark.parametrize("longest", [1, 60, 245, 9_801])
def test_a_cut_message_loads_only_skills_that_the_full_message_names(
    monkeypatch: pytest.MonkeyPatch, longest: int
) -> None:
    """The names from a huge message are a subset of the names that the same rule finds without the limit."""
    names = ["deploy", "deploy-prod", "deploy prod", "deploy版", "Q", "Q&A", "R", "R & D", "a", "a$deploy", "פריסה"]
    names += ["my_skill", "my", "x", "x.y", "x_", "x _y", "a*b", "a[b", "deploy " + "n" * longest]
    skills = [Skill(name=name, description="", path=Path("SKILL.md"), body="x") for name in names]
    parts = [f"${name}" for name in names] * 2
    parts += ["$", "$$", "$5", "&#36;deploy", "&dollar;Q", "&#45;prod", "&#x26;A", "&amp;", "&", "-prod", " prod", "版"]
    parts += ["\\", "\\$", "\\-", ".", ":", "." * 300, " ", " ", "a", "\n", "\n\n", "\r\n", "x" * 200, "|", "\n-|-\n"]
    parts += [
        "`",
        "``",
        "[",
        "](u)",
        "](https://a.b",
        ")",
        "][r]",
        "\n\n[r]: u\n\n",
        "\n[r]:",
        "*",
        "**",
        "_",
        "__",
        "~~",
    ]
    parts += ["<b>", "<b", ">", "https://a.b/", "<https://a.b/", "<!--", "-->", "<div>", "\n- ", "\n> ", "\n```\n"]
    parts += ['"', "'", "(", '\n[r]: u\n"', "[b][r]("]
    pick = random.Random(1404)
    loaded = 0
    for _ in range(1_000):
        message = "".join(pick.choices(parts, k=pick.randint(2, 30)))
        monkeypatch.setattr(skills_module, "_PROSE_LIMIT", len(message))
        full = {skill.name for skill in mentioned_skills(message, skills)}
        for limit in pick.choices(range(1, len(message) + 1), k=4):
            monkeypatch.setattr(skills_module, "_PROSE_LIMIT", limit)
            found = {skill.name for skill in mentioned_skills(message, skills)}
            assert found <= full, (message[:limit], message[limit:])
            loaded += bool(found)
    assert loaded > 100


@pytest.mark.parametrize(
    ("start", "rest", "loads"),
    [
        ("**Fix** `it` & run $deploy, for $5.\n", "log line\n", ["deploy"]),
        ("*$deploy版* now ", "log line\n", ["deploy版"]),
        ("_$deploy版_ now ", "log line\n", []),
        ("- [ ] one\n- $deploy it\n\n", "log line\n", ["deploy"]),
        ("See [the PR](https://a.b/1) and run $deploy\n\n", "log line\n", ["deploy"]),
        ("See <https://a.b/1> and run $deploy\n\n", "log line\n", ["deploy"]),
        ("(run $deploy)\n\n", "log line\n", ["deploy"]),
        ("[Bug]: login fails\n- run $deploy\n\n", "log line\n", ["deploy"]),
        ('"Fix" run $deploy\n\n[r]: u\n\n', "log line\n", ["deploy"]),
        ("(note) hi\n\nrun $deploy\n\nsee [r]\n\n[r]: u\n\n", "log line\n", ["deploy"]),
        ('[r]: u\n"note" hi\n\nrun $deploy\n\n', "log line\n", ["deploy"]),
        ('[r]: u\n# "note"\n\nrun $deploy\n\n', "log line\n", ["deploy"]),
        ('[r]: u\n"a" | b\n- | -\n1 | c\n\nrun $deploy\n\n', "log line\n", ["deploy"]),
        ("[Bug] login fails, run $deploy\n\n", "log line\n", []),
        ("- [ ] run $deploy\n\n", "log line\n", []),
        ("if a < b run $deploy\n\n", "log line\n", []),
        ("a ` b, run $deploy\n\n", "log line\n", []),
        ("run $_draft now\n\n", "log line\n", []),
        ("`$deploy it ", "a " * 9 + "\n", []),
        ("[$deploy][r] ", "a " * 9 + "\n", []),
    ],
)
def test_a_cut_message_loads_a_name_far_before_the_cut_unless_its_block_has_an_open_mark(
    start: str, rest: str, loads: list[str]
) -> None:
    """Plain Markdown before a huge log keeps its skill. A name in a span that the cut leaves open does not load."""
    skills = [
        Skill(name=name, description="", path=Path("SKILL.md"), body="x") for name in ("deploy", "deploy版", "_draft")
    ]
    message = start + rest * _PROSE_LIMIT + "`\n\n[r]: u"
    assert [skill.name for skill in mentioned_skills(message, skills)] == loads


@pytest.mark.parametrize(
    ("kept", "rest"),
    [
        ("$deploy" + "." * 30 + "&", "#45;"),
        ("`a|b` $deploy `c`" + " x" * 30 + "\n-|", "-\n"),
        ("`\n$deploy\n" + "x " * 30, "`"),
        ('[r]: u\n\n[r](u "$deploy' + " x" * 30, '")'),
        ("[b][r]($deploy ) it" + " x" * 30 + "\n\n[r]: u", " v"),
        ('[r]: u\n"$deploy' + " x" * 30, '"'),
        ("[r]: u\n($deploy" + " x" * 30, ")"),
        ('[r]: u\n"title\n===\n$deploy' + " x" * 30, '"'),
        ('[r]: u\n"title\n===\n<b>\n$deploy' + " x" * 30, '"'),
        ('[r]: u "title\n===\n$deploy' + " x" * 30, '"'),
        ("[r]: u (title\n===\n$deploy" + " x" * 30, ")"),
        ("> [r]: u\n'title\n> $deploy" + " x" * 30, "'"),
        ("> [r]: u\n'a|b\n-|-\n$deploy" + " x" * 30, "'"),
        ("[label\n===\n$deploy" + " x" * 30, "]: u"),
        ("[label\\\n===\n$deploy" + " x" * 30, "]: u"),
        ('[r]: u\n[r]: u "title\n$deploy' + " x" * 30, '"'),
        ('[r]: u\n[r]: v\n"title\n$deploy' + " x" * 30, '"'),
        ('[r]: <a\\>b> "title\n===\n$deploy' + " x" * 30, '"'),
        ('[r]: u\\\tv "title\n===\n$deploy' + " x" * 30, '"'),
        ("`foo\n|$deploy" + " x" * 30 + "`|\n--| x", " y"),
        ("[[r] $deploy" + " x" * 30 + "](u)\n\n[r]: v", " w"),
        ("https://a.b[r]$deploy" + " x" * 30 + "\n\n[r]: u", " v"),
        ("$run[b<!--](u)" + " x" * 30, "-->"),
    ],
    ids=[
        "entity",
        "table",
        "code",
        "link-title",
        "link-after-link",
        "title-line",
        "title-line-2",
        "title-heading",
        "title-html",
        "title-same-line",
        "title-same-line-2",
        "title-quote",
        "title-table",
        "label",
        "label-backslash",
        "second-definition",
        "title-after-second-definition",
        "address-escape",
        "address-tab",
        "table-after-trim",
        "definition",
        "definition-in-url",
        "longer-name",
    ],
)
def test_a_cut_through_markdown_loads_no_skill(monkeypatch: pytest.MonkeyPatch, kept: str, rest: str) -> None:
    """The text after the cut makes each name code, a link or a part of another name."""
    skills = [Skill(name=name, description="", path=Path("SKILL.md"), body="x") for name in ("deploy", "run", "run[b")]
    assert not {"deploy", "run"} & {skill.name for skill in mentioned_skills(kept + rest, skills)}
    monkeypatch.setattr(skills_module, "_PROSE_LIMIT", len(kept))
    assert mentioned_skills(kept + rest, skills) == []


@pytest.mark.parametrize("message", ["&#36;deploy", "| a | b |\n| - | - |\n| `x|$deploy` |"], ids=["entity", "table"])
def test_a_mention_that_only_the_sent_message_shows_is_found(message: str) -> None:
    """The composer shows no token for these, so the shared cases do not hold them."""
    skill = Skill(name="deploy", description="", path=Path("SKILL.md"), body="x")
    assert mentioned_skills(message, [skill]) == [skill]


def test_mentions_prompt_gives_each_picked_skill_body(tmp_path: Path) -> None:
    """The prompt holds each picked skill's text; no pick gives no prompt."""
    skill = Skill(
        name="review", description="", path=tmp_path / "review" / "SKILL.md", body="Check ${CLAUDE_SESSION_ID}."
    )

    text = mentions_prompt([skill], "chat-1")

    assert text is not None
    assert '<skill name="review">' in text
    assert "Check chat-1." in text
    assert f"Base directory for this skill: {tmp_path / 'review'}" in text
    assert mentions_prompt([], "chat-1") is None


def _alias_bomb(line: str) -> str:
    """Write YAML whose nested references grow ten times with each line.

    Args:
        line: One line, with ``{i}`` for its number and ``{refs}`` for its references.

    Returns:
        The YAML text.
    """
    lines = [line.format(i=i, refs=",".join([f"*a{i - 1}"] * 10)) for i in range(1, 6)]
    return "a0: &a0 {k: 1}\n" + "\n".join(lines) + "\ndescription: *a5"


@pytest.mark.parametrize(
    "frontmatter",
    [
        _alias_bomb("a{i}: &a{i} [{refs}]"),
        _alias_bomb("a{i}: &a{i} {{<<: [{refs}]}}"),
        "description: " + "[" * 2000 + "]" * 2000,
        "description: " + "9" * 9000,
        "description: 2026-99-99",
        "description: hi\nx: [" + "a," * 40_000 + "a]",
        "description: a: b",
        "- a list",
        "x: !!int ''",
        "x: !!bool maybe",
        "x: !!timestamp soon",
        "x: !!timestamp {=: 1}",
        "description: 0x" + "f" * 9000,
        "arguments: [{name: 0x" + "f" * 9000 + "}]",
    ],
    ids=[
        "aliases",
        "merge-keys",
        "deep",
        "long-number",
        "bad-date",
        "too-long",
        "slightly-invalid",
        "not-a-mapping",
        "index-error",
        "key-error",
        "attribute-error",
        "type-error",
        "number-with-no-text",
        "argument-with-no-text",
    ],
)
def test_refused_frontmatter_marks_only_that_skill(tmp_path: Path, frontmatter: str) -> None:
    """A skill whose frontmatter is refused has no fields and runs only when the user names it."""
    root = tmp_path / ".claude" / "skills"
    _skill(root, "bad", f"---\ndisable-model-invocation: true\n{frontmatter}\n---\nFirst line")
    _skill(root, "good", "---\ndescription: fine\n---\nBody")
    found = _discover(tmp_path)
    assert found["bad"].description == "First line"
    assert [skill.name for skill in listed_skills(found.values())] == ["good"]
    assert [skill.name for skill in mentioned_skills("use $bad", found.values())] == ["bad"]


@pytest.mark.parametrize(
    "text",
    [
        "---\n{flag}\nBody",
        "\n---\n{flag}\n---\nBody",
        "\n\ufeff---\n{flag}\n---\nBody",
        "---\n{flag}\n...\nBody",
        "---\n{flag}\n ---\nBody",
        "---\n{flag}\n----\nBody",
        "----\n{flag}\n---\nBody",
        "--- # note\n{flag}\n---\nBody",
        "---\r{flag}\r---\rBody",
    ],
    ids=[
        "no-close",
        "blank-line-first",
        "late-byte-order-mark",
        "dots-close",
        "indented-close",
        "long-close",
        "long-open",
        "text-after-open",
        "lone-returns",
    ],
)
def test_unclear_frontmatter_leaves_the_skill_to_the_user(text: str) -> None:
    """Frontmatter that no rule can split may hold the flag, so the model may not start the skill."""
    skill = parse_skill("unclear", Path("SKILL.md"), text.format(flag="disable-model-invocation: true"))
    assert not skill.model_invocable
    assert skill.description.strip("-")


@pytest.mark.parametrize(
    "frontmatter",
    [
        "description: Map a system\nargument-hint: [system] [--source <path>]",
        "argument-hint: [a] [b]",
        "description: Use when: x",
        "argument-hint: [a] [b]\n# disable-model-invocation: true",
        "argument-hint: [a] [b]\ndisable-model-invocation: false # the model may",
        "argument-hint: [a] [b]\n'disable-model-invocation': \"False\"",
        "argument-hint: [a] [b]\npaths: []",
        "- a list",
    ],
)
def test_broken_frontmatter_without_a_hiding_field_stays_listed(frontmatter: str) -> None:
    """Many real commands have frontmatter that is not valid YAML, and the model may still start them."""
    skill = parse_skill("map", Path("map.md"), f"---\n{frontmatter}\n---\n# Map it\n")
    assert listed_skills([skill]) == [skill]
    assert skill.description == "Map it"


def test_a_file_that_opens_with_a_rule_stays_listed() -> None:
    """A dashed first line with no frontmatter after it hides nothing."""
    skill = parse_skill("rule", Path("rule.md"), "---\n\n# Map it\n")
    assert listed_skills([skill]) == [skill]


@pytest.mark.parametrize(
    "field",
    [
        "disable-model-invocation: true",
        '"disable-model-invocation" : yes',
        "  disable-model-invocation: maybe",
        "disable-model-invocation:\n  true",
        "disable-model-invocation: false\ndisable-model-invocation: true",
        "{paths: [], disable-model-invocation: true}",
        "paths: ['*.py']",
        "paths:\n  - '*.py'",
    ],
)
def test_broken_frontmatter_with_a_hiding_field_stays_hidden(field: str) -> None:
    """A field that keeps the skill from the model counts also when the YAML around it is broken."""
    skill = parse_skill("map", Path("map.md"), f"---\nargument-hint: [a] [b]\n{field}\n---\nMap it\n")
    assert listed_skills([skill]) == []


@pytest.mark.parametrize(
    ("value", "invocable"),
    [
        ("true", False),
        ("yes", False),
        ('"true"', False),
        ("'True '", False),
        ("1", False),
        ("maybe", False),
        ("false", True),
        ("no", True),
        ('"false"', True),
        ("", True),
    ],
)
def test_only_a_clear_no_leaves_the_skill_to_the_model(value: str, invocable: bool) -> None:
    """A flag with any other value than false keeps the model from the skill."""
    text = f"---\ndisable-model-invocation: {value}\n---\nBody"
    assert parse_skill("flagged", Path("SKILL.md"), text).model_invocable is invocable


@pytest.mark.parametrize("text", ["Body", "---\n---\nBody", "---\n# note\n---\nBody"])
def test_absent_or_empty_frontmatter_stays_invocable(text: str) -> None:
    """A skill with no fields at all is not a refused one."""
    assert parse_skill("plain", Path("SKILL.md"), text).model_invocable


def test_a_byte_order_mark_does_not_hide_the_frontmatter() -> None:
    """An editor's byte order mark does not turn the skill's flags off."""
    text = "\ufeff---\ndisable-model-invocation: true\n---\nBody"
    assert not parse_skill("marked", Path("SKILL.md"), text).model_invocable


def test_blank_lines_take_no_quadratic_time() -> None:
    """A file of blank lines after the first mark parses in linear time."""
    start = time.monotonic()
    parse_skill("blank", Path("SKILL.md"), "---" + "\n" * 200_000 + "x")
    assert time.monotonic() - start < 5


def test_a_description_drops_characters_that_no_table_holds() -> None:
    """A NUL or half a character from a YAML escape does not reach the prompt or the database."""
    skill = parse_skill("odd", Path("SKILL.md"), '---\ndescription: "a\\0b\\ud800c שלום"\n---\n')
    assert skill.description == "abc שלום"


def test_arguments_fill_in_one_bounded_pass() -> None:
    """An argument is plain text, and many placeholders cannot multiply a long argument."""
    skill = parse_skill("fill", Path("SKILL.md"), "---\narguments: one two\n---\n$one|$two|$1|$ARGUMENTS[0]|$9")
    assert skill_text(skill, r"$two \1", "c").endswith(r"$two|\1|\1|$two|")
    large = parse_skill("large", Path("SKILL.md"), "$0" * 100_000)
    assert len(skill_text(large, "x" * 1000, "c")) < 300_000
