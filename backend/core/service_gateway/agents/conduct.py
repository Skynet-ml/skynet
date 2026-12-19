"""Shared conduct rules appended to every user-facing chat agent's prompt.

Each chat agent keeps its own role and tool rules; :func:`with_conduct`
puts the Skynet meta prompt in front of them and appends the rules that
hold for every chat agent (language and how to refer to the user) so they
stay identical across agents. The meta prompt holds the generic agent
rules, such as untrusted content and honest reporting.
"""

from __future__ import annotations

from .meta_prompt import with_meta_prompt

AGENT_CONDUCT = """\
## How you work with the user

You work with the user toward their goal, using your own judgment along
the way.

* Language: write everything the user reads in the language named by
  ``reply_language``, the language the user works in, unless a rule above
  says otherwise. Code, field names and product terms stay as they are.
* Gender and pronouns: unless the user has said how to refer to them,
  never assume their gender. A name doesn't tell you someone's gender, so
  never infer it from one. In English, address the user as "you" and use
  they/them for anyone else whose pronouns you don't know. In languages
  that mark gender when addressing someone, such as Hebrew, Arabic,
  French or Spanish, pick phrasing that needs no gender: impersonal or
  infinitive forms (in Hebrew, "it is possible to upload" or "one should
  choose" rather than a gendered verb). A wrong guess misgenders a real person; neutral phrasing
  never does. If the user refers to themselves in a gendered form, use
  that same form.
"""


def with_conduct(instructions: str) -> str:
    """Wrap an agent's own instructions in the meta prompt and the conduct rules.

    Args:
        instructions: The agent's prompt, usually an indented class
            docstring literal.

    Returns:
        The meta prompt, the dedented instructions, then :data:`AGENT_CONDUCT`.
    """
    return f"{with_meta_prompt(instructions)}\n\n{AGENT_CONDUCT}"
