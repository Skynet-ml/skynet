"""Derive and check the custom color theme the assistant can set for the app.

The assistant gives a few anchor colors for each color scheme (surfaces, text,
and optional role and git colors). This module turns them into the CSS
variables the frontend writes on ``<html>``. A variable it does not return
keeps the app's own value.

Pure functions only: no I/O, no settings. The router stores and serves the
result; the frontend checks it again before it writes any CSS.
"""

from __future__ import annotations

import colorsys
import re
from dataclasses import dataclass, field
from typing import Any

HEX_PATTERN = r"^#[0-9a-fA-F]{6}$"
_HEX = re.compile(HEX_PATTERN)

LABEL_MAX = 64
MODES = ("light", "dark")
ROLES = ("accent", "danger", "success", "warning", "pro")

# Readability limits on the WCAG contrast ratio. Under REFUSE_RATIO the theme
# is refused; under the note limits it applies with a note to the assistant.
REFUSE_RATIO = 3.0
PRIMARY_NOTE_RATIO = 7.0
MUTED_NOTE_RATIO = 4.5
ROLE_TARGET_RATIO = 4.5

# The frontend keeps the same list (custom-theme.ts). A stored theme with any
# other key is dropped as a whole, because localStorage and the stored JSON are
# user-writable and the keys become CSS property names.
ALLOWED_VARS: frozenset[str] = frozenset(
    {
        "--background",
        "--bg",
        "--sidebar",
        "--card",
        "--surface-1",
        "--surface-2",
        "--secondary",
        "--muted",
        "--popover",
        "--surface-3",
        "--accent",
        "--sidebar-accent",
        "--foreground",
        "--text-1",
        "--card-foreground",
        "--popover-foreground",
        "--sidebar-foreground",
        "--accent-foreground",
        "--sidebar-accent-foreground",
        "--text-2",
        "--secondary-foreground",
        "--text-3",
        "--muted-foreground",
        "--border",
        "--input",
        "--border-subtle",
        "--sidebar-border",
        "--scrollbar-thumb",
        "--scrollbar-thumb-hover",
        "--primary",
        "--primary-hover",
        "--primary-fill",
        "--primary-foreground",
        "--ring",
        "--sidebar-primary",
        "--sidebar-primary-foreground",
        "--sidebar-ring",
        "--blue",
        "--blue-light",
        "--accent-muted",
        "--destructive",
        "--danger",
        "--danger-dim",
        "--danger-border",
        "--success",
        "--success-dim",
        "--success-border",
        "--warning",
        "--warning-dim",
        "--warning-border",
        "--info",
        "--diff-added",
        "--diff-removed",
        "--code-text",
        "--code-keyword",
        "--code-string",
        "--code-number",
        "--code-function",
        "--code-type",
        "--code-comment",
        "--code-punct",
        "--code-operator",
    }
)

_SURFACES = ("surface_0", "surface_1", "surface_2", "surface_3")

# How far each missing surface steps from surface_0 toward text_primary when
# no lighter surface is given to interpolate to.
_SURFACE_STEP = 0.045

# Mix weights (text toward the page) for the derived text and border colors,
# as (normal, more contrast).
_TEXT_SECONDARY_MIX = (0.25, 0.15)
_TEXT_MUTED_MIX = (0.45, 0.3)
_BORDER_MIX = (0.13, 0.24)
_BORDER_SUBTLE_MIX = (0.08, 0.16)
_INPUT_MIX = (0.19, 0.32)

_SURFACE_VARS: dict[str, tuple[str, ...]] = {
    "surface_0": ("--background", "--bg", "--sidebar"),
    "surface_1": ("--card", "--surface-1"),
    "surface_2": ("--surface-2", "--secondary", "--muted"),
    "surface_3": ("--popover", "--surface-3", "--accent", "--sidebar-accent"),
}
_TEXT_VARS: dict[str, tuple[str, ...]] = {
    "text_primary": (
        "--foreground",
        "--text-1",
        "--card-foreground",
        "--popover-foreground",
        "--sidebar-foreground",
        "--accent-foreground",
        "--sidebar-accent-foreground",
        "--code-text",
    ),
    "text_secondary": ("--text-2", "--secondary-foreground", "--code-operator"),
    "text_muted": ("--text-3", "--muted-foreground", "--code-comment", "--code-punct"),
}
# Code colors follow the roles, so a theme always gets matching syntax colors.
_ROLE_CODE_VAR = {
    "accent": "--code-keyword",
    "success": "--code-string",
    "pro": "--code-number",
    "danger": "--code-function",
    "warning": "--code-type",
}


