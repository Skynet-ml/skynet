"""Generate the Swift design constants of the iOS app from ``design/tokens.json``.

The web keeps its values in ``frontend/src/app/globals.css``. The token file
repeats the part that the iOS app needs, so every run first compares the two and
fails when they differ:

* ``colors`` — the custom property of the same name, for light and dark.
* ``radius`` — ``--radius-<name>``, in points (1 CSS pixel is 1 point).
* ``fonts`` — the self-hosted faces at the start of ``--font-<name>``.

``type`` and ``spacing`` have no counterpart to compare: the web sizes text with
fluid ``clamp()`` rules and Tailwind's own scale. The token file owns them.

Git ignores the Swift output. Pass ``--check`` to compare only, without a write.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TOKENS_PATH = ROOT / "design" / "tokens.json"
CSS_PATH = ROOT / "frontend" / "src" / "app" / "globals.css"
SWIFT_OUT = (
    ROOT / "ios" / "Packages" / "SkynetUI" / "Sources" / "SkynetUI" / "Generated" / "DesignTokens.swift"
)
# The web's root font size before the browser scales it.
REM_PIXELS = 16
# Swift's Font.Weight and Font.TextStyle names that a type token may use.
WEIGHTS = {"regular", "medium", "semibold", "bold"}
TEXT_STYLES = {
    "largeTitle",
    "title",
    "title2",
    "title3",
    "headline",
    "body",
    "callout",
    "subheadline",
    "footnote",
    "caption",
    "caption2",
}


def _top_level_rules(css: str) -> list[tuple[str, str]]:
    """Split a stylesheet into its top-level rules.

    Args:
        css: Stylesheet source.

    Returns:
        Pairs of prelude (selector or at-rule) and body. A nested rule stays in
        its parent's body, so a ``:root`` inside a media query is not a rule here.
    """
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    rules: list[tuple[str, str]] = []
    depth = 0
    start = 0
    prelude = ""
    for index, char in enumerate(css):
        if char == "{":
            if depth == 0:
                prelude, start = css[start:index].strip(), index + 1
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                rules.append((prelude, css[start:index]))
                start = index + 1
        elif char == ";" and depth == 0:
            start = index + 1
    return rules


def _custom_properties(rules: list[tuple[str, str]], selector: str) -> dict[str, str]:
    """Collect the custom properties that the top-level rules of one selector set.

    Args:
        rules: Rules from ``_top_level_rules``.
        selector: Selector or at-rule prelude, for example ``.dark``.

    Returns:
        Mapping of property name, without the dashes, to its value. A later rule wins.
    """
    properties: dict[str, str] = {}
    for prelude, body in rules:
        if selector in [part.strip() for part in prelude.split(",")]:
            for name, value in re.findall(r"--([\w-]+)\s*:\s*([^;]+);", body):
                properties[name] = " ".join(value.split())
    return properties


def _resolve(name: str, properties: dict[str, str]) -> str:
    """Return a property's value and follow a value that is only ``var(--other)``.

    Args:
        name: Property name without the dashes.
        properties: Properties of one theme.

    Returns:
        The first value that is not a plain reference.

    Raises:
        ValueError: When a property is missing or refers to itself.
    """
    seen: set[str] = set()
    while name not in seen:
        seen.add(name)
        if name not in properties:
            raise ValueError(f"globals.css has no --{name}")
        value = properties[name]
        reference = re.fullmatch(r"var\(--([\w-]+)\)", value)
        if not reference:
            return value
        name = reference[1]
    raise ValueError(f"--{name} refers to itself")


def _parse_color(value: str) -> tuple[int, int, int, float]:
    """Parse the two color notations that the design uses.

    Args:
        value: ``#rrggbb`` or ``rgba(r, g, b, a)``.

    Returns:
        Red, green and blue from 0 to 255, and the opacity from 0 to 1.

    Raises:
        ValueError: When the value has another notation or is out of range.
    """
    if match := re.fullmatch(r"#([0-9a-fA-F]{6})", value):
        red, green, blue = bytes.fromhex(match[1])
        return red, green, blue, 1.0
    match = re.fullmatch(r"rgba\((\d+), (\d+), (\d+), (\d*\.?\d+)\)", value)
    if match:
        red, green, blue = int(match[1]), int(match[2]), int(match[3])
        alpha = float(match[4])
        if max(red, green, blue) <= 255 and alpha <= 1:
            return red, green, blue, alpha
    raise ValueError(f"{value!r} is not #rrggbb or rgba(r, g, b, a)")


def _parse_length(value: str) -> float:
    """Convert a CSS length to pixels.

    Args:
        value: Length in ``px`` or ``rem``.

    Returns:
        The length in pixels.

    Raises:
        ValueError: When the value is not a plain length.
    """
    match = re.fullmatch(r"(\d*\.?\d+)(px|rem)", value)
    if not match:
        raise ValueError(f"{value!r} is not a px or rem length")
    return float(match[1]) * (REM_PIXELS if match[2] == "rem" else 1)


def _parse_radius(value: str, base: float) -> float:
    """Convert a ``--radius-*`` value to pixels.

    Args:
        value: ``var(--radius)`` or ``calc(var(--radius) ± Npx)``.
        base: Pixels of ``--radius``.

    Returns:
        The radius in pixels.

    Raises:
        ValueError: When the value has another form.
    """
    if value == "var(--radius)":
        return base
    match = re.fullmatch(r"calc\(var\(--radius\) ([+-]) (\w+)\)", value)
    if not match:
        raise ValueError(f"{value!r} is not derived from --radius")
    return base + _parse_length(match[2]) * (1 if match[1] == "+" else -1)


def _hosted_faces(stack: str) -> list[str]:
    """Return the self-hosted faces at the start of a CSS font stack.

    Args:
        stack: ``font-family`` value. The web names each hosted face ``<Name> Variable``.

    Returns:
        Face names without the ``Variable`` suffix.
    """
    faces: list[str] = []
    for family in stack.split(","):
        match = re.fullmatch(r'"(.+) Variable"', family.strip())
        if not match:
            break
        faces.append(match[1])
    return faces


def _differences(tokens: dict[str, Any], css: str) -> list[str]:
    """Compare the token file with the stylesheet.

    Args:
        tokens: Parsed ``design/tokens.json``.
        css: Source of ``globals.css``.

    Returns:
        One line for each token that differs from the web.
    """
    rules = _top_level_rules(css)
    light = _custom_properties(rules, ":root")
    themes = {"light": light, "dark": light | _custom_properties(rules, ".dark")}
    registered = _custom_properties(rules, "@theme inline")
    found: list[str] = []

    def compare(label: str, expected: object, read: Any) -> None:
        """Record a difference between a token and its CSS value.

        Args:
            label: Token path for the report.
            expected: Value from the token file.
            read: Callable that returns the value from the stylesheet.
        """
        try:
            actual = read()
        except ValueError as error:
            found.append(f"{label}: {error}")
            return
        if actual != expected:
            found.append(f"{label}: design/tokens.json has {expected}, globals.css has {actual}")

    for name, color in tokens["colors"].items():
        for theme, properties in themes.items():
            label = f"colors.{name}.{theme}"
            compare(
                label,
                _parse_color(color[theme]),
                lambda name=name, properties=properties: _parse_color(_resolve(name, properties)),
            )
    for name, points in tokens["radius"].items():
        compare(
            f"radius.{name}",
            points,
            lambda name=name: _parse_radius(
                registered.get(f"radius-{name}", ""), _parse_length(_resolve("radius", light))
            ),
        )
    for name, faces in tokens["fonts"].items():
        compare(f"fonts.{name}", faces, lambda name=name: _hosted_faces(_resolve(f"font-{name}", light)))
    return found


def _swift_name(name: str) -> str:
    """Convert a token name to a Swift identifier (``text-1`` to ``text1``).

    Args:
        name: Token name with dashes.

    Returns:
        The name in lower camel case.

    Raises:
        ValueError: When the result is not an identifier.
    """
    head, *tail = name.split("-")
    identifier = head + "".join(part[:1].upper() + part[1:] for part in tail)
    if not re.fullmatch(r"[a-z][A-Za-z0-9]*", identifier):
        raise ValueError(f"{name!r} is not a Swift identifier")
    return identifier


def _swift_color(value: str) -> str:
    """Render one color as a Swift initializer call.

    Args:
        value: Color in a notation that ``_parse_color`` reads.

    Returns:
        ``RGBA(...)`` source.
    """
    red, green, blue, alpha = _parse_color(value)
    opacity = "" if alpha == 1 else f", alpha: {alpha}"
    return f"RGBA(0x{red:02X}{green:02X}{blue:02X}{opacity})"


def _render_swift(tokens: dict[str, Any]) -> str:
    """Build the Swift constants.

    ``RGBA``, ``ColorToken`` and ``TypeToken`` are hand-written in ``SkynetUI``.

    Args:
        tokens: Parsed ``design/tokens.json``.

    Returns:
        Full Swift source.

    Raises:
        ValueError: When a type token names an unknown font, weight or text style.
    """
    lines = [
        "// Generated by scripts/generate_design_tokens.py. Do not edit by hand.",
        "",
        "import Foundation",
        "",
        "public enum ColorTokens {",
    ]
    for name, color in tokens["colors"].items():
        light, dark = _swift_color(color["light"]), _swift_color(color["dark"])
        lines.append(f"    public static let {_swift_name(name)} = ColorToken(light: {light}, dark: {dark})")
    for enum, section in (("RadiusTokens", "radius"), ("SpacingTokens", "spacing")):
        lines += ["}", "", f"public enum {enum} {{"]
        for name, points in tokens[section].items():
            lines.append(f"    public static let {_swift_name(name)}: CGFloat = {points}")
    lines += ["}", "", "public enum FontTokens {"]
    for name, faces in tokens["fonts"].items():
        lines.append(f"    public static let {_swift_name(name)}: [String] = {json.dumps(faces)}")
    lines += ["}", "", "public enum TypeTokens {"]
    for name, style in tokens["type"].items():
        if (
            style["font"] not in tokens["fonts"]
            or style["weight"] not in WEIGHTS
            or style["textStyle"] not in TEXT_STYLES
        ):
            raise ValueError(f"type.{name} names an unknown font, weight or text style: {style}")
        lines.append(
            f"    public static let {_swift_name(name)} = TypeToken("
            f"faces: FontTokens.{_swift_name(style['font'])}, size: {style['size']}, "
            f"weight: .{style['weight']}, textStyle: .{style['textStyle']})"
        )
    lines += ["}", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Compare the tokens with the web, then write the Swift constants.

    Args:
        argv: Optional CLI argument list; defaults to ``sys.argv[1:]``.

    Returns:
        Process exit status: ``1`` when a token differs from ``globals.css``.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Compare only; do not write the Swift file.")
    args = parser.parse_args(argv)
    tokens = json.loads(TOKENS_PATH.read_text(encoding="utf-8"))
    swift = _render_swift(tokens)
    found = _differences(tokens, CSS_PATH.read_text(encoding="utf-8"))
    if found:
        print("design token drift detected:", file=sys.stderr)
        for line in found:
            print(f"  - {line}", file=sys.stderr)
        print("Make design/tokens.json and globals.css agree.", file=sys.stderr)
        return 1
    if not args.check:
        SWIFT_OUT.parent.mkdir(parents=True, exist_ok=True)
        SWIFT_OUT.write_text(swift, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
