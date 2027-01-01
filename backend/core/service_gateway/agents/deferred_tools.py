"""Keep a turn's rarely used tools out of the prompt until the model asks for them.

A plain chat offers about 200 tools with the user's connectors, and their
schemas alone took over 60,000 tokens of the first request. Every model path
follows the rule Claude Code uses: a small core is always loaded, and the model
finds the rest by name through a tool search.

* A host CLI with its own tool search gets the full list, and the core is marked.
  Kiro is one: it shows the model only the names, so a search tool would hide them.
* Another host CLI gets the core, :data:`SEARCH_TOOL` and :data:`CALL_TOOL`.
* Skynet's own loop gets the core and :data:`SEARCH_TOOL`; a found tool joins
  the next model call.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterable
from typing import Any

SEARCH_TOOL = "tool_search"
CALL_TOOL = "call_tool"

# Below this size the whole list costs less than the extra step of a search.
_LIMIT_CHARS = 40_000
_MAX_RESULTS = 5
_SELECT = "select:"

# Tools a chat needs at once, or that the user expects without a search.
CORE_TOOLS = frozenset(
    {
        "ask_user",
        "set_environment",
        "use_folder",
        "request_access",
        "TodoWrite",
        "Skill",
        "subagent",
        "subagent_tasks",
        "update_wizard_state",
        "exec_command",
        "write_stdin",
        "stop_command",
        "repository_mcp_tools",
        "repository_mcp_call",
        "apply_patch",
        "read_repo_file",
        "list_repo_folder",
        "terminal_run",
        "terminal_read",
        "list_scratch_files",
        "read_scratch_file",
        "write_scratch_file",
        "edit_scratch_file",
    }
)


class DeferredTools:
    """The tools of one turn that wait for a search, and the ones a search loaded."""

    def __init__(
        self, specs: Iterable[dict[str, Any]], core: Collection[str] = CORE_TOOLS, *, limit: int | None = None
    ) -> None:
        """Split a turn's tools into loaded and deferred ones.

        Args:
            specs: One ``{name, description, parameters}`` function spec per tool.
            core: The names that are always loaded.
            limit: A list of up to this many characters is loaded whole; ``None`` is the normal limit.
        """
        specs = list(specs)
        small = sum(len(json.dumps(spec, ensure_ascii=False)) for spec in specs) <= (
            _LIMIT_CHARS if limit is None else limit
        )
        self._deferred = {} if small else {spec["name"]: spec for spec in specs if spec["name"] not in core}
        self._loaded: set[str] = set()

    def __bool__(self) -> bool:
        """Return whether the turn defers any tool.

        Returns:
            ``False`` when the whole list is small enough to load.
        """
        return bool(self._deferred)

    def waiting(self, name: str) -> bool:
        """Return whether a tool is deferred and not loaded yet.

        Args:
            name: The tool name.

        Returns:
            ``True`` when the model does not see the tool's schema.
        """
        return name in self._deferred and name not in self._loaded

    def load(self, names: Iterable[str]) -> None:
        """Load tools without a search.

        Args:
            names: The tool names; other names are ignored.
        """
        self._loaded.update(name for name in names if name in self._deferred)

    def search_spec(self, hidden: Collection[str] = ()) -> dict[str, Any]:
        """Return the function spec of the tool search.

        Args:
            hidden: Deferred names that the caller may not use.

        Returns:
            The spec; its description lists every deferred tool by name.
        """
        names = ", ".join(sorted(name for name in self._deferred if name not in hidden))
        return {
            "name": SEARCH_TOOL,
            "description": (
                "Load more of your tools. The tools below are yours to use, but only their names are loaded. "
                "Search for a tool before you call it, and before you say that you cannot do something. "
                f'Load every tool the task needs in one search. Query forms: "{_SELECT}name_a,name_b" loads '
                "exact names; other words search names and descriptions.\n\n"
                f"Tools to load: {names}"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": f'Words to search for, or "{_SELECT}" and tool names.'},
                    "max_results": {
                        "type": "integer",
                        "description": f"The most tools a word search loads. Default {_MAX_RESULTS}.",
                    },
                },
                "required": ["query"],
            },
        }

    def search(self, args: dict[str, Any], hidden: Collection[str] = ()) -> list[dict[str, Any]]:
        """Find deferred tools and load them.

        Args:
            args: The search call's arguments.
            hidden: Deferred names that the caller may not use.

        Returns:
            The specs of the matches, best first.
        """
        specs = {name: spec for name, spec in self._deferred.items() if name not in hidden}
        query = str(args.get("query") or "").strip()
        if query.lower().startswith(_SELECT):
            wanted = [name.strip() for name in query[len(_SELECT) :].split(",")]
            found = [specs[name] for name in dict.fromkeys(wanted) if name in specs]
        else:
            words = re.findall(r"[^\W_]+", query.lower())
            scores = {name: _score(spec, words) for name, spec in specs.items()}
            limit = args.get("max_results")
            limit = limit if isinstance(limit, int) and limit > 0 else _MAX_RESULTS
            ranked = sorted((name for name, score in scores.items() if score), key=lambda name: -scores[name])
            found = [specs[name] for name in ranked[:limit]]
        self._loaded.update(spec["name"] for spec in found)
        return found


def _score(spec: dict[str, Any], words: list[str]) -> int:
    """Rate how well a tool matches the words of a search.

    Args:
        spec: The tool's function spec.
        words: The lowercase words.

    Returns:
        The score; a word in the name counts more than one in the description.
    """
    name = spec["name"].lower()
    description = str(spec.get("description") or "").lower()
    return sum(5 if word in name else 1 if word in description else 0 for word in words)


def call_tool_spec() -> dict[str, Any]:
    """Return the function spec of the call proxy for a CLI that reads the tool list once.

    Returns:
        The spec.
    """
    return {
        "name": CALL_TOOL,
        "description": f"Call a tool that {SEARCH_TOOL} found. Follow the input schema that the search returned.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "The tool's exact name."},
                "arguments": {"type": "object", "description": "The tool's own arguments."},
            },
            "required": ["name", "arguments"],
        },
    }


def proxied_call(args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Read the real tool call out of a :data:`CALL_TOOL` call.

    Args:
        args: The proxy call's arguments.

    Returns:
        The tool name and its arguments.
    """
    inner = args.get("arguments")
    if isinstance(inner, str):
        # Some models send a nested object as JSON text.
        try:
            inner = json.loads(inner)
        except ValueError:
            inner = None
    return str(args.get("name") or ""), inner if isinstance(inner, dict) else {}


def search_text(found: list[dict[str, Any]], *, schemas: bool) -> str:
    """Write the result of a tool search for the model.

    Args:
        found: The specs of the loaded tools.
        schemas: Whether to include each tool's description and input schema.

    Returns:
        The result text.
    """
    if not found:
        return f"No tool matches. Use other words, or {_SELECT} with names from the {SEARCH_TOOL} description."
    if not schemas:
        return f"Loaded: {', '.join(spec['name'] for spec in found)}. Call them now."
    return f"Run these with {CALL_TOOL}.\n" + "\n".join(json.dumps(spec, ensure_ascii=False) for spec in found)
