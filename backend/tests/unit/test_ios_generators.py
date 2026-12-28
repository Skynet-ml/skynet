"""Tests for the generators that give the iOS app its strings and design constants."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _load_script(name: str) -> ModuleType:
    """Import a module from the repository's ``scripts`` folder.

    Args:
        name: File name without the suffix.

    Returns:
        The imported module.
    """
    spec = importlib.util.spec_from_file_location(f"skynet_{name}", ROOT / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


i18n = _load_script("generate_i18n")
design = _load_script("generate_design_tokens")

FALLBACKS = {"he": None, "en": "he", "fr": "en", "fr-CA": "fr"}
TERMS = {"he": {"app": "Skynet", "run": "הרצה"}, "en": {"run": "run"}}


def _strings(he: str, en: str, key: str = "mobile.x", **others: str) -> dict:
    """Render one message and return its String Catalog localizations.

    Args:
        he: Hebrew text.
        en: English text.
        key: Message key.
        **others: Text of any other locale.

    Returns:
        Mapping of locale tag to localization object.
    """
    catalogs = {tag: {key: text} for tag, text in {"he": he, "en": en, **others}.items()}
    rendered = json.loads(i18n._render_xcstrings(catalogs, TERMS, FALLBACKS))
    return rendered["strings"][key]["localizations"]


def _value(localization: dict) -> str:
    """Return the text of a localization.

    Args:
        localization: Localization object of a String Catalog.

    Returns:
        The text of its string unit.
    """
    return localization["stringUnit"]["value"]


def test_placeholders_take_the_english_argument_order_in_every_language() -> None:
    """A translation that swaps its placeholders still gets the right arguments."""
    result = _strings("{total} מתוך {shown}", "{shown} of {total}")

    assert _value(result["en"]) == "%1$@ of %2$@"
    assert _value(result["he"]) == "%2$@ מתוך %1$@"


def test_percent_is_escaped_only_in_a_message_with_arguments() -> None:
    """The app formats a message only when it has arguments."""
    assert _value(_strings("100%", "100%")["en"]) == "100%"
    assert _value(_strings("{p}%", "{p}% done")["en"]) == "%1$@%% done"


def test_plural_becomes_a_substitution() -> None:
    """Each plural category gets its own text, and ``#`` becomes the number."""
    result = _strings(
        "{n, plural, one {קובץ אחד} two {שני קבצים} other {# קבצים}} ב-{place}",
        "{n, plural, one {# file} other {{n} files}} in {place}",
    )

    assert _value(result["en"]) == "%#@n@ in %2$@"
    substitution = result["he"]["substitutions"]["n"]
    assert (substitution["argNum"], substitution["formatSpecifier"]) == (1, "lld")
    assert {k: _value(v) for k, v in substitution["variations"]["plural"].items()} == {
        "one": "קובץ אחד",
        "two": "שני קבצים",
        "other": "%arg קבצים",
    }
    english = result["en"]["substitutions"]["n"]["variations"]["plural"]
    assert _value(english["other"]) == "%arg files"


def test_language_without_a_plural_still_takes_an_integer() -> None:
    """The app passes one argument type to every language."""
    result = _strings("{n} קבצים", "{n, plural, one {# file} other {# files}}")

    assert _value(result["he"]) == "%1$lld קבצים"


def test_terms_and_missing_texts_follow_the_fallback_chain() -> None:
    """A regional locale gets its parent's text, and each term its nearest translation."""
    result = _strings("{term.app} {term.run}", "{term.app} {term.run}", fr="Lancer {term.run} sur {term.app}")

    assert _value(result["he"]) == "Skynet הרצה"
    assert _value(result["fr-CA"]) == "Lancer run sur Skynet"


@pytest.mark.parametrize(
    ("he", "en", "reason"),
    [
        ("{n, plural, =1 {א} other {ב}}", "{n, plural, =1 {a} other {b}}", "'=1'"),
        ("{n, plural, one {א}}", "{n, plural, one {a}}", "'other'"),
        ("{x, select, a {א} other {ב}}", "{x, select, a {a} other {b}}", "no Apple format"),
        ("{term.missing}", "{term.missing}", "no Apple format"),
        ("{n, plural, other {{who} #}}", "{n, plural, other {{who} #}}", "out of the 'n' plural"),
        ("{name", "{name", "never closes"),
        ("{other}", "{name}", "differ from the English"),
    ],
)
def test_message_without_an_apple_format_is_rejected(he: str, en: str, reason: str) -> None:
    """The error names the key, so the author can find the message.

    Args:
        he: Hebrew text.
        en: English text.
        reason: Part of the expected error.
    """
    with pytest.raises(ValueError, match=reason) as error:
        _strings(he, en)

    assert "/mobile.x: " in str(error.value)