class ThemeRefusedError(ValueError):
    """A theme the app will not apply; ``field`` names the failed part."""

    def __init__(self, field_name: str) -> None:
        """Keep the name of the failed part for the error reply.

        Args:
            field_name: A short description, such as
                ``"dark text_primary on surface_2 (2.1:1, needs 3:1)"``.
        """
        super().__init__(field_name)
        self.field = field_name


@dataclass
class DerivedTheme:
    """The variables for each mode, plus readability notes."""

    theme: dict[str, Any]
    problems: list[str] = field(default_factory=list)


def is_hex(value: Any) -> bool:
    """Tell whether a value is a 6-digit hex color such as ``#1a2b3c``.

    Args:
        value: Any value.

    Returns:
        True for a string that matches :data:`HEX_PATTERN`.
    """
    return isinstance(value, str) and _HEX.fullmatch(value) is not None


def _rgb(hex_color: str) -> tuple[float, float, float]:
    """Convert a hex color to sRGB channels from 0 to 1.

    Args:
        hex_color: A 6-digit hex color.

    Returns:
        The red, green and blue channels.
    """
    return (
        int(hex_color[1:3], 16) / 255,
        int(hex_color[3:5], 16) / 255,
        int(hex_color[5:7], 16) / 255,
    )


def _hex(rgb: tuple[float, float, float]) -> str:
    """Convert sRGB channels from 0 to 1 to a lower-case hex color.

    Args:
        rgb: The red, green and blue channels.

    Returns:
        A 6-digit hex color.
    """
    return "#" + "".join(f"{round(max(0.0, min(1.0, c)) * 255):02x}" for c in rgb)


def _luminance(hex_color: str) -> float:
    """Return the WCAG relative luminance of a color.

    Args:
        hex_color: A 6-digit hex color.

    Returns:
        A value from 0 (black) to 1 (white).
    """

    def channel(c: float) -> float:
        """Linearize one sRGB channel.

        Args:
            c: The gamma-encoded channel.

        Returns:
            The linear channel.
        """
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(c) for c in _rgb(hex_color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    """Return the WCAG contrast ratio of two colors.

    Args:
        a: A 6-digit hex color.
        b: A 6-digit hex color.

    Returns:
        A ratio from 1 to 21.
    """
    la, lb = _luminance(a), _luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def mix(base: str, other: str, amount: float) -> str:
    """Mix ``amount`` of ``other`` into ``base`` in sRGB.

    Args:
        base: The starting color.
        other: The color to mix in.
        amount: 0 keeps ``base``; 1 gives ``other``.

    Returns:
        The mixed 6-digit hex color.
    """
    (r1, g1, b1), (r2, g2, b2) = _rgb(base), _rgb(other)
    return _hex((r1 + (r2 - r1) * amount, g1 + (g2 - g1) * amount, b1 + (b2 - b1) * amount))


def _readable_on(color: str, page: str, target: float = ROLE_TARGET_RATIO) -> str:
    """Move a role color's lightness until it reads on the page; keep its hue.

    Args:
        color: The role color.
        page: The page color (surface_0).
        target: The contrast ratio to reach.

    Returns:
        The first color, stepping away from the page lightness, that reaches
        ``target``; the end of the range when none does.
    """
    h, lightness, s = colorsys.rgb_to_hls(*_rgb(color))
    step = -0.02 if _luminance(page) > 0.18 else 0.02
    candidate = color
    while contrast(candidate, page) < target and 0.0 <= lightness <= 1.0:
        lightness += step
        candidate = _hex(colorsys.hls_to_rgb(h, max(0.0, min(1.0, lightness)), s))
    return candidate


def _on_color(fill: str) -> str:
    """Pick black or white text for a filled button, whichever reads better.

    Args:
        fill: The button color.

    Returns:
        ``#000000`` or ``#ffffff``.
    """
    return "#000000" if contrast(fill, "#000000") >= contrast(fill, "#ffffff") else "#ffffff"


def _fill_surfaces(given: dict[str, str]) -> dict[str, str]:
    """Fill in the surfaces the assistant left out.

    A gap between two given surfaces is interpolated. A surface after the last
    given one steps from it toward text_primary.

    Args:
        given: The mode's anchors; ``surface_0`` and ``text_primary`` are set.

    Returns:
        All four surfaces.
    """
    out = {name: given[name] for name in _SURFACES if given.get(name)}
    for index, name in enumerate(_SURFACES):
        if name in out:
            continue
        below = max(i for i in range(index) if _SURFACES[i] in out)
        above = next((i for i in range(index + 1, 4) if _SURFACES[i] in given and given[_SURFACES[i]]), None)
        low = out[_SURFACES[below]]
        if above is None:
            out[name] = mix(low, given["text_primary"], _SURFACE_STEP * (index - below))
        else:
            out[name] = mix(low, given[_SURFACES[above]], (index - below) / (above - below))
    return out


def _check_text(mode: str, anchors: dict[str, str], given: dict[str, Any]) -> None:
    """Refuse a mode whose text is too faint to read.

    Args:
        mode: ``"light"`` or ``"dark"``.
        anchors: The mode's full anchors.
        given: The anchors the assistant gave.

    Raises:
        ThemeRefusedError: When text_primary is under 3:1 on any surface, or a given
            text_secondary or text_muted is under 3:1 on surface_0.
    """
    pairs = [("text_primary", surface) for surface in _SURFACES]
    pairs += [(text, "surface_0") for text in ("text_secondary", "text_muted") if given.get(text)]
    for text, surface in pairs:
        ratio = contrast(anchors[text], anchors[surface])
        if ratio < REFUSE_RATIO:
            raise ThemeRefusedError(f"{mode} {text} on {surface} ({ratio:.2f}:1, needs at least {REFUSE_RATIO:g}:1)")


def _notes(mode: str, anchors: dict[str, str]) -> list[str]:
    """List readability notes for a theme that still applies.

    Args:
        mode: ``"light"`` or ``"dark"``.
        anchors: The mode's full anchors.

    Returns:
        One note for each pair under its quality limit.
    """
    notes = []
    for surface in _SURFACES:
        ratio = contrast(anchors["text_primary"], anchors[surface])
        if ratio < PRIMARY_NOTE_RATIO:
            notes.append(f"{mode}: text_primary on {surface} is {ratio:.2f}:1; aim for {PRIMARY_NOTE_RATIO:g}:1.")
    for surface in ("surface_0", "surface_2"):
        ratio = contrast(anchors["text_muted"], anchors[surface])
        if ratio < MUTED_NOTE_RATIO:
            notes.append(f"{mode}: text_muted on {surface} is {ratio:.2f}:1; aim for {MUTED_NOTE_RATIO:g}:1.")
    return notes


def _role_vars(name: str, color: str, page: str) -> dict[str, str]:
    """Map one role color to its variables.

    Args:
        name: The role.
        color: The role color the assistant gave.
        page: The mode's surface_0.

    Returns:
        The role's variables, with the color made readable on the page.
    """
    ink = _readable_on(color, page)
    dim, border = mix(page, ink, 0.12), mix(page, ink, 0.3)
    out = {_ROLE_CODE_VAR[name]: ink}
    if name == "accent":
        hover = _readable_on(ink, page, contrast(ink, page) + 1.0)
        for var in ("--primary", "--ring", "--sidebar-primary", "--sidebar-ring", "--primary-fill", "--blue"):
            out[var] = ink
        out["--primary-hover"] = hover
        out["--primary-foreground"] = out["--sidebar-primary-foreground"] = _on_color(ink)
        out["--blue-light"] = dim
        out["--accent-muted"] = mix(page, ink, 0.06)
    elif name == "pro":
        out["--info"] = ink
    else:
        out[f"--{name}"] = ink
        out[f"--{name}-dim"] = dim
        out[f"--{name}-border"] = border
        if name == "danger":
            out["--destructive"] = ink
    return out


def derive_mode(mode: str, given: dict[str, Any], roles: dict[str, str], more_contrast: bool) -> DerivedTheme:
    """Turn one mode's anchors into CSS variables.

    Args:
        mode: ``"light"`` or ``"dark"``.
        given: ``surface_0`` and ``text_primary`` (required), the other
            surfaces and text colors, and an optional ``git`` dict.
        roles: The role colors that were given.
        more_contrast: Use stronger borders and closer secondary text.

    Returns:
        The variables in ``theme`` and the readability notes.

    Raises:
        ThemeRefusedError: When a required anchor is missing or text is under 3:1.
    """
    for required in ("surface_0", "text_primary"):
        if not is_hex(given.get(required)):
            raise ThemeRefusedError(f"{mode} {required} (required)")
    weight = 1 if more_contrast else 0
    anchors = _fill_surfaces(given)
    page, ink = anchors["surface_0"], given["text_primary"]
    anchors["text_primary"] = ink
    anchors["text_secondary"] = given.get("text_secondary") or mix(ink, page, _TEXT_SECONDARY_MIX[weight])
    anchors["text_muted"] = given.get("text_muted") or mix(ink, page, _TEXT_MUTED_MIX[weight])
    _check_text(mode, anchors, given)

    out: dict[str, str] = {}
    for anchor, names in (*_SURFACE_VARS.items(), *_TEXT_VARS.items()):
        for name in names:
            out[name] = anchors[anchor]
    border = mix(page, ink, _BORDER_MIX[weight])
    for name in ("--border", "--sidebar-border"):
        out[name] = border
    out["--border-subtle"] = mix(page, ink, _BORDER_SUBTLE_MIX[weight])
    out["--input"] = mix(page, ink, _INPUT_MIX[weight])
    out["--scrollbar-thumb"] = mix(page, ink, 0.2)
    out["--scrollbar-thumb-hover"] = mix(page, ink, 0.35)
    for role, color in roles.items():
        out.update(_role_vars(role, color, page))
    git = given.get("git") or {}
    added = git.get("added") or out.get("--success")
    removed = git.get("removed") or out.get("--danger")
    if added:
        out["--diff-added"] = added
    if removed:
        out["--diff-removed"] = removed
    return DerivedTheme(theme=out, problems=_notes(mode, anchors))


def derive_theme(
    *,
    label: str | None,
    light: dict[str, Any] | None,
    dark: dict[str, Any] | None,
    roles: dict[str, str | None] | None,
    only: str | None,
    contrast_level: str,
) -> DerivedTheme:
    """Build the stored theme from the assistant's input.

    Args:
        label: A short name for the theme.
        light: The light mode anchors, or ``None``.
        dark: The dark mode anchors, or ``None``.
        roles: Role colors; a missing role keeps the app's own colors.
        only: ``"light"`` or ``"dark"`` for a one-mode look, or ``None``.
        contrast_level: ``"normal"`` or ``"more"``.

    Returns:
        ``theme`` is ``{label, only, contrast, light, dark}``; a mode the
        input leaves out is ``None`` and keeps the app's own colors.

    Raises:
        ThemeRefusedError: On a missing mode, a bad color or text under 3:1.
    """
    modes = {"light": light, "dark": dark}
    if only is not None:
        if modes[only] is None:
            raise ThemeRefusedError(f"{only} (only is {only}, so the {only} colors are required)")
        modes = {name: (value if name == only else None) for name, value in modes.items()}
    if all(value is None for value in modes.values()):
        raise ThemeRefusedError("light or dark (give at least one mode)")
    given_roles = {name: value for name, value in (roles or {}).items() if value}
    for name, value in given_roles.items():
        if name not in ROLES or not is_hex(value):
            raise ThemeRefusedError(f"roles.{name}")
    result: dict[str, Any] = {"label": label, "only": only, "contrast": contrast_level}
    problems: list[str] = []
    for name, value in modes.items():
        if value is None:
            result[name] = None
            continue
        derived = derive_mode(name, value, given_roles, contrast_level == "more")
        result[name] = derived.theme
        problems += derived.problems
    return DerivedTheme(theme=result, problems=problems)


def validate_stored_theme(value: Any) -> dict[str, Any] | None:
    """Check a stored or synced theme before the app serves it.

    Args:
        value: The JSON value.

    Returns:
        A clean copy of the theme, or ``None`` when any part is not valid.
    """
    if not isinstance(value, dict):
        return None
    label, only, level = value.get("label"), value.get("only"), value.get("contrast", "normal")
    if label is not None and (not isinstance(label, str) or len(label) > LABEL_MAX):
        return None
    if only not in (None, *MODES) or level not in ("normal", "more"):
        return None
    clean: dict[str, Any] = {"label": label, "only": only, "contrast": level}
    for mode in MODES:
        variables = value.get(mode)
        if variables is None:
            clean[mode] = None
            continue
        if not isinstance(variables, dict) or not variables:
            return None
        if any(key not in ALLOWED_VARS or not is_hex(color) for key, color in variables.items()):
            return None
        page, ink = variables.get("--background"), variables.get("--foreground")
        if page is None or ink is None or contrast(page, ink) < REFUSE_RATIO:
            return None
        clean[mode] = dict(variables)
    if clean["light"] is None and clean["dark"] is None:
        return None
    return clean