def test_keys_split_between_web_and_ios() -> None:
    """The web keeps ``mobile.nav.``; iOS takes only the listed prefixes, and the desktop app its own one."""
    catalogs = {"he": {"mobile.nav.home": "a", "mobile.x": "b", "errors.x": "c", "agent.x": "d", "desktop.x": "e"}}

    rendered = json.loads(i18n._render_xcstrings(catalogs, {}, {"he": None}))

    assert sorted(rendered["strings"]) == ["errors.x", "mobile.nav.home", "mobile.x"]
    assert sorted(i18n._web_catalogs(catalogs)["he"]) == ["agent.x", "errors.x", "mobile.nav.home"]


def test_the_desktop_app_gets_its_texts_in_every_locale() -> None:
    """A locale with no text of its own takes the one of its fallback."""
    catalogs = {"he": {"desktop.x": "א", "agent.x": "d"}, "en": {"desktop.x": "a"}, "fr": {}}

    assert json.loads(i18n._render_desktop_json(catalogs, FALLBACKS)) == {
        "he": {"desktop.x": "א"},
        "en": {"desktop.x": "a"},
        "fr": {"desktop.x": "a"},
        "fr-CA": {"desktop.x": "a"},
    }


def test_every_web_locale_ships_in_the_app() -> None:
    """The registry parser reads every locale that has a catalog file."""
    fallbacks = i18n._load_fallbacks()

    assert set(fallbacks) == {path.stem for path in i18n.UI_CATALOG_DIR.glob("*.json")}
    assert (fallbacks["yue"], fallbacks["he"]) == ("zh-Hans", None)


CSS = """
.app-own-colors, :root { --radius: 0.5rem; --ink: #1D1B1B; --text: var(--ink); --dim: rgba(1, 2, 3, 0.5); }
@media print { :root { --ink: #ffffff; } }
.dark .app-own-colors, .dark { --ink: #f5ecea; /* --ink: #000000; */ }
@theme inline { --radius-sm: calc(var(--radius) - 4px); }
:root { --font-ui: "Onest Variable", "Heebo Variable", system-ui; }
"""
TOKENS = {
    "colors": {
        "text": {"light": "#1d1b1b", "dark": "#f5ecea"},
        "dim": {"light": "rgba(1, 2, 3, 0.5)", "dark": "rgba(1, 2, 3, 0.5)"},
    },
    "radius": {"sm": 4},
    "fonts": {"ui": ["Onest", "Heebo"]},
}


def test_tokens_that_match_the_css_have_no_difference() -> None:
    """References resolve, dark inherits light, and nested or commented rules do not count."""
    assert design._differences(TOKENS, CSS) == []


@pytest.mark.parametrize(
    ("old", "new", "label"),
    [
        ("#f5ecea", "#f5eceb", "colors.text.dark"),
        ("0.5)", "0.4)", "colors.dim.light"),
        ("- 4px", "- 5px", "radius.sm"),
        ('"Heebo Variable"', '"Other Variable"', "fonts.ui"),
        ("--dim:", "--gone:", "colors.dim.light: globals.css has no --dim"),
    ],
)
def test_css_change_is_reported(old: str, new: str, label: str) -> None:
    """A web change without the same token change is drift.

    Args:
        old: CSS text to replace.
        new: The changed CSS text.
        label: Start of the expected report line.
    """
    assert any(line.startswith(label) for line in design._differences(TOKENS, CSS.replace(old, new)))


def test_repository_tokens_render_as_swift() -> None:
    """The committed token file gives valid names and matches the web."""
    tokens = json.loads(design.TOKENS_PATH.read_text(encoding="utf-8"))

    assert design._differences(tokens, design.CSS_PATH.read_text(encoding="utf-8")) == []
    swift = design._render_swift(tokens)
    assert "static let text1 = ColorToken(light: RGBA(0x1D1B1B), dark: RGBA(0xF5ECEA))" in swift
    assert "static let accentMuted = ColorToken(light: RGBA(0xEC4D36, alpha: 0.05)" in swift
